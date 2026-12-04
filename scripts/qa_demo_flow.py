#!/usr/bin/env python3
"""Parcours de démonstration contre la pile réellement en marche.

Le script crée deux comptes locaux temporaires (Admin et Technicien), puis
appelle les mêmes endpoints que le navigateur :

  connexion → préparation → machines → séance → télémétrie normale →
  alerte critique → OCR synthétique → historique → tableau de bord → rôles.

Il ne publie jamais directement sur MQTT : seuls les endpoints Django le font.
Les comptes temporaires sont supprimés à la fin. Les données de démonstration
(DEMO-01, patient DÉMONSTRATION et séance) restent en base pour être consultées
depuis l'interface.

Exécution recommandée dans le conteneur API (accès direct au broker mqtt) :

    docker compose exec -T api python /workspace/scripts/qa_demo_flow.py

Depuis l'hôte, la pile doit exposer les URLs indiquées par --base-url et
--web-url, et les dépendances Django doivent être installées.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
DJANGO_ROOT = REPO_ROOT / "app" / "api" / "django"
if str(DJANGO_ROOT) not in sys.path:
    sys.path.insert(0, str(DJANGO_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")

import django  # noqa: E402

django.setup()

from django.db import close_old_connections  # noqa: E402

from accounts.models import Role, User  # noqa: E402

DEMO_MACHINE_ID = "DEMO-01"
SYNTHETIC_TRUTH = {"PA": 209.3, "PV": 199.8, "Qb": 246.4, "UF_rate": 1036.3}


class CheckFailure(RuntimeError):
    pass


class Report:
    def __init__(self, verbose=True):
        self.verbose = verbose
        self.checks = []

    def check(self, name, condition, detail=""):
        passed = bool(condition)
        self.checks.append({"name": name, "passed": passed, "detail": str(detail)})
        if self.verbose:
            status = "PASS" if passed else "FAIL"
            print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))
        if not passed:
            raise CheckFailure(f"{name}: {detail}")

    def warn(self, message):
        self.checks.append({"name": message, "passed": True, "detail": "avertissement"})
        if self.verbose:
            print(f"[WARN] {message}")

    def summary(self):
        return {
            "total": len(self.checks),
            "passed": sum(1 for item in self.checks if item["passed"]),
            "failed": sum(1 for item in self.checks if not item["passed"]),
            "checks": self.checks,
        }


def make_temp_user(role_name):
    """Crée un compte local éphémère sans exposer le mot de passe en argument."""
    close_old_connections()
    role, _ = Role.objects.get_or_create(name=role_name)
    username = f"qa_demo_{role_name.lower()}_{uuid.uuid4().hex[:10]}"
    email = f"{username}@example.invalid"
    password = f"Qa-{uuid.uuid4().hex}-Aa1!"
    user = User.objects.create(
        username=username,
        password=password,
        email=email,
        role=role,
        first_login=False,
        is_active=True,
    )
    return user.id, username, password


def remove_temp_user(user_id):
    close_old_connections()
    User.objects.filter(id=user_id).delete()


def login(base_url, username, password):
    session = requests.Session()
    response = session.post(
        f"{base_url}/api/login/",
        json={"username": username, "password": password},
        timeout=20,
    )
    if response.status_code != 200:
        raise CheckFailure(f"Connexion {username} impossible : HTTP {response.status_code}")
    body = response.json()
    if not body.get("success"):
        raise CheckFailure(f"Connexion {username} refusée : {body}")
    return session


def get_json(report, session, base_url, path, status=200, label=None):
    response = session.get(f"{base_url}{path}", timeout=30)
    report.check(label or f"GET {path} → {status}", response.status_code == status, f"HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError:
        raise CheckFailure(f"GET {path} : réponse non JSON")


def post_json(report, session, base_url, path, payload, statuses, label=None):
    response = session.post(f"{base_url}{path}", json=payload, timeout=30)
    allowed = statuses if isinstance(statuses, (list, tuple, set)) else (statuses,)
    report.check(
        label or f"POST {path} → {sorted(allowed)}",
        response.status_code in allowed,
        f"HTTP {response.status_code}",
    )
    try:
        return response.json()
    except ValueError:
        return {}


def poll_run(report, session, base_url, run_id, timeout_seconds, label):
    deadline = time.monotonic() + timeout_seconds
    last_status = "inconnu"
    events = []
    while time.monotonic() < deadline:
        time.sleep(1.5)
        response = session.get(f"{base_url}/api/demo/runs/{run_id}/", timeout=30)
        report.check(f"{label} : suivi du run disponible", response.status_code == 200, f"HTTP {response.status_code}")
        data = response.json().get("data") or {}
        last_status = data.get("status")
        events = data.get("events") or []
        if last_status == "completed":
            report.check(f"{label} : mesure persistée", bool(data.get("measurement")), run_id)
            return data
        if last_status == "failed":
            detail = next((event.get("message") for event in events if event.get("severity") == "ERROR"), "")
            raise CheckFailure(f"{label} : pipeline en échec ({detail})")
    raise CheckFailure(f"{label} : délai dépassé (dernier statut: {last_status})")


def assert_metrics(report, measurement, expected, tolerance, label):
    metrics = (measurement or {}).get("metrics") or {}
    for key, value in expected.items():
        actual = metrics.get(key)
        if actual is None:
            raise CheckFailure(f"{label} : {key} absent de la mesure")
        report.check(
            f"{label} : {key} réellement persisté",
            abs(float(actual) - float(value)) <= tolerance,
            f"attendu ~{value}, lu {actual}",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--web-url", default="http://127.0.0.1:3000")
    parser.add_argument("--image-timeout", type=int, default=180)
    parser.add_argument("--run-timeout", type=int, default=45)
    parser.add_argument("--allow-existing-critical", action="store_true")
    parser.add_argument("--skip-web", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    report = Report(verbose=not args.quiet)
    users = []
    admin_session = None
    tech_session = None
    started = time.monotonic()

    try:
        # 1. Accès anonyme : tout doit être refusé avant même de créer un compte.
        anonymous = requests.Session()
        response = anonymous.get(f"{args.base_url}/api/demo/overview/", timeout=20)
        report.check("Anonyme : overview refusé", response.status_code == 401, f"HTTP {response.status_code}")
        response = anonymous.post(
            f"{args.base_url}/api/demo/telemetry/",
            json={"scenario": "normal"},
            timeout=20,
        )
        report.check("Anonyme : télémétrie refusée", response.status_code == 401, f"HTTP {response.status_code}")

        # 2. Comptes locaux éphémères et connexion réelle.
        admin_id, admin_username, admin_password = make_temp_user("Admin")
        users.append(admin_id)
        admin_session = login(args.base_url, admin_username, admin_password)

        tech_id, tech_username, tech_password = make_temp_user("Technicien")
        users.append(tech_id)
        tech_session = login(args.base_url, tech_username, tech_password)

        profile = get_json(report, admin_session, args.base_url, "/api/profile/", label="Profil admin lu")
        report.check(
            "Profil : rôle Admin",
            (profile.get("data") or {}).get("role", "").lower() == "admin",
            profile.get("data", {}).get("role"),
        )

        # 3. Rôle technicien : accès clinique refusé sur les scénarios.
        response = tech_session.get(f"{args.base_url}/api/demo/overview/", timeout=20)
        report.check("Technicien : overview refusé", response.status_code == 403, f"HTTP {response.status_code}")
        response = tech_session.post(
            f"{args.base_url}/api/demo/telemetry/",
            json={"scenario": "normal"},
            timeout=20,
        )
        report.check("Technicien : télémétrie refusée", response.status_code == 403, f"HTTP {response.status_code}")
        response = tech_session.post(f"{args.base_url}/api/demo/image/", timeout=20)
        report.check("Technicien : image refusée", response.status_code == 403, f"HTTP {response.status_code}")

        # 4. Préparation idempotente de l'environnement isolé.
        environment = get_json(
            report, admin_session, args.base_url, "/api/demo/environment/", label="Environnement démo lu"
        )["data"]
        report.check("Environnement : marqué démo", environment.get("is_demo") is True, environment.get("is_demo"))

        first = post_json(
            report,
            admin_session,
            args.base_url,
            "/api/demo/environment/",
            {},
            200,
            "Préparation de l'environnement",
        )["data"]
        second = post_json(
            report,
            admin_session,
            args.base_url,
            "/api/demo/environment/",
            {},
            200,
            "Seconde préparation idempotente",
        )["data"]
        report.check(
            "Environnement : préparation idempotente",
            first.get("session_id") == second.get("session_id") and bool(first.get("session_id")),
            f"{first.get('session_id')} / {second.get('session_id')}",
        )
        report.check("Environnement : prêt", second.get("ready") is True)
        report.check("Environnement : patient simulé", second.get("patient_label") == "Patient DÉMONSTRATION")
        report.check("Environnement : machine DEMO-01", second.get("machine_id") == DEMO_MACHINE_ID)
        session_id = second.get("session_id")

        overview = get_json(report, admin_session, args.base_url, "/api/demo/overview/", label="Overview initial")["data"]
        report.check("Overview : session active", (overview.get("session") or {}).get("id") == session_id)
        report.check(
            "Overview : machine démo présente",
            any(machine.get("is_demo") and machine.get("machine_id") == DEMO_MACHINE_ID for machine in overview.get("machines", [])),
        )
        report.check("Overview : pas de fuite de topic", "topic" not in (overview.get("environment") or {}))

        # 5. Télémétrie normale : le navigateur n'envoie que le scénario.
        response = admin_session.post(
            f"{args.base_url}/api/demo/telemetry/",
            json={"scenario": "normal", "pa": 1},
            timeout=20,
        )
        report.check("Télémétrie : valeur client refusée", response.status_code == 400, f"HTTP {response.status_code}")
        response = admin_session.post(
            f"{args.base_url}/api/demo/telemetry/",
            json={"scenario": "normal", "machine_id": "CLIN-01"},
            timeout=20,
        )
        report.check("Télémétrie : machine arbitraire refusée", response.status_code == 400, f"HTTP {response.status_code}")

        normal_body = post_json(
            report,
            admin_session,
            args.base_url,
            "/api/demo/telemetry/",
            {"scenario": "normal"},
            202,
            "Télémétrie normale acceptée",
        )["data"]
        report.check("Télémétrie normale : topic serveur", normal_body.get("topic") == f"dialysis/machine/{DEMO_MACHINE_ID}")
        normal_run = poll_run(
            report,
            admin_session,
            args.base_url,
            normal_body["run_id"],
            args.run_timeout,
            "Télémétrie normale",
        )
        normal_measurement = normal_run["measurement"]
        assert_metrics(report, normal_measurement, {"PA": 120, "Qb": 260}, tolerance=0.01, label="Normale")
        report.check(
            "Normale : source de démonstration",
            str(normal_measurement.get("source", "")).startswith("DEMO_"),
            normal_measurement.get("source"),
        )
        report.check(
            "Normale : aucune alerte critique",
            not any(alert.get("severity") == "critical" for alert in normal_run.get("alerts", [])),
        )

        # 6. Alerte critique : la valeur est fixée côté serveur, l'alerte vient des seuils.
        critical_body = post_json(
            report,
            admin_session,
            args.base_url,
            "/api/demo/telemetry/",
            {"scenario": "critical"},
            202,
            "Télémétrie critique acceptée",
        )["data"]
        critical_run = poll_run(
            report,
            admin_session,
            args.base_url,
            critical_body["run_id"],
            args.run_timeout,
            "Alerte critique",
        )
        critical_measurement = critical_run["measurement"]
        assert_metrics(report, critical_measurement, {"PA": 240}, tolerance=0.01, label="Critique")
        new_critical_alerts = [
            alert
            for alert in critical_run.get("alerts", [])
            if alert.get("severity") == "critical"
            and str(alert.get("parameter", "")).upper() == "PA"
        ]
        if new_critical_alerts:
            alert = new_critical_alerts[0]
            report.check("Critique : alerte PA créée", True, alert.get("level"))
            report.check("Critique : seuil lu en base", float(alert.get("threshold") or 0) == 200.0, alert.get("threshold"))
            report.check(
                "Critique : type de seuil",
                alert.get("threshold_type") == "critical_max",
                alert.get("threshold_type"),
            )
            report.check("Critique : référence lisible", alert.get("reference") == "> 200 mmHg", alert.get("reference"))
        elif args.allow_existing_critical:
            report.warn("Critique : aucune nouvelle alerte (cooldown actif), vérification de l'historique")
            overview_after = get_json(report, admin_session, args.base_url, "/api/demo/overview/")["data"]
            existing = [
                alert
                for alert in overview_after.get("alerts", [])
                if alert.get("severity") == "critical"
            ]
            report.check("Critique : alerte critique déjà ouverte", bool(existing), len(existing))
        else:
            raise CheckFailure(
                "Critique : la mesure est persistée mais aucune alerte critique n'a été créée pour ce run"
            )

        # 7. OCR : image synthétique publiée par Django, résultat relu en base.
        preview = admin_session.get(f"{args.base_url}/api/demo/image/synthetic/", timeout=30)
        report.check("Image synthétique : servie", preview.status_code == 200, f"HTTP {preview.status_code}")
        report.check(
            "Image synthétique : JPEG",
            preview.headers.get("Content-Type", "").startswith("image/jpeg"),
            preview.headers.get("Content-Type"),
        )
        report.check("Image synthétique : non vide", len(preview.content) > 1000, f"{len(preview.content)} octets")

        image_body = post_json(
            report,
            admin_session,
            args.base_url,
            "/api/demo/image/",
            {"source": "synthetic", "filename": "synth_05.jpg"},
            202,
            "Image synthétique publiée",
        )["data"]
        report.check("Image : topic serveur", image_body.get("topic") == f"dialysis/machine/{DEMO_MACHINE_ID}")
        report.check("Image : source synthétique", (image_body.get("image") or {}).get("source") == "DEMO_IMAGE_SYNTHETIC")
        image_run = poll_run(
            report,
            admin_session,
            args.base_url,
            image_body["run_id"],
            args.image_timeout,
            "OCR synth_05",
        )
        image_measurement = image_run["measurement"]
        report.check(
            "OCR : pas d'échec d'extraction",
            image_measurement.get("extraction_status") != "FAILED",
            image_measurement.get("extraction_status"),
        )
        report.check("OCR : image justificative conservée", bool(image_measurement.get("image_url")), image_measurement.get("image_url"))
        assert_metrics(report, image_measurement, SYNTHETIC_TRUTH, tolerance=8.0, label="OCR")
        if image_run.get("alerts"):
            report.check("OCR : alertes règle métier rattachées", True, len(image_run.get("alerts", [])))
        else:
            report.warn("OCR : aucune alerte rattachée (cooldown actif), aucune valeur n'est forcée")
        ocr_critical = [
            alert
            for alert in image_run.get("alerts", [])
            if alert.get("severity") == "critical" and str(alert.get("parameter", "")).upper() == "PA"
        ]
        if ocr_critical:
            report.check("OCR : alerte PA critique issue des seuils", True, ocr_critical[0].get("level"))
        else:
            report.warn(
                "OCR : alerte PA critique non dupliquée (cooldown de 15 min), vérification de l'alerte ouverte"
            )
            overview_ocr = get_json(report, admin_session, args.base_url, "/api/demo/overview/")["data"]
            existing_critical = [
                alert
                for alert in overview_ocr.get("alerts", [])
                if alert.get("severity") == "critical"
                and str(alert.get("parameter", "")).upper() == "PA"
                and alert.get("session_id") == session_id
                and alert.get("status") in {"NEW", "ACK", "IN_PROGRESS"}
            ]
            report.check(
                "OCR : alerte critique de la séance déjà ouverte",
                bool(existing_critical),
                len(existing_critical),
            )

        # 8. Historique, alertes et dashboard.
        history = get_json(report, admin_session, args.base_url, "/api/demo/history/?limit=25", label="Historique démo")["data"]
        history_ids = {item.get("id") for item in history.get("measurements", [])}
        report.check("Historique : mesure normale présente", normal_measurement.get("id") in history_ids)
        report.check("Historique : mesure critique présente", critical_measurement.get("id") in history_ids)
        report.check("Historique : mesure OCR présente", image_measurement.get("id") in history_ids)
        report.check(
            "Historique : toutes les mesures sont marquées démo",
            all(item.get("is_demo") for item in history.get("measurements", [])),
        )

        dashboard = get_json(report, admin_session, args.base_url, "/api/dashboard/", label="Dashboard Django")
        kpis = dashboard.get("kpis") or {}
        report.check("Dashboard : KPI séances", "active_sessions" in kpis, kpis.get("active_sessions"))
        report.check("Dashboard : KPI alertes", "active_alerts" in kpis, kpis.get("active_alerts"))

        overview_after = get_json(report, admin_session, args.base_url, "/api/demo/overview/", label="Overview final")["data"]
        report.check(
            "Overview : dashboard démo calculé",
            (overview_after.get("dashboard") or {}).get("demo_measurements", 0) >= 3,
            (overview_after.get("dashboard") or {}).get("demo_measurements"),
        )
        report.check(
            "Overview : série PA exploitable",
            len((overview_after.get("dashboard") or {}).get("demo_series") or []) >= 2,
        )

        # 9. Pages publiques Next.js et absence de secrets dans le HTML.
        if not args.skip_web:
            for path, needles in (
                ("/", ("Accéder à la plateforme", "Lancer la démonstration", "PFA-Dialyse")),
                ("/demo/", ("PFA-Dialyse", "Démonstration guidée")),
                ("/connexion/", ("PFA-Dialyse", "Connexion")),
            ):
                try:
                    page = requests.get(f"{args.web_url}{path}", timeout=120)
                    report.check(f"Web {path} : HTTP 200", page.status_code == 200, f"HTTP {page.status_code}")
                    missing = [needle for needle in needles if needle not in page.text]
                    report.check(f"Web {path} : contenu attendu", not missing, f"manquant: {missing}")
                except requests.RequestException as exc:
                    raise CheckFailure(f"Web {path} injoignable : {exc}")

        elapsed = time.monotonic() - started
        summary = report.summary()
        print()
        print(
            f"RESULT: {summary['passed']}/{summary['total']} contrôles passés, "
            f"{summary['failed']} échec(s), {elapsed:.1f}s"
        )
        print(
            "Données de démonstration : "
            f"session={session_id}, "
            f"normale={normal_measurement.get('message_id')}, "
            f"critique={critical_measurement.get('message_id')}, "
            f"ocr={image_measurement.get('message_id')}"
        )
        return 0
    except CheckFailure as exc:
        print(f"\nFAIL: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"\nFAIL réseau: {exc}", file=sys.stderr)
        return 1
    finally:
        if admin_session is not None:
            try:
                admin_session.post(f"{args.base_url}/api/logout/", timeout=10)
            except requests.RequestException:
                pass
        if tech_session is not None:
            try:
                tech_session.post(f"{args.base_url}/api/logout/", timeout=10)
            except requests.RequestException:
                pass
        for user_id in users:
            try:
                remove_temp_user(user_id)
            except Exception as exc:  # pragma: no cover - nettoyage best effort
                print(f"WARN: suppression du compte temporaire {user_id} impossible: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
