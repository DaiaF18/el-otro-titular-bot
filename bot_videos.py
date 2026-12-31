"""Bot automático de Reels 9:16 V2 para 'El Otro Titular' ($0 costo, corre en GitHub Actions).

Motor V2 de alta retención:
1. Storyboard dinámico por beats (6-8 planos en 22-34s, cortes sincronizados a cada frase hablada).
2. Mezcla 4 tipos de plano en el mismo Reel:
   - Videitos B-roll HD reales en movimiento (Pixabay Videos API).
   - Gráficos editoriales / tarjetas de dato y barras (Chrome headless + Montserrat local).
   - Ilustraciones editoriales por IA (Gemini Image API si el plan tiene cuota, con fallback limpio).
   - Fotos reales con 4 movimientos de cámara variados (panorámica L->R, R->L, punch-zoom, zoom-out).
3. Pantalla completa 9:16 limpia (sin barras negras rígidas ni titular clavado todo el video):
   - Viñeta degradada suave inferior + badge transitorio solo en el gancho (0-2.5s) + marca discreta.
   - Subtítulos estilo karaoke palabra por palabra (2-3 palabras grandes resaltando la palabra activa).
4. Diseño sonoro real:
   - Voz neural en español (`edge-tts` WordBoundary con fallback `gTTS`) normalizada tipo estudio.
   - Cama musical ambiental según tono (`tension` / `science` / `nature`) con sidechain ducking automático.
   - SFX sincronizados (`impact` en el gancho, `whoosh` en cambios de bloque, `pop` al entrar gráficos).
5. Publicación en borrador (`draft`) o público (`published`) vía `publish_facebook_video.py --mode reel`.
"""
import argparse
import asyncio
import base64
import datetime
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

import bot_urgentes as base

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VIDEO_HISTORY_PATH = os.path.join(BASE_DIR, "history_videos.json")
OUT_VIDEO_DIR = os.path.join(BASE_DIR, "out_video")
FONTS_DIR = os.path.join(BASE_DIR, "fonts")
AUDIO_DIR = os.path.join(BASE_DIR, "assets", "audio")

VIDEO_INTERVAL_MINUTES = 165  # ~1 Reel cada 3 horas
DEFAULT_TTS_VOICE = "es-MX-JorgeNeural"
DEFAULT_TTS_RATE = "+6%"
REEL_WIDTH = 1080
REEL_HEIGHT = 1920
REEL_FPS = 30
MIN_DURATION_SEC = 8.0
MAX_DURATION_SEC = 85.0

SECTION_VIDEO_FALLBACKS = {
    "CLIMA": ["storm rain flood", "heavy rain clouds", "weather storm"],
    "NATURALEZA": ["wildlife ocean nature", "rainforest aerial", "wild animals"],
    "CIENCIA": ["space planet stars", "science laboratory", "galaxy universe"],
    "ENTRETENIMIENTO": ["cinema lights stage", "movie theater", "concert crowd"],
    "CULTURA": ["museum art gallery", "architecture city", "concert stage"],
    "TECNOLOGÍA": ["technology digital", "smartphone screen", "cyber data"],
    "MUNDO": ["city skyline night", "world map globe", "news broadcast"],
    "SEGUIMIENTO": ["city skyline aerial", "breaking news", "world globe"],
    "ÚLTIMA HORA": ["emergency lights city", "city night aerial", "storm clouds"],
    "ECONOMÍA": ["stock market finance", "city skyline business", "cargo ship port"],
}

MOOD_TO_BED = {
    "tension": "bed_tension.mp3",
    "science": "bed_science.mp3",
    "nature": "bed_nature.mp3",
}

SECTION_DEFAULT_MOOD = {
    "ÚLTIMA HORA": "tension",
    "MUNDO": "tension",
    "SEGUIMIENTO": "tension",
    "ECONOMÍA": "tension",
    "CIENCIA": "science",
    "TECNOLOGÍA": "science",
    "NATURALEZA": "nature",
    "CLIMA": "tension",
    "ENTRETENIMIENTO": "nature",
    "CULTURA": "nature",
}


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

    prompt = f"""Eres el director creativo y guionista de Reels virales de "El Otro Titular" (medio digital en español para Latinoamérica).

OBJETIVO:
Elige UNA noticia real de la lista de abajo y diseña un storyboard dinámico de **6 a 8 beats** (22 a 33 segundos en total, cortes rápidos cada 2.5-4.5 s) que retenga la atención desde el primer segundo.
- Si hay un hecho de VERDADERO ALTO IMPACTO confirmado por AL MENOS 2 artículos con distinto campo "brand", usa news_type="breaking" y section="ÚLTIMA HORA" (incluye ambos IDs en source_ids).
- Si no hay ÚLTIMA HORA, elige la noticia más visual e intrigante (news_type="general") rotando secciones: CIENCIA, NATURALEZA, CLIMA, ENTRETENIMIENTO, CULTURA, TECNOLOGÍA, MUNDO o SEGUIMIENTO.
- Últimas secciones usadas: {json.dumps(recent_sections, ensure_ascii=False)}. Prioriza variar de sección y NO repitas ningún topic_key del historial de videos.
- CERO especulación ni datos inventados: usa solo hechos verificados de las fuentes seleccionadas.

REGLAS DE GUION (ESTILO CREADOR MODERNO, NO NOTICIERO ACARTONADO):
- Beat 1 (Gancho 0-3s): frase corta y magnética que rompa el patrón (6-11 palabras). visual_type DEBE ser "video" y sfx="impact".
- Beats intermedios: frases directas, conversacionales y ágiles (7-13 palabras cada beat). Alterna visual_type para máximo dinamismo:
  * Mínimo 3 beats tipo "video" (videitos B-roll reales en movimiento con búsquedas claras en inglés de 2-3 palabras, ej. "flood rain street", "mars planet space", "ocean whale", "smartphone social media").
  * 1 o 2 beats tipo "graphic" (tarjeta infográfica con un dato clave real, cifra o comparativa de la noticia; pon sfx="pop").
  * 1 beat tipo "illustration" (ilustración editorial cinematográfica si el concepto no existe en video real, ej. microbios bajo Marte o especie rara; SIN texto en la imagen; pon sfx="whoosh").
  * 1 o 2 beats tipo "photo" (foto real de persona pública, lugar concreto o animal; usa wiki_subject SOLO para persona/ciudad/planeta/especie real).
- Último beat (Cierre): reflexión o pregunta directa para disparar comentarios (sin emojis, sin hashtags, sin URLs en los textos hablados).
- En "sfx" usa "impact" en el beat 1, "pop" al entrar un "graphic", "whoosh" en cambios de bloque (máx 2-3 whoosh en todo el Reel) y "none" en los demás.

HISTORIAL DE VIDEOS YA GENERADOS (NO REPETIR):
{json.dumps(recent_videos, ensure_ascii=False)}

NOTICIAS DISPONIBLES:
{json.dumps(items, ensure_ascii=False)}

RESPONDE ÚNICAMENTE UN OBJETO JSON VÁLIDO (sin markdown ni texto fuera del JSON):
{{
  "has_video": true o false,
  "news_type": "breaking" o "general",
  "section": "ÚLTIMA HORA" o "CIENCIA" o "NATURALEZA" o "CLIMA" o "ENTRETENIMIENTO" o "CULTURA" o "TECNOLOGÍA" o "MUNDO" o "SEGUIMIENTO",
  "mood": "tension" o "science" o "nature",
  "reason": "motivo breve",
  "topic_key": "slug-corto-en-kebab-case",
  "source_ids": [id_1, id_2_opcional],
  "headline": "Título breve de máximo 10 palabras para el Reel",
  "caption": "Descripción natural de 2-3 frases verificadas para Facebook + 4 hashtags con #.",
  "beats": [
    {{
      "text": "Frase hablada corta y natural en español latinoamericano (6-13 palabras, sin emojis ni URLs).",
      "visual_type": "video" o "photo" o "graphic" o "illustration",
      "query": "búsqueda visual concreta en inglés de 2-3 palabras para video/foto (ej: 'mars surface space', 'heavy rain flood')",
      "wiki_subject": "opcional: título exacto en inglés de Wikipedia solo si visual_type='photo' y es persona/ciudad/planeta/especie",
      "illustration_prompt": "solo si visual_type='illustration': descripción visual cinematográfica en inglés (estilo editorial oscuro y detallado, vertical 9:16, sin texto ni letras ni violencia gráfica)",
      "graphic": {{
        "eyebrow": "DATO CLAVE",
        "big_stat": "cifra o dato real corto (máx 12 caracteres, ej: '2 MM', '$500M', '+1.5 °C', '38 ESTADOS')",
        "label": "título corto de 3 a 6 palabras en mayúsculas",
        "subtext": "explicación breve verificada de máximo 12 palabras",
        "points": ["opcional: punto clave verificado 1 (máx 8 palabras)", "opcional: punto clave verificado 2"],
        "bars": []
      }},
      "sfx": "impact" o "whoosh" o "pop" o "none"
    }}
  ]
}}
NOTA IMPORTANTE SOBRE "graphic.bars": Úsalo SOLO con cifras/porcentajes reales que aparezcan en la noticia (ej. [{{"label": "...", "pct": 70, "accent": true}}]). Si la noticia no trae porcentajes reales, deja "bars": [] y usa "points" con 2 hechos verificados cortos.
"""

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.3,
            "responseMimeType": "application/json",
        },
    }
    last_err = None
    for model in candidates:
        for attempt in range(1, 3):
            print(f"[INFO] Probando modelo Gemini (Reel V2): {model} (intento {attempt}/2)")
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
    raise SystemExit(f"Todos los modelos Gemini fallaron para Reel V2. Último error: {last_err}")


def probe_media_duration(media_path):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise SystemExit("No se encontró ffprobe para medir la duración del archivo.")
    res = subprocess.run(
        [
            ffprobe, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            media_path,
        ],
        capture_output=True, text=True, timeout=15,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise SystemExit(f"No se pudo leer duración de {media_path}: {res.stderr}")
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
    """Genera voz neural en español con edge-tts (WordBoundary) y fallback a gTTS."""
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

    duration = probe_media_duration(audio_path)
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


def align_beats_to_timings(beats, word_timings, total_duration):
    """Asigna start_sec y end_sec exactos a cada beat alineados con los timestamps de voz."""
    n_words = len(word_timings)
    beat_counts = [max(1, len(re.findall(r"\S+", b.get("text", "")))) for b in beats]
    total_beat_words = sum(beat_counts)

    aligned = []
    cursor = 0
    for idx, beat in enumerate(beats):
        is_first = (idx == 0)
        is_last = (idx == len(beats) - 1)
        if n_words > 0 and total_beat_words > 0:
            est_len = max(1, int(round(beat_counts[idx] * n_words / total_beat_words)))
            end_idx = n_words - 1 if is_last else min(n_words - 1, cursor + est_len - 1)
            start_sec = 0.0 if is_first else word_timings[min(cursor, n_words - 1)]["start"]
            end_sec = total_duration if is_last else word_timings[min(end_idx + 1, n_words - 1)]["start"]
            cursor = min(n_words - 1, end_idx + 1)
        else:
            frac_s = sum(beat_counts[:idx]) / max(1, total_beat_words)
            frac_e = 1.0 if is_last else sum(beat_counts[: idx + 1]) / max(1, total_beat_words)
            start_sec = frac_s * total_duration
            end_sec = frac_e * total_duration

        if aligned and start_sec < aligned[-1]["end_sec"]:
            start_sec = aligned[-1]["end_sec"]
        if not is_last and end_sec - start_sec < 1.35:
            end_sec = min(total_duration - 0.8, start_sec + 1.35)

        b_copy = dict(beat)
        b_copy["start_sec"] = round(max(0.0, start_sec), 3)
        b_copy["end_sec"] = round(max(b_copy["start_sec"] + 0.8, end_sec), 3)
        aligned.append(b_copy)

    if aligned:
        aligned[-1]["end_sec"] = round(total_duration, 3)
    return aligned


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


def build_karaoke_ass(word_timings, ass_path, is_breaking=False):
    """Genera subtítulos dinámicos palabra por palabra (2-3 palabras, palabra activa resaltada)."""
    # ASS usa formato BGR (&H00BBGGRR&): #FF7361 -> 6173FF, #FFD166 -> 66D1FF
    active_bgr = "&H0066D1FF&" if is_breaking else "&H006173FF&"
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Montserrat,70,&H00FFFFFF,&H006173FF,&H000D0E14,&H880D0E14,-1,0,0,0,100,100,0,0,1,6,3,2,65,65,410,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    # Agrupar palabras en golpes cortos de 2-3 palabras (máx ~19 caracteres)
    groups = []
    cur = []
    cur_len = 0
    for wt in word_timings:
        w = wt["text"].strip()
        if not w:
            continue
        if cur and (len(cur) >= 3 or (cur_len + len(w) + 1 > 19)):
            groups.append(cur)
            cur = []
            cur_len = 0
        cur.append(wt)
        cur_len += len(w) + 1
        if w.endswith((".", "?", "!", ",", ";", ":")):
            groups.append(cur)
            cur = []
            cur_len = 0
    if cur:
        groups.append(cur)

    lines = [header]
    for g_idx, grp in enumerate(groups):
        next_group_start = groups[g_idx + 1][0]["start"] if g_idx + 1 < len(groups) else None
        for w_idx, wt in enumerate(grp):
            seg_start = wt["start"]
            if w_idx + 1 < len(grp):
                seg_end = grp[w_idx + 1]["start"]
            elif next_group_start is not None:
                seg_end = min(max(wt["end"] + 0.08, seg_start + 0.14), next_group_start)
            else:
                seg_end = max(wt["end"] + 0.30, seg_start + 0.25)
            if seg_end <= seg_start + 0.04:
                seg_end = seg_start + 0.08

            styled_parts = []
            for j, item in enumerate(grp):
                word_txt = _escape_ass(item["text"].upper())
                if j == w_idx:
                    styled_parts.append(
                        f"{{\\c{active_bgr}\\fscx108\\fscy108}}{word_txt}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}"
                    )
                else:
                    styled_parts.append(word_txt)
            joined = " ".join(styled_parts)
            lines.append(
                f"Dialogue: 0,{_format_ass_time(seg_start)},{_format_ass_time(seg_end)},Default,,0,0,0,,{joined}\n"
            )

    with open(ass_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return ass_path


def download_pixabay_video(query, dest_path, used_ids):
    """Descarga un clip HD real desde Pixabay Videos API."""
    api_key = base.get_config("PIXABAY_API_KEY", "").strip()
    if not api_key or not query or not query.strip():
        return None
    qs = urllib.parse.urlencode({
        "key": api_key,
        "q": query.strip()[:90],
        "safesearch": "true",
        "per_page": 10,
    })
    req = urllib.request.Request(
        f"https://pixabay.com/api/videos/?{qs}",
        headers={"User-Agent": base.USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            hits = json.loads(r.read().decode("utf-8")).get("hits", [])
        candidates = []
        for hit in hits:
            vid_id = str(hit.get("id", ""))
            if not vid_id or vid_id in used_ids:
                continue
            tags = hit.get("tags", "")
            if not base.is_clean_photo_text(tags):
                continue
            dur = float(hit.get("duration") or 0)
            if dur < 3.0:
                continue
            videos = hit.get("videos") or {}
            chosen_stream = None
            for tier in ("medium", "large", "small"):
                st = videos.get(tier) or {}
                url = st.get("url", "")
                w = int(st.get("width") or 0)
                sz = int(st.get("size") or 0)
                if url and w >= 640 and (sz == 0 or sz <= 28_000_000):
                    chosen_stream = st
                    break
            if not chosen_stream:
                continue
            is_vertical = 1 if int(chosen_stream.get("height", 0)) >= int(chosen_stream.get("width", 1)) else 0
            candidates.append((is_vertical, int(chosen_stream.get("width", 0)), vid_id, hit.get("user", "Pixabay"), chosen_stream["url"]))

        candidates.sort(reverse=True)
        for _, _, vid_id, author, url in candidates[:3]:
            try:
                req_v = urllib.request.Request(url, headers={"User-Agent": base.USER_AGENT})
                with urllib.request.urlopen(req_v, timeout=35) as rv:
                    data = rv.read()
                if len(data) < 60_000:
                    continue
                with open(dest_path, "wb") as f:
                    f.write(data)
                used_ids.add(vid_id)
                print(f"[INFO] Clip video Pixabay para '{query}': id={vid_id} ({author}, {len(data)} bytes)")
                return f"Pixabay Video ({author})"
            except Exception:
                continue
    except Exception as e:
        print(f"[WARN] Pixabay Video falló para '{query}': {e}", file=sys.stderr)
    return None


def generate_gemini_illustration(api_key, prompt_text, dest_path):
    """Intenta generar una ilustración editorial vertical con Gemini Image API (si la cuota lo permite)."""
    if not api_key or not prompt_text or not prompt_text.strip():
        return None
    full_prompt = (
        f"Editorial digital illustration for a modern vertical news documentary (9:16 portrait). "
        f"{prompt_text.strip()}. Rich cinematic lighting, dark navy and coral accents, "
        f"high detail, clean composition. STRICTLY NO text, NO words, NO letters, NO numbers, NO watermarks, NO gore."
    )
    payload = {
        "contents": [{"parts": [{"text": full_prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE"]},
    }
    for model in ("gemini-2.5-flash-image", "gemini-2.0-flash-exp-image-generation"):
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
            with urllib.request.urlopen(req, timeout=45) as r:
                resp = json.loads(r.read().decode("utf-8"))
            for cand in resp.get("candidates", []):
                for part in (cand.get("content") or {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        raw = base64.b64decode(inline["data"])
                        if len(raw) >= 20_000:
                            with open(dest_path, "wb") as f:
                                f.write(raw)
                            print(f"[INFO] Ilustración editorial generada con {model} ({len(raw)} bytes)")
                            return "Ilustración editorial (Gemini)"
        except Exception as e:
            print(f"[INFO] Ilustración IA no disponible en {model} ({e}); usando respaldo visual real.")
            continue
    return None


def render_graphic_png(graphic_obj, section, source_label, out_png):
    """Renderiza una tarjeta gráfica/infografía 1080x1920 con Chrome headless y Montserrat local."""
    g = graphic_obj or {}
    eyebrow = html.escape((g.get("eyebrow") or section or "DATO CLAVE").upper()[:26])
    big_stat = html.escape(str(g.get("big_stat") or "CLAVE").upper()[:16])
    label = html.escape((g.get("label") or "").upper()[:58])
    subtext = html.escape((g.get("subtext") or "")[:110])
    source_esc = html.escape((source_label or "Fuente verificada")[:48])

    stat_len = len(big_stat)
    stat_size = 164 if stat_len <= 5 else (126 if stat_len <= 9 else 94)

    bars_html = ""
    bars = g.get("bars") or []
    if isinstance(bars, list) and bars:
        rows = []
        for b in bars[:3]:
            if not isinstance(b, dict):
                continue
            b_lbl = html.escape(str(b.get("label", ""))[:32])
            try:
                pct = max(12, min(100, int(b.get("pct", 50))))
            except Exception:
                pct = 50
            bar_cls = "bar-fill accent" if b.get("accent") else "bar-fill"
            rows.append(
                f"""<div class="bar-row">
                  <div class="bar-head"><span>{b_lbl}</span><span class="bar-num">{pct}%</span></div>
                  <div class="bar-track"><div class="{bar_cls}" style="width:{pct}%"></div></div>
                </div>"""
            )
        if rows:
            bars_html = f'<div class="bars-box">{"".join(rows)}</div>'

    points_html = ""
    points = g.get("points") or []
    if not bars_html and isinstance(points, list) and points:
        p_rows = []
        for pt in points[:3]:
            pt_txt = html.escape(str(pt).strip()[:72])
            if pt_txt:
                p_rows.append(f'<div class="point-row"><span class="point-dot"></span><span>{pt_txt}</span></div>')
        if p_rows:
            points_html = f'<div class="points-box">{"".join(p_rows)}</div>'

    fonts_dir = FONTS_DIR.replace("\\", "/")
    html_str = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="UTF-8"><style>
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-SemiBold.ttf') format('truetype'); font-weight: 600; }}
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-Bold.ttf') format('truetype'); font-weight: 700; }}
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-ExtraBold.ttf') format('truetype'); font-weight: 800; }}
  @font-face {{ font-family: 'Montserrat'; src: url('file:///{fonts_dir}/Montserrat-Black.ttf') format('truetype'); font-weight: 900; }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 1080px; height: 1920px; overflow: hidden;
    background: radial-gradient(circle at 50% 34%, #1F243D 0%, #0D101B 68%, #090B12 100%);
    font-family: 'Montserrat', sans-serif; color: #FFFFFF;
  }}
  .grid {{
    position: absolute; inset: 0;
    background-image:
      linear-gradient(rgba(255,255,255,0.04) 1px, transparent 1px),
      linear-gradient(90deg, rgba(255,255,255,0.04) 1px, transparent 1px);
    background-size: 90px 90px;
  }}
  .glow {{
    position: absolute; top: 210px; left: 50%; transform: translateX(-50%);
    width: 780px; height: 780px; border-radius: 50%;
    background: radial-gradient(circle, rgba(255,115,97,0.22) 0%, rgba(72,191,227,0.08) 45%, transparent 72%);
  }}
  .card {{
    position: absolute; top: 250px; left: 76px; right: 76px;
    background: rgba(16, 19, 32, 0.84);
    border: 2px solid rgba(255, 115, 97, 0.45);
    border-radius: 32px;
    padding: 64px 56px 58px;
    box-shadow: 0 32px 90px rgba(0, 0, 0, 0.65);
    display: flex; flex-direction: column; align-items: center; text-align: center;
  }}
  .eyebrow {{
    display: inline-flex; align-items: center; gap: 12px;
    padding: 12px 26px; border-radius: 999px;
    background: rgba(255, 115, 97, 0.16); border: 2px solid #FF7361;
    color: #FFB6AC; font-size: 24px; font-weight: 800; letter-spacing: 3px;
    margin-bottom: 34px;
  }}
  .dot {{ width: 12px; height: 12px; border-radius: 50%; background: #FF7361; }}
  .stat {{
    font-size: {stat_size}px; font-weight: 900; line-height: 1.0;
    color: #FFFFFF; letter-spacing: -2px;
    text-shadow: 0 12px 36px rgba(255, 115, 97, 0.35);
    margin-bottom: 24px;
  }}
  .accent-bar {{ width: 160px; height: 7px; border-radius: 4px; background: #FF7361; margin-bottom: 28px; }}
  .label {{
    font-size: 42px; font-weight: 800; line-height: 1.18;
    color: #FFFFFF; margin-bottom: 18px;
  }}
  .subtext {{
    font-size: 28px; font-weight: 600; line-height: 1.38;
    color: rgba(226, 232, 248, 0.84); max-width: 780px;
  }}
  .bars-box {{
    width: 100%; margin-top: 42px; padding-top: 32px;
    border-top: 1px solid rgba(255,255,255,0.12);
    display: flex; flex-direction: column; gap: 22px; text-align: left;
  }}
  .bar-head {{ display: flex; justify-content: space-between; font-size: 24px; font-weight: 700; margin-bottom: 8px; color: #E8ECF8; }}
  .bar-num {{ color: #FF9485; }}
  .bar-track {{ width: 100%; height: 22px; background: rgba(255,255,255,0.09); border-radius: 11px; overflow: hidden; }}
  .bar-fill {{ height: 100%; border-radius: 11px; background: linear-gradient(90deg, #4EA8DE, #72EFDD); }}
  .bar-fill.accent {{ background: linear-gradient(90deg, #FF7361, #FFD166); }}
  .points-box {{
    width: 100%; margin-top: 38px; padding-top: 28px;
    border-top: 1px solid rgba(255,255,255,0.12);
    display: flex; flex-direction: column; gap: 18px; text-align: left;
  }}
  .point-row {{
    display: flex; align-items: center; gap: 18px;
    background: rgba(255,255,255,0.05); border-radius: 16px; padding: 18px 22px;
    font-size: 25px; font-weight: 700; color: #EEF2FF;
  }}
  .point-dot {{ width: 14px; height: 14px; border-radius: 50%; background: #FF7361; flex-shrink: 0; }}
  .source {{
    margin-top: 36px; font-size: 21px; font-weight: 600; letter-spacing: 1px;
    color: rgba(255,255,255,0.52); text-transform: uppercase;
  }}
</style></head><body>
  <div class="grid"></div>
  <div class="glow"></div>
  <div class="card">
    <div class="eyebrow"><span class="dot"></span><span>{eyebrow}</span></div>
    <div class="stat">{big_stat}</div>
    <div class="accent-bar"></div>
    <div class="label">{label}</div>
    <div class="subtext">{subtext}</div>
    {bars_html}
    {points_html}
    <div class="source">FUENTE: {source_esc}</div>
  </div>
</body></html>"""

    html_path = out_png + ".html"
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_str)

    chrome = base.find_chrome()
    prof = os.path.join(OUT_VIDEO_DIR, "chrome_prof")
    os.makedirs(prof, exist_ok=True)
    html_url = "file:///" + os.path.abspath(html_path).replace("\\", "/")
    res = subprocess.run(
        [
            chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
            f"--user-data-dir={prof}",
            f"--window-size={REEL_WIDTH},{REEL_HEIGHT}",
            "--hide-scrollbars",
            "--virtual-time-budget=2500",
            f"--screenshot={os.path.abspath(out_png)}",
            html_url,
        ],
        capture_output=True, text=True, timeout=30,
    )
    if res.returncode != 0 or not os.path.exists(out_png):
        raise SystemExit(f"Falló Chrome headless para gráfico (rc={res.returncode}): {res.stderr}")
    return out_png


def create_vignette_png(out_png, width=REEL_WIDTH, height=REEL_HEIGHT):
    """Genera un PNG RGBA liviano con degradado cinematográfico suave (sin dependencias externas)."""
    raw = bytearray()
    for y in range(height):
        if y < 220:
            a = int(round(92 * (1.0 - y / 220.0) ** 1.6))
        elif y > 1160:
            t = (y - 1160) / float(height - 1160)
            a = int(round(192 * (t ** 1.5)))
        else:
            a = 0
        # 1 fila: filtro 0 + width píxeles RGBA (#0A0C14, a)
        row = bytes([0]) + bytes([10, 12, 20, a]) * width
        raw.extend(row)

    def _chunk(tag, payload):
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    with open(out_png, "wb") as f:
        f.write(png)
    return out_png


def _download_photo_for_beat(query, wiki_subject, section, dest_path, used_credits):
    if wiki_subject:
        cr = base.download_wikipedia_pageimage(wiki_subject, dest_path)
        if cr and cr not in used_credits:
            used_credits.add(cr)
            return cr

    queries = []
    if query:
        queries.append(query)
        words = query.split()
        if len(words) > 2:
            queries.append(" ".join(words[:2]))
    queries.extend(base.SECTION_PHOTO_FALLBACKS.get(section, ["city skyline dusk"]))

    for q in queries:
        for fn in (base.download_unsplash_photo, base.download_pixabay_photo, base.download_pexels_photo):
            cr = fn(q, dest_path)
            if cr and cr not in used_credits:
                used_credits.add(cr)
                return cr
        cr = base.download_best_commons_photo(q, dest_path)
        if cr and cr not in used_credits:
            used_credits.add(cr)
            return cr
    return None


def resolve_beat_media(beats, api_key, section, source_label, out_dir):
    """Resuelve el archivo visual real (video, gráfico, ilustración o foto) para cada beat."""
    used_video_ids = set()
    used_photo_credits = set()
    credits = []
    resolved = []

    video_fallbacks = SECTION_VIDEO_FALLBACKS.get(section, ["city skyline night", "world globe"])

    for idx, beat in enumerate(beats):
        vtype = (beat.get("visual_type") or "video").strip().lower()
        query = (beat.get("query") or "").strip()
        wiki_subject = (beat.get("wiki_subject") or "").strip()
        item = dict(beat)
        item["resolved_type"] = None
        item["media_path"] = None

        if vtype == "graphic" and isinstance(beat.get("graphic"), dict):
            png_path = os.path.join(out_dir, f"beat_{idx:02d}_graphic.png")
            render_graphic_png(beat["graphic"], section, source_label, png_path)
            item["resolved_type"] = "graphic"
            item["media_path"] = png_path
            resolved.append(item)
            continue

        if vtype == "illustration" and beat.get("illustration_prompt"):
            ill_path = os.path.join(out_dir, f"beat_{idx:02d}_illust.png")
            cr = generate_gemini_illustration(api_key, beat["illustration_prompt"], ill_path)
            if cr:
                item["resolved_type"] = "illustration"
                item["media_path"] = ill_path
                credits.append(cr)
                resolved.append(item)
                continue
            # Si no hay cuota de imagen, degradar a video o foto
            vtype = "video"

        if vtype == "video":
            mp4_path = os.path.join(out_dir, f"beat_{idx:02d}_vid.mp4")
            q_tries = [q for q in [query, " ".join(query.split()[:2]) if len(query.split()) > 2 else ""] if q]
            q_tries.extend(video_fallbacks)
            cr = None
            for q in q_tries:
                cr = download_pixabay_video(q, mp4_path, used_video_ids)
                if cr:
                    break
            if cr:
                item["resolved_type"] = "video"
                item["media_path"] = mp4_path
                credits.append(cr)
                resolved.append(item)
                continue
            # Si falló video (ej. sin PIXABAY_API_KEY), caer a foto dinámica
            vtype = "photo"

        # Foto real con movimiento de cámara variado
        jpg_path = os.path.join(out_dir, f"beat_{idx:02d}_photo.jpg")
        cr = _download_photo_for_beat(query, wiki_subject, section, jpg_path, used_photo_credits)
        if cr and os.path.exists(jpg_path):
            item["resolved_type"] = "photo"
            item["media_path"] = jpg_path
            credits.append(cr)
        else:
            # Último recurso: tarjeta gráfica limpia del texto del beat
            png_path = os.path.join(out_dir, f"beat_{idx:02d}_fallback.png")
            render_graphic_png(
                {"eyebrow": section, "big_stat": section[:10], "label": beat.get("text", "")[:50], "subtext": ""},
                section, source_label, png_path,
            )
            item["resolved_type"] = "graphic"
            item["media_path"] = png_path

        resolved.append(item)

    return resolved, credits


def render_beat_clip(beat, idx, out_dir):
    """Normaliza un beat individual (video, gráfico, ilustración o foto) a MP4 1080x1920 @ 30fps."""
    ffmpeg = shutil.which("ffmpeg")
    dur = max(1.0, float(beat["end_sec"]) - float(beat["start_sec"]))
    frames = max(30, int(round(dur * REEL_FPS)))
    clip_mp4 = os.path.join(out_dir, f"clip_{idx:02d}.mp4")
    media_path = beat["media_path"]
    rtype = beat["resolved_type"]

    if rtype == "video":
        vf = (
            f"scale={REEL_WIDTH}:{REEL_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={REEL_WIDTH}:{REEL_HEIGHT},setsar=1,"
            f"fps={REEL_FPS},eq=contrast=1.05:saturation=1.08,format=yuv420p"
        )
        cmd = [
            ffmpeg, "-y",
            "-stream_loop", "-1",
            "-i", media_path,
            "-t", f"{dur:.3f}",
            "-an",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
            "-r", str(REEL_FPS), "-pix_fmt", "yuv420p",
            clip_mp4,
        ]
    elif rtype == "graphic":
        # Entrada con punch rápido (1.07 -> 1.0 en los primeros 10 frames) + respiración suave
        vf = (
            f"scale=1200:2134:force_original_aspect_ratio=increase,crop=1200:2134,setsar=1,"
            f"zoompan=z='if(lte(on,10),1.07-on*0.007,min(1.0+(on-10)*0.0004,1.04))':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={REEL_WIDTH}x{REEL_HEIGHT}:fps={REEL_FPS},format=yuv420p"
        )
        cmd = [
            ffmpeg, "-y",
            "-loop", "1", "-t", f"{dur:.3f}", "-i", media_path,
            "-t", f"{dur:.3f}",
            "-an", "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
            "-r", str(REEL_FPS), "-pix_fmt", "yuv420p",
            clip_mp4,
        ]
    else:
        # Foto o ilustración: 4 movimientos dinámicos variados (pan L->R, pan R->L, punch zoom-in, zoom-out)
        move = idx % 4
        if move == 0:
            vf = (
                f"scale=1400:2488:force_original_aspect_ratio=increase,crop=1400:2488,setsar=1,"
                f"zoompan=z='min(1.0+on*{0.14 / max(1, frames):.5f},1.15)':"
                f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={frames}:s={REEL_WIDTH}x{REEL_HEIGHT}:fps={REEL_FPS},"
                f"eq=contrast=1.06:saturation=1.08,format=yuv420p"
            )
        elif move == 1:
            # Panorámica suave izquierda -> derecha
            vf = (
                f"scale=1480:1920:force_original_aspect_ratio=increase,crop=1480:1920,setsar=1,"
                f"crop={REEL_WIDTH}:{REEL_HEIGHT}:x='(in_w-out_w)*t/{dur:.3f}':y=0,"
                f"fps={REEL_FPS},eq=contrast=1.06:saturation=1.08,format=yuv420p"
            )
        elif move == 2:
            # Panorámica suave derecha -> izquierda
            vf = (
                f"scale=1480:1920:force_original_aspect_ratio=increase,crop=1480:1920,setsar=1,"
                f"crop={REEL_WIDTH}:{REEL_HEIGHT}:x='(in_w-out_w)*(1-t/{dur:.3f})':y=0,"
                f"fps={REEL_FPS},eq=contrast=1.06:saturation=1.08,format=yuv420p"
            )
        else:
            # Zoom-out cinematográfico (1.16 -> 1.01)
            vf = (
                f"scale=1400:2488:force_original_aspect_ratio=increase,crop=1400:2488,setsar=1,"
                f"zoompan=z='max(1.16-on*{0.15 / max(1, frames):.5f},1.01)':"
                f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={frames}:s={REEL_WIDTH}x{REEL_HEIGHT}:fps={REEL_FPS},"
                f"eq=contrast=1.06:saturation=1.08,format=yuv420p"
            )
        cmd = [
            ffmpeg, "-y",
            "-loop", "1", "-t", f"{dur:.3f}", "-i", media_path,
            "-t", f"{dur:.3f}",
            "-an", "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
            "-r", str(REEL_FPS), "-pix_fmt", "yuv420p",
            clip_mp4,
        ]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0 or not os.path.exists(clip_mp4):
        raise SystemExit(f"Falló render del beat {idx} ({rtype}):\n{res.stderr[-1000:]}")
    return clip_mp4


def mix_audio_track(voice_path, beats, mood, total_duration, out_audio):
    """Mezcla voz normalizada + cama musical con sidechain ducking + SFX sincronizados por beat."""
    ffmpeg = shutil.which("ffmpeg")
    bed_name = MOOD_TO_BED.get(mood, "bed_science.mp3")
    bed_path = os.path.join(AUDIO_DIR, bed_name)

    sfx_map = {
        "impact": os.path.join(AUDIO_DIR, "sfx_impact.mp3"),
        "whoosh": os.path.join(AUDIO_DIR, "sfx_whoosh.mp3"),
        "pop": os.path.join(AUDIO_DIR, "sfx_pop.mp3"),
    }

    # Recopilar eventos SFX respetando mínimo 1.6s entre efectos para no saturar
    sfx_events = []
    last_sfx_t = -9.0
    for idx, beat in enumerate(beats):
        sfx_kind = (beat.get("sfx") or "none").strip().lower()
        if idx == 0 and sfx_kind == "none":
            sfx_kind = "impact"
        if sfx_kind not in sfx_map or not os.path.exists(sfx_map[sfx_kind]):
            continue
        t_sec = max(0.0, float(beat["start_sec"]))
        if t_sec - last_sfx_t < 1.6 and idx > 0:
            continue
        sfx_events.append((sfx_kind, int(round(t_sec * 1000))))
        last_sfx_t = t_sec

    cmd = [ffmpeg, "-y", "-i", voice_path]
    has_bed = os.path.exists(bed_path)
    if has_bed:
        cmd.extend(["-stream_loop", "-1", "-i", bed_path])

    sfx_start_idx = 2 if has_bed else 1
    for kind, _ in sfx_events:
        cmd.extend(["-i", sfx_map[kind]])

    filters = []
    # Voz limpia, potente y nivelada
    filters.append(
        "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
        "highpass=f=85,loudnorm=I=-15:TP=-1.5:LRA=9,apad,atrim=0:"
        f"{total_duration:.3f},asplit=2[v_main][v_sc]"
    )

    mix_labels = ["[v_main]"]
    if has_bed:
        fade_out_start = max(0.5, total_duration - 1.2)
        filters.append(
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{total_duration:.3f},volume=0.22,"
            f"afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_start:.3f}:d=1.2[bed_raw]"
        )
        filters.append(
            "[bed_raw][v_sc]sidechaincompress=threshold=0.025:ratio=4.5:attack=20:release=260[bed_duck]"
        )
        mix_labels.append("[bed_duck]")

    for i, (kind, delay_ms) in enumerate(sfx_events):
        inp = sfx_start_idx + i
        vol = "0.42" if kind == "impact" else ("0.36" if kind == "pop" else "0.34")
        filters.append(
            f"[{inp}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol},adelay={delay_ms}|{delay_ms},apad,atrim=0:{total_duration:.3f}[sfx{i}]"
        )
        mix_labels.append(f"[sfx{i}]")

    filters.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,"
        f"alimiter=limit=0.95[aout]"
    )

    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", "[aout]",
        "-t", f"{total_duration:.3f}",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        out_audio,
    ])
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if res.returncode != 0 or not os.path.exists(out_audio):
        raise SystemExit(f"Falló mezcla de audio/SFX:\n{res.stderr[-1200:]}")
    print(f"[INFO] Audio mezclado: bed={bed_name if has_bed else 'none'}, sfx={len(sfx_events)} eventos")
    return out_audio


def _escape_drawtext(text):
    return (
        text.replace("\\", r"\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("%", r"\%")
    )


def render_v2_reel(resolved_beats, voice_path, ass_path, out_mp4, section, is_breaking, mood, total_duration, out_dir):
    """Ensambla el Reel V2 full-bleed 1080x1920 @ 30fps con clips dinámicos, karaoke y mezcla SFX."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("No se encontró ffmpeg en el sistema.")

    clip_paths = [render_beat_clip(b, i, out_dir) for i, b in enumerate(resolved_beats)]
    concat_list = os.path.join(out_dir, "concat.txt")
    with open(concat_list, "w", encoding="utf-8") as f:
        for cp in clip_paths:
            safe_cp = os.path.abspath(cp).replace("'", "'\\''")
            f.write(f"file '{safe_cp}'\n")

    mixed_audio = os.path.join(out_dir, "mix.m4a")
    mix_audio_track(voice_path, resolved_beats, mood, total_duration, mixed_audio)

    vignette_png = os.path.join(out_dir, "vignette.png")
    create_vignette_png(vignette_png)

    font_extrabold = os.path.join(FONTS_DIR, "Montserrat-ExtraBold.ttf")
    if not os.path.exists(font_extrabold):
        font_extrabold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    badge_bg = "0xE03E2D@0.92" if is_breaking else "0x12121A@0.78"
    badge_raw = section.upper()[:20]
    badge_text = _escape_drawtext(badge_raw)
    badge_w = max(170, min(420, len(badge_raw) * 19 + 54))
    brand_text = _escape_drawtext("EL OTRO TITULAR")
    ass_escaped = ass_path.replace("\\", "/").replace(":", r"\:")
    fonts_escaped = FONTS_DIR.replace("\\", "/").replace(":", r"\:")

    # Full-bleed limpio: viñeta degradada suave + pill de sección SOLO en gancho (0..2.5s) + micro-marca discreta + karaoke ASS
    vf = (
        f"[0:v][1:v]overlay=0:0:format=auto,"
        f"drawbox=x=56:y=118:w={badge_w}:h=58:color={badge_bg}:t=fill:enable='between(t,0,2.5)',"
        f"drawbox=x=56:y=118:w={badge_w}:h=58:color=0xFF7361@0.95:t=3:enable='between(t,0,2.5)',"
        f"drawtext=fontfile='{font_extrabold}':text='{badge_text}':fontcolor=white:fontsize=25:x=80:y=134:enable='between(t,0,2.5)',"
        f"drawtext=fontfile='{font_extrabold}':text='{brand_text}':fontcolor=white@0.68:fontsize=23:x=w-text_w-56:y=136:"
        f"shadowcolor=0x000000@0.65:shadowx=0:shadowy=2,"
        f"ass='{ass_escaped}':fontsdir='{fonts_escaped}',"
        f"format=yuv420p[vout]"
    )

    cmd = [
        ffmpeg, "-y",
        "-f", "concat", "-safe", "0", "-i", concat_list,
        "-i", vignette_png,
        "-i", mixed_audio,
        "-filter_complex", vf,
        "-map", "[vout]",
        "-map", "2:a:0",
        "-t", f"{total_duration:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-r", str(REEL_FPS), "-g", str(REEL_FPS * 2),
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        out_mp4,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if res.returncode != 0 or not os.path.exists(out_mp4):
        raise SystemExit(f"Falló ensamble final del Reel V2 (rc={res.returncode}):\n{res.stderr[-1500:]}")
    return total_duration


def main():
    parser = argparse.ArgumentParser(description="Genera y publica Reels dinámicos V2 (9:16) para El Otro Titular.")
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
    print(f"[INFO] Artículos recopilados para video V2: {len(items)}")
    if len(items) < 2:
        print("Sin video en este turno (muy pocos artículos RSS)")
        return

    decision = call_gemini_reel_editor(api_key, items, video_history)
    if not decision.get("has_video"):
        print(f"Sin video en este turno ({decision.get('reason', 'sin noticia apta')})")
        return

    beats = [b for b in (decision.get("beats") or []) if isinstance(b, dict) and (b.get("text") or "").strip()]
    if len(beats) < 3:
        raise SystemExit(f"Gemini devolvió muy pocos beats ({len(beats)}) para el storyboard V2.")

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

    mood = (decision.get("mood") or SECTION_DEFAULT_MOOD.get(section, "science")).strip().lower()
    if mood not in MOOD_TO_BED:
        mood = SECTION_DEFAULT_MOOD.get(section, "science")

    topic_key = (decision.get("topic_key") or "").strip().lower()
    if topic_key and any(h.get("topic_key", "").lower() == topic_key for h in video_history.get("published", [])):
        print(f"Sin video en este turno (topic_key ya usado en video: {topic_key})")
        return

    os.makedirs(OUT_VIDEO_DIR, exist_ok=True)
    voice_path = os.path.join(OUT_VIDEO_DIR, "voice.mp3")
    ass_path = os.path.join(OUT_VIDEO_DIR, "subtitles.ass")
    mp4_path = os.path.join(OUT_VIDEO_DIR, "reel.mp4")

    full_script = " ".join(b["text"].strip() for b in beats)
    voice = base.get_config("REEL_TTS_VOICE", DEFAULT_TTS_VOICE)
    rate = base.get_config("REEL_TTS_RATE", DEFAULT_TTS_RATE)
    audio_dur, word_timings, tts_provider = synthesize_voiceover(full_script, voice_path, voice=voice, rate=rate)
    total_dur = min(MAX_DURATION_SEC, max(MIN_DURATION_SEC, audio_dur + 0.7))

    aligned_beats = align_beats_to_timings(beats, word_timings, total_dur)
    build_karaoke_ass(word_timings, ass_path, is_breaking=is_breaking)

    source_label = " + ".join(src["source"] for src in chosen[:2])
    resolved_beats, visual_credits = resolve_beat_media(aligned_beats, api_key, section, source_label, OUT_VIDEO_DIR)

    mix_summary = {}
    for rb in resolved_beats:
        rt = rb["resolved_type"]
        mix_summary[rt] = mix_summary.get(rt, 0) + 1
    print(f"[INFO] Storyboard V2 ({len(resolved_beats)} planos): {mix_summary} | mood={mood}")

    render_v2_reel(
        resolved_beats=resolved_beats,
        voice_path=voice_path,
        ass_path=ass_path,
        out_mp4=mp4_path,
        section=section,
        is_breaking=is_breaking,
        mood=mood,
        total_duration=total_dur,
        out_dir=OUT_VIDEO_DIR,
    )
    print(f"[INFO] Reel V2 renderizado: {mp4_path} ({total_dur:.1f}s, {os.path.getsize(mp4_path)} bytes, TTS={tts_provider})")

    headline = decision["headline"].strip()
    caption_text = (decision.get("caption") or headline).strip()
    sources_to_cite = chosen[:2]
    header_label = "Fuentes verificadas:" if len(sources_to_cite) > 1 else "Fuente verificada:"
    comment_lines = [header_label]
    for src in sources_to_cite:
        comment_lines.append(f"- {src['source']} ({src['published_hn']}): {src['url']}")
    uniq_credits = list(dict.fromkeys(visual_credits))
    if uniq_credits:
        comment_lines.append("Créditos visuales: " + " | ".join(uniq_credits[:4]))
    comment_text = "\n".join(comment_lines)

    desc_file = os.path.join(OUT_VIDEO_DIR, "caption.txt")
    cmt_file = os.path.join(OUT_VIDEO_DIR, "comment.txt")
    with open(desc_file, "w", encoding="utf-8") as f:
        f.write(caption_text + "\n")
    with open(cmt_file, "w", encoding="utf-8") as f:
        f.write(comment_text + "\n")

    print(f"=== REEL V2 GENERADO [{section} | {news_type} | state={args.state}] ===")
    print(f"Titular: {headline}")
    print(f"Planos: {mix_summary} | Guion: {full_script}")
    print(f"\nDescripción:\n{caption_text}")
    print(f"\nComentario:\n{comment_text}")

    if args.dry_run:
        print(f"[DRY-RUN] Reel V2 listo en: {mp4_path}")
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
        raise SystemExit(f"Falló publicación de Reel V2 en Facebook:\n{pub_res.stderr}\n{pub_res.stdout}")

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
