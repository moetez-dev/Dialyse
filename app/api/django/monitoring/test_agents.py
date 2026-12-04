"""
monitoring/test_agents.py
-------------------------
Tests des six agents de surveillance et de leur orchestration.

Règles de ces tests :
  * aucune dépendance réseau : les fournisseurs IA et les webhooks sont
    simulés (`unittest.mock`) ;
  * les alertes cliniques sont créées par le moteur déterministe réel
    (`monitoring.alerte.analyser_mesure`) afin de vérifier l'intégration,
    pas une alerte fabriquée à la main ;
  * chaque scénario vérifie l'état persistant attendu (lignes créées,
    statuts, compteurs), pas seulement un code de retour.
"""

from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Role, User
from ai_provider import ProviderResult
from machines.models import Machine
from monitoring.agents.advice_generation import AdviceGenerationAgent
from monitoring.agents.alert_analysis import AlertAnalysisAgent
from monitoring.agents.alert_detection import AlertDetectionAgent
from monitoring.agents.alert_supervisor import AlertSupervisorAgent, WORKFLOW_ORDER
from monitoring.agents.base import AgentResult, STATUS_DEGRADED, STATUS_OK, STATUS_SKIPPED
from monitoring.agents.measurement_validation import MeasurementValidationAgent
from monitoring.agents.notification import NotificationAgent
from monitoring.agents.orchestration import run_full_pipeline
from monitoring.agents.registry import (
    get_agent,
    health_report,
    list_agents,
    resolve_name,
)
from monitoring.models import (
    Alerte,
    LiveMeasurement,
    NotificationOutbox,
    PipelineEvent,
)
from patients.models import Patient
from seances.models import Alert as SeanceAlert
from seances.models import Seance

WEBHOOK_URL = "http://n8n.test/webhook/dialysis-critical-risk"


def _ai_ok(data, provider="ollama", model="qwen2.5:3b"):
    return ProviderResult(
        ok=True,
        provider=provider,
        model=model,
        data=data,
        text="{}",
        latency_ms=12,
    )


def _ai_down(error_code="PROVIDERS_UNAVAILABLE"):
    return ProviderResult(
        ok=False,
        provider="ollama",
        model="qwen2.5:3b",
        error="aucun fournisseur disponible",
        error_code=error_code,
    )


class AgentTestCase(TestCase):
    """Socle : un patient, une machine, une séance et un webhook neutralisé."""

    def setUp(self):
        self.role_admin = Role.objects.create(name="Admin")
        self.role_nurse = Role.objects.create(name="Infirmier")
        self.admin = User.objects.create(
            username="agent_admin",
            password="password123",
            role=self.role_admin,
            email="agent_admin@test.com",
            first_login=False,
        )
        self.patient = Patient.objects.create(
            first_name="QA",
            last_name="Agents",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="AG-M1", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            start_hour="08:00",
            duration=4,
        )

        # L'alerte critique simulée ne doit jamais tenter un vrai webhook.
        patcher = patch("monitoring.alerte.dispatch_n8n_critical_risk")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _measure(self, **values):
        values.setdefault("status_validation", "VALIDATED")
        return LiveMeasurement.objects.create(seance=self.seance, **values)

    def _critical_alert(self):
        """Crée une alerte critique réelle via le moteur déterministe."""
        from monitoring.alerte import analyser_mesure

        measurement = self._measure(PA=250)
        alerts = analyser_mesure(measurement)
        self.assertTrue(alerts, "le moteur déterministe aurait dû lever une alerte")
        return alerts[0], measurement

    # ------------------------------------------------------------------ #
    #  Agent 1 — Validation des mesures                                  #
    # ------------------------------------------------------------------ #
    def test_validation_agent_accepts_complete_plausible_measurement(self):
        data = {
            "qb": 250,
            "pa": 120,
            "pv": 120,
            "ptm": 100,
            "uf_volume": 1500,
            "uf_rate": 500,
            "heparin": 1000,
        }
        result = MeasurementValidationAgent().run(data=data)

        self.assertEqual(result.status, STATUS_OK)
        self.assertTrue(result.ok)
        self.assertEqual(result.output["validation_status"], "VALIDATED")
        self.assertEqual(result.output["extraction_status"], "OK")
        self.assertTrue(result.output["decision_eligible"])
        self.assertEqual(result.output["rules_version"], "validation-1")
        self.assertEqual(result.output["validated_data"]["pa"], 120.0)

    def test_validation_agent_degrades_on_empty_payload(self):
        result = MeasurementValidationAgent().run(data={})

        self.assertEqual(result.status, STATUS_DEGRADED)
        self.assertEqual(result.output["validation_status"], "INVALID")
        self.assertEqual(result.output["extraction_status"], "NO_DATA")
        self.assertFalse(result.output["decision_eligible"])
        self.assertIsNone(result.output["validated_data"]["pa"])

    def test_validation_agent_reports_missing_data_without_crashing(self):
        result = MeasurementValidationAgent().run()

        self.assertEqual(result.status, STATUS_DEGRADED)
        self.assertEqual(result.error_code, "missing_data")
        self.assertFalse(result.output["decision_eligible"])

    def test_validation_agent_quarantines_pa_pv_inversion(self):
        result = MeasurementValidationAgent().run(data={"pa": 150, "pv": -10})

        self.assertIsNone(result.output["validated_data"]["pa"])
        self.assertIsNone(result.output["validated_data"]["pv"])
        self.assertEqual(result.output["field_status"]["pa"], "UNCERTAIN")
        self.assertEqual(result.output["field_status"]["pv"], "UNCERTAIN")

    # ------------------------------------------------------------------ #
    #  Agent 2 — Détection des alertes                                   #
    # ------------------------------------------------------------------ #
    def test_detection_agent_creates_traceable_alert(self):
        measurement = self._measure(PA=250)

        result = AlertDetectionAgent().run(measurement=measurement)

        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.output["count"], 1)
        self.assertEqual(result.output["alerts"][0]["alert_type"], "Pression artérielle")
        self.assertEqual(result.output["alerts"][0]["danger_level"], "HIGH")

        alert = SeanceAlert.objects.get(seance=self.seance)
        mirror = Alerte.objects.get(source_alert=alert)
        self.assertEqual(mirror.parameter, "PA")
        self.assertEqual(mirror.measured_value, 250.0)
        self.assertEqual(mirror.threshold_type, "critical_max")

    def test_detection_agent_skips_unknown_measurement_id(self):
        result = AlertDetectionAgent().run(
            measurement_id="00000000-0000-0000-0000-000000000000"
        )

        self.assertEqual(result.status, STATUS_SKIPPED)
        self.assertEqual(result.error_code, "measurement_not_found")
        self.assertEqual(result.output["count"], 0)

    def test_detection_agent_skips_when_no_measurement(self):
        result = AlertDetectionAgent().run()

        self.assertEqual(result.status, STATUS_SKIPPED)
        self.assertEqual(result.error_code, "missing_measurement")

    # ------------------------------------------------------------------ #
    #  Agent 3 — Analyse bilingue des alertes                            #
    # ------------------------------------------------------------------ #
    def test_analysis_agent_uses_ai_bilingual_output(self):
        alert, _ = self._critical_alert()
        payload = {
            "fait_mesure_fr": "PA 250 mmHg dépasse le seuil critique 200 mmHg.",
            "fait_mesure_ar": "الضغط الشرياني 250 يتجاوز العتبة الحرجة 200.",
            "incertitudes_fr": ["Lecture OCR à confirmer."],
            "incertitudes_ar": ["يجب التحقق من قراءة OCR."],
            "suggestions_fr": ["Vérifier la mesure affichée."],
            "suggestions_ar": ["التحقق من القياس المعروض."],
        }
        with patch("ai_provider.generate_json", return_value=_ai_ok(payload)):
            result = AlertAnalysisAgent().run(alert=alert, use_ai=True)

        self.assertEqual(result.status, STATUS_OK)
        self.assertTrue(result.output["ai_generated"])
        self.assertIn("250", result.output["fr"]["fait_mesure"])
        self.assertIn("الضغط", result.output["ar"]["fait_mesure"])
        self.assertEqual(result.output["provider"], "ollama")
        self.assertTrue(result.output["disclaimer"])

    def test_analysis_agent_falls_back_bilingually_when_ai_is_down(self):
        alert, _ = self._critical_alert()
        with patch("ai_provider.generate_json", return_value=_ai_down()):
            result = AlertAnalysisAgent().run(alert=alert, use_ai=True)

        self.assertEqual(result.status, STATUS_DEGRADED)
        self.assertFalse(result.output["ai_generated"])
        # Les deux langues doivent rester présentes malgré la panne.
        self.assertTrue(result.output["fr"]["fait_mesure"])
        self.assertTrue(result.output["ar"]["fait_mesure"])
        self.assertTrue(result.output["ar"]["suggestions"])
        self.assertTrue(any("repli" in w.lower() for w in result.warnings))
        # La guidance déterministe reste la référence opposable.
        self.assertEqual(result.output["guidance"]["status"], "ready")

    def test_analysis_agent_skips_unknown_alert(self):
        result = AlertAnalysisAgent().run(alert_id="not-a-real-alert")
        self.assertEqual(result.status, STATUS_SKIPPED)
        self.assertEqual(result.error_code, "alert_not_found")

    def test_bilingual_parser_keeps_string_lists_from_small_models(self):
        """Ollama renvoie parfois une chaîne au lieu d'un tableau : ne pas la perdre."""
        from monitoring.ai_service import explain_alert_bilingual

        payload = {
            "fait_mesure_fr": "PA 250 mmHg dépasse 200 mmHg.",
            "fait_mesure_ar": "الضغط 250 يتجاوز 200.",
            "incertitudes_fr": "Lecture OCR à confirmer.",
            "incertitudes_ar": "يجب التحقق من قراءة OCR.",
            "suggestions_fr": "Vérifier la mesure.",
            "suggestions_ar": "التحقق من القياس.",
        }
        with patch("ai_provider.generate_json", return_value=_ai_ok(payload)):
            result = explain_alert_bilingual(
                parameter="PA",
                severity="HIGH",
                measured_value=250,
                unit="mmHg",
                threshold=200,
                threshold_type="critical_max",
                facts="test",
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["fr"]["incertitudes"], ["Lecture OCR à confirmer."])
        self.assertEqual(result["ar"]["suggestions"], ["التحقق من القياس."])

    # ------------------------------------------------------------------ #
    #  Agent 4 — Génération de conseils                                  #
    # ------------------------------------------------------------------ #
    def test_advice_agent_from_alert_keeps_deterministic_recommendations(self):
        alert, _ = self._critical_alert()
        result = AdviceGenerationAgent().run(alert=alert, use_ai=False)

        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.output["source"], "alert_guidance")
        self.assertTrue(result.output["advice"])
        self.assertTrue(result.output["fallback_used"])
        self.assertTrue(result.output["disclaimer"])

    def test_advice_agent_measurement_fallback_is_not_conclusive(self):
        measurement = {
            "Qb": 250,
            "PA": 120,
            "PV": 120,
            "PTM": 100,
            "UF_rate": 500,
            "UF_volume": 1500,
            "Heparin": 1000,
        }
        result = AdviceGenerationAgent().run(measurement=measurement, use_ai=False)

        self.assertEqual(result.status, STATUS_DEGRADED)
        self.assertEqual(result.output["source"], "deterministic_fallback")
        self.assertFalse(result.output["ai_generated"])
        self.assertTrue(result.output["advice"])
        self.assertIn("protocole", " ".join(result.output["advice"]).lower())

    def test_advice_agent_uses_ai_when_available(self):
        measurement = {"Qb": 250, "PA": 120}
        payload = {
            "risk_level": "LOW",
            "analysis": "Paramètres dans les bornes configurées.",
            "recommendation": "Poursuivre la surveillance habituelle.",
        }
        with patch("ai_provider.generate_json", return_value=_ai_ok(payload)):
            result = AdviceGenerationAgent().run(measurement=measurement, use_ai=True)

        self.assertEqual(result.status, STATUS_OK)
        self.assertTrue(result.output["ai_generated"])
        self.assertEqual(result.output["risk_level"], "LOW")
        self.assertEqual(result.output["source"], "ai")

    def test_advice_agent_skips_empty_measurement(self):
        result = AdviceGenerationAgent().run(measurement={}, use_ai=False)
        self.assertEqual(result.status, STATUS_SKIPPED)
        self.assertEqual(result.error_code, "missing_measurement")

    # ------------------------------------------------------------------ #
    #  Agent 5 — Superviseur                                             #
    # ------------------------------------------------------------------ #
    def test_supervisor_runs_detection_then_stops_when_notify_disabled(self):
        measurement = self._measure(PA=250)

        result = AlertSupervisorAgent().run(
            measurement=measurement, analyze_alerts=False, notify=False
        )

        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.output["order"], WORKFLOW_ORDER)
        self.assertEqual(result.output["counts"]["detected"], 1)
        self.assertEqual(result.output["stages"]["notification"]["status"], STATUS_SKIPPED)

    def test_supervisor_deduplicates_alert_ids(self):
        duplicate = AgentResult(
            agent="alert_detection",
            status=STATUS_OK,
            ok=True,
            started_at="",
            duration_ms=0,
            correlation_id="test",
            output={
                "count": 3,
                "alerts": [{"id": "same"}, {"id": "same"}, {"id": "other"}],
            },
        )
        with patch(
            "monitoring.agents.alert_detection.AlertDetectionAgent.run",
            return_value=duplicate,
        ):
            result = AlertSupervisorAgent().run(
                measurement=self._measure(PA=120), analyze_alerts=False, notify=False
            )

        self.assertEqual(result.output["counts"]["detected"], 2)

    def test_supervisor_reports_skip_when_detection_skips(self):
        result = AlertSupervisorAgent().run(
            measurement_id="00000000-0000-0000-0000-000000000000",
            analyze_alerts=False,
            notify=False,
        )
        self.assertEqual(result.status, STATUS_SKIPPED)

    # ------------------------------------------------------------------ #
    #  Agent 6 — Notifications                                           #
    # ------------------------------------------------------------------ #
    def test_notification_enqueue_is_idempotent(self):
        alert, _ = self._critical_alert()
        # La détection critique a déjà mis l'alerte en file : on repart d'une
        # file vide pour isoler le comportement de l'agent.
        NotificationOutbox.objects.filter(alert=alert).delete()
        agent = NotificationAgent()
        row, created_first = agent.enqueue(alert)
        same_row, created_second = agent.enqueue(alert)

        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(row.id, same_row.id)
        self.assertEqual(
            NotificationOutbox.objects.filter(alert=alert, channel="n8n").count(), 1
        )

    def test_notification_does_not_resend_already_sent_alert(self):
        alert, _ = self._critical_alert()
        row, _ = NotificationAgent().enqueue(alert)
        row.status = "SENT"
        row.save(update_fields=["status", "updated_at"])

        result = NotificationAgent().run(alert=alert)

        self.assertEqual(result.status, STATUS_OK)
        self.assertTrue(result.output["duplicate_prevented"])
        self.assertEqual(result.output["sent"], 0)

    @override_settings(N8N_CRITICAL_RISK_WEBHOOK_URL=WEBHOOK_URL)
    def test_notification_success_marks_outbox_sent(self):
        alert, _ = self._critical_alert()
        with patch("monitoring.notifications.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.raise_for_status.return_value = None
            result = NotificationAgent().run(alert=alert, process_pending=True)

        row = NotificationOutbox.objects.get(alert=alert)
        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.output["sent"], 1)
        self.assertEqual(row.status, "SENT")
        self.assertIsNotNone(row.sent_at)

    @override_settings(N8N_CRITICAL_RISK_WEBHOOK_URL=WEBHOOK_URL)
    def test_notification_failure_schedules_bounded_retry(self):
        import requests

        alert, _ = self._critical_alert()
        with patch(
            "monitoring.notifications.requests.post",
            side_effect=requests.ConnectionError("down"),
        ):
            result = NotificationAgent().run(alert=alert, process_pending=True)

        row = NotificationOutbox.objects.get(alert=alert)
        self.assertEqual(result.status, STATUS_DEGRADED, result.error)
        self.assertEqual(result.output["retrying"], 1)
        self.assertEqual(row.status, "RETRYING")
        self.assertEqual(row.attempts, 1)
        # L'alerte clinique reste persistée et visible malgré l'échec d'envoi.
        self.assertTrue(SeanceAlert.objects.filter(id=alert.id).exists())

    @override_settings(N8N_CRITICAL_RISK_WEBHOOK_URL="")
    def test_notification_without_url_dead_letters_and_reports_failure(self):
        alert, _ = self._critical_alert()
        result = NotificationAgent().run(alert=alert, process_pending=True)

        row = NotificationOutbox.objects.get(alert=alert)
        self.assertEqual(result.status, "FAILED")
        self.assertEqual(result.output["dead_letter"], 1)
        self.assertEqual(row.status, "DEAD_LETTER")

    # ------------------------------------------------------------------ #
    #  Registre, santé et journalisation                                 #
    # ------------------------------------------------------------------ #
    def test_registry_exposes_exactly_six_agents(self):
        agents = list_agents()
        self.assertEqual(len(agents), 6)
        self.assertEqual(
            [a["name"] for a in agents],
            [
                "measurement_validation",
                "alert_detection",
                "alert_analysis",
                "advice_generation",
                "alert_supervisor",
                "notification",
            ],
        )
        self.assertEqual(resolve_name("Validation"), "measurement_validation")
        self.assertEqual(resolve_name("5"), "alert_supervisor")
        self.assertEqual(resolve_name("does-not-exist"), None)
        self.assertEqual(get_agent("notifications").name, "notification")

    def test_registry_health_never_raises_and_reports_all_agents(self):
        report = health_report(record=False)
        self.assertEqual(report["agents_total"], 6)
        self.assertEqual(
            report["agents_ok"]
            + report["agents_warning"]
            + report["agents_error"],
            6,
        )
        for item in report["agents"]:
            self.assertIn(item["status"], {"OK", "WARNING", "ERROR"})
            self.assertTrue(item["checks"])

    def test_agent_runs_are_journalised_in_pipeline_events(self):
        MeasurementValidationAgent().run(data={"pa": 120})
        events = PipelineEvent.objects.filter(component="agent.measurement_validation")
        self.assertTrue(events.exists())
        self.assertEqual(events.first().event_type, "SUPERVISION")

    # ------------------------------------------------------------------ #
    #  Orchestration de bout en bout                                     #
    # ------------------------------------------------------------------ #
    def test_full_pipeline_without_ai_registers_every_stage(self):
        measurement = self._measure(
            Debit_sang=250,
            PA=120,
            PV=120,
            PTM=100,
            Volume_UF=1500,
            Taux_UF=500,
            Heparine=1000,
        )

        result = run_full_pipeline(
            measurement,
            analyze_alerts=False,
            generate_advice=True,
            notify=False,
            use_ai=False,
        )

        self.assertIn(result["status"], {STATUS_OK, STATUS_DEGRADED})
        self.assertEqual(result["validation"]["status"], STATUS_OK)
        self.assertEqual(result["validation"]["output"]["validation_status"], "VALIDATED")
        self.assertEqual(result["supervision"]["output"]["counts"]["detected"], 0)
        self.assertIsNotNone(result["advice_on_measurement"])
        self.assertIn("measurement_validation", result["agents_executed"])
        self.assertIn("alert_supervisor", result["agents_executed"])
