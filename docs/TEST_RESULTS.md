# Test Results — PFA-Dialyse

Date: 2026-12-04
Host: Windows (win32), Python 3.11.3, Django 5.2.4, Node 24.19.0, Next.js 16.5.0,
Flutter 3.44.8 / Dart 3.12.2, Ollama models `qwen2.5vl:3b` and `qwen2.5:3b`.

All figures below are measured. Anything not executed is marked **NOT RUN** and explained.

---

## 1. Scoreboard

| # | Test | Command | Result |
|---:|---|---|---|
| 1 | Django system check | `python manage.py check` | **clean** |
| 2 | Full Django suite | `python manage.py test` | **352 passed, 1 skipped** (221 s) |
| 3 | Agents + agent API | `python manage.py test monitoring.test_agents api.test_agents_api` | **38 passed** (24 s) |
| 4 | Agent health | `python manage.py agents_status` | **6 OK / 0 WARNING / 0 ERROR** |
| 5 | Database E2E pipeline | `python scripts/run_isolated.py test_e2e_pipeline.py` | **passed** (exit 0) |
| 6 | MQTT integration (local) | `python test_mqtt_integration.py --local` | **23/23 checks** |
| 7 | OCR evaluation | `python scripts/evaluate_ocr.py ...` | **6/6 images, 42/42 fields exact** |
| 8 | Text model probe | live `qwen2.5:3b` | **OK**, 4593 ms |
| 9 | Bilingual probe | live `qwen2.5:3b` | **OK**, 3625 ms |
| 10 | Gemini probe | live API | **expected failure**: HTTP 403 free tier |
| 11 | Gemini → Ollama fallback | live | **OK**, `ollama_after_gemini_error`, 2500 ms |
| 12 | Frontend build | `npm run build` | **success**, 12/12 static pages |
| 13 | Flutter analyze | `flutter analyze` | **No issues found** |
| 14 | Flutter tests | `flutter test` | **31/31 passed** |
| 15 | Docker base config | `docker compose config --quiet` | **exit 0** |
| 16 | Docker prod overlay config | `docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet` | **exit 0** (dummy required env) |
| 17 | Docker runtime / stack E2E | `docker compose up` + QA script | **NOT RUN** — daemon down |
| 18 | Docker stack E2E (historical) | saved `qa_e2e_stack.log` | **11/11** on 2026-12-02 |
| 19 | AI service health (current process) | `GET http://127.0.0.1:8001/health` | **status ok**, model `qwen2.5vl:3b`, both Ollama models listed |

Current `/health` excerpt:

```json
{
  "status": "ok",
  "model": "qwen2.5vl:3b",
  "model_available": true,
  "available_models": ["qwen2.5vl:3b", "qwen2.5:3b"]
}
```

That process was started with Gemini disabled, so it reports the Ollama path only; the Gemini probe
was executed separately (§6).

---

## 2. Django suite detail

```text
Found 352 test(s).
System check identified no issues (0 silenced).
Ran 352 tests in 221.029s
OK (skipped=1)
```

Breakdown of the newly added coverage:

| Module | Tests | Purpose |
|---|---:|---|
| `monitoring/test_agents.py` | 27 | six agents, registry, aliases, health, journaling, orchestration, parser regression |
| `api/test_agents_api.py` | 11 | discovery, role matrix, admin execution, invalid JSON, unknown agent, journaling, whitelist |
| `monitoring/test_pipeline.py` (`AgentEnrichmentHookTests`) | 4 | default disabled, enrichment runs, failure fallback, dedup preserved |
| **Total new** | **42** | |

The baseline before this work was 310 tests; the suite is now 352, consistent with +42.

The 1 skip is intentional and environment-dependent; it did not mask a failure.

### PowerShell caveat

Django writes progress to stderr. PowerShell 5.1 can therefore report exit code 1 even when the
suite printed `OK`. I relied on the explicit `Ran N tests` / `OK` lines, not the shell exit code.

---

## 3. MQTT integration detail

Local run against a real Mosquitto broker:

```text
journal_mode de la base isolee : wal
...
23 verification(s), 0 echec(s)
```

Scenario: real listener process, isolated SQLite copy, real MQTT publish/subscribe, stub AI service.
Verified: subscription, valid telemetry, provenance, values, validation status, threshold alert,
cooldown, mirror alert, simulation labelling, no-value trace, unknown machine rejection, unreadable
image safety, valid OCR persistence, OCR provenance, malformed-message resilience, duplicate
prevention.

The first run had 4 failures caused by stale assertions (subscription search case, trace-only
no-value semantics, current acquisition/extraction provenance). They were corrected with stronger
or equivalent checks; see `MQTT_INTEGRATION_REPORT.md` §6. Final result 23/23.

Docker mode (`python test_mqtt_integration.py`) was **not run** because the daemon is down.

---

## 4. E2E pipeline detail

`test_e2e_pipeline.py` ran on an isolated copy of the database and printed:

```text
[TEST 2] Validation ... VALIDATED
[TEST 3] LiveMeasurement created; 1 alert generated (PTM 320 > 300)
[TEST 4] Cooldown 15 min validated (0 alert on second PTM breach)
[TEST 5] Session summary + HTML report generated
TOUS LES TESTS END-TO-END ONT RÉUSSI AVEC SUCCÈS !
exit 0
```

This covers: validation, PA/PV inversion rejection, measurement persistence, deterministic alert,
cooldown, AI summary fallback, HTML report persistence.

---

## 5. OCR detail

| Metric | Value |
|---|---|
| Images | 6 |
| Fields compared | 42 |
| Failures | 0 |
| Invalid JSON | 0 |
| Schema errors | 0 |
| Exact match | 42/42 (100%) |
| Within tolerance | 42/42 (100%) |
| MAE | 0.00 |
| Latency mean / median / p95 / max | 3468.3 / 2398.5 / 2421 / 8891 ms |

Dataset is **synthetic**, generated by `scripts/make_synthetic_dataset.py`. This measures reading a
clean rendered panel, not real clinical OCR. Evidence:
`data/evaluation/synthetic/report_qwen25vl.json`.

---

## 6. AI provider detail

| Probe | Result | Evidence |
|---|---|---|
| Gemini configured + live call | 403 `auth_error`, 1 attempt, 2733 ms | `data/evaluation/gemini_probe.json` |
| Ollama text | OK, 4593 ms | live probe |
| Ollama bilingual FR+AR | OK, 3625 ms; string lists tolerated | `data/evaluation/bilingual_probe.json` |
| Fallback Gemini → Ollama | OK, `ollama_after_gemini_error`, 2500 ms | `data/evaluation/fallback_probe.json` |

The Gemini failure is an external account limitation (free tier unavailable for the project), not a
code failure. The fallback is the documented, working path.

---

## 7. Frontend detail

```text
▲ Next.js 16.5.0 (Turbopack)
✓ Compiled successfully in 368ms
✓ Generating static pages using 13 workers (12/12) in 544ms
```

Routes generated: `/`, `/_not-found`, `/connexion`, `/demo`, `/docteurs`, `/icon.svg`, `/machines`,
`/monitoring/dashboard`, `/monitoring/surveillance`, `/nurses`, `/patients`.

Non-blocking warning: multiple lockfiles (repo root and `app/web`). Evidence:
`artifacts/web_build_20261204.log`.

No frontend unit/E2E test suite exists; the build is the current gate.

---

## 8. Flutter detail

```text
$ flutter analyze
No issues found! (ran in 1.2s)

$ flutter test
00:03 +31: All tests passed!
```

31 tests across 11 test files. Evidence: `artifacts/flutter_test_20261204.log`,
`flutter_analyze_current.log`.

---

## 9. Docker detail

```text
$ docker compose config --quiet
exit 0

$ docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
exit 0   (with dummy DJANGO_SECRET_KEY / EDGE_API_KEY)

$ docker info
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine
```

Runtime results are **NOT AVAILABLE**. Historical stack E2E (2026-12-02) was 11/11. See
`DOCKER_AUDIT.md`.

---

## 10. Environment availability audit

Python imports:

| Module | Status |
|---|---|
| `PIL` | OK |
| `requests` | OK |
| `paho.mqtt.client` | OK |
| `fastapi` | OK |
| `paddleocr` | MISSING |
| `pytesseract` | MISSING |
| `cv2` | MISSING |
| `transformers` | MISSING |
| `torch` | MISSING |
| `ollama` (Python package) | MISSING |
| `easyocr` | MISSING |
| `rapidocr_onnxruntime` | MISSING |

Local model files (`.gguf`, `.onnx`, `.safetensors`, `.pt`, `.pth`, `.bin`): none found in the
repository (only Flutter `AssetManifest.bin` files matched the `.bin` glob).
Tesseract binary: not on `PATH`.

Ollama models actually installed: `qwen2.5vl:3b`, `qwen2.5:3b`.

---

## 11. Failures, skips and limitations

**Expected failures (external constraints):**

- Gemini live call: HTTP 403, free tier unavailable for the project. Fallback verified.
- Docker runtime: daemon not running. Static config valid; runtime not executed.

**Not run (coverage gaps):**

- Browser E2E for the Next.js UI.
- Flutter device/emulator integration tests and release builds.
- Docker container health, restart persistence, volume durability.
- Real Raspberry Pi / camera pipeline.
- TLS and authenticated MQTT.
- Load, soak and penetration tests.
- GPU/CPU/RAM profiling during inference.

**Skips:**

- 1 Django test intentionally skipped (environment-dependent).

No unexplained failure remains in the executed suites.

---

## 12. Reproduce (exact commands)

```powershell
# Django
cd app/api/django
python manage.py check
python manage.py test
python manage.py agents_status
python manage.py test monitoring.test_agents api.test_agents_api

# Database E2E (isolated copy)
cd C:\Users\Si_Naceur\Downloads\Dialyse-git
python scripts/run_isolated.py test_e2e_pipeline.py

# MQTT integration (local real broker)
python test_mqtt_integration.py --local

# OCR (requires AI service on :8001 + Ollama)
python scripts/evaluate_ocr.py --model qwen2.5vl:3b `
  --output data/evaluation/synthetic/report_qwen25vl.json

# Frontend
cd app/web
npm run build

# Flutter
cd app/mobile
flutter analyze
flutter test

# Docker static validation
cd C:\Users\Si_Naceur\Downloads\Dialyse-git
docker compose config --quiet
```
