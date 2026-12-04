# Backend Audit — PFA-Dialyse

Date: 2026-12-04
Stack: Django 5.2.4, Django REST Framework, SQLite (development default), Python 3.11.3.

---

## 1. Verdict

| Check | Result |
|---|---|
| `python manage.py check` | **no issues** |
| Full test suite | **352 tests passed, 1 skipped** (221 s) |
| Agent + agent-API subset | **38 passed** (24 s) |
| Database E2E pipeline | **passed** |
| Migrations | present for all apps (see §3) |
| Missing migrations detected | none observed during tests |
| Existing data / files preserved | yes — no reset, no deletion, no migration rewrite |

The backend is functional and test-backed. The only blocker for a full Docker validation is the
Docker daemon, not the application code.

---

## 2. Applications

| App | Responsibility | Key files |
|---|---|---|
| `accounts` | roles, users, profiles, password reset, activity | `models.py`, `urls.py`, `views.py` |
| `machines` | dialysis machines, Raspberry Pi devices, vital readings | `models.py`, `urls.py` |
| `patients` | patient records | `models.py`, `urls.py` |
| `seances` | sessions, pre/post measurements, alerts, reports | `models.py`, `views.py`, `services.py` |
| `monitoring` | measurements, pipeline events, technical alerts, trends, outbox, mirror alerts, validation, alert engine, AI service, supervisor, notifications, agents | largest app |
| `api` | mobile/JSON API, agent API, demo API | `views.py`, `urls.py` |
| `core` | landing page, shared views | `views.py` |

Additional Django apps: `rest_framework`, `corsheaders` (as configured in settings).

---

## 3. Data model and migrations

Non-initial migrations present:

| App | Count |
|---|---:|
| `accounts` | 2 |
| `machines` | 2 |
| `monitoring` | 11 |
| `patients` | 1 |
| `seances` | 6 |

Key models:

- **accounts**: `Role`, `User`, `Profile`, `PasswordResetRequest`, `UserActivity`
- **machines**: `Machine`, `RaspiDevice`, `VitalReading`, `ConversationLog`
- **monitoring**: `LiveMeasurement`, `PipelineEvent`, `SystemAlert`, `TrendAnalysis`,
  `NotificationOutbox`, `Alerte`
- **patients**: `Patient`
- **seances**: `Seance`, `PreSessionMeasurements`, `PostSessionMeasurements`, `Alert`,
  `RapportSeance`

Notable design points:

- `LiveMeasurement` stores acquisition `source`, `extraction_source`, `extraction_model`,
  `extraction_status`, `extraction_latency_ms`, `field_status`, `validation_errors`, `rules_version`,
  `message_id`, `received_at`.
- `Alerte` is a structured mirror of a session `Alert`, carrying `parameter`, `measured_value`,
  `threshold`, `threshold_type`, `niveau`, `escalation_level`, `source_alert`.
- `NotificationOutbox` enforces one row per (alert, channel), with retry/backoff and
  `DEAD_LETTER`.
- `PipelineEvent` is the observability journal (component, severity, correlation ID, duration,
  details).

---

## 4. HTTP surface

Root routing (`PFA/urls.py`): `admin/`, `monitoring/`, `patients/`, `seances/`, `machines/`, `api/`.

### REST API (selected)

| Area | Endpoints |
|---|---|
| Auth | `POST /api/login/`, `POST /api/logout/`, `GET /api/profile/` |
| Patients | `GET/POST /api/patients/`, `GET/PATCH/DELETE /api/patients/<id>/` |
| Machines | `GET/POST /api/machines/`, `GET/PATCH/DELETE /api/machines/<id>/` |
| Sessions | `GET/POST /api/sessions/`, `GET /api/sessions/<uuid>/`, `start/`, `end/`, `cancel/`, `trends/` |
| Alerts | `GET /api/alerts/`, `GET /api/alerts/<id>/`, `ack/`, `start/`, `resolve/`, `explain/` |
| Staff | `/api/doctors/`, `/api/nurses/` (+ detail) |
| Dashboard | `GET /api/dashboard/` |
| Edge | `POST /api/push/`, `GET /api/seance/debit/`, `POST /api/ai/analyze/` |
| Monitoring | `/api/monitoring/`, `/api/monitoring/live/`, `/api/real-monitoring/` |
| Supervision | `/api/supervisor/health/`, `/api/system-alerts/`, `ack/` |
| Agents | `GET /api/agents/`, `POST /api/agents/<name>/run/` |
| n8n-facing | `/api/agent/resume-seance/`, `/api/agent/superadmin/` |
| Demo | `/api/demo/environment/`, `overview/`, `telemetry/`, `image/`, `image/synthetic/`, `runs/<id>/`, `history/` |

Legacy server-rendered pages also exist under the app URL prefixes.

---

## 5. Authentication and authorization

- Role model: Admin, Docteur, Infirmier, Technicien (plus patient-facing accounts where applicable).
- Mobile/API login issues a token; logout invalidates it.
- DRF permission classes plus explicit role checks in views.
- Agent endpoints:
  - `GET /api/agents/` allowed for Admin, Docteur, Infirmier, Technicien;
  - `POST /api/agents/<name>/run/` **Admin only**, whitelisted payload, `use_ai=false` by default.
- Edge ingestion uses `EDGE_API_KEY`, separate from user credentials.
- CSRF trusted origins and allowed hosts are environment-driven.
- Password reset and account creation flows are covered by tests.

Security tests: `api/test_security.py` plus 11 dedicated agent API tests. Anonymous access to
sensitive endpoints returns `401`; forbidden roles are rejected.

---

## 6. Validation, alerting, provenance

### Validation (`monitoring/validation.py`)

- plausibility bounds per field;
- PA/PV inversion detection;
- per-field status (`OK` / `INVALID` / missing);
- `VALIDATED`, `UNCERTAIN`, `INVALID`, extraction-failure states;
- rule version recorded on each measurement.

### Alerting (`monitoring/alerte.py`)

- deterministic thresholds from the session;
- cooldown window (`ALERT_COOLDOWN_MINUTES`, default 15);
- worsening margin (`ALERT_WORSENING_MARGIN`, default 0.20);
- escalation levels;
- idempotence and lifecycle (ack/start/resolve);
- session `Alert` + `monitoring.Alerte` mirror;
- notification enqueue;
- no AI dependency.

### Provenance (`monitoring/provenance.py`)

- distinguishes clinical vs simulated alerts;
- simulated alerts are prefixed `⚠ SIMULATION`;
- exposes source and simulated indicator to API/UI.

### Observability (`monitoring/observability.py`)

- correlation IDs;
- `PipelineEvent` rows for ingestion, AI, persistence, supervision, agents;
- severity and duration;
- no secret or image content in event details.

---

## 7. AI service integration

`monitoring/ai_service.py` provides:

- `analyze_measurement()` — structured analysis/advice;
- `explain_alert()` — single-language explanation;
- `explain_alert_bilingual()` — French + Arabic structured explanation;
- `build_alert_guidance()` — deterministic, authoritative guidance;
- `generate_session_summary()` — report narrative.

All calls go through `ai_provider` (Gemini → Ollama fallback). Every result carries `ok`,
`provider`, `model`, `error_code` and a disclaimer. Failure never raises into ingestion.

Fix applied during the audit: `_string_list()` accepts a string where a list of strings is expected,
because `qwen2.5:3b` returned `incertitudes_*` / `suggestions_*` as strings. A regression test was
added.

---

## 8. Test inventory

Test modules:

```
accounts/tests.py
api/tests.py
api/test_agents_api.py          (new, 11)
api/test_demo.py
api/test_security.py
core/tests.py
machines/tests.py
monitoring/tests.py
monitoring/test_agents.py       (new, 27)
monitoring/test_ai_provider.py
monitoring/test_hardening.py
monitoring/test_n8n_integration.py
monitoring/test_ocr_service.py
monitoring/test_pipeline.py     (+4 agent hook tests)
monitoring/test_simulator_conventions.py
patients/tests.py
seances/tests.py
```

Measured:

```text
Ran 352 tests in 221.029s
OK (skipped=1)
System check identified no issues (0 silenced).
```

The single skip is intentional (environment-dependent) and did not hide a failure.

---

## 9. Fixes and additions made during the audit

| Item | Change |
|---|---|
| Agent package | added `monitoring/agents/` (base, 6 agents, registry, orchestration, command) |
| Agent API | added `GET /api/agents/`, `POST /api/agents/<name>/run/` |
| MQTT hook | added `_detect_alerts()` with opt-in `AGENT_ENRICHMENT_*` flags |
| Bilingual parser | string-tolerant `_string_list()` + regression test |
| Notification agent | fixed missing `STATUS_DEGRADED` import |
| Tests | +27 agent, +11 API, +4 hook, +1 regression |
| Integration test | added `--local` mode and cross-platform log paths |

No existing endpoint, model, migration or business rule was removed.

---

## 10. Limitations

- SQLite is the default database. It is acceptable for a demonstrator; concurrent clinical use
  requires PostgreSQL (or equivalent) and connection pooling.
- The AI service is a single FastAPI process; no queue, no GPU scheduler.
- n8n delivery requires the Docker stack or a reachable webhook; otherwise the outbox retries and
  eventually dead-letters, by design.
- No load, soak or penetration test was performed. Security coverage is functional/role-based.
- Docker-dependent backend verification (container health, restart persistence) is pending.

---

## 11. Reproduce

```powershell
cd app/api/django
python manage.py check
python manage.py test
python manage.py agents_status
python manage.py test monitoring.test_agents api.test_agents_api
```
