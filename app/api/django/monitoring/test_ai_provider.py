"""
Tests de la couche fournisseur IA centralisee (app/api/ai/ai_provider.py).

Aucun appel reseau, aucune cle API : tous les echanges HTTP sont remplaces
par des doubles de test. L'objectif est de verifier que la couche :

  * ne confond jamais une erreur avec une valeur (pas de valeur par defaut
    rassurante) ;
  * classe les echecs (auth, modele introuvable, quota, 5xx, timeout,
    JSON illisible, blocage de securite) avec un code stable ;
  * borne les essais et reessaie uniquement ce qui est reessayable ;
  * expose un repli Ollama **explicite** et jamais silencieux ;
  * n'expose jamais la cle dans le rapport d'etat.

Le SDK officiel `google-genai` n'est pas installe dans cet environnement :
le chemin REST (`models.generateContent`) est donc celui qui est exerce ici.
"""

import os
import sys
import unittest
from unittest.mock import patch

import requests
from django.test import SimpleTestCase

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "ai"))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

try:
    import ai_provider
except ImportError as exc:  # pragma: no cover - dependances de service absentes
    ai_provider = None
    _IMPORT_ERROR = exc


class _FakeResponse:
    """Reponse HTTP minimale, suffisante pour la couche fournisseur."""

    def __init__(self, status_code=200, payload=None, json_raises=False):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self._json_raises = json_raises

    def json(self):
        if self._json_raises:
            raise ValueError("not json")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def _gemini_ok(payload):
    return _FakeResponse(200, payload)


def _candidate(text):
    return {
        "candidates": [
            {"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}
        ]
    }


# Environnement neutre : pas de cle, pas de repli automatique vers Ollama.
_NO_KEY_ENV = {
    "GEMINI_API_KEY": "",
    "GEMINI_ENABLED": "",
    "GEMINI_USE_SDK": "0",
    "GEMINI_MAX_ATTEMPTS": "3",
    "GEMINI_RETRY_BACKOFF_SECONDS": "0",
}
_KEY_ENV = dict(_NO_KEY_ENV, GEMINI_API_KEY="test-key-not-a-secret")


@unittest.skipIf(ai_provider is None, "ai_provider non importable")
class GeminiConfigTests(SimpleTestCase):
    @patch.dict(os.environ, _NO_KEY_ENV, clear=False)
    def test_missing_key_is_not_configured_and_no_call_is_made(self):
        with patch("ai_provider.requests.post") as post:
            result = ai_provider.gemini_generate("prompt", schema={})
        post.assert_not_called()
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_NOT_CONFIGURED)

    @patch.dict(os.environ, dict(_KEY_ENV, GEMINI_ENABLED="0"), clear=False)
    def test_enabled_flag_off_disables_call(self):
        with patch("ai_provider.requests.post") as post:
            result = ai_provider.gemini_generate("prompt")
        post.assert_not_called()
        self.assertEqual(result.error_code, ai_provider.ERR_NOT_CONFIGURED)

    @patch.dict(os.environ, _NO_KEY_ENV, clear=False)
    def test_status_report_never_exposes_the_key(self):
        report = ai_provider.status_report()
        self.assertIn("gemini", report)
        self.assertFalse(report["gemini"]["key_present"])
        # Aucune valeur de cle, meme vide, au niveau racine.
        self.assertNotIn("api_key", report["gemini"])
        self.assertNotIn("GEMINI_API_KEY", str(report))

    @patch.dict(os.environ, _KEY_ENV, clear=False)
    def test_status_report_reports_presence_but_not_value(self):
        report = ai_provider.status_report()
        self.assertTrue(report["gemini"]["key_present"])
        self.assertNotIn("test-key-not-a-secret", str(report))


@unittest.skipIf(ai_provider is None, "ai_provider non importable")
class GeminiHttpErrorTests(SimpleTestCase):
    def _call(self, response_or_exc, *, attempts=1):
        env = dict(_KEY_ENV, GEMINI_MAX_ATTEMPTS=str(attempts))
        with patch.dict(os.environ, env, clear=False):
            if isinstance(response_or_exc, Exception):
                side = response_or_exc
            else:
                side = response_or_exc
            with patch("ai_provider.requests.post", side_effect=side):
                return ai_provider.gemini_generate(
                    "prompt", schema={"type": "OBJECT"}
                )

    def test_timeout_is_reported_with_stable_code(self):
        result = self._call(requests.Timeout("slow"))
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_TIMEOUT)

    def test_unreachable_service_is_reported(self):
        result = self._call(requests.ConnectionError("down"))
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_UNAVAILABLE)

    def test_rate_limit_is_retried_then_reported(self):
        calls = []

        def side(*args, **kwargs):
            calls.append(1)
            return _FakeResponse(429, {"error": {"message": "quota"}})

        result = self._call(side, attempts=3)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_RATE_LIMITED)
        self.assertEqual(len(calls), 3, "429 doit être réessayé jusqu'à la borne.")
        self.assertEqual(result.attempts, 3)

    def test_auth_error_is_not_retried(self):
        calls = []

        def side(*args, **kwargs):
            calls.append(1)
            return _FakeResponse(401, {"error": {"message": "bad key"}})

        result = self._call(side, attempts=3)
        self.assertEqual(result.error_code, ai_provider.ERR_AUTH)
        self.assertEqual(len(calls), 1, "401 ne doit pas être réessayé.")
        self.assertEqual(result.http_status, 401)

    def test_model_not_found_is_not_retried(self):
        calls = []

        def side(*args, **kwargs):
            calls.append(1)
            return _FakeResponse(404, {"error": {"message": "model"}})

        result = self._call(side, attempts=3)
        self.assertEqual(result.error_code, ai_provider.ERR_MODEL_NOT_FOUND)
        self.assertEqual(len(calls), 1)

    def test_bad_request_is_not_retried(self):
        calls = []

        def side(*args, **kwargs):
            calls.append(1)
            return _FakeResponse(400, {"error": {"message": "bad"}})

        result = self._call(side, attempts=3)
        self.assertEqual(result.error_code, ai_provider.ERR_BAD_REQUEST)
        self.assertEqual(len(calls), 1)

    def test_server_error_is_retried(self):
        calls = []

        def side(*args, **kwargs):
            calls.append(1)
            return _FakeResponse(503, {"error": {"message": "unavailable"}})

        result = self._call(side, attempts=2)
        self.assertEqual(len(calls), 2)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_SERVER)


@unittest.skipIf(ai_provider is None, "ai_provider non importable")
class GeminiParsingTests(SimpleTestCase):
    def _call(self, payload):
        with patch.dict(os.environ, _KEY_ENV, clear=False):
            with patch(
                "ai_provider.requests.post",
                return_value=_FakeResponse(200, payload),
            ):
                return ai_provider.gemini_generate("prompt", schema={"type": "OBJECT"})

    def test_valid_json_is_parsed(self):
        text = '{"qb": 260, "pa": 120}'
        result = self._call(_candidate(text))
        self.assertTrue(result.ok)
        self.assertEqual(result.data, {"qb": 260, "pa": 120})
        self.assertEqual(result.provider, "gemini")

    def test_two_hundred_but_non_json_body_is_an_error(self):
        with patch.dict(os.environ, _KEY_ENV, clear=False):
            with patch(
                "ai_provider.requests.post",
                return_value=_FakeResponse(200, json_raises=True),
            ):
                result = ai_provider.gemini_generate("prompt", schema={"type": "OBJECT"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_INVALID_JSON)

    def test_unparsable_model_text_is_an_error_not_a_default(self):
        result = self._call(_candidate("desole, je ne peux pas repondre"))
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_INVALID_JSON)
        self.assertIsNone(result.data)

    def test_empty_candidate_is_reported(self):
        result = self._call({"candidates": []})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_EMPTY_ANSWER)

    def test_prompt_blocked_by_safety_filters_is_reported(self):
        result = self._call({"promptFeedback": {"blockReason": "SAFETY"}})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_BLOCKED)

    def test_finish_reason_safety_is_reported(self):
        payload = {
            "candidates": [
                {"content": {"parts": [{"text": ""}]}, "finishReason": "SAFETY"}
            ]
        }
        result = self._call(payload)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_BLOCKED)

    def test_text_mode_without_schema_returns_raw_text(self):
        with patch.dict(os.environ, _KEY_ENV, clear=False):
            with patch(
                "ai_provider.requests.post",
                return_value=_FakeResponse(200, _candidate("bonjour")),
            ):
                result = ai_provider.gemini_generate("prompt")
        self.assertTrue(result.ok)
        self.assertEqual(result.text, "bonjour")
        self.assertIsNone(result.data)


@unittest.skipIf(ai_provider is None, "ai_provider non importable")
class FallbackTests(SimpleTestCase):
    @patch.dict(os.environ, _KEY_ENV, clear=False)
    def test_fallback_to_ollama_is_explicit(self):
        with patch(
            "ai_provider.requests.post",
            return_value=_FakeResponse(500, {"error": {"message": "boom"}}),
        ):
            result = ai_provider.generate_json("prompt", schema={"type": "OBJECT"})
        self.assertFalse(result.ok)
        self.assertEqual(result.provider, "ollama")
        self.assertEqual(result.fallback, "ollama_after_gemini_error")

    @patch.dict(os.environ, _KEY_ENV, clear=False)
    def test_no_fallback_when_not_allowed(self):
        with patch(
            "ai_provider.requests.post",
            return_value=_FakeResponse(500, {"error": {"message": "boom"}}),
        ):
            result = ai_provider.generate_json(
                "prompt", schema={"type": "OBJECT"}, allow_fallback=False
            )
        self.assertFalse(result.ok)
        self.assertEqual(result.provider, "gemini")
        self.assertIsNone(result.fallback)

    @patch.dict(os.environ, _NO_KEY_ENV, clear=False)
    def test_ollama_used_when_gemini_unconfigured(self):
        ollama_payload = {"message": {"content": '{"qb": 250}'}}
        with patch(
            "ai_provider.requests.post", return_value=_FakeResponse(200, ollama_payload)
        ):
            result = ai_provider.generate_json("prompt", schema={"type": "OBJECT"})
        self.assertTrue(result.ok)
        self.assertEqual(result.provider, "ollama")
        self.assertEqual(result.data, {"qb": 250})
        # Gemini n'a pas repondu : le repli n'est pas rattache a une erreur
        # Gemini puisqu'il n'a meme pas ete appele.
        self.assertIsNone(result.fallback)

    @patch.dict(os.environ, _NO_KEY_ENV, clear=False)
    def test_ollama_invalid_json_is_an_error(self):
        with patch(
            "ai_provider.requests.post",
            return_value=_FakeResponse(200, {"message": {"content": "pas du json"}}),
        ):
            result = ai_provider.generate_json("prompt", schema={"type": "OBJECT"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, ai_provider.ERR_INVALID_JSON)
        self.assertIsNone(result.data)


@unittest.skipIf(ai_provider is None, "ai_provider non importable")
class SchemaShapeTests(SimpleTestCase):
    def test_rest_payload_carries_schema_and_inline_image(self):
        captured = {}

        def side(url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["headers"] = headers or {}
            captured["body"] = json or {}
            return _FakeResponse(200, _candidate('{"qb": 1}'))

        with patch.dict(os.environ, _KEY_ENV, clear=False):
            with patch("ai_provider.requests.post", side_effect=side):
                ai_provider.gemini_generate(
                    "prompt",
                    image_bytes=b"\xff\xd8\xff",
                    image_mime="image/jpeg",
                    schema=ai_provider.OCR_EXTRACTION_SCHEMA,
                )

        self.assertIn(":generateContent", captured["url"])
        cfg = captured["body"]["generationConfig"]
        self.assertEqual(cfg["response_mime_type"], "application/json")
        self.assertEqual(cfg["response_schema"], ai_provider.OCR_EXTRACTION_SCHEMA)
        parts = captured["body"]["contents"][0]["parts"]
        self.assertTrue(any("inline_data" in p for p in parts))
        # La cle voyage dans l'entete dedie, jamais dans le corps.
        self.assertIn("x-goog-api-key", captured["headers"])
        self.assertNotIn("test-key-not-a-secret", str(captured["body"]))

    def test_api_base_override_is_honoured(self):
        captured = {}

        def side(url, headers=None, json=None, timeout=None):
            captured["url"] = url
            return _FakeResponse(200, _candidate('{"qb": 1}'))

        env = dict(_KEY_ENV, GEMINI_API_BASE="http://localhost:9999/v1beta/")
        with patch.dict(os.environ, env, clear=False):
            with patch("ai_provider.requests.post", side_effect=side):
                ai_provider.gemini_generate("prompt", schema={"type": "OBJECT"})

        self.assertTrue(captured["url"].startswith("http://localhost:9999/v1beta/"))
