"""The Program link shows what is on air (production audit 715, PP, gates D1 and D2).

Walked on 24 December 2026: "Put on air" on the score bar left the Program page
empty, because Program stacked the four layers only. One press must be enough.

The server owns the list and its order (`program` in the feed, `on_air_now` for
the console): the layers, then V-ENT's graphics by what they are, then by when
each went on air, then the uploaded overlays that were put on Program. The page
draws the list and sorts nothing.
"""
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from vent_auth.models import Games, Users
from vent_event.models import Event
from vent_tournament.models import BroadcastElement, BroadcastSlot, Tournament, TournamentOverlay


def _user(name):
    user = Users.objects.create(
        username=name, email='%s@vent.test' % name,
        login_session_token=('p-%s' % name)[:16], is_active=True)
    user.login_session_created_at = timezone.now()
    user.login_session_2fa_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class RankTests(TestCase):
    def test_every_graphic_has_one_rank(self):
        ranked = [k for _group, kinds in BroadcastElement.PROGRAM_GROUPS for k in kinds]
        self.assertEqual(sorted(ranked), sorted(set(ranked)), 'a kind is in two groups')
        self.assertEqual(sorted(ranked), sorted(k for k, _ in BroadcastElement.KINDS))

    def test_the_order_of_the_groups_back_to_front(self):
        rank = BroadcastElement.program_rank
        self.assertLess(rank('play_area'), rank('starting_soon'))
        self.assertLess(rank('starting_soon'), rank('standings'))
        self.assertLess(rank('standings'), rank('lower_third'))
        self.assertLess(rank('lower_third'), rank('scorebar'))
        self.assertLess(rank('scorebar'), rank('transition'))


class _Program:
    """The same questions asked of a tournament and of an event."""

    kind = 'tournament'
    #: Two kinds this owner may broadcast, back and front.
    low = high = same_a = same_b = ''

    def setUp(self):
        media = tempfile.mkdtemp()
        settings = override_settings(MEDIA_ROOT=media)
        settings.enable()
        self.addCleanup(settings.disable)
        self.organiser, self.auth = _user('ppA%s' % self.kind[:4])
        self.other, self.other_auth = _user('ppB%s' % self.kind[:4])
        self.owner = self.make_owner('Program Cup', self.organiser)
        self.ref = self.owner.slug
        self.base = '/%s/%s/studio/' % (self.kind, self.ref)
        self.overlays_base = '/%s/%s/overlays/' % (self.kind, self.ref)

    # -- helpers

    def start(self):
        res = self.client.post('%ssessions/' % self.base, data={'name': 'Walk'},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['session']

    def session(self, session_id):
        res = self.client.get('%ssessions/%d/' % (self.base, session_id), **self.auth)
        return res.json()['data']['session']

    def element(self, session_id, kind, active=True, payload=None):
        body = {'active': active}
        if payload is not None:
            body['payload'] = payload
        res = self.client.post('%ssessions/%d/element/%s/' % (self.base, session_id, kind),
                               data=body, content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['session']

    def slot(self, session_id, role, **body):
        res = self.client.post('%ssessions/%d/slot/%s/' % (self.base, session_id, role),
                               data=body, content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def upload(self, name='Bug.html', base=None, auth=None):
        res = self.client.post(base or self.overlays_base, data={
            'file': SimpleUploadedFile(name, b'<html><head></head><body>x</body></html>',
                                       content_type='text/html')},
            **(self.auth if auth is None else auth))
        self.assertEqual(res.status_code, 201, res.content[:300])
        return res.json()['data']['overlay']

    def on_air(self, overlay_id, on=True, auth=None, base=None, body=None):
        return self.client.post(
            '%s%d/on-air/' % (base or self.overlays_base, overlay_id),
            data={'on': on} if body is None else body, content_type='application/json',
            **(self.auth if auth is None else auth))

    def key(self):
        data = self.client.get('%slinks/' % self.base, **self.auth).json()['data']
        return data['program_url'].rsplit('/', 1)[1]

    def feed(self, token=None):
        res = self.client.get('/studio/%s/feed/' % (token or self.key()))
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def stack(self, token=None):
        return [e['kind'] if e['type'] == 'element' else e['id']
                for e in self.feed(token)['program']]

    # -- graphics

    def test_one_press_puts_a_graphic_on_program(self):
        s = self.start()
        self.assertEqual(self.stack(), [])
        self.element(s['id'], self.high)
        self.assertEqual(self.feed()['program'], [{'type': 'element', 'kind': self.high}])

    def test_order_is_by_what_it_is_not_by_when(self):
        s = self.start()
        self.element(s['id'], self.high)
        self.element(s['id'], self.low)
        self.assertEqual(self.stack(), [self.low, self.high])

    def test_within_a_group_the_newest_is_on_top(self):
        s = self.start()
        self.element(s['id'], self.same_b)
        self.element(s['id'], self.same_a)
        self.assertEqual(self.stack(), [self.same_b, self.same_a])
        # Correcting a field does not lift a graphic; taking it off and on does.
        self.element(s['id'], self.same_b, payload={'title': 'again'})
        self.assertEqual(self.stack(), [self.same_b, self.same_a])
        self.element(s['id'], self.same_b, active=False)
        self.assertEqual(self.stack(), [self.same_a])
        self.element(s['id'], self.same_b)
        self.assertEqual(self.stack(), [self.same_a, self.same_b])

    def test_a_graphic_showing_in_a_layer_is_not_drawn_twice(self):
        s = self.start()
        self.element(s['id'], self.high)
        self.slot(s['id'], 'bug', item_kind=self.high, active=True)
        self.assertEqual(self.feed()['program'],
                         [{'type': 'element', 'kind': self.high, 'slot': 'bug'}])
        # The layer taken down: the graphic is still on air, so Program still draws it.
        self.slot(s['id'], 'bug', active=False)
        self.assertEqual(self.feed()['program'], [{'type': 'element', 'kind': self.high}])

    def test_layers_are_underneath_in_layer_order(self):
        s = self.start()
        self.element(s['id'], self.high)
        self.element(s['id'], self.low)
        self.slot(s['id'], 'bug', item_kind=self.high, active=True)
        got = self.feed()['program']
        self.assertEqual([(e['kind'], e.get('slot')) for e in got],
                         [(self.high, 'bug'), (self.low, None)])

    def test_a_graphic_taken_off_leaves_the_list(self):
        s = self.start()
        self.element(s['id'], self.high)
        self.element(s['id'], self.high, active=False)
        self.assertEqual(self.stack(), [])

    # -- uploads

    def test_a_fresh_upload_is_not_on_program(self):
        overlay = self.upload()
        self.assertFalse(overlay['on_program'])
        self.assertTrue(overlay['on_air'])
        self.start()
        self.assertEqual(self.stack(), [])

    def test_on_and_off(self):
        overlay = self.upload()
        res = self.on_air(overlay['id'])
        self.assertEqual(res.status_code, 200, res.content[:300])
        got = res.json()['data']['overlay']
        self.assertTrue(got['on_program'])
        self.assertTrue(got['on_air'])
        self.start()
        entry = self.feed()['program']
        self.assertEqual(entry, [{'type': 'overlay', 'id': overlay['id'], 'url': overlay['url']}])
        off = self.on_air(overlay['id'], on=False).json()['data']['overlay']
        self.assertFalse(off['on_program'])
        self.assertFalse(off['on_air'])
        self.assertEqual(self.stack(), [])
        row = TournamentOverlay.objects.get(pk=overlay['id'])
        self.assertTrue(row.animation['hidden'])
        self.assertIsNone(row.on_program_at)

    def test_uploads_are_above_graphics_newest_on_top(self):
        s = self.start()
        first, second = self.upload('a.html'), self.upload('b.html')
        self.on_air(second['id'])
        self.on_air(first['id'])
        self.element(s['id'], 'transition')
        self.assertEqual(self.stack(), ['transition', second['id'], first['id']])

    def test_pressing_on_again_keeps_its_place(self):
        first, second = self.upload('a.html'), self.upload('b.html')
        self.on_air(first['id'])
        self.on_air(second['id'])
        self.on_air(first['id'])
        self.assertEqual(self.stack(), [first['id'], second['id']])

    def test_the_old_hide_and_show_still_work(self):
        overlay = self.upload()
        self.on_air(overlay['id'])
        url = '%s%d/animation/' % (self.overlays_base, overlay['id'])
        for action, expected in (('hide', []), ('show', [overlay['id']]),
                                 ('hide', []), ('play', [overlay['id']])):
            res = self.client.post(url, data={'action': action},
                                   content_type='application/json', **self.auth)
            self.assertEqual(res.status_code, 200, res.content[:300])
            self.assertEqual(self.stack(), expected, action)

    def test_an_upload_in_a_layer_is_not_drawn_twice(self):
        s = self.start()
        overlay = self.upload()
        self.on_air(overlay['id'])
        self.slot(s['id'], 'full', overlay_id=overlay['id'], active=True)
        self.assertEqual(self.feed()['program'],
                         [{'type': 'overlay', 'id': overlay['id'], 'url': overlay['url'],
                           'slot': 'full'}])

    def test_uploads_need_no_broadcast(self):
        overlay = self.upload()
        key = self.key()
        waiting = self.feed(key)
        self.assertTrue(waiting['waiting'])
        self.assertEqual(waiting['program'], [])
        self.on_air(overlay['id'])
        after = self.feed(key)
        self.assertTrue(after['waiting'])
        self.assertEqual(after['program'],
                         [{'type': 'overlay', 'id': overlay['id'], 'url': overlay['url']}])
        self.assertNotEqual(after['version'], waiting['version'])
        self.on_air(overlay['id'], on=False)
        self.assertNotEqual(self.feed(key)['version'], after['version'])

    def test_a_retired_link_carries_nothing(self):
        s = self.start()
        overlay = self.upload()
        self.on_air(overlay['id'])
        self.client.post('%ssessions/%d/' % (self.base, s['id']), data={'end': True},
                         content_type='application/json', **self.auth)
        self.assertEqual(self.feed(s['token'])['program'], [])

    def test_the_version_moves_on_each_change(self):
        s = self.start()
        key = self.key()
        seen = [self.feed(key)['version']]
        overlay = self.upload()
        for step in (lambda: self.on_air(overlay['id']),
                     lambda: self.element(s['id'], self.high),
                     lambda: self.slot(s['id'], 'bug', item_kind=self.high, active=True),
                     lambda: self.element(s['id'], self.high, active=False),
                     lambda: self.on_air(overlay['id'], on=False)):
            step()
            seen.append(self.feed(key)['version'])
        for before, after in zip(seen, seen[1:]):
            self.assertNotEqual(before, after, seen)

    def test_another_owners_overlay_never_appears(self):
        theirs = self.make_owner('Their Cup', self.other)
        base = '/%s/%s/overlays/' % (self.kind, theirs.slug)
        overlay = self.upload('theirs.html', base=base, auth=self.other_auth)
        self.assertEqual(self.on_air(overlay['id'], base=base, auth=self.other_auth).status_code, 200)
        self.start()
        self.assertEqual(self.stack(), [])

    # -- who may press

    def test_who_may_put_an_overlay_on_air(self):
        overlay = self.upload()
        for auth in (self.other_auth, {}):
            res = self.on_air(overlay['id'], auth=auth)
            self.assertEqual(res.status_code, 403, res.content[:300])
            self.assertIn('code', res.json())
        self.assertFalse(TournamentOverlay.objects.get(pk=overlay['id']).on_program)

    def test_an_overlay_of_another_owner_is_not_found(self):
        mine_too = self.make_owner('Second Cup', self.organiser)
        base = '/%s/%s/overlays/' % (self.kind, mine_too.slug)
        overlay = self.upload('elsewhere.html', base=base)
        res = self.on_air(overlay['id'])
        self.assertEqual(res.status_code, 404, res.content[:300])
        self.assertEqual(res.json()['code'], 'NOT_FOUND')
        self.assertFalse(TournamentOverlay.objects.get(pk=overlay['id']).on_program)

    def test_on_must_be_said(self):
        overlay = self.upload()
        for body in ({}, {'on': 'maybe'}):
            res = self.on_air(overlay['id'], body=body)
            self.assertEqual(res.status_code, 400, res.content[:300])
            self.assertIn('code', res.json())

    # -- the console

    def test_on_air_now_for_the_console(self):
        overlay = self.upload('Sponsor loop.html')
        self.on_air(overlay['id'])
        links = self.client.get('%slinks/' % self.base, **self.auth).json()['data']
        self.assertEqual(links['on_air_now'], [
            {'type': 'overlay', 'id': overlay['id'], 'name': overlay['name'], 'where': ''}])
        s = self.start()
        self.element(s['id'], self.high)
        self.element(s['id'], self.low)
        self.slot(s['id'], 'bug', item_kind=self.high, active=True)
        labels = dict(BroadcastElement.kinds_for(self.kind))
        expected = [
            {'type': 'element', 'kind': self.high, 'name': labels[self.high],
             'where': dict(BroadcastSlot.ROLES)['bug']},
            {'type': 'element', 'kind': self.low, 'name': labels[self.low], 'where': ''},
            {'type': 'overlay', 'id': overlay['id'], 'name': overlay['name'], 'where': ''},
        ]
        self.assertEqual(self.session(s['id'])['on_air_now'], expected)
        links = self.client.get('%slinks/' % self.base, **self.auth).json()['data']
        self.assertEqual(links['on_air_now'], expected)

    def test_an_ended_broadcast_lists_uploads_only(self):
        s = self.start()
        overlay = self.upload()
        self.on_air(overlay['id'])
        self.slot(s['id'], 'bug', item_kind=self.high, active=True)
        self.element(s['id'], self.high)
        self.client.post('%ssessions/%d/' % (self.base, s['id']), data={'end': True},
                         content_type='application/json', **self.auth)
        self.assertEqual([e['type'] for e in self.session(s['id'])['on_air_now']], ['overlay'])

    def test_the_stack_is_not_a_query_per_overlay(self):
        self.start()
        key = self.key()

        def queries(n):
            for i in range(n):
                self.on_air(self.upload('o%d-%d.html' % (n, i))['id'])
            with CaptureQueriesContext(connection) as seen:
                self.feed(key)
            return len([q for q in seen.captured_queries
                        if 'vent_tournament_tournamentoverlay' in q['sql']])

        one = queries(1)
        self.assertEqual(queries(5), one)


@override_settings(FRONTEND_URL='https://v-ent.co')
class TournamentProgramTests(_Program, TestCase):
    kind = 'tournament'
    low, high = 'standings', 'scorebar'
    same_a, same_b = 'lower_third', 'name_tag'

    def make_owner(self, title, user):
        game, _ = Games.objects.get_or_create(game_title='Program FC')
        return Tournament.objects.create(
            tournament_title=title, tournament_game=game, tournament_creator=user,
            start_date_and_time=timezone.now(), end_date_and_time=timezone.now(),
            is_draft=False)


@override_settings(FRONTEND_URL='https://v-ent.co')
class EventProgramTests(_Program, TestCase):
    kind = 'event'
    low, high = 'programme', 'corner_bug'
    same_a, same_b = 'lower_third', 'name_tag'

    def make_owner(self, title, user):
        now = timezone.now()
        return Event.objects.create(
            name=title, creator=user, event_type='physical',
            desc='x', entry_fee=Decimal('0'),
            reg_start_date=now, reg_end_date=now,
            event_date=now.date(), start_time=now.time(), end_time=now.time(),
            start_date=now - timedelta(hours=1), end_date=now + timedelta(hours=8),
            venue_name='Landmark Centre')
