"""Write the results played on this venue copy to a file for live (build list B15).

    python manage.py venue_results <slug> results.json

On live, the organiser sends it back from the console (Venue copy, Send results
back): a preview first, then the results are applied in playing order through
the same rules as a typed score.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from vent_tournament import venue
from vent_tournament.lookup import find


class Command(BaseCommand):
    help = 'Write every result played on this venue copy to a file for live.'

    def add_arguments(self, parser):
        parser.add_argument('tournament')
        parser.add_argument('file')

    def handle(self, *args, **options):
        tournament = find(options['tournament'])
        if tournament is None:
            raise CommandError('No tournament %s here.' % options['tournament'])
        data = venue.results(tournament)
        with open(options['file'], 'w', encoding='utf-8') as handle:
            json.dump(data, handle, indent=1)
        self.stdout.write('%d results written to %s' % (len(data['results']), options['file']))
