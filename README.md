# PFA — Dialyse

Dialysis monitoring project with a Next.js web client, Django API, Flutter
mobile app, and separate AI and MQTT processing services.

## Repository layout

```text
app/
  web/       Next.js web interface
  mobile/    Flutter app
  api/
    django/  Django project, domain apps, API, and admin
    ai/      FastAPI image analysis service
    mqtt/    MQTT listener and edge client
```

Docker Compose, broker configuration, scripts, local environment files, and
runtime data remain at the repository root.

## Run with Docker

Requires Docker Desktop. From the repository root:

```bash
docker compose up -d        # web, API, broker, AI service, MQTT listener
docker compose ps           # check health
docker compose logs -f      # follow services
docker compose down         # stop
```

| Service | Port | Purpose |
|---|---:|---|
| `web` | 3000 | Next.js interface; proxies API and legacy routes to Django |
| `api` | 8000 | Django API, admin, and pages still being migrated |
| `ai` | 8001 | FastAPI image analysis service |
| `mqtt` | 1883, 9001 | Mosquitto broker and WebSocket listener |
| `listener` | — | MQTT → AI → validation → database → alerts |

Open <http://localhost:3000> for the web app, <http://localhost:8000/admin/>
for Django admin, or <http://localhost:8001/health> for AI health.
Flutter continues to use the Django API on port 8000.

The Next.js app proxies `/api`, `/static`, and `/media` to Django. Routes that
have not yet moved to Next.js fall back to Django during the incremental UI
migration. Django session authentication and API responses remain authoritative.

### Configuration

Copy `.env.example` to `.env` and set credentials as needed. Docker Compose
mounts the repository into the Python services, keeping `db.sqlite3`, `media/`,
and the edge offline buffer on the host. Django applies migrations at startup.

#### Gemini OCR (service `ai`)

The image-analysis service (`app/api/ai/qwen_api.py`) uses **Gemini** as its
primary OCR provider and falls back to a local **Ollama** model when Gemini is
unconfigured or fails. The key is read only by the `ai` service, from a
dedicated, git-ignored `.env.ai` file (never `.env`, so it is not passed to
Django, the MQTT listener, the web app or the mobile app):

```bash
# .env.ai (git-ignored)
GEMINI_API_KEY=<your key>
GEMINI_MODEL=gemini-3.8-flash   # multimodal model, configurable
GEMINI_USE_SDK=1                # 1 = official google-genai SDK, 0 = REST
GEMINI_TIMEOUT_SECONDS=30
GEMINI_MAX_ATTEMPTS=3
```

The official `google-genai` SDK is the default transport; a direct REST call is
kept as an automatic fallback if the SDK is unavailable. Without a key, Gemini
is disabled and every field is returned as `null` with
`extraction_status = "FAILED"` — the service never invents a measurement.


The current Tailwind watcher builds styles for Django pages that have not moved
to Next.js yet. Next.js serves the shared files under `/static/` from its public
directory; Django also sees them through `STATICFILES_DIRS`:

```bash
docker compose up -d css
npm run css:build
python3 -I scripts/audit_css.py
```

### Common commands

```bash
docker compose exec api python manage.py createsuperuser
docker compose exec api python manage.py migrate
docker compose exec api python manage.py shell
```

### Supervision, tendances et évaluation

```bash
# Contrôles techniques (base, service IA, broker, fraîcheur, tampon)
docker compose exec api python manage.py monitor_health --json

# Tendance observée des paramètres d'une séance
docker compose exec api python manage.py analyse_tendance <session_id> --enregistrer

# Tests
cd app/api/django && python manage.py test
```

L'évaluation reproductible des modèles OCR vit dans `scripts/` :

```bash
python scripts/make_synthetic_dataset.py --out data/evaluation/synthetic
python scripts/evaluate_ocr.py --dataset data/evaluation/synthetic/dataset.json
```

### Outillage de recette

```bash
# Exécuter un script d'intégration sur une COPIE isolée de la base
# (les scripts en créerait et supprimeraient des enregistrements)
python scripts/run_isolated.py test_e2e_pipeline.py
python scripts/run_isolated.py run_real_image_validation.py

# Sonde HTTP vivante : contrôle d'accès, en-têtes, cycle de vie
docker compose exec -T api python /workspace/scripts/qa_live_probe.py

# Scénarios end-to-end sur la pile Docker (MQTT -> IA -> base -> alertes)
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
```

Voir `docs/DATA_RELIABILITY_AND_AGENTS.md` pour le détail des contrats
(fiabilité des données, cycle de vie des alertes, supervision, tendances,
assistant).

### Optional host services

Ollama remains an optional host integration and fails soft when absent:

- **Ollama** for image reading (`ollama serve` + `ollama pull qwen2.5vl:3b`).

n8n for critical-risk webhooks is part of the Compose stack. See
[`docs/N8N_INTEGRATION.md`](docs/N8N_INTEGRATION.md) for the local encryption
key setup, workflow import, and verification steps.

## Run without Docker

Start the Django API and companion services from the repository root:

```bash
pip install -r app/api/requirements.txt -r app/api/requirements-services.txt
cd app/api/django && python manage.py migrate && python manage.py runserver
```

In another terminal, start Next.js:

```bash
cd app/web
npm ci
npm run dev
```

The API defaults to `http://127.0.0.1:8000`. Set `DJANGO_API_ORIGIN` if Django
runs elsewhere. Flutter is under `app/mobile/`; see its README for Flutter
commands.
