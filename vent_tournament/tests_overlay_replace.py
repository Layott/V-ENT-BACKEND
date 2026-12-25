"""Replace a file and keep its link, plan an upload, take a card off air.

Challengers Cup, December 2026: the stream pack was 31 then 41 files, VIDEO sent
new revisions twice, and there was no "replace this file", so both swaps were
done by shell so the links already in OBS kept working (CEO, inbox 679: "the
urls never change no matter what").
"""
import json
import shutil
import tempfile
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import Games, Users
from vent_event.models import Event
from vent_tournament.models import OverlayLayer, Tournament, TournamentOverlay
from vent_tournament.views_overlays import MAX_BYTES

FIRST = (b'<!doctype html><html><head><title>Bar</title></head><body>'
         b'<h1 data-vent="tournament.title">FIRST VERSION</h1></body></html>')
SECOND = (b'<!doctype html><html><head><title>Bar</title></head><body>'
          b'<h1 data-vent="tournament.title">SECOND VERSION</h1>'
          b'<p data-vent="team.name"></p></body></html>')
PLAIN = b'<!doctype html><html><head><title>p</title></head><body><b>ALIEN X</b></body></html>'

WIRING = [{'selector': '#x', 'kind': 'text', 'field': 'tournament.title'}]


def page(body, name='Scorebug.html'):
    return SimpleUploadedFile(name, body, content_type='text/html')


def make_user(name):
    user = Users.objects.create(
        username=name, email='%s@vent.test' % name, full_name=name.title(),
        login_session_token=('tk-%s' % name)[:16])
    user.login_session_created_at = timezone.now()
    user.save()
    return user


class Base(TestCase):
    """One tournament and one event, both owned by the same organiser."""

    def setUp(self):
        media = tempfile.mkdtemp(prefix='vent-p3-')
        self.addCleanup(shutil.rmtree, media, True)
        settings = override_settings(MEDIA_ROOT=media)
        settings.enable()
        self.addCleanup(settings.disable)

        self.client = APIClient()
        self.owner = make_user('p3owner')
        self.stranger = make_user('p3stranger')
        game = Games.objects.get_or_create(game_title='P3 Probe')[0]
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Replace Cup', tournament_creator=self.owner,
            tournament_game=game, tournament_type='online',
            tournament_access='team', tournament_visibility='public',
            entry_fee='Free', entry_fee_price=0, prize_type='no_prize',
            start_date_and_time=now + timedelta(days=2),
            end_date_and_time=now + timedelta(days=3), is_draft=False)
        self.event = Event.objects.create(
            name='Replace Con', creator=self.owner, event_type='physical',
            desc='A convention.', entry_fee=0,
            start_date=now + timedelta(days=10), end_date=now + timedelta(days=11),
            reg_start_date=now, reg_end_date=now + timedelta(days=9))
        self.tbase = '/tournament/%s/overlays/' % self.tournament.slug
        self.ebase = '/event/%s/overlays/' % self.event.slug

    # helpers

    def auth(self, user=None):
        user = user or self.owner
        return {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}

    def upload(self, base, body=FIRST, name='Scorebug.html'):
        res = self.client.post(base, {'file': page(body, name), 'name': name},
                               format='multipart', **self.auth())
        self.assertEqual(res.status_code, 201, res.content[:400])
        return TournamentOverlay.objects.get(pk=res.json()['data']['overlay']['id'])

    def replace(self, base, overlay, body=SECOND, name='new.html', user=None, auth=True):
        headers = self.auth(user) if auth else {}
        return self.client.post('%s%d/file/' % (base, overlay.id),
                                {'file': page(body, name)}, format='multipart', **headers)

    def undo(self, base, overlay, user=None, auth=True):
        headers = self.auth(user) if auth else {}
        return self.client.post('%s%d/file/undo/' % (base, overlay.id), **headers)

    def served(self, url):
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        return res.content

    def stamp(self, overlay):
        res = self.client.get('/overlay/%s/state/' % overlay.token)
        return json.loads(res.content)['data']['stamp']

    def listed(self, base, overlay):
        rows = self.client.get(base, **self.auth()).json()['data']['overlays']
        return next(r for r in rows if r['id'] == overlay.id)

    def bytes_of(self, overlay):
        overlay.refresh_from_db()
        with overlay.file.open('rb') as handle:
            return handle.read()


class ReplaceTests(Base):

    def check_replace_and_undo(self, base, owner_slug):
        o = self.upload(base)
        o.bindings = WIRING
        o.options = {'position': 'top_left', 'offset_x': 4, 'offset_y': 0}
        o.save(update_fields=['bindings', 'options'])
        OverlayLayer.objects.create(overlay=o, text='Sponsored')

        before = self.listed(base, o)
        self.assertFalse(before['can_undo'])
        token, short = o.token, o.short_name
        first_stamp = self.stamp(o)
        address = '/overlay/%s/%s/' % (owner_slug, short)
        self.assertIn(b'FIRST VERSION', self.served(address))

        res = self.replace(base, o)
        self.assertEqual(res.status_code, 200, res.content[:400])
        row = res.json()['data']['overlay']
        self.assertEqual(row['url'], before['url'])
        self.assertEqual(row['name'], before['name'])
        self.assertTrue(row['can_undo'])
        self.assertIn('notes', row)
        self.assertIn('team.name', row['bound_fields'])

        o.refresh_from_db()
        self.assertEqual((o.token, o.short_name), (token, short))
        self.assertEqual(o.bindings, WIRING)
        self.assertEqual(o.options['position'], 'top_left')
        self.assertEqual(o.text_layers.count(), 1)
        self.assertIn(b'SECOND VERSION', self.served(address))
        self.assertIn(b'SECOND VERSION', self.served('/overlay/%s/' % token))
        second_stamp = self.stamp(o)
        self.assertNotEqual(first_stamp, second_stamp)
        with o.previous_file.open('rb') as handle:
            self.assertEqual(handle.read(), FIRST)

        res = self.undo(base, o)
        self.assertEqual(res.status_code, 200, res.content[:400])
        row = res.json()['data']['overlay']
        self.assertEqual(row['url'], before['url'])
        # The newer file is kept in its place: a wrong press loses nothing.
        self.assertTrue(row['can_undo'])
        self.assertNotIn('team.name', row['bound_fields'])
        self.assertEqual(self.bytes_of(o), FIRST)
        self.assertEqual((o.token, o.short_name), (token, short))
        self.assertEqual(o.bindings, WIRING)
        self.assertNotEqual(self.stamp(o), second_stamp)

        again = self.undo(base, o)
        self.assertEqual(again.status_code, 200, again.content[:400])
        self.assertIn('team.name', again.json()['data']['overlay']['bound_fields'])
        self.assertIn(b'SECOND VERSION', self.bytes_of(o))

    def test_a_file_never_replaced_has_nothing_to_go_back_to(self):
        o = self.upload(self.tbase)
        res = self.undo(self.tbase, o)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'NOTHING_TO_UNDO')
        self.assertEqual(self.bytes_of(o), FIRST)

    def test_tournament_replace_keeps_the_link_and_undo_puts_it_back(self):
        self.check_replace_and_undo(self.tbase, self.tournament.slug)

    def test_event_replace_keeps_the_link_and_undo_puts_it_back(self):
        self.check_replace_and_undo(self.ebase, self.event.slug)

    def test_the_same_file_again_keeps_the_older_one_to_go_back_to(self):
        """Dropping the whole pack in again must not throw away the undo."""
        o = self.upload(self.tbase)
        self.assertEqual(self.replace(self.tbase, o).status_code, 200)
        res = self.replace(self.tbase, o)
        self.assertEqual(res.status_code, 200, res.content[:400])
        self.assertTrue(res.json()['data']['overlay']['can_undo'])
        self.assertEqual(self.undo(self.tbase, o).status_code, 200)
        self.assertEqual(self.bytes_of(o), FIRST)

    def test_refused_the_way_an_upload_refuses(self):
        o = self.upload(self.tbase)
        cases = [
            (page(SECOND, 'bar.png'), 'NOT_HTML'),
            (page(b'\x89PNG\r\n\x1a\n' + b'0' * 40, 'bar.html'), 'UNSUPPORTED_FILE'),
            (page(SECOND + b' ' * MAX_BYTES, 'bar.html'), 'TOO_LARGE'),
            (None, 'VALIDATION_ERROR'),
        ]
        for upload, code in cases:
            data = {'file': upload} if upload is not None else {}
            res = self.client.post('%s%d/file/' % (self.tbase, o.id), data,
                                   format='multipart', **self.auth())
            self.assertEqual(res.status_code, 400, (code, res.content[:300]))
            self.assertEqual(res.json()['code'], code)
        self.assertEqual(self.bytes_of(o), FIRST)
        self.assertFalse(o.previous_file)

    def test_warnings_come_back_for_the_new_file(self):
        o = self.upload(self.tbase)
        res = self.replace(self.tbase, o, body=PLAIN)
        self.assertEqual(res.status_code, 200)
        data = res.json()['data']
        self.assertTrue(data['warnings'])
        self.assertIn('not_driven', [n['code'] for n in data['overlay']['notes']])

    def check_nobody_else(self, base, code):
        o = self.upload(base)
        self.assertEqual(self.replace(base, o).status_code, 200)
        for kwargs in ({'user': self.stranger}, {'auth': False}):
            for res in (self.replace(base, o, body=PLAIN, **kwargs),
                        self.undo(base, o, **kwargs)):
                self.assertEqual(res.status_code, 403, res.content[:300])
                self.assertEqual(res.json()['code'], code)
        self.assertEqual(self.bytes_of(o), SECOND)

    def test_tournament_stranger_and_signed_out_are_refused(self):
        self.check_nobody_else(self.tbase, 'NOT_TOURNAMENT_ORGANIZER')

    def test_event_stranger_and_signed_out_are_refused(self):
        self.check_nobody_else(self.ebase, 'NOT_ORGANIZER')

    def test_another_tournament_cannot_reach_it_through_its_own_address(self):
        o = self.upload(self.tbase)
        self.assertEqual(self.replace(self.tbase, o).status_code, 200)
        other = Tournament.objects.create(
            tournament_title='Other Cup', tournament_creator=self.stranger,
            tournament_game=self.tournament.tournament_game, tournament_type='online',
            tournament_access='team', tournament_visibility='public',
            entry_fee='Free', entry_fee_price=0, prize_type='no_prize',
            start_date_and_time=self.tournament.start_date_and_time,
            end_date_and_time=self.tournament.end_date_and_time, is_draft=False)
        base = '/tournament/%s/overlays/' % other.slug
        for res in (self.replace(base, o, body=PLAIN, user=self.stranger),
                    self.undo(base, o, user=self.stranger)):
            self.assertEqual(res.status_code, 404, res.content[:300])
        self.assertEqual(self.bytes_of(o), SECOND)

    def test_another_owners_overlay_is_not_found(self):
        o = self.upload(self.tbase)
        self.assertEqual(self.replace(self.ebase, o).status_code, 404)
        self.assertEqual(self.undo(self.ebase, o).status_code, 404)


class PlanTests(Base):

    def plan(self, base, names, user=None, auth=True):
        headers = self.auth(user) if auth else {}
        return self.client.post(base + 'plan/', {'names': names}, format='json', **headers)

    def check_plan(self, base):
        o = self.upload(base, name='Score Bar.html')
        res = self.plan(base, ['SCORE BAR.HTM', 'score-bar.html', 'Lineup.html'])
        self.assertEqual(res.status_code, 200, res.content[:400])
        data = res.json()['data']
        self.assertEqual([f['name'] for f in data['files']],
                         ['SCORE BAR.HTM', 'score-bar.html', 'Lineup.html'])
        for row in data['files'][:2]:
            self.assertEqual(row['replaces']['id'], o.id)
            # The ending is the file's, not the overlay's name.
            self.assertEqual(row['replaces']['name'], 'Score Bar')
            self.assertEqual(self.listed(base, o)['name'], 'Score Bar')
            self.assertEqual(row['replaces']['url'], self.listed(base, o)['url'])
        self.assertIsNone(data['files'][2]['replaces'])
        self.assertEqual(data['max_bytes'], MAX_BYTES)
        self.assertEqual(data['accepted'], ['.html', '.htm'])

    def test_tournament_plan(self):
        self.check_plan(self.tbase)

    def test_event_plan(self):
        self.check_plan(self.ebase)

    def test_only_this_owners_overlays_match(self):
        self.upload(self.tbase)
        res = self.plan(self.ebase, ['Scorebug.html'])
        self.assertIsNone(res.json()['data']['files'][0]['replaces'])

    def test_a_name_the_overlay_routes_reserve_matches_itself(self):
        o = self.upload(self.tbase, name='state.html')
        res = self.plan(self.tbase, ['state.html'])
        self.assertEqual(res.json()['data']['files'][0]['replaces']['id'], o.id)

    def test_refusals(self):
        self.assertEqual(self.plan(self.tbase, ['a.html'], auth=False).status_code, 401)
        self.assertEqual(self.plan(self.tbase, ['a.html'], user=self.stranger).status_code, 403)
        self.assertEqual(self.plan(self.ebase, ['a.html'], auth=False).status_code, 401)
        self.assertEqual(self.plan(self.ebase, ['a.html'], user=self.stranger).status_code, 403)
        for bad in (None, 'a.html', [], [1], ['a.html'] * 501):
            res = self.plan(self.tbase, bad)
            self.assertEqual(res.status_code, 400, bad)
            self.assertEqual(res.json()['code'], 'VALIDATION_ERROR')


class BadBodyTests(Base):
    """A JSON body that is not an object is refused, never a 500."""

    def test_plan_and_animation_refuse_an_array_body(self):
        for base in (self.tbase, self.ebase):
            o = self.upload(base)
            for url in (base + 'plan/', '%s%d/animation/' % (base, o.id)):
                res = self.client.post(url, ['a.html'], format='json', **self.auth())
                self.assertEqual(res.status_code, 400, (url, res.content[:200]))
                self.assertEqual(res.json()['code'], 'VALIDATION_ERROR')


class OnAirTests(Base):

    def animate(self, base, overlay, action, user=None):
        return self.client.post('%s%d/animation/' % (base, overlay.id),
                                {'action': action}, format='json', **self.auth(user))

    def check_on_air(self, base):
        o = self.upload(base)
        self.assertTrue(self.listed(base, o)['on_air'])
        self.assertEqual(self.animate(base, o, 'hide').status_code, 200)
        self.assertFalse(self.listed(base, o)['on_air'])
        state = json.loads(self.client.get('/overlay/%s/state/' % o.token).content)
        self.assertTrue(state['data']['animation']['hidden'])
        self.assertEqual(self.animate(base, o, 'show').status_code, 200)
        self.assertTrue(self.listed(base, o)['on_air'])
        self.assertEqual(self.animate(base, o, 'hide', user=self.stranger).status_code, 403)
        self.assertTrue(self.listed(base, o)['on_air'])

    def test_tournament_on_air_follows_hide_and_show(self):
        self.check_on_air(self.tbase)

    def test_event_on_air_follows_hide_and_show(self):
        self.check_on_air(self.ebase)
