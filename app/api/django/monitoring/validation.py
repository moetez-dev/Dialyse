"""
monitoring/validation.py
------------------------
Couche centralisée de validation des données extraites par la chaîne
acquisition -> IA/OCR -> persistance.

Objectifs :
  * distinguer explicitement une valeur absente, une extraction en échec,
    une valeur invalide et une valeur vérifiée ;
  * ne jamais transformer un échec d'OCR en mesure exploitable ;
  * conserver la trace de la provenance et du statut de validation ;
  * rendre les règles configurables et testables.

Les bornes appliquées ici sont des **garde-fous logiciels de plausibilité**
(bornes physiques très larges). Elles ne constituent pas des limites
cliniques et ne remplacent en aucun cas les seuils configurés par séance
(`Seance`) ni une validation médicale. Elles servent à détecter une extraction
erronée (mauvaise lecture d'écran, mauvaise unité, valeur aberrante), pas à
décider de la conduite du soin.

Contrat public (inchangé pour ne pas casser les appelants existants) :

    validate_dialysis_data(data) -> {
        "validated_data": {qb, pa, pv, ptm, uf_volume, uf_rate, heparin},
        "status":         "VALIDATED" | "PARTIEL" | "UNCERTAIN" | "INVALID",
        "errors":         [str, ...],
        # Ajouts (additifs) :
        "field_status":   {param: "OK"|"MISSING"|"INVALID"|"UNCERTAIN"},
        "extraction_status": "OK"|"PARTIAL"|"NO_DATA"|"FAILED",
        "rules_version":  str,
    }
"""

import logging
import math
import re

from django.conf import settings

logger = logging.getLogger(__name__)

# Séparateur décimal vs séparateur de milliers (règle identique à celle du
# service IA, `app/api/ai/qwen_api.py`).
#
# Ambiguïté : "1,500" peut valoir 1.5 ou 1500. Sur les écrans de générateur,
# une décimale compte 1 ou 2 chiffres ("529,2", "26,05") ; un groupe de
# milliers en compte exactement 3 ("1,500", "2,351"). On applique donc :
# 1 ou 2 chiffres après la virgule -> décimale ; sinon -> milliers.
_DECIMAL_COMMA = re.compile(r"^[-+]?\d+,\d{1,2}$")
_THOUSANDS_COMMA = re.compile(r"^[-+]?\d{1,3}(,\d{3})+$")

# Version du jeu de règles : elle est stockée avec la mesure pour savoir
# avec quelles bornes la valeur a été acceptée.
RULES_VERSION = "validation-1"

# Statuts possibles d'un champ isolé.
FIELD_OK = "OK"
FIELD_MISSING = "MISSING"
FIELD_INVALID = "INVALID"
FIELD_UNCERTAIN = "UNCERTAIN"

# Statuts possibles de l'extraction (ce que l'IA a réellement produit).
EXTRACTION_OK = "OK"
EXTRACTION_PARTIAL = "PARTIAL"
EXTRACTION_NO_DATA = "NO_DATA"
EXTRACTION_FAILED = "FAILED"

# Statuts globaux d'une mesure (valeurs historiques, conservées).
STATUS_VALIDATED = "VALIDATED"
STATUS_UNCERTAIN = "UNCERTAIN"
STATUS_INVALID = "INVALID"
STATUS_PARTIAL = "PARTIEL"

# Statut enregistré quand l'IA n'a rien pu restituer : la mesure existe pour
# la traçabilité, mais elle ne doit déclencher aucune décision clinique.
STATUS_EXTRACTION_FAILED = "EXTRACTION_FAILED"

# Alias acceptés pour chaque paramètre canonique. L'ordre compte : la
# première clé présente dans la source est utilisée.
FIELD_ALIASES = {
    "qb": ("qb", "Qb", "Debit_sang", "debit_sang", "blood_flow"),
    "pa": ("pa", "PA", "pression_arterielle", "arterial_pressure"),
    "pv": ("pv", "PV", "pression_veineuse", "venous_pressure"),
    "ptm": ("ptm", "PTM", "tmp", "pression_transmembranaire"),
    "uf_volume": ("uf_volume", "UF_volume", "Volume_UF", "volume_uf", "uf_vol"),
    "uf_rate": ("uf_rate", "UF_rate", "Taux_UF", "taux_uf", "rate_uf"),
    "heparin": ("heparin", "Heparin", "Heparine", "heparine"),
}

# Correspondance entre le nom canonique et l'attribut du modèle LiveMeasurement.
MODEL_FIELD_MAP = {
    "qb": "Debit_sang",
    "pa": "PA",
    "pv": "PV",
    "ptm": "PTM",
    "uf_volume": "Volume_UF",
    "uf_rate": "Taux_UF",
    "heparin": "Heparine",
}

# Les métadonnées techniques d'une charge utile ne sont pas des mesures.
NON_MEASUREMENT_KEYS = {
    "_source",
    "_model",
    "_latency_ms",
    "_message_id",
    "_status",
    "_warning",
    "error",
    "machine_id",
    "raspi_id",
    "timestamp",
    "message_id",
    "image_b64",
}


def _rules():
    """Retourne le jeu de règles effectif (surchargeable par settings)."""
    configured = getattr(settings, "VALIDATION_RULES", None) or {}
    rules = {}
    for key, default in (getattr(settings, "DEFAULT_VALIDATION_RULES", {}) or {}).items():
        merged = dict(default)
        override = configured.get(key)
        if isinstance(override, dict):
            merged.update(override)
        rules[key] = merged
    # Une surcharge peut introduire un paramètre absent des valeurs par défaut.
    for key, override in configured.items():
        if key not in rules and isinstance(override, dict):
            rules[key] = dict(override)
    return rules


def _lookup(data, param):
    """Retrouve la valeur brute d'un paramètre, quel que soit son alias."""
    for alias in FIELD_ALIASES.get(param, (param,)):
        if alias in data:
            value = data[alias]
            if value is not None:
                return value
    return None


def _coerce_number(value):
    """Convertit une valeur en nombre fini, ou renvoie None.

    Les booléens sont refusés (`True` n'est pas une mesure) tout comme NaN et
    l'infini, qui ne sont pas des valeurs physiques exploitables.

    Virgule : une virgule unique suivie de 1 à 3 chiffres est un séparateur
    décimal ("260,5" -> 260.5), plusieurs virgules ou une virgule de
    milliers sont retirées ("1,500" -> 1500). La règle est identique à celle
    du service IA (`app/api/ai/qwen_api.py`) : les deux couches doivent
    interpréter identiquement une valeur affichée.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if _DECIMAL_COMMA.match(text):
            text = text.replace(",", ".")
        elif _THOUSANDS_COMMA.match(text):
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def validate_dialysis_data(data: dict) -> dict:
    """Valide et normalise les paramètres extraits de la machine de dialyse.

    Ne lève jamais : une charge utile invalide retourne un résultat
    décrivant l'échec, jamais une mesure substituée.
    """
    errors = []
    validated_data = {}
    field_status = {}

    if not isinstance(data, dict):
        logger.warning("Validation refusée : charge utile non objet (%s)", type(data).__name__)
        return {
            "validated_data": {key: None for key in FIELD_ALIASES},
            "status": STATUS_INVALID,
            "errors": ["Charge utile invalide : un objet JSON était attendu."],
            "field_status": {key: FIELD_MISSING for key in FIELD_ALIASES},
            "extraction_status": EXTRACTION_FAILED,
            "rules_version": RULES_VERSION,
        }

    rules = _rules()
    is_uncertain = False
    invalid_fields = 0

    for key, bounds in rules.items():
        raw = _lookup(data, key)
        if raw is None:
            validated_data[key] = None
            field_status[key] = FIELD_MISSING
            continue

        number = _coerce_number(raw)
        if number is None:
            errors.append(
                f"Valeur non numérique rejetée pour {key} : type reçu {type(raw).__name__}"
            )
            validated_data[key] = None
            field_status[key] = FIELD_INVALID
            invalid_fields += 1
            is_uncertain = True
            continue

        minimum = bounds.get("min")
        maximum = bounds.get("max")
        unit = bounds.get("unit", "")
        if (minimum is not None and number < float(minimum)) or (
            maximum is not None and number > float(maximum)
        ):
            errors.append(
                f"Valeur aberrante pour {key} : {number} {unit} "
                f"(bornes logicielles autorisées : [{minimum}, {maximum}])"
            )
            validated_data[key] = None
            field_status[key] = FIELD_INVALID
            invalid_fields += 1
            is_uncertain = True
            continue

        validated_data[key] = number
        field_status[key] = FIELD_OK

    # Heuristique d'inversion PA/PV : une PA nettement positive associée à une
    # PV nettement négative trahit une lecture croisée. Les deux valeurs sont
    # alors mises de côté : on ne devine pas laquelle est la bonne.
    if getattr(settings, "VALIDATION_DETECT_PA_PV_INVERSION", True):
        pa_value = validated_data.get("pa")
        pv_value = validated_data.get("pv")
        if pa_value is not None and pv_value is not None and pa_value > 100 and pv_value < 0:
            errors.append(
                "Inversion probable détectée entre PA et PV — valeurs écartées"
            )
            validated_data["pa"] = None
            validated_data["pv"] = None
            field_status["pa"] = FIELD_UNCERTAIN
            field_status["pv"] = FIELD_UNCERTAIN
            is_uncertain = True

    ok_count = sum(1 for status in field_status.values() if status == FIELD_OK)
    uncertain_count = sum(1 for status in field_status.values() if status == FIELD_UNCERTAIN)
    invalid_count = sum(1 for status in field_status.values() if status == FIELD_INVALID)
    total_fields = len(field_status)

    if ok_count == 0 and uncertain_count == 0:
        # Aucune valeur exploitable : extraction vide ou entièrement rejetée.
        status = STATUS_INVALID
    elif ok_count == 0 and uncertain_count > 0:
        # Les valeurs se contredisent : elles sont incertaines, pas rejetées.
        status = STATUS_UNCERTAIN
    elif is_uncertain or invalid_count:
        status = STATUS_UNCERTAIN
    elif ok_count < total_fields:
        status = STATUS_PARTIAL
    else:
        status = STATUS_VALIDATED

    if not isinstance(data, dict):
        extraction_status = EXTRACTION_FAILED
    elif ok_count == total_fields:
        extraction_status = EXTRACTION_OK
    elif ok_count == 0 and uncertain_count == 0:
        extraction_status = EXTRACTION_NO_DATA
    else:
        extraction_status = EXTRACTION_PARTIAL

    return {
        "validated_data": validated_data,
        "status": status,
        "errors": errors,
        "field_status": field_status,
        "extraction_status": extraction_status,
        "rules_version": RULES_VERSION,
    }


def is_decision_eligible(measurement) -> bool:
    """Une mesure peut-elle déclencher une décision clinique ?

    Seules les mesures dont l'extraction a réussi et dont la validation
    n'a pas été rejetée au niveau global sont éligibles. Le détail par
    champ est appliqué séparément, dans `monitoring.alerte`.
    """
    status = (getattr(measurement, "status_validation", None) or "").upper()
    return status not in {STATUS_INVALID, STATUS_EXTRACTION_FAILED, EXTRACTION_FAILED, ""}


def eligible_parameters(measurement):
    """Liste des champs de `LiveMeasurement` qui peuvent être évalués.

    Si la mesure porte un statut par champ (mesures récentes), seuls les
    champs marqués OK sont retenus. Sinon, on retombe sur le comportement
    historique : les champs non nuls, déjà nettoyés par la validation.
    """
    field_status = getattr(measurement, "field_status", None)
    if isinstance(field_status, dict) and field_status:
        return [
            MODEL_FIELD_MAP[field]
            for field, state in field_status.items()
            if (state or "").upper() == FIELD_OK and field in MODEL_FIELD_MAP
        ]
    return [
        MODEL_FIELD_MAP[field]
        for field in FIELD_ALIASES
        if field in MODEL_FIELD_MAP and getattr(measurement, MODEL_FIELD_MAP[field], None) is not None
    ]
