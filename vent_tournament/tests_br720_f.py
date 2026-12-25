"""Brackets 720, B3 after its first review: each finding, and each line the
review could break without a test noticing."""
from datetime import timedelta

from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from . import bracket_edit, ladder, progressions, results, stage_engine, stations
from .models import (BracketEdit, BracketMatch, PrizePayout, SquadMember, Tournament,
                     TournamentDispute, TournamentRegistration, TournamentSquad,
                     TournamentStaff, TournamentStation)
from .tests import client_for, gen_bracket, make_tournament, make_user
from .tests_br720_c import finished_br
from .tests_every_format_finishes import better_seed_wins, drawn, neither, next_open
from .tests_p3_challenge_ladder import a_ladder
from .tests_p4b_stations import match
from .tests_progressions import lines
from .tests_stage_engine import add_stage, draw, field, play, play_out


def ago(minutes=10):
    return timezone.now() - timedelta(minutes=minutes)


def rows(stage, number):
    return list(stage.matches.filter(round_number=number, bracket_side='winners')
                .order_by('match_number'))


def places(t):
    return {r.seed: r.final_position for r in t.registrations.all()}


def take_off(m, user):
    with transaction.atomic():
        return bracket_edit.reopen(BracketMatch.objects.get(pk=m.pk), user)


def knockout(n=4, **settings):
    t, creator, stage = drawn('single_elimination', n, settings)
    return t, creator, stage


class TakenOffStaysOff(TestCase):
    """Finding 1."""

    def setUp(self):
        self.t, self.creator, self.stage = knockout(check_in_minutes=15)
        self.semi = rows(self.stage, 1)[0]
        BracketMatch.objects.filter(pk=self.semi.pk).update(
            check_in_deadline=ago(), checked_in_p1_at=ago(20))
        self.semi.refresh_from_db()
        self.assertTrue(stage_engine.settle_no_show(self.semi))

    def test_a_forfeit_taken_off_does_not_come_back(self):
        take_off(self.semi, self.creator)
        stage_engine.sweep_no_shows(self.t)
        self.semi.refresh_from_db()
        self.assertEqual((self.semi.status, self.semi.check_in_deadline,
                          self.semi.checked_in_p1_at), ('scheduled', None, None))

    def test_the_check_in_of_an_emptied_seat_goes_with_it(self):
        final = self.stage.matches.get(is_final=True)
        BracketMatch.objects.filter(pk=final.pk).update(checked_in_p1_at=timezone.now())
        take_off(self.semi, self.creator)
        final.refresh_from_db()
        self.assertEqual((final.participant_1_id, final.checked_in_p1_at), (None, None))

    def test_a_dispute_upheld_past_the_deadline_leaves_the_match_to_be_played(self):
        # Disputed before anything read the match, so no forfeit ran yet.
        BracketMatch.objects.filter(pk=self.semi.pk).update(
            status='scheduled', winner=None, score_p1=0, score_p2=0, forfeit_reason='')
        other = self.semi.participant_2.user
        res = client_for(other).post('/tournament/match/%d/raise-dispute/' % self.semi.id,
                                     {'description': 'I was there'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        res = client_for(self.creator).post(
            '/tournament/%s/matches/%d/disputes/%d/rule/'
            % (self.t.slug, self.semi.id, res.json()['data']['dispute_id']),
            {'ruling': 'upheld'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        client_for(self.creator).get('/tournament/match/%d/' % self.semi.id)
        stage_engine.sweep_no_shows(self.t)
        self.semi.refresh_from_db()
        self.assertEqual(self.semi.status, 'scheduled')

    def test_a_side_seated_late_gets_a_whole_check_in_window(self):
        first, second = rows(self.stage, 1)
        better_seed_wins(second)
        final = self.stage.matches.get(is_final=True)
        BracketMatch.objects.filter(pk=final.pk).update(
            scheduled_at=ago(120), check_in_deadline=ago(105), checked_in_p2_at=ago(110))
        with transaction.atomic():
            results.apply(BracketMatch.objects.get(pk=first.pk),
                          results.decide(BracketMatch.objects.get(pk=first.pk), 0, 2))
        final.refresh_from_db()
        self.assertEqual(final.participant_1_id, first.participant_2_id)
        self.assertGreater(final.check_in_deadline, timezone.now())


class NobodyWinsAFinalNobodyPlayed(TestCase):
    """Finding 2."""

    def refused(self, t, creator, m):
        res = client_for(creator).post('/tournament/match/%d/neither/' % m.id)
        self.assertEqual((res.status_code, res.json().get('code')),
                         (409, 'NEITHER_ON_FINAL'), res.content)
        data = client_for(creator).get('/tournament/match/%d/' % m.id).json()['data']
        self.assertEqual((data['can_record_neither'], data['neither_refusal']['code']),
                         (False, 'NEITHER_ON_FINAL'))

    def test_every_match_that_decides_first_refuses_it(self):
        cases = (('single_elimination', 4, {}), ('double_elimination', 4, {}),
                 ('double_elimination', 4, {'grand_final': 'reset'}), ('stepladder', 4, {}),
                 ('page_playoff', 4, {}), ('custom_bracket', 4, {'preset': 'shaughnessy'}),
                 ('custom_bracket', 4, {'preset': 'triple_elimination'}))
        for fmt, n, settings in cases:
            with self.subTest(fmt=fmt, settings=settings):
                t, creator, stage = drawn(fmt, n, settings)
                refused = 0
                for _ in range(40):
                    m = next_open(stage)
                    if m is None:
                        break
                    last = (m.is_final or (m.bracket_side == 'grand_final'
                                           and m.winner_to_match_id and m.winner_to_match.is_final))
                    if last:
                        self.refused(t, creator, m)
                        refused += 1
                    # The lower side takes the first grand final, so its
                    # replay is played too.
                    if last and not m.is_final:
                        play(m, 0, 2)
                    else:
                        better_seed_wins(m)
                self.assertTrue(refused)

    def test_third_place_nobody_came_to_leaves_third_and_fourth_empty(self):
        t, creator, stage = drawn('single_elimination', 8, {'third_place': True})
        while True:
            m = next_open(stage)
            if m is None:
                break
            if not m.is_final and m.slots.filter(kind='loser').exists():
                neither(m, creator)
            else:
                better_seed_wins(m)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')
        got = sorted(p for p in places(t).values() if p is not None)
        self.assertEqual(got, [1, 2, 5, 5, 5, 5])

    def test_an_empty_place_is_not_filled_from_below(self):
        t, creator, stage = drawn('single_elimination', 8, {})
        quarter = rows(stage, 1)[0]
        neither(quarter, creator)
        play_out(stage)
        got = sorted(p for p in places(t).values() if p is not None)
        self.assertEqual(got, [1, 2, 3, 5, 5, 5])


class NeitherRefusals(TestCase):
    """The review's mutations 1 to 3."""

    def setUp(self):
        self.org = make_user(7500000)
        self.t = make_tournament(self.org, status='ongoing')
        self.m = match(self.t, make_user(7500001), make_user(7500002))

    def press(self):
        return client_for(self.org).post('/tournament/match/%d/neither/' % self.m.id).json()['code']

    def test_winner_stays_on_needs_a_winner(self):
        Tournament.objects.filter(pk=self.t.pk).update(bracket_type='winner_stays_on')
        self.assertEqual(self.press(), 'NEITHER_NOT_FOR_THIS_FORMAT')

    def test_not_while_check_in_is_open(self):
        BracketMatch.objects.filter(pk=self.m.pk).update(
            check_in_deadline=timezone.now() + timedelta(minutes=10))
        self.assertEqual(self.press(), 'CHECK_IN_STILL_OPEN')

    def test_not_when_a_side_was_there_on_time(self):
        BracketMatch.objects.filter(pk=self.m.pk).update(checked_in_p2_at=timezone.now())
        self.assertEqual(self.press(), 'SIDE_CHECKED_IN')

    def test_a_late_check_in_is_told_the_match_is_gone(self):
        BracketMatch.objects.filter(pk=self.m.pk).update(
            check_in_deadline=ago(), checked_in_p2_at=ago(20))
        late = self.m.participant_1.user
        res = client_for(late).post('/tournament/match/%d/check-in/' % self.m.id)
        self.assertEqual((res.status_code, res.json()['code']), (409, 'CHECK_IN_MISSED'),
                         res.content)

    def test_a_result_is_not_recorded_over_it(self):
        neither(self.m, self.org)
        res = client_for(self.org).post(
            '/tournament/update-bracket/%s/' % self.t.slug,
            {'match_id': self.m.id, 'score_p1': 1, 'score_p2': 0}, format='json')
        self.assertEqual(res.json()['code'], 'NEITHER_RECORDED', res.content)


class CorrectedPastAWalkover(TestCase):
    def test_the_champion_by_walkover_follows_a_corrected_semi(self):
        t, creator, stage = knockout()
        first, second = rows(stage, 1)
        better_seed_wins(first)
        neither(second, creator)
        first.refresh_from_db()
        with transaction.atomic():
            results.apply(BracketMatch.objects.get(pk=first.pk),
                          results.decide(BracketMatch.objects.get(pk=first.pk), 0, 2),
                          recorded_by=creator)
        final = stage.matches.get(is_final=True)
        new = TournamentRegistration.objects.get(pk=first.participant_2_id)
        self.assertEqual((final.status, final.winner_id, new.final_position), ('bye', new.id, 1))


class OwnSide(TestCase):
    """Finding 5: a member of a side, who is also a helper, never settles its
    dispute. Mutations 4 and 5."""

    def setUp(self):
        self.org = make_user(7600000)
        captain, self.member, other = (make_user(7600001), make_user(7600002), make_user(7600003))
        self.t = make_tournament(self.org, status='ongoing')
        squad = TournamentSquad.objects.create(tournament=self.t, name='B3 five')
        SquadMember.objects.create(squad=squad, user=captain, is_captain=True)
        SquadMember.objects.create(squad=squad, user=self.member)
        mine = TournamentRegistration.objects.create(tournament=self.t, squad=squad,
                                                     status='confirmed')
        theirs = TournamentRegistration.objects.create(tournament=self.t, user=other,
                                                       status='confirmed')
        self.m = BracketMatch.objects.create(
            tournament=self.t, round_number=1, match_number=1, participant_1=mine,
            participant_2=theirs, winner=theirs, score_p2=2, status='completed')
        self.dispute = TournamentDispute.objects.create(
            tournament=self.t, match=self.m, raised_by=other, description='x')
        TournamentStaff.objects.create(tournament=self.t, user=self.member,
                                       permissions=['report'])
        self.captain, self.other = captain, other

    def rule(self, who):
        return client_for(who).post(
            '/tournament/%s/matches/%d/disputes/%d/rule/' % (self.t.slug, self.m.id,
                                                            self.dispute.id),
            {'ruling': 'dismissed'}, format='json')

    def test_the_rule_door(self):
        res = self.rule(self.member)
        self.assertEqual((res.status_code, res.json()['code']), (403, 'OWN_DISPUTE'), res.content)
        data = client_for(self.member).get('/tournament/match/%d/' % self.m.id).json()['data']
        self.assertFalse(data['can_rule_disputes'])

    def test_taking_the_result_off(self):
        with self.assertRaises(bracket_edit.EditError) as caught:
            take_off(self.m, self.member)
        self.assertEqual(caught.exception.code, 'DISPUTES_OPEN')

    def test_the_result_door(self):
        res = client_for(self.member).post(
            '/tournament/update-bracket/%s/' % self.t.slug,
            {'match_id': self.m.id, 'score_p1': 2, 'score_p2': 0}, format='json')
        self.assertEqual((res.status_code, res.json()['code']), (403, 'OWN_DISPUTE'), res.content)

    def test_a_result_they_record_settles_nothing(self):
        results._settle_open_disputes(self.m, self.member, timezone.now())
        self.dispute.refresh_from_db()
        self.assertEqual(self.dispute.status, 'open')

    def test_a_ruling_tells_both_sides_and_says_who(self):
        from vent_auth.models import Notification
        Notification.objects.all().delete()
        self.assertEqual(self.rule(self.org).status_code, 200)
        told = set(Notification.objects.values_list('user_id', flat=True))
        self.assertEqual(told, {self.captain.user_id, self.other.user_id})
        row = BracketEdit.objects.get(kind='dispute')
        self.assertEqual((row.user_id, row.detail['ruling']), (self.org.user_id, 'dismissed'))

    def test_a_take_off_that_upholds_does_the_same(self):
        from vent_auth.models import Notification
        Notification.objects.all().delete()
        take_off(self.m, self.org)
        told = set(Notification.objects.values_list('user_id', flat=True))
        self.assertEqual(told, {self.captain.user_id, self.other.user_id})
        self.assertEqual(BracketEdit.objects.get(kind='dispute').detail['ruling'], 'upheld')


class NobodyToSend(TestCase):
    """Finding 6."""

    def split(self):
        t, creator, _regs = field(3, 'round_robin')
        table = add_stage(t, 0, 'round_robin', advances=3)
        top = add_stage(t, 1, 'round_robin')
        bottom = add_stage(t, 2, 'round_robin')
        lines(t, [(table, top, 3, {'fire': 'manual'}),
                  (table, bottom, 6, {'place_from': 4, 'fire': 'manual'})])
        draw(table, creator)
        play_out(table)
        with transaction.atomic():
            progressions.pull(progressions.outgoing(table)[0], creator)
        top.refresh_from_db()
        return t, creator, top, bottom

    def test_the_stage_nobody_can_reach_does_not_hold_the_tournament(self):
        t, creator, top, _bottom = self.split()
        play_out(top)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')

    def test_removing_it_from_a_stuck_tournament_completes_it(self):
        t, creator, top, bottom = self.split()
        play_out(top)
        # As it was left before this fix: the top closed, the tournament open.
        Tournament.objects.filter(pk=t.pk).update(status='live', completed_at=None)
        t.refresh_from_db()
        plan = [{'id': s.id, 'format': s.format, 'label': s.label, 'advances': s.advances}
                for s in t.stages.exclude(pk=bottom.pk).order_by('order')]
        with transaction.atomic():
            bracket_edit.save_plan(t, plan, creator)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')

    def test_finish_on_the_closed_top_tells_the_truth(self):
        t, creator, top, _bottom = self.split()
        play_out(top)
        Tournament.objects.filter(pk=t.pk).update(status='live', completed_at=None)
        res = client_for(creator).post('/tournament/%s/stages/%d/finish/' % (t.slug, top.id))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['data']['tournament_finished'])


class SameAnswerForSomebodyElses(TestCase):
    """Finding 7."""

    def test_a_missing_match_and_a_strangers_read_the_same(self):
        org, stranger = make_user(7700000), make_user(7700001)
        t = make_tournament(org, status='ongoing')
        m = match(t, make_user(7700002), make_user(7700003))
        for door in ('neither', 'check-in', 'time', 'place', 'live', 'room'):
            with self.subTest(door=door):
                real = client_for(stranger).post('/tournament/match/%d/%s/' % (m.id, door))
                gone = client_for(stranger).post('/tournament/match/999999/%s/' % door)
                self.assertEqual((real.status_code, real.json()),
                                 (gone.status_code, gone.json()))
                self.assertEqual(real.json()['code'], 'MATCH_NOT_FOUND')


class ClosedOnce(TestCase):
    def test_two_people_asking_at_once_close_it_once(self):
        from unittest import mock
        from . import happenings
        t, creator, regs, stage = finished_br()
        stage.status = 'complete'
        stage.save(update_fields=['status'])
        one, two = Tournament.objects.get(pk=t.pk), Tournament.objects.get(pk=t.pk)
        with mock.patch.object(happenings, 'won') as won:
            self.assertTrue(stage_engine.complete_if_over(one))
            self.assertFalse(stage_engine.complete_if_over(two))
        self.assertEqual(won.call_count, 1)


class NothingPlayed(TestCase):
    def played_table(self, skip):
        t, creator, _regs = field(4, 'round_robin')
        stage = add_stage(t, 0, 'round_robin')
        draw(stage, creator)
        for m in stage.matches.order_by('round_number', 'match_number'):
            if skip(m.participant_1.seed, m.participant_2.seed):
                neither(m, creator)
            else:
                play(m, 0, 2)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')
        return places(t)

    def test_a_side_that_played_nothing_is_below_everybody_who_played(self):
        self.assertEqual(self.played_table(lambda a, b: 1 in (a, b))[1], 4)

    def test_a_table_with_nothing_played_gives_no_places(self):
        self.assertEqual(set(self.played_table(lambda a, b: True).values()), {None})

    def test_the_same_without_stages(self):
        t, creator, _regs = field(4, 'round_robin')
        gen_bracket(t, creator, strategy='registration')
        for m in t.bracket_matches.all():
            neither(m, creator)
        t.refresh_from_db()
        self.assertEqual((t.status, set(places(t).values())), ('completed', {None}))


class StationOrder(TestCase):
    def test_the_match_being_played_comes_first(self):
        org = make_user(7800000)
        t = make_tournament(org, status='ongoing')
        station = TournamentStation.objects.create(tournament=t, name='B3 PC', slug='b3-pc')
        waiting = match(t, make_user(7800001), make_user(7800002), when=ago(60))
        live = match(t, make_user(7800003), make_user(7800004), when=ago(5), number=2)
        BracketMatch.objects.filter(pk=waiting.pk).update(station='B3 PC', status='disputed')
        BracketMatch.objects.filter(pk=live.pk).update(station='B3 PC', status='in_progress')
        board = stations.board(t, station, private=True)
        self.assertEqual([r['match_id'] for r in board['now']], [live.pk, waiting.pk])


class TheRestTheReviewBroke(TestCase):
    """Mutations 7 and 10 to 14."""

    def test_no_opening_a_stage_again_after_prizes(self):
        t, creator, regs, stage = finished_br()
        with transaction.atomic():
            stage_engine.finish_last_stage(stage, creator)
        PrizePayout.objects.create(tournament=t, winner_registration=regs[0], position=1, amount=1)
        stage.refresh_from_db()
        self.assertEqual(bracket_edit.reopen_block(stage), 'PRIZES_PAID')

    def test_a_cancelled_tournament_says_cancelled(self):
        t, creator, regs, stage = finished_br()
        Tournament.objects.filter(pk=t.pk).update(status='cancelled')
        stage.refresh_from_db()
        self.assertEqual(bracket_edit.closed_stage(stage)[0], 'TOURNAMENT_CANCELLED')

    def test_a_disqualified_entrant_lets_a_round_be_paired_again(self):
        t, creator, _regs = field(8, 'swiss')
        stage = add_stage(t, 0, 'swiss')
        draw(stage, creator)
        for m in list(stage.matches.filter(round_number=1)):
            play(m, 2, 0)
        gone = stage.matches.filter(round_number=2).first().participant_1
        TournamentRegistration.objects.filter(pk=gone.pk).update(status='disqualified')
        stage.refresh_from_db()
        self.assertEqual(bracket_edit.round_repairs(stage)['regenerate'], [2])

    def test_a_cancelled_or_draft_tournament_sends_nobody(self):
        t, creator, _regs = field(8, 'round_robin')
        groups = add_stage(t, 0, 'round_robin', advances=2, groups=2)
        add_stage(t, 1, 'single_elimination')
        draw(groups, creator)
        play_out(groups)
        line = progressions.outgoing(groups)[0]
        base = '/tournament/%s/stages/%d/' % (t.slug, groups.id)
        for update, code in (({'status': 'cancelled'}, 'TOURNAMENT_CANCELLED'),
                             ({'status': 'upcoming', 'is_draft': True}, 'TOURNAMENT_IS_DRAFT')):
            Tournament.objects.filter(pk=t.pk).update(**update)
            for path in ('advance/', 'lines/%d/pull/' % line.id):
                with self.subTest(code=code, path=path):
                    res = client_for(creator).post(base + path, {}, format='json')
                    self.assertEqual(res.json().get('code'), code, res.content)

    def test_a_results_helper_cannot_finish_a_stage(self):
        t, creator, regs, stage = finished_br()
        helper = make_user(7900000)
        TournamentStaff.objects.create(tournament=t, user=helper, permissions=['report'])
        res = client_for(helper).post('/tournament/%s/stages/%d/finish/' % (t.slug, stage.id))
        self.assertEqual(res.status_code, 403, res.content)

    def ended_ladder(self):
        t, creator, regs, stage = a_ladder()
        stage.ends_at = ago(1)
        stage.save(update_fields=['ends_at'])
        return t, creator, stage

    def test_reading_the_stages_ends_a_ladder_past_its_date(self):
        t, creator, stage = self.ended_ladder()
        res = client_for(creator).get('/tournament/%s/stages/' % t.slug)
        self.assertEqual(res.status_code, 200, res.content)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')

    def test_a_cancelled_ladder_is_left_alone(self):
        t, creator, stage = self.ended_ladder()
        # With a line that goes on as soon as it ends, ending it would draw
        # the next stage of a cancelled tournament.
        cup = add_stage(t, 1, 'single_elimination')
        lines(t, [(stage, cup, 4, {'fire': 'on_close'})])
        Tournament.objects.filter(pk=t.pk).update(status='cancelled')
        self.assertEqual(stage_engine.sweep_ended_ladders(), 0)
        cup.refresh_from_db()
        self.assertIsNone(cup.drawn_at)
