"""Make (or remove) a private REHEARSAL copy of a live tournament.

    python manage.py rehearsal_copy <source-slug> [--players 32] [--title "REHEARSAL ..."] [--dry-run]
    python manage.py rehearsal_copy --delete <rehearsal-slug>

The source is only ever read. See vent_tournament/rehearsal.py.
"""
from django.core.management.base import BaseCommand, CommandError

from vent_tournament import rehearsal
from vent_tournament.lookup import find


class Command(BaseCommand):
    help = 'Make a private rehearsal copy of a tournament, or delete one.'

    def add_arguments(self, parser):
        parser.add_argument('source', nargs='?', help='Slug of the tournament to copy.')
        parser.add_argument('--players', type=int, default=32)
        parser.add_argument('--title', default=None)
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--delete', metavar='REHEARSAL_SLUG', default=None)
        parser.add_argument('--api-base', default='https://api.v-ent.co')
        parser.add_argument('--site-base', default='https://v-ent.co')

    def handle(self, *args, **o):
        say = self.stdout.write
        try:
            if o['delete']:
                if o['dry_run']:
                    say('Would delete %s.' % o['delete'])
                    return
                counts = rehearsal.delete(o['delete'], source_slug=o['source'])
                say('Deleted %s: %s' % (o['delete'], counts))
                return
            if not o['source']:
                raise CommandError('Give the source slug, or --delete <rehearsal-slug>.')
            source = find(o['source'])
            if source is None:
                raise CommandError('No tournament called %s.' % o['source'])
            result = rehearsal.make(source, players=o['players'], title=o['title'],
                                    dry_run=o['dry_run'], out=say)
        except rehearsal.RehearsalError as exc:
            raise CommandError(str(exc))
        if o['dry_run']:
            return
        copy = result['tournament']
        u = rehearsal.urls(copy, result['overlays'], o['api_base'], o['site_base'])
        say('Rehearsal slug: %s' % copy.slug)
        say('Console:        %s' % u['console'])
        say('Page:           %s' % u['page'])
        say('Bracket API:    %s' % u['brackets'])
        say('Overlay feed:   %s' % u['feed'])
        say('Players: %d, stages: %d, studio assets: %d' % (result['players'], len(result['stages']), result['assets']))
        for name, url in u['overlays']:
            say('Overlay %-30s %s' % (name, url))
        say('Remove with: python manage.py rehearsal_copy --delete %s' % copy.slug)
