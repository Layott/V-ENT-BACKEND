"""An organiser's own words in a design's box, and times a person can read
(inbox 719).

A caster's name and job are in no tournament field, and a start time reached a
design as `2026-12-24T18:30:00Z`.
"""
import datetime as dt
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import UserSetting
from vent_event.models import EventSession

from . import design_binding, overlay_vocabulary, place_clock, views_overlays
from .models import RunSheet, RunSheetDay, RunSheetItem, TournamentOverlay
from .tests_design_binding_b9 import DesignBindingTests
from .tests_event_wiring import EventWiringTests
from .tests_overlays import version_of

WORDS = {'selector': '#mvp > span', 'kind': 'text', 'field': 'own.words'}


def words(text, selector='#mvp > span'):
    return dict(WORDS, selector=selector, words=text)


class OwnWordsVocabularyTests(DesignBindingTests):
    def test_it_is_a_wiring_name_only(self):
        self.assertIsNotNone(overlay_vocabulary.wiring_entry('own.words'))
        self.assertIsNotNone(overlay_vocabulary.wiring_entry('own.words', overlay_vocabulary.EVENT))
        for kind in ('tournament', 'event'):
            self.assertNotIn('own.words', overlay_vocabulary.names(kind))
            self.assertNotIn('own.words', overlay_vocabulary.accepted(kind))
            self.assertNotIn('own.words', views_overlays.DESIGNER_PROMPTS[kind]['design'])
        data = self.listing()
        self.assertEqual((data['own_words']['key'], data['own_words']['max']), ('own.words', 200))
        self.assertNotIn('own.words', [f['key'] for f in data['fields']])

    def test_words_are_saved_read_back_and_served_as_characters(self):
        self._as(self.organiser)
        res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [words('<b>Ada</b> & Co')]},
                               format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['bindings'][0]['words'], '<b>Ada</b> & Co')
        self.assertEqual(self.listing()['bindings'][0]['words'], '<b>Ada</b> & Co')
        page = APIClient().get('/overlay/%s/' % self.overlay.token).content.decode()
        self.assertNotIn('<b>Ada', page)
        self.assertIn('&lt;b&gt;Ada', page)

    def test_too_long_and_not_text_are_refused_with_a_code(self):
        self._as(self.organiser)
        for binding, code in ((words('x' * 201), 'WORDS_TOO_LONG'), (words(5), 'BAD_WORDS'),
                              (dict(words('a'), kind='src'), 'OWN_WORDS_NEED_TEXT'),
                              (dict(words('a'), kind='show'), 'OWN_WORDS_NEED_TEXT')):
            res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [binding]}, format='json')
            self.assertEqual(res.status_code, 400, (code, res.content[:200]))
            self.assertEqual(res.json()['code'], code)
        res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [words('x' * 200)]},
                               format='json')
        self.assertEqual(res.status_code, 200)

    def test_another_binding_has_no_words(self):
        out = design_binding.clean_bindings('<body><p id="a"></p></body>', [
            {'selector': '#a', 'kind': 'text', 'field': 'match.home.name', 'words': 'x'}])
        self.assertNotIn('words', out[0])


class EventOwnWordsTests(EventWiringTests):
    def test_an_event_keeps_them_too(self):
        res = self.save([words('Caster: Ada', '#eventName')])
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.elements()['bindings'][0]['words'], 'Caster: Ada')
        self.assertEqual(self.elements()['own_words']['key'], 'own.words')


class StartTimeTests(DesignBindingTests):
    #: 18:30 UTC on 24 December is 19:30 in Lagos.
    WHEN = dt.datetime(2026, 12, 24, 18, 30, tzinfo=dt.timezone.utc)

    def block(self):
        cache.clear()
        type(self.tournament).objects.filter(pk=self.tournament.pk).update(
            start_date_and_time=self.WHEN)
        res = APIClient().get('/tournament/%s/overlay-feed/' % self._key())
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['tournament']

    def test_the_default_clock_is_lagos_and_the_raw_stays(self):
        block = self.block()
        self.assertEqual((block['starts_time'], block['starts_date']), ('19:30', 'Thu 24 Dec'))
        self.assertTrue(block['starts_at'].startswith('2026-12-24T18:30'))

    def test_the_organisers_zone(self):
        UserSetting.objects.create(user=self.organiser, data={'timezone': 'Asia/Tokyo'})
        block = self.block()
        self.assertEqual((block['starts_time'], block['starts_date']), ('03:30', 'Fri 25 Dec'))

    def test_the_run_sheet_zone_is_the_places_clock(self):
        UserSetting.objects.create(user=self.organiser, data={'timezone': 'Asia/Tokyo'})
        RunSheet.objects.create(tournament=self.tournament, time_zone='Africa/Nairobi')
        self.assertEqual(self.block()['starts_time'], '21:30')

    def test_a_bad_zone_and_no_start_do_not_break_the_feed(self):
        UserSetting.objects.create(user=self.organiser, data={'timezone': 'Nowhere/Else'})
        self.assertEqual(self.block()['starts_time'], '19:30')
        self.assertEqual(place_clock.parts(None, ZoneInfo('Africa/Lagos')), ('', ''))

    def test_the_vocabulary_offers_the_readable_ones_and_accepts_the_raw(self):
        offered = [f['key'] for f in self.listing()['fields']]
        self.assertIn('tournament.starts_time', offered)
        self.assertIn('tournament.starts_date', offered)
        self.assertNotIn('tournament.starts_at', offered)
        self.assertIsNotNone(overlay_vocabulary.wiring_entry('tournament.starts_at'))
        self.assertIn('tournament.starts_at', overlay_vocabulary.accepted('tournament'))
        prompt = views_overlays.DESIGNER_PROMPTS['tournament']['design']
        self.assertIn('tournament.starts_time', prompt)
        self.assertIn('raw instant', prompt)
        self.assertNotIn('  tournament.starts_at  ', prompt)


class EventStartTimeTests(EventWiringTests):
    def test_the_event_and_its_programme_read_as_times(self):
        type(self.event).objects.filter(pk=self.event.pk).update(
            start_date=dt.datetime(2026, 12, 24, 18, 30, tzinfo=dt.timezone.utc))
        EventSession.objects.filter(event=self.event, title='Opening panel').update(
            starts_at=dt.datetime(2026, 12, 24, 18, 30, tzinfo=dt.timezone.utc),
            ends_at=dt.datetime(2026, 12, 24, 19, 45, tzinfo=dt.timezone.utc))
        data = self.feed()
        self.assertEqual((data['event']['starts_time'], data['event']['starts_date']),
                         ('19:30', 'Thu 24 Dec'))
        row = next(r for r in data['programme'] if r['title'] == 'Opening panel')
        self.assertEqual((row['starts_time'], row['starts_date'], row['ends_time']),
                         ('19:30', 'Thu 24 Dec', '20:45'))

    def test_a_run_sheet_programme_keeps_the_venue_clock(self):
        EventSession.objects.filter(event=self.event).delete()
        sheet = RunSheet.objects.create(event=self.event, visibility=RunSheet.PUBLIC,
                                        time_zone='Africa/Lagos')
        today = timezone.now().astimezone(ZoneInfo('Africa/Lagos')).date()
        day = RunSheetDay.objects.create(sheet=sheet, label='Day 1', date=today)
        RunSheetItem.objects.create(day=day, activity='Doors', starts_at=dt.time(18, 30),
                                    ends_at=dt.time(19, 0), position=0)
        row = self.feed()['programme'][0]
        self.assertEqual((row['starts_at'], row['starts_time'], row['ends_time']),
                         ('18:30', '18:30', '19:00'))
        self.assertEqual(row['starts_date'], '%s %d %s' % (today.strftime('%a'), today.day,
                                                           today.strftime('%b')))

    def test_the_programme_offers_the_readable_row_fields(self):
        data = self.elements()
        self.assertEqual(data['row_fields']['programme'],
                         ['title', 'room', 'starts_time', 'starts_date', 'ends_time', 'speaker'])
        keys = [f['key'] for f in data['fields']]
        self.assertIn('event.starts_time', keys)
        self.assertNotIn('event.starts_at', keys)
        res = self.save([{'selector': '#eventName', 'kind': 'text', 'field': 'event.starts_at'},
                         {'selector': 'body:nth-of-type(1) > ul:nth-of-type(1)', 'kind': 'repeat',
                          'field': 'programme',
                          'row_fields': [{'selector': '.title', 'kind': 'text', 'field': 'starts_at'}]}])
        self.assertEqual(res.status_code, 200, res.content[:300])


# The base classes' own cases run in their own modules; only the new ones here.
del DesignBindingTests, EventWiringTests
