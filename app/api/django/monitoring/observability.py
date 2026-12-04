"""
monitoring/observability.py
---------------------------
Diagnostics opérationnels structurés et sûrs.

Objectifs :
  * tracer une mesure de bout en bout (acquisition -> IA -> validation ->
    persistance -> décision -> notification) via un identifiant de
    corrélation ;
  * mesurer la latence de chaque étape ;
  * comptabiliser les échecs (IA, persistance, notification) ;
  * ne jamais journaliser d'image, de secret ni de donnée nominative.

L'écriture dans la base ne doit jamais faire échouer le pipeline : une
erreur de journalisation est elle-même journalisée, puis ignorée.
"""

import logging
import time
import uuid
from contextlib import contextmanager

logger = logging.getLogger(__name__)

# Clé de corrélation utilisée quand l'appelant n'en fournit pas.
_UNSET = object()


def new_correlation_id(prefix: str = "") -> str:
    """Génère un identifiant de corrélation court et non sensible."""
    token = uuid.uuid4().hex[:12]
    return f"{prefix}-{token}" if prefix else token


def record_event(
    event_type,
    component=None,
    severity="INFO",
    message="",
    correlation_id=None,
    duration_ms=None,
    details=None,
):
    """Enregistre un événement technique. Ne lève jamais."""
    try:
        from monitoring.models import PipelineEvent

        return PipelineEvent.objects.create(
            event_type=event_type,
            component=component,
            severity=severity,
            message=(message or "")[:2000],
            correlation_id=correlation_id,
            duration_ms=duration_ms,
            details=details or {},
        )
    except Exception as exc:  # pragma: no cover - le journal ne doit pas casser
        logger.warning("PipelineEvent non journalisé (%s)", type(exc).__name__)
        return None


@contextmanager
def timed(event_type, component=None, correlation_id=None, details=None):
    """Mesure la durée d'une étape et journalise son issue.

    Usage :

        with timed("AI", "qwen_api", correlation_id=cid) as stage:
            stage["details"]["model"] = model
            ...

    En cas d'exception, l'événement est journalisé en ERROR puis l'exception
    est propagée : le pipeline reste maître de la gestion d'erreur.
    """
    started = time.monotonic()
    payload = dict(details or {})
    try:
        yield payload
    except Exception as exc:
        record_event(
            event_type,
            component=component,
            severity="ERROR",
            message=f"{type(exc).__name__}: {exc}",
            correlation_id=correlation_id,
            duration_ms=int((time.monotonic() - started) * 1000),
            details=payload,
        )
        raise
    else:
        record_event(
            event_type,
            component=component,
            severity="INFO",
            message=payload.pop("message", "") or "",
            correlation_id=correlation_id,
            duration_ms=int((time.monotonic() - started) * 1000),
            details=payload,
        )


def recent_event_summary(window_minutes=60):
    """Synthèse des événements techniques récents (pilotage et supervision)."""
    from datetime import timedelta

    from django.utils import timezone

    from monitoring.models import PipelineEvent

    since = timezone.now() - timedelta(minutes=window_minutes)
    rows = (
        PipelineEvent.objects.filter(created_at__gte=since)
        .values("event_type", "severity")
        .order_by()
    )
    summary = {}
    for row in rows:
        key = f"{row['event_type']}:{row['severity']}"
        summary[key] = summary.get(key, 0) + 1
    return summary
