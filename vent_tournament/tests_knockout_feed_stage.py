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
        self.assertIsNone(block['champion'])

    def test_a_single_stage_knockout_still_draws_its_bracket(self):
        t, organiser, _regs = field(8)
        knockout = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(knockout, organiser)

        block = knockout_feed.block(t, self.request)

        self.assertEqual(len(block['rounds']), 3)
        self.assertEqual(sum(len(r['matches']) for r in block['rounds']),
                         BracketMatch.objects.filter(stage=knockout).count())
