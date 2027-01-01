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
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import drive_backup
import notify_ready
import publish_make_webhook

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
HISTORY_PATH = os.path.join(BASE_DIR, "history.json")
OUT_DIR = os.path.join(BASE_DIR, "out")

HONDURAS_TZ = datetime.timezone(datetime.timedelta(hours=-6))

# Cadencia: ~1 tarjeta cada 4 horas (4-6 tarjetas/día — Make Core)
GENERAL_INTERVAL_MINUTES = 210
BREAKING_INTERVAL_MINUTES = 120

# Ventana de frescura por tipo de feed
MAX_AGE_HOURS_NEWS = 12
MAX_AGE_HOURS_FEATURE = 24

# Ventana anti-duplicados semánticos (horas)
DUPLICATE_WINDOW_HOURS = 48

MESES_ES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]

# Nicho editorial estricto:
# Geopolítica caliente, tecnología/IA disruptiva y golpes económicos globales.
# (nombre_medio, url_rss, categoria)
FEEDS = [
    # Geopolítica / Mundo / Última Hora
    ("BBC Mundo", "https://feeds.bbci.co.uk/mundo/rss.xml", "mundo"),
    ("DW Español", "https://rss.dw.com/xml/rss-sp-all", "mundo"),
    ("France 24 Español", "https://www.france24.com/es/rss", "mundo"),
    ("El País Internacional", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/internacional/portada", "mundo"),
    ("El País América", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/america/portada", "mundo"),
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml", "mundo"),
    ("BBC Latin America", "https://feeds.bbci.co.uk/news/world/latin_america/rss.xml", "mundo"),
    ("The Guardian", "https://www.theguardian.com/world/rss", "mundo"),
    ("Kyiv Post", "https://www.kyivpost.com/feed", "mundo"),
    # Tecnología e Inteligencia Artificial disruptiva
    ("Xataka México", "https://www.xataka.com.mx/feedburner.xml", "tecnologia"),
    ("BBC Technology", "https://feeds.bbci.co.uk/news/technology/rss.xml", "tecnologia"),
    ("CNBC Tech", "https://www.cnbc.com/id/19854910/device/rss/rss.html", "tecnologia"),
    ("SiliconANGLE", "https://siliconangle.com/feed/", "tecnologia"),
    ("TechCrunch", "https://techcrunch.com/feed/", "tecnologia"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/technology-lab", "tecnologia"),
    # Economía y Golpes Financieros Globales
    ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", "economia"),
    ("CNBC Economy", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "economia"),
    ("El País Economía", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/economia/portada", "economia"),
    ("The Guardian Business", "https://www.theguardian.com/uk/business/rss", "economia"),
]

# Cupos balanceados estrictamente en los 3 pilares del nicho
CATEGORY_CAPS = {
    "mundo": 30,
    "tecnologia": 22,
    "economia": 20,
}

VALID_GENERAL_SECTIONS = {
    "GEOPOLÍTICA", "MUNDO", "TECNOLOGÍA", "IA", "ECONOMÍA", "SEGUIMIENTO",
}

USER_AGENT = "ElOtroTitular-Bot/3.0 (+https://github.com)"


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
    max_hours = MAX_AGE_HOURS_NEWS if category in ("mundo", "tecnologia", "economia") else MAX_AGE_HOURS_FEATURE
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
        if cat not in by_cat:
            continue
        cap = CATEGORY_CAPS.get(cat, 10)
        if len(by_cat[cat]) >= cap:
            continue
        key = (cat, it["brand"])
        per_brand_cap = 6 if cat == "mundo" else 5
        if brand_cat_counts.get(key, 0) >= per_brand_cap:
            continue
        brand_cat_counts[key] = brand_cat_counts.get(key, 0) + 1
        by_cat[cat].append(it)

    balanced = []
    for cat in ("mundo", "tecnologia", "economia"):
        balanced.extend(by_cat[cat])

    balanced.sort(key=lambda x: x["published_utc"], reverse=True)
    for idx, it in enumerate(balanced, start=1):
        it["id"] = idx
    return balanced


STOPWORDS_DEDUPE = {
    "los", "las", "del", "con", "por", "para", "una", "uno", "unos", "unas",
    "que", "como", "mas", "pero", "sin", "sobre", "tras", "entre", "desde",
    "hasta", "hacia", "ante", "bajo", "segun", "durante", "mediante", "este",
    "esta", "estos", "estas", "ese", "esa", "esos", "esas", "sus", "fue",
    "son", "han", "hay", "ser", "esta", "podria", "podrian", "vuelve", "vuelven",
    "nuevo", "nueva", "nuevos", "nuevas", "tras", "millones", "mundo", "eeuu",
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
    "will", "have", "has", "into", "over", "after", "about", "new", "more",
    "says", "say", "could", "would", "after", "amid", "how", "why", "what",
}


def normalize_story_tokens(text):
    """Extrae tokens significativos sin tildes ni stopwords para deduplicación semántica."""
    if not text:
        return set()
    norm = unicodedata.normalize("NFKD", str(text).lower())
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    raw_tokens = re.findall(r"[a-z0-9]+", norm)
    tokens = set()
    for tok in raw_tokens:
        if len(tok) < 3 or tok in STOPWORDS_DEDUPE:
            continue
        if tok.isdigit() and len(tok) < 4:
            continue
        tokens.add(tok)
    return tokens


def _token_overlap(tokens_a, tokens_b):
    if not tokens_a or not tokens_b:
        return 0, 0.0
    shared = len(tokens_a & tokens_b)
    denom = min(len(tokens_a), len(tokens_b))
    return shared, (shared / denom if denom else 0.0)


def _entry_within_window(entry, now_utc, window_hours):
    if now_utc is None or window_hours is None:
        return True
    raw = entry.get("date_utc", "")
    if not raw:
        return True
    try:
        dt = datetime.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        age_hours = (now_utc - dt).total_seconds() / 3600.0
        return age_hours <= window_hours
    except Exception:
        return True


def find_duplicate_in_history(topic_key, headline, history, now_utc=None, window_hours=DUPLICATE_WINDOW_HOURS):
    """Detecta duplicados exactos (todo el historial) y semánticos (últimas 48h)."""
    published = history.get("published", [])
    clean_slug = (topic_key or "").strip().lower()
    if clean_slug:
        for entry in published:
            if (entry.get("topic_key") or "").strip().lower() == clean_slug:
                return entry, "topic_key exacto"

    cand_slug_tokens = normalize_story_tokens(clean_slug.replace("-", " "))
    cand_head_tokens = normalize_story_tokens(headline)
    cand_all_tokens = cand_slug_tokens | cand_head_tokens
    if not cand_all_tokens:
        return None, ""

    for entry in reversed(published[-50:]):
        if not _entry_within_window(entry, now_utc, window_hours):
            continue
        hist_slug_tokens = normalize_story_tokens((entry.get("topic_key") or "").replace("-", " "))
        hist_head_tokens = normalize_story_tokens(entry.get("headline") or "")
        hist_all_tokens = hist_slug_tokens | hist_head_tokens

        s_shared, s_ov = _token_overlap(cand_slug_tokens, hist_slug_tokens)
        h_shared, h_ov = _token_overlap(cand_head_tokens, hist_head_tokens)
        a_shared, a_ov = _token_overlap(cand_all_tokens, hist_all_tokens)

        if s_shared >= 3 and s_ov >= 0.50:
            return entry, f"slug similar ({s_shared} tokens, {s_ov:.0%})"

        if s_shared >= 2 and s_ov >= 0.50 and a_shared >= 3:
            return entry, f"slug y tema repetidos ({s_shared} slug / {a_shared} tema)"

        if h_shared >= 3 and h_ov >= 0.50:
            return entry, f"titular similar ({h_shared} tokens, {h_ov:.0%})"

        if a_shared >= 4 and a_ov >= 0.55:
            return entry, f"tema repetido ({a_shared} tokens, {a_ov:.0%})"

    return None, ""


def filter_duplicate_rss_items(items, history, now_utc=None, window_hours=DUPLICATE_WINDOW_HOURS):
    """Filtra artículos RSS que repiten casi textualmente notas ya publicadas en las últimas 48h."""
    recent_entries = [
        e for e in history.get("published", [])[-50:]
        if _entry_within_window(e, now_utc, window_hours)
    ]
    if not recent_entries:
        return items

    hist_token_sets = [
        normalize_story_tokens(f"{e.get('headline', '')} {(e.get('topic_key') or '').replace('-', ' ')}")
        for e in recent_entries
    ]
    filtered = []
    skipped = 0
    for it in items:
        it_tokens = normalize_story_tokens(it.get("title", ""))
        is_dup = False
        for h_tokens in hist_token_sets:
            shared, ov = _token_overlap(it_tokens, h_tokens)
            if shared >= 3 and ov >= 0.55:
                is_dup = True
                break
        if is_dup:
            skipped += 1
            continue
        filtered.append(it)

    if skipped:
        print(f"[INFO] Filtro anti-duplicados (48h) descartó {skipped} artículos ya cubiertos.")
    for idx, it in enumerate(filtered, start=1):
        it["id"] = idx
    return filtered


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
        mode_instructions = f"""MODO ACTUAL: PUBLICACIÓN ACTIVA (ÚLTIMA HORA + NOTICIAS DE ALTO IMPACTO DEL NICHO).
Debes elegir UNA noticia para publicar en este turno siguiendo esta prioridad:

A) PRIMERO revisa si hay una noticia de "ÚLTIMA HORA" (news_type = "breaking"):
   - Solo si es un evento de VERDADERO ALTO IMPACTO (crisis geopolítica/militar mayor, ataque, sanciones masivas, decisión económica/tecnológica histórica o giro decisivo en una crisis).
   - OBLIGATORIO para "breaking": debe estar confirmada por AL MENOS 2 artículos con distinto valor de "brand" en la lista (revisa el campo "brand" de cada artículo) e incluir ambos IDs en "source_ids".
   - En ese caso usa "tag_top_left": "ÚLTIMA HORA" y "section": "ÚLTIMA HORA".

B) SI NO HAY UNA NOTICIA DE ÚLTIMA HORA, elige LA MEJOR NOTICIA DEL NICHO (news_type = "general"):
   - NICHO EDITORIAL ESTRICTO DE "EL OTRO TITULAR":
     1. GEOPOLÍTICA CALIENTE (conflictos, decisiones de potencias, alianzas, sanciones, crisis diplomáticas o migratorias de alto impacto).
     2. TECNOLOGÍA E IA DISRUPTIVA (modelos de IA, ciberseguridad, chips, regulación tech, Big Tech, lanzamientos que cambian industrias).
     3. GOLPES ECONÓMICOS GLOBALES (aranceles, inflación, bancos centrales, quiebras, acuerdos multimillonarios, energía, cripto y bolsillo global).
   - PROHIBIDO PUBLICAR: cine, taquilla, farándula, música, deportes, curiosidades de fauna/naturaleza, conservación ambiental suave o relleno sin impacto geopolítico, tecnológico o económico real. Si no hay ninguna noticia que encaje en el nicho, responde has_post=false.
   - Secciones permitidas para "section" y "tag_top_left":
     * "GEOPOLÍTICA" (conflictos, diplomacia, potencias, defensa, crisis internacionales)
     * "TECNOLOGÍA" (Big Tech, chips, ciberseguridad, telecomunicaciones, innovación disruptiva)
     * "IA" (inteligencia artificial, modelos, regulación, impacto laboral/industrial)
     * "ECONOMÍA" (aranceles, mercados, empresas gigantes, multas multimillonarias, energía, finanzas globales)
     * "MUNDO" (noticia internacional de alto impacto que afecta a millones)
     * "SEGUIMIENTO" (SOLO si aporta un giro mayor y verificable a una historia del historial)
   - VARIEDAD OBLIGATORIA: Últimas secciones publicadas: {json.dumps(recent_sections, ensure_ascii=False)}. Alterna entre GEOPOLÍTICA, TECNOLOGÍA/IA y ECONOMÍA para mantener el feed afilado y variado.
   - Para "general", basta 1 fuente verificada de la lista (si 2 marcas distintas cubren la misma nota, incluye ambas en "source_ids")."""
    else:
        mode_instructions = """MODO ACTUAL: SOLO ÚLTIMA HORA (ventana de enfriamiento activa).
- Responde has_post=true ÚNICAMENTE si hay un evento de VERDADERO ALTO IMPACTO geopolítico, tecnológico o económico (news_type = "breaking") confirmado por AL MENOS 2 artículos con distinto campo "brand" en la lista y que no haya sido publicado aún.
- Si no hay una emergencia real de alto impacto, responde has_post=false."""

    prompt = f"""Eres el editor jefe de "El Otro Titular", medio digital en español para Latinoamérica enfocado EXCLUSIVAMENTE en geopolítica caliente, tecnología/IA disruptiva y golpes económicos globales.

{mode_instructions}

REGLAS EDITORIALES ESTRICTAS:
1. CERO DUPLICADOS EN 48 HORAS: Revisa el historial con cuidado. NUNCA vuelvas a publicar el mismo hecho con otro titular o cambiando palabras del "topic_key". Un "SEGUIMIENTO" solo es válido si existe un giro nuevo contundente (nueva ley firmada, nueva sanción, fallo judicial distinto, ataque nuevo). Ante la duda, elige otra noticia fresca.
2. CERO RELLENO: Jamás elijas taquilla de cine, farándula, notas suaves de ecología/fauna o deportes.
3. CERO ESPECULACIÓN: Usa únicamente hechos reales presentes en las fuentes seleccionadas de la lista. No inventes datos, cifras ni citas.
4. ESTILO: Español directo, contundente y claro para audiencia latinoamericana (si las fuentes están en inglés, tradúcelo y adáptalo con rigor periodístico). Cierra paragraph_2 destacando el impacto concreto para el mundo o el bolsillo.
5. Si una noticia de "breaking" no tiene 2 marcas ("brand") distintas en la lista, NO la marques como "breaking"; si corresponde y estamos en modo activo, publícala como "general" en su sección natural (ej. "GEOPOLÍTICA", "ECONOMÍA" o "TECNOLOGÍA").

HISTORIAL YA PUBLICADO (PROHIBIDO REPETIR EL MISMO HECHO):
{json.dumps(recent_history, ensure_ascii=False)}

NOTICIAS DISPONIBLES:
{json.dumps(items, ensure_ascii=False)}

RESPONDE ÚNICAMENTE UN OBJETO JSON VÁLIDO (sin markdown ni texto fuera del JSON) con esta estructura exacta:
{{
  "has_post": true o false,
  "news_type": "breaking" o "general",
  "section": "ÚLTIMA HORA" o "GEOPOLÍTICA" o "TECNOLOGÍA" o "IA" o "ECONOMÍA" o "MUNDO" o "SEGUIMIENTO",
  "reason": "motivo breve",
  "topic_key": "slug-corto-y-especifico-en-kebab-case",
  "source_ids": [id_1, id_2_opcional],
  "tag_top_left": "ÚLTIMA HORA" o el nombre de la sección en mayúsculas (máx 22 caracteres),
  "headline": "Titular directo de máximo 13 palabras, contundente y verificable sin clickbait falso",
  "card_lines": ["LINEA 1 EN MAYUSCULAS", "LINEA 2 EN MAYUSCULAS", "LINEA 3 EN MAYUSCULAS"],
  "accent_line_index": 1,
  "paragraph_1": "Primer párrafo natural en español (qué pasó, quién tomó la decisión, dónde, cuándo; hechos verificados).",
  "paragraph_2": "Segundo párrafo natural en español (por qué importa, impacto geopolítico/económico o qué sigue; si algo no está confirmado acláralo). ENTRE paragraph_1 y paragraph_2 deben sumar entre 65 y 105 palabras en total.",
  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4"],
  "photo_queries": [
    "búsqueda visual concreta en inglés de 2-4 palabras que muestre EL SUCESO REAL (ej: 'Kyiv skyline', 'Wall Street stock exchange', 'semiconductor wafer cleanroom', 'cargo ship container port', 'White House Washington'). NUNCA pongas conceptos abstractos ni mapas/gráficos ni escenas con muertos o sangre",
    "segunda búsqueda visual alternativa más amplia en inglés de 2-3 palabras del mismo suceso",
    "tercera búsqueda visual de respaldo en inglés de 2-3 palabras"
  ],
  "wiki_subject": "SOLO si el protagonista visual es una persona pública real, ciudad/edificio concreto, empresa sede o aeronave/equipo real (ej: 'Volodymyr Zelenskyy', 'Jensen Huang', 'F-16 Fighting Falcon', 'United Nations Headquarters', 'Havana'); dejar vacío '' para economía abstracta o conceptos generales",
  "wiki_inset_query": "opcional: título exacto en inglés de Wikipedia de un segundo elemento visual real para el círculo flotante 70/30 (ej: ciudad, líder o sede) o vacío ''"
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


BAD_IMAGE_WORDS = (
    "map", "chart", "graph", "diagram", "logo", "flag", "icon", "coat of arms",
    "locator", "seal", "emblem", "signature", "stamp", "coin", "engraving",
    "painting", "illustration", "drawing", "poster", "book cover", "newspaper",
    "screenshot", "schema", "schematic", "blank", "outline", "svg",
    "sculp", "btv1b", "gallica", "lithograph", "woodcut", "etching", "antique",
    "vintage", "manuscript", "parchment", "treaty of", "history of", "century",
    "17th", "18th", "19th", "monochrome", "sepia", "black and white",
    "dead", "corpse", "cadaver", "blood", "morgue", "coffin", "grave",
    "cemetery", "funeral", "autopsy", "killed", "body bag",
)

SECTION_PHOTO_FALLBACKS = {
    "GEOPOLÍTICA": ["United Nations General Assembly", "international summit diplomacy", "city skyline dusk"],
    "TECNOLOGÍA": ["data center server", "microchip circuit board", "semiconductor laboratory"],
    "IA": ["data center supercomputer", "microchip circuit board", "server rack blue light"],
    "ECONOMÍA": ["stock exchange trading floor", "container port shipping", "central bank building"],
    "MUNDO": ["United Nations General Assembly", "city skyline dusk"],
    "SEGUIMIENTO": ["city skyline dusk", "international summit"],
    "ÚLTIMA HORA": ["emergency response city", "city skyline night"],
}


def is_clean_photo_text(text):
    low = (text or "").lower()
    return not any(bad in low for bad in BAD_IMAGE_WORDS)


def download_pexels_photo(query, dest_path):
    api_key = get_config("PEXELS_API_KEY", "").strip()
    if not api_key or not query or not query.strip():
        return None
    qs = urllib.parse.urlencode({"query": query.strip(), "per_page": 5, "orientation": "landscape"})
    req = urllib.request.Request(
        f"https://api.pexels.com/v1/search?{qs}",
        headers={"Authorization": api_key, "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            photos = json.loads(r.read().decode("utf-8")).get("photos", [])
        for ph in photos:
            src = ph.get("src", {})
            img_url = src.get("large2x") or src.get("large") or src.get("original")
            alt = ph.get("alt", "")
            if not img_url or not is_clean_photo_text(alt):
                continue
            req_img = urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req_img, timeout=20) as ri:
                with open(dest_path, "wb") as f:
                    f.write(ri.read())
            photographer = ph.get("photographer", "Pexels")
            return f"Pexels ({photographer})"
    except Exception as e:
        print(f"[WARN] Pexels falló para '{query}': {e}", file=sys.stderr)
    return None


def download_pixabay_photo(query, dest_path):
    api_key = get_config("PIXABAY_API_KEY", "").strip()
    if not api_key or not query or not query.strip():
        return None
    qs = urllib.parse.urlencode({
        "key": api_key,
        "q": query.strip()[:100],
        "image_type": "photo",
        "orientation": "horizontal",
        "safesearch": "true",
        "per_page": 6,
    })
    req = urllib.request.Request(
        f"https://pixabay.com/api/?{qs}",
        headers={"User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            hits = json.loads(r.read().decode("utf-8")).get("hits", [])
        for hit in hits:
            img_url = hit.get("largeImageURL") or hit.get("webformatURL")
            tags = hit.get("tags", "")
            if not img_url or not is_clean_photo_text(tags):
                continue
            req_img = urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req_img, timeout=20) as ri:
                img_bytes = ri.read()
            if len(img_bytes) < 20000:
                continue
            with open(dest_path, "wb") as f:
                f.write(img_bytes)
            author = hit.get("user", "Pixabay")
            return f"Pixabay ({author})"
    except Exception as e:
        print(f"[WARN] Pixabay falló para '{query}': {e}", file=sys.stderr)
    return None


def download_unsplash_photo(query, dest_path):
    api_key = get_config("UNSPLASH_ACCESS_KEY", "").strip()
    if not api_key or not query or not query.strip():
        return None
    qs = urllib.parse.urlencode({
        "query": query.strip(),
        "orientation": "landscape",
        "content_filter": "high",
        "per_page": 5,
    })
    req = urllib.request.Request(
        f"https://api.unsplash.com/search/photos?{qs}",
        headers={"Authorization": f"Client-ID {api_key}", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            results = json.loads(r.read().decode("utf-8")).get("results", [])
        for item in results:
            urls = item.get("urls") or {}
            img_url = urls.get("regular") or urls.get("full")
            alt = (item.get("alt_description") or "") + " " + (item.get("description") or "")
            if not img_url or not is_clean_photo_text(alt):
                continue
            req_img = urllib.request.Request(img_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req_img, timeout=20) as ri:
                img_bytes = ri.read()
            if len(img_bytes) < 20000:
                continue
            with open(dest_path, "wb") as f:
                f.write(img_bytes)
            author = (item.get("user") or {}).get("name", "Unsplash")
            return f"Unsplash ({author})"
    except Exception as e:
        print(f"[WARN] Unsplash falló para '{query}': {e}", file=sys.stderr)
    return None


def download_wikipedia_pageimage(query, dest_path, min_width=650):
    if not query or not query.strip():
        return None
    headers = {"User-Agent": "ElOtroTitularBot/2.0 (https://github.com; editorial@elotrotitular)"}
    qs = urllib.parse.urlencode({
        "action": "query",
        "titles": query.strip(),
        "redirects": 1,
        "prop": "pageimages",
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
            thumb_info = page.get("thumbnail") or {}
            thumb = thumb_info.get("source", "")
            w = thumb_info.get("width", 0)
            h = thumb_info.get("height", 0)
            img_name = page.get("pageimage", "")
            if not thumb or w < min_width or h < 420:
                continue
            if thumb.lower().endswith((".svg.png", ".gif")) or not is_clean_photo_text(img_name):
                continue
            req_img = urllib.request.Request(thumb, headers=headers)
            with urllib.request.urlopen(req_img, timeout=20) as ri:
                with open(dest_path, "wb") as f:
                    f.write(ri.read())
            return f"Wikimedia Commons / Wikipedia ({img_name})" if img_name else "Wikimedia Commons"
    except Exception as e:
        print(f"[WARN] Wikipedia photo falló para '{query}': {e}", file=sys.stderr)
    return None


def download_best_commons_photo(query, dest_path, exclude_title="", min_width=850, min_year=2010):
    if not query or not query.strip():
        return None
    headers = {"User-Agent": "ElOtroTitularBot/2.0 (https://github.com; editorial@elotrotitular)"}
    qs = urllib.parse.urlencode({
        "action": "query",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrsearch": f"{query.strip()} filetype:bitmap",
        "gsrlimit": 15,
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 1400,
        "format": "json",
    })
    try:
        req = urllib.request.Request(f"https://commons.wikimedia.org/w/api.php?{qs}", headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            pages = json.loads(r.read().decode("utf-8")).get("query", {}).get("pages", {})
        cands = []
        for p in pages.values():
            title = p.get("title", "")
            if exclude_title and title.lower() == exclude_title.lower():
                continue
            infos = p.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            mime = info.get("mime", "")
            w, h = info.get("width", 0), info.get("height", 0)
            if mime != "image/jpeg" or w < min_width or h < 500:
                continue
            ratio = w / max(h, 1)
            if ratio < 0.65 or ratio > 2.4:
                continue
            meta = info.get("extmetadata", {})
            desc = clean_text(meta.get("ImageDescription", {}).get("value", ""))
            dt = clean_text(meta.get("DateTimeOriginal", {}).get("value", ""))
            if not is_clean_photo_text(title) or not is_clean_photo_text(desc[:200]):
                continue
            year_m = re.search(r"\b(18\d\d|19\d\d|20\d\d)\b", f"{dt} {title}")
            year = int(year_m.group(1)) if year_m else 2018
            if year < min_year:
                continue
            img_url = info.get("thumburl") or info.get("url")
            if not img_url:
                continue
            lic = clean_text(meta.get("LicenseShortName", {}).get("value", "Wikimedia Commons"))
            # Priorizar fotos recientes y de buena resolución/formato horizontal-cuadrado
            landscape_bonus = 1 if ratio >= 1.1 else 0
            cands.append((year, landscape_bonus, w * h, title, img_url, lic))

        cands.sort(reverse=True)
        for _, _, _, title, img_url, lic in cands[:3]:
            try:
                req_img = urllib.request.Request(img_url, headers=headers)
                with urllib.request.urlopen(req_img, timeout=20) as ri:
                    img_bytes = ri.read()
                if len(img_bytes) < 20000:
                    continue
                with open(dest_path, "wb") as f:
                    f.write(img_bytes)
                short_name = title.replace("File:", "")
                print(f"[INFO] Foto seleccionada para '{query}': {short_name}")
                return f"Wikimedia Commons ({lic} - {short_name})"
            except Exception:
                continue
    except Exception as e:
        print(f"[WARN] Wikimedia Commons falló para '{query}': {e}", file=sys.stderr)
    return None


def find_best_event_photo(decision, section, dest_path):
    wiki_subject = (decision.get("wiki_subject") or decision.get("wiki_main_query") or "").strip()
    photo_queries = decision.get("photo_queries") or []
    if isinstance(photo_queries, str):
        photo_queries = [photo_queries]
    photo_queries = [q.strip() for q in photo_queries if isinstance(q, str) and q.strip()]

    # 1. Si hay un protagonista concreto (persona, ciudad, especie, planeta), intentar su foto real en Wikipedia
    if wiki_subject:
        cr = download_wikipedia_pageimage(wiki_subject, dest_path)
        if cr:
            print(f"[INFO] Foto principal desde Wikipedia ('{wiki_subject}'): {cr}")
            return cr

    # 2. Si hay claves gratuitas (Unsplash, Pixabay o Pexels), probar escenas reales modernas primero
    for q in photo_queries:
        for provider_name, fn in (
            ("Unsplash", download_unsplash_photo),
            ("Pixabay", download_pixabay_photo),
            ("Pexels", download_pexels_photo),
        ):
            cr = fn(q, dest_path)
            if cr:
                print(f"[INFO] Foto principal desde {provider_name} ('{q}'): {cr}")
                return cr

    # 3. Buscar fotos reales modernas del suceso en Wikimedia Commons con cada query de Gemini
    for q in photo_queries:
        cr = download_best_commons_photo(q, dest_path)
        if cr:
            return cr

    # 4. Si había wiki_subject pero falló Wikipedia, buscarlo como foto real en Commons
    if wiki_subject:
        cr = download_best_commons_photo(wiki_subject, dest_path, min_width=700, min_year=2005)
        if cr:
            return cr

    # 5. Último respaldo por sección para evitar caer en arte geométrico plano
    for fb_q in SECTION_PHOTO_FALLBACKS.get(section, ["city skyline dusk"]):
        cr = download_best_commons_photo(fb_q, dest_path, min_width=800, min_year=2010)
        if cr:
            return cr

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
  .hero-bg, .editorial-hero {{ position: absolute; top: 0; left: 0; width: 1080px; height: 1080px; object-fit: cover; object-position: center 28%; filter: contrast(1.08) saturate(1.06); }}
  .scrim {{
    position: absolute; inset: 0;
    background: linear-gradient(to bottom,
      rgba(18,18,26,0.22) 0%,
      rgba(18,18,26,0.0) 14%,
      rgba(18,18,26,0.0) 52%,
      rgba(18,18,26,0.72) 66%,
      rgba(18,18,26,0.98) 76%,
      #12121A 82%);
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
    items = filter_duplicate_rss_items(items, history, now_utc=now_utc)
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
                "mundo": "GEOPOLÍTICA",
                "tecnologia": "TECNOLOGÍA",
                "economia": "ECONOMÍA",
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

    # Anti-repetición exacta y semántica (48h)
    topic_key = (decision.get("topic_key") or "").strip().lower()
    dup_entry, dup_reason = find_duplicate_in_history(
        topic_key, decision.get("headline", ""), history, now_utc=now_utc
    )
    if dup_entry:
        print(
            f"Sin publicación en este turno (duplicado detectado [{dup_reason}]: "
            f"'{decision.get('headline', '')}' vs '{dup_entry.get('headline', '')}')"
        )
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    main_photo = None
    inset_photo = None
    photo_credits = []

    p_main = os.path.join(OUT_DIR, "main_photo.jpg")
    p_inset = os.path.join(OUT_DIR, "inset_photo.jpg")
    for p_old in (p_main, p_inset):
        if os.path.exists(p_old):
            os.remove(p_old)

    cr1 = find_best_event_photo(decision, section, p_main)
    if cr1:
        main_photo = "main_photo.jpg"
        photo_credits.append(cr1)
        inset_q = (decision.get("wiki_inset_query") or "").strip()
        if inset_q:
            cr2 = download_wikipedia_pageimage(inset_q, p_inset, min_width=400) or download_best_commons_photo(
                inset_q, p_inset, exclude_title=cr1, min_width=500, min_year=2008
            )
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

    card_name = drive_backup.build_dated_filename(topic_key or section, ".png", now_utc=now_utc)
    paired_txt_name = os.path.splitext(card_name)[0] + ".txt"
    guion_path = os.path.join(OUT_DIR, "guion_tarjeta.txt")
    with open(guion_path, "w", encoding="utf-8") as gf:
        gf.write(
            f"=== COPY PARA FACEBOOK [{section} | {news_type}] ===\n"
            f"{post_text}\n\n"
            f"=== PRIMER COMENTARIO (FUENTES) ===\n"
            f"{comment_text}\n"
        )
    guion_name = drive_backup.build_dated_filename(f"tarjeta-{topic_key or section}", ".txt", now_utc=now_utc)

    drive_only = get_config("DRIVE_ONLY", "").strip().lower() in ("1", "true", "yes", "on")
    if drive_only:
        print("[INFO] Modo DRIVE_ONLY activo ($0/mes): subiendo tarjeta + copy listo a Google Drive...")
        folder_tarjetas = get_config("GDRIVE_FOLDER_TARJETAS")
        drive_res = drive_backup.upload_file(png_path, folder_tarjetas, filename=card_name)
        drive_backup.backup_asset_safe(guion_path, folder_tarjetas, filename=paired_txt_name)
        drive_backup.backup_asset_safe(guion_path, get_config("GDRIVE_FOLDER_GUIONES"), filename=guion_name)
        notify_ready.notify_if_configured(
            "El Otro Titular",
            "photo",
            headline,
            drive_res.get("webViewLink", ""),
            post_text,
            comment_text,
        )
        print(json.dumps({"mode": "drive_only", "drive_file_id": drive_res["id"], "filename": card_name, "copy_file": paired_txt_name, "drive_url": drive_res.get("webViewLink", "")}, ensure_ascii=False, indent=2))
        history.setdefault("published", []).append({
            "date_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "headline": headline,
            "topic_key": topic_key,
            "news_type": news_type,
            "section": section,
            "publisher": "drive_only",
            "drive_file_id": drive_res["id"],
            "post_id": "",
        })
        save_history(history)
        return

    if publish_make_webhook.is_make_enabled():
        print("[INFO] Publicando tarjeta vía Google Drive + Make.com (app Live de Meta)...")
        drive_res = drive_backup.upload_file(png_path, get_config("GDRIVE_FOLDER_TARJETAS"), filename=card_name)
        drive_backup.backup_asset_safe(guion_path, get_config("GDRIVE_FOLDER_GUIONES"), filename=guion_name)
        make_res = publish_make_webhook.send_to_make(
            publish_make_webhook.get_webhook_url(),
            {
                "channel": "el-otro-titular",
                "fb_page_id": get_config("FB_PAGE_ID", "1622812117576236"),
                "media_type": "photo",
                "drive_file_id": drive_res["id"],
                "drive_url": drive_res.get("webViewLink", ""),
                "filename": card_name,
                "title": headline,
                "message": post_text,
                "comment": comment_text,
                "section": section,
                "topic_key": topic_key,
                "publish_state": "published",
            },
        )
        print(json.dumps(make_res, ensure_ascii=False, indent=2))
        history.setdefault("published", []).append({
            "date_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "headline": headline,
            "topic_key": topic_key,
            "news_type": news_type,
            "section": section,
            "publisher": "make",
            "drive_file_id": drive_res["id"],
            "post_id": "",
        })
        save_history(history)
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

    drive_backup.backup_asset_safe(png_path, get_config("GDRIVE_FOLDER_TARJETAS"), filename=card_name)
    drive_backup.backup_asset_safe(guion_path, get_config("GDRIVE_FOLDER_GUIONES"), filename=guion_name)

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
