"""
monitoring/alerte.py
--------------------
Moteur de décision déterministe : comparaison d'une mesure validée aux seuils
configurés pour la séance, gestion du cooldown, escalation et cycle de vie des
alertes.

Principes :
  * aucune décision n'est prise par un modèle génératif ;
  * les seuils proviennent de la séance (ou des valeurs par défaut) ;
  * une mesure dont l'extraction a échoué ou dont la validation a été
    rejetée ne déclenche aucune alerte ;
  * un cooldown ne masque jamais une dégradation materially plus importante ;
  * chaque action sur une alerte est tracée (qui, quand, pourquoi).
"""

import logging
import requests
from datetime import timedelta
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from django.conf import settings
from monitoring.provenance import (
    est_alerte_clinique,
    is_simulated,
    marqueur_source,
)

logger = logging.getLogger(__name__)

SEUILS_DEFAUT = {
    "Debit_sang": {"min": 150, "max": 400, "crit_min": 100, "crit_max": 450, "unite": "mL/min",  "label": "Débit sanguin"},
    "PA":         {"min": 90,  "max": 180, "crit_min": 70,  "crit_max": 200, "unite": "mmHg",    "label": "Pression artérielle"},
    "PV":         {"min": 50,  "max": 250, "crit_min": 30,  "crit_max": 280, "unite": "mmHg",    "label": "Pression veineuse"},
    "PTM":        {"min": -50, "max": 300, "crit_min": -80, "crit_max": 350, "unite": "mmHg",    "label": "Pression transmembranaire"},
    "Taux_UF":    {"min": 0,   "max": 1000,"crit_min": 0,   "crit_max": 1200,"unite": "mL/h",    "label": "Taux UF"},
    "Volume_UF":  {"min": 0,   "max": 4000,"crit_min": 0,   "crit_max": 5000,"unite": "mL",      "label": "Volume UF"},
    "Heparine":   {"min": 0,   "max": 2000,"crit_min": 0,   "crit_max": 2500,"unite": "UI/h",    "label": "Héparine"},
}

COOLDOWN_MINUTES = 15

# Gravités comparables entre elles : une escalade est un passage à un niveau
# plus élevé dans cette échelle.
NIVEAUX_GRAVITE = {"LOW": 1, "MEDIUM": 2, "YELLOW": 2, "HIGH": 3, "RED": 3, "CRITIQUE": 3}

# Anti-repetition des signalements de configuration : (seance, champ) ->
# horodatage du dernier signalement.
_SIGN_WARNED = {}


def _check_sign_convention(seance, champ, valeur, s):
    """Signale une incoherence entre la convention de signe lue et les seuils.

    Certains generateurs affichent une pression arterielle negative (le
    repere de la machine est alors inverse) alors que les seuils de la
    seance suppose une convention positive. Dans ce cas, chaque mesure
    declenche une alerte critique alors que la pression est normale.

    Ce n'est pas une erreur de mesure : c'est une incoherence de
    configuration. Elle est signalee comme evenement technique, et les
    seuils ne sont PAS modifies : leur correction releve d'une decision
    clinique.
    """
    minimum = s.get("min")
    if minimum is None or minimum <= 0 or valeur >= 0:
        return
    key = (str(seance.id), champ)
    now = timezone.now()
    last = _SIGN_WARNED.get(key)
    if last is not None and (now - last) < timedelta(hours=1):
        return
    _SIGN_WARNED[key] = now
    logger.warning(
        "Seuil de %s incoherent avec la convention de signe observee "
        "(seuil min=%s, mesure=%s) — configuration a valider",
        champ,
        minimum,
        valeur,
    )
    from monitoring.observability import record_event

    record_event(
        "DECISION",
        component="alerte.config",
        severity="WARNING",
        message=(
            f"Convention de signe incoherente pour {champ} : seuil min {minimum}, "
            f"mesure {valeur}. Les seuils de la seance suppose une convention "
            "positive ; a faire valider par l'equipe soignante."
        ),
        details={
            "seance_id": str(seance.id),
            "parameter": champ,
            "threshold_min": minimum,
            "measured_value": valeur,
        },
    )


def _cooldown_minutes():
    return int(getattr(settings, "ALERT_COOLDOWN_MINUTES", COOLDOWN_MINUTES))


def _worsening_margin():
    return float(getattr(settings, "ALERT_WORSENING_MARGIN", 0.20))


def _seance_thresholds(seance):
    """Grille de seuils effective pour une séance (séance ou valeurs par défaut)."""
    return {
        "Debit_sang": {
            "min": getattr(seance, "blood_flow_min", 150),
            "max": getattr(seance, "blood_flow_max", 400),
            "crit_min": getattr(seance, "blood_flow_critical_low", 100),
            "crit_max": getattr(seance, "blood_flow_critical_high", 450),
            "unite": "mL/min", "label": "Débit sanguin"
        },
        "PA": {
            "min": getattr(seance, "arterial_pressure_min", 90),
            "max": getattr(seance, "arterial_pressure_max", 180),
            "crit_min": getattr(seance, "arterial_pressure_critical_low", 70),
            "crit_max": getattr(seance, "arterial_pressure_critical_high", 200),
            "unite": "mmHg", "label": "Pression artérielle"
        },
        "PV": {
            "min": getattr(seance, "venous_pressure_min", 50),
            "max": getattr(seance, "venous_pressure_max", 250),
            "crit_min": getattr(seance, "venous_pressure_critical_low", 30),
            "crit_max": getattr(seance, "venous_pressure_critical_high", 280),
            "unite": "mmHg", "label": "Pression veineuse"
        },
        "PTM": {
            "min": getattr(seance, "tmp_min", -50),
            "max": getattr(seance, "tmp_max", 300),
            "crit_min": getattr(seance, "tmp_critical_low", -80),
            "crit_max": getattr(seance, "tmp_critical_high", 350),
            "unite": "mmHg", "label": "Pression transmembranaire"
        },
        "Taux_UF": {
            "min": getattr(seance, "uf_rate_min", 0),
            "max": getattr(seance, "uf_rate_max", 1000),
            "crit_min": 0,
            "crit_max": getattr(seance, "uf_rate_critical_high", 1200),
            "unite": "mL/h", "label": "Taux UF"
        },
        "Volume_UF": {
            "min": getattr(seance, "uf_volume_min", 0),
            "max": getattr(seance, "uf_volume_max", 4000),
            "crit_min": 0,
            "crit_max": getattr(seance, "uf_volume_critical_high", 5000),
            "unite": "mL", "label": "Volume UF"
        },
        "Heparine": {
            "min": getattr(seance, "heparin_min", 0),
            "max": getattr(seance, "heparin_max", 2000),
            "crit_min": 0,
            "crit_max": getattr(seance, "heparin_critical_high", 2500),
            "unite": "UI/h", "label": "Héparine"
        },
    }


def enqueue_n8n_notification(alert_obj):
    from monitoring.models import NotificationOutbox
    NotificationOutbox.objects.get_or_create(
        alert=alert_obj, channel="n8n",
        defaults={"next_attempt_at": timezone.now()},
    )


def _mark_outbox(alert_obj, status, error=None, sent_at=None):
    """Reflète l'issue d'un envoi immédiat dans la file de notifications.

    Sans cette synchronisation, une alerte HIGH déclenche un envoi immédiat
    *et* une ligne d'outbox : le traitement différé de la file renverrait le
    même webhook une seconde fois. La ligne unique (alerte, canal) reste la
    référence : elle est marquée `SENT` en cas de succès, ou laissée
    `PENDING`/mise en échec pour un réessai borné.
    """
    from monitoring.models import NotificationOutbox

    row = NotificationOutbox.objects.filter(
        alert=alert_obj, channel="n8n"
    ).first()
    if row is None:
        return
    row.status = status
    row.last_error = (error or "")[:120] or None
    if status == "SENT":
        row.sent_at = sent_at or timezone.now()
    row.save(update_fields=["status", "last_error", "sent_at", "updated_at"])


def dispatch_n8n_critical_risk(alert_obj, measurement, seance):
    """
    Envoie le payload de risque critique au webhook n8n configuré.

    L'échec d'envoi est tracé (événement technique) mais n'interrompt pas le
    traitement : l'alerte reste visible dans le tableau de bord. L'issue est
    reportée dans la file de notifications (`NotificationOutbox`) afin qu'un
    envoi réussi ne soit pas répété par `process_notification_outbox`.
    """
    n8n_url = getattr(settings, 'N8N_CRITICAL_RISK_WEBHOOK_URL', 'http://localhost:5678/webhook/dialysis-critical-risk')
    payload = {
        "machine_id": getattr(seance.machine, "machine_id", "M001") if seance.machine else "M001",
        "seance_id": str(seance.id),
        "patient_id": str(seance.patient.id) if seance.patient else None,
        "parameter": alert_obj.alert_type,
        "danger_level": alert_obj.danger_level,
        "message": alert_obj.message,
        "recommended_action": alert_obj.recommended_action,
        "timestamp": alert_obj.timestamp.isoformat() if hasattr(alert_obj, 'timestamp') and alert_obj.timestamp else timezone.now().isoformat(),
        "ready": True,
        "risque_critique": True,
        "measurement": {
            "Qb": measurement.Debit_sang,
            "PA": measurement.PA,
            "PV": measurement.PV,
            "PTM": measurement.PTM,
            "UF_rate": measurement.Taux_UF,
            "UF_volume": measurement.Volume_UF,
            "Heparin": measurement.Heparine,
        }
    }

    try:
        response = requests.post(n8n_url, json=payload, timeout=5)
        response.raise_for_status()
        logger.info("Critical alert webhook sent (status=%s)", response.status_code)
        _mark_outbox(alert_obj, "SENT", sent_at=timezone.now())
        from monitoring.observability import record_event
        record_event(
            "NOTIFICATION",
            component="n8n",
            severity="INFO",
            message="Webhook risque critique envoyé",
            details={"status_code": response.status_code, "parameter": alert_obj.alert_type},
        )
        return True
    except requests.RequestException as exc:
        logger.warning("Critical alert webhook failed (%s)", type(exc).__name__)
        # La ligne reste PENDING : le traitement différé bornera les réessais.
        _mark_outbox(alert_obj, "PENDING", error=type(exc).__name__)
        from monitoring.observability import record_event
        record_event(
            "NOTIFICATION",
            component="n8n",
            severity="ERROR",
            message=f"Échec d'envoi du webhook risque critique ({type(exc).__name__})",
            details={"parameter": alert_obj.alert_type},
        )
        return False


def _evaluate(valeur, s):
    """Compare une valeur aux seuils. Retourne (niveau, message, seuil, type)."""
    label = s["label"]
    unite = s["unite"]

    if s["crit_min"] is not None and valeur < s["crit_min"]:
        return (
            "HIGH",
            f"🔴 CRITIQUE — {label} très bas : {valeur} {unite} (seuil critique min: {s['crit_min']} {unite})",
            s["crit_min"],
            "critical_min",
            "Suivre sans délai le protocole d'escalade clinique de l'établissement "
            "et confirmer la mesure; ne pas attendre un conseil automatisé.",
        )
    if s["crit_max"] is not None and valeur > s["crit_max"]:
        return (
            "HIGH",
            f"🔴 CRITIQUE — {label} très élevé : {valeur} {unite} (seuil critique max: {s['crit_max']} {unite})",
            s["crit_max"],
            "critical_max",
            "Suivre sans délai le protocole d'escalade clinique de l'établissement "
            "et confirmer la mesure; ne pas modifier la prescription sur la seule base de cette alerte.",
        )
    if s["min"] is not None and valeur < s["min"]:
        return (
            "MEDIUM",
            f"🟡 ATTENTION — {label} bas : {valeur} {unite} (min normal: {s['min']} {unite})",
            s["min"],
            "normal_min",
            f"Confirmer la mesure de {label} et appliquer le protocole local; "
            "ne pas modifier une prescription sur la seule base de cette alerte.",
        )
    if s["max"] is not None and valeur > s["max"]:
        return (
            "MEDIUM",
            f"🟡 ATTENTION — {label} élevé : {valeur} {unite} (max normal: {s['max']} {unite})",
            s["max"],
            "normal_max",
            f"Confirmer la mesure de {label} et appliquer le protocole local; "
            "ne pas modifier une prescription sur la seule base de cette alerte.",
        )
    return (None, None, None, None, None)


def _deviation(valeur, seuil, threshold_type):
    """Écart **absolu** au seuil (positif quand la mesure s'en éloigne)."""
    if seuil is None:
        return None
    ecart = (valeur - seuil) if threshold_type.endswith("_min") else (seuil - valeur)
    return abs(ecart)


def _is_worsening(recent_alert, niveau, valeur, seuil, threshold_type):
    """Une nouvelle alerte est-elle justifiée malgré le cooldown ?

    Deux cas :
      * la gravité augmente (avertissement -> critique) ;
      * l'écart au seuil s'accroit **matériellement**.

    « Matériellement » signifie que l'écart absolu gagne au moins
    `ALERT_WORSENING_MARGIN` (20 % par défaut) de la **valeur du seuil**.
    Comparer l'écart relatif à lui-même était trop sensible : quelques
    unités de bruit suffisaient à lever une alerte à chaque mesure, alors
    que la condition n'avait pas changé.

    Exemple (PTM, seuil max 300 mmHg) : 320 -> 325 fait gagner 5 mmHg
    d'écart, soit 1,7 % du seuil : la condition est inchangée, le cooldown
    s'applique. 145 -> 100 sur un débit (seuil min 150) fait gagner 30
    mL/min, soit 20 % du seuil : la dégradation est réelle, une nouvelle
    alerte est levée.
    """
    ancien_niveau = (recent_alert.danger_level or "").upper()
    if NIVEAUX_GRAVITE.get(niveau, 0) > NIVEAUX_GRAVITE.get(ancien_niveau, 0):
        return True, "gravité supérieure"

    # Les valeurs mesurées sont portées par l'alerte miroir
    # (monitoring.Alerte) : l'alerte de séance ne contient que le libellé.
    from monitoring.models import Alerte

    ancien_valeur = None
    ancien_seuil = None
    ancien_type = None
    source_alert_id = getattr(recent_alert, "id", None)
    if source_alert_id is not None:
        miroir = (
            Alerte.objects.filter(source_alert_id=source_alert_id)
            .order_by("-timestamp")
            .first()
        )
        if miroir is not None:
            ancien_valeur = miroir.measured_value
            ancien_seuil = miroir.threshold
            ancien_type = miroir.threshold_type
    if ancien_valeur is None:
        ancien_valeur = getattr(recent_alert, "measured_value", None)
        ancien_seuil = getattr(recent_alert, "threshold", None)
        ancien_type = getattr(recent_alert, "threshold_type", None)
    if ancien_valeur is None or ancien_seuil is None or not ancien_type:
        return False, ""

    ancien_ecart = _deviation(ancien_valeur, ancien_seuil, ancien_type)
    nouvel_ecart = _deviation(valeur, seuil, threshold_type)
    if ancien_ecart is None or nouvel_ecart is None or not seuil:
        return False, ""

    croissance = (nouvel_ecart - ancien_ecart) / abs(float(seuil))
    if croissance >= _worsening_margin():
        return True, "écart au seuil en augmentation"
    return False, ""


def analyser_mesure(mesure):
    """
    Analyse une mesure (LiveMeasurement), vérifie les seuils, applique le
    cooldown (qui n'écrase jamais une dégradation) puis persiste les alertes.

    Retourne la liste des `seances.Alert` créées.
    """
    from seances.models import Alert
    from monitoring.models import Alerte
    from monitoring.validation import eligible_parameters, is_decision_eligible

    seance = mesure.seance
    created_alerts = []

    if not seance:
        return created_alerts

    # Une mesure dont l'extraction a échoué ou dont la validation a été
    # rejetée ne peut déclencher aucune décision clinique.
    if not is_decision_eligible(mesure):
        logger.info(
            "Alertes non évaluées : mesure %s (statut %s)",
            getattr(mesure, "id", "?"),
            getattr(mesure, "status_validation", "?"),
        )
        return created_alerts

    seuils = _seance_thresholds(seance)
    eligible = set(eligible_parameters(mesure))

    now = timezone.now()
    cooldown_cutoff = now - timedelta(minutes=_cooldown_minutes())

    for champ, s in seuils.items():
        if champ not in eligible:
            continue
        valeur = getattr(mesure, champ, None)
        if valeur is None:
            continue

        niveau, message, threshold, threshold_type, action = _evaluate(valeur, s)
        if not niveau:
            continue

        # Une valeur de signe opposé à la convention des seuils est signalée
        # séparément : elle ne doit pas être confondue avec une vraie
        # dégradation clinique.
        _check_sign_convention(seance, champ, valeur, s)

        unite = s["unite"]
        label = s["label"]
        provenance_source = getattr(mesure, "source", None)
        simulated = is_simulated(provenance_source)
        provenance_marker = marqueur_source(provenance_source, simulated)
        if provenance_marker:
            message = f"{provenance_marker} {message}"

        # Cooldown : on cherche l'alerte miroir ouverte la plus recente pour
        # ce parametre ET ce type de seuil sur cette seance.
        #
        # Le type de seuil distingue deux conditions opposees : une pression
        # arterielle "tres critique haute" et une pression "tres critique
        # basse" ne sont pas la meme condition. Les confondre ferait
        # bloquer par le cooldown une degradation reelle.
        recent_mirror = (
            Alerte.objects.filter(
                reading__seance=seance,
                parameter__in={champ},
                timestamp__gte=cooldown_cutoff,
                status__in=["NEW", "ACK", "IN_PROGRESS"],
            )
            .order_by("-timestamp")
            .first()
        )
        recent_alert = (
            getattr(recent_mirror, "source_alert", None) if recent_mirror else None
        )

        escalation_level = 0
        if recent_mirror and recent_alert:
            ancien_niveau = (recent_alert.danger_level or "").upper()
            if NIVEAUX_GRAVITE.get(niveau, 0) > NIVEAUX_GRAVITE.get(ancien_niveau, 0):
                # La gravite augmente : aggravation, meme si le type de seuil
                # change par consequence (normal_min -> critical_min).
                escalation_level = (recent_mirror.escalation_level or 0) + 1
                message = f"{message} — aggravation (gravité supérieure)"
            elif (recent_mirror.threshold_type or "") != (threshold_type or ""):
                # Condition opposee de meme gravite (critique haut puis
                # critique bas) : c'est une autre condition, elle doit
                # pouvoir etre signalee, mais ce n'est pas une aggravation.
                escalation_level = 0
            else:
                aggravé, raison = _is_worsening(
                    recent_alert, niveau, valeur, threshold, threshold_type
                )
                if not aggravé:
                    logger.debug("Alert cooldown applied (parameter=%s)", champ)
                    continue
                escalation_level = (recent_mirror.escalation_level or 0) + 1
                message = f"{message} — aggravation ({raison})"

        # Idempotence : une même mesure ne peut pas produire deux alertes
        # miroir pour un même paramètre.
        dedup_key = f"{seance.id}:{champ}:{threshold_type}:{niveau}"
        deja_mirror = Alerte.objects.filter(
            reading=mesure, parameter=champ
        ).exists()
        if deja_mirror:
            logger.debug(
                "Alerte miroir déjà présente pour cette mesure (parameter=%s)", champ
            )
            continue

        try:
            with transaction.atomic():
                alert_obj = Alert.objects.create(
                    seance=seance,
                    alert_type=label,
                    message=message,
                    danger_level=niveau,
                    recommended_action=action or "Surveillance clinique requise.",
                    status_changed_at=now,
                )

                # Alerte miroir (monitoring.Alerte) pour la rétrocompatibilité
                # et pour la traçabilité de la mesure déclenchante.
                Alerte.objects.create(
                    reading=mesure,
                    source_alert=alert_obj,
                    niveau="RED" if niveau == "HIGH" else "YELLOW",
                    message=message,
                    status="NEW",
                    parameter=champ,
                    measured_value=valeur,
                    unit=unite,
                    threshold=threshold,
                    threshold_type=threshold_type,
                    origin="THRESHOLD",
                    status_changed_at=now,
                    escalation_level=escalation_level,
                    dedup_key=dedup_key,
                )
        except IntegrityError:
            # Un traitement concurrent a déjà créé l'alerte miroir pour cette
            # mesure et ce paramètre (contrainte `alerte_reading_parameter_uniq`).
            # L'alerte existe : ce n'est pas une erreur, on ne la duplique pas.
            logger.info(
                "Alerte miroir déjà créée par un traitement concurrent "
                "(measurement=%s, parameter=%s)",
                getattr(mesure, "id", "?"),
                champ,
            )
            continue
        except DatabaseError as exc:
            logger.warning("Failed to persist measurement alert mirror (%s)", type(exc).__name__)
            continue

        created_alerts.append(alert_obj)
        logger.info(
            "Alert created (severity=%s, parameter=%s, escalation=%s)",
            niveau,
            champ,
            escalation_level,
        )

        if niveau == "HIGH" and est_alerte_clinique(provenance_source, simulated):
            enqueue_n8n_notification(alert_obj)
            dispatch_n8n_critical_risk(alert_obj, mesure, seance)


    return created_alerts


# ---------------------------------------------------------------------------
# Cycle de vie des alertes (centralisé pour le Web et l'API)
# ---------------------------------------------------------------------------

# Transitions autorisées. `RESOLVED` est terminal.
TRANSITIONS = {
    "NEW": {"ACK", "IN_PROGRESS", "RESOLVED"},
    "ACK": {"IN_PROGRESS", "RESOLVED", "NEW"},
    "IN_PROGRESS": {"RESOLVED", "ACK"},
    "RESOLVED": set(),
}

# ActionsFunc -> (nouveau statut, fonction de date)
_LIFECYCLE = {
    "ack": ("ACK", "acknowledged_at"),
    "start": ("IN_PROGRESS", None),
    "resolve": ("RESOLVED", "resolved_at"),
}


def _apply_to_family(alert, status, user, note, now):
    """Applique un statut a l'alerte miroir et a son alerte séance liée.

    L'operation est symetrique : agir sur l'alerte de seance met aussi a
    jour ses alertes miroirs, et agir sur une alerte miroir met a jour
    l'alerte de seance liee. Sans cette symetrie, une alerte resolue
    depuis l'une des deux vues continuait de bloquer le cooldown.
    """
    from monitoring.models import Alerte

    alert.status = status
    alert.status_changed_at = now
    alert.status_changed_by = user
    if note:
        alert.status_note = note
    if status == "ACK":
        alert.acknowledged_at = now
    elif status == "RESOLVED":
        alert.resolved_at = now
        alert.resolved_by = user
    alert.save()

    source = getattr(alert, "source_alert", None)
    if source is not None:
        # On agit sur une alerte miroir : l'alerte de seance et les autres
        # miroirs suivent.
        source.status = status
        source.status_changed_at = now
        source.status_changed_by = user
        if note:
            source.status_note = note
        if status == "ACK":
            source.acknowledged_at = now
        elif status == "RESOLVED":
            source.resolved_at = now
            source.resolved_by = user
        source.save()

        siblings = Alerte.objects.filter(source_alert_id=source.id).exclude(id=alert.id)
        if status == "RESOLVED":
            siblings.update(status=status, resolved_at=now, resolved_by=user)
        else:
            siblings.exclude(status="RESOLVED").update(status=status, status_changed_at=now)
        return alert

    # On agit sur une alerte de seance : ses miroirs suivent.
    #
    # Ce chemin n'est valide que si `alert` est bien une `seances.Alert` (cle
    # entiere). Une alerte miroir legacy SANS `source_alert` porte une cle
    # UUID : `source_alert_id` est un entier, comparer un UUID a cette colonne
    # ferait convertir l'UUID en entier 128 bits, que SQLite ne peut pas
    # stocker (`OverflowError`). Une telle alerte n'a aucun miroir : on
    # s'arrete apres l'enregistrement de l'alerte elle-meme.
    alert_pk = getattr(alert, "id", None)
    if isinstance(alert_pk, bool) or not isinstance(alert_pk, int):
        return alert

    mirrors = Alerte.objects.filter(source_alert_id=alert_pk)
    if status == "RESOLVED":
        mirrors.update(
            status=status,
            status_changed_at=now,
            status_changed_by=user,
            resolved_at=now,
            resolved_by=user,
        )
    else:
        mirrors.exclude(status="RESOLVED").update(
            status=status, status_changed_at=now, status_changed_by=user
        )
    return alert


def change_alert_status(alert, action, user=None, note=None):
    """Fait avancer une alerte dans son cycle de vie.

    Retourne (alerte, message). Lève `ValueError` si la transition n'est pas
    autorisée, `PermissionError` si l'utilisateur n'a pas le droit d'agir.
    """
    if action not in _LIFECYCLE:
        raise ValueError(f"Action inconnue : {action}")

    new_status, date_field = _LIFECYCLE[action]
    current = (alert.status or "NEW").upper()
    if current == "RESOLVED" and new_status != "RESOLVED":
        raise ValueError("Une alerte résolue ne peut plus changer d'état.")
    if new_status != current and new_status not in TRANSITIONS.get(current, set()):
        raise ValueError(
            f"Transition {current} -> {new_status} non autorisée."
        )

    now = timezone.now()
    with transaction.atomic():
        updated = _apply_to_family(alert, new_status, user, note, now)
    return updated, {
        "ack": "Alerte acquittée",
        "start": "Alerte prise en charge",
        "resolve": "Alerte résolue",
    }[action]
