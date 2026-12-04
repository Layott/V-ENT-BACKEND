"""Division 2, in detail (build list B12, inbox 608-11).

Layo, 3 December 2026: "organizers should be able to do this and in much
detail also." The Challengers Cup sends places 1 to 8 of its knockout to the
Division 2 tournament. A knockout shares its places (two thirds, four fifths),
so this proves the feed that already exists takes exactly those eight, registers
them in Division 2 with the place they earned, and that the broadcast's places
list marks those eight qualified and nobody else.
"""
from django.db import transaction
from django.test import RequestFactory, TestCase

from . import feeds, knockout_feed, stage_engine
from .models import Progression, TournamentRegistration
from .tests import make_tournament
from .tests_stage_engine import add_stage, draw, field, play_out


def cup_and_division_two(fire='on_close'):
    cup, organiser, regs = field(16, 'single_elimination')
    cup_stage = add_stage(cup, 0, 'single_elimination', label='Challengers Cup')
    division_two = make_tournament(organiser, bracket_type='single_elimination')
    d2_stage = add_stage(division_two, 0, 'single_elimination', label='Division 2')
    line = feeds.create(d2_stage, cup_stage, organiser, place_from=1, place_to=8, fire=fire)
    return cup, cup_stage, division_two, line, organiser, regs


class DivisionTwoTests(TestCase):
    def test_places_one_to_eight_of_a_knockout_go_to_division_two(self):
        cup, cup_stage, division_two, line, organiser, _regs = cup_and_division_two()
        draw(cup_stage, organiser)
        play_out(cup_stage)
        cup.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(cup.status, 'completed')
        self.assertIsNotNone(line.fired_at)

        standings = stage_engine.standings(cup_stage)
        top_eight = [r for r in standings if r['rank'] and r['rank'] <= 5]
        # Champion, runner up, two semi-final losers, four quarter-final losers.
        self.assertEqual(sorted(r['rank'] for r in top_eight), [1, 2, 3, 3, 5, 5, 5, 5])

        made = list(TournamentRegistration.objects.filter(tournament=division_two,
                                                          qualified_via=line))
        self.assertEqual(len(made), 8)
        want_users = {TournamentRegistration.objects.get(pk=r['registration_id']).user_id
                      for r in top_eight}
        self.assertEqual({m.user_id for m in made}, want_users)
        # Nobody from places 9 to 16.
        ninth_down = {TournamentRegistration.objects.get(pk=r['registration_id']).user_id
                      for r in standings if r['rank'] and r['rank'] > 5}
        self.assertFalse(ninth_down & {m.user_id for m in made})
        # Each carries the place it earned, shared places as shared: the two
        # semi-final losers are both third, the four quarter-final losers fifth.
        self.assertEqual(sorted(m.source_place for m in made), [1, 2, 3, 3, 5, 5, 5, 5])

    def test_the_broadcast_marks_the_eight_qualified_and_nobody_else(self):
        cup, cup_stage, _d2, line, organiser, _regs = cup_and_division_two(fire='manual')
        draw(cup_stage, organiser)
        play_out(cup_stage)
        request = RequestFactory().get('/')
        rows = knockout_feed.places(cup, request)
        self.assertEqual(len(rows), 16)
        qualified = [r for r in rows if r['qualified']]
        self.assertEqual(len(qualified), 8)
        self.assertTrue(all(r['place'] <= 5 for r in qualified))
        self.assertFalse(any(r['qualified'] for r in rows if r['place'] > 5))

    def test_the_organiser_sends_by_hand_when_the_line_says_so(self):
        cup, cup_stage, division_two, line, organiser, _regs = cup_and_division_two(fire='manual')
        draw(cup_stage, organiser)
        play_out(cup_stage)
        line.refresh_from_db()
        self.assertIsNone(line.fired_at)
        self.assertEqual(TournamentRegistration.objects.filter(
            tournament=division_two, qualified_via=line).count(), 0)
        from . import progressions
        with transaction.atomic():
            progressions.pull(Progression.objects.get(pk=line.pk), organiser)
        self.assertEqual(TournamentRegistration.objects.filter(
            tournament=division_two, qualified_via=line).count(), 8)
