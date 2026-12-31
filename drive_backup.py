"""Respaldo automático a Google Drive (API v3, 100% stdlib, subida resumible).

Diseñado para aprovechar el espacio personal de Google Drive (p. ej. Google One 20 TB)
desde GitHub Actions sin depender de cuentas de servicio (que no tienen cuota en Mi Unidad).

Variables de entorno requeridas para activar el respaldo automático:
- GDRIVE_CLIENT_ID
- GDRIVE_CLIENT_SECRET
- GDRIVE_REFRESH_TOKEN

Si alguna de estas variables falta, el módulo omite el respaldo de forma segura
sin interrumpir la publicación en Facebook.
"""

from __future__ import annotations

import argparse
import datetime
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_RESUMABLE_UPLOAD_URL = (
    "https://www.googleapis.com/upload/drive/v3/files"
    "?uploadType=resumable&fields=id,name,webViewLink"
)
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB (múltiplo de 256 KiB requerido por Google Drive)
USER_AGENT = "Productora-DriveBackup/1.0 (+https://github.com)"


def _read_env_var(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def is_configured() -> bool:
    return bool(
        _read_env_var("GDRIVE_CLIENT_ID")
        and _read_env_var("GDRIVE_CLIENT_SECRET")
        and _read_env_var("GDRIVE_REFRESH_TOKEN")
    )


def get_access_token(
    client_id: str | None = None,
    client_secret: str | None = None,
    refresh_token: str | None = None,
    timeout: int = 30,
) -> str:
    cid = (client_id or _read_env_var("GDRIVE_CLIENT_ID")).strip()
    csec = (client_secret or _read_env_var("GDRIVE_CLIENT_SECRET")).strip()
    rtok = (refresh_token or _read_env_var("GDRIVE_REFRESH_TOKEN")).strip()
    if not (cid and csec and rtok):
        raise ValueError(
            "Faltan GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET o GDRIVE_REFRESH_TOKEN."
        )

    body = urllib.parse.urlencode(
        {
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": rtok,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        OAUTH_TOKEN_URL,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = (data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError(f"OAuth no devolvió access_token: {data}")
    return token


def guess_mime_type(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    explicit = {
        ".mp4": "video/mp4",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".txt": "text/plain; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
    }
    if ext in explicit:
        return explicit[ext]
    guessed, _ = mimetypes.guess_type(file_path)
    return guessed or "application/octet-stream"


def build_dated_filename(topic_key: str, ext: str, now_utc: datetime.datetime | None = None) -> str:
    dt = now_utc or datetime.datetime.now(datetime.timezone.utc)
    stamp = dt.strftime("%Y-%m-%d_%H%M")
    slug = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in (topic_key or "item").lower())
    slug = "-".join(part for part in slug.split("-") if part)[:60] or "item"
    ext_clean = ext if ext.startswith(".") else f".{ext}"
    return f"{stamp}_{slug}{ext_clean}"


def upload_file(
    file_path: str,
    folder_id: str,
    filename: str | None = None,
    mime_type: str | None = None,
    access_token: str | None = None,
    timeout: int = 120,
) -> dict:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Archivo no encontrado para respaldar en Drive: {file_path}")
    if not folder_id:
        raise ValueError("Se requiere folder_id para subir a Google Drive.")

    token = access_token or get_access_token(timeout=30)
    target_name = filename or os.path.basename(file_path)
    ctype = mime_type or guess_mime_type(file_path)
    total_size = os.path.getsize(file_path)

    meta = {"name": target_name, "parents": [folder_id]}
    init_req = urllib.request.Request(
        DRIVE_RESUMABLE_UPLOAD_URL,
        data=json.dumps(meta, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": ctype,
            "X-Upload-Content-Length": str(total_size),
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(init_req, timeout=30) as init_resp:
        upload_uri = init_resp.headers.get("Location")
    if not upload_uri:
        raise RuntimeError("Google Drive no devolvió cabecera Location para subida resumible.")

    if total_size == 0:
        put_req = urllib.request.Request(
            upload_uri,
            data=b"",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": ctype,
                "Content-Length": "0",
                "User-Agent": USER_AGENT,
            },
            method="PUT",
        )
        with urllib.request.urlopen(put_req, timeout=timeout) as put_resp:
            return json.loads(put_resp.read().decode("utf-8"))

    with open(file_path, "rb") as f:
        offset = 0
        while offset < total_size:
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            end = offset + len(chunk) - 1
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": ctype,
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {offset}-{end}/{total_size}",
                "User-Agent": USER_AGENT,
            }
            put_req = urllib.request.Request(upload_uri, data=chunk, headers=headers, method="PUT")
            try:
                with urllib.request.urlopen(put_req, timeout=timeout) as put_resp:
                    raw = put_resp.read().decode("utf-8").strip()
                    if put_resp.status in (200, 201) and raw:
                        return json.loads(raw)
            except urllib.error.HTTPError as e:
                if e.code == 308:
                    # Resume Incomplete: continuar con el siguiente bloque
                    offset = end + 1
                    continue
                err_body = e.read().decode("utf-8", errors="replace")[:500]
                raise RuntimeError(f"Error Drive HTTP {e.code}: {err_body}") from e
            offset = end + 1

    raise RuntimeError("La subida resumible a Google Drive terminó sin respuesta final.")


def backup_asset_safe(
    file_path: str,
    folder_id: str,
    filename: str | None = None,
    mime_type: str | None = None,
) -> dict | None:
    """Sube un archivo a Drive si hay credenciales configuradas; nunca detiene el flujo si falla."""
    if not folder_id:
        print("[INFO] Respaldo Google Drive omitido (sin folder_id configurado).")
        return None
    if not is_configured():
        print("[INFO] Respaldo Google Drive omitido (faltan secrets GDRIVE_CLIENT_ID / GDRIVE_CLIENT_SECRET / GDRIVE_REFRESH_TOKEN).")
        return None
    try:
        res = upload_file(file_path, folder_id=folder_id, filename=filename, mime_type=mime_type)
        print(
            f"[INFO] Respaldado en Google Drive: {res.get('name')} "
            f"(id={res.get('id')}, url={res.get('webViewLink', '')})"
        )
        return res
    except Exception as e:
        print(f"[WARN] No se pudo respaldar {os.path.basename(file_path)} en Google Drive: {e}", file=sys.stderr)
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Sube un archivo a Google Drive usando OAuth2 Refresh Token.")
    parser.add_argument("--file", required=True, help="Ruta local del archivo a subir.")
    parser.add_argument("--folder-id", required=True, help="ID de la carpeta destino en Google Drive.")
    parser.add_argument("--name", default=None, help="Nombre opcional en Google Drive.")
    args = parser.parse_args()

    res = upload_file(args.file, folder_id=args.folder_id, filename=args.name)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
