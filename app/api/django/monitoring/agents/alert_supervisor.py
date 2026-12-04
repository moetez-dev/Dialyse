"""
monitoring/agents/alert_supervisor.py
-------------------------------------
Agent 5 — AlertSupervisorAgent.

Rôle : coordonner le workflow d'alerte et vérifier l'ordre d'exécution :

    détection → analyse (optionnelle) → conseil (optionnel) → notification

Responsabilités :
  * dédupliquer les alertes d'un même passage (un identifiant = une analyse) ;
  * agréger les résultats et les erreurs des autres agents ;
  * ne jamais masquer un échec : si une étape échoue, le statut du workflow
    est `DEGRADED` ou `FAILED` et l'erreur est conservée ;
  * ne pas bloquer sur l'IA : l'enrichissement (analyse/conseil) est
    optionnel et désactivé par défaut pour ne pas retarder l'ingestion.

L'agent ne crée aucune alerte lui-même : il délègue à l'agent de détection,
qui applique les seuils déterministes existants.
"""

from monitoring.agents.base import (
    HEALTH_ERROR,
    HEALTH_OK,
    HEALTH_WARNING,
    STATUS_DEGRADED,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    BaseAgent,
)

WORKFLOW_ORDER = [
    "alert_detection",
    "alert_analysis",
    "advice_generation",
    "notification",
]


class AlertSupervisorAgent(BaseAgent):
    name = "alert_supervisor"
    label = "Superviseur des alertes"
    description = (
        "Coordonne la détection, l'analyse, le conseil et la notification ; "
        "déduplique les alertes, agrège les résultats et garantit l'ordre."
    )
    version = "1.0.0"
    requires = ("monitoring.alerte", "monitoring.notifications")

    def execute(
        self,
        *,
        correlation_id=None,
        measurement=None,
        measurement_id=None,
        analyze_alerts=False,
        advise=True,
        notify=True,
        use_ai=True,
        notification_limit=50,
        **kwargs,
    ):
        from monitoring.agents.alert_detection import AlertDetectionAgent
        from monitoring.agents.alert_analysis import AlertAnalysisAgent
        from monitoring.agents.advice_generation import AdviceGenerationAgent
        from monitoring.agents.notification import NotificationAgent

        stages = {}

        # 1. Détection (déterministe, toujours en premier).
        detection = AlertDetectionAgent().run(
            measurement=measurement,
            measurement_id=measurement_id,
            correlation_id=correlation_id,
        )
        stages["alert_detection"] = detection.as_dict()

        if detection.status == STATUS_SKIPPED:
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_SKIPPED,
                output={
                    "workflow": "alert_supervision",
                    "order": WORKFLOW_ORDER,
                    "stages": stages,
                    "alerts": [],
                    "counts": {"detected": 0, "analyzed": 0, "advised": 0, "notified": 0},
                },
                warnings=list(detection.warnings),
                error=detection.error,
                error_code=detection.error_code,
            )

        raw_alerts = (detection.output or {}).get("alerts", []) or []
        # 2. Déduplication : un identifiant d'alerte = une seule analyse.
        seen = set()
        alerts = []
        for item in raw_alerts:
            alert_id = str(item.get("id") or "")
            if not alert_id or alert_id in seen:
                continue
            seen.add(alert_id)
            alerts.append(item)

        analyses = []
        advices = []
        warnings = list(detection.warnings)

        if analyze_alerts:
            for item in alerts:
                analysis = AlertAnalysisAgent().run(
                    alert_id=item["id"], correlation_id=correlation_id, use_ai=use_ai
                )
                analyses.append(analysis.as_dict())
                warnings.extend(analysis.warnings)
                if advise:
                    advice = AdviceGenerationAgent().run(
                        alert_id=item["id"],
                        correlation_id=correlation_id,
                        use_ai=use_ai,
                    )
                    advices.append(advice.as_dict())
                    warnings.extend(advice.warnings)
        stages["alert_analysis"] = analyses
        stages["advice_generation"] = advices

        # 3. Notification : la file durable est toujours vidée (idempotent).
        if notify:
            notification = NotificationAgent().run(
                process_pending=True,
                limit=notification_limit,
                correlation_id=correlation_id,
            )
            stages["notification"] = notification.as_dict()
            warnings.extend(notification.warnings)
            notified = int((notification.output or {}).get("sent", 0))
        else:
            stages["notification"] = {"status": STATUS_SKIPPED, "reason": "notify=False"}
            notified = 0

        # 4. Agrégation du statut.
        stage_statuses = [detection.status]
        stage_statuses += [a.get("status") for a in analyses]
        stage_statuses += [a.get("status") for a in advices]
        if notify:
            stage_statuses.append(stages["notification"].get("status"))

        if detection.status == STATUS_FAILED or STATUS_FAILED in stage_statuses:
            status = STATUS_FAILED
        elif STATUS_DEGRADED in stage_statuses or any(
            s == STATUS_SKIPPED for s in stage_statuses
        ):
            status = STATUS_DEGRADED
        else:
            status = STATUS_OK

        return self.result(
            correlation_id=correlation_id,
            status=status,
            output={
                "workflow": "alert_supervision",
                "order": WORKFLOW_ORDER,
                "measurement_id": (detection.output or {}).get("measurement_id"),
                "seance_id": (detection.output or {}).get("seance_id"),
                "alerts": alerts,
                "stages": stages,
                "counts": {
                    "detected": len(alerts),
                    "analyzed": len(analyses),
                    "advised": len(advices),
                    "notified": notified,
                },
            },
            warnings=warnings,
            input_summary={
                "measurement_id": str(
                    measurement_id or getattr(measurement, "pk", "") or ""
                ),
                "analyze_alerts": analyze_alerts,
                "notify": notify,
            },
        )

    # ------------------------------------------------------------------ #
    #  Santé agrégée                                                     #
    # ------------------------------------------------------------------ #
    def health(self):
        report = super().health()
        from monitoring.agents.alert_analysis import AlertAnalysisAgent
        from monitoring.agents.alert_detection import AlertDetectionAgent
        from monitoring.agents.advice_generation import AdviceGenerationAgent
        from monitoring.agents.measurement_validation import MeasurementValidationAgent
        from monitoring.agents.notification import NotificationAgent

        child_reports = []
        for agent in (
            MeasurementValidationAgent(),
            AlertDetectionAgent(),
            AlertAnalysisAgent(),
            AdviceGenerationAgent(),
            NotificationAgent(),
        ):
            try:
                child_reports.append(agent.health())
            except Exception as exc:
                child_reports.append(
                    {
                        "agent": agent.name,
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

        report["checks"].append(
            {
                "component": "child_agents",
                "status": (
                    HEALTH_ERROR
                    if any(c["status"] == HEALTH_ERROR for c in child_reports)
                    else HEALTH_WARNING
                    if any(c["status"] == HEALTH_WARNING for c in child_reports)
                    else HEALTH_OK
                ),
                "detail": ", ".join(f"{c['agent']}={c['status']}" for c in child_reports),
                "children": child_reports,
            }
        )
        if any(c["status"] == HEALTH_ERROR for c in child_reports):
            report["status"] = HEALTH_ERROR
        elif any(c["status"] == HEALTH_WARNING for c in child_reports) and report["status"] == HEALTH_OK:
            report["status"] = HEALTH_WARNING
        return report
