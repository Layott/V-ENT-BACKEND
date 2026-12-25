"""One score path (build list B7).

Before: the scorebar showed the score the operator typed, the result desk kept the
match's score, and on a show day the two disagreed on air. Now the broadcast is
told what is on air (a station or a match) and its feed carries that match's own
names, pictures, score and penalties; the moderator moves the score on the match.

What would hurt, in order:
* the bar showing a score the match does not have;
* the bar staying on a finished match while the station has moved on;
* somebody outside the tournament changing a score or what is on air.
"""
import itertools

from django.core.cache import cache
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient

from .models import BracketMatch, TournamentStaff, TournamentStation
from .tests import client_for, make_tournament, make_user
from .tests_p4b_stations import match

_N = itertools.count(4890000)


def person():
    return make_user(next(_N))


class OneScorePathTests(TestCase):
    def setUp(self):
        self.org = person()
        self.t = make_tournament(self.org)
        self.ref = self.t.slug or self.t.tournament_id
        self.helper = person()
        TournamentStaff.objects.create(tournament=self.t, user=self.helper, permissions=['report'])
        self.a, self.b, self.c, self.d = person(), person(), person(), person()
        self.first = match(self.t, self.a, self.b, number=1)
        self.second = match(self.t, self.c, self.d, number=2)
        TournamentStation.objects.create(tournament=self.t, name='Station 1', slug='station-1', position=1)
        for m in (self.first, self.second):
            m.station = 'Station 1'
            m.save(update_fields=['station'])
        res = client_for(self.org).post('/tournament/%s/studio/sessions/' % self.ref,
                                        {'name': 'Day 1'}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.session = res.json()['data']['session']
        self.on_air_url = '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref, self.session['id'])

    def feed(self):
        return APIClient().get('/studio/%s/feed/' % self.session['token']).json()['data']

    def live(self, m, who, **body):
        return client_for(who).post('/tournament/match/%d/live/' % m.id, body, format='json')

    def test_the_bar_reads_the_match_on_the_station_on_air(self):
        self.assertEqual(client_for(self.org).post(self.on_air_url, {'station': 'station-1'},
                                                   format='json').status_code, 200)
        before = self.feed()
        on_air = before['on_air']['match']
        self.assertEqual(on_air['match_id'], self.first.id)
        self.assertEqual((on_air['home']['score'], on_air['away']['score']), (0, 0))
        self.assertTrue(on_air['home']['name'])

        self.assertEqual(self.live(self.first, self.helper, score_p1=1, score_p2=0).status_code, 200)
        after = self.feed()
        self.assertEqual((after['on_air']['match']['home']['score'], after['on_air']['match']['away']['score']), (1, 0))
        self.assertNotEqual(before['version'], after['version'])
        self.first.refresh_from_db()
        self.assertEqual((self.first.status, self.first.score_p1, self.first.score_p2), ('in_progress', 1, 0))

    def test_penalties_travel_with_the_score(self):
        client_for(self.org).post(self.on_air_url, {'station': 'station-1'}, format='json')
        self.live(self.first, self.helper, score_p1=2, score_p2=2, penalties_p1=4, penalties_p2=3)
        m = self.feed()['on_air']['match']
        self.assertEqual((m['home']['penalties'], m['away']['penalties']), (4, 3))

    def test_a_station_on_air_moves_to_its_next_match_by_itself(self):
        client_for(self.org).post(self.on_air_url, {'station': 'station-1'}, format='json')
        self.live(self.first, self.helper, score_p1=3, score_p2=1)
        self.first.status = 'completed'
        self.first.save(update_fields=['status'])
        self.assertEqual(self.feed()['on_air']['match']['match_id'], self.second.id)

    def test_a_match_on_air_stays_put_and_clear_takes_it_off(self):
        client_for(self.org).post(self.on_air_url, {'match_id': self.second.id}, format='json')
        self.assertEqual(self.feed()['on_air']['match']['match_id'], self.second.id)
        client_for(self.org).post(self.on_air_url, {'clear': True}, format='json')
        self.assertIsNone(self.feed()['on_air']['match'])

    def test_nobody_outside_keeps_the_score_or_changes_what_is_on_air(self):
        stranger = person()
        # A match that is nothing to do with them reads as no match at all (R88).
        self.assertEqual(self.live(self.first, stranger, score_p1=9, score_p2=0).status_code, 404)
        self.assertEqual(self.live(self.first, self.a, score_p1=9, score_p2=0).status_code, 403)
        self.assertEqual(client_for(stranger).post(self.on_air_url, {'station': 'station-1'},
                                                   format='json').status_code, 403)
        self.first.refresh_from_db()
        self.assertEqual(self.first.score_p1, 0)

    def test_a_finished_match_or_one_side_missing_is_refused(self):
        self.first.status = 'completed'
        self.first.save(update_fields=['status'])
        self.assertEqual(self.live(self.first, self.helper, score_p1=1, score_p2=0).status_code, 409)
        waiting = match(self.t, self.a, None, number=3)
        res = self.live(waiting, self.helper, score_p1=1, score_p2=0)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'SIDES_NOT_KNOWN')

    def test_another_tournaments_match_cannot_go_on_air_here(self):
        other = make_tournament(person())
        theirs = BracketMatch.objects.create(tournament=other, round_number=1, match_number=1)
        res = client_for(self.org).post(self.on_air_url, {'match_id': theirs.id}, format='json')
        self.assertEqual(res.status_code, 404)
        res = client_for(self.org).post(self.on_air_url, {'station': 'nowhere'}, format='json')
        self.assertEqual(res.json()['code'], 'UNKNOWN_STATION')

    def test_the_operator_console_says_what_is_on_air(self):
        client_for(self.org).post(self.on_air_url, {'station': 'station-1'}, format='json')
        detail = client_for(self.org).get('/tournament/%s/studio/sessions/%s/' % (
            self.ref, self.session['id'])).json()['data']['session']
        self.assertEqual(detail['on_air_setting'], {'station': 'station-1', 'match_id': None})


class PublicFeedOnAirQueryTests(TestCase):
    """The public overlay feed is polled by every overlay on the page every few
    seconds, so its on-air block must not cost a query per station."""

    def setUp(self):
        cache.clear()
        self.org = person()
        self.t = make_tournament(self.org)
        for i in range(1, 9):
            TournamentStation.objects.create(tournament=self.t, name='Station %d' % i,
                                             slug='station-%d' % i, position=i)
        a, b = person(), person()
        # Only the last station has a match waiting: the worst case for a scan.
        m = match(self.t, a, b, number=1)
        m.station = 'Station 8'
        m.save(update_fields=['station'])
        self.request = RequestFactory().get('/')

    def test_eight_stations_cost_a_fixed_number_of_queries_and_are_reused(self):
        from . import on_air
        # 11 in all: 5 to find the match (session, stations, one scan of their open
        # matches, highest round, the one waiting behind) and 6 for the two sides'
        # names and pictures. Before the scan was folded it was 27: two queries per
        # station on top of the same 11.
        with self.assertNumQueries(11):
            found = on_air.for_tournament(self.t, self.request)
        self.assertEqual(found['station'], 'Station 8')
        self.assertIsNotNone(found['match'])
        with self.assertNumQueries(0):  # the second poll inside two seconds
            again = on_air.for_tournament(self.t, self.request)
        self.assertEqual(again, found)
