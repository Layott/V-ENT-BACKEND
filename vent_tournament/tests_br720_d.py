"""Brackets 720, runner D (match day). Each test asserts the RIGHT behaviour, so
it fails while the suspected fault exists. Not part of the normal suite's intent
until the faults are fixed."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from . import stations
from .models import BracketMatch, TournamentDispute, TournamentStation
from .tests import client_for, make_tournament, make_user
from .tests_p4b_stations import match


class MatchDayTests(TestCase):
    def setUp(self):
        self.org = make_user(7200000)
        self.a, self.b = make_user(7200001), make_user(7200002)
        self.t = make_tournament(self.org, status='ongoing')
        self.m = match(self.t, self.a, self.b)
        self.url = '/tournament/match/%d/' % self.m.id

    def post(self, who, path, body):
        return client_for(who).post(self.url + path, body, format='json')

    def complete(self):
        self.assertEqual(self.post(self.a, 'report-score/', {'score_p1': 2, 'score_p2': 1}).status_code, 200)
        self.assertEqual(self.post(self.b, 'confirm-score/', {'agree': True}).status_code, 200)

    def test_k35_the_organiser_reads_what_the_player_wrote(self):
        self.post(self.a, 'report-score/', {'score_p1': 2, 'score_p2': 1})
        res = self.post(self.b, 'confirm-score/', {'agree': False, 'dispute_description': 'BR-D it was 1-2'})
        self.assertEqual(res.status_code, 200, res.content)
        body = client_for(self.org).get(self.url)
        self.assertEqual(body.status_code, 200, body.content)
        self.assertIn('BR-D it was 1-2', body.content.decode())

    def test_k36_the_organiser_can_close_a_dispute_on_a_completed_match(self):
        self.complete()
        res = self.post(self.b, 'raise-dispute/', {'description': 'BR-D wrong score'})
        self.assertEqual(res.status_code, 201, res.content)
        # The only tool the room offers on a completed match is "take the result off".
        res = client_for(self.org).post('/tournament/%s/matches/%d/reopen/' % (self.t.slug, self.m.id),
                                        {'preview': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)

    def test_k38_a_reported_match_stays_on_the_station_board(self):
        station = TournamentStation.objects.create(tournament=self.t, name='BR-D PC', slug='br-d-pc')
        BracketMatch.objects.filter(pk=self.m.pk).update(station=station.name)
        self.post(self.a, 'report-score/', {'score_p1': 2, 'score_p2': 1})
        board = stations.board(self.t, station, private=True)
        ids = [r['match_id'] for k in ('now', 'next', 'results') for r in board[k]]
        self.assertIn(self.m.id, ids, 'reported match gone')

    def test_k38b_a_disputed_match_stays_on_the_station_board(self):
        station = TournamentStation.objects.create(tournament=self.t, name='BR-D PC', slug='br-d-pc')
        BracketMatch.objects.filter(pk=self.m.pk).update(station=station.name, status='disputed')
        board = stations.board(self.t, station, private=True)
        ids = [r['match_id'] for k in ('now', 'next', 'results') for r in board[k]]
        self.assertIn(self.m.id, ids, 'disputed match gone')

    def test_k39_the_match_room_is_told_that_players_do_not_report(self):
        self.t.score_confirmation_mode = 'organizer_only'
        self.t.save(update_fields=['score_confirmation_mode'])
        res = self.post(self.a, 'report-score/', {'score_p1': 2, 'score_p2': 1})
        self.assertEqual(res.json()['code'], 'ORGANIZER_ONLY_MODE')
        data = client_for(self.a).get(self.url).json()['data']
        self.assertTrue('organizer_only' in str(data), 'match detail says nothing about who records')

    def test_k40_a_late_check_in_does_not_forfeit_the_other_side(self):
        BracketMatch.objects.filter(pk=self.m.pk).update(
            check_in_deadline=timezone.now() - timedelta(minutes=10))
        res = self.post(self.a, 'check-in/', {})
        client_for(self.a).get(self.url)
        self.m.refresh_from_db()
        self.assertEqual((self.m.status, self.m.score_p1, self.m.score_p2), ('scheduled', 0, 0),
                         'check-in answered %s, then the other side was forfeited' % res.status_code)
