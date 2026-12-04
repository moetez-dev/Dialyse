"""Découverte, santé et exécution des six agents de surveillance.

Usage :
    python manage.py agents_status --list
    python manage.py agents_status --health
    python manage.py agents_status --health --json
    python manage.py agents_status --run-pipeline <measurement_id> --analyze --no-ai
    python manage.py agents_status --run measurement_validation --payload '{"qb": 300}'

La commande ne crée aucune donnée clinique : l'exécution du pipeline de
validation est en lecture seule (elle journalise seulement des événements
techniques). L'analyse IA est explicitement optionnelle.
"""

import json
import uuid

from django.core.management.base import BaseCommand, CommandError

from monitoring.agents import (
    get_agent,
    health_report,
    list_agents,
    run_full_pipeline,
)


class Command(BaseCommand):
    help = "Liste, contrôle et exécute les six agents de surveillance."

    def add_arguments(self, parser):
        parser.add_argument("--list", action="store_true", dest="list_agents")
        parser.add_argument("--health", action="store_true", dest="health")
        parser.add_argument("--json", action="store_true", dest="as_json")
        parser.add_argument(
            "--run",
            dest="run_agent",
            help="Nom de l'agent à exécuter.",
        )
        parser.add_argument(
            "--payload",
            default="{}",
            help="Charge utile JSON pour --run (défaut : {}).",
        )
        parser.add_argument(
            "--run-pipeline",
            dest="run_pipeline",
            help="Identifiant UUID d'une LiveMeasurement pour le pipeline complet.",
        )
        parser.add_argument(
            "--analyze",
            action="store_true",
            help="Active l'analyse/conseil IA dans le pipeline (plus lent).",
        )
        parser.add_argument(
            "--no-ai",
            action="store_true",
            dest="no_ai",
            help="Force le repli déterministe (aucun appel modèle).",
        )
        parser.add_argument(
            "--no-notify",
            action="store_true",
            dest="no_notify",
            help="N'exécute pas l'agent de notification.",
        )

    def handle(self, *args, **options):
        as_json = options["as_json"]

        if options["list_agents"]:
            payload = {"agents": list_agents()}
            self._print(payload, as_json)
            if as_json:
                return
            for item in payload["agents"]:
                self.stdout.write(
                    f"- {item['name']} ({item['label']}) v{item['version']} : "
                    f"{item['description']}"
                )
            return

        if options["run_pipeline"]:
            from monitoring.models import LiveMeasurement

            try:
                measurement_id = uuid.UUID(str(options["run_pipeline"]))
            except ValueError as exc:
                raise CommandError(f"UUID invalide : {exc}") from exc
            try:
                measurement = LiveMeasurement.objects.select_related(
                    "seance", "seance__patient", "seance__machine"
                ).get(id=measurement_id)
            except LiveMeasurement.DoesNotExist as exc:
                raise CommandError("Mesure introuvable.") from exc

            result = run_full_pipeline(
                measurement,
                analyze_alerts=bool(options["analyze"]),
                generate_advice=True,
                notify=not options["no_notify"],
                use_ai=not options["no_ai"],
            )
            self._print(result, True)
            return

        if options["run_agent"]:
            try:
                payload = json.loads(options["payload"] or "{}")
            except json.JSONDecodeError as exc:
                raise CommandError(f"JSON invalide : {exc}") from exc
            if not isinstance(payload, dict):
                raise CommandError("--payload doit être un objet JSON.")
            try:
                agent = get_agent(options["run_agent"])
            except KeyError as exc:
                raise CommandError(str(exc)) from exc
            result = agent.run(**payload)
            self._print(result.as_dict(), True)
            return

        # Par défaut : santé.
        report = health_report()
        self._print(report, as_json)
        if as_json:
            return
        self.stdout.write(f"Santé globale des agents : {report['status']}")
        self.stdout.write(
            f"OK={report['agents_ok']} WARNING={report['agents_warning']} "
            f"ERROR={report['agents_error']} total={report['agents_total']}"
        )
        for item in report["agents"]:
            self.stdout.write(f"  - {item['agent']} : {item['status']}")
            for check in item.get("checks", []):
                self.stdout.write(
                    f"      {check.get('component')} : {check.get('status')} — "
                    f"{check.get('detail')}"
                )

    def _print(self, payload, as_json):
        if as_json:
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        elif isinstance(payload, dict):
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
