"""
monitoring/agents/notification.py
---------------------------------
Agent 6 — NotificationAgent.

Rôle : livrer les notifications critiques (webhook n8n) via la file durable
`NotificationOutbox`.

Le comportement livré reste celui de `monitoring.notifications` :
  * une ligne unique par (alerte, canal) — contrainte base anti-doublon ;
  * réessais bornés avec back-off exponentiel ;
  * statut final `SENT` / `DEAD_LETTER` conservé ;
  * une alerte reste persistée et visible même si l'envoi échoue.

L'agent ajoute une API d'exécution structurée (`enqueue`, `run`) et un
contrôle de santé (URL configurée, base joignable).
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


class NotificationAgent(BaseAgent):
    name = "notification"
    label = "Notifications"
    description = (
        "Livre les notifications critiques par webhook, avec file durable, "
        "réessais bornés, anti-doublon et suivi de statut."
    )
    version = "1.0.0"
    requires = ("monitoring.notifications", "monitoring.models")

    # ------------------------------------------------------------------ #
    #  Mise en file                                                      #
    # ------------------------------------------------------------------ #
    def enqueue(self, alert):
        """Garantit une ligne de file pour l'alerte (sans doublon)."""
        from django.utils import timezone
        from monitoring.models import NotificationOutbox

        row, created = NotificationOutbox.objects.get_or_create(
            alert=alert,
            channel="n8n",
            defaults={"next_attempt_at": timezone.now()},
        )
        return row, created

    # ------------------------------------------------------------------ #
    #  Exécution                                                         #
    # ------------------------------------------------------------------ #
    def execute(self, *, correlation_id=None, alert=None, alert_id=None, process_pending=True, limit=50, **kwargs):
        from django.conf import settings

        row = None
        if alert is not None or alert_id:
            if alert is None:
                from seances.models import Alert as SeanceAlert

                try:
                    alert = SeanceAlert.objects.select_related(
                        "seance__patient", "seance__machine"
                    ).get(id=int(alert_id))
                except Exception as exc:
                    return self.result(
                        correlation_id=correlation_id,
                        status=STATUS_SKIPPED,
                        output={"sent": 0, "pending": 0, "skipped": 1},
                        warnings=[f"Alerte introuvable ({type(exc).__name__})."],
                        error=str(exc),
                        error_code="alert_not_found",
                    )
            row, created = self.enqueue(alert)
            # Une notification déjà livrée n'est jamais renvoyée.
            if row.status == "SENT":
                return self.result(
                    correlation_id=correlation_id,
                    status=STATUS_OK,
                    output={
                        "alert_id": str(alert.pk),
                        "status": "SENT",
                        "duplicate_prevented": True,
                        "sent": 0,
                        "pending": 0,
                    },
                    input_summary={"alert_id": str(alert.pk)},
                )

        if not process_pending:
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_OK,
                output={
                    "alert_id": str(getattr(alert, "pk", "") or ""),
                    "status": getattr(row, "status", "PENDING"),
                    "queued": True,
                    "sent": 0,
                    "pending": 0,
                },
                input_summary={"alert_id": str(getattr(alert, "pk", "") or "")},
            )

        from monitoring.notifications import MAX_ATTEMPTS, process_notification_outbox

        result = process_notification_outbox(limit=limit) or {}

        url_configured = bool(
            str(getattr(settings, "N8N_CRITICAL_RISK_WEBHOOK_URL", "") or "").strip()
        )
        warnings = []
        if not url_configured:
            warnings.append("Aucune URL de webhook configurée : envoi impossible.")
        dead = int(result.get("dead_letter", 0))
        retrying = int(result.get("retrying", 0))
        if dead:
            warnings.append(f"{dead} notification(s) en échec définitif (dead letter).")
        if retrying:
            warnings.append(f"{retrying} notification(s) seront réessayées.")

        status = STATUS_OK
        if dead:
            status = STATUS_FAILED
        elif retrying or not url_configured:
            status = STATUS_DEGRADED

        return self.result(
            correlation_id=correlation_id,
            status=status,
            output={
                "alert_id": str(getattr(alert, "pk", "") or ""),
                "delivery": result,
                "sent": int(result.get("sent", 0)),
                "retrying": retrying,
                "dead_letter": dead,
                "skipped": int(result.get("skipped", 0)),
                "max_attempts": MAX_ATTEMPTS,
                "webhook_configured": url_configured,
            },
            warnings=warnings,
            input_summary={
                "alert_id": str(getattr(alert, "pk", "") or ""),
                "limit": limit,
            },
        )

    # ------------------------------------------------------------------ #
    #  Santé                                                             #
    # ------------------------------------------------------------------ #
    def health(self):
        report = super().health()
        from django.conf import settings

        url = str(getattr(settings, "N8N_CRITICAL_RISK_WEBHOOK_URL", "") or "").strip()
        if url:
            report["checks"].append(
                {
                    "component": "n8n_webhook",
                    "status": HEALTH_OK,
                    "detail": "URL configurée (aucune sonde réseau synchrone).",
                }
            )
        else:
            report["checks"].append(
                {
                    "component": "n8n_webhook",
                    "status": HEALTH_WARNING,
                    "detail": "Aucune URL de webhook configurée.",
                }
            )
            if report["status"] == HEALTH_OK:
                report["status"] = HEALTH_WARNING

        # Une file durable doit être consultable, même vide.
        try:
            from monitoring.models import NotificationOutbox

            pending = NotificationOutbox.objects.filter(
                status__in=["PENDING", "RETRYING"]
            ).count()
            dead = NotificationOutbox.objects.filter(status="DEAD_LETTER").count()
            report["checks"].append(
                {
                    "component": "notification_outbox",
                    "status": HEALTH_WARNING if dead else HEALTH_OK,
                    "detail": f"{pending} en attente, {dead} en échec définitif.",
                }
            )
            if dead and report["status"] == HEALTH_OK:
                report["status"] = HEALTH_WARNING
        except Exception as exc:
            report["checks"].append(
                {
                    "component": "notification_outbox",
                    "status": HEALTH_ERROR,
                    "detail": f"file illisible ({type(exc).__name__})",
                }
            )
            report["status"] = HEALTH_ERROR
        return report
