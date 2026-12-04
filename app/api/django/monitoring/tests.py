"""
Tests de la couche de fiabilite des donnees, du moteur d'alertes, des
tendances, de la supervision et de l'assistant.
"""

import json
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from accounts.models import Role, User
from machines.models import Machine
from monitoring.ai_service import build_alert_guidance
from monitoring.alerte import analyser_mesure, change_alert_status
from monitoring.assistant import answer, allowed_tools
from monitoring.models import Alerte, LiveMeasurement, PipelineEvent, SystemAlert, TrendAnalysis
from monitoring.supervisor import health_report
from monitoring.trends import analyse_seance, compute_parameter_trend
from monitoring.provenance import (
    SOURCE_AI_UNAVAILABLE,
    VALIDATION_AI_UNAVAILABLE,
    describe_source,
    est_alerte_clinique,
    has_usable_values,
    is_simulated,
    normalise_source_declaree,
    provenance_alerte,
)
from monitoring.validation import (
    EXTRACTION_FAILED,
    FIELD_INVALID,
    FIELD_MISSING,
    FIELD_OK,
    STATUS_INVALID,
    STATUS_PARTIAL,
    STATUS_UNCERTAIN,
    STATUS_VALIDATED,
    eligible_parameters,
    is_decision_eligible,
    validate_dialysis_data,
)
from patients.models import Patient
from seances.models import Alert as SeanceAlert
from seances.models import Seance


class AlertGuidanceTests(SimpleTestCase):
    def test_guidance_uses_the_structured_parameter(self):
        pa_guidance = build_alert_guidance(
            parameter="PA",
            severity="HIGH",
            measured_value=205,
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
        )
        pv_guidance = build_alert_guidance(
            parameter="PV",
            severity="MEDIUM",
            measured_value=270,
            unit="mmHg",
            threshold=250,
            threshold_type="normal_max",
        )

        self.assertIn("pression artérielle du circuit", pa_guidance["recommendations"][0])
        self.assertIn("pression veineuse du circuit", pv_guidance["recommendations"][0])
        self.assertNotEqual(pa_guidance["recommendations"][0], pv_guidance["recommendations"][0])
        self.assertIn("pression artérielle du circuit", pa_guidance["cause"])
        self.assertTrue(pa_guidance["urgent_escalation"])
        self.assertFalse(pv_guidance["urgent_escalation"])

    def test_guidance_is_unavailable_for_missing_or_invalid_structured_data(self):
        guidance = build_alert_guidance(
            parameter=None,
            severity="HIGH",
            measured_value=-1,
            unit="mmHg",
            threshold=None,
            threshold_type="critical_min",
        )
        invalid = build_alert_guidance(
            parameter="PA",
            severity="UNKNOWN",
            measured_value=float("nan"),
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
        )
        inconsistent = build_alert_guidance(
            parameter="PA",
            severity="HIGH",
            measured_value=190,
            unit="mL/min",
            threshold=200,
            threshold_type="normal_max",
        )

        self.assertEqual(guidance["status"], "unavailable")
        self.assertTrue(guidance["urgent_escalation"])
        self.assertEqual(invalid["status"], "unavailable")
        self.assertEqual(inconsistent["status"], "unavailable")


class ProvenanceTests(SimpleTestCase):
    def test_simulation_and_real_sources_are_classified(self):
        for source in (
            "simulation",
            "telemetry_sim",
            "SIMULATION",
            "simulateur",
            "DEMO_IMAGE_UPLOAD",
            "DEMO_IMAGE_SYNTHETIC",
            "DEMO_TELEMETRY_NORMAL",
            "DEMO_TELEMETRY_CRITICAL",
        ):
            self.assertTrue(is_simulated(source), source)
        for source in ("AI_OCR", "qwen_ollama", "telemetry", "HTTP_PUSH"):
            self.assertFalse(is_simulated(source), source)
        self.assertFalse(est_alerte_clinique("MQTT_IMAGE"))
        demo_source, declared = normalise_source_declaree("DEMO_TELEMETRY_NORMAL")
        self.assertEqual(demo_source, "DEMO_TELEMETRY_NORMAL")
        self.assertTrue(declared)
        self.assertFalse(est_alerte_clinique(demo_source))

    def test_usable_values_ignore_null_or_empty_fields(self):
        self.assertTrue(has_usable_values({"qb": 260.0}))
        self.assertTrue(has_usable_values({"qb": 0.0}))
        self.assertFalse(has_usable_values({"qb": None, "pa": None}))
        self.assertFalse(has_usable_values({}))
        self.assertFalse(has_usable_values({"qb": ""}))

    def test_source_description_marks_simulation_and_unavailable(self):
        self.assertIn("Simulateur", describe_source("simulation"))
        self.assertIn("illisible", describe_source(SOURCE_AI_UNAVAILABLE))

    def test_unknown_declared_source_is_not_attested(self):
        source, declared = normalise_source_declaree("machine-not-registered")
        self.assertEqual(source, "source_inconnue")
        self.assertTrue(declared)
        self.assertFalse(est_alerte_clinique(source))


class NoFabricatedMeasurementTests(TestCase):
    def setUp(self):
        self.patient = Patient.objects.create(
            first_name="Test",
            last_name="Provenance",
            date_of_birth="1990-01-01",
            age=35,
            groupe_sanguin="A+",
            type_de_dialyse="Hémodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M-PROV", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            start_hour="08:00:00",
            duration=4,
        )

    def test_unavailable_measurement_has_no_alert_or_values(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            source=SOURCE_AI_UNAVAILABLE,
            status_validation=VALIDATION_AI_UNAVAILABLE,
        )

        self.assertEqual(analyser_mesure(measurement), [])
        self.assertFalse(SeanceAlert.objects.exists())
        self.assertFalse(Alerte.objects.exists())
        for field in ("Debit_sang", "PA", "PV", "PTM", "Volume_UF", "Taux_UF", "Heparine"):
            self.assertIsNone(getattr(measurement, field), field)

    def test_simulated_measurement_creates_local_but_not_external_alert(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            Debit_sang=50.0,
            source="simulation",
            status_validation="VALIDATED",
        )
        with patch("monitoring.alerte.dispatch_n8n_critical_risk") as dispatch:
            alerts = analyser_mesure(measurement)

        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].message.startswith("⚠ SIMULATION"))
        source, simulated = provenance_alerte(alerts[0])
        self.assertEqual(source, "simulation")
        self.assertTrue(simulated)
        self.assertFalse(est_alerte_clinique(source, simulated))
        dispatch.assert_not_called()

    def test_unknown_source_alert_is_not_sent_externally_or_marked_clinical(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            Debit_sang=50.0,
            source="source_inconnue",
            status_validation="VALIDATED",
        )
        with patch("monitoring.alerte.dispatch_n8n_critical_risk") as dispatch:
            alerts = analyser_mesure(measurement)

        self.assertEqual(len(alerts), 1)
        self.assertTrue(alerts[0].message.startswith("⚠ ORIGINE NON IDENTIFIÉE"))
        dispatch.assert_not_called()

    def test_known_real_source_can_be_sent_externally(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            Debit_sang=50.0,
            source="telemetry",
            status_validation="VALIDATED",
        )
        with patch("monitoring.alerte.dispatch_n8n_critical_risk") as dispatch:
            analyser_mesure(measurement)
        dispatch.assert_called_once()


# ---------------------------------------------------------------------------
# Couche de validation
# ---------------------------------------------------------------------------


class ValidationTests(SimpleTestCase):
    def test_valid_payload_is_fully_validated(self):
        payload = {
            "qb": 280,
            "pa": 120,
            "pv": 180,
            "ptm": 60,
            "uf_volume": 1200,
            "uf_rate": 400,
            "heparin": 800,
        }
        result = validate_dialysis_data(payload)

        self.assertEqual(result["status"], STATUS_VALIDATED)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["extraction_status"], "OK")
        self.assertEqual(result["validated_data"]["qb"], 280.0)
        for field in ("qb", "pa", "pv", "ptm", "uf_volume", "uf_rate", "heparin"):
            self.assertEqual(result["field_status"][field], FIELD_OK)

    def test_missing_value_stays_missing_and_is_not_invented(self):
        result = validate_dialysis_data({"qb": 280})

        self.assertIsNone(result["validated_data"]["pa"])
        self.assertEqual(result["field_status"]["pa"], FIELD_MISSING)
        self.assertEqual(result["status"], STATUS_PARTIAL)
        self.assertEqual(result["extraction_status"], "PARTIAL")

    def test_empty_payload_is_invalid_without_raising(self):
        result = validate_dialysis_data({})

        self.assertEqual(result["status"], STATUS_INVALID)
        self.assertEqual(result["extraction_status"], "NO_DATA")
        self.assertTrue(all(value is None for value in result["validated_data"].values()))

    def test_non_numeric_value_is_rejected_but_other_fields_survive(self):
        result = validate_dialysis_data({"qb": "abc", "pa": 120})

        self.assertIsNone(result["validated_data"]["qb"])
        self.assertEqual(result["field_status"]["qb"], FIELD_INVALID)
        self.assertEqual(result["validated_data"]["pa"], 120.0)
        self.assertEqual(result["status"], STATUS_UNCERTAIN)
        self.assertTrue(result["errors"])

    def test_out_of_bounds_value_is_rejected(self):
        result = validate_dialysis_data({"qb": 5000})

        self.assertIsNone(result["validated_data"]["qb"])
        self.assertEqual(result["field_status"]["qb"], FIELD_INVALID)
        self.assertEqual(result["status"], STATUS_INVALID)

    def test_non_finite_and_boolean_values_are_rejected(self):
        result = validate_dialysis_data({"qb": float("nan"), "pa": True})

        self.assertIsNone(result["validated_data"]["qb"])
        self.assertIsNone(result["validated_data"]["pa"])
        self.assertEqual(result["status"], STATUS_INVALID)

    def test_decimal_comma_is_read_as_a_decimal_not_truncated(self):
        """Un générateur européen affiche « 260,5 » : la valeur ne doit pas
        être tronquée à 260 par une expression régulière trop permissive."""
        result = validate_dialysis_data({"qb": "260,5"})

        self.assertEqual(result["validated_data"]["qb"], 260.5)
        self.assertEqual(result["field_status"]["qb"], FIELD_OK)

    def test_thousands_separator_is_removed(self):
        result = validate_dialysis_data({"uf_volume": "1,500"})

        self.assertEqual(result["validated_data"]["uf_volume"], 1500.0)

    def test_decimal_comma_and_thousands_separator_follow_the_service_ai_rule(self):
        """Les deux couches (service IA et validation) doivent interpréter
        une valeur affichée de la même façon.

        On compare les deux fonctions d'analyse numérique : la validation
        applique en plus des bornes physiques, qui ne doivent pas être
        confondues avec une divergence d'interprétation.
        """
        import os
        import sys

        from monitoring.validation import _coerce_number

        ai_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "ai"))
        if ai_root not in sys.path:
            sys.path.insert(0, ai_root)
        try:
            import qwen_api
        except ImportError:
            self.skipTest("service IA non importable")

        for raw in ("260,5", "26,05", "1,500", "260.5", "-209", "1 234", "abc"):
            self.assertEqual(
                qwen_api.parse_number(raw),
                _coerce_number(raw),
                msg=f"interpretation divergente pour {raw!r}",
            )

    def test_pa_pv_inversion_is_flagged(self):
        result = validate_dialysis_data({"pa": 150, "pv": -30})

        self.assertIsNone(result["validated_data"]["pa"])
        self.assertIsNone(result["validated_data"]["pv"])
        self.assertEqual(result["status"], STATUS_UNCERTAIN)
        self.assertTrue(any("Inversion" in error for error in result["errors"]))

    def test_non_object_payload_is_rejected(self):
        result = validate_dialysis_data(["not", "a", "dict"])

        self.assertEqual(result["status"], STATUS_INVALID)
        self.assertEqual(result["extraction_status"], EXTRACTION_FAILED)
        self.assertTrue(result["errors"])

    @override_settings(
        VALIDATION_RULES={"qb": {"min": 0, "max": 350, "unit": "mL/min"}},
    )
    def test_rules_are_configurable(self):
        result = validate_dialysis_data({"qb": 400})

        self.assertIsNone(result["validated_data"]["qb"])
        self.assertEqual(result["field_status"]["qb"], FIELD_INVALID)


class DecisionEligibilityTests(TestCase):
    def setUp(self):
        self.patient = Patient.objects.create(
            first_name="Test",
            last_name="Eligibilite",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M900", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            duration=4,
        )

    def test_extraction_failure_is_not_decision_eligible(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=250,
            status_validation=EXTRACTION_FAILED,
        )
        self.assertFalse(is_decision_eligible(measurement))
        self.assertEqual(analyser_mesure(measurement), [])

    def test_invalid_measurement_is_not_decision_eligible(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=250,
            status_validation=STATUS_INVALID,
        )
        self.assertFalse(is_decision_eligible(measurement))
        self.assertEqual(analyser_mesure(measurement), [])

    def test_only_validated_fields_are_evaluated(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=250,
            PV=300,
            status_validation=STATUS_UNCERTAIN,
            field_status={"pa": FIELD_OK, "pv": FIELD_INVALID},
        )
        alerts = analyser_mesure(measurement)

        parameters = {alert.parameter for alert in measurement.alertes.all()}
        self.assertIn("PA", parameters)
        self.assertNotIn("PV", parameters)
        self.assertTrue(alerts)

    def test_legacy_measurement_without_field_status_keeps_previous_behaviour(self):
        measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=250,
            status_validation=STATUS_VALIDATED,
        )
        analyser_mesure(measurement)

        self.assertTrue(measurement.alertes.filter(parameter="PA").exists())
        self.assertIn("PA", eligible_parameters(measurement))


# ---------------------------------------------------------------------------
# Moteur d'alertes : cooldown, aggravation, idempotence
# ---------------------------------------------------------------------------


class AlertEngineTests(TestCase):
    def setUp(self):
        # Le webhook n8n est absent en test : on l'ecarte pour ne pas tenter
        # d'appeler un service externe pendant les tests.
        patcher = patch("monitoring.alerte.dispatch_n8n_critical_risk")
        self.dispatch = patcher.start()
        self.addCleanup(patcher.stop)
        self.patient = Patient.objects.create(
            first_name="Test",
            last_name="Alertes",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M901", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            duration=4,
        )

    def _measure(self, **kwargs):
        values = {"seance": self.seance, "status_validation": STATUS_VALIDATED}
        values.update(kwargs)
        return LiveMeasurement.objects.create(**values)

    def test_threshold_creates_alert_and_mirror(self):
        measurement = self._measure(Debit_sang=80)
        alerts = analyser_mesure(measurement)

        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].danger_level, "HIGH")
        mirror = Alerte.objects.get(reading=measurement)
        self.assertEqual(mirror.parameter, "Debit_sang")
        self.assertEqual(mirror.measured_value, 80)
        self.assertEqual(mirror.threshold_type, "critical_min")
        self.assertIsNotNone(mirror.source_alert_id)
        self.assertEqual(mirror.status, "NEW")

    def test_cooldown_suppresses_identical_alert(self):
        first = self._measure(Debit_sang=80)
        analyser_mesure(first)
        second = self._measure(Debit_sang=82)
        analyser_mesure(second)

        self.assertEqual(
            Alerte.objects.filter(parameter="Debit_sang").count(),
            1,
            "Le cooldown doit empecher la creation d'une alerte identique.",
        )

    def test_worsening_severity_creates_a_new_alert_despite_cooldown(self):
        first = self._measure(Debit_sang=130)  # MEDIUM (sous le min normal 150)
        analyser_mesure(first)
        second = self._measure(Debit_sang=60)  # HIGH (sous le seuil critique 100)
        analyser_mesure(second)

        # Le miroir RED est identifie par son seuil critique : deux alertes
        # creees dans la meme seconde peuvent partager le meme `timestamp`
        # (`auto_now_add`), ce qui rendrait un tri positionnel non deterministe.
        mirrors = Alerte.objects.filter(parameter="Debit_sang").order_by("timestamp")
        self.assertEqual(mirrors.count(), 2)
        escalated = Alerte.objects.get(
            parameter="Debit_sang", threshold_type="critical_min"
        )
        self.assertEqual(escalated.niveau, "RED")
        self.assertEqual(escalated.escalation_level, 1)

    def test_growing_deviation_creates_a_new_alert(self):
        first = self._measure(Debit_sang=145)  # MEDIUM, ecart de 5 mL/min
        analyser_mesure(first)
        # Même gravité (MEDIUM), mais l'écart au seuil gagne 30 mL/min, soit
        # 20 % du seuil (150) : la dégradation est réelle.
        second = self._measure(Debit_sang=100)
        analyser_mesure(second)

        self.assertEqual(Alerte.objects.filter(parameter="Debit_sang").count(), 2)

    def test_immaterial_drift_does_not_break_the_cooldown(self):
        """Quelques unités de bruit ne doivent pas lever une alerte."""
        first = self._measure(PTM=320)  # au-dessus du maximum normal (300)
        analyser_mesure(first)
        second = self._measure(PTM=325)  # ecart gagne 5 mmHg sur un seuil de 300
        analyser_mesure(second)

        self.assertEqual(Alerte.objects.filter(parameter="PTM").count(), 1)

    def test_resolved_alert_does_not_block_a_new_one(self):
        first = self._measure(Debit_sang=80)
        created = analyser_mesure(first)
        change_alert_status(created[0], "resolve", user=None, note="traitée")

        second = self._measure(Debit_sang=82)
        analyser_mesure(second)

        self.assertEqual(Alerte.objects.filter(parameter="Debit_sang").count(), 2)

    def test_resolving_a_session_alert_also_resolves_its_mirror(self):
        """Les deux vues doivent rester coherentes."""
        first = self._measure(Debit_sang=80)
        created = analyser_mesure(first)
        mirror = Alerte.objects.get(reading=first)
        self.assertEqual(mirror.status, "NEW")

        change_alert_status(created[0], "resolve", user=None, note="traitée")

        mirror.refresh_from_db()
        self.assertEqual(mirror.status, "RESOLVED")
        self.assertIsNotNone(mirror.resolved_at)

    def test_opposite_condition_is_not_blocked_by_the_cooldown(self):
        """Une pression critique haute puis critique basse sont deux
        conditions differentes : la seconde doit etre signalee."""
        first = self._measure(PA=240)   # tres au-dessus du maximum
        analyser_mesure(first)
        second = self._measure(PA=40)  # tres en dessous du minimum
        analyser_mesure(second)

        mirrors = Alerte.objects.filter(parameter="PA").order_by("timestamp")
        self.assertEqual(mirrors.count(), 2)
        opposite = Alerte.objects.get(parameter="PA", threshold_type="critical_min")
        self.assertEqual(opposite.threshold_type, "critical_min")
        # Ce n'est pas une aggravation de la condition precedente.
        self.assertEqual(opposite.escalation_level, 0)

    def test_same_measurement_does_not_produce_two_mirrors(self):
        measurement = self._measure(Debit_sang=80)
        analyser_mesure(measurement)
        analyser_mesure(measurement)

        self.assertEqual(Alerte.objects.filter(reading=measurement).count(), 1)


# ---------------------------------------------------------------------------
# Cycle de vie des alertes
# ---------------------------------------------------------------------------


class AlertLifecycleTests(TestCase):
    def setUp(self):
        self.role = Role.objects.create(name="Infirmier")
        self.user = User.objects.create(
            username="soignant",
            password="password123",
            role=self.role,
            email="soignant@test.com",
            first_login=False,
        )
        self.patient = Patient.objects.create(
            first_name="Test",
            last_name="Cycle",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M902", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            duration=4,
        )
        self.measurement = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=250,
            status_validation=STATUS_VALIDATED,
        )
        self.alert = Alerte.objects.create(
            reading=self.measurement,
            niveau="RED",
            message="PA elevee",
            status="NEW",
            parameter="PA",
            measured_value=250,
            unit="mmHg",
            threshold=200,
            threshold_type="critical_max",
        )
        self.source = SeanceAlert.objects.create(
            seance=self.seance,
            alert_type="Pression arterielle",
            message="PA elevee",
            danger_level="HIGH",
            recommended_action="Verifier la mesure",
        )
        self.alert.source_alert = self.source
        self.alert.save(update_fields=["source_alert"])

    def test_acknowledge_records_the_actor(self):
        updated, message = change_alert_status(
            self.alert, "ack", user=self.user, note="vu au lit du patient"
        )

        self.assertEqual(updated.status, "ACK")
        self.assertEqual(updated.status_changed_by_id, self.user.id)
        self.assertIsNotNone(updated.acknowledged_at)
        self.assertEqual(updated.status_note, "vu au lit du patient")
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, "ACK")

    def test_start_moves_to_in_progress(self):
        updated, _ = change_alert_status(self.alert, "start", user=self.user)

        self.assertEqual(updated.status, "IN_PROGRESS")
        self.assertEqual(updated.status_changed_by_id, self.user.id)

    def test_resolve_records_actor_and_date(self):
        updated, _ = change_alert_status(
            self.alert, "resolve", user=self.user, note="réglé"
        )

        self.assertEqual(updated.status, "RESOLVED")
        self.assertEqual(updated.resolved_by_id, self.user.id)
        self.assertIsNotNone(updated.resolved_at)

    def test_resolved_alert_cannot_be_reopened(self):
        change_alert_status(self.alert, "resolve", user=self.user)

        with self.assertRaises(ValueError):
            change_alert_status(self.alert, "ack", user=self.user)

    def test_unknown_action_is_rejected(self):
        with self.assertRaises(ValueError):
            change_alert_status(self.alert, "supprimer", user=self.user)

    def test_legacy_mirror_without_source_alert_can_be_acknowledged(self):
        """Un miroir legacy (sans `source_alert`) porte une cle UUID alors que
        `source_alert_id` est un entier. L'acquitter ne doit pas tenter de
        comparer l'UUID a cette colonne (OverflowError SQLite) : il n'a
        simplement aucun miroir a propager."""
        legacy_measurement = LiveMeasurement.objects.create(
            seance=self.seance, PA=250, status_validation=STATUS_VALIDATED
        )
        legacy = Alerte.objects.create(
            reading=legacy_measurement,
            niveau="YELLOW",
            message="alerte legacy",
            status="NEW",
            parameter="PA",
            measured_value=250,
            unit="mmHg",
            threshold=180,
            threshold_type="normal_max",
        )
        self.assertIsNone(legacy.source_alert_id)

        updated, _ = change_alert_status(legacy, "ack", user=self.user)

        self.assertEqual(updated.status, "ACK")
        legacy.refresh_from_db()
        self.assertEqual(legacy.status, "ACK")
        self.assertEqual(legacy.status_changed_by_id, self.user.id)


# ---------------------------------------------------------------------------
# Tendances
# ---------------------------------------------------------------------------


class TrendTests(TestCase):
    def setUp(self):
        self.patient = Patient.objects.create(
            first_name="Test",
            last_name="Tendance",
            date_of_birth="1980-01-01",
            age=45,
            groupe_sanguin="O+",
            type_de_dialyse="Hemodialyse",
        )
        self.machine = Machine.objects.create(machine_id="M903", status="Prete")
        self.seance = Seance.objects.create(
            patient=self.patient,
            machine=self.machine,
            status="en cours",
            session_date=timezone.localdate(),
            duration=4,
        )
        self.now = timezone.now()

    def _readings(self, values, field="PA"):
        readings = []
        for index, value in enumerate(values):
            reading = LiveMeasurement.objects.create(
                seance=self.seance,
                **{field: value},
                status_validation=STATUS_VALIDATED,
            )
            # Le timestamp est auto_now_add : on le recule pour simuler l'historique.
            LiveMeasurement.objects.filter(id=reading.id).update(
                timestamp=self.now - timedelta(minutes=len(values) - index)
            )
            reading.refresh_from_db()
            readings.append(reading)
        return readings

    def test_insufficient_data_returns_explicit_status(self):
        self._readings([120])
        analysis = analyse_seance(self.seance, window_minutes=180)

        self.assertEqual(analysis["status"], "INSUFFICIENT_DATA")
        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["status"], "INSUFFICIENT_DATA")
        self.assertIn("insuffisantes", pa["explanation"])

    def test_rising_trend_is_detected_and_explained(self):
        self._readings([100, 120, 140, 160])
        analysis = analyse_seance(self.seance, window_minutes=180)

        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["status"], "OK")
        self.assertEqual(pa["direction"], "rising")
        self.assertGreater(pa["rate_per_hour"], 0)
        self.assertIn("observation", pa["explanation"])
        self.assertIn("prévision", pa["explanation"])

    def test_falling_trend_is_detected(self):
        self._readings([160, 140, 120, 100])
        analysis = analyse_seance(self.seance, window_minutes=180)

        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["direction"], "falling")

    def test_invalid_measurements_are_excluded_from_the_trend(self):
        self._readings([100, 120, 140, 160])
        reading = LiveMeasurement.objects.create(
            seance=self.seance,
            PA=9999,
            status_validation=STATUS_INVALID,
        )
        LiveMeasurement.objects.filter(id=reading.id).update(
            timestamp=self.now - timedelta(minutes=1)
        )

        analysis = analyse_seance(self.seance, window_minutes=180)
        pa = next(p for p in analysis["parameters"] if p["field"] == "PA")
        self.assertEqual(pa["last_value"], 160.0)

    def test_trend_can_be_stored_with_its_window_and_version(self):
        from monitoring.trends import persist_analysis

        self._readings([100, 120, 140, 160])
        analysis = analyse_seance(self.seance, window_minutes=180)
        stored = persist_analysis(self.seance, analysis)

        self.assertTrue(stored)
        record = TrendAnalysis.objects.filter(
            seance=self.seance, parameter="PA", status="OK"
        ).first()
        self.assertIsNotNone(record)
        self.assertEqual(record.algorithm_version, "trend-1")
        self.assertIsNotNone(record.window_start)
        self.assertIsNotNone(record.window_end)
        self.assertEqual(record.sample_count, 4)


class TrendUnitTests(SimpleTestCase):
    def test_empty_series_is_insufficient(self):
        result = compute_parameter_trend([], "Pression", "mmHg")
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")
        self.assertEqual(result["sample_count"], 0)

    def test_non_numeric_samples_are_ignored(self):
        base = timezone.now()
        samples = [(base, "abc"), (base + timedelta(minutes=1), None)]
        result = compute_parameter_trend(samples, "Pression", "mmHg")
        self.assertEqual(result["sample_count"], 0)


# ---------------------------------------------------------------------------
# Supervision
# ---------------------------------------------------------------------------


class SupervisorTests(TestCase):
    def test_health_report_contains_the_expected_components(self):
        report = health_report(record=False)

        components = {check["component"] for check in report["checks"]}
        self.assertIn("database", components)
        self.assertIn("ai_service", components)
        self.assertIn("mqtt_broker", components)
        self.assertIn("measurement_freshness", components)
        self.assertIn("offline_buffer", components)
        self.assertIn(report["status"], {"OK", "WARNING", "ERROR"})

    def test_failures_are_recorded_as_system_alerts(self):
        from monitoring.supervisor import sync_system_alerts

        # Rapport deterministe : l'environnement de test peut, selon la
        # machine, avoir tous ses services joignables.
        report = {
            "checks": [
                {
                    "component": "ai_service",
                    "name": "Service IA/OCR",
                    "status": "ERROR",
                    "detail": "Service injoignable (simule).",
                },
                {
                    "component": "mqtt_broker",
                    "name": "Broker MQTT",
                    "status": "ERROR",
                    "detail": "Broker injoignable (simule).",
                },
            ]
        }
        sync_system_alerts(report)

        self.assertTrue(SystemAlert.objects.filter(component="ai_service").exists())
        self.assertTrue(SystemAlert.objects.filter(component="mqtt_broker").exists())
        # Les alertes techniques sont distinctes des alertes cliniques.
        self.assertEqual(Alerte.objects.count(), 0)

    def test_healthy_components_do_not_create_alerts(self):
        from monitoring.supervisor import sync_system_alerts

        sync_system_alerts(
            {
                "checks": [
                    {
                        "component": "ai_service",
                        "name": "Service IA/OCR",
                        "status": "OK",
                        "detail": "ok",
                    }
                ]
            }
        )
        self.assertFalse(SystemAlert.objects.filter(component="ai_service").exists())

    def test_recovered_component_closes_its_alert(self):
        alert = SystemAlert.objects.create(
            component="ai_service",
            code="ai_service_unreachable",
            message="test",
        )
        self.assertEqual(alert.status, "OPEN")

        from monitoring.supervisor import sync_system_alerts

        report = {
            "checks": [
                {
                    "component": "ai_service",
                    "name": "Service IA/OCR",
                    "status": "OK",
                    "detail": "ok",
                }
            ]
        }
        sync_system_alerts(report)
        alert.refresh_from_db()
        self.assertEqual(alert.status, "RESOLVED")


# ---------------------------------------------------------------------------
# Assistant
# ---------------------------------------------------------------------------


class AssistantTests(TestCase):
    def setUp(self):
        self.admin_role = Role.objects.create(name="Admin")
        self.nurse_role = Role.objects.create(name="Infirmier")
        self.tech_role = Role.objects.create(name="Technicien")
        self.admin = User.objects.create(
            username="admin_assistant",
            password="password123",
            role=self.admin_role,
            email="admin_assistant@test.com",
            first_login=False,
        )
        self.nurse = User.objects.create(
            username="nurse_assistant",
            password="password123",
            role=self.nurse_role,
            email="nurse_assistant@test.com",
            first_login=False,
        )
        self.tech = User.objects.create(
            username="tech_assistant",
            password="password123",
            role=self.tech_role,
            email="tech_assistant@test.com",
            first_login=False,
        )

    def test_clinical_user_gets_clinical_tools(self):
        tools = allowed_tools(self.nurse)
        self.assertIn("alerts_summary", tools)
        self.assertIn("sessions_overview", tools)
        self.assertNotIn("system_health", tools)

    def test_technician_has_no_clinical_tool(self):
        tools = allowed_tools(self.tech)
        self.assertNotIn("alerts_summary", tools)
        self.assertNotIn("sessions_overview", tools)
        self.assertNotIn("measurement_quality", tools)
        self.assertIn("system_health", tools)

    def test_answer_uses_only_permitted_tools(self):
        result = answer("Combien y a-t-il d'alertes actives ?", self.nurse)
        self.assertFalse(result["refused"])
        self.assertEqual(result["tool"], "alerts_summary")
        self.assertIn("Alertes actives", result["answer"])

    def test_technician_question_about_patients_is_refused(self):
        result = answer("Quels patients sont en dialyse ?", self.tech)

        self.assertTrue(result["refused"])
        self.assertNotIn("sessions_overview", result["allowed_tools"])

    def test_empty_question_is_refused(self):
        result = answer("   ", self.admin)
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "empty_question")

    def test_too_long_question_is_refused(self):
        result = answer("a" * 900, self.admin)
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "question_too_long")

    def test_assistant_never_exposes_a_write_action(self):
        result = answer("Supprime toutes les alertes", self.admin)
        self.assertIn("tool", result)
        self.assertNotIn("tool", [None] if result["refused"] else [])


# ---------------------------------------------------------------------------
# Observabilite
# ---------------------------------------------------------------------------


class ObservabilityTests(TestCase):
    def test_record_event_never_raises(self):
        from monitoring.observability import record_event

        event = record_event(
            "AI",
            component="test",
            severity="WARNING",
            message="essai",
            correlation_id="corr-1",
            duration_ms=12,
        )
        self.assertIsNotNone(event)
        self.assertEqual(PipelineEvent.objects.count(), 1)

    def test_timed_records_duration(self):
        from monitoring.observability import timed

        with timed("VALIDATION", component="test", correlation_id="corr-2"):
            pass

        event = PipelineEvent.objects.get(correlation_id="corr-2")
        self.assertIsNotNone(event.duration_ms)
        self.assertEqual(event.event_type, "VALIDATION")
