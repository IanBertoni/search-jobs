# job-search

- Este proyecto es para buscar trabajo remoto (Data & AI Engineer) y generar ingresos freelance.
- El código de automatización debe escribirse en Python, usando TDD (pytest).
- Nunca automatizar el envío de propuestas en plataformas como Workana o Upwork, solo la recolección y scoring de ofertas.
- Mantener el código de scraping y matching dentro de la carpeta 02_automation.

## Estructura

- `01_assets/` — CV (`cv/`) y propuestas base (`pitch/`).
- `02_automation/` — scrapers y matcher (Python + pytest).
- `03_tracking/` — leads y postulaciones.
- `04_repos/` — repos de terceros solo como referencia; no importar código desde acá.

## Notas

- Reglas de ECC en `.claude/rules/` (common + python). Lo que sigue tiene prioridad sobre ellas:
- Para este proyecto, la cobertura mínima de tests es 60%, no 80%. Los scrapers se testean con HTML/JSON guardado en tests/fixtures/, no contra sitios reales. No se requieren tests E2E; alcanzan unit tests y tests de integración básicos. La prioridad es velocidad de iteración sobre rigor de producción.
- Scraping: respetar robots.txt y términos de cada sitio, rate-limit, preferir APIs o RSS públicos.

## Perfil en los pitches

- `inmo-monitor` tiene el código privado por confidencialidad, pero la arquitectura y las decisiones técnicas son públicas en `github.com/IanBertoni/inmo-monitor-showcase`. En pitches (sobre todo backend, data pipelines o sistemas distribuidos) se cita ese link; nunca "see the code". Esta regla está en `giga_prompt_private.txt` (Regla 4) y en `email_facts` de `01_assets/profile.json` (privado; lo usa el prompt de `cold_outreach.py`). Todo dato del candidato vive en `profile.json`: nada personal hardcodeado en el código.

## HN Radar y alertas (cada 30 min)

- `02_automation/radar_watch.py` es el punto de entrada del Programador de Tareas: corre `hn_radar.py` (hilos "Who is hiring?" y "Freelancer? Seeking freelancer?" vía la API de Algolia), redacta un pitch con Groq por cada post nuevo (máximo 5 por corrida, los más nuevos primero) y manda una alerta de Telegram con el link y el pitch. Links avisados en `03_tracking/hn_notified.json`. Necesita `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en `.env`.
- Filtro: el de `cold_outreach.py` sin la regla de "junior": remoto, un rol objetivo (Python, backend, data, AI…), sin dealbreakers (US only / visa, "Remote (región)" sin Worldwide, Global, LATAM, Argentina, Americas o una zona horaria, Senior/Lead/Staff, 3+ años, PhD). En el hilo de freelancers solo cuentan los posts "SEEKING FREELANCER" (los "SEEKING WORK" son competencia).
- Todos los pitches salen de `02_automation/pitch.py`, que usa `01_assets/pitch/giga_prompt_private.txt` **tal cual** como system prompt (nada de prompts fijos con stack forzado).
- `02_automation/ats_radar.py` apunta directo a las páginas de empleo de empresas remotas, no solo a agregadores: además de las startups LATAM, suma `PORTAL_COMPANIES` (30 boards de Greenhouse, Lever o Ashby verificados el 27/11, sacados de `03_tracking/company_portals.csv`). Las empresas del CSV que no usan esos ATS (GitHub, Automattic, Doist, Sourcegraph…) no entran. Filtro de títulos: `OFF_PROFILE_TITLE` (security, DevRel, Linux, SRE, mobile…) se descarta antes de Groq; `outbox_worthy` deja entrar un veredicto `stretch` solo si el título es prioritario (`PRIORITY_TITLE`: Python, data, AI, QA, soporte). La misma regla oculta los drafts y kits viejos en `OUTBOX.md`, `kit.py` y `kits/INDEX.md`.
- Get on Board también alimenta el OUTBOX: `ats_radar.fetch_getonboard` usa la API pública con las búsquedas de tech, QA y soporte (`GETONBOARD_SOURCES`; las de AI training siguen en el embudo de leads) y las convierte con `getonboard_jobs` al mismo formato que Greenhouse, Lever y Ashby. `fresh()` descarta lo publicado hace más de 15 días (`MAX_AGE_DAYS`) antes de Groq; las ofertas sin fecha ("?") se mantienen. Remotive está pausado: su feed da 404 y se saltea sin romper nada.
- Idioma del pitch: `pitch.offer_language` cuenta palabras comunes y `draft` agrega "Escribí el pitch en español/inglés" al mensaje de usuario; el giga prompt sigue intacto.
- `02_automation/outbox.py`: leads del ATS radar → Groq juzga solo las ofertas nuevas → pitch con el giga prompt → `03_tracking/OUTBOX.md`. Estado en `03_tracking/ats_outbox_state.json`; `python outbox.py --sent <link>` saca una oferta del outbox.
- `03_tracking/applied.txt` (`empresa | estado`, ignorado por git): `applied.py` saca esas empresas de `cold_outreach.py`, `radar_watch.py` y `outbox.py` antes de llamar a Groq. Agregá ahí cada postulación, rechazo o empresa no elegible.
- `02_automation/cv_tailor.py`: CV adaptado al ATS de una oferta (`--outbox <link>`, `--file` o stdin; `--cv` para otro HTML base, default `cv_html` de `profile.json` = `01_assets/cv/cv-ian-no-photo.html`). Groq extrae keywords y reescribe perfil y bullets; el guardrail en Python (`check_rewrite`) descarta toda reescritura que agregue una tecnología, cifra o años que ese texto no respalde. Las keywords faltantes van al reporte, nunca al CV. Sinónimos honestos en `SYNONYMS`. Salida en `03_tracking/cv_tailored/` (HTML + PDF con Chrome headless + `_report.md`).
- `02_automation/kit.py --top N [--max-age 30]`: kit de postulación por oferta del OUTBOX (sin enviar, de los últimos 30 días, máx. `MAX_PER_COMPANY` por empresa, sin las de `applied.txt`), más frescas primero. Arma una carpeta en `03_tracking/kits/<empresa>_<rol>/` con el CV adaptado (`cv_tailor`, PDF con el nombre del `<title>` del CV base), `pitch.md`, `kit.md` (link, cobertura ATS y pasos) y `kit.json`. `INDEX.md` separa "Para mandar" de "Cobertura baja" (<25%). Un kit existente se reutiliza sin llamar a Groq.
- `02_automation/followup.py`: postulaciones `pending` de `applications.csv` con 7+ días y sin seguimiento → un solo seguimiento por postulación (estado en `03_tracking/followup_state.json`). Si hay email (`03_tracking/contacts.txt`, `empresa | email`, o un email en la columna link): borrador de Gmail (solo con el token ya guardado, `cached_session`, nunca abre el navegador); si no, una nota de LinkedIn de 300 caracteres o menos, para mandar a mano. Textos en `03_tracking/FOLLOWUPS.md`. `outbox.py` lo corre a diario antes del digest de Telegram, que suma una línea. `python followup.py --dry-run` lista los vencidos.
- `cold_outreach.py --gmail-drafts` crea borradores en Gmail (scope `gmail.compose`, nunca envía). OAuth en `02_automation/.secrets/` (ignorado por git).

## Freelance Radar (desconectado de las alertas; solo manual)

- Fuente: `02_automation/freelancer_radar.py`, que usa la API JSON pública de Freelancer.com (`/api/projects/0.1/projects/active/`). Corre las queries python/scraping/automation/data/rag, espera 3 s entre requests y deduplica por id.
- Filtro duro: menos de 25 bids (primero los de menos de 5, después el resto; dentro de cada grupo, los más nuevos primero), presupuesto mínimo >= USD 50 (USD 15/h si es por hora; se convierte con `currency.exchange_rate`), una keyword del perfil, nada de Senior/Lead/UX-UI en el título y al menos un skill de dev (`DEV_SKILLS`). El radar en sí no usa LLM: deja los datos crudos (tabla + descripción completa) en `03_tracking/freelancer_leads.md`.
- Fallback con `reverse-api-engineer` (rae), instalado con `uv tool install reverse-api-engineer` y skill en `.claude/skills/reverse-api-engineer/`. Se usa solo si la API de Freelancer.com empieza a responder 403/429 (el radar lo loguea) o si un portal sin API **permite** el acceso automatizado:
  1. Preflight, sin browser ni costo: `reverse-api-engineer agent -p "fetch active projects with title, budget, bid count and link, including pagination" -u <url> --headless --dry-run`
  2. Captura (cobra tokens de Claude y tarda minutos; reportar `usage.total_cost_usd`): el mismo comando sin `--dry-run`, con `--json-stream > rae-run.ndjson` en background.
  3. Leer el cliente generado (`script_path`) antes de correrlo, y adaptarlo como scraper en `02_automation/scrapers/` con su fixture en `tests/fixtures/`.
- La v0.16 no tiene modo "collector": el equivalente es `agent`, que genera un cliente Python que exporta a JSON/CSV.
- Nunca usar rae contra sitios que prohíben scraping (Workana, Upwork). Los HAR y `scripts/` de rae pueden tener cookies y tokens: no se commitean.
