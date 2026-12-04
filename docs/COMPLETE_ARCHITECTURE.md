# PFA-Dialyse — Complete Architecture

Date: 2026-12-04
Scope: audited, currently running system (local host) plus the Docker topology declared in `docker-compose.yml`.

This document describes what is actually implemented in the repository. It does not claim clinical
validation. Measurement acquisition, deterministic alerting and traceability are the authoritative
chain; every generative AI output is advisory and explicitly labelled.

---

## 1. System context

PFA-Dialyse monitors dialysis machines. It ingests two kinds of data:

1. **Telemetry** published over MQTT (`dialysis/machine/<machine_id>`): numeric values already
   produced by the machine or a simulator.
2. **Screen images** published on `dialysis/machine/<machine_id>/image`: an AI/OCR service extracts
   seven numeric fields from a photo of the generator display.

Both paths converge on the same validation, persistence and alerting pipeline. Alerts are computed
by deterministic code; AI is never allowed to create, suppress or reclassify a critical alert.

### Actors

| Actor | Interface | Main capability |
|---|---|---|
| Nurse / technician | Next.js web, Flutter app | live monitoring, alerts, acknowledge/resolve |
| Doctor | Next.js web, Flutter app | patients, sessions, reports, alerts |
| Admin | Next.js web, Django admin, API | users, machines, agents, supervision |
| Raspberry Pi (edge) | MQTT publisher + REST push | capture screen, publish telemetry/image |
| n8n | webhook receiver | external automation for critical alerts |
| Operators | CLI / Django management commands | health, agents, notifications, evaluation |

---

## 2. Runtime components

| Component | Technology | Entry point | Responsibility |
|---|---|---|---|
| Web UI | Next.js 16.5.0, React 19.2, Tailwind 4.1.3 | `app/web` | dashboards, patients, machines, staff, monitoring, demo |
| API | Django 5.2.4 + DRF | `app/api/django` | auth, REST API, legacy pages, business rules |
| AI service | FastAPI + Uvicorn | `app/api/ai/qwen_api.py` | image OCR, text analysis, bilingual explanation |
| Provider layer | `app/api/ai/ai_provider.py` | shared library | Gemini first, documented Ollama fallback, schemas, retries |
| MQTT listener | paho-mqtt + Django ORM | `app/api/mqtt/mqtt_listener.py` | ingest telemetry/images, validate, persist, alert |
| Broker | Eclipse Mosquitto 2 | `docker/mosquitto.conf` | message transport |
| Notification worker | Django management command | `monitoring/management/commands/run_notification_worker.py` | drain durable outbox to n8n |
| n8n | `n8nio/n8n:3.4.4` (pinned digest) | `docker/n8n/workflows` | external critical-alert workflow |
| Mobile app | Flutter 3.44.8 / Dart 3.12.2 | `app/mobile` | nurse/doctor mobile workflows |
| Database | SQLite (development default) | `db.sqlite3` | patients, sessions, measurements, alerts, outbox, events |
| Agents | `monitoring/agents/` | registry + orchestration | six structured, observable agents |

### Docker Compose services

`web`, `api`, `ai`, `css` (legacy assets), `mqtt`, `listener`, `notification-worker`, `n8n`.
Named volumes: `mosquitto-data`, `web-node-modules`, `legacy-css-node-modules`, `n8n-data`.
Networks: default plus `n8n_internal` for `api`, `listener`, `notification-worker`, `n8n`.

`api` and `ai` share the image `dialyse-backend` (built from `app/api/Dockerfile`). `api` is
health-checked through `/`; `ai` through `/health`; `n8n` through `/healthz/readiness`.

---

## 3. End-to-end data flows

### 3.1 Telemetry path

```
machine / simulator
   │  MQTT dialysis/machine/<id>
   ▼
mqtt_listener
   │  resolve machine + active session
   │  validate_dialysis_data()          (plausibility, PA/PV inversion, per-field status)
   │  persist LiveMeasurement          (source, status, field_status, rules_version)
   │  analyser_mesure()                 (deterministic thresholds, cooldown, escalation)
   │  mirror monitoring.Alerte          (structured values + threshold type)
   │  enqueue NotificationOutbox        (one row per alert/channel)
   ▼
notification worker ──► n8n webhook (critical alerts)
```

On failure the listener never invents a value. It persists a trace row with `INVALID` status and
null measurements, or rejects unknown machines/malformed payloads.

### 3.2 Image path

```
camera / Raspberry Pi
   │  MQTT dialysis/machine/<id>/image
   ▼
mqtt_listener
   │  image signature + size validation
   ▼
FastAPI /analyze
   │  ai_provider.generate_json(schema=OCR_EXTRACTION_SCHEMA)
   │     Gemini (if configured) ── failure ──► Ollama vision model
   │  sanitise numbers, compute extraction_status (OK/PARTIAL/NO_DATA/FAILED)
   ▼
mqtt_listener
   │  validate, persist (acquisition source MQTT_IMAGE, extraction_source Gemini/Ollama)
   │  deterministic alerting
   ▼
dashboard / alerts
```

`source` describes the **acquisition channel**; `extraction_source` describes the **OCR engine**.
They are deliberately separated so an OCR provider can never overwrite provenance.

### 3.3 Agent workflow

```
measurement ─► measurement_validation
             ─► alert_detection (deterministic)
             ─► alert_analysis (optional AI, bilingual)
             ─► advice_generation (optional AI)
             ─► notification (durable outbox)
             ▲
        alert_supervisor (order, dedup, aggregation)
```

See `docs/AGENTS_AUDIT.md` for the detailed contract.

---

## 4. Six-agent layer

Package: `app/api/django/monitoring/agents/`

| Module | Agent | Delegates to |
|---|---|---|
| `measurement_validation.py` | `measurement_validation` | `monitoring.validation.validate_dialysis_data` |
| `alert_detection.py` | `alert_detection` | `monitoring.alerte.analyser_mesure` |
| `alert_analysis.py` | `alert_analysis` | `monitoring.ai_service.explain_alert_bilingual` + deterministic guidance |
| `advice_generation.py` | `advice_generation` | `monitoring.ai_service.analyze_measurement` |
| `alert_supervisor.py` | `alert_supervisor` | child agents + `monitoring.notifications` |
| `notification.py` | `notification` | `monitoring.notifications.process_notification_outbox` |

`base.py` provides correlation IDs, timing, structured `AgentResult`, error capture and
`PipelineEvent` journaling. `registry.py` provides discovery, aliases, health and execution.
`orchestration.py` runs the full pipeline on real database rows.

Agents never raise to their caller. Statuses are `OK`, `DEGRADED`, `FAILED`, `SKIPPED`; health is
`OK`, `WARNING`, `ERROR`.

---

## 5. Backend structure

Django apps: `accounts`, `machines`, `patients`, `seances`, `monitoring`, `api`, `core`.

Key models:

- `accounts`: `Role`, `User`, `Profile`, `PasswordResetRequest`, `UserActivity`
- `machines`: `Machine`, `RaspiDevice`, `VitalReading`, `ConversationLog`
- `monitoring`: `LiveMeasurement`, `PipelineEvent`, `SystemAlert`, `TrendAnalysis`,
  `NotificationOutbox`, `Alerte`
- `patients`: `Patient`
- `seances`: `Seance`, `PreSessionMeasurements`, `PostSessionMeasurements`, `Alert`, `RapportSeance`

Migrations present (non-initial): accounts 2, machines 2, monitoring 11, patients 1, seances 6.

Role-based access is enforced by DRF permissions and explicit view checks. Edge ingestion uses an
API key (`EDGE_API_KEY`) separate from user sessions.

---

## 6. Frontend structure

Next.js App Router (`app/web/app`):

| Route | Purpose |
|---|---|
| `/` | landing / redirect |
| `/connexion` | login |
| `/patients` | patient list and actions |
| `/machines` | machine management |
| `/docteurs` | doctors |
| `/nurses` | nurses |
| `/monitoring/dashboard` | aggregate monitoring |
| `/monitoring/surveillance` | live surveillance |
| `/demo` | guided demo experience |

Shared components live in `app/web/components/` (`api.js`, `dashboard-overview.jsx`,
`live-surveillance.jsx`, `resource-list.jsx`, `workspace-shell.jsx`, etc.).
The server-side proxy target is `DJANGO_API_ORIGIN` (default `http://api:8000` in Compose).

## 7. Flutter structure

Feature-first architecture under `app/mobile/lib/features/`: authentication, dashboard, monitoring,
alerts history, patients, machines, devices, staff, profile, seances, surveillance. Shared
infrastructure in `lib/core/` (Dio client, secure storage, router, permissions, theme, widgets).
State management: Riverpod; navigation: go_router; persistence: secure storage + shared preferences.

---

## 8. Trust boundaries and safety rules

1. **Deterministic first.** Threshold, cooldown, escalation and alert lifecycle are pure code.
2. **AI is advisory.** Every AI output carries `ai_generated`, provider/model and a disclaimer.
3. **No invented measurements.** Failed OCR produces null values with an explicit failure status.
4. **Traceability.** Alerts reference persisted measurements; agents journal correlation IDs.
5. **Degradation is explicit.** Missing AI/webhook yields `DEGRADED`, not silent success.
6. **Secrets stay server-side.** `GEMINI_API_KEY` is never sent to web, mobile or listener.
7. **Simulation is labelled.** Simulated measurements produce alerts prefixed `⚠ SIMULATION` and
   are classified as non-clinical by `monitoring.provenance`.

---

## 9. Deployment topologies

### Local development (verified on this host)

- Django `runserver` on `:8000`
- FastAPI AI service on `:8001`
- Mosquitto on `:1883` (native process observed)
- Next.js `next dev`/`next build`
- Ollama on `:11434` with `qwen2.5:3b` and `qwen2.5vl:3b`

### Docker Compose (configuration validated; daemon was not running on 2026-12-04)

`docker compose config` succeeds. Full stack start, health checks and container E2E remain pending
until Docker Desktop's Linux engine is available.

### Edge / Raspberry Pi

The Pi should publish telemetry/images over MQTT and may call `/api/push/` with the edge key. Running
a 3B vision model on the Pi is not recommended; see `docs/MODEL_COMPATIBILITY.md`.

---

## 10. File map (high-signal paths)

```
app/api/ai/ai_provider.py          provider chain, schemas, fallback
app/api/ai/qwen_api.py             FastAPI OCR/text service
app/api/mqtt/mqtt_listener.py      ingestion, validation, persistence, alert hook
app/api/django/monitoring/         validation, alerts, AI service, supervisor,
                                   notifications, agents, observability
app/api/django/api/                REST API + agent endpoints
app/api/django/*/models.py         domain models
app/web/                           Next.js UI
app/mobile/                        Flutter app
docker-compose.yml                 service topology
scripts/evaluate_ocr.py            OCR evaluation harness
scripts/make_synthetic_dataset.py  synthetic panel generator
test_mqtt_integration.py           isolated MQTT integration (Docker or --local)
test_e2e_pipeline.py               database pipeline E2E
```

---

## 11. Known architectural limitations

- SQLite is the default database; it is suitable for this demonstrator but not for multi-writer
  clinical production. WAL is enabled for the integration scenario.
- The AI service is a single process; there is no model queue or GPU scheduling.
- Gemini free tier is unavailable for the configured project (HTTP 403), so the effective live
  provider is Ollama.
- Docker container health, restart persistence and container E2E could not be re-executed on
  2026-12-04 because the Docker daemon was down.
- No real generator image dataset or Raspberry Pi hardware was available; OCR accuracy is measured
  on synthetic panels only.
