"""Designed overlays: Starting soon and the transition (inbox 390).

CEO, 30 September 2026: generic overlays for the production studio, editable
(text, colours, the organiser's logo, what shows where), animated and still,
and the transition in any colour. The drawing is in the browser; the server
holds the kinds, the settings (`payload.design`) and the replay counter
(`payload.play`), and hands them to every browser source in the one feed.
"""
from decimal import Decimal
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_event.models import Event

from . import production_kit
from .models import BroadcastElement, StudioAsset
from .tests_studio import StudioTests, a_user

DESIGN = {
    'line1': 'MATCHDAY IS', 'line2': 'LOADING', 'note': '', 'countdown_to': '2026-10-01T17:00:00Z',
    'bg_from': '#0A2A6B', 'bg_to': '#1E6BFF', 'text_colour': '#FFFFFF', 'grid': False,
    'layout': 'center', 'logo': '17', 'font': 'pixel', 'animated': True,
}


class DesignedKinds(TestCase):
    def test_both_kinds_on_tournament_and_event_studios(self):
        for owner in ('tournament', 'event'):
            kinds = [k for k, _ in BroadcastElement.kinds_for(owner)]
            with self.subTest(owner=owner):
                self.assertIn('starting_soon', kinds)
                self.assertIn('transition', kinds)
        self.assertLessEqual(max(len(k) for k, _ in BroadcastElement.KINDS), 20)

    def test_every_designed_kind_is_on_both_studios(self):
        """Inbox 394 and 396: the whole GENERAL OVERLAYS set and the asset library, and a design carried into
        the next broadcast must be one either kind of broadcast can show."""
        self.assertEqual(len(BroadcastElement.DESIGNED_KINDS), 16)
        for owner in ('tournament', 'event'):
            kinds = [k for k, _ in BroadcastElement.kinds_for(owner)]
            for kind in BroadcastElement.DESIGNED_KINDS:
                with self.subTest(owner=owner, kind=kind):
                    self.assertIn(kind, kinds)


class TournamentDesigned(TestCase):
    """On a tournament broadcast, with the studio tests' own set-up and calls."""
    setUp = StudioTests.setUp
    start = StudioTests.start
    element = StudioTests.element

    def test_design_is_saved_whole_and_reaches_the_feed(self):
        s = self.start().json()['data']['session']
        self.assertIn('starting_soon', s['urls'])
        res = self.element(s['id'], 'starting_soon', {'active': True, 'payload': {'design': DESIGN}})
        self.assertEqual(res.status_code, 200, res.content[:300])
        feed = self.client.get('/studio/%s/feed/' % s['token']).json()['data']
        el = feed['elements']['starting_soon']
        self.assertTrue(el['active'])
        self.assertEqual(el['payload']['design'], DESIGN)

    def test_replaying_a_transition_moves_the_version(self):
        s = self.start().json()['data']['session']
        self.element(s['id'], 'transition', {'active': True, 'payload': {'design': {'colour_a': '#FFD602'}}})
        before = self.client.get('/studio/%s/feed/' % s['token']).json()['data']['version']
        self.element(s['id'], 'transition', {'payload': {'play': 1}})
        after = self.client.get('/studio/%s/feed/' % s['token']).json()['data']
        self.assertNotEqual(before, after['version'])
        # The design is kept when only the replay counter is sent.
        self.assertEqual(after['elements']['transition']['payload']['design'], {'colour_a': '#FFD602'})
        self.assertEqual(after['elements']['transition']['payload']['play'], 1)

    def test_a_stranger_cannot_change_a_design(self):
        s = self.start().json()['data']['session']
        res = self.client.post(
            '/tournament/%s/studio/sessions/%s/element/starting_soon/' % (self.ref, s['id']),
            data={'payload': {'design': DESIGN}}, content_type='application/json', **self.other_auth)
        self.assertEqual(res.status_code, 403)


class EventDesigned(TestCase):
    def test_an_event_broadcast_gets_both(self):
        organiser, auth = a_user('dovA')
        now = timezone.now()
        event = Event.objects.create(
            name='Lagos Anime Con', creator=organiser, event_type='physical', desc='x',
            entry_fee=Decimal('0'), reg_start_date=now, reg_end_date=now,
            event_date=now.date(), start_time=now.time(), end_time=now.time(),
            start_date=now - timedelta(hours=1), end_date=now + timedelta(hours=8),
            venue_name='Landmark Centre')
        ref = event.slug or event.event_id
        s = self.client.post('/event/%s/studio/sessions/' % ref, data={'name': 'Day 1'},
                             content_type='application/json', **auth).json()['data']['session']
        self.assertIn('starting_soon', s['urls'])
        self.assertIn('transition', s['urls'])
        res = self.client.post('/event/%s/studio/sessions/%s/element/transition/' % (ref, s['id']),
                               data={'payload': {'design': {'bands': '7'}}},
                               content_type='application/json', **auth)
        self.assertEqual(res.status_code, 200, res.content[:300])


class GraphicLooks(TestCase):
    """The looks of a V-ENT graphic are judged, carried and cleared as an
    uploaded overlay's are (inbox 725 to 728)."""
    setUp = StudioTests.setUp
    start = StudioTests.start
    element = StudioTests.element

    LOOKS = {'pieces': {'#line2': {'colour': 'kit:colour_4', 'size': 120, 'parts': [
        {'at': {'by': 'words', 'from': -1, 'to': -1}, 'colour': '#FFD400'}]}},
             'added': [{'id': 'a900001', 'kind': 'words', 'box': [10, 10, 300, 80], 'words': 'Hi'}]}

    def owner(self):
        return self.tournament

    def kit(self, value='#00FF00'):
        kit = production_kit.empty()
        kit['colours'].append({'key': 'colour_4', 'name': 'Gold', 'value': value})
        production_kit.save(self.owner(), kit)
        return kit

    def graphic(self, s):
        res = self.element(s['id'], 'starting_soon', {})
        return res.json()['data']['session']['elements']['starting_soon']

    def save(self, s, design, version=None):
        body = {'payload': {'design': design}}
        if version:
            body['version'] = version
        return self.element(s['id'], 'starting_soon', body)

    def test_looks_are_judged_numbered_and_come_back(self):
        self.kit()
        s = self.start().json()['data']['session']
        first = self.graphic(s)['design_version']
        self.assertEqual(self.save(s, {'looks': self.LOOKS}).json()['code'], 'VERSION_REQUIRED')
        res = self.save(s, {'bg_to': 'kit:colour_4', 'looks': self.LOOKS}, first)
        self.assertEqual(res.status_code, 200, res.content[:400])
        stored = res.json()['data']['session']['elements']['starting_soon']['payload']['design']
        self.assertEqual(stored['looks']['added'][0]['id'], 'a1')
        self.assertNotIn('added_n', stored['looks'])
        stale = self.save(s, {'looks': {}}, first)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()['data']['detail']['design'], stored)
        feed = self.client.get('/studio/%s/feed/' % s['token']).json()['data']
        self.assertEqual(feed['session']['kit']['colour_4'], '#00FF00')

    def test_what_looks_refuses_is_refused_here(self):
        s = self.start().json()['data']['session']
        first = self.graphic(s)['design_version']
        for design, code in (
                ({'looks': {'pieces': {'#line2': {'size': 9000}}}}, 'LOOKS_BAD_SIZE'),
                ({'looks': {'pieces': {'#line2': {'colour': 'red'}}}}, 'LOOKS_BAD_COLOUR'),
                ({'looks': {'nonsense': 1}}, 'LOOKS_UNKNOWN_KEY'),
                ({'bg_to': 'kit:colour_9', 'looks': {'kit': {'primary': '#112233'}}},
                 'LOOKS_UNKNOWN_KIT_KEY')):
            res = self.save(s, design, first)
            self.assertEqual(res.json().get('code'), code, res.content[:300])

    def test_a_kit_entry_that_goes_leaves_the_graphic_too(self):
        kit = self.kit()
        s = self.start().json()['data']['session']
        self.save(s, {'bg_to': 'kit:colour_4', 'looks': self.LOOKS}, self.graphic(s)['design_version'])
        kit['colours'].pop()
        production_kit.save(self.owner(), kit)
        design = self.graphic(s)['payload']['design']
        self.assertNotIn('bg_to', design)
        self.assertNotIn('colour', design['looks']['pieces']['#line2'])
        self.assertEqual(design['looks']['pieces']['#line2']['size'], 120)

    def test_only_looks_somebody_judged_are_left_out_of_the_size(self):
        s = self.start().json()['data']['session']
        res = self.element(s['id'], 'ticker', {'payload': {'design': {'looks': {'junk': 'a' * 200000}}}})
        self.assertEqual(res.status_code, 400, res.content[:200])

    def test_a_design_that_is_not_settings_is_refused_and_one_stored_so_can_be_saved(self):
        s = self.start().json()['data']['session']
        self.save(s, {'line1': 'Hi'}, self.graphic(s)['design_version'])
        res = self.save(s, 'gone')
        self.assertEqual((res.status_code, res.json()['code']), (400, 'BAD_DESIGN'))
        row = BroadcastElement.objects.get(session_id=s['id'], kind='starting_soon')
        row.payload = dict(row.payload, design='gone')
        row.save()
        self.assertEqual(self.save(s, {'line1': 'Back'}).status_code, 200)

    def test_nothing_sent_as_the_design_is_refused(self):
        s = self.start().json()['data']['session']
        self.save(s, {'line1': 'Back'})
        res = self.save(s, None)
        self.assertEqual((res.status_code, res.json()['code']), (400, 'BAD_DESIGN'))
        self.assertEqual(BroadcastElement.objects.get(session_id=s['id'], kind='starting_soon').payload['design']['line1'], 'Back')

    def test_a_picture_setting_that_only_looks_like_a_number_harms_nothing(self):
        """L5 review 2: a small raised 2 passes isdigit and int() refuses it."""
        from .graphic_looks import pictures
        self.assertEqual(pictures({'left_logo': '\u00b2', 'right_logo': '7'}), [('right_logo', 7)])

    def test_words_that_start_like_a_kit_name_are_words(self):
        s = self.start().json()['data']['session']
        self.assertEqual(self.save(s, {'line1': 'kit: what to bring'}).status_code, 200)

    def test_a_picture_in_the_settings_is_named_and_cleared(self):
        s = self.start().json()['data']['session']
        self.graphic(s)
        field = 'event' if type(self.owner()).__name__ == 'Event' else 'tournament'
        asset = StudioAsset.objects.create(name='Crest', kind='image', **{field: self.owner()})
        self.save(s, {'logo': str(asset.pk), 'line1': 'Hi'})
        used = production_kit.uses(self.owner())[asset.pk]
        self.assertEqual([(p['graphic'], p['kind'], p['place']) for p in used], [('starting_soon', 'setting', 'logo')])
        production_kit.forget_asset(self.owner(), asset.pk)
        self.assertEqual(self.graphic(s)['payload']['design'], {'line1': 'Hi'})

    def test_the_next_broadcast_keeps_the_looks_and_never_reuses_an_id(self):
        self.kit()
        s = self.start().json()['data']['session']
        self.save(s, {'looks': self.LOOKS}, self.graphic(s)['design_version'])
        s = self.start().json()['data']['session']
        now = self.graphic(s)
        self.assertEqual(now['payload']['design']['looks']['added'][0]['id'], 'a1')
        self.save(s, {}, now['design_version'])
        res = self.save(s, {'looks': self.LOOKS}, self.graphic(s)['design_version'])
        got = res.json()['data']['session']['elements']['starting_soon']['payload']['design']
        self.assertEqual(got['looks']['added'][0]['id'], 'a2')
