"""Load a venue copy into this database (build list B15).

On the venue PC, after `migrate` on a fresh database:

    python manage.py venue_load <slug>-venue-copy.json

The tournament, its bracket, its broadcast and the event's uploaded designs
arrive with live's own ids, so the results file written afterwards
(`venue_results`) names the same matches live has.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from vent_tournament import venue


class Command(BaseCommand):
    help = 'Load a venue copy of one tournament (made on live with Copy down) into this database.'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--replace', action='store_true',
                            help='Load a newer copy over the one already here.')

    def handle(self, *args, **options):
        try:
            with open(options['file'], encoding='utf-8') as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise CommandError('Could not read %s: %s' % (options['file'], exc))
        try:
            done = venue.load(data, replace=options['replace'])
        except venue.VenueError as exc:
            raise CommandError(exc.code)
        t = done.get('tournament') or {}
        self.stdout.write('loaded %s (%d rows, %d files)' % (t.get('title') or t.get('slug'),
                                                              done['objects'], done['files']))
        if data.get('files_left_out'):
            self.stdout.write('files left out (too large to carry): %d' % len(data['files_left_out']))
