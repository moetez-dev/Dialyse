"""
scripts/make_synthetic_dataset.py
---------------------------------
Genere un jeu de donnees d'evaluation **synthetique** et etiquete.

Les images sont dessinees par le script lui-meme : la valeur affichee a
l'ecran est le ground truth par construction. Le jeu est donc explicitement
synthetique et ne contient aucune donnee de patient reel ; il ne permet
toutefois pas de mesurer la qualite de l'OCR sur de vraies images de
generateur, seulement la capacite du modele a lire un panneau de valeurs
lisible.

Usage :
    python scripts/make_synthetic_dataset.py --out data/evaluation/synthetic
"""

import argparse
import json
import os
import random

from PIL import Image, ImageDraw, ImageFont

# FOND : grille sombre, valeurs en clair, comme un ecran de generateur.
BACKGROUND = (14, 20, 28)
PANEL = (22, 32, 44)
TEXT = (226, 236, 244)
ACCENT = (37, 99, 235)

FIELD_LABELS = [
    ("Qb", "qb", "mL/min"),
    ("PA", "pa", "mmHg"),
    ("PV", "pv", "mmHg"),
    ("PTM", "ptm", "mmHg"),
    ("UF", "uf_volume", "mL"),
    ("UF/h", "uf_rate", "mL/h"),
    ("Hep", "heparin", "UI/h"),
]

# Plages utilisees pour fabriquer les valeurs synthetiques.
RANGES = {
    "qb": (180, 380),
    "pa": (60, 220),
    "pv": (40, 260),
    "ptm": (-80, 340),
    "uf_volume": (0, 4000),
    "uf_rate": (0, 1100),
    "heparin": (0, 2000),
}

WIDTH = 900
HEIGHT = 700


def _font(size):
    for candidate in (
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ):
        if os.path.exists(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_panel(values, path, seed):
    """Dessine un panneau de valeurs et enregistre l'image."""
    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image)
    title_font = _font(30)
    label_font = _font(24)
    value_font = _font(40)
    unit_font = _font(20)

    draw.rectangle([24, 24, WIDTH - 24, HEIGHT - 24], outline=PANEL, width=3)
    draw.text((48, 44), f"GENERATEUR {seed:02d} - DIALYSE", font=title_font, fill=ACCENT)

    column = 0
    row = 0
    for label, key, unit in FIELD_LABELS:
        value = values[key]
        x = 60 + column * 420
        y = 120 + row * 120
        draw.text((x, y), label, font=label_font, fill=(150, 165, 180))
        draw.text((x, y + 30), f"{value:g}", font=value_font, fill=TEXT)
        draw.text((x + 200, y + 48), unit, font=unit_font, fill=(150, 165, 180))
        row += 1
        if row == 4:
            row = 0
            column += 1

    image.save(path, "JPEG", quality=92)
    return path


def build(out_dir, count=6, seed=20260101):
    os.makedirs(out_dir, exist_ok=True)
    random.seed(seed)

    items = []
    for index in range(count):
        values = {}
        for key, (low, high) in RANGES.items():
            values[key] = round(random.uniform(low, high), 1)

        name = f"synth_{index + 1:02d}.jpg"
        path = os.path.join(out_dir, name)
        render_panel(values, path, index + 1)

        items.append(
            {
                "image": name,
                "expected": values,
                "tolerance": {
                    key: max(1.0, abs(values[key]) * 0.01)
                    for key in values
                },
            }
        )

    manifest = {
        "dataset": "synthetic-panels",
        "kind": "synthetic",
        "notes": (
            "Ecrans dessines par scripts/make_synthetic_dataset.py. "
            "Le ground truth est connu par construction : ce jeu mesure la "
            "capacite du modele a lire un panneau lisible, PAS la qualite de "
            "l'OCR sur de vraies images de generateur."
        ),
        "generator_seed": seed,
        "fields": [key for _, key, _ in FIELD_LABELS],
        "items": items,
    }

    manifest_path = os.path.join(out_dir, "dataset.json")
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)

    print(f"Jeu synthetique ecrit : {manifest_path} ({len(items)} images)")
    return manifest_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        default=os.path.join("data", "evaluation", "synthetic"),
        help="Repertoire de sortie du jeu de donnees.",
    )
    parser.add_argument("--count", type=int, default=6, help="Nombre d'images.")
    parser.add_argument("--seed", type=int, default=20260101, help="Graine aleatoire.")
    args = parser.parse_args()
    build(args.out, count=args.count, seed=args.seed)


if __name__ == "__main__":
    main()
