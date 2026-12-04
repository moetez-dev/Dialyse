"""
Tests du pipeline complet : acquisition -> IA/OCR -> validation -> persistance
-> decision -> alertes -> API.

Le service IA et le webhook n8n sont neutralises (mocks) : ce module verifie
la logique du pipeline, pas la disponibilite des services externes. La
verification avec les services reels est faite par les tests d'integration
(`scripts/evaluate_ocr.py` et la pile Docker).

Chaque scenario verifie l'etat attendu, pas seulement un code HTTP.
"""

import base64
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from accounts.models import Role, User
from machines.models import Machine
from monitoring.models import Alerte, LiveMeasurement, PipelineEvent
from patients.models import Patient
from seances.models import Alert as SeanceAlert
from seances.models import Seance

MQTT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "mqtt"))
if MQTT_ROOT not in sys.path:
    sys.path.insert(0, MQTT_ROOT)

try:
    import mqtt_listener
except Exception as exc:  # pragma: no cover - dependances de service absentes
    mqtt_listener = None
    _LISTENER_IMPORT_ERROR = exc


class _FakeAIResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class PipelineTestCase(TestCase):
    """Socle : une machine, une seance en cours, un utilisateur."""

    def setUp(self):
        self.role_admin = Role.objects.create(name="Admin")
        self.role_nurse = Role.objects.create(name="Infirmier")
        self.role_tech = Role.objects.create(name="Technicien")
        self.admin = User.objects.create(
            username="qa_admin",
            password="password123",
            role=self.role_admin,
            email="qa_admin@test.com",
            first_login=False,
        )
        self.nurse = User.objects.create(
            username="qa_nurse",
            password="password123",
            role=self.role_nurse,
            email="qa_nurse@test.com",
            first_login=False,
        )
        self.tech = User.objects.create(
            username="qa_tech",
            password="password123",
            role=self.role_tech,
            email="qa_tech@test.com",
            first_login=False,
        )
        self.patient = Patient.objects.create(
            first_name="QA",
            last_name="Pipeline",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="QA-M1", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            start_hour="08:00",
            duration=4,
        )
        # Le webhook n8n est absent en test.
        patcher = patch("monitoring.alerte.dispatch_n8n_critical_risk")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _login(self, user):
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()

    def _measure(self, **values):
        """Cree une mesure de test sur la seance en cours."""
        values.setdefault("status_validation", "VALIDATED")
        return LiveMeasurement.objects.create(seance=self.seance, **values)


@unittest.skipIf(mqtt_listener is None, "listener MQTT non importable")
class AcquisitionTests(PipelineTestCase):
    """Scenarios 1 a 10 : acquisition, schemas, pannes, reprises, doublons."""

    def test_1_valid_telemetry_is_persisted_with_provenance(self):
        payload = {
            "machine_id": "QA-M1",
            "message_id": "qa-001",
            "Qb": 260,
            "PA": 120,
            "PV": 129,
            "PTM": 121,
            "UF_volume": 1500,
            "UF_rate": 500,
            "Heparin": 1000,
        }

        self.assertTrue(mqtt_listener.save_telemetry_measurement(payload))

        measurement = LiveMeasurement.objects.get(message_id="qa-001")
        self.assertEqual(measurement.seance_id, self.seance.id)
        self.assertEqual(measurement.Debit_sang, 260.0)
        self.assertEqual(measurement.status_validation, "VALIDATED")
        self.assertEqual(measurement.extraction_status, "OK")
        self.assertEqual(measurement.source, "telemetry")
        self.assertIsNotNone(measurement.received_at)
        self.assertEqual(measurement.rules_version, "validation-1")
        self.assertTrue(all(v == "OK" for v in measurement.field_status.values()))

    def test_2_message_without_measurements_is_stored_without_value(self):
        payload = {"machine_id": "QA-M1", "message_id": "qa-002"}

        self.assertTrue(mqtt_listener.save_telemetry_measurement(payload))

        measurement = LiveMeasurement.objects.get(message_id="qa-002")
        self.assertEqual(measurement.status_validation, "INVALID")
        self.assertEqual(measurement.extraction_status, "NO_DATA")
        self.assertIsNone(measurement.Debit_sang)
        self.assertIsNone(measurement.PA)
        # Une mesure sans valeur ne declenche aucune decision clinique.
        self.assertEqual(measurement.alertes.count(), 0)
        self.assertEqual(SeanceAlert.objects.filter(seance=self.seance).count(), 0)

    def test_3_message_without_machine_id_is_refused(self):
        self.assertFalse(
            mqtt_listener.save_telemetry_measurement({"Qb": 250, "message_id": "qa-003"})
        )
        self.assertFalse(LiveMeasurement.objects.filter(message_id="qa-003").exists())

    def test_4_invalid_field_does_not_erase_the_valid_ones(self):
        payload = {
            "machine_id": "QA-M1",
            "message_id": "qa-004",
            "Qb": 99999,
            "PA": 120,
        }

        self.assertTrue(mqtt_listener.save_telemetry_measurement(payload))

        measurement = LiveMeasurement.objects.get(message_id="qa-004")
        self.assertIsNone(measurement.Debit_sang)
        self.assertEqual(measurement.PA, 120.0)
        self.assertEqual(measurement.status_validation, "UNCERTAIN")
        self.assertEqual(measurement.field_status["qb"], "INVALID")
        self.assertEqual(measurement.field_status["pa"], "OK")
        self.assertTrue(measurement.validation_errors)

    def test_5_measurement_without_active_session_is_refused(self):
        self.seance.status = "terminée"
        self.seance.save(update_fields=["status"])

        self.assertFalse(
            mqtt_listener.save_telemetry_measurement(
                {"machine_id": "QA-M1", "message_id": "qa-005", "Qb": 250}
            )
        )
        self.assertFalse(LiveMeasurement.objects.filter(message_id="qa-005").exists())

    def test_6_duplicate_message_is_ignored(self):
        payload = {"machine_id": "QA-M1", "message_id": "qa-006", "Qb": 250}

        self.assertTrue(mqtt_listener.save_telemetry_measurement(payload))
        self.assertFalse(mqtt_listener.save_telemetry_measurement(payload))

        self.assertEqual(LiveMeasurement.objects.filter(message_id="qa-006").count(), 1)

    def test_7_on_message_rejects_malformed_json(self):
        class _Msg:
            topic = "dialysis/machine/QA-M1"
            payload = b"{ceci n'est pas du json"

        with patch("mqtt_listener.logger") as logger:
            mqtt_listener.on_message(None, None, _Msg())

        self.assertTrue(logger.warning.called)
        self.assertEqual(LiveMeasurement.objects.count(), 0)

    def test_8_on_message_rejects_non_object_json(self):
        class _Msg:
            topic = "dialysis/machine/QA-M1"
            payload = b"[1, 2, 3]"

        mqtt_listener.on_message(None, None, _Msg())

        self.assertEqual(LiveMeasurement.objects.count(), 0)

    def test_9_on_message_accepts_a_utf8_bom(self):
        raw = json.dumps(
            {"machine_id": "QA-M1", "message_id": "qa-009", "Qb": 250}
        ).encode("utf-8-sig")

        class _Msg:
            topic = "dialysis/machine/QA-M1"
            payload = raw

        mqtt_listener.on_message(None, None, _Msg())

        self.assertTrue(LiveMeasurement.objects.filter(message_id="qa-009").exists())

    def test_10_database_failure_does_not_leave_a_partial_measurement(self):
        with patch.object(
            LiveMeasurement.objects, "create", side_effect=RuntimeError("disk full")
        ):
            self.assertFalse(
                mqtt_listener.save_telemetry_measurement(
                    {"machine_id": "QA-M1", "message_id": "qa-010", "Qb": 250}
                )
            )

        self.assertEqual(LiveMeasurement.objects.filter(message_id="qa-010").count(), 0)
        # L'echec technique est trace.
        self.assertTrue(
            PipelineEvent.objects.filter(
                event_type="PERSISTENCE", severity="ERROR"
            ).exists()
        )


@unittest.skipIf(mqtt_listener is None, "listener MQTT non importable")
class ImagePipelineTests(PipelineTestCase):
    """Scenarios 1, 4 et 5 : chemin image, IA indisponible, modele muet."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Les images sont ecrites dans un repertoire temporaire : les tests
        # ne doivent pas polluer le dossier media de l'utilisateur.
        cls._media_dir = tempfile.mkdtemp(prefix="pfa-qa-media-")
        cls._media_override = override_settings(MEDIA_ROOT=cls._media_dir)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media_dir, ignore_errors=True)
        super().tearDownClass()

    @patch("mqtt_listener.requests.post")
    def test_ai_service_unavailable_produces_no_measurement_value(self, mock_post):
        mock_post.side_effect = OSError("connexion refusee")

        self.assertTrue(mqtt_listener.process_and_save_image("QA-M1", b"\xff\xd8\xff\xd9"))

        measurement = LiveMeasurement.objects.latest("timestamp")
        self.assertEqual(measurement.extraction_status, "FAILED")
        self.assertEqual(measurement.status_validation, "INVALID")
        self.assertIsNone(measurement.Debit_sang)
        self.assertIsNone(measurement.PA)
        self.assertEqual(measurement.alertes.count(), 0)

    @patch("mqtt_listener.requests.post")
    def test_ai_service_error_status_produces_no_measurement_value(self, mock_post):
        mock_post.return_value = _FakeAIResponse(500, {})

        mqtt_listener.process_and_save_image("QA-M1", b"\xff\xd8\xff\xd9")

        measurement = LiveMeasurement.objects.latest("timestamp")
        self.assertEqual(measurement.extraction_status, "FAILED")
        self.assertIsNone(measurement.PA)

    @patch("mqtt_listener.requests.post")
    def test_ai_service_answer_with_all_null_values_is_an_explicit_failure(self, mock_post):
        mock_post.return_value = _FakeAIResponse(
            200,
            {
                "qb": None, "pa": None, "pv": None, "ptm": None,
                "uf_volume": None, "uf_rate": None, "heparin": None,
                "_source": "ollama_fallback",
                "error": "Ollama service unavailable or failed to parse image",
            },
        )

        mqtt_listener.process_and_save_image("QA-M1", b"\xff\xd8\xff\xd9")

        measurement = LiveMeasurement.objects.latest("timestamp")
        self.assertEqual(measurement.extraction_status, "FAILED")
        self.assertIsNone(measurement.PA)
        self.assertEqual(measurement.alertes.count(), 0)

    @patch("mqtt_listener.requests.post")
    def test_valid_ai_answer_produces_a_usable_measurement(self, mock_post):
        mock_post.return_value = _FakeAIResponse(
            200,
            {
                "qb": 260, "pa": 120, "pv": 129, "ptm": 121,
                "uf_volume": 1500, "uf_rate": 500, "heparin": 1000,
                "_source": "qwen_ollama", "_model": "qwen2.5vl:3b",
            },
        )

        mqtt_listener.process_and_save_image("QA-M1", b"\xff\xd8\xff\xd9")

        measurement = LiveMeasurement.objects.latest("timestamp")
        self.assertEqual(measurement.Debit_sang, 260.0)
        self.assertEqual(measurement.status_validation, "VALIDATED")
        self.assertEqual(measurement.extraction_model, "qwen2.5vl:3b")
        self.assertIsNotNone(measurement.image)

    @patch("mqtt_listener.requests.post")
    def test_acquisition_source_is_not_overwritten_by_ocr_source(self, mock_post):
        """Le canal d'acquisition et le moteur OCR sont deux provenances.

        Un upload de démonstration doit rester ``DEMO_IMAGE_UPLOAD`` même si
        l'OCR a été réalisé par Ollama (``qwen_ollama``).
        """
        mock_post.return_value = _FakeAIResponse(
            200,
            {
                "qb": 260, "pa": 120, "pv": 129, "ptm": 121,
                "uf_volume": 1500, "uf_rate": 500, "heparin": 1000,
                "_source": "qwen_ollama", "_model": "qwen2.5vl:3b",
            },
        )

        mqtt_listener.process_and_save_image(
            "QA-M1", b"\xff\xd8\xff\xd9", source="DEMO_IMAGE_UPLOAD"
        )

        measurement = LiveMeasurement.objects.latest("timestamp")
        self.assertEqual(measurement.source, "DEMO_IMAGE_UPLOAD")
        self.assertEqual(measurement.extraction_source, "qwen_ollama")
        self.assertEqual(measurement.extraction_model, "qwen2.5vl:3b")

    def _image_message(self, declared_source):
        payload = {
            "machine_id": "QA-M1",
            "message_id": "qa-source-provenance",
            "image_b64": base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii"),
            "_source": declared_source,
        }
        return SimpleNamespace(
            topic="dialysis/machine/QA-M1",
            payload=json.dumps(payload).encode("utf-8"),
        )

    @patch("mqtt_listener.process_and_save_image")
    def test_demo_upload_source_is_preserved_from_mqtt_json(self, mock_process):
        """Regression : le listener ecrasait DEMO_IMAGE_UPLOAD par MQTT_IMAGE."""
        message = self._image_message("DEMO_IMAGE_UPLOAD")

        mqtt_listener.on_message(None, None, message)

        mock_process.assert_called_once()
        self.assertEqual(
            mock_process.call_args.kwargs.get("source"), "DEMO_IMAGE_UPLOAD"
        )

    @patch("mqtt_listener.process_and_save_image")
    def test_demo_synthetic_source_is_preserved_from_mqtt_json(self, mock_process):
        message = self._image_message("DEMO_IMAGE_SYNTHETIC")

        mqtt_listener.on_message(None, None, message)

        mock_process.assert_called_once()
        self.assertEqual(
            mock_process.call_args.kwargs.get("source"), "DEMO_IMAGE_SYNTHETIC"
        )

    @patch("mqtt_listener.process_and_save_image")
    def test_mqtt_image_cannot_spoof_a_clinical_source(self, mock_process):
        """Une source clinique declaree par le client n'est pas acceptee."""
        for declared in ("telemetry", "AI_OCR", "source_inconnue", ""):
            with self.subTest(declared=declared):
                mock_process.reset_mock()
                message = self._image_message(declared)

                mqtt_listener.on_message(None, None, message)

                mock_process.assert_called_once()
                self.assertEqual(
                    mock_process.call_args.kwargs.get("source"), "MQTT_IMAGE"
                )

    @patch("mqtt_listener.requests.post")
    def test_image_without_active_session_is_not_persisted(self, mock_post):
        mock_post.return_value = _FakeAIResponse(200, {"qb": 260, "pa": 120})
        self.seance.status = "terminée"
        self.seance.save(update_fields=["status"])

        self.assertFalse(
            mqtt_listener.process_and_save_image("QA-M1", b"\xff\xd8\xff\xd9")
        )
        self.assertEqual(LiveMeasurement.objects.count(), 0)

    @patch("mqtt_listener.requests.post")
    def test_media_write_failure_does_not_lose_the_measurement(self, mock_post):
        """Un volume media indisponible ne doit pas faire perdre la mesure."""
        mock_post.return_value = _FakeAIResponse(200, {"qb": 260, "pa": 120})

        with patch("builtins.open", side_effect=OSError("volume indisponible")):
            with patch("mqtt_listener.os.makedirs", side_effect=OSError("volume indisponible")):
                self.assertTrue(
                    mqtt_listener.process_and_save_image("QA-M1", b"\xff\xd8\xff\xd9")
                )

        measurement = LiveMeasurement.objects.latest("timestamp")
        self.assertEqual(measurement.Debit_sang, 260.0)
        self.assertFalse(measurement.image)
        self.assertTrue(
            PipelineEvent.objects.filter(
                event_type="ACQUISITION", component="media", severity="WARNING"
            ).exists()
        )

    @patch("mqtt_listener.requests.post")
    def test_non_image_payload_is_rejected_before_ai_and_disk(self, mock_post):
        """Scenario 8 : un contenu non-image est rejete surement."""
        mock_post.return_value = _FakeAIResponse(200, {"qb": 260})
        machine_dir = os.path.join(self._media_dir, "machine_images")
        before = set(os.listdir(machine_dir)) if os.path.isdir(machine_dir) else set()

        self.assertFalse(
            mqtt_listener.process_and_save_image("QA-M1", b"pas une image")
        )

        mock_post.assert_not_called()
        self.assertEqual(LiveMeasurement.objects.count(), 0)
        self.assertTrue(
            PipelineEvent.objects.filter(
                event_type="ACQUISITION",
                component="mqtt",
                severity="WARNING",
            ).exists()
        )
        # Aucun nouveau fichier ne doit avoir ete ecrit.
        after = set(os.listdir(machine_dir)) if os.path.isdir(machine_dir) else set()
        self.assertEqual(after, before)

    @patch("mqtt_listener.requests.post")
    def test_oversized_image_is_rejected_before_ai_and_disk(self, mock_post):
        """Scenario 8 : une image depassant MAX_IMAGE_BYTES est rejetee."""
        mock_post.return_value = _FakeAIResponse(200, {"qb": 260})
        oversized = b"\xff\xd8\xff" + b"0" * (mqtt_listener.MAX_IMAGE_BYTES + 1)

        self.assertFalse(
            mqtt_listener.process_and_save_image("QA-M1", oversized)
        )

        mock_post.assert_not_called()
        self.assertEqual(LiveMeasurement.objects.count(), 0)

    @patch("mqtt_listener.requests.post")
    def test_empty_image_is_rejected(self, mock_post):
        mock_post.return_value = _FakeAIResponse(200, {"qb": 260})

        self.assertFalse(mqtt_listener.process_and_save_image("QA-M1", b""))
        mock_post.assert_not_called()

    def test_validate_image_payload_accepts_png_webp_and_rejects_text(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        webp = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 16
        jpeg = b"\xff\xd8\xff\xd9"

        self.assertEqual(mqtt_listener.validate_image_payload(jpeg)[:2], (True, "ok"))
        self.assertEqual(mqtt_listener.validate_image_payload(png)[:2], (True, "ok"))
        self.assertEqual(mqtt_listener.validate_image_payload(webp)[:2], (True, "ok"))
        ok, reason, mime = mqtt_listener.validate_image_payload(b"<html>nope</html>")
        self.assertFalse(ok)
        self.assertEqual(reason, "type_image_non_supporte")
        self.assertIsNone(mime)

    def test_on_message_rejects_malformed_base64_image(self):
        """Scenario 8 : image_b64 illisible → aucun traitement, aucune mesure."""
        import base64 as _b64

        raw = json.dumps(
            {
                "machine_id": "QA-M1",
                "message_id": "qa-b64-bad",
                "image_b64": "!!!pas du base64!!!",
            }
        ).encode("utf-8")

        class _Msg:
            topic = "dialysis/machine/QA-M1"
            payload = raw

        with patch("mqtt_listener.process_and_save_image") as save:
            mqtt_listener.on_message(None, None, _Msg())

        save.assert_not_called()
        self.assertEqual(LiveMeasurement.objects.count(), 0)

    def test_on_message_rejects_non_image_binary_on_image_topic(self):
        """Scenario 8 : binaire non-image sur topic image → rejet, pas d'appel IA."""
        class _Msg:
            topic = "dialysis/machine/QA-M1/image"
            payload = b"\x00\x01\x02\x03 not an image"

        with patch("mqtt_listener.process_and_save_image") as save, patch(
            "mqtt_listener.requests.post"
        ) as post:
            mqtt_listener.on_message(None, None, _Msg())

        # La validation vit dans process_and_save_image ; on verifie que le
        # binaire est bien route vers lui (qui le rejettera), et jamais vers
        # une mesure telemetrique.
        save.assert_called_once()
        self.assertEqual(save.call_args.kwargs.get("source"), "MQTT_IMAGE")
        self.assertEqual(LiveMeasurement.objects.count(), 0)
        post.assert_not_called()


class DecisionAndAlertTests(PipelineTestCase):
    """Scenarios 11 a 14 : decision, doublons, cooldown, aggravation, cycle de vie."""

    def test_11_alert_is_created_with_its_triggering_values(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(Debit_sang=80)
        alerts = analyser_mesure(measurement)

        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].danger_level, "HIGH")
        mirror = Alerte.objects.get(reading=measurement)
        self.assertEqual(mirror.parameter, "Debit_sang")
        self.assertEqual(mirror.measured_value, 80)
        self.assertEqual(mirror.threshold, 100)
        self.assertEqual(mirror.threshold_type, "critical_min")
        self.assertEqual(mirror.unit, "mL/min")
        self.assertIsNotNone(mirror.source_alert_id)

    def test_12_identical_alert_is_suppressed_by_the_cooldown(self):
        from monitoring.alerte import analyser_mesure

        analyser_mesure(self._measure(Debit_sang=80))
        analyser_mesure(self._measure(Debit_sang=82))

        self.assertEqual(Alerte.objects.filter(parameter="Debit_sang").count(), 1)

    def test_13_worsening_during_cooldown_creates_a_new_alert(self):
        from monitoring.alerte import analyser_mesure

        analyser_mesure(self._measure(Debit_sang=130))  # MEDIUM
        analyser_mesure(self._measure(Debit_sang=60))  # HIGH

        mirrors = Alerte.objects.filter(parameter="Debit_sang").order_by("timestamp")
        self.assertEqual(mirrors.count(), 2)
        escalated = Alerte.objects.get(
            parameter="Debit_sang", threshold_type="critical_min"
        )
        self.assertEqual(escalated.niveau, "RED")
        self.assertEqual(escalated.escalation_level, 1)

    def test_14_growing_deviation_during_cooldown_creates_a_new_alert(self):
        from monitoring.alerte import analyser_mesure

        analyser_mesure(self._measure(Debit_sang=145))
        analyser_mesure(self._measure(Debit_sang=100))

        self.assertEqual(Alerte.objects.filter(parameter="Debit_sang").count(), 2)

    def test_14b_opposite_condition_is_not_blocked_by_the_cooldown(self):
        """Pression critique haute puis critique basse : deux conditions
        distinctes, la seconde ne doit pas etre masquee par le cooldown."""
        from monitoring.alerte import analyser_mesure

        analyser_mesure(self._measure(PA=240))
        analyser_mesure(self._measure(PA=40))

        mirrors = Alerte.objects.filter(parameter="PA").order_by("timestamp")
        self.assertEqual(mirrors.count(), 2)
        opposite = Alerte.objects.get(parameter="PA", threshold_type="critical_min")
        self.assertEqual(opposite.threshold_type, "critical_min")
        self.assertEqual(opposite.escalation_level, 0)

    def test_15_rejected_measurement_never_triggers_a_decision(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(
            PA=250, status_validation="INVALID", field_status={"pa": "INVALID"}
        )
        self.assertEqual(analyser_mesure(measurement), [])
        self.assertEqual(measurement.alertes.count(), 0)

    def test_16_uncertain_field_is_not_evaluated_but_valid_ones_are(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(
            PA=250, PV=300, status_validation="UNCERTAIN",
            field_status={"pa": "OK", "pv": "INVALID"},
        )
        analyser_mesure(measurement)

        parameters = set(measurement.alertes.values_list("parameter", flat=True))
        self.assertIn("PA", parameters)
        self.assertNotIn("PV", parameters)

    def test_16a_recalling_the_engine_on_a_measurement_is_idempotent(self):
        """Rejouer la decision sur la meme mesure ne cree pas de doublon."""
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(Debit_sang=80)

        first = analyser_mesure(measurement)
        second = analyser_mesure(measurement)

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertEqual(measurement.alertes.count(), 1)
        self.assertEqual(
            Alerte.objects.filter(reading=measurement, parameter="Debit_sang").count(), 1
        )

    def test_16b_concurrent_duplicate_mirror_is_blocked_by_the_database(self):
        """La contrainte unique (mesure, parametre) empeche un doublon issu
        d'un traitement concurrent qui aurait passe le controle applicatif."""
        from django.db import IntegrityError, transaction

        from monitoring.alerte import analyser_mesure
        from monitoring.models import Alerte as MirrorAlerte

        measurement = self._measure(Debit_sang=80)
        analyser_mesure(measurement)
        self.assertEqual(measurement.alertes.count(), 1)

        # Simulation d'un second ecrivain concurrent qui tenterait d'inserer
        # la meme alerte miroir sans voir la premiere.
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                MirrorAlerte.objects.create(
                    reading=measurement,
                    niveau="RED",
                    message="doublon concurrent",
                    parameter="Debit_sang",
                    measured_value=80,
                    threshold=100,
                    threshold_type="critical_min",
                    origin="THRESHOLD",
                )

        self.assertEqual(measurement.alertes.count(), 1)

    def test_16c_persistence_failure_does_not_break_the_other_parameters(self):
        """Une erreur en base sur un parametre ne doit pas masquer les autres."""
        from django.db import DatabaseError

        from monitoring.alerte import analyser_mesure
        from monitoring.models import Alerte as MirrorAlerte

        measurement = self._measure(Debit_sang=80, PA=250)

        original_create = MirrorAlerte.objects.create
        calls = {"n": 0}

        def flaky_create(*args, **kwargs):
            calls["n"] += 1
            if kwargs.get("parameter") == "Debit_sang":
                raise DatabaseError("persistance indisponible")
            return original_create(*args, **kwargs)

        with patch.object(MirrorAlerte.objects, "create", side_effect=flaky_create):
            created = analyser_mesure(measurement)

        # Le parametre en echec est ignore, l'autre est bien cree.
        parameters = set(measurement.alertes.values_list("parameter", flat=True))
        self.assertIn("PA", parameters)
        self.assertNotIn("Debit_sang", parameters)

    def test_17_alert_lifecycle_is_persisted_with_its_audit_trail(self):
        from monitoring.alerte import analyser_mesure, change_alert_status

        measurement = self._measure(Debit_sang=80)
        created = analyser_mesure(measurement)
        alert = Alerte.objects.get(reading=measurement)

        change_alert_status(alert, "ack", user=self.nurse, note="vu au lit")
        alert.refresh_from_db()
        self.assertEqual(alert.status, "ACK")
        self.assertEqual(alert.status_changed_by_id, self.nurse.id)
        self.assertEqual(alert.status_note, "vu au lit")
        self.assertIsNotNone(alert.acknowledged_at)

        change_alert_status(alert, "start", user=self.nurse)
        alert.refresh_from_db()
        self.assertEqual(alert.status, "IN_PROGRESS")

        change_alert_status(alert, "resolve", user=self.nurse, note="regle")
        alert.refresh_from_db()
        self.assertEqual(alert.status, "RESOLVED")
        self.assertEqual(alert.resolved_by_id, self.nurse.id)
        self.assertIsNotNone(alert.resolved_at)

        # L'alerte mere de la seance suit le meme etat.
        source = SeanceAlert.objects.get(id=alert.source_alert_id)
        self.assertEqual(source.status, "RESOLVED")
        self.assertEqual(created[0].id, source.id)


class ApiConsistencyTests(PipelineTestCase):
    """Scenarios 15 et 16 : coherence API et controle d'acces."""

    def setUp(self):
        super().setUp()
        self.client = Client()

    def test_18_monitoring_live_agrees_with_the_persisted_measurement(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(Debit_sang=80, PA=120)
        analyser_mesure(measurement)
        self._login(self.nurse)

        payload = self.client.get("/api/monitoring/live/").json()

        session = next(
            s for s in payload["sessions"] if s["seance_id"] == str(self.seance.id)
        )
        self.assertEqual(session["metrics"]["PA"], 120)
        self.assertTrue(session["has_valid_measurement"])
        self.assertEqual(session["validation_status"], "VALIDATED")
        self.assertEqual(session["extraction_status"], "OK")
        self.assertEqual(payload["kpis"]["critical_alerts"], 1)

    def test_19_monitoring_live_reports_an_extraction_failure_as_unknown(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(
            status_validation="INVALID", extraction_status="FAILED"
        )
        analyser_mesure(measurement)
        self._login(self.nurse)

        payload = self.client.get("/api/monitoring/live/").json()
        session = next(
            s for s in payload["sessions"] if s["seance_id"] == str(self.seance.id)
        )
        self.assertFalse(session["has_valid_measurement"])
        self.assertEqual(session["validation_status"], "INVALID")
        self.assertEqual(session["extraction_status"], "FAILED")
        self.assertEqual(session["status"], "unknown")

    def test_20_alerts_api_reports_the_audit_trail(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(Debit_sang=80)
        analyser_mesure(measurement)
        self._login(self.nurse)

        payload = self.client.get("/api/alerts/").json()
        entry = next(
            a for a in payload["data"] if a.get("parameter") == "Debit_sang"
        )
        self.assertIn("status_changed_at", entry)
        self.assertIn("escalation_level", entry)
        self.assertEqual(entry["status"], "NEW")

    def test_21_endpoints_require_authentication(self):
        for path in (
            "/api/monitoring/live/",
            "/api/real-monitoring/",
            "/api/alerts/",
            "/api/supervisor/health/",
            "/api/system-alerts/",
            f"/api/sessions/{self.seance.id}/trends/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)

    def test_22_technician_is_refused_clinical_data(self):
        self._login(self.tech)
        for path in ("/api/patients/", "/api/alerts/", "/api/monitoring/live/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    def test_23_technician_can_read_the_technical_health(self):
        self._login(self.tech)
        self.assertEqual(self.client.get("/api/supervisor/health/").status_code, 200)

    def test_24_alert_lifecycle_is_refused_for_an_unknown_role(self):
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(Debit_sang=80)
        analyser_mesure(measurement)
        alert = Alerte.objects.get(reading=measurement)

        self._login(self.tech)
        res = self.client.post(f"/api/alerts/{alert.id}/ack/")
        self.assertEqual(res.status_code, 403)
        alert.refresh_from_db()
        self.assertEqual(alert.status, "NEW")

    def test_25_assistant_is_refused_to_a_clinician(self):
        self._login(self.nurse)
        res = self.client.post(
            "/api/agent/superadmin/",
            data=json.dumps({"question": "Etat du systeme ?"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 403)

    def test_26_assistant_answers_the_administrator_with_real_data(self):
        self._login(self.admin)
        res = self.client.post(
            "/api/agent/superadmin/",
            data=json.dumps({"question": "Combien y a-t-il d'alertes actives ?"}),
            content_type="application/json",
        )
        body = res.json()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(body["tool"], "alerts_summary")
        self.assertIn("Alertes actives", body["reponse"])
        self.assertTrue(body["_meta"]["read_only"])
        self.assertTrue(body["_meta"]["deterministic"])


class TrendsIntegrationTests(PipelineTestCase):
    """Scenarios 11 a 15 : tendances sur donnees reelles de la base de test."""

    def _series(self, values, field="PA"):
        now = timezone.now()
        for index, value in enumerate(values):
            reading = LiveMeasurement.objects.create(
                seance=self.seance,
                status_validation="VALIDATED",
                field_status={},
                **{field: value},
            )
            LiveMeasurement.objects.filter(id=reading.id).update(
                timestamp=now - timedelta(minutes=len(values) - index)
            )

    def test_27_trend_uses_only_validated_measurements(self):
        from monitoring.trends import analyse_seance

        self._series([100, 120, 140])
        reading = LiveMeasurement.objects.create(
            seance=self.seance, PA=9999, status_validation="INVALID"
        )
        LiveMeasurement.objects.filter(id=reading.id).update(
            timestamp=timezone.now() - timedelta(minutes=1)
        )

        analysis = analyse_seance(self.seance, window_minutes=180)
        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["status"], "OK")
        self.assertEqual(pa["last_value"], 140.0)
        self.assertEqual(pa["sample_count"], 3)

    def test_28_trend_endpoint_persists_the_analysis(self):
        self._series([100, 120, 140])
        self._login(self.nurse)

        res = self.client.get(f"/api/sessions/{self.seance.id}/trends/?save=1")
        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertEqual(data["status"], "OK")
        self.assertTrue(data["stored"])

        from monitoring.models import TrendAnalysis

        stored = TrendAnalysis.objects.filter(seance=self.seance, status="OK")
        self.assertTrue(stored.exists())
        self.assertEqual(stored.first().algorithm_version, "trend-1")
        self.assertIsNotNone(stored.first().window_start)


class TrendAnalysisTests(PipelineTestCase):
    """Scenario 9 : tendances sur historique insuffisant, irregulier ou perime."""

    def _sample_series(self, values, minutes_spacing=10, field="PA", status="VALIDATED"):
        now = timezone.now()
        for index, value in enumerate(values):
            reading = LiveMeasurement.objects.create(
                seance=self.seance,
                status_validation=status,
                field_status={},
                **{field: value},
            )
            LiveMeasurement.objects.filter(id=reading.id).update(
                timestamp=now - timedelta(minutes=minutes_spacing * (len(values) - index))
            )

    def test_insufficient_history_is_not_turned_into_a_trend(self):
        from monitoring.trends import analyse_seance

        self._sample_series([120, 125])

        analysis = analyse_seance(self.seance, window_minutes=180)
        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["status"], "INSUFFICIENT_DATA")
        self.assertIsNone(pa["direction"])
        self.assertIsNone(pa["rate_per_hour"])

    def test_no_measurement_at_all_is_insufficient_data(self):
        from monitoring.trends import analyse_seance

        analysis = analyse_seance(self.seance, window_minutes=180)
        self.assertEqual(analysis["status"], "INSUFFICIENT_DATA")
        self.assertTrue(
            all(p["status"] == "INSUFFICIENT_DATA" for p in analysis["parameters"])
        )

    def test_irregular_timestamps_still_produce_a_defensible_slope(self):
        from monitoring.trends import compute_parameter_trend

        base = timezone.now()
        samples = [
            (base - timedelta(minutes=90), 100.0),
            (base - timedelta(minutes=50), 118.0),
            (base - timedelta(minutes=7), 140.0),
        ]

        result = compute_parameter_trend(samples, "Pression artérielle", "mmHg")
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["direction"], "rising")
        self.assertGreater(result["rate_per_hour"], 0)

    def test_identical_timestamps_do_not_produce_a_fabricated_slope(self):
        from monitoring.trends import compute_parameter_trend

        same = timezone.now()
        samples = [(same, 100.0), (same, 110.0), (same, 120.0)]

        result = compute_parameter_trend(samples, "Pression artérielle", "mmHg")
        self.assertNotEqual(result["status"], "OK")
        self.assertIsNone(result["direction"])

    def test_non_finite_and_boolean_samples_are_excluded(self):
        from monitoring.trends import compute_parameter_trend

        base = timezone.now()
        samples = [
            (base - timedelta(minutes=20), 100.0),
            (base - timedelta(minutes=15), float("nan")),
            (base - timedelta(minutes=10), float("inf")),
            (base - timedelta(minutes=5), True),
            (base, 130.0),
        ]

        result = compute_parameter_trend(samples, "Pression artérielle", "mmHg")
        self.assertEqual(result["sample_count"], 2)
        self.assertNotEqual(result["status"], "OK")

    def test_stale_measurements_are_excluded_from_the_window(self):
        from monitoring.trends import analyse_seance

        # Trois mesures anciennes (hors fenetre) ne doivent pas apparaitre.
        now = timezone.now()
        for value in (100, 110, 120):
            reading = LiveMeasurement.objects.create(
                seance=self.seance, PA=value, status_validation="VALIDATED", field_status={}
            )
            LiveMeasurement.objects.filter(id=reading.id).update(
                timestamp=now - timedelta(hours=10)
            )

        analysis = analyse_seance(self.seance, window_minutes=180)
        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["sample_count"], 0)
        self.assertEqual(pa["status"], "INSUFFICIENT_DATA")

    def test_repeated_persist_is_additive_and_does_not_mutate_history(self):
        """Chaque execution enregistre un nouvel instantane : aucune
        ecriture ne modifie ni ne supprime un resultat anterieur."""
        from monitoring.models import TrendAnalysis
        from monitoring.trends import analyse_seance, persist_analysis

        self._sample_series([100, 120, 140])

        analysis = analyse_seance(self.seance, window_minutes=180)
        first = persist_analysis(self.seance, analysis)
        second = persist_analysis(self.seance, analysis)

        self.assertTrue(first and second)
        stored = TrendAnalysis.objects.filter(seance=self.seance, parameter="PA", status="OK")
        self.assertEqual(stored.count(), 2)
        # Les deux instantanes decrivent la meme observation.
        results = {row.result["last_value"] for row in stored}
        self.assertEqual(results, {140.0})

    def test_analysis_is_labelled_descriptive_not_predictive(self):
        from monitoring.trends import analyse_seance

        self._sample_series([100, 120, 140])
        analysis = analyse_seance(self.seance, window_minutes=180)
        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertIn("pas d'une prévision", pa["explanation"])
        self.assertIn("observation", analysis["summary"].lower())

    def test_management_command_supports_scheduling(self):
        from io import StringIO

        from django.core.management import call_command

        self._sample_series([100, 120, 140])
        out = StringIO()

        call_command("analyse_tendance", str(self.seance.id), "--enregistrer", stdout=out)

        from monitoring.models import TrendAnalysis

        self.assertTrue(
            TrendAnalysis.objects.filter(seance=self.seance, status="OK").exists()
        )


@override_settings(EDGE_API_KEY="qa-edge-key")
class HttpPushTests(PipelineTestCase):
    """Le point d'entree HTTP de l'edge applique les memes regles que le MQTT."""

    def setUp(self):
        super().setUp()
        self.client = Client()

    def _push(self, payload):
        return self.client.post(
            "/api/push/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_EDGE_API_KEY="qa-edge-key",
        )

    def test_29_push_requires_the_edge_key(self):
        res = self.client.post(
            "/api/push/",
            data=json.dumps({"machine_id": "QA-M1", "Qb": 250}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 401)

    def test_30_push_stores_the_measurement_with_its_provenance(self):
        res = self._push(
            {"machine_id": "QA-M1", "message_id": "qa-push-1", "Qb": 250, "PA": 120}
        )
        self.assertEqual(res.status_code, 200)

        measurement = LiveMeasurement.objects.get(message_id="qa-push-1")
        self.assertEqual(measurement.Debit_sang, 250.0)
        self.assertEqual(measurement.source, "HTTP_PUSH")
        # Deux champs sur sept : l'extraction est partielle, pas complete.
        self.assertEqual(measurement.extraction_status, "PARTIAL")
        self.assertEqual(measurement.status_validation, "PARTIEL")

    def test_31_push_ignores_a_duplicate(self):
        payload = {"machine_id": "QA-M1", "message_id": "qa-push-2", "Qb": 250}
        self._push(payload)
        res = self._push(payload)

        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json().get("duplicate"))
        self.assertEqual(LiveMeasurement.objects.filter(message_id="qa-push-2").count(), 1)

    def test_32_push_refuses_a_measure_without_active_session(self):
        self.seance.status = "terminée"
        self.seance.save(update_fields=["status"])

        res = self._push({"machine_id": "QA-M1", "Qb": 250})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(LiveMeasurement.objects.count(), 0)

    def test_33_push_rejects_a_non_object_payload(self):
        res = self.client.post(
            "/api/push/",
            data="[1,2,3]",
            content_type="application/json",
            HTTP_X_EDGE_API_KEY="qa-edge-key",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(LiveMeasurement.objects.count(), 0)


class AgentEnrichmentHookTests(PipelineTestCase):
    """Branchement facultatif des six agents dans le listener MQTT.

    Par defaut, l'ingestion reste strictement deterministe. Active, elle
    enrichit les alertes sans jamais pouvoir faire echouer l'ingestion.
    """

    def _critical_payload(self, message_id):
        return {
            "machine_id": "QA-M1",
            "message_id": message_id,
            "Qb": 250,
            "PA": 250,
            "PV": 120,
            "PTM": 100,
            "UF_volume": 1500,
            "UF_rate": 500,
            "Heparin": 1000,
        }

    def test_34_enrichment_disabled_by_default(self):
        self.assertFalse(mqtt_listener.AGENT_ENRICHMENT_ENABLED)
        with patch(
            "monitoring.agents.orchestration.run_alert_workflow"
        ) as workflow:
            self.assertTrue(
                mqtt_listener.save_telemetry_measurement(
                    self._critical_payload("qa-agent-1")
                )
            )
        workflow.assert_not_called()
        self.assertEqual(SeanceAlert.objects.filter(seance=self.seance).count(), 1)

    def test_35_enrichment_runs_agents_and_still_persists_alert(self):
        with patch.object(mqtt_listener, "AGENT_ENRICHMENT_ENABLED", True), patch.object(
            mqtt_listener, "AGENT_ENRICHMENT_USE_AI", False
        ):
            self.assertTrue(
                mqtt_listener.save_telemetry_measurement(
                    self._critical_payload("qa-agent-2")
                )
            )

        self.assertEqual(SeanceAlert.objects.filter(seance=self.seance).count(), 1)
        self.assertTrue(
            PipelineEvent.objects.filter(
                component="agent.alert_supervisor"
            ).exists()
        )

    def test_36_enrichment_failure_never_blocks_ingestion(self):
        with patch.object(mqtt_listener, "AGENT_ENRICHMENT_ENABLED", True), patch(
            "monitoring.agents.orchestration.run_alert_workflow",
            side_effect=RuntimeError("agents down"),
        ):
            self.assertTrue(
                mqtt_listener.save_telemetry_measurement(
                    self._critical_payload("qa-agent-3")
                )
            )

        # Le repli deterministe a bien cree l'alerte malgre la panne agents.
        self.assertEqual(SeanceAlert.objects.filter(seance=self.seance).count(), 1)

    def test_37_enrichment_keeps_message_id_deduplication(self):
        payload = self._critical_payload("qa-agent-4")
        with patch.object(mqtt_listener, "AGENT_ENRICHMENT_ENABLED", True), patch.object(
            mqtt_listener, "AGENT_ENRICHMENT_USE_AI", False
        ):
            self.assertTrue(mqtt_listener.save_telemetry_measurement(payload))
            self.assertFalse(mqtt_listener.save_telemetry_measurement(payload))
        self.assertEqual(
            LiveMeasurement.objects.filter(message_id="qa-agent-4").count(), 1
        )
