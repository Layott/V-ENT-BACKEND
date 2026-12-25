"""Brackets 720, runner C: moving a tournament forward and finishing it.

Each test asserts the RIGHT behaviour, so it fails while the fault exists.
"""
from django.db import transaction
from django.test import TestCase

from . import bracket_edit, br_engine, ladder, next_actions, stage_engine
from .models import BRMap, Progression
from .tests import client_for
from .tests_battle_royale import br_stage, enter
from .tests_p3_challenge_ladder import a_ladder
from .tests_progressions import advance, lines
from .tests_stage_engine import add_stage, draw, field, play, play_out


def finished_br():
    """A battle royale of four squads with every map entered."""
    t, creator, regs, stage = br_stage(4, {'lobby_size': 4, 'maps': 1})
    draw(stage, creator)
    enter(BRMap.objects.get(lobby__stage=stage),
          {r: (i + 1, 0) for i, r in enumerate(regs)}, creator)
    stage.refresh_from_db()
    return t, creator, regs, stage


class RunnerC(TestCase):
    def test_k15_a_challenge_ladder_stays_live_after_one_challenge(self):
        t, creator, regs, stage = a_ladder()
        s = {r.seed: r for r in regs}
        play(ladder.challenge(stage, s[3], s[2]), 2, 0)
        t.refresh_from_db()
        self.assertNotEqual(t.status, 'completed',
                            'one challenge ended a ladder that has no end date')

    def test_k16_the_bottom_league_finishing_first_leaves_the_tournament_live(self):
        t, creator, _regs = field(6, 'round_robin')
        table = add_stage(t, 0, 'round_robin', advances=6)
        top = add_stage(t, 1, 'round_robin')
        bottom = add_stage(t, 2, 'round_robin')
        lines(t, [(table, top, 3, {'fire': 'manual'}),
                  (table, bottom, 6, {'place_from': 4, 'fire': 'manual'})])
        draw(table, creator)
        play_out(table)
        line = Progression.objects.get(source=table, target=bottom)
        with transaction.atomic():
            from . import progressions
            progressions.pull(line, creator)
        bottom.refresh_from_db()
        top.refresh_from_db()
        self.assertIsNotNone(bottom.drawn_at)
        self.assertIsNone(top.drawn_at)
        play_out(bottom)
        t.refresh_from_db()
        self.assertNotEqual(t.status, 'completed',
                            'completed while the top league was never drawn')

    def test_k17_a_deleted_last_swiss_round_can_be_paired_again(self):
        t, creator, _regs = field(8, 'swiss')
        stage = add_stage(t, 0, 'swiss')
        draw(stage, creator)
        for m in list(stage.matches.filter(round_number=1)):
            play(m, 2, 0)
        self.assertTrue(stage.matches.filter(round_number=2).exists())
        stage.refresh_from_db()
        with transaction.atomic():
            bracket_edit.delete_round(stage, 2, creator)
        self.assertFalse(stage.matches.filter(round_number=2).exists())
        stage.refresh_from_db()
        said = {}
        for name, door in (
                ('regenerate', lambda: bracket_edit.regenerate_round(stage, 2, creator)),
                ('draw', lambda: stage_engine.draw(stage, creator))):
            try:
                with transaction.atomic():
                    door()
            except Exception as exc:  # the refusal code is what is reported
                said[name] = getattr(exc, 'code', repr(exc))
        self.assertTrue(stage.matches.filter(round_number=2).exists(),
                        'no door pairs round 2 again: %s' % said)

    def test_k17b_workaround_re_entering_a_round_one_result_pairs_it_again(self):
        """Not a suspect: records whether there is a long way round."""
        t, creator, _regs = field(8, 'swiss')
        stage = add_stage(t, 0, 'swiss')
        draw(stage, creator)
        for m in list(stage.matches.filter(round_number=1)):
            play(m, 2, 0)
        stage.refresh_from_db()
        with transaction.atomic():
            bracket_edit.delete_round(stage, 2, creator)
        m = stage.matches.filter(round_number=1).first()
        with transaction.atomic():
            bracket_edit.reopen(m, creator)
        play(m, 2, 0)
        self.assertTrue(stage.matches.filter(round_number=2).exists())

    def test_k31_needs_you_asks_the_organiser_to_finish_a_played_out_br(self):
        t, creator, regs, stage = finished_br()
        self.assertTrue(stage_engine.stage_finished(stage))
        items = next_actions.actions_list(t, creator)
        self.assertTrue(items, 'every map is in and Needs you is empty: %s' % items)

    def test_k32_a_br_finished_by_mistake_can_be_corrected(self):
        t, creator, regs, stage = finished_br()
        with transaction.atomic():
            stage_engine.finish_last_stage(stage, creator)
        stage.refresh_from_db()
        said = {}
        for name, door in (
                ('open it again', lambda: bracket_edit.unadvance(stage, creator)),
                ('edit the map', lambda: enter(
                    BRMap.objects.get(lobby__stage=stage),
                    {r: (4 - i, 0) for i, r in enumerate(regs)}, creator))):
            try:
                with transaction.atomic():
                    door()
                said[name] = 'allowed'
            except Exception as exc:
                said[name] = getattr(exc, 'code', repr(exc))
        self.assertIn('allowed', said.values(), 'no way back after Finish: %s' % said)

    def test_k34_a_closed_stage_that_can_be_opened_again_says_so(self):
        t, creator, _regs = field(8, 'round_robin')
        groups = add_stage(t, 0, 'round_robin', advances=2, groups=2)
        add_stage(t, 1, 'single_elimination')
        draw(groups, creator)
        play_out(groups)
        advance(groups, creator, draw_next=False)
        match = groups.matches.filter(status='completed').first()
        resp = client_for(creator).post(
            '/tournament/%s/matches/%s/reopen/' % (t.tournament_id, match.id), {},
            format='json')
        body = resp.json()
        groups.refresh_from_db()
        with transaction.atomic():
            bracket_edit.unadvance(groups, creator)  # the way through does exist
        self.assertTrue(
            body.get('code') != 'STAGE_CLOSED' or 'open' in str(body.get('message')).lower(),
            'refusal does not say to open the stage again: %s %s' % (resp.status_code, body))
