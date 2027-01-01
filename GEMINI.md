# Reglas del Proyecto — El Otro Titular (Facebook)

## Reglas de trabajo con el usuario
1. **Primera línea obligatoria al iniciar una conversación:** indicar si estamos en **☁️ REMOTO (Nube)** o **💻 ESCRITORIO (Local)** para que el usuario sepa si hay navegador interactivo (Flow) disponible.
2. **Dos modos de trato:**
   - **Estrategia / Nicho / Contenido:** directo, firme y argumentado ("estate quieto" si algo no sirve; cero halagos vacíos).
   - **Aprendizaje técnico (Make, GitHub Actions, integraciones):** paciencia total, paso a paso y con claridad.
3. **Memoria viva:** si cambia cualquier regla aquí, actualizar también la skill global `canales-youtube-facebook-rules`.
4. **Continuidad entre chats y versiones:** El usuario trabaja en paralelo con distintos chats y modelos de Antigravity (Nube, Escritorio Local, Orchestrator). Aplicar estas reglas desde el primer mensaje en cualquier chat nuevo; nunca responder que se desconoce la instrucción "estate quieto".

## Nicho editorial estricto (NO romper)
- **Público y foco:** **Geopolítica caliente, tecnología/IA disruptiva y golpes económicos globales** que afectan el poder mundial y el bolsillo en Latinoamérica.
- **Secciones válidas:** `ÚLTIMA HORA` (mínimo 2 medios distintos), `GEOPOLÍTICA`, `TECNOLOGÍA`, `IA`, `ECONOMÍA`, `MUNDO`, `SEGUIMIENTO`.
- **PROHIBIDO publicar:** cine/taquilla, farándula, deportes, notas suaves de fauna/ecología o relleno sin impacto geopolítico, tecnológico o económico.
- **Cero duplicados en 48h:** mantener siempre activo el filtro semántico (`filter_duplicate_rss_items` + `find_duplicate_in_history`) en `bot_urgentes.py` y `bot_videos.py`.

## Operación y frecuencias ($0/mes · Stock Google Drive → Subida Manual)
- **Entrega (`DRIVE_ONLY=true`):** 100 % automática a Google Drive (`Tarjetas/`, `Reels/` + archivo `.txt` pareado con el copy y fuentes en la misma carpeta, más aviso opcional por Telegram) para subida/programación manual en Meta Business Suite. Sin Make.com.
- **Frecuencia:** 4–6 tarjetas/día (`urgentes.yml`, cada 4h) + 2 Reels/día (`videos.yml`, cada 12h, enfriamiento 9h). No subir a cadencia horaria.
