"""The overlay feed's `live` list: playing now, then up next, then just played.

Challengers Cup gap list, 3 December 2026 (V-ENT inbox 606): the list was one
query ordered by the status word and cut at eight. 'completed' sorts before
'in_progress', so on a 64 player knockout with five stations, once eight
results were in, the match being played vanished from every graphic reading
`live`. Proven before the fix with sixteen entrants, eight results and one
match in progress: eight rows, all 'completed'.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import BracketMatch
from .tests import gen_bracket
from .tests_stage_engine import field, play
from .views_overlay_feed import LIVE_ROWS, live_matches_for


def _feed(t):
    body = APIClient().get('/tournament/%s/overlay-feed/' % (t.slug or t.tournament_id)).json()
    return body['data']['live']


class LiveListTests(TestCase):
    def setUp(self):
        self.t, creator, _regs = field(16)
        gen_bracket(self.t, creator, 'registration')
        self.first = list(BracketMatch.objects.filter(tournament=self.t, round_number=1)
                          .order_by('match_number'))
        self.assertEqual(len(self.first), 8)

    def test_a_match_in_progress_survives_eight_results(self):
        for m in self.first:
            play(m, 2, 1)
        nxt = BracketMatch.objects.filter(tournament=self.t, round_number=2).order_by('match_number').first()
        BracketMatch.objects.filter(pk=nxt.pk).update(status='in_progress', score_p1=1)

        live = _feed(self.t)
        self.assertEqual(len(live), LIVE_ROWS)
        self.assertEqual(live[0]['status'], 'in_progress')
        self.assertEqual((live[0]['round'], live[0]['match']), (2, nxt.match_number))
        self.assertEqual(live[0]['score'], [1, 0])

    def test_every_match_in_progress_comes_before_anything_else(self):
        # Five stations at once, as at Gemini.
        for m in self.first[:5]:
            BracketMatch.objects.filter(pk=m.pk).update(status='in_progress')
        statuses = [row['status'] for row in _feed(self.t)]
        self.assertEqual(statuses[:5], ['in_progress'] * 5)
        self.assertNotIn('in_progress', statuses[5:])

    def test_up_next_follows_the_running_order_not_the_draw(self):
        # The organiser plays match 8 first and match 1 last.
        for position, m in enumerate(reversed(self.first), start=1):
            BracketMatch.objects.filter(pk=m.pk).update(running_order=position)
        rows = live_matches_for(self.t)
        firsts = [m.match_number for m in rows if m.round_number == 1]
        self.assertEqual(firsts, [8, 7, 6, 5, 4, 3, 2, 1])

    def test_latest_results_fill_what_is_left_newest_first(self):
        now = timezone.now()
        for m in self.first:
            play(m, 2, 0)
        # Recorded in a known order: match 3 last of all.
        for offset, m in enumerate(self.first):
            stamp = now - timedelta(minutes=10 - offset)
            if m.match_number == 3:
                stamp = now
            BracketMatch.objects.filter(pk=m.pk).update(completed_at=stamp)
        rows = live_matches_for(self.t)
        upcoming = [m for m in rows if m.status == 'scheduled']
        done = [m for m in rows if m.status == 'completed']
        # Four quarter-finals, two semis, the final: 7 to come, 1 result fits.
        self.assertEqual(len(upcoming), 7)
        self.assertEqual([m.match_number for m in done], [3])
        self.assertEqual(rows[-1].status, 'completed')

    def test_a_match_nobody_came_to_is_listed_and_a_free_pass_is_not(self):
        for m in self.first[2:]:
            play(m, 2, 0)
        missed, free = self.first[:2]
        now = timezone.now()
        BracketMatch.objects.filter(pk=missed.pk).update(status='bye', forfeit_reason='both_no_show', completed_at=now)
        BracketMatch.objects.filter(pk=free.pk).update(
            status='bye', participant_2=None, completed_at=now + timedelta(minutes=1))
        ids = [m.pk for m in live_matches_for(self.t, limit=30)]
        self.assertIn(missed.pk, ids)
        self.assertNotIn(free.pk, ids)
        row = next(r for r in _feed(self.t) if (r['round'], r['match']) == (1, missed.match_number))
        self.assertEqual(row['state'], 'Nobody turned up')

    def test_the_schedule_order_is_one_answer(self):
        """The running order screen, the export, the fixture list and `live`
        read the same constant, so the desk and the stream agree."""
        import inspect
        from . import views_export, views_overlay_feed, views_running_order
        for module in (views_export, views_overlay_feed, views_running_order):
            source = inspect.getsource(module)
            self.assertNotIn("'day', 'running_order', 'round_number'", source, module.__name__)
            self.assertIn('BracketMatch.SCHEDULE_ORDER', source, module.__name__)
