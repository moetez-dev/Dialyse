"""
monitoring/supervisor.py
------------------------
Supervision légère de l'infrastructure : état de la base, du service IA, du
broker MQTT, fraîcheur des mesures, file d'attente hors ligne et échecs de
notification.

Ces contrôles sont **techniques**. Ils ne remplacent jamais les alertes
cliniques de `monitoring.alerte` et ne sont jamais présentées comme telles.

Le superviseur ne tourne pas en boucle : il est appelé à la demande (API,
commande de management) ou par une planification externe. Chaque contrôle
dure au plus quelques centaines de millisecondes.
"""

import logging
import os
import socket
import sqlite3
import time

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

STATUS_OK = "OK"
STATUS_WARNING = "WARNING"
STATUS_ERROR = "ERROR"

SEVERITY_BY_STATUS = {
    STATUS_OK: "INFO",
    STATUS_WARNING: "WARNING",
    STATUS_ERROR: "ERROR",
}


def _probe_timeout():
    return float(getattr(settings, "SUPERVISOR_PROBE_TIMEOUT_SECONDS", 2))


def _check_database():
    started = time.monotonic()
    try:
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return {
            "component": "database",
            "name": "Base de données",
            "status": STATUS_OK,
            "detail": "Requête de contrôle réussie.",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:
        return {
            "component": "database",
            "name": "Base de données",
            "status": STATUS_ERROR,
            "detail": f"Base injoignable ({type(exc).__name__}).",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }


def _check_ai_service():
    started = time.monotonic()
    url = getattr(settings, "AI_SERVICE_HEALTH_URL", "")
    if not url:
        return {
            "component": "ai_service",
            "name": "Service IA/OCR",
            "status": STATUS_WARNING,
            "detail": "Aucune URL de contrôle configurée.",
            "duration_ms": 0,
        }
    try:
        import requests

        response = requests.get(url, timeout=_probe_timeout())
        latency = int((time.monotonic() - started) * 1000)
        if response.status_code == 200:
            return {
                "component": "ai_service",
                "name": "Service IA/OCR",
                "status": STATUS_OK,
                "detail": "Service joignable.",
                "latency_ms": latency,
                "duration_ms": latency,
            }
        return {
            "component": "ai_service",
            "name": "Service IA/OCR",
            "status": STATUS_ERROR,
            "detail": f"Réponse HTTP {response.status_code}.",
            "latency_ms": latency,
            "duration_ms": latency,
        }
    except Exception as exc:
        return {
            "component": "ai_service",
            "name": "Service IA/OCR",
            "status": STATUS_ERROR,
            "detail": f"Service injoignable ({type(exc).__name__}).",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }


def _check_mqtt_broker():
    started = time.monotonic()
    host = getattr(settings, "SUPERVISOR_MQTT_HOST", "localhost")
    port = int(getattr(settings, "SUPERVISOR_MQTT_PORT", 1883))
    try:
        with socket.create_connection((host, port), timeout=_probe_timeout()):
            pass
        return {
            "component": "mqtt_broker",
            "name": "Broker MQTT",
            "status": STATUS_OK,
            "detail": f"Connexion TCP établie sur {host}:{port}.",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:
        return {
            "component": "mqtt_broker",
            "name": "Broker MQTT",
            "status": STATUS_ERROR,
            "detail": f"Broker injoignable sur {host}:{port} ({type(exc).__name__}).",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }


def _check_measurement_freshness():
    """Fraîcheur de la dernière mesure sur chaque séance active."""
    from datetime import timedelta

    from monitoring.models import LiveMeasurement
    from seances.models import Seance

    threshold = int(getattr(settings, "SUPERVISOR_MEASUREMENT_STALE_SECONDS", 300))
    now = timezone.now()
    cutoff = now - timedelta(seconds=threshold)

    sessions = list(
        Seance.objects.filter(status="en cours").select_related("machine")
    )
    if not sessions:
        return {
            "component": "measurement_freshness",
            "name": "Fraîcheur des mesures",
            "status": STATUS_OK,
            "detail": "Aucune séance active à surveiller.",
            "duration_ms": 0,
            "details": {"sessions": 0, "stale": 0},
        }

    stale = []
    for session in sessions:
        last = (
            LiveMeasurement.objects.filter(seance=session)
            .order_by("-timestamp")
            .values_list("timestamp", flat=True)
            .first()
        )
        if last is None or last < cutoff:
            stale.append(
                {
                    "seance_id": str(session.id),
                    "machine": session.machine.machine_id if session.machine else None,
                    "last_measurement": last.isoformat() if last else None,
                }
            )

    if stale:
        return {
            "component": "measurement_freshness",
            "name": "Fraîcheur des mesures",
            "status": STATUS_WARNING,
            "detail": (
                f"{len(stale)} séance(s) active(s) sans mesure récente "
                f"(seuil : {threshold} s)."
            ),
            "duration_ms": 0,
            "details": {"sessions": len(sessions), "stale": len(stale), "details": stale},
        }
    return {
        "component": "measurement_freshness",
        "name": "Fraîcheur des mesures",
        "status": STATUS_OK,
        "detail": f"{len(sessions)} séance(s) active(s) alimentée(s) récemment.",
        "duration_ms": 0,
        "details": {"sessions": len(sessions), "stale": 0},
    }


def _check_pipeline_errors(window_minutes=60):
    from datetime import timedelta

    from monitoring.models import PipelineEvent

    since = timezone.now() - timedelta(minutes=window_minutes)
    errors = PipelineEvent.objects.filter(
        created_at__gte=since, severity="ERROR"
    ).count()
    if errors:
        return {
            "component": "pipeline_errors",
            "name": "Erreurs du pipeline",
            "status": STATUS_WARNING,
            "detail": f"{errors} erreur(s) technique(s) enregistrée(s) sur {window_minutes} min.",
            "duration_ms": 0,
            "details": {"errors": errors, "window_minutes": window_minutes},
        }
    return {
        "component": "pipeline_errors",
        "name": "Erreurs du pipeline",
        "status": STATUS_OK,
        "detail": f"Aucune erreur technique sur {window_minutes} min.",
        "duration_ms": 0,
        "details": {"errors": 0, "window_minutes": window_minutes},
    }


def _check_offline_buffer():
    """File d'attente hors ligne du client edge (buffer SQLite local)."""
    path = getattr(settings, "SUPERVISOR_OFFLINE_BUFFER_PATH", "")
    if not path or not os.path.exists(path):
        return {
            "component": "offline_buffer",
            "name": "Tampon hors ligne",
            "status": STATUS_OK,
            "detail": "Aucun tampon hors ligne présent (déploiement sans buffer local).",
            "duration_ms": 0,
            "details": {"pending": 0, "present": False},
        }
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
        try:
            cursor = connection.execute("SELECT COUNT(*) FROM pending")
            pending = int(cursor.fetchone()[0])
        finally:
            connection.close()
    except Exception as exc:
        return {
            "component": "offline_buffer",
            "name": "Tampon hors ligne",
            "status": STATUS_WARNING,
            "detail": f"Tampon illisible ({type(exc).__name__}).",
            "duration_ms": 0,
            "details": {"present": True, "pending": None},
        }

    if pending > 0:
        return {
            "component": "offline_buffer",
            "name": "Tampon hors ligne",
            "status": STATUS_WARNING,
            "detail": f"{pending} message(s) en attente de réémission.",
            "duration_ms": 0,
            "details": {"present": True, "pending": pending},
        }
    return {
        "component": "offline_buffer",
        "name": "Tampon hors ligne",
        "status": STATUS_OK,
        "detail": "Tampon vide.",
        "duration_ms": 0,
        "details": {"present": True, "pending": 0},
    }


def _check_threshold_configuration(window_minutes=60):
    """Incoherences de configuration detectees par le moteur d'alertes.

    Exemple typique : une convention de signe lue sur le generateur qui ne
    correspond pas aux seuils configures pour la seance. Ce n'est pas une
    alerte clinique, c'est une incoherence de configuration a faire valider.
    """
    from datetime import timedelta

    from monitoring.models import PipelineEvent

    since = timezone.now() - timedelta(minutes=window_minutes)
    rows = list(
        PipelineEvent.objects.filter(
            created_at__gte=since,
            component="alerte.config",
        ).values("message", "details")[:20]
    )
    if rows:
        return {
            "component": "threshold_configuration",
            "name": "Coherence des seuils",
            "status": STATUS_WARNING,
            "detail": (
                f"{len(rows)} incoherence(s) de configuration des seuils detectee(s) "
                f"sur {window_minutes} min."
            ),
            "duration_ms": 0,
            "details": {"items": rows},
        }
    return {
        "component": "threshold_configuration",
        "name": "Coherence des seuils",
        "status": STATUS_OK,
        "detail": f"Aucune incoherence de seuils detectee sur {window_minutes} min.",
        "duration_ms": 0,
        "details": {"items": []},
    }


def collect_checks(window_minutes=60):
    """Exécute l'ensemble des contrôles techniques."""
    checks = [
        _check_database(),
        _check_ai_service(),
        _check_mqtt_broker(),
        _check_measurement_freshness(),
        _check_pipeline_errors(window_minutes=window_minutes),
        _check_threshold_configuration(window_minutes=window_minutes),
        _check_offline_buffer(),
    ]
    overall = STATUS_OK
    if any(check["status"] == STATUS_ERROR for check in checks):
        overall = STATUS_ERROR
    elif any(check["status"] == STATUS_WARNING for check in checks):
        overall = STATUS_WARNING
    return {
        "status": overall,
        "checked_at": timezone.now().isoformat(),
        "checks": checks,
    }


def sync_system_alerts(report):
    """Met à jour les alertes techniques persistées (SystemAlert).

    Une entrée par (composant, code) : le compteur d'occurrences est
    incrémenté tant que le problème persiste, et l'alerte est close quand
    le contrôle repasse.
    """
    from monitoring.models import SystemAlert

    codes = {
        "database": "database_unreachable",
        "ai_service": "ai_service_unreachable",
        "mqtt_broker": "mqtt_broker_unreachable",
        "measurement_freshness": "measurements_stale",
        "pipeline_errors": "pipeline_errors",
        "threshold_configuration": "threshold_configuration_incoherent",
        "offline_buffer": "offline_buffer_backlog",
    }

    seen = set()
    for check in report["checks"]:
        code = codes.get(check["component"])
        if not code:
            continue
        seen.add((check["component"], code))
        status = check["status"]
        if status == STATUS_OK:
            SystemAlert.objects.filter(
                component=check["component"], code=code
            ).exclude(status="RESOLVED").update(
                status="RESOLVED",
                resolved_at=timezone.now(),
                details=check.get("details", {}),
            )
            continue
        alert, created = SystemAlert.objects.get_or_create(
            component=check["component"],
            code=code,
            defaults={
                "severity": SEVERITY_BY_STATUS.get(status, "WARNING"),
                "status": "OPEN",
                "message": check["detail"],
                "details": check.get("details", {}),
                "occurrences": 1,
            },
        )
        if not created:
            SystemAlert.objects.filter(id=alert.id).update(
                severity=SEVERITY_BY_STATUS.get(status, "WARNING"),
                status="OPEN",
                message=check["detail"],
                details=check.get("details", {}),
                last_seen=timezone.now(),
                occurrences=alert.occurrences + 1,
                resolved_at=None,
            )

    # Un composant qui n'est plus contrôlé ne doit pas rester ouvert.
    SystemAlert.objects.exclude(
        component__in=[component for component, _ in seen]
    ).exclude(status="RESOLVED").update(
        status="RESOLVED", resolved_at=timezone.now()
    )
    return report


def health_report(record=True):
    """Rapport de santé complet, avec mise à jour des alertes techniques."""
    report = collect_checks()
    if record:
        try:
            sync_system_alerts(report)
        except Exception as exc:  # pragma: no cover
            logger.warning("Mise à jour des alertes système impossible (%s)", type(exc).__name__)
    return report
