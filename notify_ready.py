"""Notificador opcional y gratuito (Telegram) cuando un nuevo activo queda listo en Google Drive.

Solo se activa si existen los secrets TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID.
Usa únicamente librería estándar de Python (urllib) y nunca falla el flujo si no está configurado.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request


def is_telegram_configured() -> bool:
    return bool(
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        and os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    )


def format_ready_message(
    channel_name: str,
    media_kind: str,
    title: str,
    drive_url: str,
    caption: str,
    comment: str = "",
) -> str:
    icon = "🎬" if media_kind.lower() == "reel" else "🖼️"
    kind_label = "REEL NUEVO" if media_kind.lower() == "reel" else "TARJETA NUEVA"
    parts = [
        f"{icon} {kind_label} — {channel_name}",
        f"📌 {title.strip()}",
    ]
    if drive_url:
        parts.append(f"🔗 Drive: {drive_url.strip()}")
    if caption:
        parts.append("\n📋 COPY LISTO:\n" + caption.strip())
    if comment:
        parts.append("\n💬 PRIMER COMENTARIO:\n" + comment.strip())
    text = "\n".join(parts)
    if len(text) > 3950:
        text = text[:3940].rstrip() + "\n…"
    return text


def notify_if_configured(
    channel_name: str,
    media_kind: str,
    title: str,
    drive_url: str,
    caption: str,
    comment: str = "",
    timeout: int = 15,
) -> dict | None:
    if not is_telegram_configured():
        return None
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat_id = os.environ["TELEGRAM_CHAT_ID"].strip()
    text = format_ready_message(channel_name, media_kind, title, drive_url, caption, comment)
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": False,
    }
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        print(f"[INFO] Aviso enviado por Telegram ({channel_name} | {media_kind}).")
        return data
    except Exception as e:
        print(f"[WARN] Aviso Telegram falló (el archivo SÍ quedó en Drive): {e}", file=sys.stderr)
        return None
