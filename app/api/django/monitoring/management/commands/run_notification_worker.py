import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from monitoring.notifications import process_notification_outbox

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Réessaie périodiquement les notifications critiques en attente."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=10)
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        interval = options["interval"]
        limit = options["limit"]
        if interval < 1:
            raise CommandError("--interval doit être supérieur ou égal à 1")
        if limit < 1:
            raise CommandError("--limit doit être supérieur ou égal à 1")

        self.stdout.write(
            f"Notification worker démarré (intervalle={interval}s, limite={limit})."
        )
        while True:
            try:
                result = process_notification_outbox(limit=limit)
            except DatabaseError:
                logger.exception("Base indisponible pendant le cycle de l'outbox n8n")
            else:
                if result["sent"] or result["retrying"] or result["dead_letter"]:
                    logger.info("Résultat outbox n8n: %s", result)
            time.sleep(interval)
