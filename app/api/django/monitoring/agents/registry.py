"""
monitoring/agents/registry.py
-----------------------------
Registre des six agents : découverte, exécution individuelle, santé agrégée.

Le registre est construit paresseusement (pas d'accès base à l'import) afin
de rester utilisable depuis les commandes de management, l'API et les tests
sans effet de bord.
"""

from __future__ import annotations

import logging

from monitoring.agents.base import (
    HEALTH_ERROR,
    HEALTH_OK,
    HEALTH_WARNING,
    STATUS_OK,
    BaseAgent,
)
from monitoring.agents.advice_generation import AdviceGenerationAgent
from monitoring.agents.alert_analysis import AlertAnalysisAgent
from monitoring.agents.alert_detection import AlertDetectionAgent
from monitoring.agents.alert_supervisor import AlertSupervisorAgent
from monitoring.agents.measurement_validation import MeasurementValidationAgent
from monitoring.agents.notification import NotificationAgent

logger = logging.getLogger(__name__)

_AGENT_CLASSES = (
    MeasurementValidationAgent,
    AlertDetectionAgent,
    AlertAnalysisAgent,
    AdviceGenerationAgent,
    AlertSupervisorAgent,
    NotificationAgent,
)

# Alias acceptés : nom de classe, nom fonctionnel, numéro d'ordre.
_ALIASES = {
    "measurementvalidationagent": "measurement_validation",
    "validation": "measurement_validation",
    "mesure_validation": "measurement_validation",
    "1": "measurement_validation",
    "alertdetectionagent": "alert_detection",
    "detection": "alert_detection",
    "alertes_detection": "alert_detection",
    "2": "alert_detection",
    "alertanalysisagent": "alert_analysis",
    "analysis": "alert_analysis",
    "analyse": "alert_analysis",
    "3": "alert_analysis",
    "advicegenerationagent": "advice_generation",
    "advice": "advice_generation",
    "conseil": "advice_generation",
    "4": "advice_generation",
    "alertsupervisoragent": "alert_supervisor",
    "supervisor": "alert_supervisor",
    "superviseur": "alert_supervisor",
    "5": "alert_supervisor",
    "notificationagent": "notification",
    "notifications": "notification",
    "6": "notification",
}

_instances: dict[str, BaseAgent] | None = None


def _build_instances() -> dict[str, BaseAgent]:
    return {cls.name: cls() for cls in _AGENT_CLASSES}


def get_instances() -> dict[str, BaseAgent]:
    global _instances
    if _instances is None:
        _instances = _build_instances()
    return _instances


def resolve_name(name: str) -> str | None:
    """Normalise un nom d'agent (insensible à la casse et aux séparateurs)."""
    if not name:
        return None
    key = str(name).strip().lower().replace("-", "_").replace(" ", "_")
    instances = get_instances()
    if key in instances:
        return key
    compact = key.replace("_", "")
    if compact in _ALIASES:
        return _ALIASES[compact]
    return None


def get_agent(name: str) -> BaseAgent:
    """Retourne une instance d'agent ou lève `KeyError`."""
    resolved = resolve_name(name)
    if resolved is None:
        raise KeyError(
            f"Agent inconnu : {name!r}. Disponibles : {', '.join(get_instances())}"
        )
    return get_instances()[resolved]


def list_agents() -> list[dict]:
    """Métadonnées des agents (ordre de déclaration)."""
    return [agent.describe() for agent in get_instances().values()]


def run_agent(name: str, **payload):
    """Exécute un agent par son nom. Ne lève pas pour une erreur d'agent."""
    return get_agent(name).run(**payload)


def health_report(record=True) -> dict:
    """Santé de chaque agent et statut global.

    Ne lève jamais : un composant indisponible est rapporté en `ERROR`.
    """
    results = []
    for agent in get_instances().values():
        try:
            results.append(agent.health())
        except Exception as exc:  # pragma: no cover - défense
            results.append(
                {
                    "agent": agent.name,
                    "label": agent.label,
                    "status": HEALTH_ERROR,
                    "checks": [
                        {
                            "component": agent.name,
                            "status": HEALTH_ERROR,
                            "detail": f"health() en échec ({type(exc).__name__})",
                        }
                    ],
                }
            )

    if any(item["status"] == HEALTH_ERROR for item in results):
        overall = HEALTH_ERROR
    elif any(item["status"] == HEALTH_WARNING for item in results):
        overall = HEALTH_WARNING
    else:
        overall = HEALTH_OK

    report = {
        "status": overall,
        "agents_total": len(results),
        "agents_ok": sum(1 for item in results if item["status"] == HEALTH_OK),
        "agents_warning": sum(
            1 for item in results if item["status"] == HEALTH_WARNING
        ),
        "agents_error": sum(1 for item in results if item["status"] == HEALTH_ERROR),
        "agents": results,
    }

    if record:
        try:
            from monitoring.observability import record_event

            record_event(
                "SUPERVISION",
                component="agent.registry",
                severity="INFO" if overall == HEALTH_OK else "WARNING",
                message=f"Santé des agents : {overall}",
                details={
                    "status": overall,
                    "agents": {
                        item["agent"]: item["status"] for item in results
                    },
                },
            )
        except Exception:
            logger.warning("Santé des agents non journalisée.")
    return report


def run_workflow(measurement=None, measurement_id=None, **kwargs):
    """Exécute le superviseur (workflow d'alerte complet)."""
    payload = dict(kwargs)
    if measurement is not None:
        payload["measurement"] = measurement
    if measurement_id is not None:
        payload["measurement_id"] = measurement_id
    return get_agent("alert_supervisor").run(**payload)
