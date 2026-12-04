# OCR Evaluation — PFA-Dialyse

Date: 2026-12-04
Evaluation type: **synthetic panels**, not real generator photographs.
Model under test: `qwen2.5vl:3b` served by the project FastAPI service (`/analyze/`), backed by Ollama.

---

## 1. Why this evaluation exists

The project needs an honest answer to: *can the current OCR path read the seven dialysis fields?*
No labelled dataset of real dialysis-machine screens was available. Rather than fabricate a number,
a small synthetic dataset with ground truth known **by construction** was generated, and the model
was measured against it. The report is deliberately labelled synthetic everywhere.

A synthetic score measures:

- whether the model can follow the schema;
- whether it can read clean rendered digits;
- whether the service returns valid JSON and correct field names.

It does **not** measure performance on glare, cropped screens, unusual fonts, reflections, or real
generator photographs.

---

## 2. Dataset

| Item | Value |
|---|---|
| Generator | `scripts/make_synthetic_dataset.py` |
| Location | `data/evaluation/synthetic/` |
| Images | 6 (`synth_01.jpg` … `synth_06.jpg`) |
| Ground truth | `data/evaluation/synthetic/dataset.json` |
| Fields per image | 7: `qb`, `pa`, `pv`, `ptm`, `uf_volume`, `uf_rate`, `heparin` |
| Labels | known by construction (values rendered into the panel) |
| Totals | 6 images × 7 fields = 42 compared values per model |

The panels are drawn programmatically with legible labels and numeric values, at a resolution
suitable for the vision model. Each value is recorded alongside the image when it is generated.

---

## 3. Harness

`scripts/evaluate_ocr.py`:

1. loads the dataset and its ground truth;
2. posts each image to the AI service (`--ai-url`, default `http://127.0.0.1:8001/analyze/`);
3. parses the structured response;
4. compares each field to ground truth with an absolute tolerance
   (`max(1.0, 1% of expected)` by default);
5. reports per-field exact match, within-tolerance rate, missing/invalid rate, MAE, median absolute
   error, and latency statistics;
6. writes a JSON report (`--output`).

The harness never invents a value: a missing field is counted as missing, not as a match.

Command used:

```powershell
python scripts/evaluate_ocr.py --model qwen2.5vl:3b `
  --dataset data/evaluation/synthetic/dataset.json `
  --images data/evaluation/synthetic `
  --ai-url http://127.0.0.1:8001/analyze/ `
  --output data/evaluation/synthetic/report_qwen25vl.json
```

---

## 4. Results — `qwen2.5vl:3b`

Evidence: `data/evaluation/synthetic/report_qwen25vl.json`.

### 4.1 Global

| Metric | Value |
|---|---|
| Images evaluated | 6 |
| Failures | 0 |
| Failure rate | 0.0 |
| Invalid JSON rate | 0.0 |
| Schema error rate | 0.0 |
| Statuses | all `OK` |

### 4.2 Per field

| Field | Expected samples | Extracted | Exact match | Within tolerance | Missing | Invalid | MAE | Median AE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `qb` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| `pa` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| `pv` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| `ptm` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| `uf_volume` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| `uf_rate` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |
| `heparin` | 6 | 6 | 1.00 | 1.00 | 0.00 | 0.00 | 0.00 | 0.00 |

All 42 field comparisons were exact. Every `absolute_error` in the evidence file is `0.0`.

### 4.3 Latency (6 calls, milliseconds)

| Mean | Median | p95 | Max |
|---|---:|---:|---:|---:|
| 3468.3 | 2398.5 | 2421 | 8891 |

The maximum (8891 ms) is an outlier, likely model load / warm-up. Median is the more useful figure
for steady-state. These numbers are service wall-clock times, not pure model inference.

### 4.4 Example ground truth values

| Image | qb | pa | pv | ptm | uf_volume | uf_rate | heparin |
|---|---:|---:|---:|---:|---:|---:|---:|
| synth_01 | 188.9 | 107.7 | 41.4 | 290.7 | 3769.0 | 422.1 | 1789.5 |
| synth_02 | 215.5 | 142.0 | 48.0 | 36.9 | 552.7 | 291.3 | 1646.2 |
| synth_03 | 344.1 | 95.5 | 117.8 | 146.4 | 2976.0 | 710.5 | 1348.3 |
| synth_04 | 192.2 | 171.0 | 181.6 | 77.0 | 3895.6 | 945.5 | 681.2 |
| synth_05 | 246.4 | 209.3 | 199.8 | 111.3 | 220.3 | 1036.3 | 1419.0 |
| synth_06 | 332.3 | 189.3 | 134.8 | 265.5 | 2318.1 | 1083.2 | 1447.5 |

The model returned these exact values for all six images.

---

## 5. Failure-path checks (not accuracy)

Separate Django tests (`monitoring/test_ocr_service.py`) cover the safety behaviour of the service:

- empty image → rejected;
- unsupported signature → rejected;
- oversized image → `413`;
- model unavailable → `FAILED`, all values null;
- malformed model output → no fabricated values;
- `/health` reports provider/model state without exposing secrets.

The MQTT integration scenario also verifies that an unreadable image produces a trace row with no
values and no alert, and that a valid OCR response is persisted with both acquisition source
(`MQTT_IMAGE`) and extraction source (`qwen_ollama` in the stub scenario).

---

## 6. Interpretation

**What can be claimed:**

- On clean synthetic panels, `qwen2.5vl:3b` read all seven fields exactly, with valid JSON and no
  schema errors, in this 6-image evaluation.
- The service correctly handles failures without inventing measurements.

**What cannot be claimed:**

- Clinical-grade OCR accuracy.
- Performance on real dialysis-machine photos.
- Generalisation to other generators, languages or screen layouts.
- Statistical stability (n=6, single run, one model).

The correct description is: *synthetic-panel evaluation of the OCR pipeline*, not *real-world
clinical OCR accuracy*.

---

## 7. Next evaluation steps

1. Collect a consented, labelled set of real generator screens (≥100 images across lighting,
   distance and screen types).
2. Stratify by image quality and measure exact/tolerance rates per stratum.
3. Compare `qwen2.5vl:3b`, GLM-OCR, SmolVLM-256M, PaddleOCR and Tesseract once installed.
4. Record CPU/RAM/GPU usage and repeated-run latency distributions.
5. Add an inter-annotator agreement check on the ground truth.

---

## 8. Evidence and reproduction

Files:

- `data/evaluation/synthetic/dataset.json`
- `data/evaluation/synthetic/synth_01.jpg` … `synth_06.jpg`
- `data/evaluation/synthetic/report_qwen25vl.json`
- `scripts/make_synthetic_dataset.py`
- `scripts/evaluate_ocr.py`

Prerequisites:

```powershell
ollama list                      # must show qwen2.5vl:3b
# AI service on http://127.0.0.1:8001
```

Run:

```powershell
python scripts/make_synthetic_dataset.py
python scripts/evaluate_ocr.py --model qwen2.5vl:3b `
  --output data/evaluation/synthetic/report_qwen25vl.json
```
