# MQTT Integration Report — PFA-Dialyse

Date: 2026-12-04
Scope: MQTT ingestion of telemetry and images, alerting, provenance, and the integration tests
that exercise the real listener against a real broker.

---

## 1. Result summary

| Test | Environment | Result |
|---|---|---|
| Local MQTT integration | real Mosquitto on `127.0.0.1:1883`, isolated SQLite copy, stub AI | **23 / 23 checks passed** |
| Docker MQTT integration | requires Docker network + `dialyse-backend` image | **not run on 2026-12-04** (daemon down) |
| Docker stack E2E (historical log) | full Compose stack | **11 / 11 controls passed** on 2026-12-02 |
| Database E2E pipeline | isolated SQLite copy | **passed** (`test_e2e_pipeline.py`) |

The local run is a genuine end-to-end exercise of the listener process, the broker, Django models,
validation, deterministic alerting, cooldown, provenance and duplicate handling. The only simulated
component is the external AI response (deliberate stub), so the scenario does not depend on model
availability.

---

## 2. Broker and topics

| Item | Value |
|---|---|
| Broker | Eclipse Mosquitto 2 (`eclipse-mosquitto:2` in Compose) |
| Default port | `1883` (also `9001` websocket in Compose) |
| Config | `docker/mosquitto.conf` |
| Telemetry topic | `dialysis/machine/<machine_id>` |
| Image topic | `dialysis/machine/<machine_id>/image` |
| Subscription | `dialysis/machine/#` (configurable `MQTT_TOPIC`) |
| QoS used by tests | 1 |

Local observations: a native `mosquitto` process was already listening on `127.0.0.1:1883`
(PID 4976), so the Docker broker was not required for the local test.

### Listener environment

| Variable | Default | Purpose |
|---|---|---|
| `MQTT_BROKER` | `localhost` | broker host |
| `MQTT_PORT` | `1883` | broker port |
| `MQTT_TOPIC` | `dialysis/machine/#` | subscription |
| `MQTT_CLIENT_ID` | `django-mqtt-listener` | client id |
| `MQTT_USERNAME` / `MQTT_PASSWORD` | empty | optional auth |
| `MQTT_USE_TLS` / `MQTT_CA_CERT` | off / empty | optional TLS |
| `AI_SERVICE_URL` | `http://127.0.0.1:8001/analyze/` | OCR endpoint |
| `AI_SERVICE_TIMEOUT_SECONDS` | `10` (Compose listener `75`) | OCR timeout |
| `MAX_IMAGE_BYTES` | `5242880` | image guard |
| `AGENT_ENRICHMENT_ENABLED` | false | opt-in agent enrichment |
| `AGENT_ENRICHMENT_USE_AI` | `1` | AI inside enrichment |
| `DJANGO_DB_PATH` | `db.sqlite3` | database |
| `DJANGO_MEDIA_ROOT` | `media` | image storage |

---

## 3. Telemetry payload contract

```json
{
  "machine_id": "M001",
  "Qb": 260,
  "PA": 120,
  "PV": 150,
  "PTM": 40,
  "UF_volume": 800,
  "UF_rate": 300,
  "Heparin": 500,
  "message_id": "optional-idempotency-key",
  "_source": "simulation"
}
```

Rules:

- `machine_id` must resolve to an existing `Machine`; unknown machines are rejected and never
  auto-created.
- Values are validated for plausibility; an out-of-range field is dropped while valid fields are
  kept (`status_validation=UNCERTAIN`).
- A payload with no usable value produces a trace row with `INVALID` status and **null values**.
- `message_id` provides idempotency; a duplicate publication does not create a second measurement.
- Malformed JSON is logged and ignored; the listener stays alive.
- `_source` is normalised; simulated data is marked and alerts are prefixed `⚠ SIMULATION`.

## 4. Image payload contract

- Binary image published on `dialysis/machine/<machine_id>/image`.
- Signature-based type check (JPEG, PNG, WEBP) and `MAX_IMAGE_BYTES` limit.
- The listener calls the AI service and stores:
  - `source` = acquisition channel (`MQTT_IMAGE`);
  - `extraction_source` = OCR engine (`gemini`, `qwen_ollama`, …);
  - `extraction_model`, `extraction_status`, `extraction_latency_ms`;
  - values only when the extraction status is `OK` or `PARTIAL`.
- On failure, values are null and `status_validation=INVALID`, `extraction_status=FAILED`.

The separation between acquisition channel and OCR engine is deliberate: an OCR provider can never
overwrite the provenance of how the row entered the system.

---

## 5. Local integration run (2026-12-04)

Command:

```powershell
python test_mqtt_integration.py --local
```

What the new `--local` mode does:

1. copies the development SQLite database to a temporary directory;
2. forces WAL mode on the copy;
3. starts a stub AI HTTP server;
4. starts the real `app/api/mqtt/mqtt_listener.py` as a separate process;
5. publishes real MQTT messages on `127.0.0.1:1883`;
6. reads the isolated database and verifies each invariant;
7. deletes the temporary database and media.

No development record is read or modified. Log: `artifacts/mqtt_local_integration_20261204.log`.

### Verified checks (23/23)

| # | Check | Result |
|---:|---|---|
| 1 | Listener subscribed to the topic | OK |
| 2 | Valid telemetry persisted | OK |
| 3 | Provenance preserved (`source`) | OK |
| 4 | Measurement values correct | OK |
| 5 | Validation status coherent (`VALIDATED`) | OK |
| 6 | Threshold breach creates an alert | OK |
| 7 | Cooldown prevents a duplicate alert | OK |
| 8 | Mirror `monitoring.Alerte` created | OK |
| 9 | Simulated alert marked in message (`⚠ SIMULATION`) | OK |
| 10 | Simulated alert exposes source + simulated flag | OK |
| 11 | Simulated alert classified non-clinical | OK |
| 12 | Payload with no usable value: no value persisted, trace `INVALID` | OK |
| 13 | Unknown machine rejected | OK |
| 14 | No machine auto-created | OK |
| 15 | Unreadable image: no measurement values | OK |
| 16 | Unreadable attempt traced (`MQTT_IMAGE` / `INVALID`) | OK |
| 17 | Unreadable image creates no alert | OK |
| 18 | Valid OCR response persisted | OK |
| 19 | OCR provenance preserved (`MQTT_IMAGE` + `qwen_ollama`) | OK |
| 20 | OCR values correct | OK |
| 21 | Listener alive after malformed message | OK |
| 22 | Listener still processes after malformed message | OK |
| 23 | One message = one measurement (no duplicate) | OK |

Final line: **`23 verification(s), 0 echec(s)`**.

---

## 6. Corrections made to the integration test

The first local run produced 4 failures. Investigation showed they were stale assertions, not
listener regressions; the current listener behaviour is documented in code and covered by Django
tests. Corrections were made without weakening the safety checks:

| Initial failure | Root cause | Correction |
|---|---|---|
| `listener abonne au topic` | case-sensitive search for `abonnement` while the listener logs `Abonnement` | search is now case-insensitive |
| `charge utile sans valeur ignoree` | the listener intentionally keeps a trace row with `INVALID` and null values | assertion now requires a trace row **with all values null and `INVALID`** |
| `tentative illisible tracee sans valeur` | expected legacy `AI_UNAVAILABLE` / `ai_unavailable` | now expects the current `MQTT_IMAGE` acquisition source and `INVALID` status, with null values |
| `provenance OCR conservee` | expected source `qwen_ollama` | now expects `source=MQTT_IMAGE` **and** `extraction_source=qwen_ollama` (stronger check) |

The test is now cross-platform: listener logs go to `tempfile.gettempdir()` and the audit copy goes
to `AUDIT_LOG_DIR` instead of hard-coded `/tmp` and `/audit`. The default Docker orchestration is
unchanged.

---

## 7. Docker integration status

`docker compose config --quiet` exits `0`: the topology is syntactically valid.

`docker info` fails with:

```text
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine;
check if the path is correct and if the daemon is running
```

Consequences:

- `test_mqtt_integration.py` (Docker mode) cannot start its isolated broker or `dialyse-backend`
  container.
- `docker compose up`, health checks, restart persistence and container E2E were not run today.
- The repository contains a historical stack E2E log (`qa_e2e_stack.log`) from **2026-12-02**
  showing **11/11 controls passed** (valid message, duplicate, out-of-range field, malformed payload,
  image path, critical alert, cooldown, worsening, opposite condition, observability, anonymous API
  → 401). This is historical evidence, not a 2026-12-04 result.

To complete the Docker validation once Docker Desktop is started:

```powershell
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
python test_mqtt_integration.py
```

---

## 8. Limitations

- The local integration test uses a stub AI service, by design, to isolate MQTT/listener logic from
  model availability. Real OCR through MQTT is covered by the Docker E2E scenario when the stack is
  running, and by the live OCR evaluation at the service level.
- TLS (`MQTT_USE_TLS`) and authentication were not exercised locally.
- No Raspberry Pi hardware was available; publication was done by the test client.
- SQLite is used; multi-writer contention is mitigated with WAL in the test but remains a production
  concern.
- n8n delivery was not verified today because n8n runs only in the Docker stack; outbox semantics
  are covered by Django tests.

---

## 9. Evidence

- `artifacts/mqtt_local_integration_20261204.log`
- `test_mqtt_integration.py` (`--local` and Docker modes)
- `test_e2e_pipeline.py`
- `qa_e2e_stack.log` (historical Docker stack run, 2026-12-02)
- `app/api/mqtt/mqtt_listener.py`
- `app/api/django/monitoring/test_pipeline.py`
