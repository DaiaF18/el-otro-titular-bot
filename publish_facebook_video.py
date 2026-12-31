"""Publica videos automáticos (Reels o Video de Feed) en la página de Facebook
'El Otro Titular' vía Meta Graph API (Meta Business Suite).

Reutiliza las mismas credenciales y el bloqueo de seguridad de `publish_facebook.py`:
- FB_PAGE_ID
- FB_PAGE_ACCESS_TOKEN
- FB_EXPECTED_PAGE_NAME (por defecto: 'El Otro Titular')

Permisos requeridos por Meta (ya documentados en docs/privacy.html):
- pages_show_list, pages_read_engagement, pages_manage_posts (tarea CREATE_CONTENT en la Página)
- pages_manage_engagement (solo si se agrega primer comentario con fuentes)

Modos soportados:
- reel  : POST graph.facebook.com/{v}/{page_id}/video_reels (start)
          -> POST rupload.facebook.com/video-upload/{v}/{video_id} (binario o file_url)
          -> POST graph.facebook.com/{v}/{page_id}/video_reels (finish)
- video : POST graph-video.facebook.com/{v}/{page_id}/videos (start -> transfer por chunks -> finish)

Estados soportados:
- draft     : Guarda como borrador (video_state=DRAFT en Reels; published=false + unpublished_content_type=DRAFT en Feed).
- published : Publica directamente en la página (+ primer comentario opcional con fuentes).
- scheduled : Programa la publicación (--scheduled-publish-time). Nota: en Reels existe un bug reportado en Meta
              desde dic 2026 con Reels programados que no se distribuyen; preferir cron + published o probar primero.
"""
import argparse
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from publish_facebook import (
    ENV_PATH,
    GRAPH_VERSION,
    load_env,
    post_comment,
    verify_page,
)

USER_AGENT = "ElOtroTitular-VideoPublisher/1.1"
SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi"}
MIN_REEL_WIDTH = 540
MIN_REEL_HEIGHT = 960
MIN_REEL_FPS = 24.0
MAX_REEL_FPS = 60.0
MIN_REEL_DURATION_SEC = 3.0
MAX_REEL_DURATION_SEC = 90.0
MAX_REEL_BYTES = 1024 * 1024 * 1024  # 1 GB
MAX_FEED_VIDEO_BYTES = int(1.75 * 1024 * 1024 * 1024)  # 1.75 GB resumable limit

MIN_SCHEDULE_LEAD_SEC = 10 * 60          # 10 minutos
REEL_SCHEDULE_WARN_SEC = 29 * 24 * 3600  # 29 días (límite conservador en Reels)
MAX_SCHEDULE_LEAD_SEC = 75 * 24 * 3600   # 75 días (ventana conservadora documentada)
MAX_CHUNK_RETRIES = 2


def _parse_fps(rate_str):
    if not rate_str or rate_str in ("0/0", "N/A"):
        return None
    try:
        if "/" in str(rate_str):
            num, den = str(rate_str).split("/", 1)
            den_f = float(den)
            return round(float(num) / den_f, 2) if den_f > 0 else None
        return round(float(rate_str), 2)
    except Exception:
        return None


def probe_video_metadata(video_path):
    """Inspecciona duración, resolución, FPS y codec con ffprobe si está disponible."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not os.path.exists(video_path):
        return None
    try:
        res = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height,codec_name,avg_frame_rate:format=duration",
                "-of", "json",
                video_path,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout)
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        stream = streams[0] if streams else {}
        duration = float(fmt["duration"]) if fmt.get("duration") else None
        return {
            "width": stream.get("width"),
            "height": stream.get("height"),
            "codec": stream.get("codec_name"),
            "frame_rate": stream.get("avg_frame_rate"),
            "fps": _parse_fps(stream.get("avg_frame_rate")),
            "duration_sec": round(duration, 2) if duration is not None else None,
        }
    except Exception:
        return None


def validate_video_inputs(mode, video_path, video_url, state, scheduled_publish_time, now_ts=None):
    """Valida archivos, URLs, especificaciones de Meta, estado y programación sin tocar la red."""
    warnings = []
    file_size = None
    metadata = None

    if mode not in ("reel", "video"):
        raise SystemExit(f"Modo inválido: '{mode}'. Usa 'reel' o 'video'.")
    if state not in ("draft", "published", "scheduled"):
        raise SystemExit(f"Estado inválido: '{state}'. Usa 'draft', 'published' o 'scheduled'.")

    if bool(video_path) == bool(video_url):
        raise SystemExit("Debes especificar exactamente uno de --video (archivo local) o --video-url (URL pública).")

    if video_url:
        if mode != "reel":
            raise SystemExit("--video-url solo está soportado en --mode reel. Para --mode video usa --video <archivo>.")
        parsed = urllib.parse.urlparse(video_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise SystemExit(f"--video-url debe ser una URL http(s) pública válida: {video_url}")
        host = parsed.netloc.lower()
        if "fbcdn.net" in host or "facebook.com" in host:
            raise SystemExit(
                "--video-url apunta a un CDN de Meta (fbcdn/facebook.com), lo cual la API de Reels rechaza."
            )

    if video_path:
        if not os.path.exists(video_path):
            raise SystemExit(f"No se encontró el archivo de video: {video_path}")
        ext = os.path.splitext(video_path)[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            warnings.append(f"Extensión '{ext}' poco común; Meta recomienda .mp4 (H.264 4:2:0 + AAC 48kHz).")
        file_size = os.path.getsize(video_path)
        if file_size <= 0:
            raise SystemExit(f"El archivo de video está vacío: {video_path}")
        max_bytes = MAX_REEL_BYTES if mode == "reel" else MAX_FEED_VIDEO_BYTES
        if file_size > max_bytes:
            raise SystemExit(f"El archivo supera el límite permitido para '{mode}' ({file_size} > {max_bytes} bytes).")

        metadata = probe_video_metadata(video_path)
        if metadata and mode == "reel":
            w, h = metadata.get("width"), metadata.get("height")
            dur = metadata.get("duration_sec")
            fps = metadata.get("fps")
            if w and h:
                if w >= h:
                    warnings.append(f"El video es {w}x{h} (no vertical). Para Reels Meta exige 9:16 (1080x1920 rec.).")
                if w < MIN_REEL_WIDTH or h < MIN_REEL_HEIGHT:
                    warnings.append(
                        f"Resolución {w}x{h} inferior al mínimo oficial de Reels ({MIN_REEL_WIDTH}x{MIN_REEL_HEIGHT})."
                    )
            if fps is not None and (fps < MIN_REEL_FPS or fps > MAX_REEL_FPS):
                warnings.append(f"FPS {fps} fuera del rango oficial de Reels ({int(MIN_REEL_FPS)}-{int(MAX_REEL_FPS)} fps).")
            if dur is not None and (dur < MIN_REEL_DURATION_SEC or dur > MAX_REEL_DURATION_SEC):
                warnings.append(f"Duración {dur}s fuera del rango oficial de Reels (3s a 90s).")

    if state == "scheduled":
        if not scheduled_publish_time:
            raise SystemExit("--scheduled-publish-time (timestamp UNIX) es obligatorio cuando --state scheduled.")
        now = int(time.time()) if now_ts is None else int(now_ts)
        delta = int(scheduled_publish_time) - now
        if delta < MIN_SCHEDULE_LEAD_SEC or delta > MAX_SCHEDULE_LEAD_SEC:
            raise SystemExit(
                "scheduled_publish_time debe estar entre 10 minutos y 75 días en el futuro (UNIX timestamp)."
            )
        if mode == "reel":
            if delta > REEL_SCHEDULE_WARN_SEC:
                warnings.append("En Reels algunas versiones de Meta limitan la programación a 29 días.")
            warnings.append(
                "Aviso Meta (dic 2026): se han reportado Reels programados vía API que quedan atascados en 'scheduled'."
            )
    elif scheduled_publish_time:
        warnings.append("--scheduled-publish-time se ignorará porque --state no es 'scheduled'.")

    return {
        "file_size": file_size,
        "metadata": metadata,
        "warnings": warnings,
    }


def _http_json(req, timeout=30, context="Meta Graph API"):
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise SystemExit(f"Error en {context} (HTTP {e.code}): {body}")


def get_video_status(video_id, token):
    qs = urllib.parse.urlencode({"fields": "status", "access_token": token})
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{video_id}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    return _http_json(req, timeout=20, context="consultar estado del video")


def inspect_video_status(status_payload):
    """Evalúa video_status y errores internos de fase (uploading/processing/publishing)."""
    status_obj = status_payload.get("status") or {}
    video_status = (status_obj.get("video_status") or "").lower()

    phase_errors = []
    for phase_key in ("uploading_phase", "processing_phase", "publishing_phase"):
        phase = status_obj.get(phase_key) or {}
        p_status = (phase.get("status") or "").lower()
        p_errors = phase.get("errors") or ([] if not phase.get("error") else [phase.get("error")])
        if p_status == "error" or p_errors:
            phase_errors.append({"phase": phase_key, "status": p_status, "errors": p_errors})

    if phase_errors or video_status in ("error", "expired"):
        return {"state": "error", "video_status": video_status, "phase_errors": phase_errors}

    pub_phase = status_obj.get("publishing_phase") or {}
    proc_phase = status_obj.get("processing_phase") or {}
    if video_status == "ready" or (
        (proc_phase.get("status") or "").lower() == "complete"
        and (pub_phase.get("status") or "").lower() in ("complete", "not_started")
    ):
        return {"state": "ready", "video_status": video_status, "phase_errors": []}

    return {"state": "processing", "video_status": video_status, "phase_errors": []}


def wait_for_video_ready(video_id, token, timeout_sec=180, poll_interval=5):
    deadline = time.time() + timeout_sec
    last_status = {}
    while time.time() < deadline:
        last_status = get_video_status(video_id, token)
        summary = inspect_video_status(last_status)
        if summary["state"] in ("ready", "error"):
            return {"raw": last_status, "summary": summary}
        time.sleep(poll_interval)
    return {"raw": last_status, "summary": inspect_video_status(last_status)}


def publish_reel(
    page_id,
    token,
    video_path=None,
    video_url=None,
    title="",
    description="",
    state="draft",
    scheduled_publish_time=None,
    is_ai_generated=False,
):
    """Flujo oficial de 3 pasos de Meta Reels Publishing API (/{page_id}/video_reels)."""
    reels_url = f"https://graph.facebook.com/{GRAPH_VERSION}/{page_id}/video_reels"

    # Paso 1: inicializar sesión de subida
    start_data = urllib.parse.urlencode({
        "upload_phase": "start",
        "access_token": token,
    }).encode("utf-8")
    req_start = urllib.request.Request(
        reels_url,
        data=start_data,
        headers={"User-Agent": USER_AGENT},
        method="POST",
    )
    start_res = _http_json(req_start, timeout=30, context="inicializar sesión de Reel")
    video_id = start_res.get("video_id")
    upload_url = start_res.get("upload_url") or f"https://rupload.facebook.com/video-upload/{GRAPH_VERSION}/{video_id}"
    if not video_id:
        raise SystemExit(f"Meta no devolvió video_id al iniciar Reel: {start_res}")

    # Paso 2: subir binario local o indicar URL pública a rupload.facebook.com
    if video_path:
        file_size = os.path.getsize(video_path)
        with open(video_path, "rb") as f:
            video_bytes = f.read()
        upload_headers = {
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Type": "application/octet-stream",
            "User-Agent": USER_AGENT,
        }
        req_up = urllib.request.Request(upload_url, data=video_bytes, headers=upload_headers, method="POST")
    else:
        upload_headers = {
            "Authorization": f"OAuth {token}",
            "file_url": video_url.strip(),
            "User-Agent": USER_AGENT,
        }
        req_up = urllib.request.Request(upload_url, data=b"", headers=upload_headers, method="POST")

    upload_res = _http_json(req_up, timeout=180, context="subir archivo de Reel a rupload")
    if not upload_res.get("success", False):
        raise SystemExit(f"Meta no confirmó la subida del Reel: {upload_res}")

    # Paso 3: finalizar como DRAFT, PUBLISHED o SCHEDULED
    video_state = state.upper()
    finish_fields = {
        "upload_phase": "finish",
        "video_id": str(video_id),
        "video_state": video_state,
        "access_token": token,
    }
    if description:
        finish_fields["description"] = description
    if title:
        finish_fields["title"] = title
    if is_ai_generated:
        finish_fields["is_ai_generated"] = "true"
    if video_state == "SCHEDULED" and scheduled_publish_time:
        finish_fields["scheduled_publish_time"] = str(int(scheduled_publish_time))

    req_finish = urllib.request.Request(
        reels_url,
        data=urllib.parse.urlencode(finish_fields).encode("utf-8"),
        headers={"User-Agent": USER_AGENT},
        method="POST",
    )
    finish_res = _http_json(req_finish, timeout=45, context="finalizar Reel")
    if finish_res.get("success") is False:
        raise SystemExit(f"Meta rechazó el cierre (finish) del Reel: {finish_res}")

    return {
        "mode": "reel",
        "state": state,
        "video_id": str(video_id),
        "post_id": str(finish_res["post_id"]) if finish_res.get("post_id") else None,
        "finish_response": finish_res,
    }


def _build_chunk_multipart(fields, chunk_bytes, filename):
    boundary = f"----ElOtroTitularVideo{uuid.uuid4().hex}"
    body = bytearray()
    for key, val in fields.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        body.extend(str(val).encode("utf-8"))
        body.extend(b"\r\n")
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(
        f'Content-Disposition: form-data; name="video_file_chunk"; filename="{filename}"\r\n'.encode("utf-8")
    )
    body.extend(b"Content-Type: application/octet-stream\r\n\r\n")
    body.extend(chunk_bytes)
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))
    return bytes(body), f"multipart/form-data; boundary={boundary}"


def publish_feed_video(
    page_id,
    token,
    video_path,
    title="",
    description="",
    state="draft",
    scheduled_publish_time=None,
):
    """Flujo oficial resumable (start -> transfer -> finish) en graph-video.facebook.com."""
    videos_url = f"https://graph-video.facebook.com/{GRAPH_VERSION}/{page_id}/videos"
    file_size = os.path.getsize(video_path)
    filename = os.path.basename(video_path)

    # Paso 1: start
    start_data = urllib.parse.urlencode({
        "upload_phase": "start",
        "file_size": str(file_size),
        "access_token": token,
    }).encode("utf-8")
    req_start = urllib.request.Request(
        videos_url,
        data=start_data,
        headers={"User-Agent": USER_AGENT},
        method="POST",
    )
    start_res = _http_json(req_start, timeout=30, context="inicializar subida de video")
    session_id = start_res.get("upload_session_id")
    video_id = start_res.get("video_id")
    start_offset = int(start_res.get("start_offset", 0))
    end_offset = int(start_res.get("end_offset", file_size))
    if not session_id or not video_id:
        raise SystemExit(f"Meta no devolvió upload_session_id/video_id: {start_res}")

    # Paso 2: transfer por chunks según offsets devueltos por Meta (con guardia anti-bucle y reintento)
    chunks_uploaded = 0
    with open(video_path, "rb") as f:
        while start_offset < end_offset:
            if start_offset < 0 or end_offset > file_size:
                raise SystemExit(
                    f"Offsets fuera de rango devueltos por Meta: [{start_offset}, {end_offset}) para file_size={file_size}"
                )
            f.seek(start_offset)
            chunk = f.read(end_offset - start_offset)
            body, content_type = _build_chunk_multipart(
                {
                    "upload_phase": "transfer",
                    "upload_session_id": str(session_id),
                    "start_offset": str(start_offset),
                    "access_token": token,
                },
                chunk,
                filename,
            )

            tr_res = None
            last_err = None
            for attempt in range(1, MAX_CHUNK_RETRIES + 1):
                req_chunk = urllib.request.Request(
                    videos_url,
                    data=body,
                    headers={"Content-Type": content_type, "User-Agent": USER_AGENT},
                    method="POST",
                )
                try:
                    tr_res = _http_json(req_chunk, timeout=180, context=f"subir chunk desde offset {start_offset}")
                    break
                except SystemExit as e:
                    last_err = e
                    if attempt < MAX_CHUNK_RETRIES:
                        time.sleep(2)
                        continue
                    raise last_err

            chunks_uploaded += 1
            next_start = int(tr_res.get("start_offset", file_size))
            next_end = int(tr_res.get("end_offset", file_size))
            if next_start <= start_offset and next_start < next_end:
                raise SystemExit(
                    f"Meta devolvió offsets que no avanzan en transfer: {start_offset} -> {next_start}"
                )
            start_offset, end_offset = next_start, next_end

    # Paso 3: finish
    finish_fields = {
        "upload_phase": "finish",
        "upload_session_id": str(session_id),
        "access_token": token,
    }
    if title:
        finish_fields["title"] = title
    if description:
        finish_fields["description"] = description

    if state == "published":
        finish_fields["published"] = "true"
    elif state == "draft":
        finish_fields["published"] = "false"
        finish_fields["unpublished_content_type"] = "DRAFT"
    elif state == "scheduled":
        finish_fields["published"] = "false"
        finish_fields["unpublished_content_type"] = "SCHEDULED"
        finish_fields["scheduled_publish_time"] = str(int(scheduled_publish_time))

    req_finish = urllib.request.Request(
        videos_url,
        data=urllib.parse.urlencode(finish_fields).encode("utf-8"),
        headers={"User-Agent": USER_AGENT},
        method="POST",
    )
    finish_res = _http_json(req_finish, timeout=45, context="finalizar video de feed")
    if finish_res.get("success") is False:
        raise SystemExit(f"Meta rechazó el cierre (finish) del video: {finish_res}")

    return {
        "mode": "video",
        "state": state,
        "video_id": str(video_id),
        "post_id": str(video_id),
        "chunks_uploaded": chunks_uploaded,
        "finish_response": finish_res,
    }


def build_dry_run_plan(args, validation, description, comment_text):
    endpoint = (
        f"https://graph.facebook.com/{GRAPH_VERSION}/{{FB_PAGE_ID}}/video_reels"
        if args.mode == "reel"
        else f"https://graph-video.facebook.com/{GRAPH_VERSION}/{{FB_PAGE_ID}}/videos"
    )
    warnings = list(validation["warnings"])
    if comment_text and args.state == "published" and not args.wait_ready:
        warnings.append(
            "Se recomienda --wait-ready al usar --comment-file para evitar comentar antes de que Meta termine de procesar el video."
        )
    return {
        "status": "dry_run",
        "mode": args.mode,
        "state": args.state,
        "expected_page_name": args.expected_page_name,
        "graph_version": GRAPH_VERSION,
        "endpoint": endpoint,
        "upload_host": "rupload.facebook.com" if args.mode == "reel" else "graph-video.facebook.com",
        "video_path": args.video,
        "video_url": args.video_url,
        "file_size_bytes": validation["file_size"],
        "video_metadata": validation["metadata"],
        "title": args.title,
        "description_preview": description[:160],
        "is_ai_generated": bool(args.ai_generated) if args.mode == "reel" else None,
        "has_first_comment": bool(comment_text and args.state == "published"),
        "scheduled_publish_time": args.scheduled_publish_time if args.state == "scheduled" else None,
        "warnings": warnings,
        "note": "Modo --dry-run: no se leyeron credenciales ni se hicieron llamadas a Meta.",
    }


def main():
    parser = argparse.ArgumentParser(
        description="Publica videos automáticos (Reels o Feed) en El Otro Titular vía Meta Graph API."
    )
    parser.add_argument("--mode", choices=["reel", "video"], default="reel", help="Tipo de publicación: reel (9:16) o video (feed).")
    parser.add_argument("--video", help="Ruta local al archivo de video (.mp4 recomendado).")
    parser.add_argument("--video-url", help="URL pública directa al MP4 (solo para --mode reel).")
    parser.add_argument("--title", default="", help="Título opcional del video/Reel.")
    parser.add_argument("--description", default="", help="Texto/caption directo de la publicación.")
    parser.add_argument("--description-file", help="Archivo UTF-8 con el texto/caption de la publicación.")
    parser.add_argument("--comment-file", help="Archivo UTF-8 opcional con el primer comentario (fuentes verificadas).")
    parser.add_argument(
        "--state",
        choices=["draft", "published", "scheduled"],
        default="draft",
        help="Estado en Meta Business Suite: draft (por defecto), published o scheduled.",
    )
    parser.add_argument(
        "--scheduled-publish-time",
        type=int,
        help="Timestamp UNIX UTC para publicar si --state scheduled (entre 10 min y 75 días).",
    )
    parser.add_argument(
        "--ai-generated",
        action="store_true",
        help="Marca is_ai_generated=true en Reels (parámetro oficial Graph API v27.0).",
    )
    parser.add_argument("--wait-ready", action="store_true", help="Espera a que Meta termine de procesar el video.")
    parser.add_argument("--dry-run", action="store_true", help="Valida entradas y muestra el plan sin llamar a Meta.")
    args = parser.parse_args()

    description = args.description.strip()
    if args.description_file:
        if not os.path.exists(args.description_file):
            raise SystemExit(f"No se encontró --description-file: {args.description_file}")
        with open(args.description_file, "r", encoding="utf-8") as f:
            description = f.read().strip()

    comment_text = ""
    if args.comment_file:
        if not os.path.exists(args.comment_file):
            raise SystemExit(f"No se encontró --comment-file: {args.comment_file}")
        with open(args.comment_file, "r", encoding="utf-8") as f:
            comment_text = f.read().strip()

    validation = validate_video_inputs(
        mode=args.mode,
        video_path=args.video,
        video_url=args.video_url,
        state=args.state,
        scheduled_publish_time=args.scheduled_publish_time,
    )

    env = load_env(ENV_PATH)
    args.expected_page_name = os.environ.get("FB_EXPECTED_PAGE_NAME") or env.get("FB_EXPECTED_PAGE_NAME", "El Otro Titular")

    if args.dry_run:
        plan = build_dry_run_plan(args, validation, description, comment_text)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return

    page_id = os.environ.get("FB_PAGE_ID") or env.get("FB_PAGE_ID", "")
    token = os.environ.get("FB_PAGE_ACCESS_TOKEN") or env.get("FB_PAGE_ACCESS_TOKEN", "")
    if not page_id or not token:
        raise SystemExit(
            f"Faltan FB_PAGE_ID o FB_PAGE_ACCESS_TOKEN en variables de entorno o en {ENV_PATH}."
        )

    page_info = verify_page(page_id, token, args.expected_page_name)

    if args.mode == "reel":
        result = publish_reel(
            page_id=page_id,
            token=token,
            video_path=args.video,
            video_url=args.video_url,
            title=args.title.strip(),
            description=description,
            state=args.state,
            scheduled_publish_time=args.scheduled_publish_time,
            is_ai_generated=args.ai_generated,
        )
    else:
        result = publish_feed_video(
            page_id=page_id,
            token=token,
            video_path=args.video,
            title=args.title.strip(),
            description=description,
            state=args.state,
            scheduled_publish_time=args.scheduled_publish_time,
        )

    result["page"] = page_info.get("name")
    result["warnings"] = list(validation["warnings"])

    processing_failed = False
    if args.wait_ready and result.get("video_id"):
        proc = wait_for_video_ready(result["video_id"], token)
        result["processing_status"] = proc
        if proc["summary"]["state"] == "error":
            processing_failed = True

    if comment_text and args.state == "published" and not processing_failed:
        if not args.wait_ready:
            result["warnings"].append("Comentario enviado sin --wait-ready; si el video sigue procesando puede fallar.")
        if args.mode == "reel":
            targets = []
            if result.get("video_id"):
                targets.append(str(result["video_id"]))
            if result.get("post_id"):
                pid = str(result["post_id"])
                targets.append(pid if "_" in pid else f"{page_id}_{pid}")
            cmt_res = None
            for target_id in targets:
                cmt_res = post_comment(target_id, token, comment_text)
                if not cmt_res.get("error"):
                    break
            result["first_comment"] = cmt_res
        else:
            comment_target = result.get("post_id") or result.get("video_id")
            if comment_target:
                result["first_comment"] = post_comment(comment_target, token, comment_text)

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
