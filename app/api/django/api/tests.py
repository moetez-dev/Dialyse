import json
from datetime import date
from unittest.mock import patch
from django.conf import settings
from django.test import TestCase, Client
from django.test.utils import override_settings
from django.utils import timezone
from datetime import timedelta
from django.urls import reverse
from accounts.models import User, Role
from patients.models import Patient
from machines.models import Machine, RaspiDevice
from seances.models import Seance, Alert as SeanceAlert
from monitoring.models import LiveMeasurement, Alerte, TrendAnalysis


class Phase1ApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_role = Role.objects.create(name="Admin")
        self.doctor_role = Role.objects.create(name="Docteur")
        self.nurse_role = Role.objects.create(name="Infirmier")
        self.tech_role = Role.objects.create(name="Technicien")
        self.admin_user = User.objects.create(
            username="admin_test",
            password="password123",
            role=self.admin_role,
            email="admin@test.com",
        )
        self.doctor_user = User.objects.create(
            username="doc_test",
            password="password123",
            role=self.doctor_role,
            email="doc@test.com",
        )
        self.nurse_user = User.objects.create(
            username="nurse_test",
            password="password123",
            role=self.nurse_role,
            email="nurse@test.com",
        )
        self.tech_user = User.objects.create(
            username="tech_test",
            password="password123",
            role=self.tech_role,
            email="tech@test.com",
        )
        self.patient = Patient.objects.create(
            first_name="Ahmed",
            last_name="Ben Salah",
            date_of_birth=date(1980, 5, 20),
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hémodialyse",
        )
        self.machine = Machine.objects.create(
            machine_id="M100",
            model="Model-X",
            manufacturer="DialysisCorp",
            status="Prete",
        )
        self.raspi = RaspiDevice.objects.create(
            raspi_id="RASPI-TEST",
            machine=self.machine,
            is_active=True,
        )
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            session_date=date.today(),
            start_hour="08:00",
            duration=4,
            status="planifiée",
            debit=60,
        )
        self.edge_headers = {"HTTP_X_EDGE_API_KEY": settings.EDGE_API_KEY}

    def _login(self, user):
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()

    def test_mobile_login_success(self):
        res = self.client.post(
            "/api/login/",
            data=json.dumps({"username": "doc_test", "password": "password123"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("success"))
        self.assertEqual(data["user"]["username"], "doc_test")
        self.assertTrue(data.get("sessionid"))

    def test_monitoring_live_via_session_header(self):
        """Flutter Web sends X-Session-Id when Cookie cannot be set."""
        login = self.client.post(
            "/api/login/",
            data=json.dumps({"username": "doc_test", "password": "password123"}),
            content_type="application/json",
        )
        session_id = login.json()["sessionid"]
        bare = Client()
        res = bare.get(
            "/api/monitoring/live/",
            HTTP_X_SESSION_ID=session_id,
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["success"])
        # /api/monitoring/ expose l'historique de connexion de tout le
        # personnel (identifiants, e-mails) : réservé à l'administrateur, comme
        # la page /monitoring/ correspondante. Un docteur doit être refusé.
        res2 = bare.get(
            "/api/monitoring/?sort=-login_at",
            HTTP_X_SESSION_ID=session_id,
        )
        self.assertEqual(res2.status_code, 403)

        admin_login = Client().post(
            "/api/login/",
            data=json.dumps({"username": "admin_test", "password": "password123"}),
            content_type="application/json",
        )
        admin_session = admin_login.json()["sessionid"]
        res3 = Client().get(
            "/api/monitoring/?sort=-login_at",
            HTTP_X_SESSION_ID=admin_session,
        )
        self.assertEqual(res3.status_code, 200)

    def test_mobile_login_fail(self):
        res = self.client.post(
            "/api/login/",
            data=json.dumps({"username": "doc_test", "password": "wrongpassword"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 401)
        data = res.json()
        self.assertFalse(data.get("success"))

    def test_mobile_logout(self):
        self._login(self.doctor_user)
        res = self.client.post("/api/logout/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json().get("success"))
        self.assertNotIn("app_user_id", self.client.session)

    def test_patients_api_unauthorized(self):
        res = self.client.get("/api/patients/")
        self.assertEqual(res.status_code, 401)

    def test_patients_api(self):
        self._login(self.doctor_user)
        res = self.client.get("/api/patients/")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("success"))
        self.assertEqual(len(data["data"]), 1)
        self.assertEqual(data["data"][0]["first_name"], "Ahmed")

    def test_patients_api_search(self):
        self._login(self.doctor_user)
        res = self.client.get("/api/patients/?search=Ahmed")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["data"]), 1)

    def test_patient_detail_api(self):
        self._login(self.doctor_user)
        res = self.client.get(f"/api/patients/{self.patient.id}/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["data"]["last_name"], "Ben Salah")

    def test_machines_api(self):
        self._login(self.nurse_user)
        res = self.client.get("/api/machines/")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["data"][0]["machine_id"], "M100")
        self.assertIn("kpis", body)
        self.assertIn("locations", body)

    def test_machines_api_forbidden_for_doctor(self):
        self._login(self.doctor_user)
        res = self.client.get("/api/machines/")
        self.assertEqual(res.status_code, 403)

    def test_machine_detail_api(self):
        self._login(self.doctor_user)
        res = self.client.get(f"/api/machines/{self.machine.id}/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("raspi", res.json()["data"])

    def test_sessions_list_api(self):
        self._login(self.doctor_user)
        res = self.client.get("/api/sessions/")
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(len(res.json()["data"]), 1)

    def test_session_create_api_doctor(self):
        self._login(self.doctor_user)
        payload = {
            "patient_id": self.patient.id,
            "machine_id": self.machine.id,
            "session_date": "2026-09-01",
            "start_hour": "10:00",
            "duration": 4,
            "debit": 60,
        }
        res = self.client.post("/api/sessions/", data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 201)

    def test_session_start_end_cancel(self):
        self._login(self.doctor_user)
        res = self.client.post(
            f"/api/sessions/{self.seance.id}/start/",
            data=json.dumps({"poids": 70, "tension": "120/80", "debit": 60}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.seance.refresh_from_db()
        self.assertEqual(self.seance.status, "en cours")
        res = self.client.post(
            f"/api/sessions/{self.seance.id}/end/",
            data=json.dumps({"poids": 68, "tension": "110/70"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.seance.refresh_from_db()
        self.assertEqual(self.seance.status, "terminée")

    def test_session_detail_api(self):
        self._login(self.doctor_user)
        self.seance.status = "en cours"
        self.seance.save()
        LiveMeasurement.objects.create(seance=self.seance, PA=180, Debit_sang=300)
        res = self.client.get(f"/api/sessions/{self.seance.id}/")
        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertIn("readings", data)
        if data["readings"]:
            self.assertGreaterEqual(data["readings"][0]["time"], 0)

    def test_dashboard_api(self):
        self._login(self.doctor_user)
        res = self.client.get("/api/dashboard/")
        self.assertEqual(res.status_code, 200)
        kpis = res.json()["kpis"]
        self.assertIn("active_sessions", kpis)
        self.assertIn("available_machines", kpis)
        self.assertIn("total_machines", kpis)

    def test_monitoring_live_requires_session(self):
        res = self.client.get("/api/monitoring/live/")
        self.assertEqual(res.status_code, 401)
        self._login(self.doctor_user)
        res = self.client.get("/api/monitoring/live/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["success"])

    def test_monitoring_live_kpis_and_structured_alert_data(self):
        self._login(self.doctor_user)
        self.machine.location = "Salle A"
        self.machine.save(update_fields=["location"])
        self.seance.status = "en cours"
        self.seance.save(update_fields=["status"])
        reading = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=210,
            PTM=-65,
        )
        Alerte.objects.create(
            reading=reading,
            niveau="RED",
            message="Message legacy sans valeur exploitable",
            status="NEW",
            parameter="PA",
            measured_value=210,
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
        )
        Alerte.objects.create(
            reading=reading,
            niveau="YELLOW",
            message="Message legacy sans valeur exploitable",
            status="ACK",
            parameter="PTM",
            measured_value=-65,
            unit="mmHg",
            threshold=-50,
            threshold_type="normal_min",
        )
        # Le paramètre diffère de l'alerte NEW (PA) car la contrainte
        # `alerte_reading_parameter_uniq` interdit deux alertes miroir pour
        # le même couple (mesure, paramètre). Le rôle de cette ligne est
        # seulement de vérifier qu'une alerte RESOLVED est exclue du flux.
        resolved_alert = Alerte.objects.create(
            reading=reading,
            niveau="RED",
            message="Resolved alert",
            status="RESOLVED",
            parameter="PV",
            measured_value=48,
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
        )

        stable_patient = Patient.objects.create(
            first_name="Leila",
            last_name="Test",
            date_of_birth=date(1990, 1, 1),
            age=36,
            groupe_sanguin="A+",
            type_de_dialyse="Hémodialyse",
        )
        stable_machine = Machine.objects.create(
            machine_id="M101",
            model="Model-Y",
            manufacturer="DialysisCorp",
            status="Prete",
            location="Salle B",
        )
        stable_session = Seance.objects.create(
            patient=stable_patient,
            machine=stable_machine,
            session_date=date.today(),
            duration=4,
            status="en cours",
        )
        LiveMeasurement.objects.create(seance=stable_session, PA=120)

        no_data_patient = Patient.objects.create(
            first_name="Nour",
            last_name="Test",
            date_of_birth=date(1992, 2, 2),
            age=34,
            groupe_sanguin="B+",
            type_de_dialyse="Hémodialyse",
        )
        Seance.objects.create(
            patient=no_data_patient,
            session_date=date.today(),
            duration=4,
            status="en cours",
        )
        Machine.objects.create(
            machine_id="M102",
            model="Model-Z",
            manufacturer="DialysisCorp",
            status="Prete",
        )

        response = self.client.get("/api/monitoring/live/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()

        self.assertEqual(payload["kpis"], {
            "active_sessions": 3,
            "total_machines": 3,
            "available_machines": 1,
            "critical_alerts": 1,
            "warning_alerts": 1,
            "stable_patients": 1,
        })
        self.assertEqual(payload["active_alerts_count"], 2)
        self.assertEqual(payload["active_patients_count"], 3)
        self.assertEqual(
            {alert["status"] for alert in payload["alerts"]},
            {"NEW", "ACK"},
        )
        self.assertNotIn(str(resolved_alert.id), {alert["id"] for alert in payload["alerts"]})

        pa_alert = next(alert for alert in payload["alerts"] if alert["parameter"] == "PA")
        self.assertEqual(pa_alert["value"], 210)
        self.assertEqual(pa_alert["reference"], "> 200 mmHg (critique)")
        self.assertEqual(pa_alert["ai_guidance"]["status"], "ready")
        self.assertTrue(pa_alert["ai_guidance"]["urgent_escalation"])
        self.assertIn("non générée par IA", pa_alert["ai_guidance"]["source"])

        ptm_session = next(session for session in payload["sessions"] if session["seance_id"] == str(self.seance.id))
        self.assertEqual(ptm_session["metrics"]["PTM"], -65)
        no_data_session = next(session for session in payload["sessions"] if not session["has_measurement"])
        self.assertIsNone(no_data_session["metrics"]["PA"])
        self.assertEqual(no_data_session["status"], "unknown")

    def test_real_monitoring_requires_session(self):
        res = self.client.get("/api/real-monitoring/")
        self.assertEqual(res.status_code, 401)
        self._login(self.doctor_user)
        res = self.client.get("/api/real-monitoring/")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["success"])

    @override_settings(EDGE_API_KEY="test-edge-api-key")
    def test_seance_debit_api(self):
        self.edge_headers = {"HTTP_X_EDGE_API_KEY": "test-edge-api-key"}
        self.seance.status = "en cours"
        self.seance.debit = 30
        self.seance.save()
        res = self.client.get("/api/seance/debit/?machine_id=M100")
        self.assertEqual(res.status_code, 401)
        res = self.client.get(
            "/api/seance/debit/?machine_id=M100",
            **self.edge_headers,
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["debit"], 30)

    @override_settings(EDGE_API_KEY="test-edge-api-key")
    @patch("monitoring.alerte.dispatch_n8n_critical_risk")
    def test_push_measurement_pipeline(self, dispatch_critical_risk):
        self.edge_headers = {"HTTP_X_EDGE_API_KEY": "test-edge-api-key"}
        self.seance.status = "en cours"
        self.seance.save()
        payload = {
            "machine_id": "M100",
            "Qb": 80,
            "UF_rate": 500,
            "PA": 190,
            "PTM": 50,
            "PV": 100,
            "UF_volume": 1000,
            "Heparin": 5,
        }
        res = self.client.post(
            "/api/push/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 401)
        res = self.client.post(
            "/api/push/",
            data=json.dumps(payload),
            content_type="application/json",
            **self.edge_headers,
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get("success"))
        self.assertGreater(data.get("monitoring_alerts_created", 0), 0)
        self.assertGreater(data.get("seance_alerts_created", 0), 0)
        dispatch_critical_risk.assert_called_once()
        blood_flow_alert = Alerte.objects.get(
            reading__seance=self.seance,
            parameter="Debit_sang",
        )
        self.assertEqual(blood_flow_alert.measured_value, 80)
        self.assertEqual(blood_flow_alert.unit, "mL/min")
        self.assertEqual(blood_flow_alert.threshold, 100)
        self.assertEqual(blood_flow_alert.threshold_type, "critical_min")
        self.assertIsNotNone(blood_flow_alert.source_alert_id)

    def test_alerts_api_and_ack_resolve(self):
        self._login(self.doctor_user)
        self.seance.status = "en cours"
        self.seance.save()
        meas = LiveMeasurement.objects.create(seance=self.seance, PA=210)
        seance_alert = SeanceAlert.objects.create(
            seance=self.seance,
            alert_type="PA",
            message="PA très élevée",
            danger_level="HIGH",
            recommended_action="Réduire débit",
        )
        m_alert = Alerte.objects.create(
            reading=meas,
            source_alert=seance_alert,
            niveau="RED",
            message="PA trop élevée",
            status="NEW",
        )
        duplicate_alert = Alerte.objects.create(
            reading=meas,
            source_alert=seance_alert,
            niveau="RED",
            message="PA trop élevée",
            status="NEW",
        )
        res = self.client.get("/api/alerts/")
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(len(res.json()["data"]), 2)

        res_ack = self.client.post(f"/api/alerts/{m_alert.id}/ack/")
        self.assertEqual(res_ack.status_code, 200)
        m_alert.refresh_from_db()
        self.assertEqual(m_alert.status, "ACK")
        duplicate_alert.refresh_from_db()
        self.assertEqual(duplicate_alert.status, "ACK")
        seance_alert.refresh_from_db()
        self.assertEqual(seance_alert.status, "ACK")
        live_after_ack = self.client.get("/api/monitoring/live/").json()
        self.assertEqual(live_after_ack["active_alerts_count"], 1)
        self.assertEqual(live_after_ack["alerts"][0]["status"], "ACK")
        self.assertEqual(live_after_ack["kpis"]["critical_alerts"], 1)

        res_res = self.client.post(f"/api/alerts/{m_alert.id}/resolve/")
        self.assertEqual(res_res.status_code, 200)
        m_alert.refresh_from_db()
        self.assertEqual(m_alert.status, "RESOLVED")
        duplicate_alert.refresh_from_db()
        self.assertEqual(duplicate_alert.status, "RESOLVED")
        seance_alert.refresh_from_db()
        self.assertEqual(seance_alert.status, "RESOLVED")
        live_after_resolve = self.client.get("/api/monitoring/live/").json()
        self.assertEqual(live_after_resolve["alerts"], [])
        self.assertEqual(live_after_resolve["kpis"]["critical_alerts"], 0)
        self.assertEqual(self.client.post(f"/api/alerts/{seance_alert.id}/ack/").status_code, 409)


    def test_measurement_alert_exposes_deterministic_ai_guidance(self):
        """GET /api/alerts/ attache la guidance déterministe (`ai_guidance`) à
        chaque alerte de mesure, sans appel IA : le mobile affiche donc la même
        explication que le tableau de bord Web."""
        self._login(self.doctor_user)
        self.seance.status = "en cours"
        self.seance.save()
        meas = LiveMeasurement.objects.create(seance=self.seance, PA=55)
        Alerte.objects.create(
            reading=meas,
            niveau="RED",
            message="PA trop basse",
            parameter="PA",
            measured_value=55.0,
            unit="mmHg",
            threshold=70.0,
            threshold_type="critical_min",
            status="NEW",
        )

        res = self.client.get("/api/alerts/")
        self.assertEqual(res.status_code, 200)
        payloads = res.json()["data"]
        monitoring = [p for p in payloads if p["source"] == "monitoring.Alerte"]
        self.assertTrue(monitoring, "l'alerte de mesure doit être renvoyée")
        guidance = monitoring[0].get("ai_guidance")
        self.assertIsInstance(guidance, dict)
        self.assertEqual(guidance["status"], "ready")
        self.assertTrue(guidance["urgent_escalation"])
        self.assertTrue(guidance["recommendations"])
        self.assertIn("55", guidance["cause"])
        self.assertIn("non générée par IA", guidance["source"])

    def test_measurement_alert_guidance_is_unavailable_without_structured_data(self):
        """Sans valeurs structurées cohérentes, la guidance reste
        `unavailable` — aucune explication inventée n'est produite."""
        self._login(self.doctor_user)
        self.seance.status = "en cours"
        self.seance.save()
        meas = LiveMeasurement.objects.create(seance=self.seance, PV=90)
        Alerte.objects.create(
            reading=meas,
            niveau="RED",
            message="Alerte sans valeurs",
            parameter=None,
            status="NEW",
        )

        res = self.client.get("/api/alerts/")
        self.assertEqual(res.status_code, 200)
        monitoring = [
            p for p in res.json()["data"] if p["source"] == "monitoring.Alerte"
        ]
        guidance = monitoring[0].get("ai_guidance")
        self.assertEqual(guidance["status"], "unavailable")
        self.assertEqual(guidance["recommendations"], [])


    def test_patient_create_api(self):
        self._login(self.doctor_user)
        payload = {
            "first_name": "Sami",
            "last_name": "Trabelsi",
            "date_of_birth": "1990-01-15",
            "telephone": "20111222",
            "adresse": "Sfax",
            "contact_urgence": "20999888",
            "antecedents_medicaux": "HTA",
            "groupe_sanguin": "A+",
            "type_de_dialyse": "Hémodialyse",
        }
        res = self.client.post(
            "/api/patients/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["data"]["first_name"], "Sami")
        self.assertEqual(data["data"]["age"], date.today().year - 1990 - (
            (date.today().month, date.today().day) < (1, 15)
        ))
        self.assertTrue(Patient.objects.filter(first_name="Sami", last_name="Trabelsi").exists())

    def test_patient_create_requires_auth(self):
        res = self.client.post(
            "/api/patients/",
            data=json.dumps({
                "first_name": "X",
                "last_name": "Y",
                "date_of_birth": "1990-01-01",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 401)

    def test_patient_create_validation(self):
        self._login(self.nurse_user)
        res = self.client.post(
            "/api/patients/",
            data=json.dumps({"first_name": "Only"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)

    def test_patient_update_api(self):
        self._login(self.admin_user)
        res = self.client.put(
            f"/api/patients/{self.patient.id}/",
            data=json.dumps({
                "first_name": "Ahmed",
                "last_name": "Ben Salah",
                "date_of_birth": "1980-05-20",
                "telephone": "21111000",
                "adresse": "Tunis Centre",
                "contact_urgence": "22000000",
                "antecedents_medicaux": "Diabète type 2",
                "groupe_sanguin": "O+",
                "type_de_dialyse": "Hémodialyse",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.telephone, "21111000")
        self.assertEqual(self.patient.antecedents_medicaux, "Diabète type 2")
        self.assertIn("recent_sessions", res.json()["data"])

    def test_patient_delete_not_allowed(self):
        """Web has no patient delete — API must reject DELETE."""
        self._login(self.admin_user)
        res = self.client.delete(f"/api/patients/{self.patient.id}/")
        self.assertEqual(res.status_code, 405)
        self.assertTrue(Patient.objects.filter(id=self.patient.id).exists())



    def test_machine_create_admin_only(self):
        self._login(self.doctor_user)
        res = self.client.post(
            "/api/machines/",
            data=json.dumps({"machine_id": "M200", "model": "X", "location": "Salle A"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 403)

        self._login(self.admin_user)
        res = self.client.post(
            "/api/machines/",
            data=json.dumps({"machine_id": "M200", "model": "Model-Y", "location": "Salle A"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertTrue(Machine.objects.filter(machine_id="M200").exists())

    def test_machine_configure_status_and_raspi(self):
        # Le docteur était utilisé ici, alors que la vue Web
        # configurer_machine le refuse et que la barre latérale ne lui montre
        # même pas les générateurs : le test figeait une permission que
        # l'application n'accorde pas.
        self._login(self.nurse_user)
        res = self.client.put(
            f"/api/machines/{self.machine.id}/",
            data=json.dumps({
                "status": "Maintenance",
                "location": "Salle B",
                "raspi_db_id": str(self.raspi.id),
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.machine.refresh_from_db()
        self.assertEqual(self.machine.status, "Maintenance")
        self.assertEqual(self.machine.location, "Salle B")
        self.raspi.refresh_from_db()
        self.assertEqual(self.raspi.machine_id, self.machine.id)
        self.assertIn("raspi_options", res.json()["data"])

    def test_machine_configure_refused_to_doctor(self):
        """Le parc n'est pas du ressort du soin — comme la vue Web."""
        self._login(self.doctor_user)
        res = self.client.put(
            f"/api/machines/{self.machine.id}/",
            data=json.dumps({"location": "Salle C"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 403)
        self.machine.refresh_from_db()
        self.assertNotEqual(self.machine.location, "Salle C")

    def test_machine_status_allowed_to_doctor(self):
        """update_status reste ouverte au soin, elle aussi comme le Web."""
        self._login(self.doctor_user)
        res = self.client.put(
            f"/api/machines/{self.machine.id}/",
            data=json.dumps({"status": "Maintenance"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.machine.refresh_from_db()
        self.assertEqual(self.machine.status, "Maintenance")

    def test_machine_detail_hides_patients_from_technicien(self):
        """Le parc n'emporte pas le dossier patient.

        Le détail d'un générateur liste ses dernières séances ; ouvrir cet
        écran au technicien lui montrait le nom des patients dialysés.
        """
        self._login(self.tech_user)
        res = self.client.get(f"/api/machines/{self.machine.id}/")
        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertNotIn("patient", data.get("active_session") or {})
        for seance in data["recent_sessions"]:
            self.assertNotIn("patient", seance)
        # L'historique lui-même reste nécessaire à l'entretien.
        self.assertIn("recent_sessions", data)

    def test_machine_detail_keeps_patients_for_soignants(self):
        self._login(self.nurse_user)
        res = self.client.get(f"/api/machines/{self.machine.id}/")
        self.assertEqual(res.status_code, 200)
        for seance in res.json()["data"]["recent_sessions"]:
            self.assertIn("patient", seance)

    def test_technicien_refused_patient_data(self):
        """Aucun point d'entrée clinique n'est ouvert au technicien."""
        self._login(self.tech_user)
        for path in ("/api/patients/", "/api/doctors/", "/api/nurses/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    def test_machine_delete_not_allowed(self):
        self._login(self.admin_user)
        res = self.client.delete(f"/api/machines/{self.machine.id}/")
        self.assertEqual(res.status_code, 405)

    def test_machines_search_and_status_filter(self):
        self._login(self.admin_user)
        res = self.client.get("/api/machines/?search=M100&status=Prete")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["data"]), 1)



    def test_profile_get_and_update(self):
        self.doctor_user.first_login = False
        self.doctor_user.save(update_fields=["first_login"])
        self._login(self.doctor_user)
        res = self.client.get("/api/profile/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["data"]["username"], "doc_test")

        res = self.client.put(
            "/api/profile/",
            data=json.dumps({
                "phone": "21111222",
                "address": "Tunis",
                "email": "doc_updated@test.com",
                "bio": "Nephrologue",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.doctor_user.refresh_from_db()
        self.assertEqual(self.doctor_user.phone_number, "21111222")
        self.assertEqual(self.doctor_user.adress, "Tunis")
        self.assertEqual(res.json()["data"]["bio"], "Nephrologue")

    def test_profile_password_change(self):
        self.doctor_user.first_login = False
        self.doctor_user.save(update_fields=["first_login"])
        self._login(self.doctor_user)
        res = self.client.put(
            "/api/profile/",
            data=json.dumps({
                "old_password": "password123",
                "new_password": "newpass99",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.doctor_user.refresh_from_db()
        from django.contrib.auth.hashers import check_password
        self.assertTrue(check_password("newpass99", self.doctor_user.password))

    def test_first_login_requires_password_change(self):
        self.doctor_user.first_login = True
        self.doctor_user.save(update_fields=["first_login"])
        self._login(self.doctor_user)
        res = self.client.put(
            "/api/profile/",
            data=json.dumps({"phone": "20000000"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)

        res = self.client.put(
            "/api/profile/",
            data=json.dumps({
                "old_password": "password123",
                "new_password": "changed1",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.doctor_user.refresh_from_db()
        self.assertFalse(self.doctor_user.first_login)



    def test_doctors_api_admin_only(self):
        self._login(self.doctor_user)
        self.assertEqual(self.client.get("/api/doctors/").status_code, 403)

        self._login(self.admin_user)
        res = self.client.get("/api/doctors/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("kpis", res.json())

        res = self.client.post(
            "/api/doctors/",
            data=json.dumps({
                "username": "Dr New",
                "email": "drnewapi@test.com",
                "specialite": "Nephrologie",
                "phone": "20111000",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.json().get("temporary_password"))
        self.assertTrue(User.objects.filter(email="drnewapi@test.com").exists())

    def test_nurses_api_roles(self):
        self._login(self.nurse_user)
        self.assertEqual(self.client.get("/api/nurses/").status_code, 403)

        self._login(self.doctor_user)
        res = self.client.get("/api/nurses/")
        self.assertEqual(res.status_code, 200)

        res = self.client.post(
            "/api/nurses/",
            data=json.dumps({"username": "NurseX", "email": "nx@test.com"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 403)

        self._login(self.admin_user)
        res = self.client.post(
            "/api/nurses/",
            data=json.dumps({
                "username": "NurseY",
                "email": "ny@test.com",
                "phone": "20999000",
            }),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        nurse_id = res.json()["data"]["id"]
        res = self.client.get(f"/api/nurses/{nurse_id}/")
        self.assertEqual(res.status_code, 200)



class StaffCreatePermissionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_role = Role.objects.create(name="Admin")
        self.doctor_role = Role.objects.create(name="Docteur")
        self.admin_user = User.objects.create(
            username="admin_staff",
            password="password123",
            role=self.admin_role,
            email="admin_staff@test.com",
            first_login=False,
        )
        self.doctor_user = User.objects.create(
            username="doc_staff",
            password="password123",
            role=self.doctor_role,
            email="doc_staff@test.com",
            first_login=False,
        )

    def _login(self, user):
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()

    def test_add_doctor_requires_login(self):
        res = self.client.post(
            "/add-doctor/",
            data={
                "fullName": "Dr New",
                "email": "drnew@test.com",
                "speciality": "Néphrologie",
                "phone": "20000000",
            },
        )
        self.assertEqual(res.status_code, 302)
        # Résolu par nom : la page de connexion a déménagé de / vers /connexion/.
        self.assertEqual(res.url, reverse("accounts:login_view"), msg=res.url)
        self.assertFalse(User.objects.filter(email="drnew@test.com").exists())

    def test_add_doctor_forbidden_for_doctor_role(self):
        self._login(self.doctor_user)
        before = User.objects.count()
        res = self.client.post(
            "/add-doctor/",
            data={
                "fullName": "Dr Blocked",
                "email": "drblocked@test.com",
                "speciality": "Néphrologie",
                "phone": "20000001",
            },
        )
        # Non-admin is redirected to the error page (HTML UX), creation denied.
        self.assertEqual(res.status_code, 302)
        self.assertIn("/error", res.url)
        self.assertEqual(User.objects.count(), before)
        self.assertFalse(User.objects.filter(email="drblocked@test.com").exists())

    def test_add_doctor_allowed_for_admin(self):
        self._login(self.admin_user)
        res = self.client.post(
            "/add-doctor/",
            data={
                "fullName": "Dr Allowed",
                "email": "drallowed@test.com",
                "speciality": "Néphrologie",
                "phone": "20000002",
            },
        )
        self.assertEqual(res.status_code, 302)
        self.assertTrue(User.objects.filter(email="drallowed@test.com").exists())

    def test_ajout_infirmier_forbidden_for_doctor(self):
        self._login(self.doctor_user)
        before = User.objects.count()
        res = self.client.post(
            "/nurses/ajouter/",
            data={
                "nom": "NurseBlocked",
                "email": "nurseblocked@test.com",
                "telephone": "20000003",
            },
        )
        self.assertEqual(res.status_code, 302)
        self.assertIn("/error", res.url)
        self.assertEqual(User.objects.count(), before)

    def test_ajout_infirmier_allowed_for_admin(self):
        self._login(self.admin_user)
        res = self.client.post(
            "/nurses/ajouter/",
            data={
                "nom": "NurseAllowed",
                "email": "nurseallowed@test.com",
                "telephone": "20000004",
            },
        )
        self.assertEqual(res.status_code, 302)
        self.assertTrue(User.objects.filter(email="nurseallowed@test.com").exists())


# ---------------------------------------------------------------------------
# Cycle de vie des alertes, tendances, supervision et assistant (API)
# ---------------------------------------------------------------------------


class AlertLifecycleApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_role = Role.objects.create(name="Admin")
        self.doctor_role = Role.objects.create(name="Docteur")
        self.admin_user = User.objects.create(
            username="admin_lifecycle",
            password="password123",
            role=self.admin_role,
            email="admin_lifecycle@test.com",
            first_login=False,
        )
        self.doctor_user = User.objects.create(
            username="doc_lifecycle",
            password="password123",
            role=self.doctor_role,
            email="doc_lifecycle@test.com",
            first_login=False,
        )
        self.patient = Patient.objects.create(
            first_name="Ahmed",
            last_name="Cycle",
            date_of_birth=date(1980, 5, 20),
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M300", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            session_date=date.today(),
            start_hour="08:00",
            duration=4,
            status="en cours",
        )
        self.measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=250,
            status_validation="VALIDATED",
        )
        self.seance_alert = SeanceAlert.objects.create(
            seance=self.seance,
            alert_type="Pression arterielle",
            message="PA elevee",
            danger_level="HIGH",
            recommended_action="Verifier la mesure",
        )
        self.alert = Alerte.objects.create(
            reading=self.measurement,
            source_alert=self.seance_alert,
            niveau="RED",
            message="PA elevee",
            status="NEW",
            parameter="PA",
            measured_value=250,
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
        )

    def _login(self, user):
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()

    def test_lifecycle_records_the_actor_and_the_note(self):
        self._login(self.doctor_user)

        res = self.client.post(
            f"/api/alerts/{self.alert.id}/ack/",
            data=json.dumps({"note": "vu au lit"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["status"], "ACK")
        self.assertEqual(body["data"]["status_changed_by"], "doc_lifecycle")
        self.assertEqual(body["data"]["status_note"], "vu au lit")

        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, "ACK")
        self.assertIsNotNone(self.alert.acknowledged_at)
        self.seance_alert.refresh_from_db()
        self.assertEqual(self.seance_alert.status, "ACK")

        res = self.client.post(f"/api/alerts/{self.alert.id}/start/")
        self.assertEqual(res.status_code, 200)
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, "IN_PROGRESS")

        res = self.client.post(
            f"/api/alerts/{self.alert.id}/resolve/",
            data=json.dumps({"note": "regle"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200)
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, "RESOLVED")
        self.assertEqual(self.alert.resolved_by_id, self.doctor_user.id)
        self.assertIsNotNone(self.alert.resolved_at)

    def test_acknowledging_a_resolved_alert_is_refused(self):
        self._login(self.doctor_user)
        self.client.post(f"/api/alerts/{self.alert.id}/resolve/")

        res = self.client.post(f"/api/alerts/{self.alert.id}/ack/")
        self.assertEqual(res.status_code, 409)

    def test_alert_detail_exposes_the_triggering_measurement(self):
        self._login(self.doctor_user)
        res = self.client.get(f"/api/alerts/{self.alert.id}/")

        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertEqual(data["parameter"], "PA")
        self.assertEqual(data["measured_value"], 250)
        self.assertEqual(data["threshold"], 200)
        self.assertEqual(data["threshold_type"], "critical_max")
        self.assertIn("source_alert", data)

    def test_lifecycle_requires_authentication(self):
        res = self.client.post(f"/api/alerts/{self.alert.id}/ack/")
        self.assertEqual(res.status_code, 401)

    def test_explain_requires_authentication(self):
        res = self.client.get(f"/api/alerts/{self.alert.id}/explain/")
        self.assertEqual(res.status_code, 401)

    def test_explain_returns_deterministic_guidance_when_ai_is_unavailable(self):
        """Sans fournisseur IA joignable, la guidance deterministe reste
        disponible : l'echec IA n'empeche pas l'explication de l'alerte."""
        self._login(self.doctor_user)
        with patch(
            "monitoring.ai_service.ai_provider.generate_json"
        ) as generate:
            generate.return_value.ok = False
            generate.return_value.error = "aucun fournisseur"
            generate.return_value.error_code = "unavailable"
            generate.return_value.provider = "gemini"
            generate.return_value.model = "gemini-3.8-flash"
            generate.return_value.data = None
            res = self.client.get(f"/api/alerts/{self.alert.id}/explain/")

        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertIn("ai_guidance", data)
        self.assertFalse(data["ai_explanation"]["ok"])
        self.assertFalse(data["ai_explanation"]["ai_generated"])
        # Aucune consigne therapeutique inventee : le texte reste factuel.
        self.assertTrue(data["ai_guidance"])

    def test_explain_returns_ai_text_when_provider_succeeds(self):
        self._login(self.doctor_user)
        fake = {
            "fait_mesure": "PA mesuree a 250 mmHg, au-dessus du seuil critique 200.",
            "incertitudes": ["lecture OCR a confirmer"],
            "suggestions": ["confirmer la mesure"],
        }
        with patch(
            "monitoring.ai_service.ai_provider.generate_json"
        ) as generate:
            generate.return_value.ok = True
            generate.return_value.error = None
            generate.return_value.error_code = None
            generate.return_value.provider = "gemini"
            generate.return_value.model = "gemini-3.8-flash"
            generate.return_value.data = fake
            res = self.client.get(f"/api/alerts/{self.alert.id}/explain/")

        self.assertEqual(res.status_code, 200)
        explanation = res.json()["data"]["ai_explanation"]
        self.assertTrue(explanation["ok"])
        self.assertTrue(explanation["ai_generated"])
        self.assertEqual(explanation["fait_mesure"], fake["fait_mesure"])
        self.assertIn("disclaimer", explanation)

    def test_explain_returns_404_for_unknown_alert(self):
        self._login(self.doctor_user)
        res = self.client.get(
            "/api/alerts/00000000-0000-0000-0000-000000000000/explain/"
        )
        self.assertEqual(res.status_code, 404)


class TrendsApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.doctor_role = Role.objects.create(name="Docteur")
        self.doctor_user = User.objects.create(
            username="doc_trends",
            password="password123",
            role=self.doctor_role,
            email="doc_trends@test.com",
            first_login=False,
        )
        self.patient = Patient.objects.create(
            first_name="Ahmed",
            last_name="Tendance",
            date_of_birth=date(1980, 5, 20),
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M301", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            session_date=date.today(),
            duration=4,
            status="en cours",
        )
        session = self.client.session
        session["app_user_id"] = self.doctor_user.id
        session.save()

    def _add_readings(self, values):
        now = timezone.now()
        readings = []
        for index, value in enumerate(values):
            reading = LiveMeasurement.objects.create(
                seance=self.seance,
                PA=value,
                status_validation="VALIDATED",
                field_status={"pa": "OK"},
            )
            LiveMeasurement.objects.filter(id=reading.id).update(
                timestamp=now - timedelta(minutes=len(values) - index)
            )
            readings.append(reading)
        return readings

    def test_insufficient_data_is_reported_explicitly(self):
        self._add_readings([120])
        res = self.client.get(f"/api/sessions/{self.seance.id}/trends/")

        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertEqual(data["status"], "INSUFFICIENT_DATA")
        pa = next(p for p in data["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["status"], "INSUFFICIENT_DATA")
        self.assertEqual(pa["sample_count"], 1)

    def test_trend_is_computed_and_can_be_stored(self):
        self._add_readings([100, 120, 140, 160])
        res = self.client.get(f"/api/sessions/{self.seance.id}/trends/?save=1")

        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertEqual(data["status"], "OK")
        pa = next(p for p in data["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["direction"], "rising")
        self.assertEqual(pa["sample_count"], 4)
        self.assertTrue(data["stored"])
        self.assertTrue(
            TrendAnalysis.objects.filter(seance=self.seance, parameter="PA").exists()
        )

    def test_trends_require_authentication(self):
        bare = Client()
        res = bare.get(f"/api/sessions/{self.seance.id}/trends/")
        self.assertEqual(res.status_code, 401)


class SupervisorApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.doctor_role = Role.objects.create(name="Docteur")
        self.tech_role = Role.objects.create(name="Technicien")
        self.doctor_user = User.objects.create(
            username="doc_supervisor",
            password="password123",
            role=self.doctor_role,
            email="doc_supervisor@test.com",
            first_login=False,
        )
        self.tech_user = User.objects.create(
            username="tech_supervisor",
            password="password123",
            role=self.tech_role,
            email="tech_supervisor@test.com",
            first_login=False,
        )
        session = self.client.session
        session["app_user_id"] = self.doctor_user.id
        session.save()

    def test_health_report_is_available_to_clinical_users(self):
        res = self.client.get("/api/supervisor/health/")

        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertIn(data["status"], ("OK", "WARNING", "ERROR"))
        components = {check["component"] for check in data["checks"]}
        self.assertIn("database", components)
        self.assertIn("mqtt_broker", components)

    def test_health_report_is_available_to_the_technician(self):
        session = self.client.session
        session["app_user_id"] = self.tech_user.id
        session.save()

        res = self.client.get("/api/supervisor/health/")
        self.assertEqual(res.status_code, 200)

    def test_health_report_requires_authentication(self):
        bare = Client()
        res = bare.get("/api/supervisor/health/")
        self.assertEqual(res.status_code, 401)

    def test_system_alerts_are_separate_from_clinical_alerts(self):
        res = self.client.get("/api/system-alerts/")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIn("count", body)


class AssistantApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_role = Role.objects.create(name="Admin")
        self.doctor_role = Role.objects.create(name="Docteur")
        self.admin_user = User.objects.create(
            username="admin_assistant_api",
            password="password123",
            role=self.admin_role,
            email="admin_assistant_api@test.com",
            first_login=False,
        )
        self.doctor_user = User.objects.create(
            username="doc_assistant_api",
            password="password123",
            role=self.doctor_role,
            email="doc_assistant_api@test.com",
            first_login=False,
        )

    def _login(self, user):
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()

    def test_assistant_is_reserved_to_the_administrator(self):
        self._login(self.doctor_user)
        res = self.client.post(
            "/api/agent/superadmin/",
            data=json.dumps({"question": "Etat du systeme ?"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 403)

    def test_assistant_answers_with_real_data(self):
        self._login(self.admin_user)
        res = self.client.post(
            "/api/agent/superadmin/",
            data=json.dumps({"question": "Etat du systeme ?"}),
            content_type="application/json",
        )

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["tool"], "system_health")
        self.assertTrue(body["reponse"])
        self.assertIn("system_health", body["allowed_tools"])
        self.assertTrue(body["_meta"]["read_only"])

    def test_assistant_refuses_an_empty_question(self):
        self._login(self.admin_user)
        res = self.client.post(
            "/api/agent/superadmin/",
            data=json.dumps({"question": "   "}),
            content_type="application/json",
        )

        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["refused"])

    def test_assistant_requires_authentication(self):
        res = self.client.post(
            "/api/agent/superadmin/",
            data=json.dumps({"question": "Etat du systeme ?"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 401)


class PushMeasurementReliabilityTests(TestCase):
    """Le point d'entree HTTP de l'edge applique les memes regles que le MQTT."""

    def setUp(self):
        self.client = Client()
        self.patient = Patient.objects.create(
            first_name="Ahmed",
            last_name="Push",
            date_of_birth=date(1980, 5, 20),
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M302", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            session_date=date.today(),
            duration=4,
            status="en cours",
        )

    @override_settings(EDGE_API_KEY="test-edge-api-key")
    def _push(self, payload):
        return self.client.post(
            "/api/push/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_EDGE_API_KEY="test-edge-api-key",
        )

    @override_settings(EDGE_API_KEY="test-edge-api-key")
    def test_invalid_field_is_rejected_without_faking_a_value(self):
        res = self._push(
            {
                "machine_id": "M302",
                "message_id": "push-001",
                "Qb": 99999,
                "PA": 120,
            }
        )

        self.assertEqual(res.status_code, 200)
        measurement = LiveMeasurement.objects.filter(message_id="push-001").first()
        self.assertIsNotNone(measurement)
        self.assertIsNone(measurement.Debit_sang)
        self.assertEqual(measurement.PA, 120)
        self.assertEqual(measurement.status_validation, "UNCERTAIN")
        self.assertEqual(measurement.field_status["qb"], "INVALID")
        self.assertEqual(measurement.field_status["pa"], "OK")

    @override_settings(EDGE_API_KEY="test-edge-api-key")
    def test_duplicate_message_is_ignored(self):
        payload = {"machine_id": "M302", "message_id": "push-002", "Qb": 250, "PA": 120}
        self._push(payload)
        self._push(payload)

        self.assertEqual(
            LiveMeasurement.objects.filter(message_id="push-002").count(),
            1,
        )

    @override_settings(EDGE_API_KEY="test-edge-api-key")
    def test_rejected_measurement_does_not_trigger_a_clinical_alert(self):
        # PA tres elevee mais extraction de toutes les valeurs invalide :
        # aucune decision clinique ne doit etre prise.
        res = self._push(
            {
                "machine_id": "M302",
                "message_id": "push-003",
                "Qb": 99999,
                "PA": 99999,
            }
        )
        self.assertEqual(res.status_code, 200)
        measurement = LiveMeasurement.objects.filter(message_id="push-003").first()
        self.assertIsNotNone(measurement)
        self.assertEqual(measurement.status_validation, "INVALID")
        self.assertEqual(measurement.alertes.count(), 0)
        self.assertEqual(
            SeanceAlert.objects.filter(seance=self.seance).count(),
            0,
        )
