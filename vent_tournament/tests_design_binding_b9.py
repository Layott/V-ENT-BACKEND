"""Uploaded designs bound element by element, and the panel's control of their
animation (build list B9, inbox 608-9 and 608-10).

Layo: "decide where first goes, where mvp goes, where the image of the player
goes, control the animation". What would hurt on the day:
* a binding pointing at nothing, so the graphic shows the designer's dummy text;
* first place's name landing in the MVP's box (a field that is not the one chosen);
* a stranger replaying or hiding a design on air.
"""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import Games

from . import design_binding
from .models import Tournament, TournamentOverlay
from .tests_overlays import a_user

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
        res = self.client.post(self.base + 'bindings/', {'bindings': wiring}, format='json')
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
            ([{'selector': '#nothing', 'kind': 'text', 'field': 'knockout.mvp.name'}], 'UNKNOWN_ELEMENT'),
            ([{'selector': '#mvp > span', 'kind': 'text', 'field': 'knockout.made_up'}], 'UNKNOWN_FIELD'),
            ([{'selector': '#mvp > span', 'kind': 'text', 'field': 'knockout.places'}], 'LIST_NEEDS_A_REPEAT'),
        ]
        data = self.listing()
        real = self.by_sample(data['elements'], 'MVP NAME')['selector']
        for wiring, code in bad:
            for w in wiring:
                if w['selector'] == '#mvp > span':
                    w['selector'] = real
            res = self.client.post(self.base + 'bindings/', {'bindings': wiring}, format='json')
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
