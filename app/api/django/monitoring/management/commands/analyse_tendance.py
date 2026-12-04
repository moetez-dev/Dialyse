"""Analyse de tendance d'une seance, utilisable en planification.

Usage :
    python manage.py analyse_tendance <session_id>
    python manage.py analyse_tendance <session_id> --fenetre 240 --enregistrer
"""

import json

from django.core.management.base import BaseCommand, CommandError

from monitoring.trends import analyse_seance, persist_analysis
from seances.models import Seance


class Command(BaseCommand):
    help = "Calcule les tendances observees des parametres d'une seance."

    def add_arguments(self, parser):
        parser.add_argument("session_id", help="Identifiant (UUID) de la seance.")
        parser.add_argument(
            "--fenetre",
            type=int,
            default=180,
            help="Taille de la fenetre d'observation en minutes (defaut : 180).",
        )
        parser.add_argument(
            "--min-samples",
            type=int,
            default=3,
            help="Nombre minimal de mesures pour calculer une tendance (defaut : 3).",
        )
        parser.add_argument(
            "--enregistrer",
            action="store_true",
            dest="save",
            help="Enregistrer l'analyse en base (avec sa fenetre et sa version).",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Afficher le resultat au format JSON.",
        )

    def handle(self, *args, **options):
        session_id = options["session_id"]
        try:
            seance = Seance.objects.get(id=session_id)
        except (Seance.DoesNotExist, ValueError):
            raise CommandError(f"Seance introuvable : {session_id}")

        analysis = analyse_seance(
            seance,
            window_minutes=max(5, options["fenetre"]),
            min_samples=max(2, options["min_samples"]),
        )
        if options.get("save"):
            analysis["stored"] = len(persist_analysis(seance, analysis))

        if options.get("as_json"):
            self.stdout.write(json.dumps(analysis, ensure_ascii=False, indent=2, default=str))
            return

        self.stdout.write(f"Statut global : {analysis['status']}")
        self.stdout.write(analysis["summary"])
        for item in analysis["parameters"]:
            self.stdout.write(f"  - {item['parameter']} : {item['status']} - {item['explanation']}")
