"""Bot 24/7 en la nube para 'El Otro Titular' ($0 costo).

Flujo:
1. Lee feeds RSS curados de noticias, ciencia, naturaleza, clima, entretenimiento y tecnología en paralelo.
2. Controla la cadencia horaria (~1 publicación cada hora; noticias de alto impacto 'ÚLTIMA HORA' pueden salir antes).
3. Usa Gemini API (Free Tier) con reintentos automáticos, rotación de secciones y seguimiento inteligente de historias en desarrollo.
4. Genera la tarjeta 1080x1350 estilo 70/30 aprobado (foto libre de Wikimedia Commons + inset opcional, o arte editorial oscuro) con Montserrat local y Chrome/Chromium headless.
5. Publica en la página de Facebook 'El Otro Titular' vía Meta Graph API y agrega el primer comentario con las fuentes verificadas (y crédito fotográfico si aplica).
"""
import argparse
import concurrent.futures
import datetime
import email.utils
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
HISTORY_PATH = os.path.join(BASE_DIR, "history.json")
OUT_DIR = os.path.join(BASE_DIR, "out")

HONDURAS_TZ = datetime.timezone(datetime.timedelta(hours=-6))

# Cadencia: ~1 publicación por hora; alto impacto puede adelantarse
GENERAL_INTERVAL_MINUTES = 45
BREAKING_INTERVAL_MINUTES = 20

# Ventana de frescura por tipo de feed
MAX_AGE_HOURS_NEWS = 12
MAX_AGE_HOURS_FEATURE = 36

MESES_ES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

# (nombre_medio, url_rss, categoria)
FEEDS = [
    # Mundo / Noticias / Última Hora
    ("BBC Mundo", "https://feeds.bbci.co.uk/mundo/rss.xml", "mundo"),
    ("DW Español", "https://rss.dw.com/xml/rss-sp-all", "mundo"),
    ("France 24 Español", "https://www.france24.com/es/rss", "mundo"),
    ("El País Internacional", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/internacional/portada", "mundo"),
    ("El País América", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/america/portada", "mundo"),
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "mundo"),
    ("BBC Latin America", "https://feeds.bbci.co.uk/news/world/latin_america/rss.xml", "mundo"),
    ("The Guardian", "https://www.theguardian.com/world/rss", "mundo"),
    ("Kyiv Post", "https://www.kyivpost.com/feed", "mundo"),
    # Ciencia y Naturaleza (descubrimientos, nuevas especies, espacio, fauna)
    ("BBC Science & Environment", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml", "ciencia"),
    ("El País Ciencia", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/ciencia/portada", "ciencia"),
    ("The Guardian Science", "https://www.theguardian.com/science/rss", "ciencia"),
    ("ScienceDaily", "https://www.sciencedaily.com/rss/top/science.xml", "ciencia"),
    ("Mongabay Latam", "https://es.mongabay.com/feed/", "naturaleza"),
    # Clima y Medio Ambiente (La Niña, clima en Latinoamérica/Sudamérica, fenómenos)
    ("El País Clima", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/clima-y-medio-ambiente/portada", "clima"),
    ("The Guardian Environment", "https://www.theguardian.com/uk/environment/rss", "clima"),
    ("ScienceDaily Climate", "https://www.sciencedaily.com/rss/earth_climate.xml", "clima"),
    # Entretenimiento, Farándula, Cultura y Documentales
    ("BBC Entertainment & Arts", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml", "entretenimiento"),
    ("El País Cultura", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/cultura/portada", "entretenimiento"),
    ("El País Gente", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/gente/portada", "entretenimiento"),
    ("Variety", "https://variety.com/feed/", "entretenimiento"),
    # Tecnología y Economía
    ("Xataka México", "https://www.xataka.com.mx/feedburner.xml", "tecnologia"),
    ("CNBC", "https://www.cnbc.com/id/19854910/device/rss/rss.html", "tecnologia"),
    ("SiliconANGLE", "https://siliconangle.com/feed/", "tecnologia"),
]

# Cupos balanceados para enviar un pool variado a Gemini sin que un solo medio acapare todo
CATEGORY_CAPS = {
    "mundo": 28,
    "ciencia": 12,
    "naturaleza": 8,
    "clima": 10,
    "entretenimiento": 12,
    "tecnologia": 10,
}

VALID_GENERAL_SECTIONS = {
    "CIENCIA", "NATURALEZA", "CLIMA", "ENTRETENIMIENTO",
    "CULTURA", "TECNOLOGÍA", "MUNDO", "SEGUIMIENTO", "ECONOMÍA",
}

USER_AGENT = "ElOtroTitular-Bot/2.0 (+https://github.com)"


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


def canonical_brand(source_name):
    s = source_name.lower()
    if "bbc" in s:
        return "bbc"
    if "el país" in s or "el pais" in s:
        return "elpais"
    if "guardian" in s:
        return "guardian"
    if "sciencedaily" in s:
        return "sciencedaily"
    return s


SPANISH_MONTHS_MAP = {
    "ene": "Jan", "abr": "Apr", "ago": "Aug", "dic": "Dec",
    "sept": "Sep",
}


def parse_rss_datetime(pub_raw):
    normalized = pub_raw
    for es, en in SPANISH_MONTHS_MAP.items():
        normalized = re.sub(rf"\b{es}\b", en, normalized, flags=re.I)
    dt = email.utils.parsedate_to_datetime(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def fetch_single_feed(feed_tuple, now_utc):
    source_name, feed_url, category = feed_tuple
    max_hours = MAX_AGE_HOURS_NEWS if category in ("mundo", "tecnologia") else MAX_AGE_HOURS_FEATURE
    cutoff = now_utc - datetime.timedelta(hours=max_hours)
    results = []
    try:
        req = urllib.request.Request(feed_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as r:
            xml_bytes = r.read()
        root = ET.fromstring(xml_bytes)
    except Exception as e:
        print(f"[WARN] Feed falló ({source_name}): {e}", file=sys.stderr)
        return results

    brand = canonical_brand(source_name)
    for entry in root.findall(".//item")[:15]:
        pub_raw = (entry.findtext("pubDate") or "").strip()
        title = clean_text(entry.findtext("title", ""))
        desc = clean_text(entry.findtext("description", ""))
        link = (entry.findtext("link", "") or "").strip()
        if not title or not link or not pub_raw:
            continue
        if "?at_medium=" in link:
            link = link.split("?at_medium=", 1)[0]
        if "?maca=" in link:
            link = link.split("?maca=", 1)[0]

        try:
            dt_utc = parse_rss_datetime(pub_raw)
        except Exception:
            continue

        if dt_utc < cutoff or dt_utc > now_utc + datetime.timedelta(minutes=20):
            continue

        results.append({
            "source": source_name,
            "brand": brand,
            "category": category,
            "title": title,
            "summary": desc[:200],
            "url": link,
            "published_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "published_hn": format_honduras_time(dt_utc),
        })
    return results


def fetch_rss_items(now_utc):
    raw_items = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futures = [ex.submit(fetch_single_feed, f, now_utc) for f in FEEDS]
        for fut in concurrent.futures.as_completed(futures):
            raw_items.extend(fut.result())

    # Ordenar por más reciente y deduplicar por URL
    raw_items.sort(key=lambda x: x["published_utc"], reverse=True)
    seen_urls = set()
    deduped = []
    for it in raw_items:
        if it["url"] in seen_urls:
            continue
        seen_urls.add(it["url"])
        deduped.append(it)

    # Selección balanceada por categoría y tope por marca dentro de cada categoría
    by_cat = {cat: [] for cat in CATEGORY_CAPS}
    brand_cat_counts = {}
    for it in deduped:
        cat = it["category"]
        cap = CATEGORY_CAPS.get(cat, 10)
        if len(by_cat[cat]) >= cap:
            continue
        key = (cat, it["brand"])
        per_brand_cap = 6 if cat == "mundo" else (8 if cat == "naturaleza" else 5)
        if brand_cat_counts.get(key, 0) >= per_brand_cap:
            continue
        brand_cat_counts[key] = brand_cat_counts.get(key, 0) + 1
        by_cat[cat].append(it)

    balanced = []
    for cat in ("mundo", "ciencia", "naturaleza", "clima", "entretenimiento", "tecnologia"):
        balanced.extend(by_cat[cat])

    balanced.sort(key=lambda x: x["published_utc"], reverse=True)
    for idx, it in enumerate(balanced, start=1):
        it["id"] = idx
    return balanced


def load_history():
    if not os.path.exists(HISTORY_PATH):
        return {"published": []}
    with open(HISTORY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_history(hist):
    hist["published"] = hist.get("published", [])[-200:]
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)
        f.write("\n")


def get_minutes_since_last_post(history, now_utc):
    published = history.get("published", [])
    latest_dt = None
    for entry in published:
        raw = entry.get("date_utc", "")
        if not raw:
            continue
        try:
            dt = datetime.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
            if latest_dt is None or dt > latest_dt:
                latest_dt = dt
        except Exception:
            continue
    if latest_dt is None:
        return None
    return (now_utc - latest_dt).total_seconds() / 60.0


def get_candidate_models(api_key):
    forced = get_config("GEMINI_MODEL", "").strip()
    if forced:
        return [forced]
    return ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"]


def call_gemini_editor(api_key, items, history, allow_general):
    candidates = get_candidate_models(api_key)
    recent_history = history.get("published", [])[-25:]
    recent_sections = [h.get("section", "ÚLTIMA HORA") for h in recent_history[-4:]]

    if allow_general:
        mode_instructions = f"""MODO ACTUAL: PUBLICACIÓN HORARIA ACTIVA (ÚLTIMA HORA + NOTICIAS NORMALES).
Debes elegir UNA noticia para publicar en este turno siguiendo esta prioridad:

A) PRIMERO revisa si hay una noticia de "ÚLTIMA HORA" (news_type = "breaking"):
   - Solo si es un evento de VERDADERO ALTO IMPACTO (crisis geopolítica/militar mayor, ataque, emergencia o desastre grave, decisión económica/política/tecnológica masiva o un giro nuevo decisivo en una crisis).
   - OBLIGATORIO para "breaking": debe estar confirmada por AL MENOS 2 artículos con distinto valor de "brand" en la lista (revisa el campo "brand" de cada artículo) e incluir ambos IDs en "source_ids".
   - En ese caso usa "tag_top_left": "ÚLTIMA HORA" y "section": "ÚLTIMA HORA".

B) SI NO HAY UNA NOTICIA DE ÚLTIMA HORA, elige LA MEJOR NOTICIA NORMAL (news_type = "general"):
   - Siempre intenta publicar una noticia normal interesante y verificada (responde has_post=true) siempre que haya al menos una nota buena que no sea repetición exacta del historial.
   - Secciones disponibles para "section" y "tag_top_left":
     * "CIENCIA" (descubrimientos científicos, espacio, arqueología, salud)
     * "NATURALEZA" (nuevas especies, fauna, conservación, ecosistemas)
     * "CLIMA" (La Niña, El Niño, clima en Sudamérica/Latinoamérica, huracanes, olas de calor, fenómenos climáticos)
     * "ENTRETENIMIENTO" (farándula relevante, cine, música, documentales, premios, estrenos)
     * "CULTURA" (documentales, historia, sociedad, arte)
     * "TECNOLOGÍA" (IA, apps, ciencia aplicada, innovación)
     * "MUNDO" (noticia internacional relevante de interés general)
     * "SEGUIMIENTO" (nueva actualización concreta de una historia ya cubierta en el historial)
   - VARIEDAD OBLIGATORIA: Últimas secciones publicadas: {json.dumps(recent_sections, ensure_ascii=False)}. Prioriza una sección diferente a las últimas publicadas para mantener el feed variado (mezclando ciencia, clima, naturaleza, entretenimiento, tecnología y mundo/seguimientos).
   - Para "general", basta 1 fuente verificada de la lista (si 2 marcas distintas cubren la misma nota, incluye ambas en "source_ids")."""
    else:
        mode_instructions = """MODO ACTUAL: SOLO ÚLTIMA HORA (ya hubo una publicación hace menos de 45 minutos).
- Responde has_post=true ÚNICAMENTE si hay un evento de VERDADERO ALTO IMPACTO (news_type = "breaking") confirmado por AL MENOS 2 artículos con distinto campo "brand" en la lista y que no haya sido publicado aún.
- Si no hay una emergencia real de alto impacto, responde has_post=false."""

    prompt = f"""Eres el editor jefe de "El Otro Titular", medio digital en español para Latinoamérica.

{mode_instructions}

REGLAS EDITORIALES ESTRICTAS:
1. SEGUIMIENTOS PERMITIDOS: Puedes volver a tocar un tema que ya está en el historial (por ejemplo Rusia/Ucrania, Cuba, tecnología, clima) SOLO si la noticia trae un hecho, cifra, decisión o giro NUEVO verificado que NO estaba en el titular anterior. En ese caso enfoca el titular y los párrafos en la novedad y usa un "topic_key" nuevo y específico para este desarrollo. NUNCA repitas exactamente la misma noticia vieja.
2. CERO ESPECULACIÓN: Usa únicamente hechos reales presentes en las fuentes seleccionadas de la lista. No inventes datos, cifras ni citas.
3. ESTILO: Español claro, atractivo y natural para audiencia latinoamericana (si las fuentes están en inglés, tradúcelo y adáptalo con rigor periodístico).
4. Si una noticia de "breaking" no tiene 2 marcas ("brand") distintas en la lista, NO la marques como "breaking"; si corresponde y estamos en modo horario, publícala como "general" en su sección natural (ej. "MUNDO" o "SEGUIMIENTO").

HISTORIAL YA PUBLICADO (NO REPETIR EL MISMO HECHO; SÍ SE PERMITEN SEGUIMIENTOS CON DATOS NUEVOS):
{json.dumps(recent_history, ensure_ascii=False)}

NOTICIAS DISPONIBLES:
{json.dumps(items, ensure_ascii=False)}

RESPONDE ÚNICAMENTE UN OBJETO JSON VÁLIDO (sin markdown ni texto fuera del JSON) con esta estructura exacta:
{{
  "has_post": true o false,
  "news_type": "breaking" o "general",
  "section": "ÚLTIMA HORA" o "CIENCIA" o "NATURALEZA" o "CLIMA" o "ENTRETENIMIENTO" o "CULTURA" o "TECNOLOGÍA" o "MUNDO" o "SEGUIMIENTO",
  "reason": "motivo breve",
  "topic_key": "slug-corto-y-especifico-en-kebab-case",
  "source_ids": [id_1, id_2_opcional],
  "tag_top_left": "ÚLTIMA HORA" o el nombre de la sección en mayúsculas (máx 22 caracteres),
  "headline": "Titular directo de máximo 13 palabras, claro y atractivo sin clickbait falso",
  "card_lines": ["LINEA 1 EN MAYUSCULAS", "LINEA 2 EN MAYUSCULAS", "LINEA 3 EN MAYUSCULAS"],
  "accent_line_index": 1,
  "paragraph_1": "Primer párrafo natural en español (qué pasó o se descubrió, dónde, cuándo; hechos verificados).",
  "paragraph_2": "Segundo párrafo natural en español (contexto útil, impacto o qué sigue; si algo no está confirmado acláralo). ENTRE paragraph_1 y paragraph_2 deben sumar entre 65 y 105 palabras en total.",
  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4"],
  "visual_mode": "photo" o "editorial",
  "wiki_main_query": "título exacto en inglés de Wikipedia para foto real libre de la persona, animal, lugar o fenómeno principal (ej: 'La Niña', 'Amazon rainforest', 'Volodymyr Zelenskyy', 'Mars') o vacío si conviene arte editorial",
  "wiki_inset_query": "opcional: título en inglés de Wikipedia para un segundo elemento real en círculo flotante o vacío"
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
            print(f"[INFO] Probando modelo Gemini: {model} (intento {attempt}/2)")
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
    raise SystemExit(f"Todos los modelos Gemini fallaron. Último error: {last_err}")


def download_wiki_photo(query, dest_path):
    if not query or not query.strip():
        return None
    headers = {"User-Agent": "ElOtroTitularBot/2.0 (https://github.com; editorial@elotrotitular)"}

    # 1. Intentar imagen principal de Wikipedia en inglés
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


def build_card_html(decision, main_photo_name, inset_photo_name, is_breaking=False):
    default_tag = "ÚLTIMA HORA" if is_breaking else (decision.get("section") or "ACTUALIDAD")
    tag = html.escape((decision.get("tag_top_left") or default_tag).upper()[:24])
    tag_class = "tag breaking" if is_breaking else "tag"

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
  .tag.breaking {{
    background: #E03E2D; border: 2.5px solid #FFB3AA; color: #FFFFFF;
    box-shadow: 0 10px 28px rgba(224,62,45,0.48);
  }}
  .tag-dot {{ width: 11px; height: 11px; border-radius: 50%; background: #FF7361; }}
  .tag.breaking .tag-dot {{ background: #FFFFFF; }}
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
      <div class="{tag_class}"><span class="tag-dot"></span><span>{tag}</span></div>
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


def dedupe_by_brand(chosen_items):
    unique = []
    seen_brands = set()
    for it in chosen_items:
        b = canonical_brand(it["source"])
        if b in seen_brands:
            continue
        seen_brands.add(b)
        unique.append(it)
    return unique


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Genera tarjeta y texto sin publicar en Facebook.")
    parser.add_argument("--force", action="store_true", help="Ignora el intervalo mínimo entre publicaciones.")
    args = parser.parse_args()

    api_key = get_config("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("Falta GEMINI_API_KEY en variables de entorno o en .env")

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    history = load_history()
    mins_since = get_minutes_since_last_post(history, now_utc)

    if args.force or args.dry_run or mins_since is None:
        allow_general = True
    elif mins_since < BREAKING_INTERVAL_MINUTES:
        print(f"[INFO] Enfriamiento activo: última publicación hace {mins_since:.1f} min (< {BREAKING_INTERVAL_MINUTES} min). Omitiendo turno.")
        return
    elif mins_since < GENERAL_INTERVAL_MINUTES:
        allow_general = False
        print(f"[INFO] Última publicación hace {mins_since:.1f} min (< {GENERAL_INTERVAL_MINUTES} min). Solo se publicará si hay ÚLTIMA HORA.")
    else:
        allow_general = True
        print(f"[INFO] Última publicación hace {mins_since:.1f} min. Turno horario activo (Última Hora o Noticia Normal).")

    items = fetch_rss_items(now_utc)
    cat_summary = {}
    for it in items:
        cat_summary[it["category"]] = cat_summary.get(it["category"], 0) + 1
    print(f"[INFO] Artículos recopilados ({len(items)} total): {cat_summary}")
    if len(items) < 2:
        print("Sin publicación en este turno (muy pocos artículos en RSS)")
        return

    decision = call_gemini_editor(api_key, items, history, allow_general=allow_general)
    has_post = decision.get("has_post")
    if has_post is None:
        has_post = decision.get("has_urgent", False)
    if not has_post:
        print(f"Sin publicación en este turno ({decision.get('reason', 'sin novedad editorial')})")
        return

    news_type = (decision.get("news_type") or "general").strip().lower()
    if news_type not in ("breaking", "general"):
        news_type = "general"

    by_id = {it["id"]: it for it in items}
    raw_ids = decision.get("source_ids", [])
    chosen_raw = [by_id[i] for i in raw_ids if i in by_id]
    chosen = dedupe_by_brand(chosen_raw)

    if not chosen:
        print(f"Sin publicación en este turno (ningún source_id válido para: {decision.get('headline', '')})")
        return

    if news_type == "breaking" and len(chosen) < 2:
        if allow_general:
            print(f"[INFO] Reclasificando de 'breaking' a 'general' (solo 1 medio independiente): {decision.get('headline', '')}")
            news_type = "general"
            cat_fallback = {
                "mundo": "MUNDO",
                "ciencia": "CIENCIA",
                "naturaleza": "NATURALEZA",
                "clima": "CLIMA",
                "entretenimiento": "ENTRETENIMIENTO",
                "tecnologia": "TECNOLOGÍA",
            }.get(chosen[0]["category"], "MUNDO")
            decision["section"] = cat_fallback
            decision["tag_top_left"] = cat_fallback
        else:
            print(f"Sin publicación en este turno (solo 1 medio independiente para Última Hora: {decision.get('headline', '')})")
            return

    if news_type == "general" and not allow_general:
        print(f"Sin publicación en este turno (noticia normal fuera de ventana horaria: {decision.get('headline', '')})")
        return

    is_breaking = (news_type == "breaking")
    section = (decision.get("section") or ("ÚLTIMA HORA" if is_breaking else "MUNDO")).strip().upper()
    if is_breaking:
        section = "ÚLTIMA HORA"
        decision["tag_top_left"] = "ÚLTIMA HORA"
    elif section not in VALID_GENERAL_SECTIONS:
        section = "MUNDO"

    # Anti-repetición exacta por topic_key
    topic_key = (decision.get("topic_key") or "").strip().lower()
    if topic_key and any(h.get("topic_key", "").lower() == topic_key for h in history.get("published", [])):
        print(f"Sin publicación en este turno (topic_key ya publicado: {topic_key})")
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
        f.write(build_card_html(decision, main_photo, inset_photo, is_breaking=is_breaking))
    render_png(html_path, png_path)

    headline = decision["headline"].strip()
    p1 = decision["paragraph_1"].strip()
    p2 = decision["paragraph_2"].strip()
    tags = " ".join(decision.get("hashtags", [])[:5])
    post_text = f"{headline}\n\n{p1}\n\n{p2}\n\n{tags}".strip()

    sources_to_cite = chosen[:2]
    header_label = "Fuentes verificadas:" if len(sources_to_cite) > 1 else "Fuente verificada:"
    comment_lines = [header_label]
    for src in sources_to_cite:
        comment_lines.append(f"- {src['source']} ({src['published_hn']}): {src['url']}")
    if photo_credits:
        comment_lines.append("Crédito de imagen: " + " | ".join(photo_credits))
    comment_text = "\n".join(comment_lines)

    msg_file = os.path.join(OUT_DIR, "post.txt")
    cmt_file = os.path.join(OUT_DIR, "comment.txt")
    with open(msg_file, "w", encoding="utf-8") as f:
        f.write(post_text + "\n")
    with open(cmt_file, "w", encoding="utf-8") as f:
        f.write(comment_text + "\n")

    print(f"=== PUBLICACIÓN GENERADA [{section} | {news_type}] ===")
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
        "news_type": news_type,
        "section": section,
        "post_id": pub_json.get("post_id", ""),
    })
    save_history(history)


if __name__ == "__main__":
    main()
