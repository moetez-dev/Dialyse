# Model Compatibility — PFA-Dialyse

Date: 2026-12-04
Purpose: define which model runs where, with which runtime, environment variables, schemas and
fallback behaviour. Status values reflect this host, not theoretical support.

---

## 1. Compatibility matrix

| Model | Runtime / integration | Service | Required settings | Hardware profile | Verified status |
|---|---|---|---|---|---|
| `gemini-3.8-flash` | Gemini REST v1beta or `google-genai` SDK | `app/api/ai/ai_provider.py` | `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_API_BASE`, timeouts/attempts | network + API quota | configured, **403 free tier** |
| `qwen2.5vl:3b` | Ollama HTTP `/api/generate` | `ai_provider.ollama_generate`, FastAPI `/analyze` | `OLLAMA_URL`, `OLLAMA_VISION_MODEL=qwen2.5vl:3b` | 3.2 GB disk, CPU inference; ≥8 GB RAM recommended | **working** |
| `qwen2.5:3b` | Ollama HTTP `/api/generate` or `/api/chat` | `ai_provider.generate_json/text` | `OLLAMA_MODEL=qwen2.5:3b`, `OLLAMA_CHAT_URL` | 1.9 GB disk, CPU inference; ≥6 GB RAM recommended | **working** |
| GLM-OCR Q8_0 | llama.cpp / Ollama-compatible runtime | not wired | model-specific | edge/PC | **not installed** |
| SmolVLM-256M | transformers / llama.cpp | not wired | model-specific | very low footprint | **not installed** |
| PaddleOCR | Python package | not wired | `paddleocr`, `paddlepaddle` | CPU/GPU | **not installed** |
| Tesseract | native binary + `pytesseract` | not wired | `tesseract` on PATH | CPU | **not installed** |

No compatibility claim is made for a model that is not installed.

---

## 2. Environment variables

### Provider chain

| Variable | Default | Used by |
|---|---|---|
| `OLLAMA_URL` | `http://127.0.0.1:11434/api/generate` | Django, listener, AI service |
| `OLLAMA_CHAT_URL` | `http://127.0.0.1:11434/api/chat` | text/chat calls |
| `OLLAMA_MODEL` | `qwen2.5:3b` | text analysis, advice, bilingual |
| `OLLAMA_VISION_MODEL` | `qwen2.5vl:3b` | OCR / image analysis |
| `OLLAMA_TIMEOUT_SECONDS` | `60` | Ollama calls |
| `GEMINI_API_KEY` | empty | Gemini only (server side) |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Gemini calls |
| `GEMINI_API_BASE` | `https://generativelanguage.googleapis.com/v1beta` | REST transport |
| `GEMINI_TIMEOUT_SECONDS` | `30` | Gemini calls |
| `GEMINI_MAX_ATTEMPTS` | `3` | Gemini retry budget |
| `GEMINI_USE_SDK` | `1` | prefer SDK when installed |
| `GEMINI_ENABLED` | derived from key presence | force enable/disable |
| `AI_SERVICE_URL` | `http://127.0.0.1:8001/analyze/` | listener |
| `AI_SERVICE_HEALTH_URL` | `http://127.0.0.1:8001/health` | Django supervision |
| `AI_SERVICE_TIMEOUT_SECONDS` | `10` (Compose listener: 75) | listener HTTP call |
| `MAX_IMAGE_BYTES` | `5242880` | FastAPI and listener |

`GEMINI_API_KEY` must never be exposed to web, mobile or the MQTT listener. In Compose it is read
from `.env` / `.env.ai` only by the `ai` service (and by Django for server-side agent calls).

---

## 3. Schemas and output compatibility

| Schema | Consumer | Required shape |
|---|---|---|
| `OCR_EXTRACTION_SCHEMA` | `/analyze`, listener | 7 number-or-null fields + status |
| `MEASUREMENT_ANALYSIS_SCHEMA` | `analyze_measurement` | `risk_level`, `analysis`, `recommendation` |
| `ALERT_EXPLANATION_SCHEMA` | legacy single-language explanation | factual explanation |
| `ALERT_EXPLANATION_BILINGUAL_SCHEMA` | `explain_alert_bilingual` | 6 strings / string lists (`*_fr`, `*_ar`) |
| `SESSION_SUMMARY_SCHEMA` | session report | summary + narrative |

Compatibility hardening:

- JSON is extracted from fenced or prefixed model output before parsing.
- Number fields accept numeric strings and are sanitised.
- List fields accept a single string (observed with `qwen2.5:3b`) and are wrapped in a list.
- Invalid JSON produces `invalid_json`, never a partial fabricated measurement.
- Missing fields become `null`, with `extraction_status` reflecting the gap.

---

## 4. Fallback behaviour

```text
generate_json()
  if Gemini enabled:
      r = gemini_generate()
      if r.ok: return r
      if not allow_fallback: return r
      result.fallback = "ollama"
  r = ollama_generate()
  if Gemini was enabled: r.fallback = "ollama_after_gemini_error"
  return r
```

| Scenario | Observed outcome |
|---|---|
| Gemini 403 auth error | Ollama `qwen2.5:3b` answered; fallback label set |
| Gemini not configured | Ollama used directly (no fallback label) |
| Ollama unreachable | structured error `unavailable` / `timeout`; caller degrades |
| Both unavailable | deterministic guidance / safe advice fallback |

Django callers (`ai_service`) translate provider failure into explicit `ok: false` plus
`error_code`; agents then return `DEGRADED` and expose the fallback in their output. No exception
escapes to the ingestion path.

---

## 5. Raspberry Pi edge profile

The repository supports edge publication but does not require a local LLM on the Pi.

| Option | Feasibility |
|---|---|
| Publish telemetry/image over MQTT | recommended |
| Call `/api/push/` with `EDGE_API_KEY` | supported |
| Run `qwen2.5vl:3b` on the Pi | **not recommended** — 3.2 GB model, CPU-only latency, memory pressure |
| Run SmolVLM-256M on the Pi | theoretically suitable, **not installed/validated** |
| Use a PC/server AI service from the Pi | recommended |

For a real edge deployment, cap image size (`MAX_IMAGE_BYTES`), use QoS 1, persist a local buffer
(`offline_buffer.db`), and let the server perform OCR.

---

## 6. Hardware and runtime observations (this host)

| Item | Value |
|---|---|
| OS | Windows (win32) |
| Python | 3.11.3 |
| Django | 5.2.4 |
| Node | 24.19.0 |
| Next.js | 16.5.0 |
| Flutter | 3.44.8 (Dart 3.12.2) |
| Ollama models | `qwen2.5vl:3b`, `qwen2.5:3b` |
| Ollama endpoint | `http://127.0.0.1:11434` reachable |
| AI service | `http://127.0.0.1:8001` reachable during evaluation |

Not measured: GPU model, VRAM, CPU/RAM consumption during inference, tokens/second.

---

## 7. Limitations

- The free-tier Gemini project is blocked (403); only the Ollama path is live.
- No compatibility testing was performed with GLM-OCR, SmolVLM-256M, PaddleOCR or Tesseract because
  they are not installed.
- Quantized 3B models are acceptable for a demonstrator, not for autonomous clinical interpretation.
- Real image distributions (glare, partial screens, non-Latin labels) are untested.

---

## 8. Reproduce

```powershell
ollama list
ollama show qwen2.5vl:3b
ollama show qwen2.5:3b
python -c "import requests; print(requests.get('http://127.0.0.1:11434/api/tags', timeout=5).status_code)"
```

Related reports: `AI_MODELS_COMPARISON.md`, `OCR_EVALUATION.md`, `COMPLETE_ARCHITECTURE.md`.
