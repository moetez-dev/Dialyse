"""Tests de la démonstration guidée.

Les tests MQTT sont unitaires : la publication est remplacée par un espion.
Le parcours réel (broker → listener → OCR → validation → alertes) est couvert
par ``scripts/qa_demo_flow.py`` sur la pile vivante.
"""

import json
from datetime import date
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.utils import timezone

from accounts.models import Role, User
from machines.models import Machine
from monitoring.models import Alerte, LiveMeasurement, PipelineEvent
from patients.models import Patient
from seances.models import Seance

DEMO_MACHINE_ID = "DEMO-01"


class DemoViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.roles = {
            name: Role.objects.create(name=name)
            for name in ("Admin", "Docteur", "Infirmier", "Technicien")
        }
        self.users = {
            name: User.objects.create(
                username=f"demo_{name.lower()}",
                password="password123",
                role=role,
                email=f"demo_{name.lower()}@test.com",
                first_login=False,
            )
            for name, role in self.roles.items()
        }
        self.clinical_patient = Patient.objects.create(
            first_name="Clinique",
            last_name="Réel",
            date_of_birth=date(1970, 1, 1),
            age=56,
            groupe_sanguin="A+",
            type_de_dialyse="Hémodialyse",
            adresse="Dossier clinique existant",
        )
        self.clinical_machine = Machine.objects.create(
            machine_id="CLIN-01", status="Prete"
        )
        self.clinical_session = Seance.objects.create(
            patient=self.clinical_patient,
            machine=self.clinical_machine,
            session_date=date.today(),
            status="en cours",
            duration=4,
            start_hour="08:00",
            debit=60,
        )

    def _login(self, role="Infirmier"):
        session = self.client.session
        session["app_user_id"] = self.users[role].id
        session.save()

    def _setup_demo(self):
        self._login()
        response = self.client.post("/api/demo/environment/")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["data"]["ready"])
        return body["data"]

    def test_anonymous_access_is_rejected_everywhere(self):
        for path in (
            "/api/demo/environment/",
            "/api/demo/overview/",
            "/api/demo/history/",
            "/api/demo/image/synthetic/",
            "/api/demo/runs/demo-telemetry-normal-abc123/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
        for path in ("/api/demo/telemetry/", "/api/demo/image/"):
            with self.subTest(path=path):
                response = self.client.post(
                    path, data=json.dumps({}), content_type="application/json"
                )
                self.assertEqual(response.status_code, 401)

    def test_technician_is_forbidden(self):
        self._login("Technicien")
        self.assertEqual(self.client.get("/api/demo/overview/").status_code, 403)
        self.assertEqual(self.client.post("/api/demo/environment/").status_code, 403)
        response = self.client.post(
            "/api/demo/telemetry/",
            data=json.dumps({"scenario": "normal"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/api/demo/image/")
        self.assertEqual(response.status_code, 403)

    def test_environment_is_idempotent_and_isolated(self):
        first = self._setup_demo()
        second = self.client.post("/api/demo/environment/").json()["data"]

        self.assertEqual(first["session_id"], second["session_id"])
        self.assertEqual(Machine.objects.filter(machine_id=DEMO_MACHINE_ID).count(), 1)
        self.assertEqual(
            Patient.objects.filter(last_name="DÉMONSTRATION").count(), 1
        )
        demo_sessions = Seance.objects.filter(
            machine__machine_id=DEMO_MACHINE_ID, status="en cours"
        )
        self.assertEqual(demo_sessions.count(), 1)
        self.assertIn("démonstration", demo_sessions.first().notes.casefold())

        # La séance clinique et son patient n'ont pas été modifiés.
        self.clinical_session.refresh_from_db()
        self.assertEqual(self.clinical_session.status, "en cours")
        self.assertEqual(self.clinical_session.patient.last_name, "Réel")
        self.assertEqual(
            LiveMeasurement.objects.filter(seance=self.clinical_session).count(), 0
        )

    def test_overview_marks_demo_and_exposes_only_demo_history(self):
        self._setup_demo()
        demo_session = Seance.objects.get(
            machine__machine_id=DEMO_MACHINE_ID, status="en cours"
        )
        clinical_measurement = LiveMeasurement.objects.create(
            seance=self.clinical_session, PA=120, Debit_sang=250
        )
        demo_measurement = LiveMeasurement.objects.create(
            seance=demo_session,
            PA=130,
            Debit_sang=260,
            source="DEMO_TELEMETRY_NORMAL",
            message_id="demo-telemetry-normal-test1",
        )

        response = self.client.get("/api/demo/overview/")
        self.assertEqual(response.status_code, 200)
        body = response.json()["data"]
        self.assertTrue(body["environment"]["ready"])
        self.assertTrue(body["environment"]["is_demo"])
        self.assertEqual(body["session"]["machine_id"], DEMO_MACHINE_ID)
        ids = {item["id"] for item in body["measurements"]}
        self.assertIn(str(demo_measurement.id), ids)
        self.assertNotIn(str(clinical_measurement.id), ids)
        self.assertTrue(all(item["is_demo"] for item in body["measurements"]))
        self.assertEqual(body["latest_measurement"]["metrics"]["PA"], 130)
        self.assertIn("demo_series", body["dashboard"])

    def test_telemetry_rejects_arbitrary_values_and_topics(self):
        self._setup_demo()
        with patch("api.demo_views._publish_mqtt") as publish:
            for payload in (
                {"scenario": "inconnu"},
                {"scenario": "normal", "machine_id": "CLIN-01"},
                {"scenario": "normal", "pa": 1},
                {"scenario": "normal", "topic": "dialysis/machine/CLIN-01"},
            ):
                with self.subTest(payload=payload):
                    response = self.client.post(
                        "/api/demo/telemetry/",
                        data=json.dumps(payload),
                        content_type="application/json",
                    )
                    self.assertEqual(response.status_code, 400, response.content)
            publish.assert_not_called()

    @patch("api.demo_views._publish_mqtt", return_value=("mqtt", 1883))
    def test_normal_telemetry_publishes_fixed_server_payload(self, publish):
        self._setup_demo()
        response = self.client.post(
            "/api/demo/telemetry/",
            data=json.dumps({"scenario": "normal"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202, response.content)
        body = response.json()["data"]
        self.assertTrue(body["run_id"].startswith("demo-telemetry-normal-"))
        self.assertEqual(body["topic"], "dialysis/machine/DEMO-01")

        publish.assert_called_once()
        topic, raw_payload = publish.call_args.args
        self.assertEqual(topic, "dialysis/machine/DEMO-01")
        payload = json.loads(raw_payload)
        self.assertEqual(payload["message_id"], body["run_id"])
        self.assertEqual(payload["machine_id"], DEMO_MACHINE_ID)
        self.assertEqual(payload["pa"], 120.0)
        self.assertEqual(payload["_source"], "DEMO_TELEMETRY_NORMAL")

    @patch("api.demo_views._publish_mqtt", return_value=("mqtt", 1883))
    def test_critical_telemetry_uses_fixed_payload_and_run_tracking(self, _publish):
        self._setup_demo()
        response = self.client.post(
            "/api/demo/telemetry/",
            data=json.dumps({"scenario": "critical"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        run_id = response.json()["data"]["run_id"]

        # Rien n'a encore été écrit : le run est en attente, pas inventé.
        run = self.client.get(f"/api/demo/runs/{run_id}/").json()["data"]
        self.assertIn(run["status"], {"pending", "processing"})
        self.assertIsNone(run["measurement"])

        demo_session = Seance.objects.get(
            machine__machine_id=DEMO_MACHINE_ID, status="en cours"
        )
        measurement = LiveMeasurement.objects.create(
            seance=demo_session,
            PA=240,
            Debit_sang=300,
            source="DEMO_TELEMETRY_CRITICAL",
            status_validation="VALIDATED",
            extraction_status="OK",
            message_id=run_id,
        )
        Alerte.objects.create(
            reading=measurement,
            niveau="RED",
            message="PA critique",
            parameter="PA",
            measured_value=240,
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
            status="NEW",
            origin="THRESHOLD",
        )
        run = self.client.get(f"/api/demo/runs/{run_id}/").json()["data"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["measurement"]["metrics"]["PA"], 240)
        self.assertEqual(run["alerts"][0]["severity"], "critical")
        self.assertEqual(run["alerts"][0]["reference"], "> 200 mmHg")

    @patch("api.demo_views._publish_mqtt", return_value=("mqtt", 1883))
    def test_run_stays_processing_until_alert_evaluation_is_recorded(self, _publish):
        """Une mesure visible avant la décision ne doit pas être « completed ».

        Le listener écrit la mesure puis évalue les seuils. Entre les deux, le
        run ne doit pas annoncer des alertes vides comme définitives.
        """
        self._setup_demo()
        response = self.client.post(
            "/api/demo/telemetry/",
            data=json.dumps({"scenario": "critical"}),
            content_type="application/json",
        )
        run_id = response.json()["data"]["run_id"]
        demo_session = Seance.objects.get(
            machine__machine_id=DEMO_MACHINE_ID, status="en cours"
        )
        measurement = LiveMeasurement.objects.create(
            seance=demo_session,
            PA=240,
            source="DEMO_TELEMETRY_CRITICAL",
            status_validation="VALIDATED",
            extraction_status="OK",
            message_id=run_id,
        )

        run = self.client.get(f"/api/demo/runs/{run_id}/").json()["data"]
        self.assertEqual(run["status"], "processing")
        self.assertEqual(run["alerts"], [])

        PipelineEvent.objects.create(
            event_type="DECISION",
            component="monitoring.alerte",
            severity="INFO",
            message="0 alerte(s) creee(s)",
            details={"alerts": 0, "message_id": run_id},
        )
        run = self.client.get(f"/api/demo/runs/{run_id}/").json()["data"]
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["measurement"]["id"], str(measurement.id))

    def test_image_upload_rejects_non_image(self):
        self._setup_demo()
        upload = SimpleUploadedFile(
            "notes.txt", b"pas une image", content_type="text/plain"
        )
        with patch("api.demo_views._publish_mqtt") as publish:
            response = self.client.post("/api/demo/image/", {"image": upload})
            self.assertEqual(response.status_code, 400)
            publish.assert_not_called()

    @patch("api.demo_views._publish_mqtt", return_value=("mqtt", 1883))
    def test_synthetic_image_is_published_as_base64_with_message_id(self, publish):
        self._setup_demo()
        response = self.client.post(
            "/api/demo/image/",
            data=json.dumps({"source": "synthetic", "filename": "synth_05.jpg"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202, response.content)
        body = response.json()["data"]
        topic, raw_payload = publish.call_args.args
        self.assertEqual(topic, "dialysis/machine/DEMO-01")
        payload = json.loads(raw_payload)
        self.assertEqual(payload["message_id"], body["run_id"])
        self.assertEqual(payload["machine_id"], DEMO_MACHINE_ID)
        self.assertTrue(payload["image_b64"])
        self.assertEqual(payload["_source"], "DEMO_IMAGE_SYNTHETIC")

    def test_synthetic_image_preview_requires_auth_and_is_served(self):
        self._login()
        response = self.client.get("/api/demo/image/synthetic/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertGreater(len(b"".join(response.streaming_content)), 1000)

    def test_history_returns_structured_counts(self):
        self._setup_demo()
        response = self.client.get("/api/demo/history/?limit=10")
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertEqual(data["machine_id"], DEMO_MACHINE_ID)
        self.assertIn("measurements", data)
        self.assertIn("alerts", data)
        self.assertIn("events", data)
        self.assertEqual(data["counts"]["measurements"], len(data["measurements"]))

    def test_invalid_run_id_is_rejected(self):
        self._login()
        response = self.client.get("/api/demo/runs/not-a-demo-run/")
        self.assertEqual(response.status_code, 404)

    def test_malformed_json_is_rejected_without_server_error(self):
        self._login()
        response = self.client.post(
            "/api/demo/telemetry/", data="{", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
