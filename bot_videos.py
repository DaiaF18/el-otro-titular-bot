"""Bot automático de Reels 9:16 para 'El Otro Titular' ($0 costo, corre en GitHub Actions).

Flujo:
1. Recopila noticias reales de los 24 feeds RSS (reutiliza `bot_urgentes.py`).
2. Usa Gemini API para redactar un guion hablado de 20-35 segundos en español + 3 escenas visuales.
3. Genera voz neural en español con `edge-tts` (fallback a `gTTS`) + subtítulos ASS sincronizados.
4. Descarga 3 fotos reales en alta resolución (Unsplash -> Pixabay -> Pexels -> Wikimedia Commons).
5. Renderiza un Reel vertical 1080x1920 @ 30fps (H.264 4:2:0 + AAC 48kHz estéreo) con efecto Ken Burns,
   identidad visual de 'El Otro Titular' y subtítulos en zona segura móvil.
6. Enlaza con `publish_facebook_video.py --mode reel` en estado `draft` o `published`.
"""
import argparse
import asyncio
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import bot_urgentes as base

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VIDEO_HISTORY_PATH = os.path.join(BASE_DIR, "history_videos.json")
OUT_VIDEO_DIR = os.path.join(BASE_DIR, "out_video")
FONTS_DIR = os.path.join(BASE_DIR, "fonts")

VIDEO_INTERVAL_MINUTES = 165  # ~1 Reel cada 3 horas (cron 0 */3 * * *)
DEFAULT_TTS_VOICE = "es-MX-JorgeNeural"
DEFAULT_TTS_RATE = "+4%"
REEL_WIDTH = 1080
REEL_HEIGHT = 1920
REEL_FPS = 30
MIN_DURATION_SEC = 5.0
MAX_DURATION_SEC = 85.0


def load_video_history():
    if not os.path.exists(VIDEO_HISTORY_PATH):
        return {"published": []}
    with open(VIDEO_HISTORY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_video_history(hist):
    hist["published"] = hist.get("published", [])[-200:]
    with open(VIDEO_HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)
        f.write("\n")


def get_minutes_since_last_video(history, now_utc):
    return base.get_minutes_since_last_post(history, now_utc)


def call_gemini_reel_editor(api_key, items, video_history):
    candidates = base.get_candidate_models(api_key)
    recent_videos = video_history.get("published", [])[-20:]
    recent_sections = [h.get("section", "MUNDO") for h in recent_videos[-4:]]

    prompt = f"""Eres el productor de Reels verticales (20-35 segundos) de "El Otro Titular", medio digital en español para Latinoamérica.

OBJETIVO:
Elige UNA noticia real de la lista de abajo que tenga alto potencial visual y de retención en video vertical 9:16 (Reels de Facebook).
- Si hay un evento de VERDADERO ALTO IMPACTO confirmado por AL MENOS 2 artículos con distinto campo "brand", márcalo como news_type="breaking" y section="ÚLTIMA HORA" (incluyendo ambos IDs en source_ids).
- Si no hay ÚLTIMA HORA, elige la mejor noticia visual de interés general (news_type="general") rotando secciones: CIENCIA, NATURALEZA, CLIMA, ENTRETENIMIENTO, CULTURA, TECNOLOGÍA, MUNDO o SEGUIMIENTO.
- Últimas secciones de video usadas: {json.dumps(recent_sections, ensure_ascii=False)}. Prioriza variar de sección y NO repitas ningún topic_key del historial de videos.
- CERO especulación: usa solo hechos reales presentes en las fuentes seleccionadas.

HISTORIAL DE VIDEOS YA GENERADOS (NO REPETIR):
{json.dumps(recent_videos, ensure_ascii=False)}

NOTICIAS DISPONIBLES:
{json.dumps(items, ensure_ascii=False)}

RESPONDE ÚNICAMENTE UN OBJETO JSON VÁLIDO (sin markdown ni texto fuera del JSON):
{{
  "has_video": true o false,
  "news_type": "breaking" o "general",
  "section": "ÚLTIMA HORA" o "CIENCIA" o "NATURALEZA" o "CLIMA" o "ENTRETENIMIENTO" o "CULTURA" o "TECNOLOGÍA" o "MUNDO" o "SEGUIMIENTO",
  "reason": "motivo breve",
  "topic_key": "slug-corto-en-kebab-case",
  "source_ids": [id_1, id_2_opcional],
  "headline": "Titular corto de máximo 10 palabras para el video y título del Reel",
  "top_title_lines": ["LINEA 1 CORTA EN MAYUSCULAS", "LINEA 2 CORTA EN MAYUSCULAS"],
  "narration_script": "Guion hablado natural en español latinoamericano de 55 a 80 palabras (20 a 32 segundos al leerlo). Empieza con un gancho fuerte y directo en la primera frase, explica qué pasó, por qué importa y cierra con una frase clara invitando a opinar o seguir a El Otro Titular. Sin emojis, sin hashtags, sin URLs, sin comillas raras.",
  "caption": "Texto breve para la descripción del Reel (2-3 frases verificadas) seguido de 4 hashtags relevantes.",
  "wiki_subject": "SOLO si la escena 1 debe mostrar una persona real famosa, ciudad, planeta o especie concreta en Wikipedia; si no, vacío ''",
  "scene_queries": [
    "búsqueda fotográfica concreta en inglés (2-4 palabras) para escena 1 (el suceso principal, sin mapas ni texto ni violencia gráfica)",
    "búsqueda fotográfica concreta en inglés (2-4 palabras) para escena 2 (contexto o lugar del suceso)",
    "búsqueda fotográfica concreta en inglés (2-4 palabras) para escena 3 (impacto o cierre visual)"
  ]
}}
"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }
    last_err = None
    for model in candidates:
        for attempt in range(1, 3):
            print(f"[INFO] Probando modelo Gemini (video): {model} (intento {attempt}/2)")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                    "User-Agent": base.USER_AGENT,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                text = resp["candidates"][0]["content"]["parts"][0]["text"].strip()
                if text.startswith("```"):
                    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
                return json.loads(text)
            except urllib.error.HTTPError as e:
                last_err = f"{model}: HTTP {e.code} {e.reason}"
                print(f"[WARN] Falló {last_err}", file=sys.stderr)
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(5)
                    continue
                break
            except Exception as e:
                last_err = f"{model}: {e}"
                print(f"[WARN] Falló {last_err}", file=sys.stderr)
                if attempt < 2:
                    time.sleep(4)
                    continue
                break
    raise SystemExit(f"Todos los modelos Gemini fallaron para video. Último error: {last_err}")


def probe_audio_duration(audio_path):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise SystemExit("No se encontró ffprobe para medir la duración del audio.")
    res = subprocess.run(
        [
            ffprobe, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            audio_path,
        ],
        capture_output=True, text=True, timeout=15,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise SystemExit(f"No se pudo leer duración de audio: {res.stderr}")
    return float(res.stdout.strip())


async def _edge_tts_generate(text, audio_path, voice, rate):
    import edge_tts

    try:
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, boundary="WordBoundary")
    except TypeError:
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    word_timings = []
    with open(audio_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start_sec = chunk["offset"] / 10_000_000.0
                dur_sec = chunk["duration"] / 10_000_000.0
                word_timings.append({
                    "text": chunk["text"],
                    "start": start_sec,
                    "end": start_sec + dur_sec,
                })
    return word_timings


def synthesize_voiceover(script_text, audio_path, voice=DEFAULT_TTS_VOICE, rate=DEFAULT_TTS_RATE):
    """Genera audio hablado en español con edge-tts (neural) y fallback a gTTS."""
    clean_script = re.sub(r"\s+", " ", script_text).strip()
    word_timings = []
    provider = "edge-tts"

    try:
        word_timings = asyncio.run(_edge_tts_generate(clean_script, audio_path, voice, rate))
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) < 4000:
            raise RuntimeError("Audio generado vacío")
        print(f"[INFO] Voz neural generada con edge-tts ({voice}), palabras sincronizadas: {len(word_timings)}")
    except Exception as e:
        print(f"[WARN] edge-tts falló ({e}), usando fallback gTTS...", file=sys.stderr)
        provider = "gTTS"
        from gtts import gTTS

        tts = gTTS(text=clean_script, lang="es", tld="com.mx", slow=False)
        tts.save(audio_path)
        word_timings = []

    duration = probe_audio_duration(audio_path)
    if not word_timings:
        words = clean_script.split()
        if words:
            step = duration / len(words)
            for idx, w in enumerate(words):
                word_timings.append({
                    "text": w,
                    "start": idx * step,
                    "end": (idx + 1) * step,
                })
    return duration, word_timings, provider


def _format_ass_time(sec):
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(text):
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def build_ass_subtitles(word_timings, ass_path, words_per_chunk=4):
    """Genera subtítulos ASS grandes en zona segura móvil (encima de la UI de Reels)."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Montserrat,62,&H00FFFFFF,&H006173FF,&H0012121A,&H9612121A,-1,0,0,0,100,100,0,0,1,5,2,2,70,70,390,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    i = 0
    n = len(word_timings)
    while i < n:
        chunk = word_timings[i : i + words_per_chunk]
        text = " ".join(w["text"] for w in chunk).strip()
        start = chunk[0]["start"]
        end = chunk[-1]["end"]
        if i + words_per_chunk < n:
            next_start = word_timings[i + words_per_chunk]["start"]
            end = min(max(end + 0.08, start + 0.35), next_start)
        else:
            end = max(end + 0.25, start + 0.45)
        lines.append(
            f"Dialogue: 0,{_format_ass_time(start)},{_format_ass_time(end)},Default,,0,0,0,,{_escape_ass(text.upper())}\n"
        )
        i += words_per_chunk

    with open(ass_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return ass_path


def download_scene_photos(decision, section, out_dir):
    """Descarga hasta 3 fotos reales distintas para las escenas del Reel."""
    scene_queries = decision.get("scene_queries") or []
    if isinstance(scene_queries, str):
        scene_queries = [scene_queries]
    scene_queries = [q.strip() for q in scene_queries if isinstance(q, str) and q.strip()]
    wiki_subject = (decision.get("wiki_subject") or "").strip()

    fallbacks = base.SECTION_PHOTO_FALLBACKS.get(section, ["city skyline dusk", "world news studio"])
    all_queries = list(scene_queries) + list(fallbacks)

    photo_paths = []
    credits = []
    used_credits = set()

    for idx in range(3):
        dest = os.path.join(out_dir, f"scene_{idx + 1}.jpg")
        if os.path.exists(dest):
            os.remove(dest)
        cr = None

        # Escena 1: intentar primero wiki_subject si existe
        if idx == 0 and wiki_subject:
            cr = base.download_wikipedia_pageimage(wiki_subject, dest)

        if not cr:
            q_list = all_queries[idx:] + all_queries[:idx]
            for q in q_list:
                for fn in (
                    base.download_unsplash_photo,
                    base.download_pixabay_photo,
                    base.download_pexels_photo,
                ):
                    cand_cr = fn(q, dest)
                    if cand_cr and cand_cr not in used_credits:
                        cr = cand_cr
                        break
                if cr:
                    break
                cand_cr = base.download_best_commons_photo(q, dest)
                if cand_cr and cand_cr not in used_credits:
                    cr = cand_cr
                    break

        if cr and os.path.exists(dest) and os.path.getsize(dest) >= 15000:
            photo_paths.append(dest)
            credits.append(cr)
            used_credits.add(cr)

    if not photo_paths:
        raise SystemExit("No se pudo descargar ninguna foto real para renderizar el Reel.")

    # Si solo se consiguieron 1 o 2 fotos distintas, duplicar para mantener 3 cortes suaves
    while len(photo_paths) < 3:
        photo_paths.append(photo_paths[-1])

    return photo_paths, credits


def _escape_drawtext(text):
    return (
        text.replace("\\", r"\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("%", r"\%")
    )


def render_reel_mp4(photo_paths, audio_path, ass_path, out_mp4, section, is_breaking, title_lines, audio_duration):
    """Renderiza MP4 1080x1920 @ 30fps (H.264 4:2:0 + AAC 48kHz estéreo) con Ken Burns y branding."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("No se encontró ffmpeg en el sistema.")

    total_duration = min(MAX_DURATION_SEC, max(MIN_DURATION_SEC, audio_duration + 0.8))
    scene_count = len(photo_paths)
    scene_dur = total_duration / scene_count
    scene_frames = max(30, int(round(scene_dur * REEL_FPS)))

    font_extrabold = os.path.join(FONTS_DIR, "Montserrat-ExtraBold.ttf")
    font_black = os.path.join(FONTS_DIR, "Montserrat-Black.ttf")
    if not os.path.exists(font_extrabold):
        font_extrabold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if not os.path.exists(font_black):
        font_black = font_extrabold

    # Construir 3 clips animados con efecto Ken Burns (zoom-in / zoom-out alternado)
    filter_parts = []
    concat_inputs = []
    for idx in range(scene_count):
        if idx % 2 == 0:
            z_expr = "min(zoom+0.0009,1.15)"
        else:
            z_expr = "if(eq(on,1),1.15,max(zoom-0.0009,1.0))"
        filter_parts.append(
            f"[{idx}:v]scale=1400:2488:force_original_aspect_ratio=increase,"
            f"crop=1400:2488,setsar=1,"
            f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={scene_frames}:s={REEL_WIDTH}x{REEL_HEIGHT}:fps={REEL_FPS},"
            f"format=yuv420p[v{idx}]"
        )
        concat_inputs.append(f"[v{idx}]")

    badge_bg = "0xE03E2D@0.95" if is_breaking else "0x12121A@0.88"
    badge_text = _escape_drawtext(section.upper()[:22])
    brand_text = _escape_drawtext("EL OTRO TITULAR")

    # Bandas oscuras superior e inferior + etiqueta de sección + titular fijo superior + subtítulos ASS
    ass_escaped = ass_path.replace("\\", "/").replace(":", r"\:")
    fonts_escaped = FONTS_DIR.replace("\\", "/").replace(":", r"\:")

    overlay_chain = (
        f"{''.join(concat_inputs)}concat=n={scene_count}:v=1:a=0[vcat];"
        f"[vcat]"
        f"drawbox=x=0:y=0:w=1080:h=460:color=0x12121A@0.62:t=fill,"
        f"drawbox=x=0:y=1300:w=1080:h=620:color=0x12121A@0.72:t=fill,"
        f"drawbox=x=60:y=115:w=420:h=72:color={badge_bg}:t=fill,"
        f"drawbox=x=60:y=115:w=420:h=72:color=0xFF7361@1.0:t=4,"
        f"drawtext=fontfile='{font_extrabold}':text='{badge_text}':fontcolor=white:fontsize=30:x=88:y=136,"
        f"drawbox=x=60:y=1680:w=960:h=6:color=0xFF7361@1.0:t=fill,"
        f"drawtext=fontfile='{font_extrabold}':text='{brand_text}':fontcolor=white:fontsize=34:x=(w-text_w)/2:y=1715"
    )

    # Titular corto en la parte superior (2 líneas máx)
    clean_titles = [l.strip().upper() for l in (title_lines or []) if l and l.strip()][:2]
    y_pos = 225
    for idx_line, line_txt in enumerate(clean_titles):
        color = "0xFF7361" if idx_line == 1 else "white"
        overlay_chain += (
            f",drawtext=fontfile='{font_black}':text='{_escape_drawtext(line_txt)}':"
            f"fontcolor={color}:fontsize=54:x=(w-text_w)/2:y={y_pos}:"
            f"shadowcolor=0x000000@0.8:shadowx=0:shadowy=4"
        )
        y_pos += 66

    overlay_chain += f",ass='{ass_escaped}':fontsdir='{fonts_escaped}',format=yuv420p[vout]"
    full_filter = ";".join(filter_parts) + ";" + overlay_chain

    cmd = [ffmpeg, "-y"]
    for p in photo_paths:
        cmd.extend(["-loop", "1", "-t", f"{scene_dur:.2f}", "-i", p])
    cmd.extend(["-i", audio_path])
    cmd.extend([
        "-filter_complex", full_filter,
        "-map", "[vout]",
        "-map", f"{scene_count}:a:0",
        "-t", f"{total_duration:.2f}",
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "21",
        "-r", str(REEL_FPS),
        "-g", str(REEL_FPS * 2),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "160k",
        "-ar", "48000",
        "-ac", "2",
        "-af", "apad",
        "-movflags", "+faststart",
        out_mp4,
    ])

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if res.returncode != 0 or not os.path.exists(out_mp4):
        raise SystemExit(f"Falló ffmpeg al renderizar el Reel (rc={res.returncode}):\n{res.stderr[-1500:]}")
    return total_duration


def main():
    parser = argparse.ArgumentParser(description="Genera y publica Reels automáticos 9:16 para El Otro Titular.")
    parser.add_argument("--dry-run", action="store_true", help="Genera el Reel MP4 local sin subir a Facebook.")
    parser.add_argument("--force", action="store_true", help="Ignora el intervalo mínimo de 3 horas entre videos.")
    parser.add_argument(
        "--state",
        choices=["draft", "published"],
        default=os.environ.get("VIDEO_PUBLISH_STATE", "draft"),
        help="Estado en Meta Business Suite: draft (borrador) o published.",
    )
    args = parser.parse_args()

    api_key = base.get_config("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Falta GEMINI_API_KEY en variables de entorno o en .env")

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    video_history = load_video_history()
    mins_since = get_minutes_since_last_video(video_history, now_utc)

    if not args.force and not args.dry_run and mins_since is not None and mins_since < VIDEO_INTERVAL_MINUTES:
        print(f"[INFO] Enfriamiento de video activo: último Reel hace {mins_since:.1f} min (< {VIDEO_INTERVAL_MINUTES} min). Omitiendo.")
        return

    items = base.fetch_rss_items(now_utc)
    print(f"[INFO] Artículos recopilados para video: {len(items)}")
    if len(items) < 2:
        print("Sin video en este turno (muy pocos artículos RSS)")
        return

    decision = call_gemini_reel_editor(api_key, items, video_history)
    if not decision.get("has_video"):
        print(f"Sin video en este turno ({decision.get('reason', 'sin noticia apta')})")
        return

    by_id = {it["id"]: it for it in items}
    chosen_raw = [by_id[i] for i in decision.get("source_ids", []) if i in by_id]
    chosen = base.dedupe_by_brand(chosen_raw)
    if not chosen:
        print("Sin video en este turno (source_ids inválidos)")
        return

    news_type = (decision.get("news_type") or "general").strip().lower()
    if news_type == "breaking" and len(chosen) < 2:
        news_type = "general"
    is_breaking = (news_type == "breaking")
    section = "ÚLTIMA HORA" if is_breaking else (decision.get("section") or "MUNDO").strip().upper()
    if not is_breaking and section not in base.VALID_GENERAL_SECTIONS:
        section = "MUNDO"

    topic_key = (decision.get("topic_key") or "").strip().lower()
    if topic_key and any(h.get("topic_key", "").lower() == topic_key for h in video_history.get("published", [])):
        print(f"Sin video en este turno (topic_key ya usado en video: {topic_key})")
        return

    os.makedirs(OUT_VIDEO_DIR, exist_ok=True)
    audio_path = os.path.join(OUT_VIDEO_DIR, "voice.mp3")
    ass_path = os.path.join(OUT_VIDEO_DIR, "subtitles.ass")
    mp4_path = os.path.join(OUT_VIDEO_DIR, "reel.mp4")

    voice = base.get_config("REEL_TTS_VOICE", DEFAULT_TTS_VOICE)
    rate = base.get_config("REEL_TTS_RATE", DEFAULT_TTS_RATE)
    script_text = decision["narration_script"].strip()
    audio_dur, word_timings, tts_provider = synthesize_voiceover(script_text, audio_path, voice=voice, rate=rate)
    build_ass_subtitles(word_timings, ass_path)

    photo_paths, photo_credits = download_scene_photos(decision, section, OUT_VIDEO_DIR)
    headline = decision["headline"].strip()
    title_lines = decision.get("top_title_lines") or [headline[:28]]

    total_dur = render_reel_mp4(
        photo_paths=photo_paths,
        audio_path=audio_path,
        ass_path=ass_path,
        out_mp4=mp4_path,
        section=section,
        is_breaking=is_breaking,
        title_lines=title_lines,
        audio_duration=audio_dur,
    )
    print(f"[INFO] Reel renderizado: {mp4_path} ({total_dur:.1f}s, {os.path.getsize(mp4_path)} bytes, TTS={tts_provider})")

    caption_text = (decision.get("caption") or headline).strip()
    sources_to_cite = chosen[:2]
    header_label = "Fuentes verificadas:" if len(sources_to_cite) > 1 else "Fuente verificada:"
    comment_lines = [header_label]
    for src in sources_to_cite:
        comment_lines.append(f"- {src['source']} ({src['published_hn']}): {src['url']}")
    if photo_credits:
        comment_lines.append("Créditos visuales: " + " | ".join(photo_credits[:3]))
    comment_text = "\n".join(comment_lines)

    desc_file = os.path.join(OUT_VIDEO_DIR, "caption.txt")
    cmt_file = os.path.join(OUT_VIDEO_DIR, "comment.txt")
    with open(desc_file, "w", encoding="utf-8") as f:
        f.write(caption_text + "\n")
    with open(cmt_file, "w", encoding="utf-8") as f:
        f.write(comment_text + "\n")

    print(f"=== REEL GENERADO [{section} | {news_type} | state={args.state}] ===")
    print(f"Titular: {headline}")
    print(f"Guion: {script_text}")
    print(f"\nDescripción:\n{caption_text}")
    print(f"\nComentario:\n{comment_text}")

    if args.dry_run:
        print(f"[DRY-RUN] Reel listo en: {mp4_path}")
        return

    pub_script = os.path.join(BASE_DIR, "publish_facebook_video.py")
    cmd = [
        sys.executable, pub_script,
        "--mode", "reel",
        "--video", mp4_path,
        "--title", headline,
        "--description-file", desc_file,
        "--comment-file", cmt_file,
        "--state", args.state,
        "--wait-ready",
    ]
    pub_res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if pub_res.returncode != 0:
        raise SystemExit(f"Falló publicación de Reel en Facebook:\n{pub_res.stderr}\n{pub_res.stdout}")

    print(pub_res.stdout)
    pub_json = json.loads(pub_res.stdout)
    video_history.setdefault("published", []).append({
        "date_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "headline": headline,
        "topic_key": topic_key,
        "news_type": news_type,
        "section": section,
        "state": args.state,
        "video_id": pub_json.get("video_id", ""),
        "post_id": pub_json.get("post_id") or "",
    })
    save_video_history(video_history)


if __name__ == "__main__":
    main()
