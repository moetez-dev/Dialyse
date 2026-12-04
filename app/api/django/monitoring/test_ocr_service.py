"""
Tests du service IA/OCR (app/api/ai/qwen_api.py).

Le service vit hors des applications Django ; ses fonctions pures sont
testees ici a travers le runner Django du depot, en neutralisant les appels
HTTP a Ollama (aucun modele n'est disponible en environnement de test).

Points verifies :
  * une reponse illisible du modele produit un echec explicite, sans valeur ;
  * une reponse partielle produit un statut PARTIAL, sans valeur manquante
    inventee ;
  * les alias de champs sont normalises ;
  * /health distingue service joignable et modele disponible.
"""

import os
import sys
import unittest
from unittest.mock import patch

from django.test import SimpleTestCase

AI_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "ai")
)
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

try:
    import qwen_api
except ImportError as exc:  # pragma: no cover - dependances de service absentes
    qwen_api = None
    _IMPORT_ERROR = exc


class _FakeResponse:
    """Reponse HTTP minimale, suffisante pour le service IA."""

    def __init__(self, status_code=200, payload=None, raise_for_status=False):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self._raise = raise_for_status

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        if self._raise:
            raise RuntimeError("HTTP error")


@unittest.skipIf(qwen_api is None, "service IA non importable")
class SanitizeExtractedDictTests(SimpleTestCase):
    def test_aliases_are_normalised(self):
        result = qwen_api.sanitize_extracted_dict(
            {
                "Qb": 260,
                "pression_arterielle": 120,
                "volume_uf": 1500,
                "taux_uf": 500,
                "heparine": 1000,
            }
        )

        self.assertEqual(result["qb"], 260.0)
        self.assertEqual(result["pa"], 120.0)
        self.assertEqual(result["uf_volume"], 1500.0)
        self.assertEqual(result["uf_rate"], 500.0)
        self.assertEqual(result["heparin"], 1000.0)

    def test_every_field_is_present_even_when_absent(self):
        result = qwen_api.sanitize_extracted_dict({})

        self.assertEqual(sorted(result.keys()), sorted(qwen_api.FIELDS))
        self.assertTrue(all(value is None for value in result.values()))

    def test_non_object_payload_yields_nulls(self):
        result = qwen_api.sanitize_extracted_dict(["pas", "un", "objet"])

        self.assertTrue(all(value is None for value in result.values()))

    def test_numeric_string_is_converted(self):
        result = qwen_api.sanitize_extracted_dict({"qb": " 260,5 "})
        self.assertEqual(result["qb"], 260.5)

    def test_booleans_are_not_numbers(self):
        result = qwen_api.sanitize_extracted_dict({"qb": True})
        self.assertIsNone(result["qb"])

    def test_decimal_comma_is_not_truncated(self):
        result = qwen_api.sanitize_extracted_dict({"qb": "260,5"})
        self.assertEqual(result["qb"], 260.5)

    def test_thousands_separator_is_removed(self):
        result = qwen_api.sanitize_extracted_dict({"uf_volume": "1,500"})
        self.assertEqual(result["uf_volume"], 1500.0)

    def test_infinite_and_nan_are_rejected(self):
        self.assertIsNone(qwen_api.parse_number(float("nan")))
        self.assertIsNone(qwen_api.parse_number(float("inf")))


@unittest.skipIf(qwen_api is None, "service IA non importable")
class ParseModelJsonTests(SimpleTestCase):
    def test_valid_object_is_parsed(self):
        data, error = qwen_api._parse_model_json('texte {"qb": 260} suite')
        self.assertIsNone(error)
        self.assertEqual(data["qb"], 260)

    def test_malformed_json_is_reported_not_guessed(self):
        data, error = qwen_api._parse_model_json('{"qb": 260,')
        self.assertIsNone(data)
        self.assertTrue(error)

    def test_empty_answer_is_reported(self):
        data, error = qwen_api._parse_model_json("")
        self.assertIsNone(data)
        self.assertTrue(error)

    def test_non_object_json_is_reported(self):
        data, error = qwen_api._parse_model_json("[1, 2, 3]")
        self.assertIsNone(data)
        self.assertTrue(error)


@unittest.skipIf(qwen_api is None, "service IA non importable")
class ExtractionStatusTests(SimpleTestCase):
    def test_all_fields_present_is_ok(self):
        payload = {field: 1 for field in qwen_api.FIELDS}
        self.assertEqual(qwen_api._extraction_status(payload), "OK")

    def test_partial_extraction(self):
        payload = {"qb": 1, "pa": 2}
        self.assertEqual(qwen_api._extraction_status(payload), "PARTIAL")

    def test_no_value_is_no_data(self):
        payload = {field: None for field in qwen_api.FIELDS}
        self.assertEqual(qwen_api._extraction_status(payload), "NO_DATA")


@unittest.skipIf(qwen_api is None, "service IA non importable")
class AnalyzeEndpointTests(SimpleTestCase):
    """Le point d'entree /analyze/ ne doit jamais produire de valeur inventee."""

    def _post(self, image=b"\xff\xd8\xff\xd9"):
        import io

        from fastapi.testclient import TestClient

        client = TestClient(qwen_api.app)
        return client.post(
            "/analyze/",
            files={"file": ("frame.jpg", io.BytesIO(image), "image/jpeg")},
        )

    @patch("qwen_api.requests.post")
    def test_valid_model_answer_is_normalised(self, mock_post):
        mock_post.return_value = _FakeResponse(
            200, {"response": '{"qb": 260, "pa": 120, "pv": 129}'}
        )

        response = self._post()

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["qb"], 260.0)
        self.assertEqual(body["extraction_status"], "PARTIAL")
        self.assertIsNone(body["ptm"])
        self.assertEqual(body["_model"], qwen_api.MODEL)

    @patch("qwen_api.requests.post")
    def test_malformed_model_answer_produces_no_value(self, mock_post):
        mock_post.return_value = _FakeResponse(200, {"response": "pas du json"})

        response = self._post()

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["extraction_status"], "FAILED")
        self.assertTrue(all(body[field] is None for field in qwen_api.FIELDS))
        self.assertIn("error", body)

    @patch("qwen_api.requests.post")
    def test_unreachable_model_produces_no_value(self, mock_post):
        mock_post.side_effect = OSError("connexion refusee")

        response = self._post()

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["extraction_status"], "FAILED")
        self.assertTrue(all(body[field] is None for field in qwen_api.FIELDS))
        self.assertIn("error", body)

    @patch("qwen_api.requests.post")
    def test_http_error_produces_no_value(self, mock_post):
        mock_post.return_value = _FakeResponse(500, {})

        response = self._post()

        body = response.json()
        self.assertEqual(body["extraction_status"], "FAILED")
        self.assertTrue(all(body[field] is None for field in qwen_api.FIELDS))

    def test_empty_file_is_refused(self):
        from fastapi.testclient import TestClient

        import io

        client = TestClient(qwen_api.app)
        response = client.post(
            "/analyze/", files={"file": ("frame.jpg", io.BytesIO(b""), "image/jpeg")}
        )
        self.assertEqual(response.status_code, 400)

    def _post_raw(self, image, filename="frame.jpg", content_type="image/jpeg"):
        import io

        from fastapi.testclient import TestClient

        client = TestClient(qwen_api.app)
        return client.post(
            "/analyze/",
            files={"file": (filename, io.BytesIO(image), content_type)},
        )

    def test_non_image_content_is_refused_without_provider_call(self):
        # Un fichier texte annonce comme image ne doit jamais atteindre le
        # modele de vision : rejet deterministe avant tout appel.
        with patch("qwen_api.ai_provider.gemini_generate") as gemini, patch(
            "qwen_api.requests.post"
        ) as ollama:
            response = self._post_raw(b"ceci n'est pas une image", "x.jpg", "image/jpeg")

        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertEqual(body["extraction_status"], "FAILED")
        self.assertEqual(body["reason"], "type_image_non_supporte")
        gemini.assert_not_called()
        ollama.assert_not_called()

    def test_oversized_image_is_refused_without_provider_call(self):
        oversized = b"\xff\xd8\xff" + b"0" * (qwen_api.MAX_IMAGE_BYTES + 1)
        with patch("qwen_api.ai_provider.gemini_generate") as gemini, patch(
            "qwen_api.requests.post"
        ) as ollama:
            response = self._post_raw(oversized)

        self.assertEqual(response.status_code, 413)
        self.assertTrue(response.json()["reason"].startswith("image_trop_volumineuse"))
        gemini.assert_not_called()
        ollama.assert_not_called()

    def test_png_and_webp_signatures_are_accepted(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        webp = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 16
        self.assertEqual(qwen_api.validate_image_bytes(png)[:2], (True, "ok"))
        self.assertEqual(qwen_api.validate_image_bytes(webp)[:2], (True, "ok"))

    def test_type_is_detected_from_bytes_not_filename(self):
        # Un PNG declare en .jpg doit etre reconnu comme PNG : le type reel
        # prime sur le nom de fichier.
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        ok, _reason, mime = qwen_api.validate_image_bytes(png)
        self.assertTrue(ok)
        self.assertEqual(mime, "image/png")


@unittest.skipIf(qwen_api is None, "service IA non importable")
class HealthEndpointTests(SimpleTestCase):
    @patch("qwen_api.requests.get")
    def test_health_reports_degraded_when_model_is_unreachable(self, mock_get):
        mock_get.side_effect = OSError("connexion refusee")

        from fastapi.testclient import TestClient

        client = TestClient(qwen_api.app)
        body = client.get("/health").json()

        self.assertEqual(body["status"], "degraded")
        self.assertFalse(body["model_available"])
        self.assertIn("detail", body)

    @patch("qwen_api.requests.get")
    def test_health_reports_model_available(self, mock_get):
        mock_get.return_value = _FakeResponse(
            200, {"models": [{"name": "qwen2.5vl:3b"}]}
        )

        from fastapi.testclient import TestClient

        client = TestClient(qwen_api.app)
        body = client.get("/health").json()

        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["model_available"])
