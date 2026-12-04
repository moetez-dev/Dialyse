import os
from unittest import skipUnless

from django.test import TestCase

from machines.models import Machine
from monitoring.alerte import analyser_mesure
from monitoring.models import LiveMeasurement, NotificationOutbox, PipelineEvent
from patients.models import Patient
from seances.models import Seance


@skipUnless(
    os.environ.get("RUN_N8N_INTEGRATION_TESTS") == "1",
    "Set RUN_N8N_INTEGRATION_TESTS=1 to run against a live n8n service.",
)
class N8nCriticalRiskIntegrationTests(TestCase):
    def test_synthetic_alert_is_delivered_by_the_django_outbox(self):
        patient = Patient.objects.create(
            first_name="Synthetic",
            last_name="QA",
            date_of_birth="1980-01-01",
            age=45,
        )
        machine = Machine.objects.create(machine_id="QA-N8N-SYNTHETIC", status="Prete")
        seance = Seance.objects.create(
            patient=patient,
            machine=machine,
            status="en cours",
        )
        measurement = LiveMeasurement.objects.create(
            seance=seance,
            PA=220,
            # Synthetic test-db fixture representing an OCR result.
            source="AI_OCR",
            status_validation="VALIDATED",
        )

        alerts = analyser_mesure(measurement)

        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        row = NotificationOutbox.objects.get(alert=alert, channel="n8n")
        self.assertEqual(row.status, "SENT")
        self.assertTrue(
            PipelineEvent.objects.filter(
                event_type="NOTIFICATION",
                component="n8n",
                details__alert_id=str(alert.pk),
            ).exists()
        )
