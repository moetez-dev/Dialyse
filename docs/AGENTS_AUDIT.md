# Agents Audit — PFA-Dialyse

Date: 2026-12-04
Scope: the six alert/monitoring agents, their registry, orchestration, API, health and tests.

---

## 1. Executive result

| Item | Result |
|---|---|
| Agents declared / discoverable | 6 / 6 |
| Agent health (live `manage.py agents_status`) | 6 OK, 0 WARNING, 0 ERROR |
| New agent unit/integration tests | 27 passed (`monitoring/test_agents.py`) |
| New agent API tests | 11 passed (`api/test_agents_api.py`) |
| MQTT enrichment hook tests | 4 passed (`monitoring/test_pipeline.py`, `AgentEnrichmentHookTests`) |
| Full Django suite | 352 tests passed, 1 skipped |
| Agent package duplicates business rules? | No — every agent delegates to the existing module |

The six agents are an **observable wrapper** around the existing business logic. They do not replace
`monitoring.validation`, `monitoring.alerte`, `monitoring.ai_service`, `monitoring.supervisor` or
`monitoring.notifications`.

---

## 2. The six agents

| # | Agent (`name`) | Label | Role | Delegates to | Main output |
|---|---|---|---|---|---|
| 1 | `measurement_validation` | Validation des mesures | Validate plausibility, normalise values, keep per-field status and rejection reason | `monitoring.validation.validate_dialysis_data` | `validated_data`, `validation_status`, `field_status`, `errors`, `rules_version`, `decision_eligible` |
| 2 | `alert_detection` | Détection des alertes | Compare a persisted measurement to session thresholds, apply cooldown/escalation, create traceable alerts | `monitoring.alerte.analyser_mesure` | `count`, serialised `alerts`, `measurement_id`, `seance_id`, eligibility |
| 3 | `alert_analysis` | Analyse des alertes | Explain an existing deterministic alert in French and Arabic; separate facts from uncertainties | `monitoring.ai_service.explain_alert_bilingual` + `build_alert_guidance` | `fr`, `ar`, `guidance`, `ai_generated`, `provider`, `model`, disclaimers |
| 4 | `advice_generation` | Génération de conseils | Produce contextual advice from an alert or a measurement, with a safe non-conclusive fallback | `monitoring.ai_service.analyze_measurement` / `AlertAnalysisAgent` | `advice`, `risk_level`, `ai_generated`, `fallback_used`, `disclaimer` |
| 5 | `alert_supervisor` | Superviseur des alertes | Orchestrate detection → analysis → advice → notification, deduplicate, aggregate statuses | child agents + `monitoring.notifications` | ordered `stages`, `alerts`, `counts`, global `status` |
| 6 | `notification` | Notifications | Deliver critical notifications through the durable outbox with retries and anti-duplicate | `monitoring.notifications.process_notification_outbox` | `delivery`, `sent`, `retrying`, `dead_letter`, `webhook_configured` |

### Registration and aliases

`monitoring/agents/registry.py` builds instances lazily. Aliases accept class names, functional names
and ordinal numbers, e.g. `validation`, `1`, `alert_detection`, `2`, `supervisor`, `notifications`.
Unknown names raise `KeyError` with the list of available agents.

### Execution contract

`BaseAgent.run()`:

- generates or propagates a correlation ID (`agent-<name>-...`);
- measures duration in milliseconds;
- captures every exception and returns `status=FAILED` with `error` and `error_code`;
- journals each execution to `PipelineEvent` with severity `INFO`/`WARNING`/`ERROR`;
- masks secrets and image bytes in the input summary;
- never copies patient identity or binary image content into logs.

Statuses: `OK`, `DEGRADED`, `FAILED`, `SKIPPED`.

---

## 3. Health and observability

Command:

```powershell
cd app/api/django
python manage.py agents_status
```

Measured output on 2026-12-04:

```
Santé globale des agents : OK
OK=6 WARNING=0 ERROR=0 total=6
  - measurement_validation : OK
  - alert_detection : OK
  - alert_analysis : OK
  - advice_generation : OK
  - alert_supervisor : OK
  - notification : OK
```

Health checks:

- importability of each declared dependency module;
- `SELECT 1` database probe;
- supervisor additionally reports all five child agents;
- notification additionally reports webhook configuration and outbox depth.

`alert_supervisor.health()` elevates the aggregate status if any child is `ERROR` or `WARNING`.
`registry.health_report()` never raises; a broken `health()` is converted to an `ERROR` entry.

---

## 4. API surface

Added in `app/api/django/api/views.py` and `api/urls.py`:

| Method | Path | Permission | Behaviour |
|---|---|---|---|
| `GET` | `/api/agents/` | Admin, Docteur, Infirmier, Technicien | metadata + live health; no side effects beyond journaling |
| `POST` | `/api/agents/<name>/run/` | Admin only | run one agent by name; JSON body; whitelist of allowed fields |

Safety properties verified by `api/test_agents_api.py` (11 tests):

- anonymous access → `401`;
- role matrix enforced (non-admin forbidden);
- Admin can execute an agent;
- invalid JSON → structured `400`;
- unknown agent → `404` (registry error surfaced);
- execution is journaled;
- only whitelisted payload fields are forwarded (`data`, `measurement_id`, `alert_id`, `use_ai`,
  `analyze_alerts`, `advise`, `notify`, `process_pending`, `limit`);
- `use_ai` defaults to `false` for API-triggered runs, so an HTTP call cannot silently consume an
  external model.

Example:

```bash
curl -X POST http://127.0.0.1:8000/api/agents/measurement_validation/run/ \
  -H "Authorization: Bearer <admin-token>" \
  -H "Content-Type: application/json" \
  -d '{"data":{"Qb":260,"PA":120,"PV":140,"PTM":40,"UF_rate":500,"UF_volume":1500,"Heparin":1000}}'
```

---

## 5. MQTT enrichment hook

`app/api/mqtt/mqtt_listener.py` exposes `_detect_alerts(measurement, correlation_id)`.

Environment flags:

| Variable | Default | Effect |
|---|---|---|
| `AGENT_ENRICHMENT_ENABLED` | empty / false | when true, run the supervisor workflow after deterministic detection |
| `AGENT_ENRICHMENT_USE_AI` | `1` | controls AI analysis/advice inside the enrichment |

Guarantees tested (`AgentEnrichmentHookTests`):

1. default behaviour is disabled: no extra AI call and no change to alerts;
2. when enabled, the supervisor runs and its result is attached;
3. any enrichment exception falls back to the deterministic alert list;
4. alert deduplication and cooldown are preserved.

The ingestion path can therefore never fail because an agent or an AI provider failed.

---

## 6. Orchestration

`monitoring/agents/orchestration.py`:

- `raw_data_from_measurement()` reconstructs a canonical payload without inventing values;
- `run_full_pipeline()` executes validation → supervision → optional advice and returns a global
  status plus each stage result;
- `run_alert_workflow()` is the light listener branch (`analyze=False` by default).

Global status precedence: `FAILED` > `DEGRADED` > `OK`.

---

## 7. What was fixed during this audit

1. **Missing import in the notification agent** — `STATUS_DEGRADED` was used without being imported,
   turning a retry path into `FAILED`. Fixed; retry now returns `DEGRADED` as intended.
2. **String-vs-list tolerance in the bilingual parser** — the live `qwen2.5:3b` model returned
   `incertitudes_*` and `suggestions_*` as strings instead of arrays. `_string_list()` now accepts
   both, preserving real model output instead of discarding it.
3. **New regression test** — `test_bilingual_parser_keeps_string_lists_from_small_models`.
4. **Agent API security** — explicit role matrix, field whitelist and `use_ai=False` default.

No business rule was moved or duplicated.

---

## 8. Limitations and risks

- AI-dependent agents (`alert_analysis`, `advice_generation`) return `DEGRADED` when no provider is
  reachable; this is expected and visible, not hidden.
- `notification` cannot deliver without a reachable n8n webhook; alerts remain persisted in the
  outbox and in the alert tables.
- Agent execution is synchronous. A slow external model can delay an API-triggered run; the API
  defaults to no AI and the MQTT hook is opt-in.
- Health checks import modules and query the database; they do not probe the external model. The
  dedicated AI health endpoint (`/health`) covers that.
- No per-agent persistent scheduler or queue exists; orchestration is request/event driven.

---

## 9. Reproduce

```powershell
cd app/api/django
python manage.py agents_status
python manage.py test monitoring.test_agents api.test_agents_api
python manage.py test monitoring.test_pipeline.AgentEnrichmentHookTests
```

Evidence paths:

- `docs/AGENTS_AUDIT.md` (this file)
- `app/api/django/monitoring/test_agents.py`
- `app/api/django/api/test_agents_api.py`
- `app/api/django/monitoring/test_pipeline.py`
