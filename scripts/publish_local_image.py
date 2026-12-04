"""Publish a local image to the MQTT listener (simulation/demo helper).

The listener subscribes to ``dialysis/machine/#`` and treats a binary message
on ``dialysis/machine/{machine_id}/image`` as a dialysis-screen capture. This
script sends one local JPEG/PNG file so the full path

    image -> MQTT -> listener -> AI service -> validation -> database -> alerts

can be exercised without Raspberry Pi hardware or a camera.

Usage (from the repository root, with the broker and listener running):

    python scripts/publish_local_image.py \
        --image data/evaluation/synthetic/synth_03.jpg \
        --machine M001

The script only publishes; it never writes to the database. It exits non-zero
when the image is missing, unsupported, or the broker does not acknowledge the
publish.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)


def detect_mime(path: Path) -> str | None:
    head = path.read_bytes()[:16]
    for signature, mime in IMAGE_SIGNATURES:
        if head.startswith(signature):
            return mime
    return None


def make_client(client_id: str):
    import paho.mqtt.client as mqtt

    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    except AttributeError:  # paho-mqtt < 2
        return mqtt.Client(client_id=client_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Path to a JPEG or PNG capture.")
    parser.add_argument("--machine", default="M001", help="Machine id (default: M001).")
    parser.add_argument("--host", default="127.0.0.1", help="MQTT broker host.")
    parser.add_argument("--port", type=int, default=1883, help="MQTT broker port.")
    parser.add_argument("--qos", type=int, choices=(0, 1, 2), default=1)
    parser.add_argument("--timeout", type=float, default=15.0, help="Publish timeout (s).")
    args = parser.parse_args()

    image_path = Path(args.image)
    if not image_path.is_file():
        print(f"[ERREUR] Image introuvable : {image_path}", file=sys.stderr)
        return 2

    image_bytes = image_path.read_bytes()
    mime = detect_mime(image_path)
    if mime is None:
        print(
            f"[ERREUR] Type non supporte (JPEG/PNG attendu) : {image_path}",
            file=sys.stderr,
        )
        return 2

    topic = f"dialysis/machine/{args.machine}/image"
    client = make_client("publish-local-image")
    try:
        client.connect(args.host, args.port, 30)
        client.loop_start()
        result = client.publish(topic, image_bytes, qos=args.qos)
        result.wait_for_publish(timeout=args.timeout)
        if result.rc != 0 or not result.is_published():
            print(f"[ERREUR] Publication non acquittee (rc={result.rc})", file=sys.stderr)
            return 1
    except Exception as exc:  # broker absent, timeout, ...
        print(f"[ERREUR] Publication MQTT impossible : {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:
            pass

    print(
        f"[OK] {image_path.name} ({len(image_bytes)} octets, {mime}) "
        f"publie sur {topic} via {args.host}:{args.port}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
