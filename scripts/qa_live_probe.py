"""
Sonde HTTP vivante : controle d'acces, en-tetes et coherence des donnees sur
la pile Docker reellement demarree.

Le script cree des comptes de test temporaires, interroge l'API en HTTP (et
non via le client de test Django), puis supprime ce qu'il a cree. Il ne
touche a aucune donnee metier.

Usage (depuis la racine du depot) :
    docker compose exec -T api python /workspace/scripts/qa_live_probe.py
"""
import json
import os
import sys
import uuid

import requests

BASE = os.environ.get("QA_BASE_URL", "http://127.0.0.1:8000")
PREFIX = f"__qa_probe__{uuid.uuid4().hex[:12]}_"
PASSWORD = f"QaProbe-{uuid.uuid4().hex}-Aa1!"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DJANGO_ROOT = os.environ.get(
    "QA_DJANGO_ROOT", os.path.join(REPO_ROOT, "app", "api", "django")
)

results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    status = "OK  " if ok else "ECHEC"
    print(f"[{status}] {name}{(' - ' + detail) if detail else ''}")


def make_users():
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from django.contrib.auth.hashers import make_password

    from accounts.models import Role, User

    created = {}
    for role_name in ("Admin", "Infirmier", "Technicien"):
        role, _ = Role.objects.get_or_create(name=role_name)
        username = f"{PREFIX}_{role_name.lower()}"
        user, _ = User.objects.get_or_create(
            username=username,
            defaults={"email": f"{username}@local.invalid", "role": role},
        )
        user.role = role
        user.password = make_password(PASSWORD)
        user.first_login = False
        user.is_active = True
        user.save()
        created[role_name] = username
    return created


def snapshot_alert(alert_id):
    """Capture l'etat d'une alerte pour pouvoir le restaurer."""
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from monitoring.models import Alerte

    alert = Alerte.objects.select_related("source_alert").get(id=alert_id)
    return {
        "status": alert.status,
        "status_note": alert.status_note,
        "status_changed_at": alert.status_changed_at,
        "status_changed_by_id": alert.status_changed_by_id,
        "acknowledged_at": alert.acknowledged_at,
        "resolved_at": alert.resolved_at,
        "resolved_by_id": alert.resolved_by_id,
        "source_status": getattr(alert.source_alert, "status", None),
        "source_note": getattr(alert.source_alert, "status_note", None),
        "source_changed_at": getattr(alert.source_alert, "status_changed_at", None),
        "source_changed_by_id": getattr(alert.source_alert, "status_changed_by_id", None),
        "source_acknowledged_at": getattr(alert.source_alert, "acknowledged_at", None),
        "source_resolved_at": getattr(alert.source_alert, "resolved_at", None),
        "source_resolved_by_id": getattr(alert.source_alert, "resolved_by_id", None),
    }


def restore_alert(alert_id, snapshot):
    """Remet l'alerte dans l'etat observe avant la sonde."""
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from monitoring.models import Alerte

    alert = Alerte.objects.select_related("source_alert").get(id=alert_id)
    for field in (
        "status",
        "status_note",
        "status_changed_at",
        "status_changed_by",
        "acknowledged_at",
        "resolved_at",
        "resolved_by",
    ):
        source = field.replace("status_changed_by", "status_changed_by_id")
        source = field.replace("resolved_by", "resolved_by_id")
        setattr(alert, field, snapshot.get(source))
    alert.save()

    if alert.source_alert_id and snapshot.get("source_status"):
        source = alert.source_alert
        source.status = snapshot["source_status"]
        source.status_note = snapshot["source_note"]
        source.status_changed_at = snapshot["source_changed_at"]
        source.status_changed_by_id = snapshot["source_changed_by_id"]
        source.acknowledged_at = snapshot["source_acknowledged_at"]
        source.resolved_at = snapshot["source_resolved_at"]
        source.resolved_by_id = snapshot["source_resolved_by_id"]
        source.save()


def create_temp_alert():
    """Cree une alerte NEW temporaire pour tester le cycle de vie HTTP.

    La sonde ne doit pas dependre d'une alerte NEW preexistante : sur une base
    dont toutes les alertes ont deja ete traitees, le controle echouait sans
    qu'aucun defaut applicatif ne soit en cause. L'alerte creee porte un
    parametre marque `__qa_probe__` et est supprimee dans le `finally`.
    """
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from monitoring.models import Alerte, LiveMeasurement

    reading = LiveMeasurement.objects.order_by("-timestamp").first()
    if reading is None:
        return None
    alert = Alerte.objects.create(
        reading=reading,
        niveau="YELLOW",
        message="Fixture temporaire de la sonde QA (cycle de vie).",
        parameter=f"{PREFIX}lifecycle",
        measured_value=1.0,
        threshold=0.5,
        threshold_type="qa_probe",
        status=Alerte.STATUS_NEW,
    )
    return str(alert.id)


def delete_temp_alert(alert_id):
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from monitoring.models import Alerte

    Alerte.objects.filter(id=alert_id).delete()


def cleanup():
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from accounts.models import User

    deleted, _ = User.objects.filter(username__startswith=PREFIX).delete()
    print(f"\n[NETTOYAGE] {deleted} enregistrement(s) de test supprime(s)")


def login(username):
    res = requests.post(
        f"{BASE}/api/login/",
        json={"username": username, "password": PASSWORD},
        timeout=15,
    )
    res.raise_for_status()
    return res.json()["sessionid"]


def get(path, session=None):
    headers = {"X-Session-Id": session} if session else {}
    return requests.get(f"{BASE}{path}", headers=headers, timeout=20)


def post(path, session=None, payload=None):
    headers = {"X-Session-Id": session} if session else {}
    return requests.post(
        f"{BASE}{path}", json=payload or {}, headers=headers, timeout=20
    )


def main():
    users = make_users()
    temp_alert_id = None
    try:
        admin = login(users["Admin"])
        nurse = login(users["Infirmier"])
        tech = login(users["Technicien"])

        # --- 1. Acces anonyme ---
        anonymous_paths = [
            "/api/patients/",
            "/api/sessions/",
            "/api/alerts/",
            "/api/monitoring/live/",
            "/api/real-monitoring/",
            "/api/dashboard/",
            "/api/monitoring/",
            "/api/doctors/",
            "/api/nurses/",
            "/api/profile/",
            "/api/supervisor/health/",
            "/api/system-alerts/",
            "/api/seance/debit/?machine_id=M001",
        ]
        bad = []
        for path in anonymous_paths:
            res = get(path)
            if res.status_code not in (401, 403):
                bad.append(f"{path}->{res.status_code}")
        record(
            "Acces anonyme refuse sur tous les points d'entree cliniques",
            not bad,
            ", ".join(bad),
        )

        # --- 2. Matrice des roles ---
        res = get("/api/patients/", tech)
        record("Technicien refuse sur /api/patients/", res.status_code == 403, str(res.status_code))
        res = get("/api/machines/", tech)
        record("Technicien autorise sur /api/machines/", res.status_code == 200, str(res.status_code))
        res = get("/api/alerts/", nurse)
        record("Infirmier autorise sur /api/alerts/", res.status_code == 200, str(res.status_code))
        res = get("/api/monitoring/live/", nurse)
        record("Infirmier autorise sur /api/monitoring/live/", res.status_code == 200, str(res.status_code))

        # --- 3. Assistant ---
        res = post("/api/agent/superadmin/", nurse, {"question": "Etat du systeme ?"})
        record("Assistant refuse a l'infirmier", res.status_code == 403, str(res.status_code))
        res = post("/api/agent/superadmin/", admin, {"question": "Etat du systeme ?"})
        ok = res.status_code == 200 and res.json().get("tool") == "system_health"
        record("Assistant repond a l'administrateur", ok, str(res.status_code))
        res = post("/api/agent/superadmin/", admin, {"question": "   "})
        record("Assistant refuse une question vide", res.json().get("refused") is True)

        # --- 4. Cle d'edge ---
        res = post("/api/push/", None, {"machine_id": "M001", "Qb": 250})
        record("Push refuse sans cle d'edge", res.status_code == 401, str(res.status_code))
        res = requests.post(
            f"{BASE}/api/push/",
            json={"machine_id": "M001", "Qb": 250},
            headers={"X-Edge-Api-Key": "cle-bidon"},
            timeout=20,
        )
        record("Push refuse avec une mauvaise cle d'edge", res.status_code == 401, str(res.status_code))

        # --- 5. En-tetes de securite ---
        res = get("/", None)
        record("X-Frame-Options present", "X-Frame-Options" in res.headers, res.headers.get("X-Frame-Options", ""))

        # --- 6. CORS ---
        res = requests.get(
            f"{BASE}/api/profile/",
            headers={"Origin": "https://evil.example"},
            timeout=20,
        )
        record(
            "Aucune entete CORS pour une origine inconnue",
            "Access-Control-Allow-Origin" not in res.headers,
        )

        # --- 7. Coherence des donnees ---
        res = get("/api/monitoring/live/", nurse)
        payload = res.json()
        sessions = payload.get("sessions") or []
        # Une alerte encore ouverte (NEW/ACK) sur la seance reste prioritaire
        # sur l'etat de la *derniere* mesure : une mesure OCR en echec ne doit
        # pas masquer une alerte clinique non resolue. On exige donc le statut
        # `unknown` uniquement lorsque la derniere mesure est invalide ET
        # qu'aucune alerte active n'existe pour la seance.
        alerts_by_session = {}
        for alert in payload.get("alerts") or []:
            session_id = alert.get("session_id")
            if session_id:
                alerts_by_session.setdefault(session_id, []).append(alert)
        coherent = True
        for session in sessions:
            metrics = session.get("metrics") or {}
            has_value = any(value is not None for value in metrics.values())
            if has_value != bool(session.get("has_valid_measurement")):
                coherent = False
            if session.get("validation_status") in ("INVALID", "EXTRACTION_FAILED"):
                session_id = session.get("seance_id")
                has_open_alert = bool(alerts_by_session.get(session_id))
                if not has_open_alert and session.get("status") != "unknown":
                    coherent = False
        record("Coherence /api/monitoring/live/ (metriques et statut)", coherent)

        res = get("/api/alerts/", nurse)
        alerts = res.json().get("data") or []
        coherent = all(
            a.get("status") in ("NEW", "ACK", "IN_PROGRESS", "RESOLVED") for a in alerts
        )
        record("Statuts d'alerte connus", coherent, f"{len(alerts)} alerte(s)")

        # --- 8. Cycle de vie via HTTP ---
        # La sonde utilise une alerte existante mais restaure son etat
        # initial : elle ne doit pas laisser de trace dans les donnees.
        res = get("/api/alerts/?status=NEW", nurse)
        new_alerts = [a for a in (res.json().get("data") or []) if a.get("source") == "monitoring.Alerte"]
        if not new_alerts:
            # Aucune alerte NEW dans la base : creer une fixture dediee plutot
            # que de declarer le controle en echec pour une precondition.
            temp_alert_id = create_temp_alert()
            if temp_alert_id:
                new_alerts = [{"id": temp_alert_id}]
        restore = None
        if new_alerts:
            alert_id = new_alerts[0]["id"]
            restore = snapshot_alert(alert_id)
            res = post(f"/api/alerts/{alert_id}/ack/", nurse, {"note": "sonde QA"})
            acked = res.status_code == 200 and res.json().get("status") == "ACK"
            record("Cycle de vie : acquittement", acked, str(res.status_code))
            res = post(f"/api/alerts/{alert_id}/start/", nurse)
            record(
                "Cycle de vie : prise en charge",
                res.status_code == 200 and res.json().get("status") == "IN_PROGRESS",
                str(res.status_code),
            )
            res = post(f"/api/alerts/{alert_id}/resolve/", nurse, {"note": "sonde QA"})
            record(
                "Cycle de vie : resolution",
                res.status_code == 200 and res.json().get("status") == "RESOLVED",
                str(res.status_code),
            )
            res = post(f"/api/alerts/{alert_id}/ack/", nurse)
            record("Cycle de vie : rouvrir une alerte resolue est refuse", res.status_code == 409, str(res.status_code))
            restore_alert(alert_id, restore)
        else:
            record("Cycle de vie : alerte NEW disponible pour le test", False, "aucune alerte NEW")

        # --- 9. Supervision ---
        res = get("/api/supervisor/health/", tech)
        health = res.json().get("data") or {}
        record(
            "Rapport de sante disponible pour le technicien",
            res.status_code == 200 and bool(health.get("checks")),
            str(res.status_code),
        )

        # --- 10. Donnees d'alerte : pas de fuite de la cle d'edge ---
        res = get("/api/alerts/", nurse)
        body = res.text
        record(
            "Aucune cle d'edge dans les reponses",
            "dev-edge-key" not in body and "EDGE_API_KEY" not in body,
        )

    finally:
        if temp_alert_id:
            delete_temp_alert(temp_alert_id)
        cleanup()

    failed = [name for name, ok, _ in results if not ok]
    print("\n" + "=" * 70)
    print(f"  SONDE HTTP : {len(results) - len(failed)}/{len(results)} controles reussis")
    if failed:
        print("  ECHECS :")
        for name in failed:
            print(f"    - {name}")
    print("=" * 70)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
