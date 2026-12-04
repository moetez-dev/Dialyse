"""
api/test_agents_api.py
----------------------
Contrôle d'accès et fonctionnement des points d'entrée des six agents :

    GET  /api/agents/               → découverte + santé (soignants/technicien)
    POST /api/agents/<name>/run/    → exécution encadrée (admin uniquement)
"""

import json

from django.test import Client, TestCase

from accounts.models import Role, User
from machines.models import Machine
from patients.models import Patient
from seances.models import Seance


class AgentApiTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.roles = {}
        self.users = {}
        for name in ("Admin", "Docteur", "Infirmier", "Technicien"):
            role = Role.objects.create(name=name)
            self.roles[name] = role
            self.users[name] = User.objects.create(
                username=f"agents_{name.lower()}",
                password="password123",
                role=role,
                email=f"agents_{name.lower()}@test.com",
                first_login=False,
            )
        self.patient = Patient.objects.create(
            first_name="QA",
            last_name="AgentApi",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="API-M1", status="Prete")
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


class AgentDiscoveryApiTests(AgentApiTestCase):
    def test_anonymous_cannot_list_agents(self):
        self.assertEqual(self.client.get("/api/agents/").status_code, 401)

    def test_all_known_roles_can_read_agent_health(self):
        for name in ("Admin", "Docteur", "Infirmier", "Technicien"):
            self._login(name)
            with self.subTest(role=name):
                response = self.client.get("/api/agents/")
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertTrue(body["success"])
                self.assertEqual(len(body["data"]["agents"]), 6)
                self.assertEqual(body["data"]["health"]["agents_total"], 6)
                # Aucune donnée patient ne fuit dans l'état des agents.
                self.assertNotIn("AgentApi", response.content.decode("utf-8"))

    def test_unknown_role_is_refused(self):
        role = Role.objects.create(name="RoleInconnu")
        user = User.objects.create(
            username="agents_inconnu",
            password="password123",
            role=role,
            email="agents_inconnu@test.com",
            first_login=False,
        )
        session = self.client.session
        session["app_user_id"] = user.id
        session.save()
        self.assertEqual(self.client.get("/api/agents/").status_code, 403)

    def test_post_is_not_allowed_on_discovery(self):
        self._login("Admin")
        self.assertEqual(self.client.post("/api/agents/").status_code, 405)


class AgentRunApiTests(AgentApiTestCase):
    def _post(self, name, payload):
        return self.client.post(
            f"/api/agents/{name}/run/",
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_anonymous_cannot_run_an_agent(self):
        response = self._post("measurement_validation", {"data": {"pa": 120}})
        self.assertEqual(response.status_code, 401)

    def test_non_admin_cannot_run_an_agent(self):
        for name in ("Docteur", "Infirmier", "Technicien"):
            self._login(name)
            with self.subTest(role=name):
                response = self._post("measurement_validation", {"data": {"pa": 120}})
                self.assertEqual(response.status_code, 403)

    def test_unknown_agent_returns_404(self):
        self._login("Admin")
        response = self._post("does-not-exist", {"data": {"pa": 120}})
        self.assertEqual(response.status_code, 404)

    def test_invalid_json_returns_400(self):
        self._login("Admin")
        response = self.client.post(
            "/api/agents/measurement_validation/run/",
            data="{not json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_admin_runs_validation_agent_on_supplied_data(self):
        self._login("Admin")
        response = self._post(
            "validation",
            {
                "data": {
                    "pa": 120,
                    "pv": 120,
                    "qb": 250,
                    "ptm": 100,
                    "uf_volume": 1500,
                    "uf_rate": 500,
                    "heparin": 1000,
                },
                "use_ai": False,
            },
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["data"]["agent"], "measurement_validation")
        self.assertEqual(body["data"]["status"], "OK")
        self.assertEqual(
            body["data"]["output"]["validation_status"], "VALIDATED"
        )

    def test_admin_execution_is_journalised(self):
        from monitoring.models import PipelineEvent

        self._login("Admin")
        self._post("validation", {"data": {"pa": 120}})

        self.assertTrue(
            PipelineEvent.objects.filter(
                component="agent.measurement_validation"
            ).exists()
        )

    def test_unknown_fields_are_ignored(self):
        """Un corps arbitraire ne doit pas atteindre l'agent."""
        self._login("Admin")
        response = self._post(
            "measurement_validation",
            {"data": {"pa": 120}, "correlation_id": "forced", "__class__": "x"},
        )
        self.assertEqual(response.status_code, 200)
        # `correlation_id` n'est pas dans la liste blanche : l'agent en génère un.
        self.assertNotEqual(response.json()["data"]["correlation_id"], "forced")
