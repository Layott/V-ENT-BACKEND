"""Brackets 720, B3: the doors the runner tests do not press."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from . import bracket_edit, ladder, next_actions, stage_engine
from .models import BracketMatch, TournamentDispute, TournamentStaff
from .tests import client_for, make_tournament, make_user
from .tests_br720_c import finished_br
from .tests_p3_challenge_ladder import a_ladder
from .tests_p4b_stations import match
from .tests_stage_engine import add_stage, draw, field, play


class LadderEnds(TestCase):
    def test_the_organiser_closes_a_ladder_and_the_tournament_finishes(self):
        t, creator, regs, stage = a_ladder()
        s = {r.seed: r for r in regs}
        play(ladder.challenge(stage, s[3], s[2]), 2, 0)
        res = client_for(creator).post('/tournament/%s/stages/%d/finish/' % (t.slug, stage.id))
        self.assertEqual(res.status_code, 200, res.content)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')

    def test_an_end_date_that_passes_ends_it_with_nothing_left_to_play(self):
        t, creator, regs, stage = a_ladder()
        stage.ends_at = timezone.now() - timedelta(minutes=1)
        stage.save(update_fields=['ends_at'])
        self.assertEqual(stage_engine.sweep_ended_ladders(t), 1)
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')
        # Opened again it stays open: the passed date would end it at once.
        stage.refresh_from_db()
        bracket_edit.unadvance(stage, creator)
        self.assertEqual(stage_engine.sweep_ended_ladders(t), 0)
        t.refresh_from_db()
        self.assertEqual(t.status, 'live')


class BattleRoyaleFinish(TestCase):
    def test_needs_you_names_the_stage_and_reopening_offers_it_again(self):
        t, creator, regs, stage = finished_br()
        kinds = [i['kind'] for i in next_actions.actions_list(t, creator)]
        self.assertEqual(kinds, ['finish'])
        stage_engine.finish_last_stage(stage, creator)
        stage.refresh_from_db()
        self.assertIsNone(bracket_edit.reopen_block(stage))
        self.assertEqual(bracket_edit.closed_stage(stage)[0], 'STAGE_CLOSED_REOPEN')
        bracket_edit.unadvance(stage, creator)
        t.refresh_from_db()
        self.assertEqual((t.status, t.completed_at), ('live', None))
        self.assertEqual([i['kind'] for i in next_actions.actions_list(t, creator)], ['finish'])


class Swiss(TestCase):
    def test_the_draw_press_pairs_a_deleted_round_and_the_row_says_what_works(self):
        t, creator, _regs = field(8, 'swiss')
        stage = add_stage(t, 0, 'swiss')
        draw(stage, creator)
        for m in list(stage.matches.filter(round_number=1)):
            play(m, 2, 0)
        stage.refresh_from_db()
        self.assertEqual(bracket_edit.round_repairs(stage),
                         {'pair_next': None, 'delete': [2], 'regenerate': []})
        bracket_edit.delete_round(stage, 2, creator)
        self.assertEqual(bracket_edit.round_repairs(stage)['pair_next'], 2)
        res = client_for(creator).post('/tournament/%s/stages/%d/draw/' % (t.slug, stage.id))
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(stage.matches.filter(round_number=2).count(), 4)


class MatchDay(TestCase):
    def setUp(self):
        self.org = make_user(7300000)
        self.a, self.b = make_user(7300001), make_user(7300002)
        self.stranger = make_user(7300003)
        self.t = make_tournament(self.org, status='ongoing')
        self.m = match(self.t, self.a, self.b)
        self.url = '/tournament/match/%d/' % self.m.id

    def raise_dispute(self):
        res = client_for(self.b).post(self.url + 'raise-dispute/', {
            'description': 'BR-E wrong', 'evidence_urls': ['https://x.test/a.png',
                                                           'javascript:alert(1)']}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        return TournamentDispute.objects.get(pk=res.json()['data']['dispute_id'])

    def rule(self, who, dispute, ruling):
        return client_for(who).post('/tournament/%s/matches/%d/disputes/%d/rule/'
                                    % (self.t.slug, self.m.id, dispute.id),
                                    {'ruling': ruling}, format='json')

    def test_a_stranger_reads_and_rules_nothing(self):
        dispute = self.raise_dispute()
        res = client_for(self.stranger).get(self.url)
        self.assertEqual(res.status_code, 404, res.content)
        self.assertNotIn('BR-E wrong', res.content.decode())
        self.assertEqual(self.rule(self.stranger, dispute, 'upheld').status_code, 403)
        self.assertEqual(self.rule(self.a, dispute, 'upheld').status_code, 403)

    def test_both_sides_read_it_and_a_script_link_is_left_out(self):
        self.raise_dispute()
        for who in (self.a, self.b, self.org):
            rows = client_for(who).get(self.url).json()['data']['disputes']
            self.assertEqual((rows[0]['description'], rows[0]['side'], rows[0]['evidence']),
                             ('BR-E wrong', 2, ['https://x.test/a.png']))

    def test_dismissed_on_a_reported_match_the_report_stands(self):
        client_for(self.a).post(self.url + 'report-score/', {'score_p1': 2, 'score_p2': 1},
                                format='json')
        client_for(self.b).post(self.url + 'confirm-score/',
                                {'agree': False, 'dispute_description': 'no'}, format='json')
        res = self.rule(self.org, TournamentDispute.objects.get(match=self.m), 'dismissed')
        self.assertEqual(res.status_code, 200, res.content)
        self.m.refresh_from_db()
        self.assertEqual((self.m.status, self.m.score_p1, self.m.score_p2), ('completed', 2, 1))

    def test_upheld_on_a_disputed_match_it_goes_back_to_be_played(self):
        dispute = self.raise_dispute()
        self.assertEqual(self.rule(self.org, dispute, 'upheld').status_code, 200)
        self.m.refresh_from_db()
        dispute.refresh_from_db()
        self.assertEqual((self.m.status, dispute.status), ('scheduled', 'resolved'))
        self.assertEqual(self.rule(self.org, dispute, 'upheld').json()['code'], 'DISPUTE_SETTLED')

    def test_the_organiser_is_sent_to_their_own_console(self):
        from vent_auth.models import Notification
        self.raise_dispute()
        link = Notification.objects.filter(user=self.org).latest('pk').link
        self.assertEqual(link, '/tournaments/%s/manage?tab=match-control&match=%d'
                         % (self.t.slug, self.m.id))

    def test_neither_side_is_recorded_without_a_score_and_can_be_taken_off(self):
        BracketMatch.objects.filter(pk=self.m.pk).update(
            check_in_deadline=timezone.now() - timedelta(minutes=10),
            checked_in_p1_at=timezone.now())                       # late: not there
        res = client_for(self.stranger).post(self.url + 'neither/')
        self.assertEqual(res.status_code, 404)
        res = client_for(self.org).post(self.url + 'neither/')
        self.assertEqual(res.status_code, 200, res.content)
        self.m.refresh_from_db()
        self.assertEqual((self.m.status, self.m.winner_id, self.m.score_p1, self.m.forfeit_reason),
                         ('bye', None, 0, 'both_no_show'))
        bracket_edit.reopen(self.m, self.org)
        self.assertEqual(self.m.status, 'scheduled')

    def test_a_lifecycle_refusal_says_which_it_is(self):
        for status, code in (('completed', 'TOURNAMENT_FINISHED'),
                             ('cancelled', 'TOURNAMENT_CANCELLED')):
            self.t.status = status
            self.t.save(update_fields=['status'])
            res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.slug)
            self.assertEqual(res.json()['code'], code, res.content)
        self.t.status, self.t.is_draft = 'upcoming', True
        self.t.save(update_fields=['status', 'is_draft'])
        res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.slug)
        self.assertEqual(res.json()['code'], 'TOURNAMENT_IS_DRAFT', res.content)


class NeitherMovesTheBracket(TestCase):
    def test_the_next_opponent_gets_a_walkover(self):
        t, creator, _regs = field(4, 'single_elimination')
        stage = add_stage(t, 0, 'single_elimination')
        draw(stage, creator)
        first, second = list(stage.matches.filter(round_number=1).order_by('match_number'))
        final = stage.matches.get(is_final=True)
        play(first, 2, 0)
        client = client_for(creator)
        res = client.post('/tournament/match/%d/neither/' % second.id)
        self.assertEqual(res.status_code, 200, res.content)
        final.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual((final.status, final.winner_id), ('bye', first.winner_id))
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')


class MyEntry(TestCase):
    def test_a_squad_member_who_is_not_the_captain_is_told_they_are_in(self):
        from .models import TournamentRegistration, TournamentSquad, SquadMember
        org, captain, member = make_user(7400000), make_user(7400001), make_user(7400002)
        t = make_tournament(org)
        squad = TournamentSquad.objects.create(tournament=t, name='BR-E five')
        SquadMember.objects.create(squad=squad, user=captain, is_captain=True)
        SquadMember.objects.create(squad=squad, user=member)
        TournamentRegistration.objects.create(tournament=t, squad=squad, status='confirmed')
        data = client_for(member).get('/tournament/%s/next-actions/' % t.slug).json()['data']
        self.assertEqual((data['my_entry']['name'], data['my_entry']['you_act']),
                         ('BR-E five', False))
        self.assertIsNone(client_for(org).get(
            '/tournament/%s/next-actions/' % t.slug).json()['data']['my_entry'])
