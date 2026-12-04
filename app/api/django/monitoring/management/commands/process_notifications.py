from django.conf import settings
from django.core.management.base import BaseCommand

from monitoring.notifications import process_notification_outbox


class Command(BaseCommand):
    help = "Traite les notifications critiques en attente."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        result = process_notification_outbox(limit=max(1, options["limit"]))
        self.stdout.write(self.style.SUCCESS(str(result)))
