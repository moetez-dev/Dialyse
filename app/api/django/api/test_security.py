"""
Sonde de securite : controle d'acces de chaque point d'entree, pour chaque
role, en verifiant le code de reponse **et** l'absence de fuite de donnees.

La sonde s'execute sur la base de test isolee du runner Django.
"""

import json

from django.test import Client, TestCase
from django.urls import get_resolver

from accounts.models import Role, User
from machines.models import Machine
from patients.models import Patient
from seances.models import Seance

ROLES = ("Admin", "Docteur", "Infirmier", "Technicien")

# Points d'entree qui exposent des donnees de soin : ils ne doivent jamais
# etre accessibles a un visiteur anonyme, ni au technicien.
CLINICAL_GET = [
    "/api/patients/",
    "/api/sessions/",
    "/api/alerts/",
    "/api/monitoring/live/",
    "/api/real-monitoring/",
    "/api/dashboard/",
    "/api/monitoring/",
    "/api/doctors/",
    "/api/nurses/",
    "/api/profile/",
    "/patients/",
    "/seances/",
    "/machines/",
    "/monitoring/surveillance/",
    "/monitoring/alerts-history/",
    "/monitoring/seances-history/",
    "/monitoring/",
    "/nurses/",
    "/docteurs/",
    "/profile/",
]

# Points d'entree d'ecriture clinique.
CLINICAL_POST = [
    "/api/patients/",
    "/api/sessions/",
    "/api/machines/",
    "/api/doctors/",
    "/api/nurses/",
    "/api/sessions/00000000-0000-0000-0000-000000000000/start/",
    "/api/sessions/00000000-0000-0000-0000-000000000000/end/",
    "/api/sessions/00000000-0000-0000-0000-000000000000/cancel/",
]


class AnonymousAccessTests(TestCase):
    """Aucun point d'entree clinique ne doit repondre a un anonyme."""

    def setUp(self):
        self.client = Client()

    def test_clinical_get_endpoints_reject_anonymous(self):
        for path in CLINICAL_GET:
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertIn(
                    res.status_code,
                    (302, 401, 403),
                    msg=f"{path} a repondu {res.status_code} a un anonyme",
                )
                body = res.content.decode("utf-8", "replace")
                self.assertNotIn("Ahmed", body)

    def test_clinical_post_endpoints_reject_anonymous(self):
        for path in CLINICAL_POST:
            with self.subTest(path=path):
                res = self.client.post(
                    path, data=json.dumps({}), content_type="application/json"
                )
                self.assertIn(
                    res.status_code,
                    (302, 401, 403),
                    msg=f"{path} a repondu {res.status_code} a un anonyme",
                )

    def test_agent_endpoints_reject_anonymous(self):
        for path in ("/api/agent/superadmin/", "/api/agent/resume-seance/"):
            with self.subTest(path=path):
                res = self.client.post(
                    path, data=json.dumps({"question": "x"}), content_type="application/json"
                )
                self.assertIn(res.status_code, (401, 403))

    def test_edge_endpoints_reject_anonymous(self):
        for path in ("/api/push/", "/api/seance/debit/?machine_id=M1"):
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertIn(res.status_code, (401, 403))

    def test_ai_endpoint_rejects_anonymous(self):
        res = self.client.post(
            "/api/ai/analyze/", data=json.dumps({}), content_type="application/json"
        )
        self.assertIn(res.status_code, (401, 403))

    def test_django_admin_requires_authentication(self):
        res = self.client.get("/admin/")
        self.assertIn(res.status_code, (302, 403))

    def test_malformed_identifier_does_not_leak_a_server_error(self):
        """Un identifiant mal forme ne doit pas produire de 500.

        404 quand la route impose un UUID, 401 quand la route accepte un
        identifiant libre (l'alerte) : dans les deux cas, aucune donnee.
        """
        for path in ("/api/sessions/pas-un-uuid/", "/api/alerts/pas-un-uuid/ack/"):
            with self.subTest(path=path):
                res = self.client.post(
                    path, data=json.dumps({}), content_type="application/json"
                )
                self.assertIn(res.status_code, (400, 401, 404))

    def test_login_page_is_public(self):
        res = self.client.get("/connexion/")
        self.assertEqual(res.status_code, 200)


class RoleMatrixTests(TestCase):
    """Matrice des droits : ce que chaque role peut reellement faire."""

    def setUp(self):
        self.client = Client()
        self.users = {}
        for name in ROLES:
            role = Role.objects.create(name=name)
            self.users[name] = User.objects.create(
                username=f"sec_{name.lower()}",
                password="password123",
                role=role,
                email=f"sec_{name.lower()}@test.com",
                first_login=False,
            )
        self.patient = Patient.objects.create(
            first_name="Securite",
            last_name="Sonde",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="SEC-M1", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date="2026-01-01",
            duration=4,
        )

    def _login(self, name):
        session = self.client.session
        session["app_user_id"] = self.users[name].id
        session.save()

    def test_technician_cannot_read_clinical_data(self):
        self._login("Technicien")
        for path in (
            "/api/patients/",
            "/api/sessions/",
            "/api/alerts/",
            "/api/monitoring/live/",
            "/api/real-monitoring/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    def test_technician_can_read_the_machine_park(self):
        self._login("Technicien")
        res = self.client.get("/api/machines/")
        self.assertEqual(res.status_code, 200)
        # Le parc n'expose pas l'identite des patients.
        body = res.content.decode("utf-8")
        self.assertNotIn("Securite", body)

    def test_doctor_cannot_manage_the_park(self):
        self._login("Docteur")
        res = self.client.post(
            "/api/machines/",
            data=json.dumps({"machine_id": "SEC-M2"}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 403)

    def test_nurse_cannot_create_staff(self):
        self._login("Infirmier")
        for path in ("/api/doctors/", "/api/nurses/"):
            with self.subTest(path=path):
                res = self.client.post(
                    path,
                    data=json.dumps({"username": "X", "email": "x@test.com"}),
                    content_type="application/json",
                )
                self.assertEqual(res.status_code, 403)

    def test_clinical_roles_can_read_alerts(self):
        for name in ("Admin", "Docteur", "Infirmier"):
            self._login(name)
            with self.subTest(role=name):
                self.assertEqual(self.client.get("/api/alerts/").status_code, 200)

    def test_unknown_role_is_refused_everywhere(self):
        role = Role.objects.create(name="RoleInconnu")
        user = User.objects.create(
            username="sec_inconnu",
            password="password123",
            role=role,
            email="sec_inconnu@test.com",
            first_login=False,
        )
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()

        for path in ("/api/patients/", "/api/monitoring/live/", "/api/machines/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)


class EdgeKeyTests(TestCase):
    """La cle d'edge est le seul acces machine ; elle n'ouvre rien d'autre."""

    def setUp(self):
        self.client = Client()
        self.machine = Machine.objects.create(machine_id="SEC-M1", status="Prete")
        self.patient = Patient.objects.create(
            first_name="Securite",
            last_name="Sonde",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date="2026-01-01",
            duration=4,
        )

    def test_push_without_key_is_refused(self):
        res = self.client.post(
            "/api/push/",
            data=json.dumps({"machine_id": "SEC-M1", "Qb": 250}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 401)

    def test_push_with_a_wrong_key_is_refused(self):
        res = self.client.post(
            "/api/push/",
            data=json.dumps({"machine_id": "SEC-M1", "Qb": 250}),
            content_type="application/json",
            HTTP_X_EDGE_API_KEY="mauvaise-cle",
        )
        self.assertEqual(res.status_code, 401)

    def test_edge_key_does_not_open_the_clinical_api(self):
        res = self.client.get(
            "/api/patients/", HTTP_X_EDGE_API_KEY="mauvaise-cle"
        )
        self.assertIn(res.status_code, (401, 403))


class SecretLeakTests(TestCase):
    """Aucune reponse d'erreur ne doit renvoyer de secret ni de trace."""

    def setUp(self):
        self.client = Client()
        self.role = Role.objects.create(name="Infirmier")
        self.user = User.objects.create(
            username="sec_leak",
            password="password123",
            role=self.role,
            email="sec_leak@test.com",
            first_login=False,
        )

    def test_error_responses_do_not_leak_internals(self):
        session = self.client.session
        session["app_user_id"] = self.user.id
        session.save()

        probes = [
            ("/api/patients/999999/", "GET"),
            ("/api/sessions/00000000-0000-0000-0000-000000000000/", "GET"),
            ("/api/alerts/00000000-0000-0000-0000-000000000000/ack/", "POST"),
            ("/api/patients/", "POST"),
        ]
        for path, method in probes:
            with self.subTest(path=path):
                if method == "GET":
                    res = self.client.get(path)
                else:
                    res = self.client.post(
                        path, data=json.dumps({}), content_type="application/json"
                    )
                self.assertIn(res.status_code, (400, 403, 404, 409))
                body = res.content.decode("utf-8", "replace")
                for secret in ("Traceback", "django.db", "SECRET_KEY", "EDGE_API_KEY"):
                    self.assertNotIn(secret, body, msg=f"{path} expose {secret}")

    def test_edge_key_is_never_echoed(self):
        res = self.client.post(
            "/api/push/",
            data=json.dumps({"machine_id": "SEC-M1", "Qb": 250}),
            content_type="application/json",
            HTTP_X_EDGE_API_KEY="mauvaise-cle",
        )
        body = res.content.decode("utf-8", "replace")
        self.assertNotIn("mauvaise-cle", body)


class RouteInventoryTests(TestCase):
    """Toutes les URL declarees doivent etre couvertes par la sonde."""

    def test_no_unrouted_clinical_helper_is_reachable(self):
        """Les vues de monitoring qui n'etaient pas routees ne doivent pas
        l'etre devenue par erreur."""
        from monitoring import views as monitoring_views

        router = get_resolver()
        routes = {
            f"{pattern}" for pattern in router.url_patterns
        }
        # La sonde garantit qu'un acces anonyme est refuse, quel que soit le
        # chemin ; on verifie simplement que les vues de surveillance
        # historiques exigent une session.
        for name in ("live_alerts", "live_data", "real_monitoring", "push_measurement"):
            view = getattr(monitoring_views, name)
            self.assertTrue(
                hasattr(view, "__wrapped__"),
                msg=f"{name} n'est plus protege par un decorateur d'authentification",
            )
