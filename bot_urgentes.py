"""Bot 24/7 en la nube para 'El Otro Titular' ($0 costo).

Flujo:
1. Lee feeds RSS de medios serios independientes (últimas 6 horas).
2. Usa Gemini API (Free Tier) con filtro estricto de alto impacto + memoria anti-repetición (history.json).
3. Genera la tarjeta 1080x1350 estilo 70/30 aprobado (foto libre de Wikimedia Commons + inset opcional, o arte editorial oscuro) con Montserrat local y Chrome/Chromium headless.
4. Publica directamente en la página de Facebook 'El Otro Titular' vía Meta Graph API y agrega el primer comentario con las 2 fuentes verificadas (y crédito fotográfico si aplica).
"""
import argparse
import datetime
import email.utils
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
HISTORY_PATH = os.path.join(BASE_DIR, "history.json")
OUT_DIR = os.path.join(BASE_DIR, "out")

HONDURAS_TZ = datetime.timezone(datetime.timedelta(hours=-6))
MAX_AGE_HOURS = 6

MESES_ES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

FEEDS = [
    ("BBC Mundo", "https://feeds.bbci.co.uk/mundo/rss.xml"),
    ("DW Español", "https://rss.dw.com/xml/rss-sp-all"),
    ("France 24 Español", "https://www.france24.com/es/rss"),
    ("El País Internacional", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/internacional/portada"),
    ("El País América", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/america/portada"),
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("BBC Latin America", "https://feeds.bbci.co.uk/news/world/latin_america/rss.xml"),
    ("The Guardian", "https://www.theguardian.com/world/rss"),
    ("Kyiv Post", "https://www.kyivpost.com/feed"),
    ("Xataka México", "https://www.xataka.com.mx/feedburner.xml"),
    ("CNBC", "https://www.cnbc.com/id/19854910/device/rss/rss.html"),
    ("SiliconANGLE", "https://siliconangle.com/feed/"),
]

USER_AGENT = "ElOtroTitular-Bot/1.0 (+https://github.com)"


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


def get_config(key, default=""):
    env = load_env(ENV_PATH)
    return os.environ.get(key) or env.get(key, default)


def format_honduras_time(dt_utc):
    local = dt_utc.astimezone(HONDURAS_TZ)
    hour24 = local.hour
    ampm = "a. m." if hour24 < 12 else "p. m."
    hour12 = hour24 % 12
    if hour12 == 0:
        hour12 = 12
    return f"{local.day} de {MESES_ES[local.month]} de {local.year}, {hour12}:{local.minute:02d} {ampm}, hora de Honduras"


def clean_text(raw):
    if not raw:
        return ""
    txt = re.sub(r"<[^>]+>", " ", raw)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def fetch_rss_items(now_utc):
    cutoff = now_utc - datetime.timedelta(hours=MAX_AGE_HOURS)
    items = []
    seen_urls = set()

    for source_name, feed_url in FEEDS:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=12) as r:
                xml_bytes = r.read()
            root = ET.fromstring(xml_bytes)
        except Exception as e:
            print(f"[WARN] Feed falló ({source_name}): {e}", file=sys.stderr)
            continue

        for entry in root.findall(".//item")[:15]:
            pub_raw = entry.findtext("pubDate", "").strip()
            title = clean_text(entry.findtext("title", ""))
            desc = clean_text(entry.findtext("description", ""))
            link = (entry.findtext("link", "") or "").strip()
            if not title or not link or not pub_raw:
                continue
            # Normalizar query params de tracking en URLs
            if "?at_medium=" in link:
                link = link.split("?at_medium=", 1)[0]
            if "?maca=" in link:
                link = link.split("?maca=", 1)[0]
            if link in seen_urls:
                continue

            try:
                dt = email.utils.parsedate_to_datetime(pub_raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                dt_utc = dt.astimezone(datetime.timezone.utc)
            except Exception:
                continue

            if dt_utc < cutoff or dt_utc > now_utc + datetime.timedelta(minutes=15):
                continue

            seen_urls.add(link)
            items.append({
                "id": len(items) + 1,
                "source": source_name,
                "title": title,
                "summary": desc[:320],
                "url": link,
                "published_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "published_hn": format_honduras_time(dt_utc),
            })

    items.sort(key=lambda x: x["published_utc"], reverse=True)
    for idx, it in enumerate(items, start=1):
        it["id"] = idx
    return items[:70]


def load_history():
    if not os.path.exists(HISTORY_PATH):
        return {"published": []}
    with open(HISTORY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_history(hist):
    hist["published"] = hist.get("published", [])[-150:]
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)
        f.write("\n")


def pick_gemini_model(api_key):
    forced = get_config("GEMINI_MODEL", "").strip()
    if forced:
        return forced
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    preferred = [
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-2.5-flash",
        "gemini-2.0-flash",
    ]
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "x-goog-api-key": api_key},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            models = json.loads(r.read().decode("utf-8")).get("models", [])
        available = set()
        for m in models:
            if "generateContent" in m.get("supportedGenerationMethods", []):
                name = m.get("name", "").replace("models/", "")
                available.add(name)
        for p in preferred:
            if p in available:
                return p
        for name in sorted(available, reverse=True):
            if "flash" in name and "lite" not in name and "tts" not in name and "image" not in name:
                return name
    except Exception as e:
        print(f"[WARN] No se pudo listar modelos Gemini: {e}", file=sys.stderr)
    return "gemini-3.8-flash"


def call_gemini_editor(api_key, items, history):
    model = pick_gemini_model(api_key)
    print(f"[INFO] Usando modelo Gemini: {model}")

    recent_history = history.get("published", [])[-40:]
    prompt = f"""Eres el editor de urgentes de "El Otro Titular", página de noticias en español para Latinoamérica.

OBJETIVO:
Analiza la lista de noticias reales publicadas en las últimas 6 horas (JSON abajo) y decide si existe UNA noticia de VERDADERO ALTO IMPACTO que:
1. Sea realmente grave o masiva (crisis geopolítica/militar mayor, ataque, emergencia o tragedia grave, golpe/decisión económica, política o tecnológica masiva, o giro nuevo e importante de una crisis).
2. Esté confirmada por AL MENOS 2 MEDIOS INDEPENDIENTES distintos presentes en la lista (Nota: "BBC Mundo", "BBC World" y "BBC Latin America" cuentan como el MISMO medio BBC; "El País Internacional" y "El País América" cuentan como el MISMO medio El País).
3. NO repita ningún tema del historial ya publicado abajo, salvo que exista un hecho nuevo verificado y muy relevante.
4. CERO especulación: usa únicamente hechos presentes en las fuentes de la lista. Si NO hay ninguna noticia que cumpla estrictamente los puntos 1, 2 y 3, responde has_urgent=false. NUNCA publiques relleno, análisis de opinión ni notas menores.

HISTORIAL YA PUBLICADO (NO REPETIR):
{json.dumps(recent_history, ensure_ascii=False)}

NOTICIAS DE LAS ÚLTIMAS 6 HORAS:
{json.dumps(items, ensure_ascii=False)}

RESPONDE ÚNICAMENTE UN OBJETO JSON VÁLIDO (sin markdown ni texto fuera del JSON) con esta estructura exacta:
{{
  "has_urgent": true o false,
  "reason": "motivo breve",
  "topic_key": "slug-corto-en-kebab-case",
  "source_ids": [id_medio_1, id_medio_2],
  "tag_top_left": "ÚLTIMO MOMENTO" o "CIUDAD · PAÍS" (máx 22 caracteres, mayúsculas),
  "headline": "Titular directo de máximo 12 palabras, sin suavizar ni exagerar",
  "card_lines": ["LINEA 1 EN MAYUSCULAS", "LINEA 2 EN MAYUSCULAS", "LINEA 3 EN MAYUSCULAS"],
  "accent_line_index": 1,
  "paragraph_1": "Primer párrafo natural en español (qué pasó, dónde, cuándo; hechos verificados).",
  "paragraph_2": "Segundo párrafo natural en español (contexto verificado + qué está 'Sin confirmar' solo si es dato no verificado y qué 'Falta por saber' para lo que aún no ocurre). ENTRE paragraph_1 y paragraph_2 deben sumar entre 65 y 95 palabras en total.",
  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4"],
  "visual_mode": "photo" o "editorial",
  "wiki_main_query": "título exacto en inglés de Wikipedia para foto real de persona/ciudad/país principal (ej: 'Volodymyr Zelenskyy', 'Havana', 'Kyiv') o vacío si es editorial",
  "wiki_inset_query": "opcional: título en inglés de Wikipedia para un segundo elemento real en círculo flotante o vacío"
}}
"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            resp = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Error Gemini API HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")

    text = resp["candidates"][0]["content"]["parts"][0]["text"].strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    return json.loads(text)


def canonical_brand(source_name):
    s = source_name.lower()
    if "bbc" in s:
        return "bbc"
    if "el país" in s or "el pais" in s:
        return "elpais"
    return s


def download_wiki_photo(query, dest_path):
    if not query or not query.strip():
        return None
    headers = {"User-Agent": "ElOtroTitularBot/1.0 (https://github.com; editorial@elotrotitular)"}

    # 1. Intentar imagen principal de Wikipedia en inglés (rápido y limpio para líderes/ciudades)
    qs = urllib.parse.urlencode({
        "action": "query",
        "titles": query.strip(),
        "redirects": 1,
        "prop": "pageimages|imageinfo",
        "piprop": "thumbnail|name",
        "pithumbsize": 1400,
        "format": "json",
    })
    try:
        req = urllib.request.Request(f"https://en.wikipedia.org/w/api.php?{qs}", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        pages = data.get("query", {}).get("pages", {})
        for page in pages.values():
            thumb = page.get("thumbnail", {}).get("source")
            img_name = page.get("pageimage", "")
            if thumb and not thumb.lower().endswith(".svg.png"):
                req_img = urllib.request.Request(thumb, headers=headers)
                with urllib.request.urlopen(req_img, timeout=20) as ri:
                    with open(dest_path, "wb") as f:
                        f.write(ri.read())
                return f"Wikimedia Commons / Wikipedia ({img_name})" if img_name else "Wikimedia Commons"
    except Exception as e:
        print(f"[WARN] Wikipedia photo falló para '{query}': {e}", file=sys.stderr)

    # 2. Fallback: búsqueda directa en Wikimedia Commons (namespace 6 = File)
    qs2 = urllib.parse.urlencode({
        "action": "query",
        "list": "search",
        "srnamespace": 6,
        "srsearch": query.strip(),
        "srlimit": 5,
        "format": "json",
    })
    try:
        req = urllib.request.Request(f"https://commons.wikimedia.org/w/api.php?{qs2}", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            results = json.loads(r.read().decode("utf-8")).get("query", {}).get("search", [])
        for res in results:
            title = res.get("title", "")
            if not re.search(r"\.(jpe?g|png)$", title, re.I):
                continue
            qs3 = urllib.parse.urlencode({
                "action": "query",
                "titles": title,
                "prop": "imageinfo",
                "iiprop": "url|extmetadata",
                "iiurlwidth": 1400,
                "format": "json",
            })
            req2 = urllib.request.Request(f"https://commons.wikimedia.org/w/api.php?{qs3}", headers=headers)
            with urllib.request.urlopen(req2, timeout=15) as r2:
                pages2 = json.loads(r2.read().decode("utf-8")).get("query", {}).get("pages", {})
            for p2 in pages2.values():
                infos = p2.get("imageinfo", [])
                if not infos:
                    continue
                img_url = infos[0].get("thumburl") or infos[0].get("url")
                meta = infos[0].get("extmetadata", {})
                lic = clean_text(meta.get("LicenseShortName", {}).get("value", "Wikimedia Commons"))
                if img_url:
                    req_img = urllib.request.Request(img_url, headers=headers)
                    with urllib.request.urlopen(req_img, timeout=20) as ri:
                        with open(dest_path, "wb") as f:
                            f.write(ri.read())
                    return f"Wikimedia Commons ({lic})"
    except Exception as e:
        print(f"[WARN] Wikimedia Commons falló para '{query}': {e}", file=sys.stderr)

    return None


def build_card_html(decision, main_photo_name, inset_photo_name):
    tag = html.escape((decision.get("tag_top_left") or "ÚLTIMO MOMENTO").upper())
    lines = decision.get("card_lines") or [decision["headline"].upper()]
    accent_idx = decision.get("accent_line_index", 1)
    if not isinstance(accent_idx, int) or accent_idx < 0 or accent_idx >= len(lines):
        accent_idx = 1 if len(lines) > 1 else 0

    rendered_lines = []
    for i, line in enumerate(lines[:3]):
        esc = html.escape(line.strip().upper())
        if i == accent_idx:
            rendered_lines.append(f'<span class="accent">{esc}</span>')
        else:
            rendered_lines.append(esc)
    headline_html = "<br>".join(rendered_lines)

    max_len = max((len(l) for l in lines[:3]), default=18)
    font_size = 62 if max_len <= 20 else (56 if max_len <= 24 else 50)

    if main_photo_name:
        hero_markup = f'<img class="hero-bg" src="{html.escape(main_photo_name)}" alt="" />'
    else:
        # Arte editorial oscuro 3D-style en SVG (sin texto, sin logos, sin fotos falsas)
        hero_markup = """
        <div class="editorial-hero">
          <svg viewBox="0 0 1080 1080" width="1080" height="1080" xmlns="http://www.w3.org/2000/svg">
            <defs>
              <radialGradient id="glow1" cx="50%" cy="38%" r="45%">
                <stop offset="0%" stop-color="#FF7361" stop-opacity="0.32"/>
                <stop offset="55%" stop-color="#25253A" stop-opacity="0.18"/>
                <stop offset="100%" stop-color="#12121A" stop-opacity="0"/>
              </radialGradient>
              <linearGradient id="beam" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#FF7361" stop-opacity="0.9"/>
                <stop offset="100%" stop-color="#FF7361" stop-opacity="0"/>
              </linearGradient>
            </defs>
            <rect width="1080" height="1080" fill="#12121A"/>
            <g stroke="#FFFFFF" stroke-opacity="0.06" stroke-width="1.5">
              <line x1="0" y1="180" x2="1080" y2="180"/><line x1="0" y1="360" x2="1080" y2="360"/>
              <line x1="0" y1="540" x2="1080" y2="540"/><line x1="0" y1="720" x2="1080" y2="720"/>
              <line x1="180" y1="0" x2="180" y2="1080"/><line x1="360" y1="0" x2="360" y2="1080"/>
              <line x1="540" y1="0" x2="540" y2="1080"/><line x1="720" y1="0" x2="720" y2="1080"/>
              <line x1="900" y1="0" x2="900" y2="1080"/>
            </g>
            <rect width="1080" height="1080" fill="url(#glow1)"/>
            <circle cx="540" cy="430" r="290" fill="none" stroke="#FF7361" stroke-opacity="0.22" stroke-width="3"/>
            <circle cx="540" cy="430" r="200" fill="none" stroke="#FFFFFF" stroke-opacity="0.16" stroke-width="2" stroke-dasharray="10 10"/>
            <circle cx="540" cy="430" r="115" fill="#1B1B29" stroke="#FF7361" stroke-width="5"/>
            <circle cx="540" cy="430" r="32" fill="#FF7361"/>
            <line x1="540" y1="430" x2="980" y2="140" stroke="url(#beam)" stroke-width="6"/>
          </svg>
        </div>
        """

    inset_markup = ""
    if inset_photo_name:
        inset_markup = f"""
        <div class="inset-wrap">
          <img src="{html.escape(inset_photo_name)}" alt="" />
        </div>
        """

    fonts_dir = os.path.join(BASE_DIR, "fonts").replace("\\", "/")
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<style>
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-SemiBold.ttf') format('truetype'); font-weight: 600; }}
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-Bold.ttf') format('truetype'); font-weight: 700; }}
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-ExtraBold.ttf') format('truetype'); font-weight: 800; }}
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-Black.ttf') format('truetype'); font-weight: 900; }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 1080px; height: 1350px; overflow: hidden; background: #12121A; font-family: 'Montserrat', sans-serif; color: #FFFFFF; }}
  .canvas {{ position: relative; width: 1080px; height: 1350px; overflow: hidden; background: #12121A; }}
  .hero-bg, .editorial-hero {{ position: absolute; top: 0; left: 0; width: 1080px; height: 1080px; object-fit: cover; object-position: center 20%; filter: contrast(1.06); }}
  .scrim {{
    position: absolute; inset: 0;
    background: linear-gradient(to bottom,
      rgba(18,18,26,0.25) 0%,
      rgba(18,18,26,0.0) 15%,
      rgba(18,18,26,0.0) 48%,
      rgba(18,18,26,0.74) 63%,
      rgba(18,18,26,0.98) 74%,
      #12121A 80%);
  }}
  .top-left {{ position: absolute; top: 46px; left: 50px; z-index: 6; }}
  .tag {{
    display: inline-flex; align-items: center; gap: 11px;
    background: rgba(18,18,26,0.86); border: 2.5px solid #FF7361; color: #FFFFFF;
    font-size: 21px; font-weight: 800; letter-spacing: 2px; padding: 11px 22px; border-radius: 10px;
  }}
  .tag-dot {{ width: 11px; height: 11px; border-radius: 50%; background: #FF7361; }}
  .inset-wrap {{
    position: absolute; top: 42px; right: 46px; width: 320px; height: 320px;
    border-radius: 50%; overflow: hidden; border: 7px solid #FF7361;
    box-shadow: 0 18px 46px rgba(0,0,0,0.7); z-index: 6; background: #12121A;
  }}
  .inset-wrap img {{ width: 100%; height: 100%; object-fit: cover; }}
  .content {{
    position: absolute; left: 54px; right: 54px; bottom: 62px; z-index: 6;
    text-align: center; display: flex; flex-direction: column; align-items: center;
  }}
  .brand-divider {{
    display: flex; align-items: center; justify-content: center; gap: 22px;
    width: 100%; max-width: 840px; margin-bottom: 24px;
  }}
  .brand-line {{ flex: 1; height: 5px; background: #FF7361; border-radius: 3px; }}
  .brand-label {{ font-size: 28px; font-weight: 800; letter-spacing: 3px; color: #FFFFFF; white-space: nowrap; }}
  .headline {{
    font-size: {font_size}px; font-weight: 900; line-height: 1.09; letter-spacing: -0.5px;
    text-transform: uppercase; color: #FFFFFF; text-shadow: 0 6px 24px rgba(0,0,0,0.72);
  }}
  .headline .accent {{ color: #FF7361; }}
</style>
</head>
<body>
  <div class="canvas">
    {hero_markup}
    <div class="scrim"></div>
    <div class="top-left">
      <div class="tag"><span class="tag-dot"></span><span>{tag}</span></div>
    </div>
    {inset_markup}
    <div class="content">
      <div class="brand-divider">
        <div class="brand-line"></div>
        <div class="brand-label">EL OTRO TITULAR</div>
        <div class="brand-line"></div>
      </div>
      <h1 class="headline">{headline_html}</h1>
    </div>
  </div>
</body>
</html>
"""


def find_chrome():
    candidates = [
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    raise SystemExit("No se encontró Chrome/Chromium para renderizar la tarjeta PNG.")


def render_png(html_path, out_png):
    chrome = find_chrome()
    prof = os.path.join(OUT_DIR, "chrome_prof")
    os.makedirs(prof, exist_ok=True)
    html_url = "file:///" + os.path.abspath(html_path).replace("\\", "/")
    res = subprocess.run(
        [
            chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
            f"--user-data-dir={prof}",
            "--window-size=1080,1350", "--hide-scrollbars",
            "--virtual-time-budget=3000",
            f"--screenshot={os.path.abspath(out_png)}",
            html_url,
        ],
        capture_output=True, text=True, timeout=30,
    )
    if res.returncode != 0 or not os.path.exists(out_png):
        raise SystemExit(f"Falló Chrome headless (rc={res.returncode}): {res.stderr}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Genera tarjeta y texto sin publicar en Facebook.")
    args = parser.parse_args()

    api_key = get_config("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Falta GEMINI_API_KEY en variables de entorno o en .env")

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    items = fetch_rss_items(now_utc)
    print(f"[INFO] Artículos recopilados (últimas {MAX_AGE_HOURS}h): {len(items)}")
    if len(items) < 2:
        print("Sin urgente en este turno")
        return

    history = load_history()
    decision = call_gemini_editor(api_key, items, history)
    if not decision.get("has_urgent"):
        print(f"Sin urgente en este turno ({decision.get('reason', 'sin alto impacto')})")
        return

    # Validar que existan 2 fuentes reales e independientes de la lista
    by_id = {it["id"]: it for it in items}
    src_ids = decision.get("source_ids", [])
    chosen = [by_id[i] for i in src_ids if i in by_id]
    if len(chosen) < 2 or canonical_brand(chosen[0]["source"]) == canonical_brand(chosen[1]["source"]):
        print("Sin urgente en este turno (no se verificaron 2 medios independientes válidos)")
        return

    # Anti-repetición exacta por topic_key
    topic_key = (decision.get("topic_key") or "").strip().lower()
    if any(h.get("topic_key", "").lower() == topic_key for h in history.get("published", [])):
        print(f"Sin urgente en este turno (tema ya publicado: {topic_key})")
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    main_photo = None
    inset_photo = None
    photo_credits = []

    if decision.get("visual_mode") == "photo" and decision.get("wiki_main_query"):
        p_main = os.path.join(OUT_DIR, "main_photo.jpg")
        cr1 = download_wiki_photo(decision["wiki_main_query"], p_main)
        if cr1:
            main_photo = "main_photo.jpg"
            photo_credits.append(cr1)
            if decision.get("wiki_inset_query"):
                p_inset = os.path.join(OUT_DIR, "inset_photo.jpg")
                cr2 = download_wiki_photo(decision["wiki_inset_query"], p_inset)
                if cr2:
                    inset_photo = "inset_photo.jpg"
                    photo_credits.append(cr2)

    html_path = os.path.join(OUT_DIR, "card.html")
    png_path = os.path.join(OUT_DIR, "card.png")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_card_html(decision, main_photo, inset_photo))
    render_png(html_path, png_path)

    headline = decision["headline"].strip()
    p1 = decision["paragraph_1"].strip()
    p2 = decision["paragraph_2"].strip()
    tags = " ".join(decision.get("hashtags", [])[:5])
    post_text = f"{headline}\n\n{p1}\n\n{p2}\n\n{tags}".strip()

    comment_lines = [
        "Fuentes verificadas:",
        f"- {chosen[0]['source']} ({chosen[0]['published_hn']}): {chosen[0]['url']}",
        f"- {chosen[1]['source']} ({chosen[1]['published_hn']}): {chosen[1]['url']}",
    ]
    if photo_credits:
        comment_lines.append("Crédito de imagen: " + " | ".join(photo_credits))
    comment_text = "\n".join(comment_lines)

    msg_file = os.path.join(OUT_DIR, "post.txt")
    cmt_file = os.path.join(OUT_DIR, "comment.txt")
    with open(msg_file, "w", encoding="utf-8") as f:
        f.write(post_text + "\n")
    with open(cmt_file, "w", encoding="utf-8") as f:
        f.write(comment_text + "\n")

    print("=== PUBLICACIÓN GENERADA ===")
    print(post_text)
    print("\n" + comment_text)

    if args.dry_run:
        print(f"[DRY-RUN] Tarjeta guardada en: {png_path}")
        return

    pub_script = os.path.join(BASE_DIR, "publish_facebook.py")
    pub_res = subprocess.run(
        [
            sys.executable, pub_script,
            "--image", png_path,
            "--message-file", msg_file,
            "--comment-file", cmt_file,
        ],
        capture_output=True, text=True, timeout=60,
    )
    if pub_res.returncode != 0:
        raise SystemExit(f"Falló publicación en Facebook:\n{pub_res.stderr}\n{pub_res.stdout}")

    print(pub_res.stdout)
    pub_json = json.loads(pub_res.stdout)
    history.setdefault("published", []).append({
        "date_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "headline": headline,
        "topic_key": topic_key,
        "post_id": pub_json.get("post_id", ""),
    })
    save_history(history)


if __name__ == "__main__":
    main()
