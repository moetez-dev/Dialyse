"""Supervision technique du systeme, utilisable en planification (cron).

Usage :
    python manage.py monitor_health            # rapport + mise a jour des alertes
    python manage.py monitor_health --json     # sortie JSON
    python manage.py monitor_health --quiet    # pas de sortie si tout va bien
"""

import json

from django.core.management.base import BaseCommand

from monitoring.supervisor import health_report


class Command(BaseCommand):
    help = "Controle l'etat technique de la chaine (base, IA, broker, tampon)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Afficher le rapport au format JSON.",
        )
        parser.add_argument(
            "--quiet",
            action="store_true",
            dest="quiet",
            help="Ne rien afficher si aucun probleme n'est detecte.",
        )

    def handle(self, *args, **options):
        report = health_report(record=True)
        status = report["status"]

        if options.get("as_json"):
            self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, default=str))
            return

        if status == "OK" and options.get("quiet"):
            return

        self.stdout.write(f"Etat global : {status}")
        self.stdout.write(f"Verifie le : {report['checked_at']}")
        for check in report["checks"]:
            self.stdout.write(f"  - {check['name']} : {check['status']} - {check['detail']}")
