"""The library of ready overlays (inbox 725 to 727): one list, and every format
on it held to the same rules, so a file added later is held by them too."""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase

from vent_event.models import EventManager
from vent_tournament import overlay_binding, overlay_library
from vent_tournament.models import TournamentStaff
from vent_tournament.overlay_library import catalogue
from vent_tournament.views_overlays import BINDINGS_FOR_EVENT, BINDINGS_FOR_TOURNAMENT

from .tests_production_kit import Base, person

#: Client names, player names and sponsors that may never sit in a default.
#: One list: a new client is added here.
FORBIDDEN_WORDS = (
    'Gemini', 'Cade', 'Bayse', 'Trace', 'GameEvo', 'Garena', 'Grow', 'Kon10dr', 'Dynasty',
    'Challengers', 'Super Japan', 'MPRO', 'AFC', 'Rivalry', 'Alien X', 'Winlola',
    'Alliance Francaise',
)

MAX_FORMAT_BYTES = int(1.5 * 1024 * 1024)
REQUIRED_VARIABLES = ('--kit-primary', '--kit-text', '--kit-font-primary')

_DATA_URI = re.compile(r'data:[^"\')\s]+', re.I)
_OUTSIDE = (
    re.compile(r'''(?<![-\w])(?:src|href)\s*=\s*(["'])(?!data:|#)[^"']*\1''', re.I),
    re.compile(r'''url\(\s*(["']?)(?!\s*(?:data:|#))''', re.I),
    re.compile(r'@import', re.I),
)


def format_faults(markup, kind):
    """What is wrong with one format's file, as a list of short words."""
    faults = []
    binding, fields, _ = overlay_binding.inspect(markup)
    if binding == overlay_binding.NONE:
        faults.append('not_bound')
    known = BINDINGS_FOR_EVENT if kind == 'event' else BINDINGS_FOR_TOURNAMENT
    if overlay_binding.unknown_fields(fields, set(known)):
        faults.append('unknown_name')
    bare = _DATA_URI.sub('data:', markup)
    if any(pattern.search(bare) for pattern in _OUTSIDE):
        faults.append('outside_request')
    if any(dash in markup for dash in (chr(0x2013), chr(0x2014))):
        faults.append('dash')
    if len(markup.encode('utf-8')) >= MAX_FORMAT_BYTES:
        faults.append('too_big')
    if any(v not in markup for v in REQUIRED_VARIABLES):
        faults.append('no_kit_variable')
    for word in FORBIDDEN_WORDS:
        if re.search(r'(?<![\w-])%s(?![\w-])' % re.escape(word), bare, re.I):
            faults.append('forbidden_word:%s' % word)
    return faults


GOOD = ('<!doctype html><style>.a{color:var(--kit-primary,#fff);background:var(--kit-text,#000);'
        'font-family:var(--kit-font-primary,"Vent Clash"),sans-serif}</style>'
        '<div class="a" data-vent="tournament.title">Cup</div>')


class FormatRuleTests(TestCase):
    def test_a_good_file_has_no_faults(self):
        self.assertEqual(format_faults(GOOD, 'tournament'), [])

    def test_each_rule_catches_its_own_fault(self):
        cases = {
            'not_bound': GOOD.replace('data-vent="tournament.title"', ''),
            'unknown_name': GOOD.replace('tournament.title', 'tournament.nothing'),
            'outside_request': GOOD + '<img src="x.png">',
            'dash': GOOD + chr(0x2014),
            'too_big': GOOD + ' ' * MAX_FORMAT_BYTES,
            'no_kit_variable': GOOD.replace('--kit-text', '--other'),
            'forbidden_word:Gemini': GOOD + '<b>Gemini</b>',
        }
        for fault, markup in cases.items():
            self.assertIn(fault, format_faults(markup, 'tournament'), fault)

    def test_outside_requests_of_every_shape(self):
        for extra in ('<img src="">', '<link href="https://x/y.css">', '<style>@import "a";</style>',
                      '<style>.b{background:url(pic.png)}</style>',
                      '<style>.b{background:url("//x/p.png")}</style>'):
            self.assertIn('outside_request', format_faults(GOOD + extra, 'tournament'), extra)
        for extra in ('<img src="data:image/png;base64,AFC+afc/x==">',
                      '<style>.b{background:url(data:image/png;base64,AA)}</style>'):
            self.assertEqual(format_faults(GOOD + extra, 'tournament'), [], extra)


class CatalogueTests(TestCase):
    def test_every_format_passes_every_rule(self):
        self.assertTrue(catalogue.ROWS)
        for row in catalogue.ROWS:
            for kind in row['for']:
                with self.subTest(key=row['key'], kind=kind):
                    self.assertEqual(format_faults(catalogue.markup(row['key'], kind), kind), [])

    def test_every_row_is_complete_and_uses_the_servers_words(self):
        games = {g['key'] for g in catalogue.GAMES}
        moments = {m['key'] for m in catalogue.MOMENTS}
        for row in catalogue.ROWS:
            key = row['key']
            self.assertTrue(row['name'] and row['says'], key)
            self.assertTrue(set(row['moments']) <= moments and row['moments'], key)
            self.assertTrue(set(row['games']) <= games and row['games'], key)
            self.assertTrue(set(row['for']) <= {'tournament', 'event'} and row['for'], key)
            self.assertEqual(len(row['size']), 2, key)
            self.assertIn(row['full_screen'], (True, False), key)
            self.assertIn('needs', row, key)
        for text in [r[f] for r in catalogue.ROWS for f in ('name', 'says')]:
            self.assertNotIn(chr(0x2014), text)

    def test_every_file_knows_how_to_leave(self):
        for row in catalogue.ROWS:
            if not row['built']:
                markup = catalogue.markup(row['key'])
                self.assertRegex(markup, r'<html[^>]* data-vent-exit="[1-9]\d{1,3}"', row['key'])
                self.assertIn('.vent-out', markup, row['key'])

    def test_a_file_names_the_open_licence_of_its_fonts(self):
        for row in catalogue.ROWS:
            if not row['built'] and 'font/' in catalogue.markup(row['key']):
                self.assertRegex(row['font_licence'], r'OFL|Apache|public domain', row['key'])

    def test_every_page_name_is_its_own(self):
        slugs = [f['slug'] for f in catalogue.listing()['formats']]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertIn('lower-third', slugs)
        self.assertIn('event-lower-third', slugs)

    def test_one_key_answers_one_format_per_kind(self):
        seen = [(row['key'], kind) for row in catalogue.ROWS for kind in row['for']]
        self.assertEqual(len(seen), len(set(seen)))

    def test_the_fifteen_shipped_templates_are_listed(self):
        rows = [(r['key'], k) for r in catalogue.ROWS for k in r['for'] if r.get('built')]
        self.assertEqual(len(rows), 15 + 0, rows)

    def test_every_file_has_a_row_and_every_row_without_a_maker_has_a_file(self):
        self.assertEqual(catalogue.problems(), [])

    def test_the_pairing_check_fails_both_ways(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'orphan.html').write_text(GOOD, encoding='utf-8')
            rows = [dict(catalogue.ROWS[0], key='missing', built=False)]
            found = catalogue.problems(folder=folder, rows=rows)
        self.assertEqual(sorted(found), ['file without a row: orphan', 'row without a file: missing'])


class SizeTests(TestCase):
    """Every word on every page can be sized in the studio. Read in a real
    browser by `tools/check-overlay-library-sizes.mjs`; skipped, and said so,
    where there is no node, Chrome or frontend to read it with."""

    def run_check(self, *args, tool='check-overlay-library-sizes.mjs'):
        node = shutil.which('node')
        if not node:
            self.skipTest('no node here')
        root = Path(__file__).resolve().parent.parent
        done = subprocess.run([node, str(root / 'tools' / tool), *args],
                              capture_output=True, text=True, encoding='utf-8', timeout=900,
                              env=dict(os.environ))
        if done.returncode == 3:
            self.skipTest(done.stdout.strip())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_every_word_takes_a_size(self):
        self.run_check()

    def test_the_check_catches_a_word_that_takes_none(self):
        self.run_check('--self-test')

    def test_a_stretched_wired_picture_is_reported_to_the_editor(self):
        self.run_check(tool='check-picture-stretch.mjs')

    def test_the_video_window_follows_its_box(self):
        self.run_check(tool='check-overlay-video-window.mjs')

    def test_the_picture_check_catches_an_unmeasured_picture(self):
        self.run_check('--self-test', tool='check-picture-stretch.mjs')

    def test_the_window_check_catches_a_cut_left_behind(self):
        self.run_check('--self-test', tool='check-overlay-video-window.mjs')


class GameKindTests(TestCase):
    def test_every_type_from_the_kits_is_a_default_or_says_why_not(self):
        """Inbox 725: "every overlay type we ever made"."""
        from .models import BroadcastElement
        from .overlay_library import coverage
        known = {row['key'] for row in catalogue.ROWS} | set(BroadcastElement.DESIGNED_KINDS)
        for name, (answers, count) in coverage.LISTS.items():
            self.assertEqual(sorted(answers), list(range(1, count + 1)), name)
            for number, answer in answers.items():
                keys = coverage.keys_of(answer)
                self.assertEqual([k for k in keys if k not in known], [], '%s %d' % (name, number))
                self.assertTrue(keys or len(answer.split()) > 4, '%s %d says nothing' % (name, number))

    def test_a_title_opens_the_shelf_on_its_own_kind_of_game(self):
        from vent_auth.game_modes import kind_of_game
        kinds = {g['key'] for g in catalogue.GAMES}
        for title, kind in (('EA SPORTS FC 26', 'football'), ('Free Fire', 'battle_royale'),
                            ('Call of Duty: Mobile', 'shooter'), ('Call of Duty: Warzone', 'battle_royale'),
                            ('Tekken 8', 'fighting'), ('Chess', 'board_card'),
                            ('Bruno Racing', ''), ('', ''), (None, '')):
            self.assertEqual(kind_of_game(title), kind, title)
            self.assertIn(kind or 'any', kinds)


class LibraryRouteTests(Base):
    def test_the_public_list_needs_no_session(self):
        res = self.client.get('/tournament/overlay-library/')
        self.assertEqual(res.status_code, 200)
        data = res.json()['data']
        self.assertEqual({m['key'] for m in data['moments']},
                         {m['key'] for m in catalogue.MOMENTS})
        self.assertTrue(data['games'][0]['label'])
        row = data['formats'][0]
        self.assertEqual(set(row), {'key', 'slug', 'name', 'says', 'moments', 'games', 'for', 'size',
                                    'full_screen', 'rows', 'needs', 'windows'})
        for key, windows in catalogue.WINDOWS.items():
            self.assertIsNotNone(catalogue.find(key), key)
            for x, y, w, h in windows:
                self.assertTrue(x >= 0 and y >= 0 and x + w <= 1920 and y + h <= 1080, key)

    def test_a_preview_is_the_file_alone_in_a_sandbox(self):
        res = self.client.get('/tournament/overlay-library/tournament/scorebar/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content.decode(), catalogue.markup('scorebar', 'tournament'))
        self.assertIn("default-src 'none'", res['Content-Security-Policy'])
        self.assertIn('sandbox allow-scripts', res['Content-Security-Policy'])
        self.assertNotIn('X-Frame-Options', res)
        self.assertEqual(self.client.post('/tournament/overlay-library/tournament/scorebar/').status_code, 405)
        for path in ('tournament/none', 'event/scorebar', 'team/scorebar', 'tournament/..%2f..%2fsettings'):
            self.assertEqual(self.client.get('/tournament/overlay-library/%s/' % path).status_code, 404, path)

    def test_an_owners_list_holds_only_its_kind(self):
        for url, kind in ((self.url('overlays/library/'), 'tournament'),
                          (self.eurl('overlays/library/'), 'event')):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, url)
            formats = res.json()['data']['formats']
            self.assertTrue(formats)
            self.assertTrue(all(kind in f['for'] for f in formats), url)

    def test_an_unknown_owner_is_404(self):
        res = self.client.get('/tournament/no-such-cup/overlays/library/')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()['code'], 'NOT_FOUND')

    def test_every_format_can_be_started_from_on_its_kind(self):
        for row in catalogue.ROWS:
            for kind in row['for']:
                url = (self.url if kind == 'tournament' else self.eurl)('overlays/')
                res = self.client.post(url, {'template': row['key']},
                                       content_type='application/json', **self.auth)
                self.assertEqual(res.status_code, 201, (row['key'], kind, res.content[:300]))

    def test_a_file_format_is_one_file_and_one_row(self):
        row = dict(catalogue.ROWS[0], key='fixture_bar', name='Fixture bar', built=False,
                   **{'for': ['tournament']})
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'fixture_bar.html').write_text(GOOD, encoding='utf-8')
            with mock.patch.object(catalogue, 'FORMATS_DIR', folder), \
                    mock.patch.object(catalogue, 'ROWS', catalogue.ROWS + [row]):
                res = self.client.post(self.url('overlays/'), {'template': 'fixture_bar'},
                                       content_type='application/json', **self.auth)
                self.assertEqual(res.status_code, 201, res.content[:300])
                self.assertEqual(res.json()['data']['overlay']['name'], 'Fixture bar')
                self.assertEqual(overlay_library.catalogue.markup('fixture_bar'), GOOD)

    def test_a_key_of_the_other_kind_is_unknown(self):
        res = self.client.post(self.eurl('overlays/'), {'template': 'scorebar'},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'UNKNOWN_TEMPLATE')


class ShelfRuleTests(Base):
    """What the shelf relies on the server to say (inbox 725, review of L4)."""

    def add(self, url, key, name):
        res = self.send('post', url, {'template': key, 'name': name})
        self.assertEqual(res.status_code, 201, res.content[:300])
        return res.json()['data']['overlay']['name']

    def test_the_same_design_twice_is_numbered(self):
        url = self.url('overlays/')
        self.assertEqual(self.add(url, 'versus', 'Versus card'), 'Versus card')
        self.assertEqual(self.add(url, 'versus', 'Versus card'), 'Versus card 2')
        self.assertEqual(self.add(url, 'versus', 'Versus card'), 'Versus card 3')
        # An event's list is its own.
        self.assertEqual(self.add(self.eurl('overlays/'), 'intro', 'Doors open'), 'Doors open')

    def test_every_list_says_who_may_run_the_broadcast(self):
        door, door_auth = person('kit_door')
        manager, manager_auth = person('kit_mgr')
        reporter, reporter_auth = person('kit_rep')
        caster, caster_auth = person('kit_cast')
        EventManager.objects.create(event=self.event, user=door, role='door')
        EventManager.objects.create(event=self.event, user=manager, role='manager')
        TournamentStaff.objects.create(
            tournament=self.tournament, user=reporter, permissions=['report'])
        TournamentStaff.objects.create(
            tournament=self.tournament, user=caster, permissions=['caster'])

        def said(url, auth):
            res = self.client.get(url, **auth)
            self.assertEqual(res.status_code, 200, res.content[:300])
            data = res.json()['data']
            rows = data['results'] if isinstance(data, dict) else data
            return [r['may_run_production'] for r in rows]

        events = '/event/my-events/'
        self.assertEqual(said(events, self.auth), [True])
        self.assertEqual(said(events, manager_auth), [True])
        self.assertEqual(said(events, door_auth), [False])
        mine = '/tournament/get-organizer-tournaments/'
        helping = '/tournament/get-helping-tournaments/'
        self.assertEqual(said(mine, self.auth), [True])
        self.assertEqual(said(helping, reporter_auth), [False])
        self.assertEqual(said(helping, caster_auth), [True])

    def test_a_sample_has_no_empty_picture_and_one_game(self):
        for kind, key in (('tournament', 'intro'), ('tournament', 'outro'), ('event', 'intro'),
                          ('event', 'now_next')):
            markup = catalogue.markup(key, kind)
            self.assertIn('img:not([src]) { visibility: hidden; }', markup)
            self.assertNotIn('Free Fire', markup)
            self.assertNotIn('Venue name', markup)

