"""Read the Central Bank of Nigeria's dollar rate and move the prices that follow it.

    */15 * * * *  cd /srv/vent/backend && ./venv/bin/python manage.py read_cbn_rate --quiet

The CBN publishes one rate each business day at no fixed hour and sometimes
corrects one, so it is asked often. It exits 0 when the CBN cannot be reached:
the last rate stays, and the admins are told once if it goes stale.
"""
from django.core.management.base import BaseCommand

from vent_auth import rates


class Command(BaseCommand):
    help = "Update currency rates from the CBN's official dollar rate."

    def add_arguments(self, parser):
        parser.add_argument('--quiet', action='store_true',
                            help='Only say something when it goes wrong.')

    def handle(self, *args, **options):
        error = rates.read_cbn()
        if error:
            self.stderr.write(self.style.WARNING('%s The last rate is still in place.' % error))
            return
        if not options['quiet']:
            now = rates.dollar_now(private=True)
            self.stdout.write(self.style.SUCCESS(
                'N%s for $1 on %s, N%s with the margin.'
                % (now['naira'], now['day'], now['naira_with_margin'])))
