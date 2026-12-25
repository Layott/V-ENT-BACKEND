"""A place in the broadcast feed is named only once it is settled (inbox 711).

Found on a real 16 player knockout on 23 December 2026: `knockout.places` was
read from the live standings until `final_position` was written, so with two of
four quarter-finals played the two losers stood in 3rd, and before the third
place match all four quarter-final losers stood in 3rd with the third place
prize beside each name. At the Challengers Cup that put four people on screen
as 3rd hours before the match that decided it.

A row per finishing position, first place first. It keeps its place and prize
from the start and gets a name only when nothing left to play can move it.
"""
import random

from django.test import RequestFactory, TestCase

from . import bracket_presets, knockout_feed, stage_engine
from . import options as opts
from .models import BracketMatch, TournamentPrizeDistribution, TournamentStage
from .tests import gen_bracket
from .tests_p3_schema import preset_stage
from .tests_stage_engine import add_stage, draw, field, play, play_out

SIXTEEN_WITH_THIRD = [1, 2, 3, 4, 5, 5, 5, 5] + [9] * 8


def chalk(match):
    """The better seed wins."""
    if (match.participant_1.seed or 99) < (match.participant_2.seed or 99):
        play(match, 2, 0)
    else:
        play(match, 0, 2)


def upset(match):
    """The worse seed wins."""
    if (match.participant_1.seed or 99) < (match.participant_2.seed or 99):
        play(match, 0, 2)
    else:
        play(match, 2, 0)


def playable(t):
    return (BracketMatch.objects.filter(tournament=t, status='scheduled',
                                        participant_1__isnull=False, participant_2__isnull=False)
            .select_related('participant_1', 'participant_2')
            .order_by('round_number', 'bracket_side', 'match_number'))


def rows_of(t):
    t.refresh_from_db()
    return knockout_feed.places(t, RequestFactory().get('/'))


def settled(rows):
    return sorted((r['place'], r['name']) for r in rows if r['settled'])


def final_places(t):
    from .views_overlay_feed import side_identity
    request = RequestFactory().get('/')
    return sorted((r.final_position, side_identity(r, request)['name'])
                  for r in t.registrations.filter(final_position__isnull=False))


def cup(n=16, third=True, fmt='single_elimination', settings=None):
    t, organiser, regs = field(n, fmt)
    settings = dict(settings or {})
    if third:
        settings['third_place'] = True
    stage = add_stage(t, 0, fmt, settings=settings, label='Knockout')
    draw(stage, organiser)
    for position in (1, 2, 3, 5):
        TournamentPrizeDistribution.objects.create(tournament=t, position=position,
                                                   prize=100 // position, currency='VC')
    return t, organiser, stage, regs


def play_round(t, number, limit=None, how=chalk):
    for m in [m for m in playable(t) if m.round_number == number][:limit]:
        how(m)


def third_match(t):
    final = BracketMatch.objects.get(tournament=t, is_final=True)
    return BracketMatch.objects.select_related('participant_1', 'participant_2').get(
        tournament=t, round_number=final.round_number, is_final=False)


def final_match(t):
    return BracketMatch.objects.select_related('participant_1', 'participant_2').get(
        tournament=t, is_final=True)


class SixteenWithAThirdPlaceMatchTests(TestCase):
    def setUp(self):
        self.t, self.organiser, self.stage, self.regs = cup()

    def test_before_a_match_every_position_is_there_and_nobody_is_named(self):
        rows = rows_of(self.t)
        self.assertEqual([r['place'] for r in rows], SIXTEEN_WITH_THIRD)
        self.assertEqual(settled(rows), [])
        self.assertEqual({(r['name'], r['logo'], r['tag'], r['qualified']) for r in rows},
                         {('', '', '', False)})
        self.assertEqual([r['prize_label'] for r in rows],
                         ['100 VC', '50 VC', '33 VC', ''] + ['5 VC'] * 4 + [''] * 8)
        # Four on fifth share the one prize set for places 5 to 8, as the payout does.
        self.assertEqual([r['prize_shared'] for r in rows[:5]], [False] * 4 + [True])
        self.assertTrue(all('prize' in r for r in rows))

    def test_two_quarter_finals_in_settle_ninth_and_two_fifths_only(self):
        play_round(self.t, 1)
        play_round(self.t, 2, limit=2)
        rows = rows_of(self.t)
        self.assertEqual([r['place'] for r in rows], SIXTEEN_WITH_THIRD)
        self.assertEqual([p for p, _name in settled(rows)], [5, 5] + [9] * 8)
        self.assertEqual([r['settled'] for r in rows[:8]],
                         [False, False, False, False, True, True, False, False])
        self.assertTrue(all(r['name'] for r in rows if r['settled']))
        self.assertFalse(any(r['name'] for r in rows if not r['settled']))

    def test_both_semi_finals_in_leave_the_top_four_open(self):
        for number in (1, 2, 3):
            play_round(self.t, number)
        rows = rows_of(self.t)
        self.assertEqual([r['settled'] for r in rows], [False] * 4 + [True] * 12)
        self.assertEqual([r['place'] for r in rows], SIXTEEN_WITH_THIRD)

    def test_the_third_place_match_then_the_final_settle_the_top(self):
        for number in (1, 2, 3):
            play_round(self.t, number)
        chalk(third_match(self.t))
        rows = rows_of(self.t)
        self.assertEqual([r['settled'] for r in rows[:4]], [False, False, True, True])
        self.assertIsNone(knockout_feed.block(self.t, RequestFactory().get('/'))['champion'])
        chalk(final_match(self.t))
        rows = rows_of(self.t)
        self.assertTrue(all(r['settled'] for r in rows))
        champion = knockout_feed.block(self.t, RequestFactory().get('/'))['champion']
        self.assertEqual(rows[0]['name'], champion['name'])

    def test_the_final_alone_settles_first_and_second(self):
        for number in (1, 2, 3):
            play_round(self.t, number)
        chalk(final_match(self.t))
        rows = rows_of(self.t)
        self.assertEqual([r['settled'] for r in rows[:4]], [True, True, False, False])

    def test_after_the_tournament_the_settled_places_are_the_final_positions(self):
        play_out(self.stage)
        stage_engine.assign_final_positions(self.t)
        rows = rows_of(self.t)
        self.assertEqual(len(rows), 16)
        self.assertEqual(settled(rows), final_places(self.t))


class WithoutAThirdPlaceMatchTests(TestCase):
    def test_both_semi_final_losers_are_third_as_soon_as_they_lose(self):
        t, _organiser, _stage, _regs = cup(third=False)
        for number in (1, 2):
            play_round(t, number)
        play_round(t, 3, limit=1)
        rows = rows_of(t)
        self.assertEqual([r['place'] for r in rows], [1, 2, 3, 3, 5, 5, 5, 5] + [9] * 8)
        self.assertEqual([r['settled'] for r in rows[:4]], [False, False, True, False])
        play_round(t, 3)
        rows = rows_of(t)
        self.assertEqual([r['settled'] for r in rows[:4]], [False, False, True, True])


class NothingIsNamedThatCanStillMoveTests(TestCase):
    """Every name shown mid play must still be there, at that place, when the
    tournament has finished, whoever wins what is left."""

    def walk(self, t, how):
        seen = []
        size = t.registrations.count()
        for _turn in range(200):
            rows = rows_of(t)
            self.assertEqual(len(rows), size)       # a row per entrant, always
            seen.append(settled(rows))
            m = playable(t).first()
            if m is None:
                break
            how(m)
        end = settled(rows_of(t))
        self.assertEqual(end, final_places(t))
        self.assertTrue(end)
        for snapshot in seen:
            self.assertTrue(set(snapshot) <= set(end), sorted(set(snapshot) - set(end)))
        return seen

    def test_a_double_elimination_with_a_reset(self):
        t, _organiser, _stage, _regs = cup(n=8, third=False, fmt='double_elimination',
                                           settings={'grand_final': 'reset'})
        seen = self.walk(t, upset)
        self.assertTrue(any(seen[1:-1]))

    def test_a_knockout_with_byes(self):
        t, _organiser, _stage, _regs = cup(n=11)
        self.walk(t, upset)
        self.assertEqual(len(rows_of(t)), 11)

    def test_a_tournament_without_stages(self):
        t, organiser, _regs = field(8, 'single_elimination')
        t.options = opts.clean({'third_place_match': True})
        t.save(update_fields=['options'])
        gen_bracket(t, organiser, 'registration')
        self.assertEqual([r['place'] for r in rows_of(t)], [1, 2, 3, 4, 5, 5, 5, 5])
        seen = self.walk(t, chalk)
        self.assertEqual([p for p, _n in seen[2]], [5, 5])


class AKnockoutDrawnBeforeItsGroupsFinishTests(TestCase):
    def test_every_seat_has_its_row_before_anybody_is_in_it(self):
        t, organiser, _regs = field(8)
        groups = add_stage(t, 0, 'round_robin', advances=2, groups=2, label='Groups')
        knockout = add_stage(t, 1, 'single_elimination', label='Knockout')
        draw(groups, organiser)
        stage_engine.draw(knockout, organiser, early=True)
        rows = rows_of(t)
        self.assertEqual([r['place'] for r in rows], [1, 2, 3, 3])
        self.assertEqual(settled(rows), [])


class ATableDecidesTests(TestCase):
    def test_a_round_robin_names_nobody_until_it_is_finished(self):
        t, _organiser, regs = field(4)
        league = add_stage(t, 0, 'round_robin', label='League')
        draw(league, _organiser)
        TournamentPrizeDistribution.objects.create(tournament=t, position=1, prize=10, currency='VC')
        play_round(t, 1)
        rows = rows_of(t)
        self.assertEqual([r['place'] for r in rows], [1, 2, 3, 4])
        self.assertEqual(settled(rows), [])
        play_out(league)
        self.assertEqual(TournamentStage.objects.get(pk=league.pk).format, 'round_robin')
        table = stage_engine.standings(league)
        rows = rows_of(t)
        self.assertTrue(all(r['settled'] for r in rows))
        from .views_overlay_feed import side_identity
        names = {r.id: side_identity(r, RequestFactory().get('/'))['name'] for r in regs}
        self.assertEqual([r['name'] for r in rows], [names[x['registration_id']] for x in table])


def coin(seed):
    """Upsets and favourites mixed, the same way every run."""
    rng = random.Random(seed)
    return lambda match: (chalk if rng.random() < 0.5 else upset)(match)


class SeatsFilledAfterARoundTests(NothingIsNamedThatCanStillMoveTests.__base__):
    """A reseeded knockout and a repechage seat people once a round is
    decided, with no winner pointer to follow."""

    walk = NothingIsNamedThatCanStillMoveTests.walk

    def test_a_reseeded_knockout(self):
        for n, third, threshold in ((4, False, 0), (4, True, 0), (8, False, 0), (11, True, 0),
                                    (16, True, 0), (8, False, 2), (11, False, 4)):
            for seed in (1, 2, 3):
                with self.subTest(n=n, third=third, threshold=threshold, seed=seed):
                    settings = {'reseed': True}
                    if threshold:
                        settings['threshold'] = threshold
                    t, _organiser, _stage, _regs = cup(n=n, third=third, settings=settings)
                    # A prize past the field has its own row: not what is counted here.
                    t.prize_distributions.filter(position__gt=n).delete()
                    self.walk(t, coin(seed))

    def test_a_reseeded_semi_final_leaves_its_winner_unplaced(self):
        t, _organiser, _stage, _regs = cup(n=4, third=False, settings={'reseed': True})
        t.prize_distributions.filter(position__gt=4).delete()
        chalk(playable(t).first())
        rows = rows_of(t)
        self.assertEqual([r['place'] for r in rows], [1, 2, 3, 3])
        self.assertEqual([r['settled'] for r in rows], [False, False, True, False])

    def test_a_reseeded_threshold_shares_first_between_its_qualifiers_only(self):
        t, _organiser, stage, _regs = cup(n=8, third=False,
                                          settings={'reseed': True, 'threshold': 2})
        play_out(stage, prefer_lower_seed=False)
        self.assertEqual(sorted(p for p, _n in final_places(t)), [1, 1, 3, 3, 5, 5, 5, 5])

    def test_a_repechage(self):
        for n in bracket_presets.SIZES['repechage']:
            for seed in (1, 2, 3):
                with self.subTest(n=n, seed=seed):
                    stage, _regs = preset_stage(n, 'repechage')
                    self.walk(stage.tournament, coin(seed))


class OtherKnockoutShapesTests(NothingIsNamedThatCanStillMoveTests.__base__):
    walk = NothingIsNamedThatCanStillMoveTests.walk

    def test_every_place_gsl_and_bracket_groups(self):
        for fmt, settings, groups in (('single_elimination', {'every_place': True}, 0),
                                      ('gsl', {}, 2), ('bracket_groups', {}, 2)):
            with self.subTest(fmt=fmt):
                t, organiser, _regs = field(8, fmt)
                stage = add_stage(t, 0, fmt, groups=groups, settings=settings)
                draw(stage, organiser)
                self.walk(t, coin(1))


class AFlatWinnerStaysOnTests(TestCase):
    def test_every_entrant_has_a_row_from_the_start(self):
        t, organiser, _regs = field(5, 'winner_stays_on')
        gen_bracket(t, organiser, 'registration')
        walker = NothingIsNamedThatCanStillMoveTests.walk
        self.assertEqual([r['place'] for r in rows_of(t)], [1, 2, 3, 4, 5])
        walker(self, t, chalk)
