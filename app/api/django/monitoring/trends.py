"""
monitoring/trends.py
--------------------
Analyse de tendance sur l'historique des mesures.

Ce module est **déterministe et explicable** : pas de modèle, pas
d'approximation non justifiée. Il décrit une évolution *observée* dans une
fenêtre de mesures ; il ne prédit rien et ne constitue ni un diagnostic ni
un score de risque clinique validé.

Toutes les valeurs sont exprimées dans l'unité de la mesure. Quand les
données sont insuffisantes (fenêtre trop courte, trop peu de points,
paramètre jamais mesuré), le statut explicite est `INSUFFICIENT_DATA` :
aucune tendance n'est inventée.
"""

import logging
import math
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)

# Version de l'algorithme : stockée avec chaque analyse pour savoir comment
# le résultat a été obtenu.
TREND_ALGORITHM_VERSION = "trend-1"

# Nombre minimal de points pour parler d'une tendance.
DEFAULT_MIN_SAMPLES = 3

# Paramètres analysés, dans leur ordre d'affichage.
SUPPORTED_PARAMETERS = [
    ("Debit_sang", "Débit sanguin", "mL/min"),
    ("PA", "Pression artérielle", "mmHg"),
    ("PV", "Pression veineuse", "mmHg"),
    ("PTM", "Pression transmembranaire", "mmHg"),
    ("Taux_UF", "Taux d'ultrafiltration", "mL/h"),
    ("Volume_UF", "Volume d'ultrafiltration", "mL"),
    ("Heparine", "Débit d'héparine", "UI/h"),
]

# Les statuts de validation par champ sont stockes sous le nom canonique
# ("pa", "uf_rate", ...) alors que le modele utilise le nom du champ
# ("PA", "Taux_UF", ...). Ce tableau fait la correspondance.
CANONICAL_KEY = {
    "Debit_sang": "qb",
    "PA": "pa",
    "PV": "pv",
    "PTM": "ptm",
    "Taux_UF": "uf_rate",
    "Volume_UF": "uf_volume",
    "Heparine": "heparin",
}

# En deçà de ce changement relatif sur la fenêtre, la tendance est « stable ».
STABLE_RELATIVE_THRESHOLD = 0.02

# Nombre d'écarts médians au-delà duquel un point est considéré comme atypique.
OUTLIER_MAD_FACTOR = 3.0


def _median(values):
    ordered = sorted(values)
    count = len(ordered)
    if not count:
        return None
    middle = count // 2
    if count % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _mad(values, centre):
    """Déviation absolue médiane : dispersion robuste aux valeurs atypiques."""
    if not values or centre is None:
        return None
    return _median([abs(value - centre) for value in values])


def _linear_slope(points):
    """Pente de la régression linéaire (x en heures, y en valeur).

    Retourne (pente, r2). `r2` indique la qualité de l'ajustement linéaire :
    il permet de signaler une évolution non linéaire plutôt que de la
    présenter comme une tendance stable.
    """
    n = len(points)
    if n < 2:
        return None, None
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    if sxx == 0:
        return None, None
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for _, y in points)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in points)
    if ss_tot == 0:
        r2 = 1.0 if ss_res == 0 else 0.0
    else:
        r2 = max(0.0, 1.0 - ss_res / ss_tot)
    return slope, r2


def _isoformat(value):
    return value.isoformat() if value else None


def compute_parameter_trend(samples, label, unit, min_samples=DEFAULT_MIN_SAMPLES):
    """Calcule la tendance d'un paramètre à partir d'échantillons horodatés.

    `samples` : iterable de (datetime aware, float).
    """
    points = []
    for timestamp, value in samples:
        if value is None:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if not math.isfinite(float(value)):
            continue
        if timestamp is None:
            continue
        points.append((timestamp, float(value)))

    points.sort(key=lambda item: item[0])
    count = len(points)

    result = {
        "parameter": label,
        "unit": unit,
        "sample_count": count,
        "direction": None,
        "delta": None,
        "rate_per_hour": None,
        "r2": None,
        "first_value": None,
        "last_value": None,
        "mean_value": None,
        "median_value": None,
        "window_start": None,
        "window_end": None,
        "window_minutes": None,
        "outliers": 0,
        "status": "INSUFFICIENT_DATA",
        "explanation": "",
    }

    if count == 0:
        result["explanation"] = (
            f"Aucune mesure exploitable de « {label} » sur la fenêtre analysée."
        )
        return result

    first_ts, first_value = points[0]
    last_ts, last_value = points[-1]
    values = [value for _, value in points]

    result["first_value"] = first_value
    result["last_value"] = last_value
    result["delta"] = round(last_value - first_value, 4)
    result["mean_value"] = round(sum(values) / count, 4)
    median_value = _median(values)
    result["median_value"] = round(median_value, 4) if median_value is not None else None
    result["window_start"] = _isoformat(first_ts)
    result["window_end"] = _isoformat(last_ts)
    window_minutes = (last_ts - first_ts).total_seconds() / 60.0
    result["window_minutes"] = round(window_minutes, 2)

    # Points atypiques (déviation robuste).
    mad = _mad(values, median_value)
    outliers = 0
    if mad is not None and mad > 0:
        outliers = sum(
            1 for value in values if abs(value - median_value) > OUTLIER_MAD_FACTOR * mad
        )
    result["outliers"] = outliers

    if count < min_samples or window_minutes <= 0:
        result["explanation"] = (
            f"Données insuffisantes pour « {label} » : {count} mesure(s) sur "
            f"{round(window_minutes, 1)} minute(s) (minimum {min_samples} mesures "
            "distinctes). Aucune tendance n'est calculée."
        )
        return result

    origin = points[0][0]
    hours = [(timestamp - origin).total_seconds() / 3600.0 for timestamp, _ in points]
    slope, r2 = _linear_slope(list(zip(hours, values)))

    if slope is None:
        result["explanation"] = (
            f"Données insuffisantes pour « {label} » : les horodatages ne permettent "
            "pas de calculer une évolution."
        )
        return result

    result["rate_per_hour"] = round(slope, 4)
    result["r2"] = round(r2, 4)

    window_hours = window_minutes / 60.0
    relative = abs(slope) * window_hours / abs(result["mean_value"]) if result["mean_value"] else 0.0
    if relative < STABLE_RELATIVE_THRESHOLD:
        direction = "stable"
    else:
        direction = "rising" if slope > 0 else "falling"
    result["direction"] = direction

    # Variation ajustée sur la fenêtre : c'est elle qui est cohérente avec
    # la direction annoncee (la variation debut->fin peut être nulle alors
    # que l'ajustement est legerement declining).
    fitted_change = slope * window_hours
    result["fitted_change"] = round(fitted_change, 4)

    trend = {
        "rising": "en hausse",
        "falling": "en baisse",
        "stable": "stable",
    }[direction]

    quality = (
        "évolution régulière"
        if r2 >= 0.7
        else ("évolution irrégulière" if r2 >= 0.3 else "évolution non linéaire")
    )
    explanation = (
        f"« {label} » est {trend} sur la fenêtre observée : "
        f"{first_value:g} → {last_value:g} {unit} "
        f"(variation observée {result['delta']:+g} {unit}, ajustement linéaire "
        f"{fitted_change:+g} {unit} sur la fenêtre, environ {slope:+g} {unit}/h, "
        f"{quality}, R²={r2:.2f}) sur {count} mesures et {round(window_minutes, 1)} minutes."
    )
    if window_minutes < 5:
        explanation += (
            " Fenêtre courte : le taux horaire est une extrapolation, il ne doit "
            "pas être lu comme une vitesse d'évolution."
        )
    if outliers:
        explanation += (
            f" {outliers} mesure(s) atypique(s) signalée(s) par leur écart à la "
            "médiane ; elles restent dans l'historique et dans l'ajustement, la "
            "médiane et la dispersion sont fournies à titre de repère."
        )
    explanation += (
        " Il s'agit d'une observation de l'historique, pas d'une prévision clinique."
    )
    result["explanation"] = explanation
    result["status"] = "OK"
    return result


def collect_samples(seance, window_minutes=180, parameters=None, now=None):
    """Rassemble les échantillons (timestamp, valeur) par paramètre.

    Seules les mesures dont la validation n'a pas été rejetée sont retenues :
    une mesure extraite en échec ne doit pas alimenter une tendance.
    """
    from monitoring.models import LiveMeasurement

    now = now or timezone.now()
    since = now - timedelta(minutes=window_minutes)
    readings = (
        LiveMeasurement.objects.filter(seance=seance, timestamp__gte=since)
        .order_by("timestamp")
    )

    wanted = parameters or [name for name, _, _ in SUPPORTED_PARAMETERS]
    samples = {name: [] for name in wanted}
    for reading in readings:
        status = (reading.status_validation or "").upper()
        if status in ("INVALID", "EXTRACTION_FAILED", "FAILED"):
            continue
        field_status = reading.field_status if isinstance(reading.field_status, dict) else {}
        for name in wanted:
            if field_status:
                canonical = CANONICAL_KEY.get(name, name)
                if (field_status.get(canonical) or "").upper() != "OK":
                    continue
            value = getattr(reading, name, None)
            if value is None:
                continue
            samples[name].append((reading.timestamp, value))
    return samples


def analyse_seance(seance, window_minutes=180, min_samples=DEFAULT_MIN_SAMPLES):
    """Analyse les tendances d'une séance. Retourne un dictionnaire sérialisable."""
    samples = collect_samples(seance, window_minutes=window_minutes)
    parameters = []
    for name, label, unit in SUPPORTED_PARAMETERS:
        result = compute_parameter_trend(
            samples.get(name, []), label, unit, min_samples=min_samples
        )
        result["field"] = name
        parameters.append(result)

    calculables = [p for p in parameters if p["status"] == "OK"]
    return {
        "seance_id": str(seance.id),
        "window_minutes": window_minutes,
        "min_samples": min_samples,
        "algorithm_version": TREND_ALGORITHM_VERSION,
        "status": "OK" if calculables else "INSUFFICIENT_DATA",
        "computed_at": _isoformat(timezone.now()),
        "parameters": parameters,
        "summary": _summary(calculables, len(parameters)),
    }


def _summary(calculables, total):
    if not calculables:
        return (
            "Aucune tendance calculable : l'historique disponible est insuffisant "
            "pour une fenêtre d'observation exploitable."
        )
    parties = []
    for item in calculables:
        parties.append(f"{item['parameter']} {item['direction']}")
    return (
        f"{len(calculables)} paramètre(s) sur {total} présentent une tendance "
        f"calculable ({', '.join(parties)}). Observations descriptives uniquement."
    )


def persist_analysis(seance, analysis):
    """Enregistre une analyse de tendance avec sa fenêtre et sa version."""
    from monitoring.models import TrendAnalysis

    stored = []
    for item in analysis["parameters"]:
        if item["status"] != "OK":
            # Les analyses non calculables sont tracées sans résultat chiffré.
            stored.append(
                TrendAnalysis.objects.create(
                    seance=seance,
                    parameter=item["field"],
                    status="INSUFFICIENT_DATA",
                    algorithm_version=analysis["algorithm_version"],
                    sample_count=item["sample_count"],
                    explanation=item["explanation"],
                    result={"status": "INSUFFICIENT_DATA"},
                )
            )
            continue
        stored.append(
            TrendAnalysis.objects.create(
                seance=seance,
                parameter=item["field"],
                status="OK",
                algorithm_version=analysis["algorithm_version"],
                window_start=item["window_start"],
                window_end=item["window_end"],
                sample_count=item["sample_count"],
                result={
                    "direction": item["direction"],
                    "delta": item["delta"],
                    "rate_per_hour": item["rate_per_hour"],
                    "r2": item["r2"],
                    "fitted_change": item.get("fitted_change"),
                    "first_value": item["first_value"],
                    "last_value": item["last_value"],
                    "mean_value": item["mean_value"],
                    "median_value": item["median_value"],
                    "outliers": item["outliers"],
                    "unit": item["unit"],
                    "window_minutes": item["window_minutes"],
                },
                explanation=item["explanation"],
            )
        )
    return stored
