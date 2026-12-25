"""Settle matches whose check-in clock has run out. Run by cron every minute.

    * * * * * cd /srv/vent/backend && ./venv/bin/python manage.py settle_no_shows

A side that checked in beats one that did not, 0-3, and is sent on. Neither
checked in is left alone for the organiser. The public bracket and the match
page also settle a stale match when somebody looks, so this is what keeps a
bracket nobody is watching honest, not the only thing that does.

Safe to run twice: each match is claimed with `select_for_update` and settled
only while it is still scheduled.
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from vent_tournament.models import BracketMatch
from vent_tournament import stage_engine


class Command(BaseCommand):
    help = 'Forfeit matches where one side checked in and the other never did.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Say what would be settled and change nothing.')

    def handle(self, *args, **options):
        now = timezone.now()
        due = BracketMatch.objects.filter(status='scheduled',
                                          check_in_deadline__lte=now)
        if options['dry_run']:
            for m in due:
                one_side = stage_engine.on_time(m, 1) != stage_engine.on_time(m, 2)
                self.stdout.write('match %s: %s' % (
                    m.pk, 'would forfeit' if one_side else 'left for the organiser'))
            return
        settled = stage_engine.sweep_no_shows(now=now)
        confirmed = stage_engine.sweep_auto_confirms(now=now)
        self.stdout.write('%s settled, %s reports confirmed at %s' % (
            settled, confirmed, now.isoformat()))
        # A challenge ladder ends on a date, so nothing but a sweep ends it.
        self.stdout.write('%s ladders ended' % stage_engine.sweep_ended_ladders(now=now))
