"""A moderator with the results desk ('report') runs the day: scores, times, order.

CEO, 10 December 2026: "the mods should be able to decide the arrangements of
matches and decide when each should happen, while also inputting scores."
Pins that a helper holding `report` alone may enter a score, set a match's
time, and set its station and wave (the arrangement the venue screens read
back), and that a stranger may do none of it.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, Users, UserWallet

from .models import BracketMatch, Tournament, TournamentRegistration, TournamentStaff


def a_user(name):
    user = Users.objects.create(
        username=name, email='%s@vent.test' % name,
        login_session_token=('m-%s' % name)[:16], is_active=True)
    user.login_session_created_at = timezone.now()
    user.login_session_2fa_at = timezone.now()
    user.save()
    UserWallet.objects.create(user_wallet_id=('mw%s' % name)[:10], user=user,
                              wallet_balance=0)
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class ModsOrderTests(TestCase):
    def setUp(self):
        self.organiser, _ = a_user('mo_org')
        self.mod, self.mod_auth = a_user('mo_mod')
        self.stranger, self.stranger_auth = a_user('mo_other')
        game = Games.objects.create(game_title='EA FC MO')
        now = timezone.now()
        self.t = Tournament.objects.create(
            tournament_title='Mods Cup', tournament_game=game,
            tournament_creator=self.organiser,
            start_date_and_time=now + timedelta(days=1),
            end_date_and_time=now + timedelta(days=2),
            bracket_type='single_elimination', is_draft=False,
            tournament_access='individual', team_size=1)
        p1, _ = a_user('mo_p1')
        p2, _ = a_user('mo_p2')
        self.r1 = TournamentRegistration.objects.create(
            tournament=self.t, user=p1, status='confirmed')
        self.r2 = TournamentRegistration.objects.create(
            tournament=self.t, user=p2, status='confirmed')
        self.match = BracketMatch.objects.create(
            tournament=self.t, round_number=1, match_number=1,
            participant_1=self.r1, participant_2=self.r2)
        TournamentStaff.objects.create(tournament=self.t, user=self.mod,
                                       permissions=['report'])

    def post(self, path, body, auth):
        return self.client.post(path, data=body, content_type='application/json', **auth)

    def when(self):
        return (timezone.now() + timedelta(hours=20)).isoformat()

    def test_a_results_helper_sets_the_time(self):
        res = self.post('/tournament/match/%d/time/' % self.match.pk,
                        {'scheduled_at': self.when()}, self.mod_auth)
        self.assertEqual(res.status_code, 200, res.content)
        self.match.refresh_from_db()
        self.assertIsNotNone(self.match.scheduled_at)

    def test_a_results_helper_sets_station_and_wave(self):
        res = self.post('/tournament/match/%d/place/' % self.match.pk,
                        {'station': 'PC 3', 'wave': 'Wave 2'}, self.mod_auth)
        self.assertEqual(res.status_code, 200, res.content)
        self.match.refresh_from_db()
        self.assertEqual((self.match.station, self.match.wave), ('PC 3', 'Wave 2'))

    def test_a_results_helper_enters_the_score(self):
        res = self.post('/tournament/update-bracket/%s/' % (self.t.slug or self.t.tournament_id),
                        {'match_id': self.match.pk, 'score_p1': 2, 'score_p2': 0,
                         'winner_registration_id': self.r1.pk}, self.mod_auth)
        self.assertEqual(res.status_code, 200, res.content)

    def test_a_stranger_may_do_none_of_it(self):
        ref = self.t.slug or self.t.tournament_id
        for path, body in (
                ('/tournament/match/%d/time/' % self.match.pk, {'scheduled_at': self.when()}),
                ('/tournament/match/%d/place/' % self.match.pk, {'station': 'PC 1'}),
                ('/tournament/update-bracket/%s/' % ref,
                 {'match_id': self.match.pk, 'score_p1': 1, 'score_p2': 0,
                  'winner_registration_id': self.r1.pk})):
            res = self.post(path, body, self.stranger_auth)
            # The match doors answer a stranger as they answer a missing match
            # (R88); the tournament door refuses them.
            expected = 404 if '/match/' in path else 403
            self.assertEqual(res.status_code, expected, (path, res.content))
