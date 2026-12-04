"""Pull the saved registration addresses whose timer has come round (B4).

Run from cron beside the other due-work commands:

    */5 * * * * cd /srv/vent/backend && ./venv/bin/python manage.py pull_registration_sources

Each source keeps its own outcome (`last_result`), which the organiser reads on
the import panel; a failure here is the other app's address, never a reason to
stop the rest.
"""
from django.core.management.base import BaseCommand

from vent_tournament import intake_sources


class Command(BaseCommand):
    help = 'Pull saved registration addresses that are due, through their saved mapping.'

    def handle(self, *args, **options):
        pulled, failed = intake_sources.run_due()
        if pulled or failed:
            self.stdout.write('pulled %d, failed %d' % (pulled, failed))
