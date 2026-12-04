"""
app/api/ai/ai_provider.py
-------------------------
Couche de fournisseur IA centralisée, réutilisée par :

  * le service FastAPI d'extraction OCR (`qwen_api.py`)          → agent 1 ;
  * Django `monitoring/ai_service.py` (analyse + explication)    → agents 4 ;
  * Django `seances/services.py` (résumé de séance)             → agent 5 ;
  * Django `monitoring/assistant.py` (reformulation)             → agent 6.

Gemini API est le fournisseur **principal**. Deux chemins d'appel coexistent :

  1. SDK officiel `google-genai` (`google.genai.Client.models.generate_content`),
     utilisé dès qu'il est installé et importable — c'est le chemin recommandé ;
  2. appel REST direct `models.generateContent` via `requests`
     (documentation officielle : https://ai.google.dev/api/generate-content),
     utilisé en repli automatique si le SDK est absent ou lève une erreur
     d'import. L'endpoint REST est stable et reste surchargeable par
     `GEMINI_API_BASE`.

Ce second chemin garantit que le service reste fonctionnel même si le SDK
n'est pas installé (environnement de test minimal, image allégée), sans
dupliquer la logique de gestion d'erreurs : les deux chemins convergent vers
la même validation.

Ollama reste le fournisseur **alternatif local**, utilisé en repli lorsque
Gemini n'est pas configuré ou répond en erreur.

Règles non négociables appliquées ici :
  * aucun secret en dur, tout vient de l'environnement ;
  * aucune donnée du prompt n'est journalisée (ni image, ni mesure, ni
    identifiant) : seuls modèle, statut, code HTTP et latence sont tracés ;
  * une réponse invalide produit une erreur explicite, jamais une valeur
    par défaut rassurante ;
  * les appels sont limités (timeout + nombre d'essais borné) ; aucune
    boucle.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import dataclass, field

import requests

logger = logging.getLogger("ai.provider")

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"

# Codes d'erreur stables exposés aux appelants.
ERR_NOT_CONFIGURED = "not_configured"
ERR_AUTH = "auth_error"
ERR_MODEL_NOT_FOUND = "model_not_found"
ERR_RATE_LIMITED = "rate_limited"
ERR_BAD_REQUEST = "bad_request"
ERR_SERVER = "server_error"
ERR_TIMEOUT = "timeout"
ERR_UNAVAILABLE = "unavailable"
ERR_INVALID_JSON = "invalid_json"
ERR_BLOCKED = "blocked"
ERR_EMPTY_ANSWER = "empty_answer"

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass
class ProviderResult:
    """Résultat normalisé d'un appel à un fournisseur IA.

    `ok` est True uniquement si le fournisseur a répondu ET que la réponse a
    passé la validation (JSON lisible et objet). Autrement, `error_code`
    décrit l'échec : aucun appelant ne doit confondre une erreur avec une
    valeur.
    """

    ok: bool
    provider: str
    model: str | None = None
    text: str | None = None
    data: dict | None = None
    error: str | None = None
    error_code: str | None = None
    latency_ms: int | None = None
    attempts: int = 0
    http_status: int | None = None
    fallback: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "model": self.model,
            "text": self.text,
            "data": self.data,
            "error": self.error,
            "error_code": self.error_code,
            "latency_ms": self.latency_ms,
            "attempts": self.attempts,
            "http_status": self.http_status,
            "fallback": self.fallback,
            **self.extra,
        }


# ---------------------------------------------------------------------------
# Configuration (variables d'environnement, jamais de secret en dur)
# ---------------------------------------------------------------------------

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        logger.warning("Variable %s invalide : valeur par défaut utilisée.", name)
        return default


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(float(raw)) if raw else default
    except ValueError:
        logger.warning("Variable %s invalide : valeur par défaut utilisée.", name)
        return default


def gemini_api_key() -> str:
    return _env("GEMINI_API_KEY")


def gemini_model() -> str:
    return _env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL) or DEFAULT_GEMINI_MODEL


def gemini_api_base() -> str:
    return (
        _env("GEMINI_API_BASE", DEFAULT_GEMINI_API_BASE) or DEFAULT_GEMINI_API_BASE
    ).rstrip("/")


def gemini_timeout() -> float:
    return _env_float("GEMINI_TIMEOUT_SECONDS", 30.0)


def gemini_max_attempts() -> int:
    return max(1, _env_int("GEMINI_MAX_ATTEMPTS", 3))


def gemini_retry_backoff() -> float:
    return _env_float("GEMINI_RETRY_BACKOFF_SECONDS", 1.0)


def gemini_use_sdk() -> bool:
    """Indique si le SDK officiel `google-genai` doit être tenté en premier.

    `GEMINI_USE_SDK=0/false/no/off` force l'appel REST ; toute autre valeur
    (par défaut) laisse le SDK être utilisé s'il est importable.
    """
    return _env("GEMINI_USE_SDK", "1").lower() not in ("0", "false", "no", "off")


def gemini_enabled() -> bool:
    """Gemini est actif si une clé est configurée et si l'exploitation est
    autorisée par `GEMINI_ENABLED` (permet de couper explicitement l'envoi de
    données vers un fournisseur externe)."""
    flag = _env("GEMINI_ENABLED", "").lower()
    if flag in ("0", "false", "no", "off"):
        return False
    if flag in ("1", "true", "yes", "on"):
        return bool(gemini_api_key())
    return bool(gemini_api_key())


# ---------------------------------------------------------------------------
# Schémas de sortie structurée (JSON Schema REST, cf. generateContent)
# ---------------------------------------------------------------------------

_NUMBER_OR_NULL = {"anyOf": [{"type": "NUMBER"}, {"type": "INTEGER"}, {"type": "NULL"}]}

OCR_EXTRACTION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "qb": _NUMBER_OR_NULL,
        "pa": _NUMBER_OR_NULL,
        "pv": _NUMBER_OR_NULL,
        "ptm": _NUMBER_OR_NULL,
        "uf_volume": _NUMBER_OR_NULL,
        "uf_rate": _NUMBER_OR_NULL,
        "heparin": _NUMBER_OR_NULL,
    },
    "required": ["qb", "pa", "pv", "ptm", "uf_volume", "uf_rate", "heparin"],
}

MEASUREMENT_ANALYSIS_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "risk_level": {"type": "STRING", "enum": ["LOW", "MEDIUM", "HIGH"]},
        "analysis": {"type": "STRING"},
        "recommendation": {"type": "STRING"},
    },
    "required": ["risk_level", "analysis", "recommendation"],
}

ALERT_EXPLANATION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "fait_mesure": {"type": "STRING"},
        "incertitudes": {"type": "ARRAY", "items": {"type": "STRING"}},
        "suggestions": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["fait_mesure", "incertitudes", "suggestions"],
}

# Explication bilingue (français + arabe) d'une alerte déjà calculée de
# façon déterministe. Une seule requête produit les deux langues : cela
# évite de doubler la latence et le coût d'un appel par langue.
ALERT_EXPLANATION_BILINGUAL_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "fait_mesure_fr": {"type": "STRING"},
        "fait_mesure_ar": {"type": "STRING"},
        "incertitudes_fr": {"type": "ARRAY", "items": {"type": "STRING"}},
        "incertitudes_ar": {"type": "ARRAY", "items": {"type": "STRING"}},
        "suggestions_fr": {"type": "ARRAY", "items": {"type": "STRING"}},
        "suggestions_ar": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": [
        "fait_mesure_fr",
        "fait_mesure_ar",
        "incertitudes_fr",
        "incertitudes_ar",
        "suggestions_fr",
        "suggestions_ar",
    ],
}

SESSION_SUMMARY_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "resume_court": {"type": "STRING"},
        "qualite_seance": {"type": "STRING", "enum": ["normale", "difficile"]},
        "points_attention": {"type": "ARRAY", "items": {"type": "STRING"}},
        "resume_complet": {"type": "STRING"},
    },
    "required": ["resume_court", "qualite_seance", "points_attention", "resume_complet"],
}


# ---------------------------------------------------------------------------
# Parsing des réponses
# ---------------------------------------------------------------------------

def _extract_json_object(raw: str):
    """Extrait un objet JSON d'une réponse texte. Retourne (dict|None, erreur)."""
    if not raw or not raw.strip():
        return None, "Réponse vide du modèle"
    start = raw.find("{")
    end = raw.rfind("}") + 1
    if start == -1 or end == 0:
        return None, "Aucun objet JSON dans la réponse du modèle"
    try:
        parsed = json.loads(raw[start:end])
    except json.JSONDecodeError as exc:
        return None, f"JSON illisible ({exc.msg})"
    if not isinstance(parsed, dict):
        return None, "La réponse du modèle n'est pas un objet JSON"
    return parsed, None


def _candidate_text(payload: dict):
    """Texte du premier candidat, avec détection des refus.

    Retourne (texte|None, erreur|None, code_erreur|None).
    """
    feedback = payload.get("promptFeedback") or {}
    block_reason = feedback.get("blockReason")
    if block_reason:
        return None, f"Requête bloquée par les filtres de sécurité ({block_reason})", ERR_BLOCKED

    candidates = payload.get("candidates")
    if not candidates:
        return None, "Aucun candidat dans la réponse du modèle", ERR_EMPTY_ANSWER

    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    finish_reason = candidate.get("finishReason")
    if finish_reason in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"):
        return None, f"Réponse interrompue ({finish_reason})", ERR_BLOCKED
    if finish_reason == "MAX_TOKENS":
        # Le texte partiel peut être utilisable, mais il est tronqué : on le
        # signale plutôt que de faire passer une réponse incomplète pour une
        # réponse valide.
        logger.warning("Réponse tronquée (MAX_TOKENS) : réduire le prompt.")

    content = candidate.get("content") or {}
    parts = content.get("parts") or []
    text = "".join(
        part.get("text", "") for part in parts if isinstance(part, dict)
    ).strip()
    if not text:
        return None, "Réponse sans texte exploitable", ERR_EMPTY_ANSWER
    return text, None, None


def _http_status_error_code(status: int) -> str:
    """Code d'erreur stable pour un statut HTTP non-200 de l'API Gemini."""
    if status in (401, 403):
        return ERR_AUTH
    if status == 404:
        return ERR_MODEL_NOT_FOUND
    if status == 400:
        return ERR_BAD_REQUEST
    if status == 429:
        return ERR_RATE_LIMITED
    return ERR_SERVER


def _validate_structured_text(
    text: str | None, *, schema: dict | None, json_mode: bool
):
    """Valide le texte d'une réponse structurée.

    Retourne `(data, error, error_code)`. Aucune valeur n'est devinée : un
    JSON absent ou illisible produit une erreur explicite, jamais un objet
    vide présenté comme un succès.
    """
    if schema is None and not json_mode:
        return None, None, None
    data, parse_error = _extract_json_object(text or "")
    if data is None:
        return None, parse_error, ERR_INVALID_JSON
    return data, None, None


# ---------------------------------------------------------------------------
# Fournisseur Gemini (principal)
# ---------------------------------------------------------------------------

def _gemini_sdk_available() -> bool:
    """Le SDK officiel est-il importable ? Jamais d'échec bloquant."""
    try:
        import google.genai  # noqa: F401
    except Exception:  # ImportError, mais aussi erreurs de config du SDK
        return False
    return True


def _gemini_sdk_generate(
    prompt: str,
    *,
    image_bytes: bytes | None,
    image_mime: str,
    schema: dict | None,
    json_mode: bool,
    temperature: float,
    timeout: float,
) -> ProviderResult | None:
    """Appel Gemini via le SDK officiel `google-genai`.

    Retourne un `ProviderResult` si le SDK est disponible et que l'appel
    aboutit (succès, ou erreur applicative explicite comme une réponse vide /
    un JSON invalide). Retourne `None` si le SDK est absent, inexploitable,
    ou si l'appel lève une exception (réseau, authentification, quota) : dans
    ce cas l'appelant bascule sur le chemin REST, déjà instrumenté pour
    classer précisément ces erreurs.
    """
    model = gemini_model()
    started = time.monotonic()

    try:
        from google import genai
        from google.genai import types
    except Exception as exc:  # SDK absent ou import cassé
        logger.info("SDK google-genai indisponible (%s) : repli REST.", type(exc).__name__)
        return None

    def result(**kwargs) -> ProviderResult:
        kwargs.setdefault("provider", "gemini")
        kwargs.setdefault("model", model)
        kwargs.setdefault("latency_ms", int((time.monotonic() - started) * 1000))
        kwargs.setdefault("extra", {"transport": "sdk"})
        return ProviderResult(**kwargs)

    try:
        client = genai.Client(
            api_key=gemini_api_key(),
            http_options={"timeout": int(timeout * 1000)},
        )
        contents: list = [prompt]
        if image_bytes:
            contents.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))
        config = types.GenerateContentConfig(temperature=temperature)
        if schema is not None:
            config.response_mime_type = "application/json"
            config.response_schema = schema
        elif json_mode:
            config.response_mime_type = "application/json"
        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=config,
        )
    except Exception as exc:
        # Le SDK encapsule les erreurs HTTP/réseau ; on laisse le chemin REST
        # (déjà instrumenté pour 401/403/404/429/5xx) traiter l'échec.
        logger.info(
            "Appel SDK Gemini en échec (%s) : repli REST.", type(exc).__name__
        )
        return None

    text = (getattr(response, "text", None) or "").strip()
    if not text:
        return result(
            ok=False,
            error="Réponse Gemini sans texte exploitable",
            error_code=ERR_EMPTY_ANSWER,
            http_status=200,
        )
    data, error, code = _validate_structured_text(
        text, schema=schema, json_mode=json_mode
    )
    if error:
        return result(
            ok=False, error=error, error_code=code, text=text[:500], http_status=200
        )
    logger.info(
        "Gemini SDK OK (modèle=%s, latence=%d ms)",
        model, int((time.monotonic() - started) * 1000),
    )
    return result(ok=True, text=text, data=data, http_status=200, attempts=1)


def gemini_generate(
    prompt: str,
    *,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    schema: dict | None = None,
    json_mode: bool = False,
    temperature: float = 0.0,
    timeout: float | None = None,
) -> ProviderResult:
    """Appel Gemini avec gestion explicite des erreurs, quotas et réponses
    invalides.

    Chemin principal : SDK officiel `google-genai` (si `GEMINI_USE_SDK` n'est
    pas désactivé et si le SDK est importable). Repli : appel REST direct.

    * `schema` active la sortie structurée — la réponse est alors validée
      comme objet JSON ;
    * `json_mode=True` force `application/json` sans schéma imposé ;
    * côté REST, les essais sont bornés (`GEMINI_MAX_ATTEMPTS`) avec un
      backoff exponentiel court, uniquement sur 429/5xx/erreurs réseau.
    """
    if not gemini_enabled():
        return ProviderResult(
            ok=False,
            provider="gemini",
            model=gemini_model(),
            error="Gemini non configuré (GEMINI_API_KEY absent ou désactivé)",
            error_code=ERR_NOT_CONFIGURED,
            latency_ms=0,
        )

    effective_timeout = timeout if timeout is not None else gemini_timeout()

    if gemini_use_sdk() and _gemini_sdk_available():
        sdk_result = _gemini_sdk_generate(
            prompt,
            image_bytes=image_bytes,
            image_mime=image_mime,
            schema=schema,
            json_mode=json_mode,
            temperature=temperature,
            timeout=effective_timeout,
        )
        if sdk_result is not None:
            return sdk_result

    return _gemini_generate_rest(
        prompt,
        image_bytes=image_bytes,
        image_mime=image_mime,
        schema=schema,
        json_mode=json_mode,
        temperature=temperature,
        timeout=effective_timeout,
    )


def _gemini_generate_rest(
    prompt: str,
    *,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    schema: dict | None = None,
    json_mode: bool = False,
    temperature: float = 0.0,
    timeout: float | None = None,
) -> ProviderResult:
    """Appel `models.generateContent` (REST v1beta) — chemin de repli.

    Gère explicitement les erreurs, les quotas et les réponses invalides.
    Utilisé lorsque le SDK `google-genai` est absent/inexploitable, ou lorsque
    `GEMINI_USE_SDK` le désactive.
    """
    model = gemini_model()
    started = time.monotonic()

    def result(**kwargs) -> ProviderResult:
        kwargs.setdefault("provider", "gemini")
        kwargs.setdefault("model", model)
        kwargs.setdefault(
            "latency_ms", int((time.monotonic() - started) * 1000)
        )
        kwargs.setdefault("extra", {"transport": "rest"})
        return ProviderResult(**kwargs)

    if not gemini_enabled():
        return result(
            ok=False,
            error="Gemini non configuré (GEMINI_API_KEY absent ou désactivé)",
            error_code=ERR_NOT_CONFIGURED,
        )

    parts: list[dict] = [{"text": prompt}]
    if image_bytes:
        parts.append(
            {
                "inline_data": {
                    "mime_type": image_mime,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }
            }
        )

    generation_config: dict = {"temperature": temperature}
    if schema is not None:
        generation_config["response_mime_type"] = "application/json"
        generation_config["response_schema"] = schema
    elif json_mode:
        generation_config["response_mime_type"] = "application/json"

    body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": generation_config}
    url = f"{gemini_api_base()}/models/{model}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": gemini_api_key()}
    effective_timeout = timeout if timeout is not None else gemini_timeout()
    attempts = gemini_max_attempts()
    backoff = gemini_retry_backoff()

    last_error = None
    last_code = None
    last_status = None

    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(
                url, headers=headers, json=body, timeout=effective_timeout
            )
        except requests.Timeout:
            last_error, last_code = "Délai d'attente Gemini dépassé", ERR_TIMEOUT
            logger.warning(
                "Gemini timeout (essai %d/%d, modèle=%s)", attempt, attempts, model
            )
        except requests.RequestException as exc:
            last_error, last_code = (
                f"Service Gemini injoignable ({type(exc).__name__})",
                ERR_UNAVAILABLE,
            )
            logger.warning(
                "Gemini injoignable (%s, essai %d/%d)", type(exc).__name__, attempt, attempts
            )
        else:
            last_status = response.status_code
            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError:
                    return result(
                        ok=False,
                        error="Réponse Gemini non JSON",
                        error_code=ERR_INVALID_JSON,
                        attempts=attempt,
                        http_status=200,
                    )
                if not isinstance(payload, dict):
                    return result(
                        ok=False,
                        error="Réponse Gemini de structure inattendue",
                        error_code=ERR_INVALID_JSON,
                        attempts=attempt,
                        http_status=200,
                    )
                text, error, code = _candidate_text(payload)
                if error:
                    return result(
                        ok=False, error=error, error_code=code, attempts=attempt,
                        http_status=200,
                    )
                data, parse_error, parse_code = _validate_structured_text(
                    text, schema=schema, json_mode=json_mode
                )
                if parse_error:
                    return result(
                        ok=False,
                        error=parse_error,
                        error_code=parse_code,
                        text=text[:500],
                        attempts=attempt,
                        http_status=200,
                    )
                logger.info(
                    "Gemini OK (modèle=%s, essai %d/%d, latence=%d ms)",
                    model, attempt, attempts, int((time.monotonic() - started) * 1000),
                )
                return result(
                    ok=True, text=text, data=data, attempts=attempt, http_status=200
                )

            # Erreurs HTTP non-200.
            try:
                detail = (response.json().get("error") or {}).get("message", "")
            except ValueError:
                detail = ""
            detail = str(detail)[:200]

            if response.status_code in (401, 403, 404, 400):
                return result(
                    ok=False,
                    error=f"Erreur Gemini HTTP {response.status_code} : {detail}",
                    error_code=_http_status_error_code(response.status_code),
                    attempts=attempt,
                    http_status=response.status_code,
                )
            last_error = f"Erreur Gemini HTTP {response.status_code}"
            last_code = _http_status_error_code(response.status_code)
            logger.warning(
                "Gemini HTTP %s (essai %d/%d, modèle=%s)",
                response.status_code, attempt, attempts, model,
            )

        if attempt < attempts and backoff > 0:
            time.sleep(min(backoff * (2 ** (attempt - 1)), 8.0))

    return result(
        ok=False,
        error=last_error or "Échec Gemini inconnu",
        error_code=last_code or ERR_UNAVAILABLE,
        attempts=attempts,
        http_status=last_status,
    )


# ---------------------------------------------------------------------------
# Fournisseur Ollama (alternatif local)
# ---------------------------------------------------------------------------

def ollama_generate(
    prompt: str,
    *,
    url: str | None = None,
    model: str | None = None,
    timeout: float | None = None,
    json_mode: bool = True,
    schema: dict | None = None,
) -> ProviderResult:
    """Appel au modèle local Ollama (`/api/chat`), conservé en alternatif.

    La sortie structurée Gemini n'existe pas côté Ollama : le schéma est
    simplement ignoré et la réponse est validée côté client.
    """
    url = url or _env("OLLAMA_CHAT_URL", "http://127.0.0.1:11434/api/chat")
    model = model or _env("OLLAMA_MODEL", "qwen2.5:3b")
    timeout = timeout if timeout is not None else _env_float("OLLAMA_TIMEOUT_SECONDS", 60.0)

    started = time.monotonic()
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
    }
    if json_mode:
        payload["format"] = "json"

    try:
        response = requests.post(url, json=payload, timeout=timeout)
        response.raise_for_status()
        raw = response.json().get("message", {}).get("content", "")
    except requests.RequestException as exc:
        return ProviderResult(
            ok=False,
            provider="ollama",
            model=model,
            error=f"Ollama injoignable ({type(exc).__name__})",
            error_code=ERR_UNAVAILABLE,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    except ValueError:
        return ProviderResult(
            ok=False,
            provider="ollama",
            model=model,
            error="Réponse Ollama non JSON",
            error_code=ERR_INVALID_JSON,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    latency_ms = int((time.monotonic() - started) * 1000)
    if json_mode or schema is not None:
        data, error = _extract_json_object(raw or "")
        if data is None:
            return ProviderResult(
                ok=False,
                provider="ollama",
                model=model,
                error=error,
                error_code=ERR_INVALID_JSON,
                text=(raw or "")[:500],
                latency_ms=latency_ms,
            )
        return ProviderResult(
            ok=True, provider="ollama", model=model, text=raw, data=data,
            latency_ms=latency_ms,
        )
    if not (raw or "").strip():
        return ProviderResult(
            ok=False,
            provider="ollama",
            model=model,
            error="Réponse Ollama vide",
            error_code=ERR_EMPTY_ANSWER,
            latency_ms=latency_ms,
        )
    return ProviderResult(
        ok=True, provider="ollama", model=model, text=raw, latency_ms=latency_ms
    )


# ---------------------------------------------------------------------------
# Point d'entrée unifié
# ---------------------------------------------------------------------------

def generate_json(
    prompt: str,
    *,
    schema: dict | None = None,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
    temperature: float = 0.0,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
    ollama_timeout: float | None = None,
    allow_fallback: bool = True,
) -> ProviderResult:
    """Appel structuré : Gemini d'abord, Ollama en repli documenté.

    Le repli est **explicite** dans le résultat (`fallback` indique le
    fournisseur utilisé) : un appelant ne doit jamais croire que Gemini a
    répondu quand c'est le modèle local qui l'a fait.
    """
    if gemini_enabled():
        result = gemini_generate(
            prompt,
            image_bytes=image_bytes,
            image_mime=image_mime,
            schema=schema,
            json_mode=True,
            temperature=temperature,
        )
        if result.ok:
            return result
        if not allow_fallback:
            return result
        result.fallback = "ollama"
        logger.info(
            "Gemini en échec (%s) : repli Ollama configuré.", result.error_code
        )
    elif not allow_fallback:
        return ProviderResult(
            ok=False,
            provider="gemini",
            model=gemini_model(),
            error="Gemini non configuré",
            error_code=ERR_NOT_CONFIGURED,
        )

    ollama_result = ollama_generate(
        prompt,
        url=ollama_url,
        model=ollama_model,
        timeout=ollama_timeout,
        json_mode=True,
        schema=schema,
    )
    if gemini_enabled():
        ollama_result.fallback = "ollama_after_gemini_error"
    return ollama_result


def generate_text(
    prompt: str,
    *,
    temperature: float = 0.0,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
    ollama_timeout: float | None = None,
    allow_fallback: bool = True,
) -> ProviderResult:
    """Réponse texte libre (reformulation, résumé narratif)."""
    return generate_json(
        prompt,
        schema=None,
        temperature=temperature,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        ollama_timeout=ollama_timeout,
        allow_fallback=allow_fallback,
    )


def status_report() -> dict:
    """État des fournisseurs, sans exposer la clé (seulement sa présence)."""
    key = gemini_api_key()
    sdk_available = _gemini_sdk_available()
    return {
        "gemini": {
            "enabled": gemini_enabled(),
            "configured": bool(key),
            "key_present": bool(key),
            "model": gemini_model(),
            "api_base": gemini_api_base(),
            "timeout_seconds": gemini_timeout(),
            "max_attempts": gemini_max_attempts(),
            "use_sdk": gemini_use_sdk(),
            "sdk_available": sdk_available,
            # Transport effectivement utilisé au prochain appel.
            "transport": "sdk" if (gemini_use_sdk() and sdk_available) else "rest",
        },
        "ollama": {
            "url": _env("OLLAMA_CHAT_URL", "http://127.0.0.1:11434/api/chat"),
            "model": _env("OLLAMA_MODEL", "qwen2.5:3b"),
        },
    }
