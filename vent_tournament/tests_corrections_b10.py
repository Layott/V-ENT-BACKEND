"""Corrections (build list B10): "one press takes back a result and everything
built on it, naming what it clears; the old result kept in the record with who
changed it."

What would hurt on the day: a wrong semi-final score that cannot come off
because the final was already played; a press that clears more than the screen
said; a correction that leaves no trace of what the result was or who entered it.
"""
from django.test import TestCase

from .models import BracketEdit, BracketMatch, TournamentStaff
from .tests import client_for, make_user
from .tests_bracket_edit import url
from .tests_stage_engine import add_stage, draw, field, play


class TakeItAllBackTests(TestCase):
    def setUp(self):
        self.t, self.creator, self.regs = field(4)
        self.stage = add_stage(self.t, 0, 'single_elimination')
        draw(self.stage, self.creator)
        self.semis = list(self.stage.matches.filter(round_number=1).order_by('match_number'))
        play(self.semis[0], 2, 0)
        play(self.semis[1], 3, 1)
        self.final = self.stage.matches.get(round_number=2)
        play(self.final, 1, 0)
        self.path = url(self.t, 'matches/%d/reopen/' % self.semis[0].id)

    def post(self, body, who=None):
        return client_for(who or self.creator).post(self.path, body, format='json')

    def test_a_plain_press_says_how_much_a_cascade_would_take(self):
        res = self.post({})
        self.assertEqual(res.status_code, 409)
        body = res.json()
        self.assertEqual(body['code'], 'NEXT_MATCH_ALREADY_PLAYED')
        self.assertEqual(body['detail']['built_on'], 1)

    def test_the_preview_names_every_result_it_clears_and_changes_nothing(self):
        res = self.post({'preview': True, 'cascade': True})
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        self.assertTrue(data['cascade'])
        taken = data['results_taken']
        self.assertTrue(any(r['is_final'] for r in taken) or all('is_final' in r for r in taken))
        self.assertEqual([r['match'] for r in taken], [self.semis[0].id, self.final.id])
        self.assertEqual(taken[0]['score'], [2, 0])
        self.assertTrue(taken[0]['winner'])
        self.assertEqual(data['results_cleared'], 2)
        self.final.refresh_from_db()
        self.assertEqual(self.final.status, 'completed')

    def test_one_press_takes_back_the_result_and_everything_built_on_it(self):
        other_side = self.semis[1].winner_id
        res = self.post({'cascade': True})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['results_taken'], 2)
        semi, final, untouched = (BracketMatch.objects.get(pk=m.pk) for m in
                                  (self.semis[0], self.final, self.semis[1]))
        self.assertEqual((semi.status, semi.winner_id), ('scheduled', None))
        self.assertEqual((final.status, final.winner_id), ('scheduled', None))
        # The final waits for the semi again; the other semi's winner stays in it.
        self.assertIn(other_side, (final.participant_1_id, final.participant_2_id))
        self.assertNotIn(semi.participant_1_id, (final.participant_1_id, final.participant_2_id))
        self.assertEqual(untouched.status, 'completed')

    def test_every_result_taken_back_stays_in_the_record_with_who(self):
        self.post({'cascade': True})
        rows = list(BracketEdit.objects.filter(tournament=self.t, kind='reopen').order_by('id'))
        self.assertEqual(len(rows), 2)
        final_row, semi_row = rows
        self.assertEqual(final_row.detail['match'], self.final.id)
        self.assertEqual(final_row.detail['because'], self.semis[0].id)
        self.assertEqual(final_row.detail['was']['score'], [1, 0])
        self.assertEqual(semi_row.detail['was']['score'], [2, 0])
        self.assertNotIn('because', semi_row.detail)
        self.assertEqual(semi_row.user_id, self.creator.user_id)
        listed = client_for(self.creator).get(url(self.t, 'bracket/edits/')).json()['data']['edits']
        self.assertEqual(listed[0]['detail']['was']['score'], [2, 0])

    def test_the_results_desk_may_and_a_stranger_may_not(self):
        desk = make_user(4990001)
        TournamentStaff.objects.create(tournament=self.t, user=desk, permissions=['report'])
        stranger = make_user(4990002)
        self.assertEqual(self.post({'cascade': True}, who=stranger).status_code, 403)
        self.final.refresh_from_db()
        self.assertEqual(self.final.status, 'completed')
        self.assertEqual(self.post({'cascade': True}, who=desk).status_code, 200)

    def test_with_nothing_built_on_it_a_cascade_is_an_ordinary_take_back(self):
        res = client_for(self.creator).post(url(self.t, 'matches/%d/reopen/' % self.final.id),
                                            {'cascade': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['results_taken'], 1)
