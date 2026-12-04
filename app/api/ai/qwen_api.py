"""
app/api/ai/qwen_api.py
----------------------
Service FastAPI d'analyse d'image de écran de générateur de dialyse.

Fournisseurs, dans l'ordre : Gemini (SDK officiel `google-genai`, repli REST
interne) puis Ollama local (`OLLAMA_URL`). Le fournisseur et le modèle
réellement utilisés sont indiqués dans chaque réponse (`_source`, `_model`).

Le service ne fabrique jamais de valeur : si le modèle est absent, renvoie
une réponse vide ou illisible, la réponse indique explicitement l'échec
(`extraction_status = "FAILED"`) et tous les champs restent nuls. Un
appelant qui ne lirait que les valeurs ne peut pas les confondre avec une
mesure réelle.

La clé Gemini n'est jamais écrite dans les journaux ni renvoyée par /health
(seule sa présence est exposée).
"""

import base64
import json
import logging
import os
import re
import time

import requests
from fastapi import FastAPI, File, UploadFile
from fastapi.responses import JSONResponse

import ai_provider

app = FastAPI(title="PFA Dialyse AI Server (Gemini + Ollama)")

logger = logging.getLogger("ai.qwen")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
OLLAMA_TAGS_URL = os.environ.get("OLLAMA_TAGS_URL", "http://127.0.0.1:11434/api/tags")
MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5vl:3b")
OLLAMA_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "60"))
MAX_IMAGE_BYTES = int(os.environ.get("MAX_IMAGE_BYTES", str(5 * 1024 * 1024)))

# Signatures binaires acceptees (JPEG, PNG, WEBP). La validation du type
# evite qu'un fichier arbitraire soit transmis au modele de vision.
_IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)


def validate_image_bytes(image_bytes: bytes) -> tuple[bool, str, str | None]:
    """Valide le type reel des octets d'image.

    Renvoie ``(ok, raison, mime)``. Le type est determine par les octets
    d'en-tete, jamais par le nom de fichier ou l'en-tete HTTP fourni par
    l'appelant.
    """
    if not image_bytes:
        return False, "image_vide", None
    size = len(image_bytes)
    if size > MAX_IMAGE_BYTES:
        return False, f"image_trop_volumineuse:{size}>{MAX_IMAGE_BYTES}", None
    head = bytes(image_bytes[:16])
    for signature, mime in _IMAGE_SIGNATURES:
        if head.startswith(signature):
            return True, "ok", mime
    if len(head) >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return True, "ok", "image/webp"
    return False, "type_image_non_supporte", None


# Statuts d'extraction exposés à l'appelant.
EXTRACTION_OK = "OK"
EXTRACTION_PARTIAL = "PARTIAL"
EXTRACTION_NO_DATA = "NO_DATA"
EXTRACTION_FAILED = "FAILED"

FIELDS = ["qb", "pa", "pv", "ptm", "uf_volume", "uf_rate", "heparin"]

OCR_PROMPT = """
Analyze this dialysis machine screen image.

Extract these numeric values if visible:
- Qb: blood flow rate in mL/min
- PA: arterial pressure in mmHg
- PV: venous pressure in mmHg
- PTM: transmembrane pressure in mmHg
- UF_volume: ultrafiltration volume in mL
- UF_rate: ultrafiltration rate in mL/h
- Heparin: heparin rate in UI/h

Return ONLY valid JSON with no markdown formatting.
Format:
{
  "qb": number or null,
  "pa": number or null,
  "pv": number or null,
  "ptm": number or null,
  "uf_volume": number or null,
  "uf_rate": number or null,
  "heparin": number or null
}

IMPORTANT RULES:
1. Do NOT swap PA and PV. PA is arterial pressure, PV is venous pressure.
2. If a value is not clearly visible or uncertain, return null. Do NOT guess.
"""

# Separateur decimal : les generateurs europeens affichent "260,5".
# Une virgule suivie de 1 ou 2 chiffres est un separateur decimal
# ("529,2", "26,05") ; une virgule suivie de 3 chiffres est un separateur
# de milliers ("1,500", "2,351"). Meme regle que
# `monitoring.validation._coerce_number`.
_DECIMAL_COMMA = re.compile(r"^[-+]?\d+,\d{1,2}$")
_THOUSANDS_COMMA = re.compile(r"^[-+]?\d{1,3}(,\d{3})+$")


def parse_number(value):
    """Convertit une valeur lue en nombre, ou renvoie None.

    Meme regle que `monitoring.validation._coerce_number` : les deux
    couches doivent interpreter identiquement une valeur affichee.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if _DECIMAL_COMMA.match(text):
            text = text.replace(",", ".")
        elif _THOUSANDS_COMMA.match(text):
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number



def sanitize_extracted_dict(data: dict) -> dict:
    """Ensure output keys match standard format with float values or null."""
    standard_keys = {
        "qb": ["qb", "debit_sang", "blood_flow"],
        "pa": ["pa", "pression_arterielle", "arterial_pressure"],
        "pv": ["pv", "pression_veineuse", "venous_pressure"],
        "ptm": ["ptm", "tmp", "pression_transmembranaire"],
        "uf_volume": ["uf_volume", "volume_uf", "uf_vol"],
        "uf_rate": ["uf_rate", "taux_uf", "rate_uf"],
        "heparin": ["heparin", "heparine"]
    }

    result = {key: None for key in FIELDS}

    if not isinstance(data, dict):
        return result

    lower_data = {str(k).lower(): v for k, v in data.items()}

    for std_key, aliases in standard_keys.items():
        val = None
        for alias in aliases:
            if alias in lower_data and lower_data[alias] is not None:
                val = lower_data[alias]
                break

        if val is not None:
            number = parse_number(val)
            if number is not None:
                result[std_key] = number

    return result


def _extraction_status(extracted: dict) -> str:
    found = sum(1 for value in extracted.values() if value is not None)
    if found == 0:
        return EXTRACTION_NO_DATA
    if found < len(FIELDS):
        return EXTRACTION_PARTIAL
    return EXTRACTION_OK


def _legacy_response_fields(payload: dict, status: str) -> dict:
    """Keep the original Ollama response keys for older integrations."""
    payload["status"] = status
    payload["model"] = payload.get("_model", MODEL)
    payload["extracted"] = sum(payload.get(key) is not None for key in FIELDS)
    return payload


def _parse_model_json(raw_response: str):
    """Extrait l'objet JSON d'une réponse texte du modèle.

    Retourne (data, error). Aucune valeur n'est devinée : en cas d'échec,
    `data` vaut None.
    """
    if not raw_response:
        return None, "Réponse vide du modèle"
    start = raw_response.find("{")
    end = raw_response.rfind("}") + 1
    if start == -1 or end == 0:
        return None, "Aucun objet JSON dans la réponse du modèle"
    try:
        parsed = json.loads(raw_response[start:end])
    except json.JSONDecodeError as exc:
        return None, f"JSON illisible ({exc.msg})"
    if not isinstance(parsed, dict):
        return None, "La réponse du modèle n'est pas un objet JSON"
    return parsed, None


@app.get("/health")
def health():
    """État du service et disponibilité réelle des fournisseurs IA.

    Le service reste joignable même si Gemini ou Ollama sont absents : la
    distinction entre « service en ligne » et « modèle indisponible » est
    utile au superviseur. La clé Gemini n'est jamais exposée, seulement sa
    présence.
    """
    payload = {
        "status": "ok",
        "model": MODEL,
        "model_available": False,
        "ollama_url": OLLAMA_URL,
        "providers": ai_provider.status_report(),
    }
    try:
        response = requests.get(OLLAMA_TAGS_URL, timeout=3)
        if response.status_code == 200:
            models = [item.get("name", "") for item in response.json().get("models", [])]
            payload["model_available"] = any(
                name.split(":")[0] == MODEL.split(":")[0] for name in models
            )
            payload["available_models"] = models
        else:
            payload["status"] = "degraded"
    except Exception as exc:
        payload["status"] = "degraded"
        payload["detail"] = f"Ollama injoignable ({type(exc).__name__})"
    if not payload["model_available"] and not ai_provider.gemini_enabled():
        payload["status"] = "degraded"
    return payload


def _analyse_with_gemini(image_bytes: bytes, started: float, image_mime: str = "image/jpeg"):
    """Extraction via Gemini (fournisseur principal).

    Retourne une réponse FastAPI en cas de succès, ou `None` pour signaler
    au caller de poursuivre vers le repli Ollama. Une réponse Gemini
    illisible n'est jamais présentée comme une mesure : elle tombe en repli.
    """
    result = ai_provider.gemini_generate(
        OCR_PROMPT,
        image_bytes=image_bytes,
        image_mime=image_mime,
        schema=ai_provider.OCR_EXTRACTION_SCHEMA,
    )
    if not result.ok:
        logger.warning(
            "[GEMINI] Extraction en échec (%s) — repli Ollama si disponible",
            result.error_code,
        )
        return None, result

    extracted = sanitize_extracted_dict(result.data or {})
    extracted["_source"] = "gemini_vision"
    extracted["_model"] = result.model
    extracted["_latency_ms"] = result.latency_ms
    extracted["extraction_status"] = _extraction_status(extracted)
    return JSONResponse(content=_legacy_response_fields(extracted, "ok")), result


@app.post("/analyze")
@app.post("/analyze/")
async def analyze(file: UploadFile = File(...)):
    started = time.monotonic()
    try:
        image_bytes = await file.read(MAX_IMAGE_BYTES + 1)
        image_ok, image_reason, _image_mime = validate_image_bytes(image_bytes)
        if not image_ok:
            status_code = 413 if image_reason.startswith("image_trop_volumineuse") else 400
            logger.warning("[QWEN_API] Image rejetee (%s)", image_reason)
            return JSONResponse(
                status_code=status_code,
                content=_legacy_response_fields({
                    "error": "Image rejected by type/size validation",
                    "reason": image_reason,
                    "extraction_status": EXTRACTION_FAILED,
                    "_source": "image_validation",
                    "_model": MODEL,
                }, "error"),
            )

        # 1. Fournisseur principal : Gemini (vision + sortie structurée).
        if ai_provider.gemini_enabled():
            response, gemini_result = _analyse_with_gemini(image_bytes, started, _image_mime)
            if response is not None:
                return response
        else:
            gemini_result = None

        image_b64 = base64.b64encode(image_bytes).decode("utf-8")

        payload = {
            "model": MODEL,
            "prompt": OCR_PROMPT,
            "images": [image_b64],
            "stream": False
        }

        try:
            response = requests.post(OLLAMA_URL, json=payload, timeout=OLLAMA_TIMEOUT)
            if response.status_code == 200:
                result_json = response.json()
                raw_response = result_json.get("response", "")

                raw_data, parse_error = _parse_model_json(raw_response)
                if raw_data is None:
                    logger.warning("[QWEN_API] Réponse modèle illisible : %s", parse_error)
                    return JSONResponse(
                        status_code=200,
                        content=_legacy_response_fields({
                            **{key: None for key in FIELDS},
                            "_source": "qwen_ollama",
                            "_model": MODEL,
                            "_latency_ms": int((time.monotonic() - started) * 1000),
                            "extraction_status": EXTRACTION_FAILED,
                            "error": parse_error,
                            "warning": "Ollama service unavailable or failed to parse image",
                            "_gemini_error_code": getattr(gemini_result, "error_code", None),
                        }, "error"),
                    )

                extracted = sanitize_extracted_dict(raw_data)
                extracted["_source"] = "qwen_ollama"
                extracted["_model"] = MODEL
                extracted["_latency_ms"] = int((time.monotonic() - started) * 1000)
                extracted["extraction_status"] = _extraction_status(extracted)
                if gemini_result is not None:
                    # Repli explicite : l'appelant sait que Gemini a échoué.
                    extracted["_gemini_error_code"] = gemini_result.error_code
                return JSONResponse(content=_legacy_response_fields(extracted, "ok"))

            logger.warning("[QWEN_API] Ollama a répondu HTTP %s", response.status_code)
        except Exception as err:
            logger.warning("[QWEN_API] Appel Ollama en erreur : %s", type(err).__name__)

        # Échec du modèle : aucune valeur n'est produite.
        return JSONResponse(
            status_code=200,
            content=_legacy_response_fields({
                **{key: None for key in FIELDS},
                "_source": "ollama_fallback",
                "_model": MODEL,
                "_latency_ms": int((time.monotonic() - started) * 1000),
                "extraction_status": EXTRACTION_FAILED,
                "error": "Ollama service unavailable or failed to parse image",
                "warning": "Ollama service unavailable or failed to parse image",
                "_gemini_error_code": getattr(gemini_result, "error_code", None),
            }, "unavailable")
        )

    except Exception as e:
        logger.error("[QWEN_API] Exception : %s", type(e).__name__)
        return JSONResponse(
            status_code=200,
            content=_legacy_response_fields({
                "error": "AI analysis failed",
                "error_type": type(e).__name__,
                **{key: None for key in FIELDS},
                "_source": "ollama_error",
                "_model": MODEL,
                "extraction_status": EXTRACTION_FAILED,
            }, "error")
        )
