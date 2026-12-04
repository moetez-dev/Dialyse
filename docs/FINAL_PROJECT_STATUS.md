# Final Project Status — PFA-Dialyse

Date: 2026-12-04
Status: **functional and demonstrable locally; Docker runtime validation pending the Docker daemon.**

This report replaces the previous status document, which is preserved as
`docs/FINAL_PROJECT_STATUS_LEGACY.md`.

---

## 1. Executive summary

The repository is in a working, test-backed state:

- the Django backend passes its full suite (**352 tests, 1 intentional skip**);
- the six monitoring agents are implemented, discoverable, executable and healthy (**6/6 OK**);
- the MQTT pipeline was exercised end to end against a real broker (**23/23 checks**);
- the AI/OCR path was measured live with **`qwen2.5vl:3b`** on synthetic panels (**6/6 images,
  42/42 fields exact**);
- Gemini is configured but blocked by the provider (HTTP 403 free tier); the documented Ollama
  fallback works;
- the Next.js frontend builds (**12/12 static pages**);
- the Flutter app analyzes clean and passes **31/31 tests**;
- the Docker Compose files validate statically, but the Docker daemon was **not running**, so
  container health, restart persistence and container E2E could not be re-executed today.

No feature, endpoint, model integration, agent, migration or database record was deleted or reset.
Existing status documentation was preserved under a `_LEGACY` name.

---

## 2. What works (verified)

### Backend and data

- Django 5.2.4 system check clean.
- 352 tests pass; 1 intentional skip.
- All apps and migrations present: accounts, machines, patients, seances, monitoring, api, core.
- Deterministic validation, per-field status, PA/PV inversion detection, rules versioning.
- Deterministic alerts with cooldown, escalation, idempotence, lifecycle and mirror alerts.
- Durable notification outbox with retries, backoff, anti-duplicate and dead-letter handling.
- Provenance separation: acquisition source vs OCR engine; simulation clearly labelled.
- Correlation IDs and `PipelineEvent` observability.
- Role-based API permissions; edge API key; admin-only agent execution.

### Six agents

| Agent | Health | Integration |
|---|---|---|
| `measurement_validation` | OK | delegates to `monitoring.validation` |
| `alert_detection` | OK | delegates to `monitoring.alerte` |
| `alert_analysis` | OK | bilingual FR/AR, deterministic guidance always present |
| `advice_generation` | OK | AI advice with safe non-conclusive fallback |
| `alert_supervisor` | OK | ordered workflow, dedup, status aggregation |
| `notification` | OK | durable outbox, retries, dead-letter |

- `GET /api/agents/` and `POST /api/agents/<name>/run/` are live and tested.
- MQTT enrichment is opt-in and cannot break ingestion.
- 42 new tests cover the agents, API and hook.

### MQTT

- Real local Mosquitto broker, isolated database, real listener process.
- 23/23 checks: telemetry, provenance, validation, alerts, cooldown, simulation labelling,
  no-value safety, unknown machine rejection, image failure safety, OCR persistence, malformed
  message resilience, duplicate prevention.

### AI / OCR

- `qwen2.5vl:3b`: 6/6 synthetic panels, all 7 fields exact, MAE 0, valid JSON.
- `qwen2.5:3b`: structured text and bilingual FR/AR explanations work.
- Gemini: configured, key loads, live call returns 403 (free tier unavailable).
- Fallback Gemini → Ollama verified with explicit `ollama_after_gemini_error`.
- No fabricated values on failure: nulls plus explicit `FAILED`/`INVALID` statuses.

### Frontend

- Next.js 16.5.0 production build succeeds.
- 12 static routes generated.
- Django proxy, media proxy and legacy fallback configured; trailing-slash loop handled.

### Mobile

- Flutter analyze: no issues.
- 31/31 unit/widget tests pass.
- Feature-first architecture, Riverpod/Dio/go_router, secure storage.

### Docker

- Base `docker compose config` valid (exit 0).
- Production overlay validates with required secrets (exit 0).
- Prior full-stack E2E log shows 11/11 controls (2026-12-02).

---

## 3. What is degraded or unavailable

| Item | Status | Impact | Mitigation |
|---|---|---|---|
| Docker daemon | down on 2026-12-04 | no container start/health/restart/E2E | start Docker Desktop; runbook in `DOCKER_AUDIT.md` |
| Gemini API | HTTP 403 free tier | external AI unavailable | Ollama fallback works and is labelled |
| Real clinical OCR | not available | OCR accuracy only measured on synthetic panels | collect a labelled real dataset next |
| GLM-OCR, SmolVLM-256M, PaddleOCR, Tesseract | not installed | cannot compare classical/small models | install and rerun the harness |
| Raspberry Pi / camera | no hardware | edge path tested only with synthetic publishers | validate on device |
| Frontend browser E2E | no suite | UI not functionally exercised in a browser | add Playwright smoke tests |
| Flutter device E2E / release build | not run | mobile runtime not exercised on device | add integration_test + build |
| n8n delivery | depends on Docker stack | webhook delivery not live-tested today | outbox logic covered by tests |

---

## 4. Deliverables

All requested reports are in `docs/`:

| # | File | Content |
|---:|---|---|
| 1 | `COMPLETE_ARCHITECTURE.md` | system context, components, data flows, topology, safety rules |
| 2 | `AGENTS_AUDIT.md` | six agents, contracts, health, API, hook, tests, limitations |
| 3 | `AI_MODELS_COMPARISON.md` | installed/absent models, measured results, selection by environment |
| 4 | `MODEL_COMPATIBILITY.md` | runtime matrix, env vars, schemas, fallback, edge profile |
| 5 | `OCR_EVALUATION.md` | synthetic dataset, per-field results, latency, honest limitations |
| 6 | `MQTT_INTEGRATION_REPORT.md` | broker/topics, local 23/23 run, Docker status, corrections |
| 7 | `BACKEND_AUDIT.md` | apps, models, endpoints, security, tests, fixes |
| 8 | `FRONTEND_AUDIT.md` | routes, build, proxy, warning, gaps |
| 9 | `FLUTTER_AUDIT.md` | architecture, analyze, 31 tests, gaps |
| 10 | `DOCKER_AUDIT.md` | services, config validation, daemon blocker, runbook |
| 11 | `TEST_RESULTS.md` | every command/result, exact counts, limitations |
| 12 | `FINAL_PROJECT_STATUS.md` | this document |

Supporting evidence:

- `artifacts/web_build_20261204.log`
- `artifacts/flutter_test_20261204.log`
- `artifacts/mqtt_local_integration_20261204.log`
- `data/evaluation/synthetic/report_qwen25vl.json`
- `data/evaluation/bilingual_probe.json`
- `data/evaluation/gemini_probe.json`
- `data/evaluation/fallback_probe.json`

---

## 5. Residual risks

1. **Clinical safety.** AI outputs are advisory. Critical decisions rely on deterministic rules and
   human confirmation. Nothing in this audit constitutes clinical validation.
2. **OCR generalisation.** A perfect synthetic score does not predict real-photo performance.
3. **SQLite.** Suitable for a demonstrator, not for concurrent clinical production.
4. **Docker runtime.** Static validity does not prove container startup, health or restart
   resilience; this must be re-run with the daemon.
5. **Small models.** 3B quantized models can be verbose or inconsistent; parsers are hardened but
   outputs still require professional review.
6. **Secrets.** `.env`, `.env.ai`, `.env.n8n` are local and git-ignored; production requires a
   secret manager and non-default keys.

---

## 6. Next steps (priority order)

1. **Start Docker Desktop** and execute the runbook in `DOCKER_AUDIT.md`:
   `docker compose up -d --build`, health checks, `qa_e2e_stack.py`, Docker-mode MQTT integration,
   restart persistence.
2. **Collect a real labelled dataset** of dialysis generator screens and rerun `evaluate_ocr.py`.
3. **Install and compare** GLM-OCR, SmolVLM-256M, PaddleOCR and Tesseract with the same harness.
4. **Add browser E2E** (Playwright) and **Flutter integration tests**; build a release artifact.
5. **Add CI** for `manage.py check/test`, `npm run build`, `flutter analyze/test`,
   `docker compose config`.
6. **Move production database** to PostgreSQL and add resource limits/health checks to the Compose
   stack.

---

## 7. Bottom line

PFA-Dialyse can be demonstrated locally today: backend, agents, MQTT pipeline, AI/OCR, web build and
mobile tests all run and are backed by measured evidence. The remaining gap is environmental —
Docker Desktop is not running — plus the absence of real clinical images and edge hardware. Those
gaps are documented, not hidden, and the commands needed to close them are provided.
