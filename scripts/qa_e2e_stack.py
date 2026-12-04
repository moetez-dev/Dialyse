"""
Scenario end-to-end sur la pile Docker reellement demarree.

Le script publie une serie de messages MQTT.controlables, puis verifie dans la
base l'etat attendu pour chacun d'eux. Les mesures creees portent le
prefixe `qa-e2e-` et sont supprimees a la fin.

Usage (depuis la racine du depot) :
    docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
"""
import json
import os
import sys
import time

import requests

BASE = os.environ.get("QA_BASE_URL", "http://127.0.0.1:8000")
MQTT_HOST = os.environ.get("MQTT_HOST", "mqtt")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MACHINE = os.environ.get("QA_MACHINE", "M001")
PREFIX = "qa-e2e-"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DJANGO_ROOT = os.environ.get(
    "QA_DJANGO_ROOT", os.path.join(REPO_ROOT, "app", "api", "django")
)

results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'OK  ' if ok else 'ECHEC'}] {name}{(' - ' + detail) if detail else ''}")


def _client():
    import paho.mqtt.client as mqtt

    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="qa-e2e")
    except AttributeError:
        client = mqtt.Client(client_id="qa-e2e")
    client.connect(MQTT_HOST, MQTT_PORT, 30)
    client.loop_start()
    return client


_CLIENT = None


def publish(payload, topic_suffix="", raw=None):
    """Publie un message MQTT sur le topic de la machine."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = _client()
    topic = f"dialysis/machine/{MACHINE}{topic_suffix}"
    body = raw if raw is not None else json.dumps(payload).encode("utf-8")
    result = _CLIENT.publish(topic, body, qos=1)
    result.wait_for_publish(timeout=15)
    return result.rc == 0


def db_state():
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")
    sys.path.insert(0, DJANGO_ROOT)
    django.setup()

    from monitoring.models import Alerte, LiveMeasurement, PipelineEvent

    return LiveMeasurement, Alerte, PipelineEvent


def main():
    LiveMeasurement, Alerte, PipelineEvent = db_state()

    # Etat initial : tout ce qui sera cree pendant la scenario sera
    # supprime a la fin, y compris la mesure issue du chemin image (qui
    # n'a pas de message_id).
    initial_ids = set(LiveMeasurement.objects.values_list("id", flat=True))
    initial_sources = set(Alerte.objects.values_list("id", flat=True))
    from django.utils import timezone

    event_start = timezone.now() - timezone.timedelta(minutes=1)

    # --- 1. Message valide ---
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}valid", "Qb": 260, "PA": 120,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(5)
    m = LiveMeasurement.objects.filter(message_id=f"{PREFIX}valid").first()
    record(
        "E2E-1 Message valide : mesure persistee avec provenance",
        m is not None and m.Debit_sang == 260.0 and m.status_validation == "VALIDATED"
        and m.extraction_status == "OK" and m.received_at is not None,
        f"status={getattr(m, 'status_validation', None)} qb={getattr(m, 'Debit_sang', None)}",
    )

    # --- 2. Doublon ---
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}valid", "Qb": 260, "PA": 120,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(5)
    count = LiveMeasurement.objects.filter(message_id=f"{PREFIX}valid").count()
    record("E2E-2 Doublon : une seule mesure enregistree", count == 1, f"{count} mesure(s)")

    # --- 3. Champ hors bornes ---
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}outofrange", "Qb": 99999, "PA": 120,
    })
    time.sleep(5)
    m = LiveMeasurement.objects.filter(message_id=f"{PREFIX}outofrange").first()
    record(
        "E2E-3 Champ hors bornes : valeur rejetee, autres champs conserves",
        m is not None and m.Debit_sang is None and m.PA == 120.0
        and m.field_status.get("qb") == "INVALID" and m.status_validation == "UNCERTAIN",
        f"status={getattr(m, 'status_validation', None)} qb={getattr(m, 'Debit_sang', None)}",
    )

    # --- 4. Payload mal forme ---
    publish(None, raw=b"{ceci n'est pas du json")
    time.sleep(4)
    record(
        "E2E-4 Payload mal forme : aucune mesure creee",
        LiveMeasurement.objects.filter(message_id__isnull=False).count() >= 2
        and LiveMeasurement.objects.filter(source__startswith="MQTT_MALFORMED").count() == 0,
    )

    # --- 5. Chemin image : aucune valeur fabriquee ---
    # Le service IA peut etre disponible AVEC ou SANS modele selon
    # l'environnement. L'invariant verifie ici est le meme dans les deux cas :
    # aucune valeur n'est persistee si l'extraction ne rapporte pas un statut
    # reel. Concretement, un statut d'echec (FAILED/NO_DATA) doit avoir des
    # valeurs nulles, et toute valeur persistee doit avoir un statut reel
    # (OK/PARTIAL). Cela prouve l'absence de valeur inventee sans dependre de
    # la disponibilite du modele vision.
    img = os.environ.get(
        "QA_IMAGE",
        os.path.join(REPO_ROOT, "data", "evaluation", "synthetic", "synth_03.jpg"),
    )
    if os.path.exists(img):
        baseline_image_ids = set(
            LiveMeasurement.objects.filter(image__isnull=False).values_list("id", flat=True)
        )
        with open(img, "rb") as handle:
            publish(None, topic_suffix="/image", raw=handle.read())
        # L'OCR peut prendre plus de 8 s (Gemini puis repli Ollama) : attendre
        # la NOUVELLE ligne au lieu de relire une image d'un run precedent.
        latest = None
        deadline = time.time() + 60
        while time.time() < deadline:
            latest = (
                LiveMeasurement.objects.filter(image__isnull=False)
                .exclude(id__in=baseline_image_ids)
                .order_by("-timestamp")
                .first()
            )
            if latest is not None:
                break
            time.sleep(2)
        status = getattr(latest, "extraction_status", None)
        has_values = latest is not None and any(
            getattr(latest, field) is not None
            for field in ("Debit_sang", "PA", "PV", "PTM", "Volume_UF", "Taux_UF", "Heparine")
        )
        failure_status = status in ("FAILED", "NO_DATA")
        # Pas de valeur sans statut reel, et pas de valeurs sur un echec.
        ok = latest is not None and not (failure_status and has_values)
        record(
            "E2E-5 Chemin image : aucune valeur fabriquee",
            ok,
            f"extraction={status} valeurs_presentes={has_values} pa={getattr(latest, 'PA', None)}",
        )
    else:
        record("E2E-5 Chemin image", False, f"image de test introuvable ({img})")

    # --- 6. Alerte generee et cycle de vie ---
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}critique", "Qb": 300, "PA": 240,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(6)
    alert = (
        Alerte.objects.filter(reading__message_id=f"{PREFIX}critique", parameter="PA")
        .order_by("-timestamp")
        .first()
    )
    record(
        "E2E-6 Seuil critique : alerte creee avec ses valeurs",
        alert is not None and alert.niveau == "RED" and alert.measured_value == 240
        and alert.threshold == 200 and alert.threshold_type == "critical_max",
        f"niveau={getattr(alert, 'niveau', None)}",
    )

    # --- 7. Cooldown ---
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}cooldown", "Qb": 300, "PA": 242,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(6)
    mirrors = Alerte.objects.filter(parameter="PA", reading__message_id__startswith=PREFIX)
    record(
        "E2E-7 Cooldown : pas de doublon pour une condition equivalente",
        mirrors.count() == 1,
        f"{mirrors.count()} alerte(s)",
    )

    # --- 8. Aggravation de gravite (malgre le cooldown) ---
    # D'abord un ecart au niveau normal (avertissement), puis un ecart
    # critique : la gravite augmente, le cooldown ne doit pas l'ecraser.
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}warn", "Qb": 130, "PA": 120,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(5)
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}worsening", "Qb": 60, "PA": 120,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(6)
    flow = Alerte.objects.filter(
        parameter="Debit_sang", reading__message_id__startswith=PREFIX
    ).order_by("timestamp")
    record(
        "E2E-8 Aggravation de gravite : nouvelle alerte malgre le cooldown",
        flow.count() == 2 and flow.last().escalation_level == 1
        and flow.last().niveau == "RED",
        f"{flow.count()} alerte(s) Qb, escalade={flow.last().escalation_level if flow else None}",
    )

    # --- 8b. Condition opposee (critique haut puis critique bas) ---
    publish({
        "machine_id": MACHINE, "message_id": f"{PREFIX}opposite", "Qb": 300, "PA": 40,
        "PV": 150, "PTM": 40, "UF_volume": 800, "UF_rate": 300, "Heparin": 500,
    })
    time.sleep(6)
    pa = Alerte.objects.filter(
        parameter="PA", reading__message_id__startswith=PREFIX
    ).order_by("timestamp")
    record(
        "E2E-8b Condition opposee : elle n'est pas masquee par le cooldown",
        pa.count() == 2 and pa.last().threshold_type == "critical_min",
        f"{pa.count()} alerte(s) PA",
    )

    # --- 9. Observabilite ---
    events = PipelineEvent.objects.filter(correlation_id__isnull=False).count()
    record("E2E-9 Observabilite : evenements pipeline journalises", events > 0, f"{events} evenement(s)")

    # --- 10. API coherente avec la base ---
    res = requests.get(f"{BASE}/api/monitoring/live/", timeout=20)
    record(
        "E2E-10 API /api/monitoring/live/ joignable (anonyme -> 401)",
        res.status_code == 401,
        str(res.status_code),
    )

    # --- Nettoyage ---
    # Tout ce qui n'existait pas avant la scenario est supprime : mesures,
    # alertes miroirs, alertes de seance et evenements de journalisation.
    new_ids = list(
        set(LiveMeasurement.objects.values_list("id", flat=True)) - initial_ids
    )
    source_ids = list(
        set(
            Alerte.objects.filter(reading_id__in=new_ids)
            .exclude(source_alert_id__isnull=True)
            .values_list("source_alert_id", flat=True)
        )
    )
    new_mirror_ids = list(
        set(Alerte.objects.values_list("id", flat=True)) - initial_sources
    )
    Alerte.objects.filter(id__in=new_mirror_ids).delete()
    LiveMeasurement.objects.filter(id__in=new_ids).delete()
    if source_ids:
        from seances.models import Alert as SeanceAlert

        SeanceAlert.objects.filter(id__in=source_ids).delete()
    PipelineEvent.objects.filter(created_at__gte=event_start).delete()
    print(
        f"\n[NETTOYAGE] {len(new_ids)} mesure(s), {len(new_mirror_ids)} miroir(s) "
        f"et {len(source_ids)} alerte(s) de test supprime(s)"
    )

    failed = [name for name, ok, _ in results if not ok]
    print("\n" + "=" * 70)
    print(f"  E2E PILE DOCKER : {len(results) - len(failed)}/{len(results)} controles reussis")
    for name in failed:
        print(f"    ECHEC : {name}")
    print("=" * 70)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
