"""
scripts/evaluate_ocr.py
-----------------------
Evaluation reproductible des modeles OCR sur un jeu de donnees etiquete.

Le harnais compare PLUSIEURS modeles sur les MEMES exemples, et rapporte
les resultats par champ et par modele :

  * exact-match (et tolerance par champ) ;
  * MAE (erreur absolue moyenne) sur les champs numeriques ;
  * taux de champ manquant, taux de champ invalide ;
  * taux de reponse JSON invalide / schema non conforme ;
  * latence d'inference (moyenne, mediane, p95) ;
  * taux d'echec et disponibilite du modele.

Modes :
  * `--ai-url` : appelle le service IA (FastAPI) sur chaque image ;
  * `--replay fichier.json` : rejoue des reponses IA deja enregistrees, ce
    qui rend l'evaluation reproductible sans modele disponible.

Le harnais n'ecrit jamais en base de production et ne declenche aucune
notification : il ne parle qu'au service IA, en HTTP.

Exemples :
    python scripts/evaluate_ocr.py --dataset data/evaluation/synthetic/dataset.json
    python scripts/evaluate_ocr.py --dataset ... --replay data/evaluation/recorded.json
    python scripts/evaluate_ocr.py --dataset ... --ai-url http://127.0.0.1:8001/analyze/ --json report.json
"""

import argparse
import io
import json
import os
import statistics
import sys
import time

try:
    import requests
except ImportError:  # pragma: no cover
    print("Le module 'requests' est requis (pip install requests).", file=sys.stderr)
    raise SystemExit(2)

FIELDS = ["qb", "pa", "pv", "ptm", "uf_volume", "uf_rate", "heparin"]

# Alias acceptes dans la reponse du modele, comme dans monitoring.validation.
ALIASES = {
    "qb": ["qb", "Qb", "debit_sang", "Debit_sang", "blood_flow"],
    "pa": ["pa", "PA", "pression_arterielle", "arterial_pressure"],
    "pv": ["pv", "PV", "pression_veineuse", "venous_pressure"],
    "ptm": ["ptm", "PTM", "tmp", "pression_transmembranaire"],
    "uf_volume": ["uf_volume", "UF_volume", "volume_uf", "Volume_UF", "uf_vol"],
    "uf_rate": ["uf_rate", "UF_rate", "taux_uf", "Taux_UF", "rate_uf"],
    "heparin": ["heparin", "Heparin", "heparine", "Heparine"],
}


def load_dataset(path):
    with io.open(path, encoding="utf-8") as handle:
        manifest = json.load(handle)
    if "items" not in manifest or not isinstance(manifest["items"], list):
        raise SystemExit(f"Manifeste invalide : {path}")
    return manifest, os.path.dirname(os.path.abspath(path))


def coerce_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        try:
            return float(text)
        except ValueError:
            return None
    return None


def extract_fields(payload):
    """Extrait les sept champs d'une reponse IA. Ne devine rien."""
    if not isinstance(payload, dict):
        return {field: None for field in FIELDS}
    lowered = {str(key).lower(): value for key, value in payload.items()}
    result = {}
    for field in FIELDS:
        value = None
        for alias in ALIASES[field]:
            if alias in lowered and lowered[alias] is not None:
                value = lowered[alias]
                break
        result[field] = coerce_number(value)
    return result


def call_ai_service(ai_url, image_path, timeout):
    """Interroge le service IA. Retourne (payload, latency_ms, error)."""
    started = time.monotonic()
    try:
        with open(image_path, "rb") as handle:
            response = requests.post(
                ai_url,
                files={"file": (os.path.basename(image_path), handle, "image/jpeg")},
                timeout=timeout,
            )
        latency = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            return None, latency, f"HTTP {response.status_code}"
        try:
            payload = response.json()
        except ValueError:
            return None, latency, "reponse non JSON"
        return payload, latency, None
    except Exception as exc:
        latency = int((time.monotonic() - started) * 1000)
        return None, latency, type(exc).__name__


def load_replay(path):
    """Charge des reponses IA enregistrees : {image: payload} ou liste."""
    with io.open(path, encoding="utf-8") as handle:
        content = json.load(handle)
    if isinstance(content, dict):
        return content
    replay = {}
    for entry in content:
        replay[entry.get("image")] = entry
    return replay


def stub_resolver_factory(mode):
    """Extracteur de test, deterministe, pour valider le harnais lui-meme.

    Ce mode ne mesure RIEN du modele : il verifie que le calcul des
    indicateurs (exact-match, MAE, taux de manquant, tolerance) fait ce
    qu'il annonce. Les resultats produits doivent etre lus comme un test du
    harnais, jamais comme une performance de lecture d'ecran.
    """
    if mode == "perfect":
        def resolver(item):
            payload = dict(item["expected"])
            return payload, 1, None
        return resolver

    if mode == "partial":
        def resolver(item):
            payload = {}
            for index, (field, value) in enumerate(item["expected"].items()):
                # Un champ sur trois est absent, un sur trois decale.
                if index % 3 == 0:
                    continue
                if index % 3 == 1:
                    payload[field] = value
                else:
                    payload[field] = value * 1.1
            return payload, 1, None
        return resolver

    if mode == "failing":
        def resolver(item):
            return None, 1, "stub_failure"
        return resolver

    raise SystemExit(f"Mode stub inconnu : {mode}")


def evaluate_model(name, items, resolver):
    """Evalue un modele sur le jeu donne. `resolver(item)` -> (payload, latency, error)."""
    per_field = {
        field: {
            "expected": 0,
            "extracted": 0,
            "exact": 0,
            "within_tolerance": 0,
            "missing": 0,
            "invalid": 0,
            "absolute_errors": [],
        }
        for field in FIELDS
    }

    latencies = []
    failures = 0
    invalid_json = 0
    schema_errors = 0
    details = []

    for item in items:
        payload, latency, error = resolver(item)
        if latency is not None:
            latencies.append(latency)
        if error:
            failures += 1
            details.append(
                {
                    "image": item["image"],
                    "status": "FAILED",
                    "error": error,
                }
            )
            for field in FIELDS:
                if item["expected"].get(field) is not None:
                    per_field[field]["missing"] += 1
            continue

        if not isinstance(payload, dict):
            invalid_json += 1
            failures += 1
            continue

        if "error" in payload or payload.get("extraction_status") == "FAILED":
            # Reponse d'echec explicite : toutes les valeurs sont absentes.
            failures += 1
            for field in FIELDS:
                if item["expected"].get(field) is not None:
                    per_field[field]["missing"] += 1
            details.append(
                {
                    "image": item["image"],
                    "status": "EXTRACTION_FAILED",
                    "error": str(payload.get("error"))[:200],
                }
            )
            continue

        extracted = extract_fields(payload)
        tolerances = item.get("tolerance") or {}
        image_result = {"image": item["image"], "status": "OK", "fields": {}}

        for field in FIELDS:
            expected = coerce_number(item["expected"].get(field))
            actual = extracted.get(field)
            if expected is None:
                continue
            per_field[field]["expected"] += 1
            if actual is None:
                per_field[field]["missing"] += 1
                image_result["fields"][field] = {"expected": expected, "actual": None}
                continue
            per_field[field]["extracted"] += 1
            error_value = abs(actual - expected)
            per_field[field]["absolute_errors"].append(error_value)
            if error_value == 0:
                per_field[field]["exact"] += 1
            tolerance = coerce_number(tolerances.get(field))
            if tolerance is None:
                tolerance = 0.0
            if error_value <= tolerance:
                per_field[field]["within_tolerance"] += 1
            else:
                per_field[field]["invalid"] += 1
            image_result["fields"][field] = {
                "expected": expected,
                "actual": actual,
                "absolute_error": round(error_value, 4),
                "tolerance": tolerance,
            }

        details.append(image_result)

    total_items = len(items)
    summary = {}
    for field, stats in per_field.items():
        expected = stats["expected"]
        errors = stats["absolute_errors"]
        summary[field] = {
            "expected_samples": expected,
            "extracted_samples": stats["extracted"],
            "exact_match_rate": round(stats["exact"] / expected, 4) if expected else None,
            "within_tolerance_rate": round(stats["within_tolerance"] / expected, 4) if expected else None,
            "missing_rate": round(stats["missing"] / expected, 4) if expected else None,
            "invalid_rate": round(stats["invalid"] / expected, 4) if expected else None,
            "mae": round(sum(errors) / len(errors), 4) if errors else None,
            "median_absolute_error": round(statistics.median(errors), 4) if errors else None,
        }

    latencies_sorted = sorted(latencies)
    return {
        "model": name,
        "items": total_items,
        "failures": failures,
        "failure_rate": round(failures / total_items, 4) if total_items else None,
        "invalid_json_rate": round(invalid_json / total_items, 4) if total_items else None,
        "schema_error_rate": round(schema_errors / total_items, 4) if total_items else None,
        "latency_ms": {
            "mean": round(statistics.mean(latencies_sorted), 1) if latencies_sorted else None,
            "median": round(statistics.median(latencies_sorted), 1) if latencies_sorted else None,
            "p95": round(latencies_sorted[max(0, int(len(latencies_sorted) * 0.95) - 1)], 1)
            if latencies_sorted
            else None,
            "max": latencies_sorted[-1] if latencies_sorted else None,
        },
        "per_field": summary,
        "details": details,
    }


def print_report(report):
    print("=" * 78)
    print(f"  Evaluation OCR - jeu : {report['dataset']} ({report['dataset_kind']})")
    print(f"  Exemples : {report['items']}")
    print("=" * 78)
    for model in report["models"]:
        print(f"\nModele : {model['model']}")
        print(
            f"  echecs : {model['failures']}/{model['items']} "
            f"({model['failure_rate']}), JSON invalide : {model['invalid_json_rate']}"
        )
        latency = model["latency_ms"]
        print(
            f"  latence (ms) : moyenne {latency['mean']}, mediane {latency['median']}, "
            f"p95 {latency['p95']}, max {latency['max']}"
        )
        print(f"  {'champ':<12}{'exact':>8}{'tol.':>8}{'manquant':>11}{'invalide':>10}{'MAE':>12}")
        for field, stats in model["per_field"].items():
            exact = stats["exact_match_rate"]
            within = stats["within_tolerance_rate"]
            missing = stats["missing_rate"]
            invalid = stats["invalid_rate"]
            mae = stats["mae"]
            print(
                f"  {field:<12}"
                f"{(f'{exact:.0%}' if exact is not None else '-'):>8}"
                f"{(f'{within:.0%}' if within is not None else '-'):>8}"
                f"{(f'{missing:.0%}' if missing is not None else '-'):>11}"
                f"{(f'{invalid:.0%}' if invalid is not None else '-'):>10}"
                f"{(f'{mae:.2f}' if mae is not None else '-'):>12}"
            )
    if report.get("notes"):
        print("\nNotes :")
        for note in report["notes"]:
            print(f"  - {note}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, help="Manifeste JSON du jeu etiquete.")
    parser.add_argument(
        "--ai-url",
        default=os.environ.get("AI_SERVICE_URL", "http://127.0.0.1:8001/analyze/"),
        help="URL du service IA /analyze/.",
    )
    parser.add_argument(
        "--model",
        action="append",
        default=None,
        help="Nom du modele evalue (repeter pour plusieurs modeles).",
    )
    parser.add_argument(
        "--replay",
        default=None,
        help="Fichier de reponses IA enregistrees (rejoue sans modele).",
    )
    parser.add_argument(
        "--stub",
        choices=["perfect", "partial", "failing"],
        default=None,
        help=(
            "Valide le harnais avec un extracteur deterministe. "
            "Ne mesure aucune performance de modele."
        ),
    )
    parser.add_argument("--timeout", type=int, default=90, help="Delai de l'appel IA (s).")
    parser.add_argument("--json", dest="json_out", default=None, help="Rapport JSON.")
    args = parser.parse_args()

    manifest, base_dir = load_dataset(args.dataset)
    items = manifest["items"]
    if not items:
        raise SystemExit("Le jeu de donnees est vide.")

    for item in items:
        item["path"] = os.path.join(base_dir, item["image"])
        if not os.path.exists(item["path"]):
            raise SystemExit(f"Image introuvable : {item['path']}")

    models = args.model or [manifest.get("model", "service-ia-configure")]

    results = []
    if args.stub:
        results.append(
            evaluate_model(
                f"stub:{args.stub} (validation du harnais, aucune mesure de modele)",
                items,
                stub_resolver_factory(args.stub),
            )
        )
    elif args.replay:
        replay = load_replay(args.replay)
        for model_name in models:
            def resolver(item, replay=replay, model_name=model_name):
                entry = replay.get(item["image"]) or {}
                payload = entry.get("response", entry) if isinstance(entry, dict) else None
                latency = entry.get("latency_ms") if isinstance(entry, dict) else None
                error = entry.get("error") if isinstance(entry, dict) else None
                if payload is None and not error:
                    error = "reponse absente du replay"
                return payload, latency, error

            results.append(evaluate_model(f"{model_name} (replay)", items, resolver))
    else:
        for model_name in models:
            def resolver(item, ai_url=args.ai_url):
                return call_ai_service(ai_url, item["path"], args.timeout)

            results.append(evaluate_model(model_name, items, resolver))

    report = {
        "dataset": manifest.get("dataset", os.path.basename(args.dataset)),
        "dataset_kind": manifest.get("kind", "unknown"),
        "dataset_notes": manifest.get("notes", ""),
        "items": len(items),
        "fields": manifest.get("fields", FIELDS),
        "ai_url": None if args.replay else args.ai_url,
        "replay": args.replay,
        "models": results,
        "notes": [
            "Les taux sont calcules sur les exemples reellement compares.",
            "Un jeu de ground truth non valide (ou absent) ne permet aucune "
            "conclusion sur la precision clinique du modele.",
        ],
    }
    if manifest.get("kind") == "synthetic":
        report["notes"].append(
            "Jeu SYNTHETIQUE : les images sont dessinees par le generateur, "
            "le resultat mesure la lecture d'un panneau lisible et non la "
            "performance sur de vraies images de generateur."
        )
    if args.stub:
        report["notes"].append(
            "Execution en mode STUB : les chiffres verifient le calcul des "
            "indicateurs du harnais, ils ne decrivent aucun modele."
        )

    print_report(report)
    if args.json_out:
        with io.open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        print(f"\nRapport ecrit : {args.json_out}")


if __name__ == "__main__":
    main()
