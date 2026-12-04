"""
monitoring/agents/alert_detection.py
------------------------------------
Agent 2 — AlertDetectionAgent.

Rôle : détecter les anomalies et valeurs critiques d'une mesure déjà validée
et persistée. Délègue au moteur déterministe `monitoring.alerte.analyser_mesure`
(seuils de séance, cooldown, escalade, idempotence, cycle de vie).

L'agent n'accepte QUE des `LiveMeasurement` persistées : une alerte clinique
doit toujours pointer vers une mesure traçable. Si seule une charge utile
brute est fournie, l'appelant doit d'abord la valider puis la persister via le
pipeline normal (`mqtt_listener` ou `monitoring.orchestration`).
"""

from monitoring.agents.base import (
    STATUS_DEGRADED,
    STATUS_OK,
    STATUS_SKIPPED,
    BaseAgent,
)


def _serialise_alert(alert) -> dict:
    return {
        "id": str(getattr(alert, "id", "")),
        "seance_id": str(getattr(alert, "seance_id", "")),
        "alert_type": getattr(alert, "alert_type", None),
        "message": getattr(alert, "message", None),
        "danger_level": getattr(alert, "danger_level", None),
        "recommended_action": getattr(alert, "recommended_action", None),
        "status": getattr(alert, "status", None),
        "escalation_level": getattr(alert, "escalation_level", 0),
        "timestamp": getattr(alert, "timestamp", None).isoformat()
        if getattr(alert, "timestamp", None)
        else None,
    }


class AlertDetectionAgent(BaseAgent):
    name = "alert_detection"
    label = "Détection des alertes"
    description = (
        "Compare une mesure validée aux seuils de sa séance, applique le "
        "cooldown et l'escalade, crée des alertes structurées et traçables."
    )
    version = "1.0.0"
    requires = ("monitoring.alerte", "monitoring.models")

    def execute(self, *, correlation_id=None, measurement=None, measurement_id=None, **kwargs):
        from monitoring.alerte import analyser_mesure
        from monitoring.models import LiveMeasurement

        if measurement is None:
            if not measurement_id:
                return self.result(
                    correlation_id=correlation_id,
                    status=STATUS_SKIPPED,
                    output={"count": 0, "alerts": []},
                    warnings=[
                        "Aucune mesure fournie : fournir `measurement` ou `measurement_id`."
                    ],
                    error="measurement manquant",
                    error_code="missing_measurement",
                )
            try:
                measurement = LiveMeasurement.objects.select_related(
                    "seance", "seance__patient", "seance__machine"
                ).get(id=measurement_id)
            except Exception as exc:
                return self.result(
                    correlation_id=correlation_id,
                    status=STATUS_SKIPPED,
                    output={"count": 0, "alerts": []},
                    warnings=[f"Mesure introuvable ({type(exc).__name__})."],
                    error=f"{type(exc).__name__}: {exc}",
                    error_code="measurement_not_found",
                )

        if getattr(measurement, "pk", None) is None:
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_SKIPPED,
                output={"count": 0, "alerts": []},
                warnings=[
                    "La mesure n'est pas persistée : une alerte doit référencer "
                    "une mesure enregistrée."
                ],
                error="mesure non persistée",
                error_code="unsaved_measurement",
            )

        alerts = analyser_mesure(measurement) or []
        serialised = [_serialise_alert(alert) for alert in alerts]
        eligible = (getattr(measurement, "status_validation", "") or "").upper() not in (
            "INVALID",
            "EXTRACTION_FAILED",
            "",
        )
        warnings = []
        if not eligible:
            warnings.append(
                "Mesure non éligible à une décision clinique : aucune alerte évaluée."
            )

        return self.result(
            correlation_id=correlation_id,
            status=STATUS_OK if eligible else STATUS_DEGRADED,
            output={
                "measurement_id": str(getattr(measurement, "pk", "")),
                "seance_id": str(getattr(measurement, "seance_id", "")),
                "validation_status": getattr(measurement, "status_validation", None),
                "decision_eligible": eligible,
                "count": len(serialised),
                "alerts": serialised,
            },
            warnings=warnings,
            input_summary={
                "measurement_id": str(getattr(measurement, "pk", "")),
                "seance_id": str(getattr(measurement, "seance_id", "")),
            },
        )
