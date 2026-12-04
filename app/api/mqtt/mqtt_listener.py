"""
mqtt_listener.py
----------------
Écoute les messages MQTT (topic dialysis/machine/#)
Traitement automatique :
- Réception d'image JPEG (topic: dialysis/machine/{machine_id}/image)
- Analyse IA / OCR via qwen_api
- Validation des données (monitoring.validation)
- Sauvegarde dans Django (LiveMeasurement + image) avec la provenance
- Détection des alertes avec cooldown et escalade, notifications n8n
- Support rétrocompatible des payloads JSON telemetry

Règle fondamentale : une extraction en échec ne produit **jamais** de mesure
simulée. La mesure est enregistrée sans valeur, avec un statut explicite
d'échec d'extraction, afin que l'incident reste visible sans être confondu
avec une mesure de patient.
"""

import os
import sys
import json
import time
import base64
import binascii
import requests
import logging

# ===================== Django setup =====================
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
DJANGO_ROOT = os.path.join(REPO_ROOT, "app", "api", "django")
AI_ROOT = os.path.join(REPO_ROOT, "app", "api", "ai")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
sys.path.insert(0, DJANGO_ROOT)
sys.path.insert(0, AI_ROOT)
import django
django.setup()

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone as dj_timezone
from machines.models import Machine
from seances.models import Seance
from monitoring.models import LiveMeasurement
from monitoring.validation import validate_dialysis_data
from monitoring.alerte import analyser_mesure
from monitoring.observability import new_correlation_id, record_event
from monitoring.provenance import (
    SOURCE_AI_OCR,
    SOURCE_MQTT_IMAGE,
    SOURCE_TELEMETRY,
    is_simulated,
    normalise_source_declaree,
)

# ===================== Config =====================
MQTT_BROKER = os.environ.get("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", 1883))
MQTT_TOPIC = os.environ.get("MQTT_TOPIC", "dialysis/machine/#")
MQTT_CLIENT_ID = os.environ.get("MQTT_CLIENT_ID", "django-mqtt-listener")
MQTT_USERNAME = os.environ.get("MQTT_USERNAME") or None
MQTT_PASSWORD = os.environ.get("MQTT_PASSWORD") or None
# TLS optionnel : active l'ecoute securisee (8883) sans casser le mode local.
MQTT_USE_TLS = os.environ.get("MQTT_USE_TLS", "").lower() in ("1", "true", "yes", "on")
MQTT_CA_CERT = os.environ.get("MQTT_CA_CERT") or None
AI_SERVICE_URL = os.environ.get("AI_SERVICE_URL", "http://127.0.0.1:8001/analyze/")
AI_SERVICE_TIMEOUT = float(os.environ.get("AI_SERVICE_TIMEOUT_SECONDS", "10"))

# Enrichissement par les six agents. Désactivé par défaut : l'ingestion MQTT
# ne doit jamais dépendre d'un modèle ni d'un webhook. Quand il est activé,
# la détection déterministe reste inchangée mais chaque alerte est en plus
# expliquée (FR/AR) et un conseil est généré. `AGENT_ENRICHMENT_USE_AI=0`
# permet de tester l'orchestration sans appel IA.
AGENT_ENRICHMENT_ENABLED = os.environ.get(
    "AGENT_ENRICHMENT_ENABLED", ""
).lower() in ("1", "true", "yes", "on")
AGENT_ENRICHMENT_USE_AI = os.environ.get(
    "AGENT_ENRICHMENT_USE_AI", "1"
).lower() not in ("0", "false", "no", "off")

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("mqtt.listener")

# Limite de taille d'image et types acceptes. La limite est configurable via
# l'environnement (MAX_IMAGE_BYTES) et appliquee *avant* toute ecriture disque
# ou appel au service IA : une image hors limite ou d'un type inconnu est
# rejetee surement, sans jamais produire de mesure.
MAX_IMAGE_BYTES = int(
    os.environ.get("MAX_IMAGE_BYTES", str(getattr(settings, "MAX_IMAGE_BYTES", 5 * 1024 * 1024)))
)

# Signatures binaires reconnues (JPEG, PNG, WEBP). Ces formats couvrent les
# captures d'ecran des generateurs et les exports des clients edge.
IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)
WEBP_SIGNATURE = (b"RIFF", b"WEBP")


def validate_image_payload(image_bytes: bytes) -> tuple[bool, str, str | None]:
    """Valide une image avant traitement.

    Renvoie ``(ok, raison, mime)``. Aucune exception n'est levee : l'appelant
    decide du comportement (journalisation + rejet).
    """
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        return False, "image_vide", None

    size = len(image_bytes)
    if size > MAX_IMAGE_BYTES:
        return False, f"image_trop_volumineuse:{size}>{MAX_IMAGE_BYTES}", None

    head = bytes(image_bytes[:16])
    for signature, mime in IMAGE_SIGNATURES:
        if head.startswith(signature):
            return True, "ok", mime

    if (
        len(head) >= 12
        and head.startswith(WEBP_SIGNATURE[0])
        and head[8:12] == WEBP_SIGNATURE[1]
    ):
        return True, "ok", "image/webp"

    return False, "type_image_non_supporte", None

# Ensure media upload directory exists
MEDIA_MACHINE_DIR = os.path.join(settings.MEDIA_ROOT, "machine_images")
os.makedirs(MEDIA_MACHINE_DIR, exist_ok=True)

# Identifiants techniques transmis par l'équipement, pas des mesures.
TECHNICAL_KEYS = {
    "machine_id",
    "raspi_id",
    "message_id",
    "msg_id",
    "timestamp",
    "_source",
    "_model",
    "_latency_ms",
    "image_b64",
}


def _extract_message_id(data: dict, topic: str) -> str | None:
    """Récupère l'identifiant de message pour écarter les doublons."""
    for key in ("message_id", "msg_id", "_message_id"):
        value = data.get(key)
        if value:
            return str(value)[:128]
    return None


def _already_processed(message_id: str) -> bool:
    if not message_id:
        return False
    return LiveMeasurement.objects.filter(message_id=message_id).exists()


def _detect_alerts(measurement, correlation_id):
    """Détection déterministe, avec enrichissement agents facultatif.

    Par défaut, seule `monitoring.alerte.analyser_mesure` est appelée : aucun
    appel IA ni réseau. Si `AGENT_ENRICHMENT_ENABLED` est vrai, le superviseur
    d'agents exécute la même détection puis explique chaque alerte et produit
    un conseil. Toute erreur d'enrichissement est journalisée et ne peut pas
    empêcher l'ingestion : on retombe alors sur la détection déterministe.

    Retourne une liste (les modèles d'alerte en mode standard, leur forme
    sérialisée en mode enrichi) ; seul le nombre est utilisé par l'appelant.
    """
    if AGENT_ENRICHMENT_ENABLED:
        try:
            from monitoring.agents.orchestration import run_alert_workflow

            result = run_alert_workflow(
                measurement,
                analyze=True,
                notify=False,
                use_ai=AGENT_ENRICHMENT_USE_AI,
                correlation_id=correlation_id,
            )
            alerts = list((result.output or {}).get("alerts", []) or [])
            logger.info(
                "[AGENTS] enrichissement terminé (statut=%s, alertes=%d)",
                result.status,
                len(alerts),
            )
            return alerts
        except Exception:  # l'enrichissement ne doit jamais bloquer l'ingestion
            logger.exception(
                "[AGENTS] enrichissement indisponible : détection déterministe seule"
            )

    return analyser_mesure(measurement) or []


def _analyse_image(
    machine_id: str, image_bytes: bytes, correlation_id: str, image_mime: str = "image/jpeg"
):
    """Appelle le service IA et renvoie (charge utile, métadonnées).

    En cas d'indisponibilité du service, aucune valeur n'est inventée :
    la charge utile est vide et le statut d'extraction vaut FAILED.
    """
    started = time.monotonic()
    metadata = {
        "extraction_source": "qwen_api",
        "extraction_model": None,
        "extraction_status": "FAILED",
        "extraction_latency_ms": None,
        "error": None,
    }
    try:
        response = requests.post(
            AI_SERVICE_URL,
            files={"file": (f"frame_{machine_id}", image_bytes, image_mime)},
            timeout=AI_SERVICE_TIMEOUT,
        )
        metadata["extraction_latency_ms"] = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            metadata["error"] = f"HTTP {response.status_code}"
            logger.warning(
                "[AI] Service indisponible (HTTP %s) — aucune mesure produite",
                response.status_code,
            )
            record_event(
                "AI",
                component="qwen_api",
                severity="ERROR",
                message=f"Service IA : réponse HTTP {response.status_code}",
                correlation_id=correlation_id,
                duration_ms=metadata["extraction_latency_ms"],
            )
            return {}, metadata

        payload = response.json()
        if not isinstance(payload, dict):
            metadata["error"] = "Réponse JSON inattendue"
            return {}, metadata

        metadata["extraction_source"] = payload.get("_source") or "qwen_ollama"
        metadata["extraction_model"] = payload.get("_model") or payload.get("model")
        metadata["extraction_status"] = payload.get("extraction_status")
        if metadata["extraction_status"] not in {"OK", "PARTIAL", "NO_DATA", "FAILED"}:
            if payload.get("error") or payload.get("status") in {"error", "unavailable"}:
                metadata["extraction_status"] = "FAILED"
            else:
                extracted_count = sum(payload.get(key) is not None for key in (
                    "qb", "pa", "pv", "ptm", "uf_volume", "uf_rate", "heparin"
                ))
                metadata["extraction_status"] = (
                    "NO_DATA" if extracted_count == 0
                    else "OK" if extracted_count == 7
                    else "PARTIAL"
                )
        if payload.get("error"):
            metadata["extraction_status"] = "FAILED"
            metadata["error"] = str(payload["error"])[:300]
        return payload, metadata
    except Exception as exc:
        metadata["extraction_latency_ms"] = int((time.monotonic() - started) * 1000)
        metadata["error"] = type(exc).__name__
        logger.warning(
            "[AI] Service IA injoignable (%s) — aucune mesure produite",
            type(exc).__name__,
        )
        record_event(
            "AI",
            component="qwen_api",
            severity="ERROR",
            message=f"Service IA injoignable ({type(exc).__name__})",
            correlation_id=correlation_id,
            duration_ms=metadata["extraction_latency_ms"],
        )
        return {}, metadata


def _store_measurement(
    seance,
    payload,
    validation,
    metadata,
    message_id,
    received_at,
    correlation_id,
    acquisition_source=None,
):
    """Enregistre la mesure et sa provenance. Retourne (measurement, created).

    ``acquisition_source`` décrit le canal d'acquisition (upload démo, image
    MQTT, télémétrie). Il est distinct de ``extraction_source`` qui décrit le
    moteur OCR ayant lu l'image (Gemini, Ollama...). Sans cette séparation, la
    provenance OCR écrasait le canal d'acquisition.
    """
    validated = validation["validated_data"]
    extraction_status = metadata.get("extraction_status") or "FAILED"

    if extraction_status in {"FAILED", "NO_DATA"} or validation["status"] == "INVALID":
        # Extraction en échec ou Totally rejetée : la ligne est conservée pour
        # la traçabilité, mais elle ne porte AUCUNE valeur.
        validated = {key: None for key in validated}

    try:
        with transaction.atomic():
            measurement = LiveMeasurement.objects.create(
                seance=seance,
                Debit_sang=validated.get("qb"),
                PA=validated.get("pa"),
                PV=validated.get("pv"),
                PTM=validated.get("ptm"),
                Volume_UF=validated.get("uf_volume"),
                Taux_UF=validated.get("uf_rate"),
                Heparine=validated.get("heparin"),
                image=payload.get("_image_path"),
                source=normalise_source_declaree(
                    acquisition_source or payload.get("_source"),
                    defaut=SOURCE_AI_OCR,
                )[0],
                status_validation=validation["status"],
                message_id=message_id,
                received_at=received_at,
                extraction_source=metadata.get("extraction_source"),
                extraction_model=metadata.get("extraction_model"),
                extraction_status=extraction_status,
                extraction_latency_ms=metadata.get("extraction_latency_ms"),
                field_status=validation.get("field_status", {}),
                validation_errors=validation.get("errors", []),
                rules_version=validation.get("rules_version"),
            )
        return measurement, True
    except IntegrityError:
        # Doublon : la même publication a déjà été traitée.
        logger.info("[DB] Message déjà traité (message_id=%s)", message_id)
        return None, False
    except Exception as exc:
        logger.error("[DB] Échec de persistance : %s", type(exc).__name__)
        record_event(
            "PERSISTENCE",
            component="live_measurements",
            severity="ERROR",
            message=f"Persistance impossible ({type(exc).__name__})",
            correlation_id=correlation_id,
        )
        return None, False


def process_and_save_image(
    machine_id: str,
    image_bytes: bytes,
    message_id: str | None = None,
    source: str | None = None,
) -> bool:
    """
    Pipeline complet : Image -> IA -> Validation -> DB -> Alertes -> Dashboard

    ``source`` est le canal d'acquisition (ex. DEMO_IMAGE_UPLOAD). Il est
    conservé tel quel sur la mesure, indépendamment du moteur OCR utilisé.
    """
    correlation_id = new_correlation_id(f"mqtt-{machine_id}")
    logger.info(
        "[MQTT] Image reçue machine=%s (%s octets, correlation=%s)",
        machine_id,
        len(image_bytes),
        correlation_id,
    )

    if message_id and _already_processed(message_id):
        logger.info("[MQTT] Doublon ignoré (message_id=%s)", message_id)
        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="INFO",
            message="Message dupliqué ignoré",
            correlation_id=correlation_id,
            details={"message_id": message_id, "machine_id": machine_id},
        )
        return False

    # 0. Validation de l'image (taille + type) AVANT toute ecriture disque et
    # avant l'appel au service IA. Un rejet ne produit aucune mesure.
    image_ok, image_reason, image_mime = validate_image_payload(image_bytes)
    if not image_ok:
        logger.warning(
            "[MQTT] Image rejetee machine=%s (%s)", machine_id, image_reason
        )
        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="WARNING",
            message="Image rejetee (validation type/taille)",
            correlation_id=correlation_id,
            details={
                "machine_id": machine_id,
                "message_id": message_id,
                "raison": image_reason,
            },
        )
        return False

    # 1. Sauvegarder l'image sur disque
    extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[image_mime]
    filename = f"frame_{machine_id}_{int(time.time())}{extension}"
    rel_path = f"machine_images/{filename}"
    full_path = os.path.join(settings.MEDIA_ROOT, rel_path)

    # Le volume media peut manquer ou avoir ete nettoye : l'echec d'ecriture
    # de l'image ne doit pas faire perdre la mesure clinique. Le repertoire
    # est donc recree a chaque appel, et l'erreur est tracee.
    try:
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(image_bytes)
        logger.info("[STORAGE] Image enregistrée (%s)", rel_path)
    except OSError as exc:
        logger.error("[STORAGE] Image non enregistree (%s)", type(exc).__name__)
        record_event(
            "ACQUISITION",
            component="media",
            severity="WARNING",
            message=f"Image non enregistree sur le volume media ({type(exc).__name__})",
            correlation_id=correlation_id,
        )
        rel_path = None

    # 2. Transmission au service IA (qwen_api.py)
    ai_raw_data, metadata = _analyse_image(machine_id, image_bytes, correlation_id, image_mime)
    ai_raw_data = dict(ai_raw_data or {})
    ai_raw_data["_image_path"] = rel_path

    # 3. Validation des données
    val_result = validate_dialysis_data(ai_raw_data)
    validated_data = val_result["validated_data"]
    status_val = val_result["status"]
    logger.info(
        "[VALIDATION] statut=%s extraction=%s erreurs=%s",
        status_val,
        metadata.get("extraction_status"),
        val_result["errors"],
    )
    record_event(
        "VALIDATION",
        component="monitoring.validation",
        severity="WARNING" if status_val != "VALIDATED" else "INFO",
        message=f"Validation : {status_val}",
        correlation_id=correlation_id,
        details={
            "status": status_val,
            "extraction_status": metadata.get("extraction_status"),
            "errors": val_result["errors"],
        },
    )

    # 4. La machine doit être enregistrée explicitement; ne pas en créer une
    # automatiquement à partir d'un identifiant reçu sur le broker.
    machine = Machine.objects.filter(machine_id=machine_id).first()
    if machine is None:
        logger.warning("[ACQUISITION] Machine inconnue '%s' — mesure ignorée", machine_id)
        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="WARNING",
            message="Image reçue pour une machine inconnue",
            correlation_id=correlation_id,
            details={"machine_id": machine_id, "message_id": message_id},
        )
        return False

    seance = Seance.objects.filter(machine=machine, status="en cours").first()
    if not seance:
        # Ne pas rattacher l'image et ses valeurs à une séance déjà close.
        logger.info("[ACQUISITION] Aucune séance en cours sur %s : image ignorée.", machine_id)
        return False

    # 5. Persistance dans Django (LiveMeasurement) avec provenance
    measurement, created = _store_measurement(
        seance,
        ai_raw_data,
        val_result,
        metadata,
        message_id,
        dj_timezone.now(),
        correlation_id,
        acquisition_source=source,
    )
    if not created:
        return False
    logger.info(
        "[DB] Mesure enregistrée %s | machine=%s | séance=%s | statut=%s",
        measurement.id,
        machine_id,
        seance.id,
        measurement.status_validation,
    )

    # 6. Détection des alertes (seules les mesures exploitables sont évaluées)
    alerts = _detect_alerts(measurement, correlation_id)
    if alerts:
        logger.info("[DECISION] %d alerte(s) créée(s).", len(alerts))
    record_event(
        "DECISION",
        component="monitoring.alerte",
        severity="INFO",
        message=f"{len(alerts)} alerte(s) créée(s)",
        correlation_id=correlation_id,
        details={
            "alerts": len(alerts),
            "validation_status": measurement.status_validation,
            "message_id": message_id,
        },
    )

    logger.info("[DASHBOARD] Données disponibles pour la machine %s", machine_id)
    return True


def save_telemetry_measurement(data: dict) -> bool:
    """
    Traitement d'un payload JSON telemetry standard.
    """
    correlation_id = new_correlation_id("mqtt-telemetry")
    machine_id = data.get("machine_id")
    if not machine_id:
        # Aucune machine ne peut être devinée : un message sans identifiant
        # de machine est rejeté plutôt que rattaché à une machine par défaut.
        logger.warning("[ACQUISITION] Message sans machine_id — ignoré.")
        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="WARNING",
            message="Message telemetry sans machine_id",
            correlation_id=correlation_id,
        )
        return False

    message_id = _extract_message_id(data, machine_id)
    if message_id and _already_processed(message_id):
        logger.info("[MQTT] Doublon ignoré (message_id=%s)", message_id)
        return False

    received_at = dj_timezone.now()
    timestamp = data.get("timestamp")
    if timestamp:
        try:
            from django.utils.dateparse import parse_datetime

            parsed = parse_datetime(str(timestamp))
            if parsed is not None:
                if dj_timezone.is_naive(parsed):
                    parsed = dj_timezone.make_aware(parsed, dj_timezone.utc)
                received_at = parsed
        except Exception:
            logger.warning("[ACQUISITION] Horodatage illisible : %r", timestamp)

    # Les métadonnées techniques ne sont pas des mesures : elles sont
    # retirées avant validation.
    payload = {key: value for key, value in data.items() if key not in TECHNICAL_KEYS}
    val_result = validate_dialysis_data(payload)

    metadata = {
        "extraction_source": data.get("_source", SOURCE_TELEMETRY),
        "extraction_model": data.get("_model"),
        # La telemetrie ne transite pas par un modele : le statut d'extraction
        # est celui de la validation. `FAILED` reste reserve a un echec
        # d'extraction effectif (service IA injoignable, reponse de modele
        # illisible) ; un payload vide ou entierement rejete vaut `NO_DATA`.
        "extraction_status": val_result.get("extraction_status", "NO_DATA"),
        "extraction_latency_ms": data.get("_latency_ms"),
    }

    try:
        machine = Machine.objects.filter(machine_id=machine_id).first()
        if not machine:
            logger.warning("[ACQUISITION] Machine inconnue '%s' — mesure ignorée", machine_id)
            record_event(
                "ACQUISITION",
                component="mqtt",
                severity="WARNING",
                message="Télémétrie reçue pour une machine inconnue",
                correlation_id=correlation_id,
                details={"machine_id": machine_id, "message_id": message_id},
            )
            return False

        seance = Seance.objects.filter(machine=machine, status="en cours").first()
        if not seance:
            # Même correctif que l'API : ne jamais rattacher une mesure à une
            # séance terminée ou annulée, cela corrompt son historique et son
            # rapport. La mesure est écartée, et on le dit.
            logger.info(
                "[ACQUISITION] Aucune séance en cours sur %s : mesure ignorée.", machine_id
            )
            return False

        measurement, created = _store_measurement(
            seance,
            {**payload, "_source": data.get("_source", "telemetry")},
            val_result,
            metadata,
            message_id,
            received_at,
            correlation_id,
            acquisition_source=normalise_source_declaree(
                data.get("_source"),
                defaut=SOURCE_TELEMETRY,
            )[0],
        )
        if not created:
            return False

        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="INFO",
            message="Telemetrie recue et enregistree",
            correlation_id=correlation_id,
            details={
                "machine_id": machine_id,
                "message_id": message_id,
                "validation_status": val_result["status"],
            },
        )
        record_event(
            "VALIDATION",
            component="monitoring.validation",
            severity="WARNING" if val_result["status"] != "VALIDATED" else "INFO",
            message=f"Validation : {val_result['status']}",
            correlation_id=correlation_id,
            details={"status": val_result["status"], "errors": val_result["errors"]},
        )

        alerts = _detect_alerts(measurement, correlation_id)
        logger.info(
            "[DB] Télémétrie enregistrée %s (machine=%s, alertes=%s)",
            measurement.id,
            machine_id,
            len(alerts),
        )
        record_event(
            "DECISION",
            component="monitoring.alerte",
            severity="INFO",
            message=f"{len(alerts)} alerte(s) creee(s)",
            correlation_id=correlation_id,
            details={"alerts": len(alerts), "message_id": message_id},
        )
        return True
    except Exception as e:
        logger.error("[ERROR] save_telemetry_measurement : %s", type(e).__name__)
        record_event(
            "PERSISTENCE",
            component="mqtt",
            severity="ERROR",
            message=f"Échec du traitement telemetry ({type(e).__name__})",
            correlation_id=correlation_id,
        )
        return False


def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0 or str(reason_code) == "Success":
        logger.info("[MQTT] Connecté à %s:%s", MQTT_BROKER, MQTT_PORT)
        client.subscribe(MQTT_TOPIC)
        logger.info("[MQTT] Abonnement → %s", MQTT_TOPIC)
        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="INFO",
            message="Connexion au broker établie",
        )
    else:
        logger.error("[MQTT] Échec de connexion : %s", reason_code)
        record_event(
            "ACQUISITION",
            component="mqtt",
            severity="ERROR",
            message=f"Échec de connexion au broker ({reason_code})",
        )


def _resolve_image_source(data):
    """Canal d'acquisition declare pour une image JSON.

    Un upload de demonstration doit conserver ``DEMO_IMAGE_UPLOAD`` (ou
    ``DEMO_IMAGE_SYNTHETIC``) sur la mesure, meme si l'OCR est realise par
    Ollama. Seules les sources simulees (prefixe ``DEMO_``) sont acceptees
    depuis la charge utile : un client MQTT ne doit pas pouvoir se declarer
    source clinique attestee. Toute autre valeur retombe sur ``MQTT_IMAGE``.
    """
    declared, _provided = normalise_source_declaree(
        (data or {}).get("_source"), defaut=SOURCE_MQTT_IMAGE
    )
    return declared if is_simulated(declared) else SOURCE_MQTT_IMAGE


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties=None):
    logger.warning("[MQTT] Déconnexion du broker (%s)", reason_code)
    record_event(
        "ACQUISITION",
        component="mqtt",
        severity="WARNING",
        message=f"Déconnexion du broker ({reason_code})",
    )


def on_message(client, userdata, msg):
    try:
        topic_parts = msg.topic.split("/")
        # format: dialysis/machine/{machine_id}/image OU dialysis/machine/{machine_id}
        machine_id = None
        if len(topic_parts) >= 3 and topic_parts[2]:
            machine_id = topic_parts[2]

        is_image_topic = (len(topic_parts) >= 4 and topic_parts[3] == "image") or msg.topic.endswith("/image")

        # Cas 1: Image binaire JPEG reçue
        if is_image_topic:
            if not machine_id:
                logger.warning("[MQTT] Image reçue sans machine_id — ignorée.")
                return
            process_and_save_image(machine_id, msg.payload, source=SOURCE_MQTT_IMAGE)
            return

        # Cas 2: Payload JSON
        try:
            if len(msg.payload) > getattr(settings, "MAX_PAYLOAD_BYTES", 256 * 1024):
                logger.warning("[MQTT] Payload JSON trop volumineux — ignoré.")
                return
            # `utf-8-sig` tolere un eventuel BOM en tete de payload.
            payload_str = msg.payload.decode("utf-8-sig")
            data = json.loads(payload_str)

            if not isinstance(data, dict):
                raise ValueError("payload JSON non objet")

            # Si le JSON contient une image base64 dans le champ 'image_b64'
            if "image_b64" in data:
                if not machine_id:
                    logger.warning("[MQTT] Image base64 reçue sans machine_id — ignorée.")
                    return
                try:
                    img_bytes = base64.b64decode(data["image_b64"], validate=True)
                except (binascii.Error, ValueError, TypeError):
                    logger.warning("[MQTT] Champ image_b64 illisible — ignore.")
                    return
                process_and_save_image(
                    machine_id,
                    img_bytes,
                    message_id=_extract_message_id(data, msg.topic),
                    source=_resolve_image_source(data),
                )
            else:
                save_telemetry_measurement(data)
        except UnicodeDecodeError:
            # Traiter comme une image binaire si le décodage utf-8 échoue
            if not machine_id:
                logger.warning("[MQTT] Payload binaire sans machine_id — ignoré.")
                return
            process_and_save_image(machine_id, msg.payload, source=SOURCE_MQTT_IMAGE)
        except ValueError as exc:
            logger.warning("[MQTT] Payload invalide : %s", exc)

    except Exception as e:
        logger.error("[ERROR] on_message : %s", type(e).__name__)


def main():
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        logger.error("Installer paho-mqtt : pip install paho-mqtt")
        sys.exit(1)

    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=MQTT_CLIENT_ID)
    except AttributeError:
        client = mqtt.Client(client_id=MQTT_CLIENT_ID)

    # Authentification et TLS : optionnels. Sans MQTT_USERNAME, le
    # comportement local (broker de developpement, acces anonyme) est
    # inchange. En production, ces valeurs viennent de l'environnement.
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    if MQTT_USE_TLS:
        try:
            client.tls_set(ca_certs=MQTT_CA_CERT)
        except Exception as exc:  # pragma: no cover - depend de l'environnement
            logger.error("[MQTT] Configuration TLS invalide : %s", type(exc).__name__)
            sys.exit(1)

    client.on_connect = on_connect
    client.on_message = on_message
    try:
        client.on_disconnect = on_disconnect
    except Exception:  # pragma: no cover
        pass

    logger.info("=" * 60)
    logger.info("  MQTT Listener — PFA-Dialyse")
    logger.info("  Broker  : %s:%s", MQTT_BROKER, MQTT_PORT)
    logger.info("  Topic   : %s", MQTT_TOPIC)
    logger.info("  AI      : %s", AI_SERVICE_URL)
    logger.info("=" * 60)

    while True:
        try:
            client.connect(MQTT_BROKER, MQTT_PORT, 60)
            client.loop_forever()
        except Exception as e:
            logger.error("[MQTT] Connexion perdue : %s → nouvel essai dans 5s", type(e).__name__)
            record_event(
                "ACQUISITION",
                component="mqtt",
                severity="ERROR",
                message=f"Connexion au broker perdue ({type(e).__name__})",
            )
            time.sleep(5)


if __name__ == "__main__":
    main()
