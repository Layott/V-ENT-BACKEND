"""The knockout graphic reads the knockout stage only (inbox 680).

Found on the Challengers Cup rehearsal, 11 December 2026: a group stage then a
single elimination, the group stage drawn and two results in. The bracket
overlay drew the three group rounds as quarter-finals, semi-finals and a
final, because the feed fell back to every match in the tournament while the
knockout stage had none yet. The same fallback would have crowned whoever won
a group's last round on the champion graphic.
"""
from django.db import transaction
from django.test import RequestFactory, TestCase

from . import knockout_feed, stage_engine
from .models import BracketMatch
from .tests_stage_engine import add_stage, draw, field, play, play_out


def cup_shape(n=8):
    t, organiser, regs = field(n)
    groups = add_stage(t, 0, 'round_robin', advances=2, groups=2, label='Group league stage')
    playoff = add_stage(t, 1, 'single_elimination', label='Knockout stage')
    return t, organiser, groups, playoff


class KnockoutFeedReadsItsOwnStageTests(TestCase):
    def setUp(self):
        self.request = RequestFactory().get('/')

    def test_during_the_groups_there_is_no_bracket_and_no_champion(self):
        t, organiser, groups, _playoff = cup_shape()
        draw(groups, organiser)
        last_round = groups.matches.order_by('-round_number', '-match_number').first()
        play(last_round, 2, 1)

        block = knockout_feed.block(t, self.request)

        self.assertEqual(block['rounds'], [])
        self.assertIsNone(block['champion'])

    def test_once_drawn_the_bracket_is_the_knockout_stage_and_nothing_else(self):
        t, organiser, groups, playoff = cup_shape()
        draw(groups, organiser)
        play_out(groups)
        with transaction.atomic():
            stage_engine.advance(groups, organiser)
        playoff.refresh_from_db()

        block = knockout_feed.block(t, self.request)

        shown = {m['match_id'] for r in block['rounds'] for m in r['matches']}
        knockout = set(BracketMatch.objects.filter(stage=playoff).values_list('id', flat=True))
        group_ids = set(BracketMatch.objects.filter(stage=groups).values_list('id', flat=True))
        self.assertTrue(shown)
        self.assertTrue(shown <= knockout)
        self.assertFalse(shown & group_ids)

        play_out(playoff)
        block = knockout_feed.block(t, self.request)
        self.assertIsNotNone(block['champion'])

    def test_a_tournament_whose_last_stage_is_a_table_draws_no_bracket(self):
        t, organiser, _regs = field(4)
        league = add_stage(t, 0, 'round_robin', label='League')
        draw(league, organiser)
        play_out(league)

        block = knockout_feed.block(t, self.request)

        self.assertEqual(block['rounds'], [])
        # A finished league has a winner: whoever is in first place.
        self.assertEqual(block['champion']['name'], block['places'][0]['name'])

    def test_a_double_elimination_has_no_champion_before_its_grand_final(self):
        t, organiser, _regs = field(8)
        stage = add_stage(t, 0, 'double_elimination', label='Knockout')
        draw(stage, organiser)
        while True:
            m = stage.matches.filter(status='scheduled', participant_1__isnull=False,
                                     participant_2__isnull=False).exclude(
                bracket_side='grand_final').order_by('round_number', 'id').first()
            if m is None:
                break
            play(m, 2, 0)
        block = knockout_feed.block(t, self.request)
        self.assertIsNone(block['champion'])
        self.assertEqual(block['rounds'][-1]['label'], 'Winners final')
        self.assertEqual(block['lower_rounds'][-1]['label'], 'Losers final')
        self.assertEqual(block['final']['round_label'], 'Grand final')
        self.assertTrue(block['final']['home']['name'] and block['final']['away']['name'])

        final = stage.matches.get(pk=block['final']['match_id'])
        play(final, 0, 2)                       # the losers' side forces a second one
        block = knockout_feed.block(t, self.request)
        self.assertIsNone(block['champion'])
        self.assertEqual(block['final']['round_label'], 'Grand final, reset')

        play(stage.matches.get(pk=block['final']['match_id']), 2, 0)
        block = knockout_feed.block(t, self.request)
        self.assertEqual(block['champion']['name'], block['final']['home']['name'])

    def test_a_grand_final_won_outright_keeps_its_score(self):
        t, organiser, _regs = field(4)
        stage = add_stage(t, 0, 'double_elimination', label='Knockout')
        draw(stage, organiser)
        self.assertEqual(knockout_feed.block(t, self.request)['final']['round_label'], 'Grand final')
        play_out(stage)
        first = stage.matches.filter(bracket_side='grand_final').order_by('round_number').first()
        block = knockout_feed.block(t, self.request)
        self.assertEqual(first.winner_id, first.participant_1_id)
        self.assertEqual(block['final']['match_id'], first.id)
        self.assertEqual(block['final']['status'], 'completed')
        self.assertEqual(block['champion']['name'],
                         block['final'][block['final']['winner']]['name'])

    def test_every_result_is_there_the_day_after(self):
        from datetime import timedelta
        from django.utils import timezone
        t, organiser, _regs = field(4)
        stage = add_stage(t, 0, 'round_robin', label='League')
        draw(stage, organiser)
        play_out(stage)
        stage.matches.update(completed_at=timezone.now() - timedelta(days=2))
        block = knockout_feed.block(t, self.request)
        self.assertEqual((len(block['results']), block['results_count'],
                          block['results_today'], block['results_today_count']), (6, 6, [], 0))

    def test_a_walkover_places_its_loser_like_any_other_loss(self):
        t, organiser, _regs = field(8)
        stage = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(stage, organiser)
        first = stage.matches.filter(round_number=1).order_by('match_number').first()
        first.winner, first.status = first.participant_1, 'walkover_p1'
        first.save()
        play_out(stage)
        places = knockout_feed.block(t, self.request)['places']
        shared = [p for p in places if p['place'] == 5]
        self.assertEqual(len(shared), 4, [(p['place'], p['name']) for p in places])

    def test_the_match_list_says_who_won_and_prints_no_score_nobody_made(self):
        from rest_framework.test import APIClient
        t, organiser, _regs = field(4)
        stage = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(stage, organiser)
        one, two = stage.matches.filter(round_number=1).order_by('match_number')
        one.winner, one.status = one.participant_2, 'walkover_p2'
        one.save()
        play(two, 2, 1)
        type(two).objects.filter(pk=two.pk).update(
            score_p1=1, penalties_p1=4, penalties_p2=3, winner=two.participant_1)
        live = APIClient().get('/tournament/%s/overlay-feed/' % (t.slug or t.pk)).json()['data']['live']
        rows = {r['match']: r for r in live if r['round'] == 1}
        given, pens = rows[one.match_number], rows[two.match_number]
        self.assertEqual((given['score_now'], given['winner'], given['note'], given['state']),
                         ([], 'away', 'Walkover', 'Walkover'))
        self.assertEqual((pens['score_now'], pens['penalties'], pens['winner'], pens['note']),
                         ([1, 1], [4, 3], 'home', ''))

    def test_a_score_is_empty_until_the_match_starts(self):
        from . import on_air
        t, organiser, _regs = field(4)
        stage = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(stage, organiser)
        m = stage.matches.filter(round_number=1).first()
        labels = knockout_feed.Labels(t.pk)

        def read():
            row = on_air.match_shape(m, self.request, labels, {})
            return row['state'], row['home']['score_now'], row['away']['score_now']
        self.assertEqual(read(), ('Next', '', ''))
        m.status = 'in_progress'
        self.assertEqual(read(), ('Live', 0, 0))
        play(m, 2, 0)
        m.refresh_from_db()
        self.assertEqual(read(), ('Full time', 2, 0))

    def test_a_match_nobody_came_to_has_words_and_no_winner(self):
        from . import results
        t, organiser, _regs = field(4)
        stage = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(stage, organiser)
        results.record_neither(stage.matches.filter(round_number=1).first(), organiser)
        block = knockout_feed.block(t, self.request)
        row = block['rounds'][0]['matches'][0]
        self.assertEqual((row['winner'], row['note']), (None, 'Nobody turned up'))
        self.assertEqual(block['results_today'][0]['note'], 'Nobody turned up')
        self.assertEqual(block['results_today_count'], 1)
        self.assertEqual(block['rounds'][1]['matches'][0]['away']['shown'],
                         'Winner of round 1, match 2')

    def test_a_single_stage_knockout_still_draws_its_bracket(self):
        t, organiser, _regs = field(8)
        knockout = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(knockout, organiser)

        block = knockout_feed.block(t, self.request)

        self.assertEqual(len(block['rounds']), 3)
        self.assertEqual(sum(len(r['matches']) for r in block['rounds']),
                         BracketMatch.objects.filter(stage=knockout).count())
