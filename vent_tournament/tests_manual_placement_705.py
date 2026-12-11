"""Placing the ones coming through by hand (inbox 705).

CEO, 11 December 2026, on the Challengers Cup's stage editor: "For how the ones
coming are placed, can't we make it that manual placement is an option?"

The organiser sees the knockout's first round before anything is drawn, trades
any two people's places, and sends them in that order. What this holds: the
pairs the preview shows are the pairs the draw makes, after a trade too, on
both doors that send (Advance, and the press on a link that waits for it).
"""
from django.db import transaction
from django.test import TestCase

from . import stage_engine
from .models import Progression
from .services import bracket
from .tests import client_for
from .tests_progressions import lines
from .tests_stage_engine import add_stage, draw, field, play_out


def round_one(stage):
    stage.refresh_from_db()
    return [[m.participant_1_id, m.participant_2_id] for m in
            stage.matches.filter(bracket_side='winners', round_number=1).order_by('match_number')]


def ids(pairs):
    return [[side['registration_id'] if side else None for side in pair] for pair in pairs]


def traded(values, a, b):
    return [b if v == a else a if v == b else v for v in values]


class FirstRoundPairsTests(TestCase):
    def test_seated_as_the_generators_seat_them(self):
        self.assertEqual(bracket.first_round_pairs([1, 2, 3, 4]), [[1, 4], [2, 3]])
        # Six in a bracket of eight: the two best seeds get the byes.
        self.assertEqual(bracket.first_round_pairs([1, 2, 3, 4, 5, 6]),
                         [[1, None], [4, 5], [2, None], [3, 6]])


class Placed(TestCase):
    fire = 'manual'
    placement = 'manual'

    def setUp(self):
        self.t, self.creator, self.regs = field(16, 'round_robin')
        self.groups = add_stage(self.t, 0, 'round_robin', advances=2, groups=4)
        self.ko = add_stage(self.t, 1, 'single_elimination', placement=self.placement)
        lines(self.t, [(self.groups, self.ko, 2, {'fire': self.fire})])
        draw(self.groups, self.creator)
        play_out(self.groups)
        self.api = client_for(self.creator)
        self.base = '/tournament/%s/stages/%d/' % (self.t.slug, self.groups.id)

    def preview_line(self):
        res = self.api.get(self.base + 'advance/preview/')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()['data']['lines'][0]

    def close(self):
        with transaction.atomic():
            stage_engine.advance(self.groups, self.creator)


class SendWhenPressedTests(Placed):
    """The Cup's own shape: the groups close, the link waits for the press."""

    def test_the_pairs_shown_are_the_pairs_drawn_after_a_trade(self):
        self.close()
        line = self.preview_line()
        order = [r['registration_id'] for r in line['rows']]
        pairs = ids(line['pairs'])
        self.assertEqual(len(pairs), 4)
        self.assertEqual(sorted(i for p in pairs for i in p), sorted(order))
        # The first match's first side trades with the last match's second,
        # the way the screen trades two names.
        a, b = pairs[0][0], pairs[-1][1]
        res = self.api.post(self.base + 'lines/%d/pull/' % line['id'],
                            {'order': traded(order, a, b)}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(round_one(self.ko), [traded(p, a, b) for p in pairs])

    def test_no_order_draws_the_pairs_shown(self):
        self.close()
        line = self.preview_line()
        res = self.api.post(self.base + 'lines/%d/pull/' % line['id'], {}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(round_one(self.ko), ids(line['pairs']))

    def test_an_order_from_outside_or_twice_is_refused_and_nothing_moves(self):
        self.close()
        line = self.preview_line()
        order = [r['registration_id'] for r in line['rows']]
        url = self.base + 'lines/%d/pull/' % line['id']
        not_list = self.api.post(url, {'order': 'first'}, format='json')
        self.assertEqual((not_list.status_code, not_list.json()['code']), (400, 'VALIDATION_FAILED'))
        outsider = self.api.post(url, {'order': order[:-1] + [99999999]}, format='json')
        self.assertEqual(outsider.json()['code'], 'NOT_IN_THIS_STAGE')
        twice = self.api.post(url, {'order': order[:-1] + [order[0]]}, format='json')
        self.assertEqual(twice.json()['code'], 'DUPLICATE_IN_ORDER')
        self.ko.refresh_from_db()
        self.assertIsNone(self.ko.drawn_at)
        self.assertIsNone(Progression.objects.get(pk=line['id']).fired_at)

    def test_an_order_that_is_not_numbers_is_refused_not_a_500(self):
        # Found in review: int("abc") and int(None) reached the screen as 500s.
        self.close()
        line = self.preview_line()
        url = self.base + 'lines/%d/pull/' % line['id']
        for bad in (['abc'], [None]):
            res = self.api.post(url, {'order': bad}, format='json')
            self.assertEqual((res.status_code, res.json()['code']), (400, 'NOT_A_NUMBER'), bad)
        self.ko.refresh_from_db()
        self.assertIsNone(self.ko.drawn_at)

    def test_no_pairs_once_sent(self):
        self.close()
        line = self.preview_line()
        self.api.post(self.base + 'lines/%d/pull/' % line['id'], {}, format='json')
        self.assertIsNone(self.preview_line()['pairs'])


class AdvanceTests(Placed):
    """A link that sends on Advance takes the same order the same way."""
    fire = 'after_preview'

    def test_advance_draws_the_traded_pairs(self):
        line = self.preview_line()
        order = [r['registration_id'] for r in line['rows']]
        pairs = ids(line['pairs'])
        a, b = pairs[1][0], pairs[2][1]
        res = self.api.post(self.base + 'advance/', {'order': traded(order, a, b)}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(round_one(self.ko), [traded(p, a, b) for p in pairs])

    def test_advance_refuses_an_order_that_is_not_numbers(self):
        res = self.api.post(self.base + 'advance/', {'order': ['abc']}, format='json')
        self.assertEqual((res.status_code, res.json()['code']), (400, 'NOT_A_NUMBER'))
        self.ko.refresh_from_db()
        self.assertIsNone(self.ko.drawn_at)


class RandomHasNoPairsTests(Placed):
    placement = 'random'

    def test_random_shows_no_pairs(self):
        self.close()
        self.assertIsNone(self.preview_line()['pairs'])


class TableHasNoPairsTests(TestCase):
    def test_a_league_target_shows_no_pairs(self):
        t, creator, _regs = field(8, 'round_robin')
        groups = add_stage(t, 0, 'round_robin', advances=2, groups=2)
        table = add_stage(t, 1, 'round_robin', placement='manual')
        lines(t, [(groups, table, 2, {'fire': 'manual'})])
        draw(groups, creator)
        play_out(groups)
        res = client_for(creator).get('/tournament/%s/stages/%d/advance/preview/' % (t.slug, groups.id))
        self.assertIsNone(res.json()['data']['lines'][0]['pairs'])
