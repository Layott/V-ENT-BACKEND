"""Stations the organiser sets up (build list B6, inbox 608-3: "a match can use two or one").

What would hurt on the day, in order:
* a station nobody defined appears on a match, so a moderator walks to a desk that is not there;
* renaming a station strands the matches on its old name, or breaks the link on a moderator's phone;
* the board shows the wrong match as "now", or a stranger changes the stations.
"""
import itertools
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import BracketMatch, TournamentStaff, TournamentStation
from .tests import client_for, make_tournament, make_user
from .tests_p4b_stations import match

_N = itertools.count(4870000)


def person():
    return make_user(next(_N))


class StationsTests(TestCase):
    def setUp(self):
        self.org = person()
        self.t = make_tournament(self.org)
        self.ref = self.t.slug or self.t.tournament_id
        self.base = '/tournament/%s/stations/' % self.ref
        self.helper = person()
        TournamentStaff.objects.create(tournament=self.t, user=self.helper, permissions=['report'])
        self.a, self.b, self.c, self.d = person(), person(), person(), person()

    def add(self, name, who=None, **extra):
        return client_for(who or self.org).post(self.base, {'name': name, **extra}, format='json')

    def test_the_organiser_adds_a_station_with_one_or_two_consoles(self):
        res = self.add('Station 1', consoles=2, streamed=True, moderators=[self.helper.username])
        self.assertEqual(res.status_code, 200, res.content)
        row = res.json()['data']['station']
        self.assertEqual((row['name'], row['slug'], row['consoles'], row['streamed']),
                         ('Station 1', 'station-1', 2, True))
        self.assertEqual(row['moderators'], [{'username': self.helper.username}])
        self.assertEqual(self.add('Station 3', consoles=3).status_code, 400)

    def test_two_stations_cannot_share_a_name(self):
        self.add('Station 1')
        res = self.add('station 1')
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'NAME_TAKEN')

    def test_a_moderator_must_be_staff(self):
        res = self.add('Station 1', moderators=[self.a.username])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'MODERATOR_NOT_STAFF')

    def test_nobody_but_the_structure_right_changes_stations(self):
        self.assertEqual(self.add('Station 1', who=self.helper).status_code, 403)
        self.assertEqual(self.add('Station 1', who=self.a).status_code, 403)
        self.assertIn(APIClient().post(self.base, {'name': 'x'}, format='json').status_code, (401, 403))
        self.assertFalse(TournamentStation.objects.exists())
        # Reading is public: a player at the venue can see the stations.
        self.assertEqual(APIClient().get(self.base).status_code, 200)

    def test_once_stations_exist_a_match_can_only_be_placed_on_one_of_them(self):
        m = match(self.t, self.a, self.b)
        url = '/tournament/match/%d/place/' % m.id
        self.assertEqual(client_for(self.org).post(url, {'station': 'PC 9'}, format='json').status_code, 200)
        self.add('Station 1')
        res = client_for(self.org).post(url, {'station': 'PC 9'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'UNKNOWN_STATION')
        self.assertEqual(client_for(self.org).post(url, {'station': 'Station 1'}, format='json').status_code, 200)
        self.assertEqual(client_for(self.org).post(url, {'station': ''}, format='json').status_code, 200)

    def test_a_rename_takes_its_matches_and_the_old_link_still_opens(self):
        self.add('Station 1')
        m = match(self.t, self.a, self.b)
        m.station = 'Station 1'
        m.save(update_fields=['station'])
        res = client_for(self.org).post(self.base + 'station-1/', {'name': 'Stage left'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        m.refresh_from_db()
        self.assertEqual(m.station, 'Stage left')
        moved = APIClient().get(self.base + 'station-1/board/').json()
        self.assertEqual(moved['status'], 'moved')
        self.assertEqual(moved['data']['slug'], 'stage-left')

    def test_the_board_shows_the_match_being_played_then_what_is_next(self):
        self.add('Station 1')
        now = timezone.now()
        playing = match(self.t, self.a, self.b, now, number=1)
        waiting_tbd = match(self.t, self.c, None, now + timedelta(hours=1), number=2)
        waiting = match(self.t, self.c, self.d, now + timedelta(hours=2), number=3)
        done = match(self.t, self.a, self.c, now - timedelta(hours=1), number=4)
        for m, state in ((playing, 'in_progress'), (waiting_tbd, 'scheduled'), (waiting, 'scheduled'),
                         (done, 'completed')):
            m.station, m.status = 'Station 1', state
            if state == 'completed':
                m.completed_at = now
            m.save()
        elsewhere = match(self.t, self.b, self.d, now, number=5)
        elsewhere.status = 'in_progress'
        elsewhere.save()
        body = APIClient().get(self.base + 'station-1/board/').json()['data']
        self.assertEqual([r['match_id'] for r in body['now']], [playing.id])
        self.assertEqual([r['match_id'] for r in body['next']], [waiting.id, waiting_tbd.id])
        self.assertEqual([r['match_id'] for r in body['results']], [done.id])
        self.assertFalse(body['may_record'])
        staff_view = client_for(self.helper).get(self.base + 'station-1/board/').json()['data']
        self.assertTrue(staff_view['may_record'])

    def test_a_station_with_an_open_match_cannot_be_removed(self):
        self.add('Station 1')
        m = match(self.t, self.a, self.b)
        m.station = 'Station 1'
        m.save(update_fields=['station'])
        res = client_for(self.org).post(self.base + 'station-1/delete/', {}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['data']['open_matches'], 1)
        m.status = 'completed'
        m.save(update_fields=['status'])
        self.assertEqual(client_for(self.org).post(self.base + 'station-1/delete/', {}, format='json').status_code, 200)
        self.assertFalse(TournamentStation.objects.exists())

    def test_another_tournament_cannot_reach_these_stations(self):
        self.add('Station 1')
        other_org = person()
        other = make_tournament(other_org)
        res = client_for(other_org).post(self.base + 'station-1/', {'name': 'mine now'}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(TournamentStation.objects.get().name, 'Station 1')
        self.assertEqual(client_for(other_org).get('/tournament/%s/stations/station-1/board/' % (
            other.slug or other.tournament_id)).status_code, 404)
