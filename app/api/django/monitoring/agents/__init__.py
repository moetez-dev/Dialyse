"""
monitoring/agents
=================
Package des six agents de surveillance PFA-Dialyse.

| Ordre | Agent                    | Module                     | Responsabilité |
|---:|---------------------------|----------------------------|----------------|
| 1 | MeasurementValidationAgent | measurement_validation.py  | valider / normaliser les mesures |
| 2 | AlertDetectionAgent        | alert_detection.py         | seuils, cooldown, escalade |
| 3 | AlertAnalysisAgent         | alert_analysis.py          | explication FR + AR |
| 4 | AdviceGenerationAgent      | advice_generation.py       | conseil via IA + repli sûr |
| 5 | AlertSupervisorAgent       | alert_supervisor.py        | orchestration, dédup |
| 6 | NotificationAgent          | notification.py            | webhook, file, réessais |

Les agents enveloppent les modules existants (`monitoring.validation`,
`monitoring.alerte`, `monitoring.ai_service`, `monitoring.notifications`) et
n'ajoutent aucune règle clinique parallèle.

Découverte / exécution :

    from monitoring.agents import list_agents, run_agent
    list_agents()
    run_agent("measurement_validation", data={...})

Santé :

    from monitoring.agents import health_report
    health_report()
"""

from monitoring.agents.advice_generation import AdviceGenerationAgent
from monitoring.agents.alert_analysis import AlertAnalysisAgent
from monitoring.agents.alert_detection import AlertDetectionAgent
from monitoring.agents.alert_supervisor import AlertSupervisorAgent
from monitoring.agents.base import (
    AgentResult,
    BaseAgent,
    STATUS_DEGRADED,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
)
from monitoring.agents.measurement_validation import MeasurementValidationAgent
from monitoring.agents.notification import NotificationAgent
from monitoring.agents.orchestration import (
    raw_data_from_measurement,
    run_alert_workflow,
    run_full_pipeline,
)
from monitoring.agents.registry import (
    get_agent,
    health_report,
    list_agents,
    resolve_name,
    run_agent,
    run_workflow,
)

__all__ = [
    "AdviceGenerationAgent",
    "AlertAnalysisAgent",
    "AlertDetectionAgent",
    "AlertSupervisorAgent",
    "AgentResult",
    "BaseAgent",
    "MeasurementValidationAgent",
    "NotificationAgent",
    "STATUS_OK",
    "STATUS_DEGRADED",
    "STATUS_FAILED",
    "STATUS_SKIPPED",
    "get_agent",
    "health_report",
    "list_agents",
    "raw_data_from_measurement",
    "resolve_name",
    "run_agent",
    "run_alert_workflow",
    "run_full_pipeline",
    "run_workflow",
]
