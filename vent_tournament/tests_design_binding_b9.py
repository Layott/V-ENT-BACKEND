"""Uploaded designs bound element by element, and the panel's control of their
animation (build list B9, inbox 608-9 and 608-10).

Layo: "decide where first goes, where mvp goes, where the image of the player
goes, control the animation". What would hurt on the day:
* a binding pointing at nothing, so the graphic shows the designer's dummy text;
* first place's name landing in the MVP's box (a field that is not the one chosen);
* a stranger replaying or hiding a design on air.
"""
import json

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import Games

from . import design_binding
from .models import Tournament, TournamentOverlay
from .tests_overlays import a_user, version_of

LEADERBOARD = """<!doctype html><html><head><style>.row{animation:in .4s}</style></head><body>
<div id="board">
  <h1 class="title">LEADERBOARD</h1>
  <div id="mvp"><img class="pic" src="x.png"><span class="who">MVP NAME</span></div>
  <ul class="rows">
    <li class="row"><span class="pos">1</span><span class="name">PLAYER</span><img class="face" src="a.png"></li>
    <li class="row"><span class="pos">2</span><span class="name">PLAYER</span><img class="face" src="a.png"></li>
    <li class="row"><span class="pos">3</span><span class="name">PLAYER</span><img class="face" src="a.png"></li>
  </ul>
</div></body></html>"""


class DesignBindingTests(TestCase):
    def setUp(self):
        cache.clear()  # the public feed reuses its on-air block for two seconds
        self.client = APIClient()
        game = Games.objects.get_or_create(game_title='Design Probe')[0]
        self.organiser = a_user('db_org')
        self.stranger = a_user('db_stranger')
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Design Probe Cup', tournament_creator=self.organiser,
            tournament_game=game, tournament_type='physical', tournament_access='individual',
            tournament_visibility='public', entry_fee='Free', entry_fee_price=0, prize_type='no_prize',
            start_date_and_time=now + timezone.timedelta(days=2),
            end_date_and_time=now + timezone.timedelta(days=3), is_draft=False)
        res = self._upload(LEADERBOARD, 'leaderboard.html')
        self.assertEqual(res.status_code, 201, res.content[:300])
        self.overlay = TournamentOverlay.objects.get(tournament=self.tournament)
        self.base = '/tournament/%s/overlays/%d/' % (self._key(), self.overlay.id)

    def _as(self, user):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer %s' % user.login_session_token)

    def _key(self):
        return self.tournament.slug or self.tournament.tournament_id

    def _upload(self, markup, name):
        self._as(self.organiser)
        return self.client.post('/tournament/%s/overlays/' % self._key(),
                                {'file': SimpleUploadedFile(name, markup.encode('utf-8'),
                                                            content_type='text/html')},
                                format='multipart')

    def listing(self):
        self._as(self.organiser)
        res = self.client.get(self.base + 'elements/')
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def by_sample(self, rows, sample):
        return next(e for e in rows if e['sample'] == sample)

    def test_the_file_is_read_into_texts_pictures_and_repeated_rows(self):
        data = self.listing()
        kinds = {(e['kind'], e['sample']) for e in data['elements']}
        self.assertIn(('text', 'LEADERBOARD'), kinds)
        self.assertIn(('text', 'MVP NAME'), kinds)
        rows = next(e for e in data['elements'] if e['kind'] == 'repeat')
        self.assertEqual(rows['rows'], 3)
        inside = {(f['kind'], f['sample']) for f in rows['row_fields']}
        self.assertIn(('text', 'PLAYER'), inside)
        self.assertIn(('src', ''), inside)
        self.assertTrue(any(f['key'] == 'knockout.mvp.logo' for f in data['fields']))
        self.assertIn('knockout.places', data['row_fields'])

    def test_wiring_is_saved_and_served_with_the_page(self):
        data = self.listing()
        mvp_name = self.by_sample(data['elements'], 'MVP NAME')
        mvp_pic = next(e for e in data['elements'] if e['kind'] == 'src' and 'mvp' in e['selector'])
        rows = next(e for e in data['elements'] if e['kind'] == 'repeat')
        name_cell = next(f for f in rows['row_fields'] if f['sample'] == 'PLAYER')
        face = next(f for f in rows['row_fields'] if f['kind'] == 'src')
        wiring = [
            {'selector': mvp_name['selector'], 'kind': 'text', 'field': 'knockout.mvp.name'},
            {'selector': mvp_pic['selector'], 'kind': 'src', 'field': 'knockout.mvp.logo', 'delay_ms': 300},
            {'selector': rows['selector'], 'kind': 'repeat', 'field': 'knockout.places',
             'row_fields': [{'selector': name_cell['selector'], 'kind': 'text', 'field': 'name'},
                            {'selector': face['selector'], 'kind': 'src', 'field': 'logo'}]},
        ]
        res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': wiring}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        repeat = next(b for b in res.json()['data']['bindings'] if b['kind'] == 'repeat')
        self.assertEqual(repeat['limit'], 3)
        self.overlay.refresh_from_db()
        listed = self.client.get('/tournament/%s/overlays/' % self._key()).json()['data']
        rows = listed.get('overlays') or listed.get('results') or []
        self.assertEqual(rows[0]['binding'], 'marked')
        page = APIClient().get('/overlay/%s/' % self.overlay.token).content.decode()
        self.assertIn('data-bindings=', page)
        self.assertIn('knockout.mvp.name', page)
        self.assertIn('/overlay/%s/state/' % self.overlay.token, page)

    def test_a_binding_must_point_at_something_real(self):
        self._as(self.organiser)
        bad = [
            # Malformed. A well formed selector the file does not hold is taken,
            # because the drawn page can name what its script fills (inbox 719).
            ([{'selector': '#nothing, #mvp', 'kind': 'text', 'field': 'knockout.mvp.name'}], 'UNKNOWN_ELEMENT'),
            ([{'selector': '#mvp > span', 'kind': 'text', 'field': 'knockout.made_up'}], 'UNKNOWN_FIELD'),
            ([{'selector': '#mvp > span', 'kind': 'text', 'field': 'knockout.places'}], 'LIST_NEEDS_A_REPEAT'),
        ]
        data = self.listing()
        real = self.by_sample(data['elements'], 'MVP NAME')['selector']
        for wiring, code in bad:
            for w in wiring:
                if w['selector'] == '#mvp > span':
                    w['selector'] = real
            res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': wiring}, format='json')
            self.assertEqual(res.status_code, 400, (code, res.content[:200]))
            self.assertEqual(res.json()['code'], code)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.bindings, [])

    def test_the_panel_plays_hides_and_holds_the_animation(self):
        self._as(self.organiser)
        state = lambda: APIClient().get('/overlay/%s/state/' % self.overlay.token).json()['data']['animation']
        before = state()['play']
        self.client.post(self.base + 'animation/', {'action': 'play'}, format='json')
        self.assertEqual(state()['play'], before + 1)
        self.client.post(self.base + 'animation/', {'action': 'hide'}, format='json')
        self.assertTrue(state()['hidden'])
        self.client.post(self.base + 'animation/', {'action': 'hold', 'replay_on_change': False}, format='json')
        now = state()
        self.assertTrue(now['hold'])
        self.assertFalse(now['replay_on_change'])

    def test_a_stranger_cannot_wire_or_run_a_design(self):
        self._as(self.stranger)
        self.assertEqual(self.client.get(self.base + 'elements/').status_code, 403)
        self.assertEqual(self.client.post(self.base + 'animation/', {'action': 'hide'}, format='json').status_code, 403)
        self.overlay.refresh_from_db()
        self.assertFalse(design_binding.animation_of(self.overlay)['hidden'])

    def test_inside_a_broadcast_the_design_reads_the_broadcast_feed(self):
        self._as(self.organiser)
        session = self.client.post('/tournament/%s/studio/sessions/' % self._key(), {'name': 'Day 1'},
                                   format='json').json()['data']['session']
        page = APIClient().get('/overlay/%s/?s=%s' % (self.overlay.token, session['token'])).content.decode()
        self.assertIn('/studio/%s/feed/' % session['token'], page)
        plain = APIClient().get('/overlay/%s/?s=not-a-broadcast' % self.overlay.token).content.decode()
        self.assertNotIn('/studio/', plain.split('data-feed=')[1].split(' ')[0])

    def _feed_of(self, query=''):
        page = APIClient().get('/overlay/%s/%s' % (self.overlay.token, query)).content.decode()
        tag = page.split('id="vent-overlay-runtime"')[1].split('>')[0]
        return tag.split('data-feed="')[1].split('"')[0], 'data-follow="1"' in tag

    def test_with_no_s_the_page_follows_the_live_broadcast(self):
        """Inbox 695: a page opened with no `?s=` reads the tournament's live
        broadcast, and is told it is following so it can ask again."""
        feed, follows = self._feed_of()
        self.assertIn('/tournament/%s/overlay-feed/' % self._key(), feed)
        self.assertTrue(follows)
        self._as(self.organiser)
        session = self.client.post('/tournament/%s/studio/sessions/' % self._key(), {'name': 'Day 1'},
                                   format='json').json()['data']['session']
        feed, follows = self._feed_of()
        self.assertIn('/studio/%s/feed/' % session['token'], feed)
        self.assertTrue(follows)

    def test_s_off_stays_on_the_public_feed_and_a_named_broadcast_is_not_following(self):
        self._as(self.organiser)
        session = self.client.post('/tournament/%s/studio/sessions/' % self._key(), {'name': 'Day 1'},
                                   format='json').json()['data']['session']
        feed, follows = self._feed_of('?s=off')
        self.assertNotIn('/studio/', feed)
        self.assertFalse(follows)
        feed, follows = self._feed_of('?s=%s' % session['token'])
        self.assertIn('/studio/%s/feed/' % session['token'], feed)
        self.assertFalse(follows)

    def test_the_public_feed_says_a_broadcast_is_live_and_never_names_it(self):
        url = '/tournament/%s/overlay-feed/' % self._key()
        before = APIClient().get(url).json()['data']
        self.assertIs(before['broadcast_live'], False)
        self._as(self.organiser)
        session = self.client.post('/tournament/%s/studio/sessions/' % self._key(), {'name': 'Day 1'},
                                   format='json').json()['data']['session']
        cache.clear()
        raw = APIClient().get(url).content.decode()
        self.assertIs(json.loads(raw)['data']['broadcast_live'], True)
        self.assertNotIn(session['token'], raw)
        self.assertNotEqual(json.loads(raw)['data']['version'], before['version'])

    def test_the_runtime_reloads_a_following_page_at_most_once_a_minute(self):
        import os
        from django.conf import settings
        with open(os.path.join(settings.BASE_DIR, 'static', 'overlay-runtime.js'), encoding='utf-8') as fh:
            source = fh.read()
        self.assertIn("getAttribute('data-follow')", source)
        self.assertIn('if (followMoved(data)) return;', source)
        self.assertIn('60000', source.split('function followMoved')[1].split('location.reload')[0])


class WiringUsabilityTests(DesignBindingTests):
    """Inbox 670: the organiser could not find the score, the player names or
    the pictures, and a saved wiring needed several presses to show."""

    def test_the_picker_is_grouped_and_names_players_scores_and_pictures(self):
        fields = self.listing()['fields']
        groups = {f['group'] for f in fields}
        for wanted in ('The match this link shows', 'The match after it', 'Tournament',
                       'Lists and tables'):
            self.assertIn(wanted, groups)
        by_key = {f['key']: f for f in fields}
        self.assertEqual(by_key['match.home.name']['label'], 'Home player or team name')
        self.assertEqual(by_key['match.away.score']['label'], 'Away score')
        self.assertEqual(by_key['match.home.logo']['kind'], 'picture')
        self.assertEqual(by_key['tournament.banner']['kind'], 'picture')
        self.assertIn('tournament.prize_pool', by_key)
        self.assertTrue(all(f.get('group') in design_binding.GROUPS for f in fields))

    def test_every_field_offered_is_in_the_public_feed(self):
        feed = APIClient().get('/tournament/%s/overlay-feed/' % self._key()).json()['data']

        def reachable(path):
            node = feed
            for part in path.split('.'):
                if isinstance(node, list):
                    if not part.isdigit() or int(part) >= len(node):
                        return True  # an empty list is a feed that has no rows yet
                    node = node[int(part)]
                elif node is None:
                    return True  # a block not filled yet, such as the champion before the final
                elif isinstance(node, dict):
                    if part not in node:
                        return False
                    node = node[part]
                else:
                    return False
            return True

        for f in design_binding.field_catalogue():
            if f['key'].startswith('clock.') or f['key'] in ('standings', 'players'):
                continue  # the clock is a broadcast's; the runtime reads these lists from `teams`
            if f['key'].startswith(('team.', 'player.')):
                continue  # the runtime reads these from the `teams` rows
            self.assertTrue(reachable(f['key']), f['key'])

    def test_a_picture_can_be_fitted_and_positioned_and_a_bad_choice_is_refused(self):
        data = self.listing()
        pic = next(e for e in data['elements'] if e['kind'] == 'src' and 'mvp' in e['selector'])
        ok = {'selector': pic['selector'], 'kind': 'src', 'field': 'on_air.match.home.logo',
              'fit': 'contain', 'position': 'top'}
        res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [ok]}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        saved = res.json()['data']['bindings'][0]
        self.assertEqual((saved['fit'], saved['position']), ('contain', 'top'))
        page = APIClient().get('/overlay/%s/' % self.overlay.token).content.decode()
        self.assertIn('&quot;match.home.logo&quot;', page)
        self.assertIn('contain', page)
        bad = dict(ok, fit='stretch')
        res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [bad]}, format='json')
        self.assertEqual(res.json()['code'], 'BAD_FIT')

    def test_saving_twice_in_a_row_keeps_the_second(self):
        data = self.listing()
        name = self.by_sample(data['elements'], 'MVP NAME')['selector']
        for field in ('on_air.match.home.name', 'on_air.match.away.name'):
            res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [
                {'selector': name, 'kind': 'text', 'field': field}]}, format='json')
            self.assertEqual(res.status_code, 200)
        page = APIClient().get('/overlay/%s/' % self.overlay.token).content.decode()
        self.assertIn('&quot;match.away.name&quot;', page)
        self.assertNotIn('match.home.name', page)

    def test_the_feed_carries_the_match_on_air_with_players_scores_and_pictures(self):
        from .models import BracketMatch, TournamentStation
        station = TournamentStation.objects.create(tournament=self.tournament, name='Station 1')
        a, b = a_user('wire_a'), a_user('wire_b')
        from .models import TournamentRegistration
        ra = TournamentRegistration.objects.create(tournament=self.tournament, user=a, status='confirmed')
        rb = TournamentRegistration.objects.create(tournament=self.tournament, user=b, status='confirmed')
        BracketMatch.objects.create(tournament=self.tournament, round_number=1, match_number=1,
                                    participant_1=ra, participant_2=rb, status='in_progress',
                                    station=station.name, score_p1=2, score_p2=1)
        feed = APIClient().get('/tournament/%s/overlay-feed/' % self._key()).json()['data']
        match = feed['on_air']['match']
        self.assertEqual((match['home']['score'], match['away']['score']), (2, 1))
        self.assertTrue(match['home']['name'])
        self.assertIn('logo', match['home'])
        self.assertEqual(match['round_label'], 'Final')
        self.assertEqual(feed['on_air']['station'], 'Station 1')
        self.assertIn('banner', feed['tournament'])
        self.assertIn('prize_pool', feed['tournament'])
