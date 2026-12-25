"""The half-time score reported later (inbox 653).

Layo, 10 December 2026, asked whether per half meant the timer or the score:
"Both". So a half-time score can be reported as well as the full-time one, each
confirmed by the opponent or on its own after the auto-confirm time. It is a
report with a period on the same MatchScore the full-time report uses, and it
never ends a match, moves nobody on and counts in no table.
"""
from datetime import timedelta

from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games
from . import options as tournament_options, results, stage_engine
from .models import BracketEdit, BracketMatch, MatchScore, TournamentDispute
from .tests import client_for
from .tests_stage_engine import add_stage, draw, field, play


class Base(TestCase):
    def build(self, *, on=True, game='EA FC 26 Probe', legs=1, minutes=0, n=4):
        t, creator, regs = field(n)
        t.options = tournament_options.clean(
            {'half_time_scores': on, 'auto_confirm_minutes': minutes})
        t.tournament_game = Games.objects.get_or_create(game_title=game)[0]
        t.save(update_fields=['options', 'tournament_game'])
        stage = add_stage(t, 0, 'single_elimination')
        draw(stage, creator)
        m = stage.matches.filter(round_number=1, participant_2__isnull=False).order_by('match_number').first()
        if legs > 1:
            BracketMatch.objects.filter(pk=m.pk).update(legs=legs)
            m.refresh_from_db()
        self.t, self.creator, self.stage, self.m = t, creator, stage, m
        self.a, self.b = m.participant_1.user, m.participant_2.user
        return m

    def report(self, user, s1, s2, **extra):
        body = dict({'score_p1': s1, 'score_p2': s2}, **extra)
        return client_for(user).post('/tournament/match/%s/report-score/' % self.m.pk, body, format='json')

    def half(self, user, s1, s2, game=1):
        return self.report(user, s1, s2, period='half', game=game)

    def confirm(self, user, agree=True, **extra):
        body = dict({'agree': agree}, **extra)
        return client_for(user).post('/tournament/match/%s/confirm-score/' % self.m.pk, body, format='json')

    def record(self, **body):
        body.setdefault('match_id', self.m.pk)
        return client_for(self.creator).post('/tournament/update-bracket/%s/' % self.t.tournament_id,
                                             body, format='json')

    def set_half(self, user, rows):
        return client_for(user).post('/tournament/match/%s/half-time/' % self.m.pk,
                                     {'half_time': rows}, format='json')

    def detail(self, user):
        return client_for(user).get('/tournament/match/%s/' % self.m.pk).json()['data']

    def now(self):
        self.m.refresh_from_db()
        return self.m

    def aged(self, minutes):
        MatchScore.objects.filter(match=self.m).update(submitted_at=timezone.now() - timedelta(minutes=minutes))


class ReportAndConfirmTests(Base):
    def test_a_half_report_ends_nothing(self):
        self.build()
        res = self.half(self.a, 1, 0)
        self.assertEqual(res.status_code, 200, res.content[:300])
        m = self.now()
        self.assertEqual((m.status, m.winner_id, m.score_p1, m.score_p2), ('scheduled', None, 0, 0))
        self.assertIsNone(m.half_time)
        row = MatchScore.objects.get(match=m)
        self.assertEqual((row.period, row.game, row.confirmed), ('half', 1, False))

    def test_the_opponent_confirms_it_and_nothing_moves_on(self):
        self.build()
        self.half(self.a, 1, 0)
        self.assertEqual(self.confirm(self.a, period='half').status_code, 403)
        res = self.confirm(self.b, period='half')
        self.assertEqual(res.status_code, 200, res.content[:300])
        m = self.now()
        self.assertEqual(m.half_time, [{'game': 1, 'p1': 1, 'p2': 0}])
        self.assertEqual((m.status, m.winner_id, m.score_p1, m.score_p2), ('in_progress', None, 0, 0))
        nxt = BracketMatch.objects.get(pk=m.winner_to_match_id)
        self.assertIsNone(nxt.participant_1_id)
        self.assertEqual(self.detail(self.a)['half_time'], [{'game': 1, 'p1': 1, 'p2': 0}])

    def test_it_counts_in_no_table(self):
        t, creator, regs = field(4, 'round_robin')
        t.options = tournament_options.clean({'half_time_scores': True})
        t.tournament_game = Games.objects.get_or_create(game_title='EA FC 26 Probe')[0]
        t.save(update_fields=['options', 'tournament_game'])
        stage = add_stage(t, 0, 'round_robin')
        draw(stage, creator)
        m = stage.matches.order_by('round_number', 'match_number').first()
        self.t, self.m = t, m
        self.half(m.participant_1.user, 3, 0)
        self.confirm(m.participant_2.user, period='half')
        stage.refresh_from_db()
        self.assertEqual({r['played'] for r in stage_engine.standings(stage)}, {0})

    def test_full_time_still_reports_beside_it(self):
        self.build()
        self.half(self.a, 1, 0)
        self.confirm(self.b, period='half')
        self.assertEqual(self.report(self.b, 2, 1).status_code, 200)
        self.assertEqual(self.confirm(self.a).status_code, 200)
        m = self.now()
        self.assertEqual((m.status, m.score_p1, m.score_p2), ('completed', 2, 1))
        self.assertEqual(m.half_time, [{'game': 1, 'p1': 1, 'p2': 0}])

    def test_a_pending_half_survives_a_full_report(self):
        self.build()
        self.half(self.a, 1, 0)
        self.report(self.a, 2, 1)
        self.assertEqual(MatchScore.objects.filter(match=self.m, period='half',
                                                   superseded_by__isnull=True).count(), 1)
        self.assertEqual(self.confirm(self.b, period='half').status_code, 200)
        self.assertEqual(self.confirm(self.b).status_code, 200)

    def test_off_by_default_and_only_football(self):
        for kwargs in ({'on': False}, {'game': 'Free Fire Probe'}):
            with self.subTest(**kwargs):
                self.build(**kwargs)
                res = self.half(self.a, 1, 0)
                self.assertEqual((res.status_code, res.json()['code']), (409, 'HALF_TIME_OFF'))
                self.assertIs(self.detail(self.a)['half_time_on'], False)
        self.build()
        self.assertIs(self.detail(self.a)['half_time_on'], True)
        self.assertFalse(tournament_options.clean({})['half_time_scores'])

    def test_a_stranger_and_a_signed_out_caller(self):
        self.build()
        stranger = field(1)[1]
        self.assertIn(self.half(stranger, 1, 0).status_code, (403, 404))
        from rest_framework.test import APIClient
        res = APIClient().post('/tournament/match/%s/report-score/' % self.m.pk,
                               {'period': 'half', 'score_p1': 1, 'score_p2': 0}, format='json')
        self.assertEqual(res.status_code, 401)
        self.assertFalse(MatchScore.objects.filter(match=self.m).exists())

    def test_a_bad_game_number_or_period(self):
        self.build()
        self.assertEqual(self.half(self.a, 1, 0, game=2).json()['code'], 'GAME_OUT_OF_RANGE')
        self.assertEqual(self.report(self.a, 1, 0, period='third').json()['code'], 'VALIDATION_FAILED')

    def test_not_after_the_full_time_score(self):
        self.build()
        self.report(self.a, 2, 1)
        self.assertEqual(self.half(self.b, 1, 0).json()['code'], 'FULL_TIME_ALREADY_REPORTED')

    def test_an_agreed_half_is_not_replaced_by_a_second_report(self):
        self.build()
        self.half(self.a, 1, 0)
        self.confirm(self.b, period='half')
        self.assertEqual(self.half(self.b, 0, 0).json()['code'], 'HALF_TIME_ALREADY_SET')


class FullBelowHalfTests(Base):
    def test_every_door_refuses_a_full_time_below_half(self):
        self.build()
        self.half(self.a, 1, 1)
        self.confirm(self.b, period='half')
        res = self.report(self.a, 3, 0)
        self.assertEqual(res.json()['code'], 'BELOW_HALF_TIME', res.content[:300])
        res = self.record(score_p1=0, score_p2=2)
        self.assertEqual((res.status_code, res.json()['code']), (400, 'BELOW_HALF_TIME'))
        with self.assertRaises(results.ResultError):
            play(self.m, 2, 0)
        self.assertEqual(self.record(score_p1=2, score_p2=1).status_code, 200)

    def test_a_half_above_a_recorded_full_cannot_be_confirmed(self):
        self.build()
        self.half(self.a, 2, 0)
        self.assertEqual(self.record(score_p1=1, score_p2=0).status_code, 200)
        res = self.confirm(self.b, period='half')
        self.assertEqual(res.json()['code'], 'HALF_ABOVE_FULL_TIME', res.content[:300])

    def test_two_legs_hold_a_half_time_score_each(self):
        self.build(legs=2)
        for game, s1, s2 in ((1, 1, 0), (2, 0, 2)):
            self.half(self.a, s1, s2, game=game)
            self.assertEqual(self.confirm(self.b, period='half', game=game).status_code, 200)
        self.assertEqual(self.now().half_time,
                         [{'game': 1, 'p1': 1, 'p2': 0}, {'game': 2, 'p1': 0, 'p2': 2}])
        bad = [{'p1': 2, 'p2': 0}, {'p1': 0, 'p2': 1}]      # leg two below its half
        res = self.record(score_p1=2, score_p2=1, games=bad)
        self.assertEqual(res.json()['code'], 'BELOW_HALF_TIME', res.content[:300])
        res = self.record(score_p1=2, score_p2=2, games=[{'p1': 2, 'p2': 0}, {'p1': 0, 'p2': 2}],
                          winner_registration_id=self.m.participant_1_id, penalties_p1=4, penalties_p2=3)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_a_walkover_takes_no_half_time(self):
        self.build()
        self.half(self.a, 0, 3)
        self.confirm(self.b, period='half')
        with transaction.atomic():
            locked = BracketMatch.objects.select_for_update().get(pk=self.m.pk)
            results.apply(locked, results.Decision(locked.participant_1, 3, 0, None, None, []),
                          forfeit_reason='withdrawn')
        self.assertIsNone(self.now().half_time)


class AutoConfirmTests(Base):
    def test_a_half_report_confirms_on_its_own(self):
        self.build(minutes=10)
        self.half(self.a, 1, 0)
        self.aged(5)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)
        self.aged(11)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 1)
        m = self.now()
        self.assertEqual((m.status, m.half_time), ('in_progress', [{'game': 1, 'p1': 1, 'p2': 0}]))
        edit = BracketEdit.objects.get(tournament=self.t, kind='auto_confirm')
        self.assertEqual(edit.detail['period'], 'half')

    def test_the_full_time_one_confirms_on_its_own_too(self):
        self.build(minutes=10)
        self.half(self.a, 1, 0)
        self.confirm(self.b, period='half')
        self.report(self.a, 2, 0)
        self.aged(11)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 1)
        self.assertEqual(self.now().status, 'completed')

    def test_timer_off_confirms_nothing(self):
        self.build(minutes=0)
        self.half(self.a, 1, 0)
        self.aged(600)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)


class DisputeTests(Base):
    def rejected(self, minutes=10):
        self.build(minutes=minutes)
        self.half(self.a, 2, 0)
        res = self.confirm(self.b, agree=False, period='half', description='It was 1-0')
        self.assertEqual(res.status_code, 200, res.content[:300])
        return TournamentDispute.objects.get(match=self.m)

    def test_a_disputed_half_stops_nothing_else(self):
        d = self.rejected()
        self.assertEqual((d.period, self.now().status), ('half', 'scheduled'))
        self.aged(600)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)
        self.assertIsNone(self.now().half_time)
        self.assertEqual(self.half(self.a, 1, 0).json()['code'], 'HALF_TIME_DISPUTED')
        body = self.detail(self.b)
        self.assertIsNone(body['my_dispute'])
        self.assertEqual(body['disputes'][0]['period'], 'half')
        # the full-time score still goes through, and its own dispute can be raised
        self.assertEqual(self.report(self.a, 2, 1).status_code, 200)
        self.assertEqual(self.confirm(self.b).status_code, 200)
        self.assertEqual(self.now().status, 'completed')
        res = client_for(self.b).post('/tournament/match/%s/raise-dispute/' % self.m.pk,
                                      {'description': 'no'}, format='json')
        self.assertEqual(res.status_code, 201, res.content[:300])

    def rule(self, dispute, ruling):
        return client_for(self.creator).post(
            '/tournament/%s/matches/%s/disputes/%s/rule/' % (self.t.tournament_id, self.m.pk, dispute.pk),
            {'ruling': ruling}, format='json')

    def test_dismissed_the_report_stands(self):
        d = self.rejected()
        self.assertEqual(self.rule(d, 'dismissed').status_code, 200)
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 2, 'p2': 0}])

    def test_upheld_the_report_goes(self):
        d = self.rejected()
        self.assertEqual(self.rule(d, 'upheld').status_code, 200)
        self.assertIsNone(self.now().half_time)
        self.aged(600)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)
        self.assertEqual(self.half(self.a, 1, 0).status_code, 200)

    def test_a_match_nobody_played_takes_no_score_and_no_dispute(self):
        self.build()
        for status in ('walkover_p1', 'walkover_p2', 'cancelled', 'bye'):
            type(self.m).objects.filter(pk=self.m.pk).update(status=status)
            res = self.report(self.a, 2, 1)
            self.assertEqual((status, res.status_code, res.json()['code']), (status, 409, 'STATE_CONFLICT'))
            res = client_for(self.b).post('/tournament/match/%s/raise-dispute/' % self.m.pk,
                                          {'description': 'no'}, format='json')
            self.assertEqual((status, res.status_code, res.json()['code']), (status, 409, 'STATE_CONFLICT'))
            self.assertEqual(self.now().status, status)

    def test_twenty_a_minute_for_each_player_not_for_the_venue(self):
        from django.core.cache import cache
        self.build()
        cache.clear()
        with self.settings(AUTH_THROTTLE_ENABLED=True):
            codes = [self.report(self.a, 2, 1).status_code for _ in range(21)]
            self.assertEqual((codes[0], codes[19], codes[20]), (200, 200, 429))
            self.assertEqual(self.confirm(self.b).status_code, 200)
        cache.clear()

    def test_the_organiser_entering_it_settles_the_half_dispute(self):
        d = self.rejected()
        self.assertEqual(self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}]).status_code, 200)
        d.refresh_from_db()
        self.assertEqual(d.status, 'resolved')
        self.aged(600)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 1, 'p2': 0}])

    def test_a_reason_is_needed(self):
        self.build()
        self.half(self.a, 2, 0)
        res = self.confirm(self.b, agree=False, period='half')
        self.assertEqual(res.json()['code'], 'VALIDATION_FAILED')


class OrganiserTests(Base):
    def test_enters_corrects_and_clears(self):
        self.build()
        self.assertEqual(self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}]).status_code, 200)
        self.assertEqual(self.now().status, 'in_progress')
        self.set_half(self.creator, [{'game': 1, 'p1': 0, 'p2': 0}])
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 0, 'p2': 0}])
        self.assertEqual(self.set_half(self.creator, []).status_code, 200)
        self.assertIsNone(self.now().half_time)

    def test_beside_the_result(self):
        self.build()
        res = self.record(score_p1=2, score_p2=1, half_time=[{'game': 1, 'p1': 1, 'p2': 0}])
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 1, 'p2': 0}])
        # corrected together, and a bad pair changes neither
        res = self.record(score_p1=2, score_p2=1, replace=True, half_time=[{'game': 1, 'p1': 3, 'p2': 0}])
        self.assertEqual(res.json()['code'], 'BELOW_HALF_TIME')
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 1, 'p2': 0}])
        self.assertEqual(self.set_half(self.creator, [{'game': 1, 'p1': 3, 'p2': 0}]).json()['code'],
                         'HALF_ABOVE_FULL_TIME')

    def test_who_may(self):
        self.build()
        for user in (self.a, field(1)[1]):
            self.assertIn(self.set_half(user, [{'game': 1, 'p1': 1, 'p2': 0}]).status_code, (403, 404))
        from rest_framework.test import APIClient
        res = APIClient().post('/tournament/match/%s/half-time/' % self.m.pk, {'half_time': []}, format='json')
        self.assertEqual(res.status_code, 401)
        self.build(on=False)
        res = self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}])
        self.assertEqual(res.json()['code'], 'HALF_TIME_OFF')

    def test_taking_the_result_off_takes_the_half_with_it(self):
        self.build()
        self.record(score_p1=2, score_p2=1, half_time=[{'game': 1, 'p1': 1, 'p2': 0}])
        res = client_for(self.creator).post('/tournament/%s/matches/%s/reopen/'
                                            % (self.t.tournament_id, self.m.pk), {}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertIsNone(self.now().half_time)
        self.assertFalse(MatchScore.objects.filter(match=self.m).exists())

    def test_the_option_can_be_switched_on_while_playing(self):
        self.build(on=False)
        play(self.stage.matches.filter(round_number=1).order_by('match_number').last(), 1, 0)
        from .options import merge
        stored = merge(self.t, {'half_time_scores': True})
        self.assertTrue(stored['half_time_scores'])
        res = client_for(self.creator).put(
            '/tournament/edit-tournament/%s/' % self.t.tournament_id,
            {'options': {'half_time_scores': True}}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.half(self.a, 1, 0).status_code, 200)


class FeedTests(Base):
    def test_the_feed_and_the_vocabulary(self):
        self.build()
        self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}])
        data = client_for(self.creator).get('/tournament/%s/overlay-feed/?m=%s'
                                            % (self.t.tournament_id, self.m.pk)).json()['data']
        self.assertEqual((data['match']['home']['half_time'], data['match']['away']['half_time']), (1, 0))
        from . import overlay_vocabulary as vocabulary
        names = vocabulary.names('tournament')
        self.assertIn('match.home.half_time', names)
        self.assertIn('match.away.half_time', names)
        self.assertIn('match.home.half_time', vocabulary.accepted('tournament'))


# ---------------------------------------------------------------------------
# After the review of 25 December 2026 (tasks/wip/finish737/reports/H1-review.md)
# ---------------------------------------------------------------------------

from unittest import mock

from django.test import override_settings

from .models import TieFixture


class DisputeStopsNothingTests(Base):
    def rejected_half(self, s1=2, s2=0):
        self.half(self.a, s1, s2)
        self.confirm(self.b, agree=False, period='half', description='No')
        return TournamentDispute.objects.get(match=self.m, period='half')

    def test_only_full_time_disputes_gate(self):
        self.build()
        self.rejected_half()
        self.assertFalse(results.gating_disputes(self.t.disputes).exists())
        client_for(self.b).post('/tournament/match/%s/raise-dispute/' % self.m.pk,
                                {'description': 'x'}, format='json')
        self.assertEqual(results.gating_disputes(self.t.disputes).count(), 1)

    def test_an_agreed_full_time_settles_the_half_dispute_and_the_stage_is_free(self):
        self.build(minutes=10, n=4)
        d = self.rejected_half()
        self.report(self.a, 1, 0)
        self.assertEqual(self.confirm(self.b).status_code, 200)
        d.refresh_from_db()
        self.assertEqual(d.status, 'resolved')
        # 2-0 cannot stand beside 1-0, so the report went.
        self.assertTrue(MatchScore.objects.get(match=self.m, period='half').rejected)
        self.assertFalse(self.stage.tournament.disputes.filter(status='open').exists())

    def test_a_report_that_can_stand_is_kept_but_never_confirms_on_its_own(self):
        self.build(minutes=10)
        d = self.rejected_half(1, 0)
        self.assertEqual(self.record(score_p1=2, score_p2=0).status_code, 200)
        d.refresh_from_db()
        self.assertEqual(d.status, 'resolved')
        self.assertFalse(MatchScore.objects.get(match=self.m, period='half').rejected)
        self.aged(600)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)
        self.assertIsNone(self.now().half_time)


class DisputedFullTimeTests(Base):
    def disputed(self):
        self.build()
        self.report(self.a, 1, 0)
        self.confirm(self.b, agree=False, description='No')
        self.assertEqual(self.now().status, 'disputed')
        return TournamentDispute.objects.get(match=self.m, period='full')

    def rule(self, d, ruling):
        return client_for(self.creator).post(
            '/tournament/%s/matches/%s/disputes/%s/rule/' % (self.t.tournament_id, self.m.pk, d.pk),
            {'ruling': ruling}, format='json')

    def test_half_time_cannot_exceed_the_disputed_report(self):
        self.disputed()
        res = self.set_half(self.creator, [{'game': 1, 'p1': 2, 'p2': 0}])
        self.assertEqual(res.json().get('code'), 'HALF_ABOVE_FULL_TIME', res.content[:300])

    def test_dismissing_never_wipes_a_score_below_half_time(self):
        d = self.disputed()
        BracketMatch.objects.filter(pk=self.m.pk).update(half_time=[{'game': 1, 'p1': 2, 'p2': 0}])
        res = self.rule(d, 'dismissed')
        self.assertEqual((res.status_code, res.json()['code']), (409, 'BELOW_HALF_TIME'), res.content[:300])
        d.refresh_from_db()
        m = self.now()
        self.assertEqual((d.status, m.status, m.score_p1), ('open', 'disputed', 1))
        self.assertTrue(MatchScore.objects.filter(match=m).exists())

    def test_a_dispute_with_nothing_reported_takes_a_half_time(self):
        self.build()
        client_for(self.b).post('/tournament/match/%s/raise-dispute/' % self.m.pk,
                                {'description': 'x'}, format='json')
        self.assertEqual(self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}]).status_code, 200)


class ClearingSticksTests(Base):
    def test_clearing_throws_out_pending_reports_and_disputes(self):
        self.build(minutes=10)
        self.half(self.a, 1, 0)
        self.assertEqual(self.set_half(self.creator, []).status_code, 200)
        self.aged(600)
        self.assertEqual(stage_engine.sweep_auto_confirms(self.t), 0)
        self.assertIsNone(self.now().half_time)
        self.assertEqual(self.confirm(self.b, period='half').status_code, 409)

    def test_a_list_without_a_game_drops_that_games_report(self):
        self.build(legs=2, minutes=10)
        self.half(self.a, 1, 0, game=2)
        self.confirm(self.b, agree=False, period='half', game=2, description='No')
        self.set_half(self.creator, [{'game': 1, 'p1': 0, 'p2': 0}])
        self.assertFalse(results.pending_half_reports(self.m).exists())
        self.assertFalse(self.t.disputes.filter(status='open').exists())


class RunningScoreAndTieTests(Base):
    def test_the_running_score_cannot_drop_below_half_time(self):
        self.build()
        self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}])
        live = lambda a, b: client_for(self.creator).post(
            '/tournament/match/%s/live/' % self.m.pk, {'score_p1': a, 'score_p2': b}, format='json')
        res = live(0, 0)
        self.assertEqual(res.json().get('code'), 'BELOW_HALF_TIME', res.content[:300])
        self.assertEqual(live(1, 0).status_code, 200)

    def test_a_team_tie_takes_no_half_time(self):
        self.build()
        TieFixture.objects.create(tie=self.m, slot=1)
        self.assertEqual(self.half(self.a, 1, 0).json().get('code'), 'HALF_TIME_OFF')
        self.assertIs(self.detail(self.a)['half_time_on'], False)


class RulingTests(Base):
    def test_a_report_can_be_kept_after_the_setting_is_off(self):
        self.build()
        self.half(self.a, 2, 0)
        report = results.pending_half_reports(self.m).get()
        self.t.options = tournament_options.clean({'half_time_scores': False})
        self.t.save(update_fields=['options'])
        match = BracketMatch.objects.get(pk=self.m.pk)
        with self.assertRaises(results.ResultError):
            results.confirm_half(match, report, confirmed_by=self.b)
        results.confirm_half(match, report, confirmed_by=self.creator, ruling=True)
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 2, 'p2': 0}])

    def test_check_in_comes_before_a_half_time_score(self):
        from . import next_actions
        self.build()
        self.half(self.a, 1, 0)
        BracketMatch.objects.filter(pk=self.m.pk).update(
            status='scheduled', check_in_deadline=timezone.now() + timedelta(minutes=10))
        self.assertEqual([a['action'] for a in next_actions.for_viewer(self.b, self.t)
                          if a['action'] in ('check_in_match', 'confirm_score')], ['check_in_match'])

    def test_work_that_is_rolled_back_tells_nobody(self):
        from vent_auth.models import Notification
        from vent_auth.views_notifications import create_notification, nobody_told
        self.build()
        with nobody_told():
            self.assertIsNone(create_notification(self.a, 'dispute', 'Never sent'))
        self.assertIsNotNone(create_notification(self.a, 'dispute', 'Sent'))
        self.assertFalse(Notification.objects.filter(title='Never sent').exists())


class RaceTests(Base):
    def test_a_confirm_does_not_write_over_the_organisers_correction(self):
        self.build()
        self.half(self.a, 2, 0)
        stale = results.pending_half_reports(self.m).get()
        match = BracketMatch.objects.get(pk=self.m.pk)
        self.set_half(self.creator, [{'game': 1, 'p1': 1, 'p2': 0}])
        with self.assertRaises(results.ResultError) as caught:
            results.confirm_half(match, stale, confirmed_by=self.b)
        self.assertEqual(caught.exception.code, 'STATE_CONFLICT')
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 1, 'p2': 0}])
        with self.assertRaises(results.ResultError):
            results.reject_half(match, stale, self.b, 'no')

    def test_a_double_press_opens_one_dispute(self):
        self.build()
        self.half(self.a, 2, 0)
        report = results.pending_half_reports(self.m).get()
        results.reject_half(self.m, report, self.b, 'no')
        with self.assertRaises(results.ResultError):
            results.reject_half(self.m, report, self.b, 'no')
        self.assertEqual(TournamentDispute.objects.filter(match=self.m).count(), 1)


class RefusedRecordTests(Base):
    def test_a_refused_record_settles_nothing(self):
        self.build()
        self.record(score_p1=2, score_p2=0, half_time=[{'game': 1, 'p1': 1, 'p2': 0}])
        MatchScore.objects.create(match=self.m, submitted_by=self.a, score_p1=1, score_p2=0, period='half')
        report = MatchScore.objects.get(match=self.m, period='half')
        TournamentDispute.objects.create(tournament=self.t, match=self.m, raised_by=self.b,
                                         description='x', period='half', report=report, status='open')
        res = self.record(score_p1=3, score_p2=0, half_time=[{'game': 1, 'p1': 1, 'p2': 0}])
        self.assertEqual(res.json()['code'], 'ALREADY_HAS_RESULT')
        report.refresh_from_db()
        self.assertFalse(report.rejected)
        self.assertEqual(self.t.disputes.get().status, 'open')

    def test_a_different_half_time_on_the_same_score_is_asked_about(self):
        self.build()
        self.record(score_p1=2, score_p2=0, half_time=[{'game': 1, 'p1': 1, 'p2': 0}])
        res = self.record(score_p1=2, score_p2=0, half_time=[{'game': 1, 'p1': 0, 'p2': 0}])
        self.assertEqual(res.json().get('code'), 'ALREADY_HAS_RESULT', res.content[:300])
        self.assertEqual(res.json()['data']['half_time'], [{'game': 1, 'p1': 1, 'p2': 0}])
        self.assertEqual(self.now().half_time, [{'game': 1, 'p1': 1, 'p2': 0}])


class ReadersTests(Base):
    HALF = [{'game': 1, 'p1': 1, 'p2': 0}]

    def test_an_agreed_half_can_be_cleared_with_the_option_off(self):
        self.build()
        self.set_half(self.creator, self.HALF)
        self.t.options = tournament_options.clean({})
        self.t.save(update_fields=['options'])
        self.assertEqual(self.set_half(self.creator, [{'game': 1, 'p1': 0, 'p2': 0}]).status_code, 200)
        self.assertEqual(self.set_half(self.creator, []).status_code, 200)

    def test_the_venue_sends_it_back(self):
        from . import venue
        self.build()
        self.record(score_p1=2, score_p2=1, half_time=self.HALF)
        data = venue.results(self.t)
        self.assertEqual(data['results'][0]['half_time'], self.HALF)
        client_for(self.creator).post('/tournament/%s/matches/%s/reopen/' % (self.t.tournament_id, self.m.pk),
                                      {}, format='json')
        out = venue.apply_results(self.t, data, actor=self.creator, commit=True)
        self.assertEqual(out['counts'], {'APPLIED': 1})
        self.assertEqual(self.now().half_time, self.HALF)
        # Live has the score and no half time: the venue's is taken. Another one is a difference.
        BracketMatch.objects.filter(pk=self.m.pk).update(half_time=None)
        self.assertEqual(venue.apply_results(self.t, data, actor=self.creator, commit=True)['counts'],
                         {'APPLIED': 1})
        self.assertEqual(self.now().half_time, self.HALF)
        BracketMatch.objects.filter(pk=self.m.pk).update(half_time=[{'game': 1, 'p1': 0, 'p2': 0}])
        self.assertEqual(venue.apply_results(self.t, data, actor=self.creator, commit=True)['counts'],
                         {'LIVE_DIFFERS': 1})
        snap = venue.snapshot(self.t)
        rows = [o for o in snap['objects'] if o['model'] == 'vent_tournament.bracketmatch' and o['pk'] == self.m.pk]
        self.assertIn('half_time', rows[0]['fields'])

    def test_history_export_and_admin_row_carry_it(self):
        from vent_auth.views_admin_ext import _dispute_row
        from .views_export import _activity, _results
        self.build()
        self.half(self.a, 1, 0)
        self.confirm(self.b, agree=False, period='half', description='No')
        row = _dispute_row(self.t.disputes.get())
        self.assertEqual((row['period'], row['reported']), ('half', {'game': 1, 'p1': 1, 'p2': 0}))
        self.record(score_p1=2, score_p2=1, half_time=self.HALF)
        header, rows = _results(self.t, None)[:2]
        self.assertIn('half_time', header)
        self.assertIn('1-0', [r[header.index('half_time')] for r in rows])
        self.assertIn('half time 1-0', str(_activity(self.t, None)))
        client_for(self.creator).post('/tournament/%s/matches/%s/reopen/' % (self.t.tournament_id, self.m.pk),
                                      {}, format='json')
        self.assertEqual(BracketEdit.objects.get(tournament=self.t, kind='reopen').detail['was']['half_time'],
                         self.HALF)
        self.assertIn('half time 1-0', str(_activity(self.t, None)))

    def test_the_feed_shows_only_the_game_on(self):
        self.build(legs=2)
        shown = lambda: results.half_time_shown(self.now())
        self.assertIsNone(shown())
        BracketMatch.objects.filter(pk=self.m.pk).update(status='in_progress', half_time=self.HALF)
        self.assertIsNone(shown(), 'which leg is on is not known')
        both = self.HALF + [{'game': 2, 'p1': 0, 'p2': 2}]
        BracketMatch.objects.filter(pk=self.m.pk).update(half_time=both)
        self.assertEqual(shown()['game'], 2)
        BracketMatch.objects.filter(pk=self.m.pk).update(status='completed', half_time=self.HALF)
        self.assertIsNone(shown(), 'leg two was the last played and has none')
