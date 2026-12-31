"""Puente de publicación pública vía Make.com Webhook + Google Drive.

Flujo:
1. El bot sube la tarjeta (.png) o el Reel (.mp4) a Google Drive (aprovechando los 20 TB)
   y obtiene `drive_file_id`.
2. Este módulo envía un POST JSON liviano (< 2 KB) al Custom Webhook de Make.com con:
   - channel: identificador del canal ('el-otro-titular' o 'archivo-del-futbol')
   - media_type: 'photo' o 'reel'
   - drive_file_id: ID del archivo en Google Drive para que Make lo descargue con 'Google Drive: Download a File'
   - drive_url: enlace webViewLink en Drive
   - filename: nombre del archivo
   - title: titular (para Reels)
   - message: texto principal / descripción + hashtags para Facebook
   - comment: primer comentario con fuentes verificadas y créditos
   - section / topic_key / publish_state

Como la app de Facebook Pages de Make.com está verificada y en modo Live por Meta,
las publicaciones y Reels salen 100% PÚBLICOS para cualquier cuenta sin requerir
Verificación de Negocio ni App Review propios.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request

USER_AGENT = "Productora-MakeBridge/1.0 (+https://github.com)"


def get_webhook_url() -> str:
    return (os.environ.get("MAKE_WEBHOOK_URL") or "").strip()


def is_make_enabled() -> bool:
    return bool(get_webhook_url())


def send_to_make(
    webhook_url: str,
    payload: dict,
    webhook_secret: str = "",
    timeout: int = 45,
    retries: int = 2,
) -> dict:
    url = (webhook_url or "").strip()
    if not url:
        raise ValueError("Falta MAKE_WEBHOOK_URL para enviar a Make.com.")
    if not payload.get("drive_file_id"):
        raise ValueError(
            "Se requiere drive_file_id para publicar vía Make.com. "
            "Verifica que GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET y GDRIVE_REFRESH_TOKEN estén configurados."
        )

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": USER_AGENT,
    }
    secret = (webhook_secret or os.environ.get("MAKE_WEBHOOK_SECRET") or "").strip()
    if secret:
        headers["X-Webhook-Secret"] = secret

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                status = getattr(resp, "status", 200)
                parsed = None
                if raw.startswith("{") or raw.startswith("["):
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        parsed = None
                return {
                    "ok": True,
                    "status": status,
                    "response": parsed if parsed is not None else raw,
                    "drive_file_id": payload["drive_file_id"],
                    "media_type": payload.get("media_type"),
                    "channel": payload.get("channel"),
                }
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:500]
            last_err = f"HTTP {e.code}: {body}"
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(3 * attempt)
                continue
            raise RuntimeError(f"Make.com rechazó el webhook ({last_err})") from e
        except Exception as e:
            last_err = str(e)
            if attempt < retries:
                time.sleep(3 * attempt)
                continue
            raise RuntimeError(f"Falló la llamada a Make.com ({last_err})") from e

    raise RuntimeError(f"Falló la llamada a Make.com ({last_err})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Envía una tarjeta o Reel respaldado en Drive al webhook de Make.com.")
    parser.add_argument("--channel", required=True)
    parser.add_argument("--media-type", choices=["photo", "reel"], required=True)
    parser.add_argument("--drive-file-id", required=True)
    parser.add_argument("--drive-url", default="")
    parser.add_argument("--filename", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--message-file", required=True)
    parser.add_argument("--comment-file", default="")
    parser.add_argument("--section", default="")
    parser.add_argument("--topic-key", default="")
    parser.add_argument("--state", default="published")
    args = parser.parse_args()

    with open(args.message_file, "r", encoding="utf-8") as f:
        message = f.read().strip()
    comment = ""
    if args.comment_file and os.path.exists(args.comment_file):
        with open(args.comment_file, "r", encoding="utf-8") as f:
            comment = f.read().strip()

    payload = {
        "channel": args.channel,
        "media_type": args.media_type,
        "drive_file_id": args.drive_file_id,
        "drive_url": args.drive_url,
        "filename": args.filename,
        "title": args.title,
        "message": message,
        "comment": comment,
        "section": args.section,
        "topic_key": args.topic_key,
        "publish_state": args.state,
    }
    res = send_to_make(get_webhook_url(), payload)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
