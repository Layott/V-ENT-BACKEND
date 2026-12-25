"""Brackets 720, B3 after its second review: each finding once."""
from datetime import timedelta

from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, TeamMembers, Teams

from . import access, bracket_edit, progressions, results, stage_engine
from .models import (BracketMatch, SquadMember, TournamentDispute, TournamentRegistration,
                     TournamentSquad, TournamentStaff)
from .tests import client_for, make_tournament, make_user
from .tests_br720_f import ago, places, rows, take_off
from .tests_every_format_finishes import better_seed_wins, drawn, neither, next_open
from .tests_p4b_stations import match
from .tests_progressions import lines
from .tests_stage_engine import add_stage, draw, field, play_out


def play_on(stage):
    for _ in range(60):
        m = next_open(stage)
        if m is None:
            return
        better_seed_wins(m)


class ACorrectionThatPutsAMatchBack(TestCase):
    """B1."""

    def setUp(self):
        self.t, self.creator, self.stage = drawn('double_elimination', 4, {'grand_final': 'reset'})
        play_on(self.stage)
        self.t.refresh_from_db()
        self.assertEqual(self.t.status, 'completed')
        self.final = self.stage.matches.get(bracket_side='grand_final', is_final=False)
        self.reset = self.stage.matches.get(is_final=True)

    def correct(self, s1, s2):
        res = client_for(self.creator).post('/tournament/update-bracket/%s/' % self.t.slug, {
            'match_id': self.final.id, 'score_p1': s1, 'score_p2': s2, 'replace': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        for row in (self.t, self.stage, self.reset):
            row.refresh_from_db()

    def test_the_tournament_is_live_until_the_reset_is_played(self):
        self.correct(0, 2)
        self.assertEqual((self.t.status, self.t.completed_at, self.stage.status, self.reset.status),
                         ('live', None, 'running', 'scheduled'))
        self.assertEqual(set(places(self.t).values()), {None})
        better_seed_wins(self.reset)
        self.t.refresh_from_db()
        self.assertEqual(self.t.status, 'completed')
        self.assertEqual({k: places(self.t)[k] for k in (1, 2)}, {1: 1, 2: 2})

    def test_a_score_typed_wrong_leaves_it_finished(self):
        self.correct(3, 1)
        self.assertEqual((self.t.status, self.stage.status), ('completed', 'complete'))
        self.assertEqual(places(self.t)[1], 1)


class NeitherOnAFinalWithAReplay(TestCase):
    """B2."""

    def setUp(self):
        self.t, self.creator, self.stage = drawn('custom_bracket', 4, {'preset': 'triple_elimination'})
        for _ in range(60):
            m = next_open(self.stage)
            after = m.winner_to_match
            if (m.bracket_side == 'grand_final' and after is not None
                    and after.bracket_side == 'grand_final'
                    and after.slots.filter(kind='reset', source_match=m).exists()):
                break
            better_seed_wins(m)
        self.first, self.replay = m, after
        self.absent = {m.participant_1.seed, m.participant_2.seed}

    def test_nobody_plays_it_again_and_somebody_is_first(self):
        neither(self.first, self.creator)
        self.replay.refresh_from_db()
        self.assertEqual((self.replay.status, self.replay.participant_1_id,
                          self.replay.participant_2_id), ('bye', None, None))
        play_on(self.stage)
        self.t.refresh_from_db()
        self.assertEqual(self.t.status, 'completed')
        got = places(self.t)
        self.assertEqual([got[s] for s in self.absent], [None, None])
        self.assertIn(1, got.values())

    def test_taken_off_it_is_all_there_to_play(self):
        neither(self.first, self.creator)
        take_off(self.first, self.creator)
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, 'scheduled')
        play_on(self.stage)
        self.t.refresh_from_db()
        self.assertEqual(self.t.status, 'completed')
        self.assertEqual({s: p for s, p in places(self.t).items() if p == 1}, {1: 1})


class ADismissedDisputeChangesNothing(TestCase):
    """S1, M4."""

    def setUp(self):
        self.t, self.creator, self.stage = drawn('single_elimination', 4, {'check_in_minutes': 15})
        self.semi = rows(self.stage, 1)[0]
        BracketMatch.objects.filter(pk=self.semi.pk).update(
            check_in_deadline=ago(), checked_in_p1_at=ago(20))
        self.semi.refresh_from_db()

    def raise_it(self):
        res = client_for(self.semi.participant_2.user).post(
            '/tournament/match/%d/raise-dispute/' % self.semi.id,
            {'description': 'I was there'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        return TournamentDispute.objects.get(pk=res.json()['data']['dispute_id'])

    def dismiss(self, dispute):
        return client_for(self.creator).post(
            '/tournament/%s/matches/%d/disputes/%d/rule/' % (self.t.slug, self.semi.id, dispute.id),
            {'ruling': 'dismissed'}, format='json')

    def test_the_absent_side_still_forfeits(self):
        self.assertEqual(self.dismiss(self.raise_it()).status_code, 200)
        stage_engine.sweep_no_shows(self.t)
        self.semi.refresh_from_db()
        self.assertEqual((self.semi.status, self.semi.winner_id, self.semi.forfeit_reason),
                         ('completed', self.semi.participant_1_id, 'no_show'))

    def test_a_match_being_played_keeps_its_score(self):
        BracketMatch.objects.filter(pk=self.semi.pk).update(status='in_progress', score_p1=1)
        self.dismiss(self.raise_it())
        self.semi.refresh_from_db()
        self.assertEqual((self.semi.status, self.semi.score_p1), ('in_progress', 1))

    def test_a_match_that_started_is_never_forfeited_after(self):
        res = client_for(self.creator).post('/tournament/match/%d/live/' % self.semi.id,
                                            {'score_p1': 0, 'score_p2': 0}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.dismiss(self.raise_it())
        stage_engine.sweep_no_shows(self.t)
        self.semi.refresh_from_db()
        # It says when it began (758), so it is still being played, 0-0 or not.
        self.assertEqual((self.semi.status, self.semi.winner_id), ('in_progress', None))

    def test_settled_once(self):
        dispute = self.raise_it()
        stale = TournamentDispute.objects.get(pk=dispute.pk)
        results.rule_on_dispute(dispute, 'dismissed', '', self.creator)
        with self.assertRaises(results.ResultError) as said:
            results.rule_on_dispute(stale, 'resolved', '', self.creator)
        self.assertEqual(said.exception.code, 'DISPUTE_SETTLED')
        self.assertEqual(self.dismiss(dispute).json()['code'], 'DISPUTE_SETTLED')


class ALineForPlacesNobodyHolds(TestCase):
    """S2."""

    def split(self, fire):
        t, creator, _regs = field(4, 'round_robin')
        table = add_stage(t, 0, 'round_robin', advances=2)
        top, bottom = add_stage(t, 1, 'single_elimination'), add_stage(t, 2, 'single_elimination')
        lines(t, [(table, top, 2, {'fire': fire}), (table, bottom, 6, {'place_from': 5, 'fire': fire})])
        draw(table, creator)
        play_out(table)
        table.refresh_from_db()
        return t, creator, table, top, bottom

    def finish(self, t, top, bottom):
        top.refresh_from_db()
        bottom.refresh_from_db()
        self.assertIsNotNone(top.drawn_at)
        self.assertIsNone(bottom.drawn_at)
        play_on(top)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')

    def test_by_preview(self):
        t, creator, table, top, bottom = self.split('after_preview')
        res = client_for(creator).post('/tournament/%s/stages/%d/advance/' % (t.slug, table.id),
                                       {'confirm': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.finish(t, top, bottom)

    def test_when_the_table_closes(self):
        t, _creator, table, top, bottom = self.split('on_close')
        self.assertEqual(table.status, 'complete')
        self.finish(t, top, bottom)


class APlanSomebodyElseChanged(TestCase):
    """The planner's stale save (B5 review, finding 5)."""

    def setUp(self):
        self.t, self.creator, _regs = field(4, 'round_robin')
        add_stage(self.t, 0, 'round_robin', advances=2)
        add_stage(self.t, 1, 'single_elimination')
        self.url = '/tournament/%s/stages/' % self.t.slug

    def read(self):
        return client_for(self.creator).get(self.url).json()['data']

    def save(self, plan, **said):
        rows = [{k: s[k] for k in ('id', 'format', 'label', 'advances', 'groups')}
                for s in plan['stages']]
        return client_for(self.creator).put(self.url + 'set/', dict({'stages': rows}, **said),
                                            format='json')

    def test_it_is_refused_and_theirs_is_kept(self):
        mine, theirs = self.read(), self.read()
        theirs['stages'][0]['label'] = 'Theirs'
        saved = self.save(theirs, version=theirs['version'])
        self.assertEqual(saved.status_code, 200, saved.content)
        res = self.save(mine, version=mine['version'])
        self.assertEqual((res.status_code, res.json()['code']), (409, 'PLAN_CHANGED'))
        now = self.read()
        self.assertEqual(now['stages'][0]['label'], 'Theirs')
        self.assertEqual(now['version'], saved.json()['data']['version'])
        self.assertEqual(self.save(mine, version=now['version']).status_code, 200)

    def test_playing_does_not_count_as_a_change(self):
        before = self.read()['version']
        draw(self.t.stages.first(), self.creator)
        progressions.ensure(self.t)
        self.assertEqual(self.read()['version'], before)

    def test_a_screen_that_sends_none_still_saves(self):
        self.assertEqual(self.save(self.read()).status_code, 200)


class OneAnswerAtEveryMatchDoor(TestCase):
    """M1, M5."""

    def setUp(self):
        self.org = make_user(7800000)
        self.t = make_tournament(self.org, status='ongoing')
        self.m = match(self.t, make_user(7800002), make_user(7800003))

    def ask(self, user, door, match_id):
        c = client_for(user)
        path = '/tournament/match/%s/%s' % (match_id, door)
        return c.get(path) if door == '' else c.post(path, {}, format='json')

    def test_a_missing_match_and_a_strangers_read_the_same(self):
        stranger = make_user(7800001)
        for door in ('', 'raise-dispute/', 'report-score/', 'confirm-score/'):
            with self.subTest(door=door):
                real, gone = self.ask(stranger, door, self.m.id), self.ask(stranger, door, 999999)
                self.assertEqual((real.status_code, real.json()), (gone.status_code, gone.json()))
                self.assertEqual((real.status_code, real.json()['code']), (404, 'MATCH_NOT_FOUND'))

    def test_a_helper_who_may_not_record_is_told_so(self):
        helper = make_user(7800004)
        TournamentStaff.objects.create(tournament=self.t, user=helper, permissions=['structure'])
        for door in ('neither/', 'live/', 'time/'):
            with self.subTest(door=door):
                self.assertEqual(self.ask(helper, door, self.m.id).status_code, 403)


class WhoIsIn(TestCase):
    """K47, K49: everybody on the side is in, and a removed one still reads so."""

    def setUp(self):
        self.org = make_user(7810000)
        self.owner, self.member, self.mate, self.stranger = (make_user(7810001 + i) for i in range(4))
        self.t = make_tournament(self.org, status='ongoing')
        club = Teams.objects.create(team_name='B3 club', team_owner=self.owner,
                                    game=Games.objects.get_or_create(game_title='B3 Club Game')[0],
                                    team_creator=self.owner, description='', penalty_points=0,
                                    number_of_members=2)
        TeamMembers.objects.create(team=club, user=self.owner)
        TeamMembers.objects.create(team=club, user=self.member)
        self.club = TournamentRegistration.objects.create(tournament=self.t, team=club, status='confirmed')
        squad = TournamentSquad.objects.create(tournament=self.t, name='B3 squad')
        for person in (self.stranger, self.mate):
            SquadMember.objects.create(squad=squad, user=person)
        self.squad = TournamentRegistration.objects.create(tournament=self.t, squad=squad, status='confirmed')
        self.nobody = make_user(7810009)

    def registered(self, user):
        return client_for(user).get('/tournament/view-tournament/%s/' % self.t.slug).json()['data']['is_registered']

    def test_the_whole_side_is_in_and_nobody_else(self):
        for person in (self.owner, self.member, self.mate, self.stranger):
            with self.subTest(person=person.username):
                self.assertTrue(self.registered(person))
                self.assertTrue(access.plays_in(person, self.t))
                self.assertEqual([r.plays_for(person) for r in access.places_of(person, self.t)], [True])
        self.assertFalse(self.registered(self.nobody))
        self.assertIsNone(access.my_entry(self.nobody, self.t))

    def test_one_question_however_many_entrants(self):
        with self.assertNumQueries(1):
            access.plays_in(self.nobody, self.t)

    def test_removed_is_registered_with_no_entry(self):
        TournamentRegistration.objects.filter(pk=self.club.pk).update(status='disqualified')
        self.assertTrue(self.registered(self.member))
        self.assertIsNone(access.my_entry(self.member, self.t))


class AResultThatIsFixedSaysSo(TestCase):
    """K97."""

    def setUp(self):
        self.org = make_user(7820000)
        self.a, self.b = make_user(7820001), make_user(7820002)
        self.t = make_tournament(self.org, status='ongoing')
        self.m = match(self.t, self.a, self.b)

    def refusal(self, user):
        return client_for(user).get('/tournament/match/%s/' % self.m.id).json()['data']['reopen_refusal']

    def test_only_when_it_is_and_only_to_whoever_runs_it(self):
        self.assertIsNone(self.refusal(self.org))
        type(self.t).objects.filter(pk=self.t.pk).update(status='cancelled')
        self.assertEqual(self.refusal(self.org)['code'], 'TOURNAMENT_CANCELLED')
        self.assertIsNone(self.refusal(self.a))
