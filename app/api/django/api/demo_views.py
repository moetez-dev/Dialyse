"""Scénarios de démonstration PFA-Dialyse.

Ce module ne remplace aucun étage du pipeline réel : il prépare un
environnement explicitement marqué « démonstration », publie des payloads
fixes sur MQTT et lit ensuite ce que le listener, le service IA, la
validation et le moteur d'alertes ont réellement produit.

Règles de sécurité tenues ici :
  * la machine de démonstration est choisie côté serveur (jamais un topic
    fourni par le navigateur) ;
  * les scénarios de télémétrie sont fermés (normal / critique) ;
  * aucune valeur de mesure n'est inventée dans la réponse : elle est relue
    en base après traitement ;
  * les actions sont réservées aux rôles cliniques ;
  * l'environnement est un patient, une machine et une séance dédiés, donc
    aucune donnée clinique existante n'est modifiée ni complétée.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.http import FileResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from machines.models import Machine
from monitoring.models import Alerte, LiveMeasurement, PipelineEvent
from monitoring.observability import record_event
from patients.models import Patient
from seances.models import Seance

from .views import (
    _finite_measurement,
    _has_role,
    _json_err,
    _json_ok,
    api_login_required,
)

logger = logging.getLogger(__name__)

DEMO_MACHINE_ID = "DEMO-01"
DEMO_MACHINE_MODEL = "Générateur de démonstration"
DEMO_MACHINE_MANUFACTURER = "PFA-Dialyse"
DEMO_MACHINE_LOCATION = "Salle de démonstration (données simulées)"

DEMO_PATIENT_FIRST_NAME = "Patient"
DEMO_PATIENT_LAST_NAME = "DÉMONSTRATION"
DEMO_PATIENT_ADDRESS = "Données simulées — aucun patient réel"

DEMO_SESSION_MARKER = (
    "DÉMONSTRATION — données simulées, aucun patient réel. "
    "Scénario guidé PFA-Dialyse."
)

DEMO_SOURCE_PREFIX = "DEMO_"
MAX_DEMO_IMAGE_BYTES = min(
    int(getattr(settings, "MAX_IMAGE_BYTES", 5 * 1024 * 1024)),
    5 * 1024 * 1024,
)
IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)
SYNTHETIC_FILENAME_RE = re.compile(r"^synth_\d{2,3}\.jpg$")
RUN_ID_RE = re.compile(r"^demo-[A-Za-z0-9-]{4,120}$")

# Payloads de démonstration figés. Ils ne sont pas des constantes cliniques :
# ce sont des entrées de test qui traversent la validation et les seuils réels.
DEMO_TELEMETRY = {
    "normal": {
        "qb": 260.0,
        "pa": 120.0,
        "pv": 150.0,
        "ptm": 40.0,
        "uf_rate": 300.0,
        "uf_volume": 800.0,
        "heparin": 500.0,
        "_source": "DEMO_TELEMETRY_NORMAL",
    },
    "critical": {
        "qb": 300.0,
        "pa": 240.0,
        "pv": 150.0,
        "ptm": 40.0,
        "uf_rate": 300.0,
        "uf_volume": 800.0,
        "heparin": 500.0,
        "_source": "DEMO_TELEMETRY_CRITICAL",
    },
}

PARAM_LABELS = {
    "Debit_sang": "Débit sanguin",
    "Taux_UF": "Taux d'ultrafiltration",
    "PA": "Pression artérielle",
    "PTM": "Pression transmembranaire",
    "PV": "Pression veineuse",
    "Volume_UF": "Volume d'ultrafiltration",
    "Heparine": "Héparine",
}

PARAM_UNITS = {
    "Debit_sang": "mL/min",
    "Taux_UF": "mL/h",
    "PA": "mmHg",
    "PTM": "mmHg",
    "PV": "mmHg",
    "Volume_UF": "mL",
    "Heparine": "UI/h",
}

THRESHOLD_KEYS = {
    "Debit_sang": ("blood_flow", "mL/min"),
    "PA": ("arterial_pressure", "mmHg"),
    "PV": ("venous_pressure", "mmHg"),
    "PTM": ("tmp", "mmHg"),
    "Taux_UF": ("uf_rate", "mL/h"),
    "Volume_UF": ("uf_volume", "mL"),
    "Heparine": ("heparin", "UI/h"),
}


# ---------------------------------------------------------------------------
# Petits utilitaires
# ---------------------------------------------------------------------------


def _iso(value):
    return value.isoformat() if value else None


def _finite(value):
    return _finite_measurement(value)


def _patient_label(patient):
    if not patient:
        return None
    return f"{patient.first_name} {patient.last_name}".strip()


def _repo_root():
    base = Path(settings.BASE_DIR).resolve()
    for parent in [base, *base.parents]:
        if (parent / "data" / "evaluation" / "synthetic").is_dir():
            return parent
    return base


def _synthetic_path(filename):
    if not SYNTHETIC_FILENAME_RE.fullmatch(filename or ""):
        return None
    directory = (_repo_root() / "data" / "evaluation" / "synthetic").resolve()
    path = (directory / filename).resolve()
    if path.parent != directory or not path.is_file():
        return None
    return path


def _role_guard(request):
    if not _has_role(request.current_user, "Admin", "Docteur", "Infirmier"):
        return _json_err("Forbidden — rôle clinique requis", status=403)
    return None


def _demo_session():
    machine = Machine.objects.filter(machine_id=DEMO_MACHINE_ID).first()
    if not machine:
        return None
    return (
        Seance.objects.filter(machine=machine, status="en cours")
        .select_related("patient", "machine")
        .order_by("-session_date", "-start_hour")
        .first()
    )


def _demo_machine():
    return Machine.objects.filter(machine_id=DEMO_MACHINE_ID).first()


# ---------------------------------------------------------------------------
# Préparation idempotente de l'environnement de démonstration
# ---------------------------------------------------------------------------


def _ensure_demo_environment(actor=None):
    """Crée une seule fois la machine, le patient et la séance de démo.

    La fonction est idempotente : deux appels concurrents ou successifs ne
    créent pas de doublon. Elle ne touche jamais à une séance existante
    d'une autre machine.
    """
    created = {"machine": False, "patient": False, "session": False}

    with transaction.atomic():
        machine, machine_created = Machine.objects.get_or_create(
            machine_id=DEMO_MACHINE_ID,
            defaults={
                "model": DEMO_MACHINE_MODEL,
                "manufacturer": DEMO_MACHINE_MANUFACTURER,
                "location": DEMO_MACHINE_LOCATION,
                "status": "Prete",
            },
        )
        created["machine"] = machine_created

        # Ne pas écraser un entretien volontairement déclaré sur la machine de
        # démo ; on ne remplit que les champs vides.
        update_fields = []
        if not machine.model:
            machine.model = DEMO_MACHINE_MODEL
            update_fields.append("model")
        if not machine.manufacturer:
            machine.manufacturer = DEMO_MACHINE_MANUFACTURER
            update_fields.append("manufacturer")
        if not machine.location:
            machine.location = DEMO_MACHINE_LOCATION
            update_fields.append("location")
        if update_fields:
            machine.save(update_fields=update_fields)

        patient, patient_created = Patient.objects.get_or_create(
            first_name=DEMO_PATIENT_FIRST_NAME,
            last_name=DEMO_PATIENT_LAST_NAME,
            defaults={
                "date_of_birth": date(1958, 1, 1),
                "age": 68,
                "groupe_sanguin": "O+",
                "type_de_dialyse": "Hémodialyse",
                "adresse": DEMO_PATIENT_ADDRESS,
                "telephone": "",
            },
        )
        created["patient"] = patient_created
        if patient.adresse != DEMO_PATIENT_ADDRESS:
            patient.adresse = DEMO_PATIENT_ADDRESS
            patient.save(update_fields=["adresse"])

        seance = (
            Seance.objects.filter(machine=machine, status="en cours")
            .select_related("patient", "machine")
            .first()
        )
        if seance is None:
            local_now = timezone.localtime()
            start = local_now - timedelta(minutes=25)
            seance = Seance.objects.create(
                patient=patient,
                machine=machine,
                session_date=start.date(),
                start_hour=time(start.hour, start.minute, 0),
                duration=4,
                status="en cours",
                notes=DEMO_SESSION_MARKER,
                debit=60,
            )
            created["session"] = True

        if machine.status != "Reserve":
            machine.status = "Reserve"
            machine.save(update_fields=["status"])

    if any(created.values()):
        try:
            record_event(
                "SUPERVISION",
                component="demo",
                severity="INFO",
                message="Environnement de démonstration préparé",
                details={
                    "machine_id": machine.machine_id,
                    "patient_id": patient.id,
                    "seance_id": str(seance.id),
                    "actor_id": getattr(actor, "id", None),
                    "created": created,
                    "isolated_demo_data": True,
                },
            )
        except Exception:  # pragma: no cover - l'observabilité ne doit pas bloquer
            logger.exception("Impossible de tracer la préparation de la démo")

    return machine, patient, seance, created


def _threshold_reference(parameter, threshold, threshold_type):
    if threshold is None:
        return None
    value = _finite(threshold)
    if value is None:
        return None
    unit = PARAM_UNITS.get(parameter, "")
    suffix = f" {unit}" if unit else ""
    labels = {
        "critical_max": ">",
        "critical_min": "<",
        "max": ">",
        "min": "<",
    }
    operator = labels.get((threshold_type or "").lower(), "seuil")
    return f"{operator} {value:g}{suffix}".strip()


def _thresholds_for_session(seance):
    if not seance:
        return {}
    thresholds = {}
    for parameter, (prefix, unit) in THRESHOLD_KEYS.items():
        item = {"unit": unit, "parameter": parameter, "label": PARAM_LABELS.get(parameter)}
        for suffix in ("min", "max", "critical_low", "critical_high"):
            item[suffix] = _finite(getattr(seance, f"{prefix}_{suffix}", None))
        thresholds[parameter] = item
    return thresholds


def _alert_payload(alert):
    reading = getattr(alert, "reading", None)
    seance = getattr(reading, "seance", None)
    level = (alert.niveau or "").upper()
    if level in {"HIGH", "CRITIQUE", "CRITICAL", "SEVERE", "RED"}:
        severity = "critical"
    elif level in {"MEDIUM", "ATTENTION", "ALERTE", "WARNING", "WARN", "YELLOW"}:
        severity = "warning"
    else:
        severity = "information"

    parameter = alert.parameter if alert.parameter in PARAM_LABELS else None
    return {
        "id": str(alert.id),
        "measurement_id": str(alert.reading_id),
        "session_id": str(seance.id) if seance else None,
        "machine_id": seance.machine.machine_id if seance and seance.machine else None,
        "patient": _patient_label(seance.patient) if seance else None,
        "level": alert.niveau,
        "severity": severity,
        "message": alert.message,
        "parameter": parameter,
        "parameter_label": PARAM_LABELS.get(parameter, parameter),
        "measured_value": _finite(alert.measured_value),
        "unit": alert.unit or PARAM_UNITS.get(parameter),
        "threshold": _finite(alert.threshold),
        "threshold_type": alert.threshold_type,
        "reference": _threshold_reference(parameter, alert.threshold, alert.threshold_type),
        "status": alert.status,
        "origin": alert.origin,
        "escalation_level": alert.escalation_level,
        "timestamp": _iso(alert.timestamp),
        "is_demo": bool(
            (seance and seance.machine and seance.machine.machine_id == DEMO_MACHINE_ID)
            or str(getattr(reading, "message_id", "") or "").startswith("demo-")
            or str(getattr(reading, "source", "") or "").startswith(DEMO_SOURCE_PREFIX)
        ),
    }


def _measurement_status(measurement, alerts):
    extraction = (measurement.extraction_status or "").upper()
    validation = (measurement.status_validation or "").upper()
    if extraction == "FAILED":
        return "failed"
    if validation == "INVALID":
        return "rejected"
    severities = {a["severity"] for a in alerts}
    if "critical" in severities:
        return "critical"
    if "warning" in severities:
        return "warning"
    values = [
        measurement.Debit_sang,
        measurement.PA,
        measurement.PV,
        measurement.PTM,
        measurement.Volume_UF,
        measurement.Taux_UF,
        measurement.Heparine,
    ]
    if any(_finite(v) is not None for v in values):
        return "stable"
    return "unknown"


def _measurement_payload(measurement, include_alerts=True):
    alerts = []
    if include_alerts:
        alerts = [_alert_payload(a) for a in measurement.alertes.all().order_by("-timestamp")]
    seance = measurement.seance
    metrics = {
        "Qb": _finite(measurement.Debit_sang),
        "PA": _finite(measurement.PA),
        "PV": _finite(measurement.PV),
        "PTM": _finite(measurement.PTM),
        "UF": _finite(measurement.Volume_UF),
        "UF_rate": _finite(measurement.Taux_UF),
        "Heparin": _finite(measurement.Heparine),
        # Clés historiques conservées pour les consommateurs existants.
        "Debit_sang": _finite(measurement.Debit_sang),
        "Taux_UF": _finite(measurement.Taux_UF),
        "Volume_UF": _finite(measurement.Volume_UF),
        "Heparine": _finite(measurement.Heparine),
    }
    is_demo = bool(
        (seance.machine and seance.machine.machine_id == DEMO_MACHINE_ID)
        or (measurement.message_id or "").startswith("demo-")
        or (measurement.source or "").startswith(DEMO_SOURCE_PREFIX)
    )
    return {
        "id": str(measurement.id),
        "session_id": str(measurement.seance_id),
        "machine_id": seance.machine.machine_id if seance and seance.machine else None,
        "patient": _patient_label(seance.patient) if seance else None,
        "timestamp": _iso(measurement.timestamp),
        "received_at": _iso(measurement.received_at),
        "message_id": measurement.message_id,
        "metrics": metrics,
        "source": measurement.source,
        "status_validation": measurement.status_validation,
        "extraction_status": measurement.extraction_status,
        "extraction_source": measurement.extraction_source,
        "extraction_model": measurement.extraction_model,
        "extraction_latency_ms": measurement.extraction_latency_ms,
        "field_status": measurement.field_status or {},
        "validation_errors": measurement.validation_errors or [],
        "rules_version": measurement.rules_version,
        "image_url": measurement.image.url if measurement.image else None,
        "alerts": alerts,
        "alert_count": len(alerts),
        "status": _measurement_status(measurement, alerts),
        "is_demo": is_demo,
    }


def _session_payload(seance):
    if not seance:
        return None
    latest = seance.readings.order_by("-timestamp").first()
    start_dt = None
    if seance.session_date and seance.start_hour:
        start_dt = datetime.combine(seance.session_date, seance.start_hour)
    machine = seance.machine
    is_demo = bool(
        (machine and machine.machine_id == DEMO_MACHINE_ID)
        or (seance.notes or "").startswith("DÉMONSTRATION")
    )
    return {
        "id": str(seance.id),
        "status": seance.status,
        "session_date": str(seance.session_date) if seance.session_date else None,
        "start_hour": str(seance.start_hour)[:5] if seance.start_hour else None,
        "start_datetime": start_dt.isoformat() if start_dt else None,
        "duration": seance.duration,
        "debit": seance.debit,
        "notes": seance.notes,
        "patient": _patient_label(seance.patient),
        "patient_id": seance.patient_id,
        "machine": machine.machine_id if machine else None,
        "machine_id": machine.machine_id if machine else None,
        "machine_db_id": machine.id if machine else None,
        "measurements_count": seance.readings.count(),
        "alerts_count": Alerte.objects.filter(reading__seance=seance).count(),
        "latest_measurement": _measurement_payload(latest) if latest else None,
        "thresholds": _thresholds_for_session(seance),
        "is_demo": is_demo,
    }


def _machine_payload(machine):
    latest = (
        LiveMeasurement.objects.filter(seance__machine=machine)
        .select_related("seance__patient", "seance__machine")
        .order_by("-timestamp")
        .first()
    )
    active = (
        Seance.objects.filter(machine=machine, status="en cours")
        .select_related("patient")
        .first()
    )
    is_demo = bool(
        machine.machine_id == DEMO_MACHINE_ID
        or "demonstration" in (machine.location or "").casefold()
        or "démonstration" in (machine.location or "").casefold()
    )
    return {
        "id": machine.id,
        "machine_id": machine.machine_id,
        "model": machine.model,
        "manufacturer": machine.manufacturer,
        "status": machine.status,
        "location": machine.location,
        "sessions": machine.sessions,
        "hours": machine.hours,
        "is_demo": is_demo,
        "active_session": {
            "id": str(active.id),
            "status": active.status,
            "patient": _patient_label(active.patient),
        } if active else None,
        "last_communication": _iso(latest.timestamp) if latest else None,
        "last_measurement": _measurement_payload(latest) if latest else None,
        "measurements_count": LiveMeasurement.objects.filter(seance__machine=machine).count(),
        "can_receive_demo_scenarios": is_demo,
    }


def _environment_payload():
    machine = _demo_machine()
    seance = _demo_session()
    patient = seance.patient if seance else None
    if patient is None and machine is not None:
        patient = Patient.objects.filter(
            first_name=DEMO_PATIENT_FIRST_NAME,
            last_name=DEMO_PATIENT_LAST_NAME,
        ).first()
    ready = bool(machine and patient and seance)
    return {
        "ready": ready,
        "is_demo": True,
        "machine_id": DEMO_MACHINE_ID,
        "machine_db_id": machine.id if machine else None,
        "patient_id": patient.id if patient else None,
        "patient_label": _patient_label(patient),
        "session_id": str(seance.id) if seance else None,
        "session": _session_payload(seance),
        "machine": _machine_payload(machine) if machine else None,
        "marker": DEMO_SESSION_MARKER,
        "message": (
            "Environnement de démonstration prêt : données isolées et marquées."
            if ready
            else "Environnement de démonstration absent. Utilisez « Préparer la démonstration »."
        ),
    }


def _event_payload(event):
    details = event.details if isinstance(event.details, dict) else {}
    return {
        "id": event.id,
        "event_type": event.event_type,
        "component": event.component,
        "severity": event.severity,
        "message": event.message,
        "correlation_id": event.correlation_id,
        "duration_ms": event.duration_ms,
        "details": details,
        "created_at": _iso(event.created_at),
    }


def _run_events(run_id, limit=200):
    matches = []
    for event in PipelineEvent.objects.order_by("-created_at")[:limit]:
        details = event.details if isinstance(event.details, dict) else {}
        if details.get("message_id") == run_id:
            matches.append(event)
    return matches


# ---------------------------------------------------------------------------
# Publication MQTT
# ---------------------------------------------------------------------------


def _publish_mqtt(topic, payload):
    """Publie uniquement vers le broker configuré, avec un topic serveur."""
    try:
        from paho.mqtt import publish as mqtt_publish
    except ImportError as exc:  # pragma: no cover - dépend de l'image
        raise RuntimeError("paho-mqtt n'est pas installé côté API") from exc

    host = getattr(settings, "SUPERVISOR_MQTT_HOST", "localhost")
    port = int(getattr(settings, "SUPERVISOR_MQTT_PORT", 1883))
    kwargs = {
        "hostname": host,
        "port": port,
        "qos": 1,
        "retain": False,
        "client_id": f"pfa-demo-{uuid.uuid4().hex[:12]}",
        "keepalive": 30,
    }
    username = getattr(settings, "MQTT_USERNAME", None)
    if username:
        kwargs["auth"] = {
            "username": username,
            "password": getattr(settings, "MQTT_PASSWORD", "") or "",
        }
    use_tls = bool(getattr(settings, "MQTT_USE_TLS", False))
    if use_tls:
        kwargs["tls"] = {
            "ca_certs": getattr(settings, "MQTT_CA_CERT", None),
            "insecure": not bool(getattr(settings, "MQTT_CA_CERT", None)),
        }
    mqtt_publish.single(topic, payload=payload, **kwargs)
    return host, port


def _mqtt_error(exc):
    logger.warning("Publication MQTT de démonstration impossible : %s", type(exc).__name__)
    return _json_err(
        "Broker MQTT indisponible : la démonstration n'a rien envoyé. "
        "Vérifiez le service mqtt puis réessayez.",
        status=503,
    )


# ---------------------------------------------------------------------------
# Vues
# ---------------------------------------------------------------------------


@csrf_exempt
@api_login_required
def demo_environment(request):
    guard = _role_guard(request)
    if guard:
        return guard
    if request.method == "GET":
        return _json_ok(_environment_payload(), demo=True)

    if request.method != "POST":
        return _json_err("Method not allowed", status=405)

    machine, patient, seance, created = _ensure_demo_environment(request.current_user)
    return _json_ok(
        _environment_payload(),
        demo=True,
        created=created,
        message="Environnement de démonstration prêt.",
        environment={
            "machine_id": machine.machine_id,
            "patient_id": patient.id,
            "session_id": str(seance.id),
        },
    )


@api_login_required
def demo_overview(request):
    if request.method != "GET":
        return _json_err("GET required", status=405)
    guard = _role_guard(request)
    if guard:
        return guard

    environment = _environment_payload()
    machine = _demo_machine()
    seance = _demo_session()

    measurements_qs = LiveMeasurement.objects.none()
    alerts_qs = Alerte.objects.none()
    if machine:
        measurements_qs = (
            LiveMeasurement.objects.filter(seance__machine=machine)
            .select_related("seance__patient", "seance__machine")
            .order_by("-timestamp")
        )
        alerts_qs = (
            Alerte.objects.filter(reading__seance__machine=machine)
            .select_related("reading__seance__patient", "reading__seance__machine")
            .order_by("-timestamp")
        )

    measurements = [_measurement_payload(m) for m in measurements_qs[:25]]
    alerts = [_alert_payload(a) for a in alerts_qs[:25]]
    latest = measurements[0] if measurements else None

    machines = [_machine_payload(m) for m in Machine.objects.all().order_by("machine_id")]

    today = timezone.localdate()
    demo_series = [
        {
            "timestamp": _iso(m.timestamp),
            "PA": _finite(m.PA),
            "PV": _finite(m.PV),
            "PTM": _finite(m.PTM),
            "Qb": _finite(m.Debit_sang),
            "UF_rate": _finite(m.Taux_UF),
            "alert_count": m.alertes.count(),
        }
        for m in measurements_qs.order_by("timestamp")[:40]
    ]
    events = [_event_payload(e) for e in PipelineEvent.objects.order_by("-created_at")[:25]]

    open_alerts = Alerte.objects.filter(status__in=["NEW", "ACK"]).count()
    dashboard = {
        "active_sessions": Seance.objects.filter(status="en cours").count(),
        "today_sessions": Seance.objects.filter(session_date=today).count(),
        "active_alerts": open_alerts,
        "available_machines": Machine.objects.filter(status="Prete").count(),
        "patients_count": Patient.objects.count(),
        "machines_total": len(machines),
        "demo_measurements": measurements_qs.count() if machine else 0,
        "demo_alerts": alerts_qs.count() if machine else 0,
        "demo_series": demo_series,
    }

    return _json_ok(
        {
            "environment": environment,
            "machines": machines,
            "session": _session_payload(seance),
            "latest_measurement": latest,
            "measurements": measurements,
            "alerts": alerts,
            "events": events,
            "dashboard": dashboard,
            "capabilities": {
                "role": getattr(getattr(request.current_user, "role", None), "name", ""),
                "username": request.current_user.username,
                "can_run_demo": True,
                "can_view_admin_dashboard": request.current_user.can_view_admin_dashboard,
                "can_manage_machines": request.current_user.can_manage_machines,
            },
            "last_update": _iso(timezone.now()),
            "demo": True,
        },
        demo=True,
    )


@csrf_exempt
@api_login_required
def demo_telemetry(request):
    if request.method != "POST":
        return _json_err("POST required", status=405)
    guard = _role_guard(request)
    if guard:
        return guard

    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return _json_err("Invalid JSON body")
    if not isinstance(body, dict):
        return _json_err("JSON object required")

    scenario = str(body.get("scenario") or "").strip().lower()
    if scenario not in DEMO_TELEMETRY:
        return _json_err("scenario must be 'normal' or 'critical'")
    machine_id = str(body.get("machine_id") or DEMO_MACHINE_ID).strip()
    if machine_id != DEMO_MACHINE_ID:
        return _json_err("Seule la machine de démonstration est autorisée")
    unexpected = set(body) - {"scenario", "machine_id"}
    if unexpected:
        return _json_err(
            "Le navigateur ne peut pas fournir de mesures ni de topic ; "
            "envoyez uniquement {scenario, machine_id}."
        )

    _machine, _patient, seance, _created = _ensure_demo_environment(request.current_user)
    if seance is None:
        return _json_err("Environnement de démonstration incomplet", status=409)

    run_id = f"demo-telemetry-{scenario}-{uuid.uuid4().hex}"
    payload = dict(DEMO_TELEMETRY[scenario])
    payload.update(
        {
            "machine_id": DEMO_MACHINE_ID,
            "message_id": run_id,
            "timestamp": timezone.now().isoformat(),
        }
    )
    topic = f"dialysis/machine/{DEMO_MACHINE_ID}"
    try:
        host, port = _publish_mqtt(topic, json.dumps(payload))
    except Exception as exc:
        return _mqtt_error(exc)

    try:
        record_event(
            "SUPERVISION",
            component="demo",
            severity="INFO",
            message=f"Scénario télémétrie {scenario} publié",
            details={
                "message_id": run_id,
                "scenario": scenario,
                "machine_id": DEMO_MACHINE_ID,
                "topic": topic,
                "broker": f"{host}:{port}",
                "actor_id": request.current_user.id,
                "demo": True,
            },
        )
    except Exception:  # pragma: no cover
        logger.exception("Trace du scénario impossible")

    response = _json_ok(
        {
            "run_id": run_id,
            "message_id": run_id,
            "scenario": scenario,
            "status": "queued",
            "topic": topic,
            "machine_id": DEMO_MACHINE_ID,
            "session_id": str(seance.id),
            "submitted_values": {
                "PA": payload["pa"],
                "Qb": payload["qb"],
                "PV": payload["pv"],
                "PTM": payload["ptm"],
                "UF_rate": payload["uf_rate"],
            },
            "note": (
                "Les valeurs affichées seront relues en base après passage "
                "du pipeline MQTT → validation → alertes."
            ),
            "queued_at": _iso(timezone.now()),
            "demo": True,
        },
        demo=True,
    )
    response.status_code = 202
    return response


def _image_bytes_from_request(request):
    upload = None
    if request.FILES:
        upload = request.FILES.get("image") or request.FILES.get("file")
    if upload is not None:
        if upload.size > MAX_DEMO_IMAGE_BYTES:
            return None, None, f"Image trop volumineuse (max {MAX_DEMO_IMAGE_BYTES} octets)"
        data = upload.read(MAX_DEMO_IMAGE_BYTES + 1)
        if len(data) > MAX_DEMO_IMAGE_BYTES:
            return None, None, f"Image trop volumineuse (max {MAX_DEMO_IMAGE_BYTES} octets)"
        for signature, mime in IMAGE_SIGNATURES:
            if data.startswith(signature):
                return data, mime, None
        return None, None, "Format non pris en charge : JPEG ou PNG attendu"

    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return None, None, "Corps JSON invalide ou fichier image absent"
    if not isinstance(body, dict):
        return None, None, "Objet JSON attendu"
    if body.get("source") != "synthetic":
        return None, None, "Fournir une image JPEG/PNG ou source=synthetic"
    filename = str(body.get("filename") or "synth_05.jpg")
    path = _synthetic_path(filename)
    if path is None:
        return None, None, "Image synthétique inconnue"
    data = path.read_bytes()
    if len(data) > MAX_DEMO_IMAGE_BYTES:
        return None, None, f"Image trop volumineuse (max {MAX_DEMO_IMAGE_BYTES} octets)"
    if not data.startswith(b"\xff\xd8\xff"):
        return None, None, "L'image synthétique n'est pas un JPEG"
    return data, "image/jpeg", None


@csrf_exempt
@api_login_required
def demo_image(request):
    if request.method != "POST":
        return _json_err("POST required", status=405)
    guard = _role_guard(request)
    if guard:
        return guard

    image_bytes, content_type, error = _image_bytes_from_request(request)
    if error:
        return _json_err(error, status=400)

    _machine, _patient, seance, _created = _ensure_demo_environment(request.current_user)
    if seance is None:
        return _json_err("Environnement de démonstration incomplet", status=409)

    run_id = f"demo-image-{uuid.uuid4().hex}"
    filename = "upload.jpg" if content_type == "image/jpeg" else "upload.png"
    if request.FILES:
        filename = (request.FILES.get("image") or request.FILES.get("file")).name or filename
    else:
        try:
            body = json.loads(request.body or b"{}")
            filename = str(body.get("filename") or "synth_05.jpg")
        except (json.JSONDecodeError, ValueError):
            pass

    payload = {
        "machine_id": DEMO_MACHINE_ID,
        "message_id": run_id,
        "image_b64": base64.b64encode(image_bytes).decode("ascii"),
        "_source": "DEMO_IMAGE_UPLOAD" if request.FILES else "DEMO_IMAGE_SYNTHETIC",
        "timestamp": timezone.now().isoformat(),
    }
    topic = f"dialysis/machine/{DEMO_MACHINE_ID}"
    try:
        host, port = _publish_mqtt(topic, json.dumps(payload))
    except Exception as exc:
        return _mqtt_error(exc)

    try:
        record_event(
            "SUPERVISION",
            component="demo",
            severity="INFO",
            message="Scénario image publié vers le pipeline OCR",
            details={
                "message_id": run_id,
                "machine_id": DEMO_MACHINE_ID,
                "topic": topic,
                "broker": f"{host}:{port}",
                "size_bytes": len(image_bytes),
                "content_type": content_type,
                "filename": filename,
                "actor_id": request.current_user.id,
                "demo": True,
            },
        )
    except Exception:  # pragma: no cover
        logger.exception("Trace du scénario image impossible")

    response = _json_ok(
        {
            "run_id": run_id,
            "message_id": run_id,
            "status": "queued",
            "topic": topic,
            "machine_id": DEMO_MACHINE_ID,
            "session_id": str(seance.id),
            "image": {
                "filename": filename,
                "content_type": content_type,
                "size_bytes": len(image_bytes),
                "source": payload["_source"],
            },
            "note": (
                "L'image part vers MQTT puis le service IA ; les valeurs "
                "affichées seront celles réellement extraites et validées."
            ),
            "queued_at": _iso(timezone.now()),
            "demo": True,
        },
        demo=True,
    )
    response.status_code = 202
    return response


@api_login_required
def demo_image_synthetic(request):
    if request.method != "GET":
        return _json_err("GET required", status=405)
    guard = _role_guard(request)
    if guard:
        return guard
    path = _synthetic_path("synth_05.jpg")
    if path is None:
        return _json_err("Image synthétique absente", status=404)
    return FileResponse(
        path.open("rb"),
        content_type="image/jpeg",
        filename="synth_05.jpg",
        as_attachment=False,
    )


@api_login_required
def demo_run(request, run_id):
    if request.method != "GET":
        return _json_err("GET required", status=405)
    guard = _role_guard(request)
    if guard:
        return guard
    if not RUN_ID_RE.fullmatch(run_id or ""):
        return _json_err("Run inconnu", status=404)

    measurement = (
        LiveMeasurement.objects.select_related("seance__patient", "seance__machine")
        .filter(message_id=run_id)
        .first()
    )
    if measurement is not None:
        payload = _measurement_payload(measurement)
        # La mesure est écrite avant l'évaluation des seuils. Tant que
        # l'événement DECISION du listener n'est pas visible et qu'aucune
        # alerte n'est attachée, le run reste « processing » : cela évite de
        # présenter une mesure comme terminée avant que ses alertes existent.
        decision_done = any(
            event.event_type == "DECISION"
            for event in _run_events(run_id, limit=500)
        )
        if not decision_done and not payload["alerts"]:
            return _json_ok(
                {
                    "run_id": run_id,
                    "status": "processing",
                    "measurement": payload,
                    "alerts": [],
                    "demo": True,
                },
                demo=True,
            )
        return _json_ok(
            {
                "run_id": run_id,
                "status": "completed",
                "measurement": payload,
                "alerts": payload["alerts"],
                "demo": True,
            },
            demo=True,
        )

    events = _run_events(run_id)
    worst = "pending"
    if any((e.severity or "").upper() == "ERROR" for e in events):
        worst = "failed"
    elif events:
        worst = "processing"
    return _json_ok(
        {
            "run_id": run_id,
            "status": worst,
            "measurement": None,
            "alerts": [],
            "events": [_event_payload(e) for e in events[:10]],
            "demo": True,
        },
        demo=True,
    )


@api_login_required
def demo_history(request):
    if request.method != "GET":
        return _json_err("GET required", status=405)
    guard = _role_guard(request)
    if guard:
        return guard
    try:
        limit = max(1, min(int(request.GET.get("limit", "50")), 100))
    except (TypeError, ValueError):
        return _json_err("limit invalide")

    machine = _demo_machine()
    measurements = []
    alerts = []
    events = []
    if machine:
        measurements = [
            _measurement_payload(m)
            for m in (
                LiveMeasurement.objects.filter(seance__machine=machine)
                .select_related("seance__patient", "seance__machine")
                .order_by("-timestamp")[:limit]
            )
        ]
        alerts = [
            _alert_payload(a)
            for a in (
                Alerte.objects.filter(reading__seance__machine=machine)
                .select_related("reading__seance__patient", "reading__seance__machine")
                .order_by("-timestamp")[:limit]
            )
        ]
        events = [
            _event_payload(e)
            for e in PipelineEvent.objects.order_by("-created_at")[: limit * 3]
            if isinstance(e.details, dict)
            and (
                e.details.get("machine_id") == DEMO_MACHINE_ID
                or str(e.details.get("message_id") or "").startswith("demo-")
            )
        ][:limit]

    return _json_ok(
        {
            "machine_id": DEMO_MACHINE_ID,
            "measurements": measurements,
            "alerts": alerts,
            "events": events,
            "counts": {
                "measurements": len(measurements),
                "alerts": len(alerts),
                "events": len(events),
            },
            "demo": True,
        },
        demo=True,
    )
