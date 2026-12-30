"""Publica una imagen PNG + texto (+ primer comentario opcional con fuentes) en la página de Facebook 'El Otro Titular' vía Meta Graph API."""
import argparse
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

GRAPH_VERSION = "v27.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")


def load_env(path):
    data = {}
    if not os.path.exists(path):
        return data
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def verify_page(page_id, token, expected_name):
    qs = urllib.parse.urlencode({"fields": "id,name", "access_token": token})
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{page_id}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": "ElOtroTitular-Publisher/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            info = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Error al verificar página (HTTP {e.code}): {e.read().decode('utf-8', 'replace')}")

    actual_name = info.get("name", "")
    if expected_name and actual_name.strip().lower() != expected_name.strip().lower():
        raise SystemExit(
            f"BLOQUEO DE SEGURIDAD: El token apunta a '{actual_name}', no a '{expected_name}'. Abortado."
        )
    return info


def build_multipart(fields, file_field, file_path):
    boundary = f"----ElOtroTitular{uuid.uuid4().hex}"
    body = bytearray()

    for key, val in fields.items():
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        body.extend(str(val).encode("utf-8"))
        body.extend(b"\r\n")

    filename = os.path.basename(file_path)
    ctype = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    with open(file_path, "rb") as f:
        file_bytes = f.read()

    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    body.extend(f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"))
    body.extend(file_bytes)
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("utf-8"))

    return bytes(body), f"multipart/form-data; boundary={boundary}"


def post_photo(page_id, token, image_path, message, published=True):
    # Paso 1: subir la imagen como objeto no publicado para obtener media_fbid
    fields = {
        "published": "false",
        "access_token": token,
    }
    body, content_type = build_multipart(fields, "source", image_path)
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{page_id}/photos"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": content_type,
            "User-Agent": "ElOtroTitular-Publisher/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            photo_res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Error al subir foto (HTTP {e.code}): {e.read().decode('utf-8', 'replace')}")

    photo_id = photo_res.get("id")
    if not photo_id:
        raise SystemExit(f"Meta no devolvió photo_id: {photo_res}")

    if not published:
        return {"id": photo_id, "post_id": photo_id}

    # Paso 2: crear publicación nativa en el feed principal (/feed) adjuntando la foto
    feed_data = urllib.parse.urlencode({
        "message": message,
        "attached_media[0]": json.dumps({"media_fbid": photo_id}),
        "published": "true",
        "access_token": token,
    }).encode("utf-8")
    feed_url = f"https://graph.facebook.com/{GRAPH_VERSION}/{page_id}/feed"
    req2 = urllib.request.Request(
        feed_url,
        data=feed_data,
        headers={"User-Agent": "ElOtroTitular-Publisher/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req2, timeout=30) as r2:
            feed_res = json.loads(r2.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Error al publicar en el feed (HTTP {e.code}): {e.read().decode('utf-8', 'replace')}")

    return {"id": photo_id, "post_id": feed_res.get("id")}


def post_comment(post_id, token, comment_text):
    data = urllib.parse.urlencode({
        "message": comment_text,
        "access_token": token,
    }).encode("utf-8")
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{post_id}/comments"
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "ElOtroTitular-Publisher/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')}"}


def main():
    parser = argparse.ArgumentParser(description="Publica en El Otro Titular vía Meta Graph API.")
    parser.add_argument("--image", required=True, help="Ruta absoluta a la imagen PNG/JPG.")
    parser.add_argument("--message-file", required=True, help="Archivo UTF-8 con el texto de la publicación.")
    parser.add_argument("--comment-file", help="Archivo UTF-8 opcional con el primer comentario (fuentes).")
    parser.add_argument("--draft", action="store_true", help="Subir sin publicar (published=false).")
    args = parser.parse_args()

    env = load_env(ENV_PATH)
    page_id = os.environ.get("FB_PAGE_ID") or env.get("FB_PAGE_ID", "")
    token = os.environ.get("FB_PAGE_ACCESS_TOKEN") or env.get("FB_PAGE_ACCESS_TOKEN", "")
    expected_name = os.environ.get("FB_EXPECTED_PAGE_NAME") or env.get("FB_EXPECTED_PAGE_NAME", "El Otro Titular")

    if not page_id or not token:
        raise SystemExit(f"Faltan FB_PAGE_ID o FB_PAGE_ACCESS_TOKEN en {ENV_PATH}. Ejecuta exchange_token.py primero.")
    if not os.path.exists(args.image):
        raise SystemExit(f"No se encontró la imagen: {args.image}")
    if not os.path.exists(args.message_file):
        raise SystemExit(f"No se encontró el archivo de texto: {args.message_file}")

    page_info = verify_page(page_id, token, expected_name)
    with open(args.message_file, "r", encoding="utf-8") as f:
        message = f.read().strip()

    res = post_photo(page_id, token, args.image, message, published=not args.draft)
    post_id = res.get("post_id") or res.get("id")
    output = {
        "status": "draft" if args.draft else "published",
        "page": page_info.get("name"),
        "photo_id": res.get("id"),
        "post_id": post_id,
    }

    if args.comment_file and not args.draft and post_id and os.path.exists(args.comment_file):
        with open(args.comment_file, "r", encoding="utf-8") as f:
            comment_text = f.read().strip()
        if comment_text:
            output["first_comment"] = post_comment(post_id, token, comment_text)

    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
