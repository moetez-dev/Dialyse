#!/usr/bin/env python3
"""Exercise the local dialysis-critical-risk webhook using synthetic QA data."""

import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests


WEBHOOK_URL = "http://127.0.0.1:5678/webhook/dialysis-critical-risk"


def main():
    alert_id = str(uuid.uuid4())
    payload = {
        "alert_id": alert_id,
        "machine_id": "QA-SYNTHETIC-MACHINE",
        "seance_id": "QA-SYNTHETIC-SEANCE",
        "patient_id": None,
        "parameter": "PA",
        "danger_level": "HIGH",
        "message": "SYNTHETIC QA ONLY - not clinical data",
        "recommended_action": "QA transport check only",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ready": True,
        "risque_critique": True,
        "measurement": {
            "Qb": None,
            "PA": 220.0,
            "PV": None,
            "PTM": None,
            "UF_rate": None,
            "UF_volume": None,
            "Heparin": None,
        },
    }
    invalid_payload = {key: value for key, value in payload.items() if key != "machine_id"}
    non_critical_payload = {
        **payload,
        "alert_id": str(uuid.uuid4()),
        "danger_level": "MEDIUM",
        "risque_critique": False,
    }
    session = requests.Session()

    try:
        invalid = session.post(WEBHOOK_URL, json=invalid_payload, timeout=10)
        non_critical = session.post(WEBHOOK_URL, json=non_critical_payload, timeout=10)
        accepted = session.post(
            WEBHOOK_URL,
            json=payload,
            headers={"Idempotency-Key": alert_id},
            timeout=10,
        )
        duplicate = session.post(
            WEBHOOK_URL,
            json=payload,
            headers={"Idempotency-Key": alert_id},
            timeout=10,
        )
    except requests.RequestException as exc:
        print(f"n8n webhook unavailable: {type(exc).__name__}", file=sys.stderr)
        return 1

    responses = (
        ("invalid", invalid, 400),
        ("non-critical", non_critical, 422),
        ("accepted", accepted, 202),
        ("duplicate", duplicate, 200),
    )
    for label, response, expected_status in responses:
        try:
            body = response.json()
        except ValueError:
            print(f"{label}: expected JSON response, got HTTP {response.status_code}")
            return 1
        if response.status_code != expected_status:
            print(f"{label}: expected HTTP {expected_status}, got HTTP {response.status_code}")
            return 1
        if label == "invalid":
            if body.get("accepted") is not False or body.get("error") != "invalid_payload":
                print("invalid: workflow did not reject the payload")
                return 1
        elif label == "non-critical":
            if body.get("accepted") is not False or body.get("error") != "not_critical":
                print("non-critical: workflow did not reject the non-critical alert")
                return 1
        elif body.get("accepted") is not True:
            print(f"{label}: workflow did not accept the alert")
            return 1
        if label == "duplicate" and body.get("duplicate") is not True:
            print("duplicate: workflow did not mark the repeated alert as duplicate")
            return 1
        print(f"{label}: HTTP {response.status_code}, workflow={body.get('workflow', 'validated error')}")

    concurrent_payload = {**payload, "alert_id": str(uuid.uuid4())}

    def submit_duplicate(_):
        response = requests.post(WEBHOOK_URL, json=concurrent_payload, timeout=20)
        try:
            body = response.json()
        except ValueError:
            body = {}
        return (
            response.status_code,
            body.get("accepted") is True,
            body.get("duplicate") is True,
        )

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(submit_duplicate, range(8)))
    except requests.RequestException as exc:
        print(f"concurrent n8n webhook unavailable: {type(exc).__name__}", file=sys.stderr)
        return 1
    expected = [(202, True, False)] + [(200, True, True)] * 7
    if sorted(results) != sorted(expected):
        print(f"concurrent duplicate handling was unexpected: {sorted(results)}")
        return 1
    print("concurrent duplicates: one accepted, seven deduplicated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
