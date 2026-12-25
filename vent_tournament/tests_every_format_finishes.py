"""Every format the bracket engine draws is drawn and played to one champion.

CEO, 23 October 2026: "i need the brackets and formats fully functional before
tomorrow". Each drawable format is drawn at the sizes its catalogue entry accepts,
every match is played with the better seed winning, and the stage is checked: no
match is left open with both sides filled, the stage reads finished, and exactly
one entrant finishes first. Formats scored as a table of points or as a streak
are left out of the bracket checks; see the comment on `BRACKET_FORMATS`.
"""
from django.db import transaction
from django.test import TestCase

from . import bracket_edit, bracket_presets, results, stage_engine
from .models import BracketMatch
from .tests_p3_schema import preset_stage
from .tests_stage_engine import add_stage, draw, field, play, play_out


# (format, sizes it accepts, groups per size). Each size is the catalogue minimum
# or a field that shows the format at work; page_playoff takes exactly four.
#
# Left out on purpose, because they are scored as tables or lobbies rather than
# drawn as a bracket of matches:
#   battle_royale  lobbies scored on placement points and kills, not head to head
#   aggregate_2v2  per-player fixtures decided on total goals across a tie
#   ladder         a points table played over weeks, with no bracket to finish
#   challenge_ladder  every match made by a challenge, open until the stage ends
#                  (tests_p3_challenge_ladder)
# Sizes with byes are in on purpose (6 and 12 in a knockout, odd counts where
# the format takes them): a bye with nobody in it is a dead match, and a dead
# match that never told the match it feeds is how a compass draw of 12 stalled.
BRACKET_FORMATS = (
    ('single_elimination', (4, 6, 8, 12), 0),
    ('double_elimination', (4, 6, 8, 12), 0),
    ('round_robin', (4, 5, 8), 0),
    ('league', (4, 5, 8), 0),
    ('swiss', (4, 5, 8), 0),
    # P3 W3a: four pots of four, two opponents from each.
    ('league_phase', (16,), 0),
    ('gsl', (8, 16), 0),
    # Groups of four, so 8 is two groups and 16 is four.
    ('bracket_groups', (8, 16), 'groups_of_four'),
    ('stepladder', (4, 5, 8), 0),
    ('page_playoff', (4,), 0),
    ('winner_stays_on', (4, 5, 8), 0),
)


class EveryFormatFinishesTests(TestCase):
    def assert_champion(self, stage):
        open_ = stage.matches.filter(status='scheduled', participant_1__isnull=False,
                                     participant_2__isnull=False)
        self.assertFalse(open_.exists(), 'a match is still open with both sides filled')
        left = [(m.round_number, m.match_number, m.status, m.participant_1_id, m.participant_2_id)
                for m in stage.matches.exclude(status__in=stage_engine.TERMINAL)]
        self.assertTrue(stage_engine.stage_finished(stage),
                        'the stage does not read finished; open %s' % left)
        # A group stage has a first in every group, so one first per group.
        firsts = {}
        for r in stage_engine.standings(stage):
            if r['rank'] == 1:
                firsts.setdefault(r.get('group'), []).append(r['seed'])
        self.assertTrue(firsts, 'nobody finishes first')
        for group, seeds in firsts.items():
            self.assertEqual(len(seeds), 1, 'group %s: first place is shared by seeds %s'
                             % (group, seeds))

    def test_every_bracket_format_at_every_size_it_accepts(self):
        for fmt, sizes, groups in BRACKET_FORMATS:
            for n in sizes:
                with self.subTest(fmt=fmt, n=n):
                    t, creator, _regs = field(n)
                    stage = add_stage(t, 0, fmt, groups=n // 4 if groups else 0)
                    draw(stage, creator)
                    stage.refresh_from_db()
                    play_out(stage)
                    stage.refresh_from_db()
                    self.assert_champion(stage)

    def test_every_custom_bracket_preset_at_every_size_it_accepts(self):
        for preset, build in bracket_presets.PRESETS.items():
            for n in bracket_presets.SIZES[preset]:
                with self.subTest(fmt='custom_bracket', preset=preset, n=n):
                    stage, _regs = preset_stage(n, preset)
                    play_out(stage)
                    stage.refresh_from_db()
                    self.assert_champion(stage)


# "Neither side turned up" (brackets 720, B3). (format, preset, sizes, settings,
# groups). Every knockout shape a neither can be recorded in.
NEITHER = (
    ('single_elimination', None, (4, 6, 8), {}, 0),
    ('single_elimination', None, (8,), {'third_place': True}, 0),
    ('double_elimination', None, (4, 6, 8), {}, 0),
    ('double_elimination', None, (4, 6, 8), {'grand_final': 'reset'}, 0),
    ('stepladder', None, (4, 5), {}, 0),
    ('page_playoff', None, (4,), {}, 0),
    ('gsl', None, (8,), {}, 0),
    ('custom_bracket', 'shaughnessy', (4,), {}, 0),
    ('custom_bracket', 'afl_final_eight', (8,), {}, 0),
    ('custom_bracket', 'compass', (8, 12), {}, 0),
    ('custom_bracket', 'feed_in_consolation', (8,), {}, 0),
    ('custom_bracket', 'repechage', (8, 12, 16), {}, 0),
    ('custom_bracket', 'triple_elimination', (4, 6), {}, 0),
)

# Taking it off again is compared on the whole bracket, double elimination up
# to sixteen.
TAKEN_OFF = NEITHER + (
    ('double_elimination', None, (5, 12, 16), {}, 0),
    ('double_elimination', None, (5, 12, 16), {'grand_final': 'reset'}, 0),
)


def neither_cases(table):
    for fmt, preset, sizes, settings, groups in table:
        for n in sizes:
            yield fmt, n, dict(settings, **({'preset': preset} if preset else {})), groups


def drawn(fmt, n, settings, groups=0):
    t, creator, regs = field(n)
    stage = add_stage(t, 0, fmt, groups=groups, settings=settings)
    draw(stage, creator)
    stage.refresh_from_db()
    return t, creator, stage


def next_open(stage):
    return (stage.matches.filter(status='scheduled', participant_1__isnull=False,
                                 participant_2__isnull=False)
            .order_by('round_number', 'bracket_side', 'match_number').first())


def neither(match, user):
    with transaction.atomic():
        results.record_neither(BracketMatch.objects.select_for_update().get(pk=match.pk), user)


def shape(stage):
    return {m.pk: (m.bracket_side, m.round_number, m.match_number, m.participant_1_id,
                   m.participant_2_id, m.winner_id, m.status, m.forfeit_reason)
            for m in stage.matches.all()}


def better_seed_wins(match):
    a, b = match.participant_1.seed, match.participant_2.seed
    play(match, 2 if a < b else 0, 0 if a < b else 2)


class NeitherTurnedUpTests(TestCase):
    def play_with(self, stage, creator, wants):
        """Play to the end, recording "neither" on the matches `wants` picks
        out of those that may have it. Returns how many could have had it."""
        seen = 0
        for _ in range(200):
            match = next_open(stage)
            if match is None:
                return seen
            if results.neither_refusal(match) is None:
                seen += 1
                if wants(seen):
                    neither(match, creator)
                    continue
            better_seed_wins(match)
        self.fail('never finished')

    def assert_over(self, t, stage):
        stuck = [(m.bracket_side, m.round_number, m.match_number, m.status,
                  m.participant_1_id, m.participant_2_id)
                 for m in stage.matches.exclude(status__in=stage_engine.TERMINAL)]
        self.assertEqual(stuck, [])
        t.refresh_from_db()
        self.assertEqual(t.status, 'completed')
        absent = results.never_came(list(stage.matches.all()))
        placed = dict(t.registrations.exclude(final_position=None)
                      .values_list('id', 'final_position'))
        self.assertEqual(set(placed) & absent, set(), 'somebody who never came has a place')
        if stage.format != 'gsl':
            self.assertLessEqual(list(placed.values()).count(1), 1)

    def test_neither_on_any_one_match_still_finishes(self):
        for fmt, n, settings, groups in neither_cases(NEITHER):
            k = 0
            while True:
                k += 1
                with self.subTest(fmt=fmt, n=n, settings=settings, nth=k):
                    t, creator, stage = drawn(fmt, n, settings, n // 4 if fmt == 'gsl' else groups)
                    seen = self.play_with(stage, creator, lambda i, k=k: i == k)
                    self.assert_over(t, stage)
                if seen < k:
                    break

    def test_neither_wherever_it_may_be_still_finishes(self):
        for fmt, n, settings, groups in neither_cases(NEITHER):
            with self.subTest(fmt=fmt, n=n, settings=settings):
                t, creator, stage = drawn(fmt, n, settings, n // 4 if fmt == 'gsl' else groups)
                self.play_with(stage, creator, lambda i: True)
                self.assert_over(t, stage)

    def test_taking_it_off_puts_the_whole_bracket_back(self):
        for fmt, n, settings, groups in neither_cases(TAKEN_OFF):
            with self.subTest(fmt=fmt, n=n, settings=settings):
                t, creator, stage = drawn(fmt, n, settings, n // 4 if fmt == 'gsl' else groups)
                for _ in range(200):
                    match = next_open(stage)
                    if match is None:
                        break
                    if results.neither_refusal(match) is None:
                        before = shape(stage)
                        neither(match, creator)
                        with transaction.atomic():
                            bracket_edit.reopen(BracketMatch.objects.get(pk=match.pk), creator)
                        self.assertEqual(shape(stage), before,
                                         'taking off %s %s.%s' % (match.bracket_side,
                                                                  match.round_number,
                                                                  match.match_number))
                        match = BracketMatch.objects.get(pk=match.pk)
                    better_seed_wins(match)
