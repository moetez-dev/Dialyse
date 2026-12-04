import requests
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from monitoring.models import NotificationOutbox
from seances.models import Alert

MAX_ATTEMPTS = 5


def _payload(alert):
    mirror = alert.measurement_alerts.order_by("-timestamp").first()
    measurement = mirror.reading if mirror else None
    seance = alert.seance
    return {
        "machine_id": getattr(seance.machine, "machine_id", None) if seance.machine else None,
        "seance_id": str(seance.id),
        "patient_id": str(seance.patient.id) if seance.patient else None,
        "parameter": alert.alert_type,
        "danger_level": alert.danger_level,
        "message": alert.message,
        "recommended_action": alert.recommended_action,
        "timestamp": alert.timestamp.isoformat() if alert.timestamp else timezone.now().isoformat(),
        "ready": True,
        "risque_critique": True,
        "measurement": {
            "Qb": measurement.Debit_sang if measurement else None,
            "PA": measurement.PA if measurement else None,
            "PV": measurement.PV if measurement else None,
            "PTM": measurement.PTM if measurement else None,
            "UF_rate": measurement.Taux_UF if measurement else None,
            "UF_volume": measurement.Volume_UF if measurement else None,
            "Heparin": measurement.Heparine if measurement else None,
        },
    }


def process_notification_outbox(limit=50, now=None):
    """Send due critical notifications with bounded retries.

    The alert remains persisted when delivery fails. This function is safe to
    call repeatedly from cron or a management command; the unique alert/channel
    constraint prevents duplicate queue entries.
    """
    now = now or timezone.now()
    url = getattr(settings, "N8N_CRITICAL_RISK_WEBHOOK_URL", "").strip()
    rows = list(
        NotificationOutbox.objects.filter(
            status__in=["PENDING", "RETRYING"], next_attempt_at__lte=now
        ).select_related("alert", "alert__seance", "alert__seance__patient", "alert__seance__machine")[:limit]
    )
    result = {"sent": 0, "retrying": 0, "dead_letter": 0, "skipped": 0}
    for row in rows:
        if not url:
            row.status = "DEAD_LETTER"
            row.last_error = "notification URL is not configured"
            row.save(update_fields=["status", "last_error", "updated_at"])
            result["dead_letter"] += 1
            continue
        try:
            response = requests.post(url, json=_payload(row.alert), timeout=5)
            response.raise_for_status()
        except requests.RequestException as exc:
            row.attempts += 1
            row.last_error = type(exc).__name__
            if row.attempts >= MAX_ATTEMPTS:
                row.status = "DEAD_LETTER"
                result["dead_letter"] += 1
            else:
                delay = min(300, 2 ** row.attempts * 5)
                row.status = "RETRYING"
                row.next_attempt_at = now + timedelta(seconds=delay)
                result["retrying"] += 1
            row.save(update_fields=["attempts", "last_error", "status", "next_attempt_at", "updated_at"])
            continue
        row.status = "SENT"
        row.sent_at = now
        row.last_error = None
        row.save(update_fields=["status", "sent_at", "last_error", "updated_at"])
        result["sent"] += 1
    return result
