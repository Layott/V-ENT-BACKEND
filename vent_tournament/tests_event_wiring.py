"""An event's design connects to data exactly as a tournament's does (PE-715).

The event console mounted the upload panel but the wiring endpoints existed for
tournaments only, so an event organiser's design could not be connected and
nothing said why. What would hurt:
* a field offered to an event that its feed never sends;
* a tournament field (a match, a station) offered to an event;
* a stranger rewiring or suggesting on somebody else's design;
* "On now" saved and then frozen because the feed's version never moved.
"""
import json
from decimal import Decimal

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from vent_event.models import Event, EventSession, Sponsor

from . import overlay_vocabulary
from .models import StudioAsset, TournamentOverlay
from .tests_overlays import a_user, version_of

PAGE = """<!doctype html><html><body>
<h1 id="eventName">EVENT NAME</h1>
<p id="nowOn">ON NOW</p>
<p id="nextOn">NEXT UP</p>
<p id="nextRoom">NEXT ROOM</p>
<ul class="rows">
  <li class="row"><span class="title">TITLE</span><span class="room">ROOM</span></li>
  <li class="row"><span class="title">TITLE</span><span class="room">ROOM</span></li>
</ul>
</body></html>"""


class EventWiringTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.organiser = a_user('ew_org')
        self.stranger = a_user('ew_stranger')
        now = timezone.now()
        self.event = self._event('Wiring Con')
        EventSession.objects.create(
            event=self.event, title='Opening panel', stage='Main hall',
            starts_at=now - timezone.timedelta(minutes=5),
            ends_at=now + timezone.timedelta(hours=1))
        EventSession.objects.create(
            event=self.event, title='Cosplay judging', stage='Studio 2',
            starts_at=now + timezone.timedelta(hours=2),
            ends_at=now + timezone.timedelta(hours=3))
        Sponsor.objects.create(
            event=self.event, name='Vermillion Encore',
            logo=SimpleUploadedFile('logo.png', b'a logo', content_type='image/png'))
        StudioAsset.objects.create(
            event=self.event, kind='image', name='Poster', slot='hero',
            file=SimpleUploadedFile('poster.png', b'a picture', content_type='image/png'))
        self._as(self.organiser)
        res = self.client.post(
            '/event/%s/overlays/' % self.event.slug,
            {'file': SimpleUploadedFile('wall.html', PAGE.encode(), content_type='text/html')},
            format='multipart')
        self.assertEqual(res.status_code, 201, res.content[:300])
        self.overlay = TournamentOverlay.objects.get(event=self.event)
        self.base = '/event/%s/overlays/%d/' % (self.event.slug, self.overlay.id)

    def _event(self, name):
        now = timezone.now()
        return Event.objects.create(
            name=name, creator=self.organiser, event_type='physical', desc='x',
            entry_fee=Decimal('0'), reg_start_date=now, reg_end_date=now,
            event_date=now.date(), start_time=now.time(), end_time=now.time())

    def _as(self, user):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer %s' % user.login_session_token)

    def elements(self):
        self._as(self.organiser)
        res = self.client.get(self.base + 'elements/')
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def save(self, bindings):
        self._as(self.organiser)
        return self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': bindings}, format='json')

    def feed(self):
        res = APIClient().get('/event/%s/overlay-feed/' % self.event.slug)
        self.assertEqual(res.status_code, 200)
        return res.json()['data']

    # -- reading and saving --------------------------------------------------

    def test_the_file_is_read_and_offered_event_fields_only(self):
        data = self.elements()
        self.assertIn('#eventName', [e['selector'] for e in data['elements']])
        keys = [f['key'] for f in data['fields']]
        for key in ('event.name', 'event.venue', 'event.now_on', 'event.next_on',
                    'event.attending', 'programme', 'sponsors', 'assets'):
            self.assertIn(key, keys)
        for key in keys:
            self.assertFalse(key.startswith(('match.', 'next.', 'knockout.', 'team.', 'clock.',
                                             'tournament.', 'standings')), key)
        self.assertEqual(data['row_fields']['programme'],
                         ['title', 'room', 'starts_time', 'starts_date', 'ends_time', 'speaker'])
        self.assertEqual(data['row_field_labels']['programme']['title'], 'Title')
        self.assertEqual(data['bindings'], [])
        self.assertIn('hidden', data['animation'])

    def test_a_wiring_is_saved_read_back_and_served_with_the_page(self):
        res = self.save([
            {'selector': '#eventName', 'kind': 'text', 'field': 'event.name'},
            {'selector': '#nowOn', 'kind': 'text', 'field': 'event.now_on'},
            {'selector': 'body:nth-of-type(1) > ul:nth-of-type(1)', 'kind': 'repeat',
             'field': 'programme',
             'row_fields': [{'selector': '.title', 'kind': 'text', 'field': 'title'}]},
        ])
        self.assertEqual(res.status_code, 200, res.content[:300])
        saved = self.elements()['bindings']
        self.assertEqual([b['field'] for b in saved], ['event.name', 'event.now_on', 'programme'])
        self.assertEqual(saved[2]['row_fields'][0]['field'], 'title')
        page = APIClient().get('/overlay/%s/' % self.overlay.token)
        self.assertContains(page, 'data-bindings=')
        self.assertContains(page, 'event.now_on')

    def test_a_tournament_field_is_not_an_event_field(self):
        res = self.save([{'selector': '#eventName', 'kind': 'text', 'field': 'match.home.name'}])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'UNKNOWN_FIELD')
        res = self.save([{'selector': '#eventName', 'kind': 'repeat', 'field': 'standings'}])
        self.assertEqual(res.json()['code'], 'UNKNOWN_FIELD')
        self.assertIsNone(TournamentOverlay.objects.get(pk=self.overlay.pk).bindings or None)

    def test_the_answer_does_not_talk_about_a_tournament(self):
        res = self.save([])
        self.assertNotIn('tournament', res.json()['message'].lower())

    def test_suggestions_are_event_fields(self):
        self._as(self.organiser)
        # What the drawn page reports, which carries the id and classes.
        drawn = [{'selector': '#%s' % i, 'kind': 'text', 'id': i, 'classes': [], 'sample': text}
                 for i, text in (('eventName', 'EVENT NAME'), ('nowOn', 'ON NOW'),
                                 ('nextOn', 'NEXT UP'), ('nextRoom', 'NEXT ROOM'))]
        res = self.client.post(self.base + 'suggest/', {'elements': drawn}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        got = {s['selector']: s['field'] for s in res.json()['data']['suggestions']}
        self.assertEqual(got.get('#eventName'), 'event.name')
        self.assertEqual(got.get('#nowOn'), 'event.now_on')
        self.assertEqual(got.get('#nextOn'), 'event.next_on')
        self.assertEqual(got.get('#nextRoom'), 'event.next_room')
        offered = {f['key'] for f in self.elements()['fields']}
        self.assertTrue(set(got.values()) <= offered)
        res = self.client.post(self.base + 'suggest/', {'elements': 'no'}, format='json')
        self.assertEqual(res.json()['code'], 'VALIDATION_ERROR')

    # -- who may -------------------------------------------------------------

    def test_a_stranger_and_a_signed_out_caller_are_refused(self):
        before = self.overlay.bindings
        for who in (self.stranger, None):
            client = APIClient()
            if who:
                client.credentials(HTTP_AUTHORIZATION='Bearer %s' % who.login_session_token)
            calls = [
                client.get(self.base + 'elements/'),
                client.post(self.base + 'bindings/', {'version': version_of(client, self.base),
                'bindings': []}, format='json'),
                client.post(self.base + 'suggest/', {'elements': []}, format='json'),
                client.post(self.base + 'animation/', {'action': 'hide'}, format='json'),
            ]
            for res in calls:
                self.assertEqual(res.status_code, 403, res.content[:200])
                self.assertEqual(res.json()['code'], 'NOT_ORGANIZER')
        fresh = TournamentOverlay.objects.get(pk=self.overlay.pk)
        self.assertEqual(fresh.bindings, before)
        self.assertFalse(fresh.animation)

    def test_another_events_overlay_is_not_reachable_through_this_one(self):
        other = self._event('Other Con')
        self._as(self.organiser)
        res = self.client.get('/event/%s/overlays/%d/elements/' % (other.slug, self.overlay.id))
        self.assertEqual(res.status_code, 404)

    # -- the vocabulary against the feed -------------------------------------

    def test_every_field_and_row_field_offered_is_in_a_real_event_feed(self):
        feed = self.feed()
        data = self.elements()

        def at(node, path):
            for part in path.split('.'):
                self.assertIn(part, node, path)
                node = node[part]
            return node

        for f in data['fields']:
            value = at(feed, f['key'])
            if f['kind'] == 'list':
                self.assertTrue(value, '%s is empty, so its rows prove nothing' % f['key'])
                for row_field in data['row_fields'][f['key']]:
                    self.assertIn(row_field, value[0], '%s.%s' % (f['key'], row_field))
        for name in overlay_vocabulary.names(overlay_vocabulary.EVENT):
            if '<' not in name:
                at(feed, name)
        self.assertIn('hero', feed['asset'])

    # -- an open source keeps itself current ----------------------------------

    def test_the_feed_version_moves_when_what_is_wired_changes(self):
        before = self.feed()['version']
        EventSession.objects.filter(event=self.event, title='Opening panel').update(
            title='Keynote')
        after = self.feed()['version']
        self.assertNotEqual(before, after)
        Event.objects.filter(pk=self.event.pk).update(name='Renamed Con')
        self.assertNotEqual(after, self.feed()['version'])
        self.assertEqual(self.feed()['version'], self.feed()['version'])
