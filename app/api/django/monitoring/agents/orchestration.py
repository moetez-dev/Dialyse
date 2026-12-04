"""
monitoring/agents/orchestration.py
----------------------------------
Orchestration de bout en bout des six agents sur des données réelles.

Ce module sert de point d'entrée unique pour :
  * les tests d'intégration des agents ;
  * la commande `manage.py agents_status --run-pipeline` ;
  * un branchement optionnel du listener MQTT (enrichissement non bloquant).

Il ne duplique aucune règle : validation, détection, analyse, conseil et
notification restent délégués aux modules existants via les agents.
"""

from __future__ import annotations

from monitoring.agents.base import STATUS_DEGRADED, STATUS_FAILED, STATUS_OK


def raw_data_from_measurement(measurement) -> dict:
    """Reconstruit une charge utile canonique depuis une mesure persistée.

    Utilisé pour rejouer l'agent de validation sur une mesure existante
    (audit, tests). Aucune valeur n'est inventée : les champs absents restent
    `None`.
    """
    return {
        "qb": getattr(measurement, "Debit_sang", None),
        "pa": getattr(measurement, "PA", None),
        "pv": getattr(measurement, "PV", None),
        "ptm": getattr(measurement, "PTM", None),
        "uf_volume": getattr(measurement, "Volume_UF", None),
        "uf_rate": getattr(measurement, "Taux_UF", None),
        "heparin": getattr(measurement, "Heparine", None),
    }


def run_full_pipeline(
    measurement,
    *,
    raw_data: dict | None = None,
    analyze_alerts: bool = True,
    generate_advice: bool = True,
    notify: bool = True,
    use_ai: bool = True,
    correlation_id: str | None = None,
) -> dict:
    """Exécute validation → détection → analyse → conseil → notification.

    Retourne un dictionnaire avec le résultat de chaque étape et un statut
    global. Aucun agent ne lève : les échecs sont rapportés.
    """
    from monitoring.agents.advice_generation import AdviceGenerationAgent
    from monitoring.agents.measurement_validation import MeasurementValidationAgent
    from monitoring.agents.registry import run_workflow

    data = raw_data if raw_data is not None else raw_data_from_measurement(measurement)
    validation = MeasurementValidationAgent().run(
        data=data, correlation_id=correlation_id
    )

    supervision = run_workflow(
        measurement=measurement,
        analyze_alerts=analyze_alerts,
        advise=generate_advice,
        notify=notify,
        use_ai=use_ai,
        correlation_id=correlation_id,
    )

    advice_on_measurement = None
    # Si aucune alerte n'a été analysée, exécuter quand même l'agent de
    # conseil sur la mesure permet de prouver son intégration de bout en bout.
    if generate_advice and not (supervision.output or {}).get("counts", {}).get("advised"):
        advice_on_measurement = AdviceGenerationAgent().run(
            measurement=data, use_ai=use_ai, correlation_id=correlation_id
        )

    statuses = [validation.status, supervision.status]
    if advice_on_measurement is not None:
        statuses.append(advice_on_measurement.status)

    if STATUS_FAILED in statuses:
        overall = STATUS_FAILED
    elif STATUS_DEGRADED in statuses:
        overall = STATUS_DEGRADED
    else:
        overall = STATUS_OK

    return {
        "status": overall,
        "validation": validation.as_dict(),
        "supervision": supervision.as_dict(),
        "advice_on_measurement": (
            advice_on_measurement.as_dict() if advice_on_measurement else None
        ),
        "agents_executed": [
            "measurement_validation",
            "alert_detection",
            "alert_analysis" if analyze_alerts else None,
            "advice_generation" if generate_advice else None,
            "alert_supervisor",
            "notification" if notify else None,
        ],
    }


def run_alert_workflow(measurement, *, analyze=False, notify=True, use_ai=True, correlation_id=None):
    """Branchement léger pour le listener MQTT : superviseur seul.

    L'enrichissement IA est désactivé par défaut (`analyze=False`) afin de
    ne jamais retarder l'ingestion d'une mesure.
    """
    from monitoring.agents.registry import run_workflow

    return run_workflow(
        measurement=measurement,
        analyze_alerts=analyze,
        advise=analyze,
        notify=notify,
        use_ai=use_ai,
        correlation_id=correlation_id,
    )
