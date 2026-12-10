"""The auto-confirm counted in halves, for football (inbox 652).

Layo, 10 December 2026, setting up the Challengers Cup: "custom timing should
be mad available and it should be per half anytime its football game". Asked
which "per half" he meant, he chose both: the timer counted in halves now, the
half-time score reported later (inbox 653).

So: one football rule (vent_auth.game_modes.is_football) that the games list,
the tournament page and the stats board all ask; one reader of how long a half
is (game_settings.half_minutes, from the "Half length" game setting the
organiser already writes); one window (options.auto_confirm_window) that the
timer and the bracket's history both read.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.game_modes import is_football
from vent_auth.models import Games
from . import game_settings, options as tournament_options, stage_engine
from .models import BracketEdit, BracketMatch, MatchScore
from .tests import client_for
from .tests_stage_engine import add_stage, draw, field

HALF = [{'label': 'Half length', 'value': '6 minutes', 'shown': True}]


class FootballRuleTests(TestCase):
    def test_football_titles(self):
        for title in ('EA FC 25', 'FC Mobile', 'eFootball 2026', 'FIFA 23', 'EA SPORTS FC 26', 'PES 2021'):
            self.assertTrue(is_football(title), title)

    def test_other_titles(self):
        for title in ('Free Fire', 'Call of Duty: Mobile', 'Tekken 8', 'Fortnite', '', None):
            self.assertFalse(is_football(title), title)

    def test_the_games_list_says_which_are_football(self):
        Games.objects.create(game_title='EA FC 26 Probe')
        Games.objects.create(game_title='Free Fire Probe')
        rows = {g['name']: g for g in self.client.get('/auth/games/').json()['data']['games']}
        self.assertIs(rows['EA FC 26 Probe']['football'], True)
        self.assertIs(rows['Free Fire Probe']['football'], False)


class HalfLengthTests(TestCase):
    def test_labels_that_name_a_half_length(self):
        for label in ('Half length', 'HALF LENGTH', 'Minutes per half', 'Half length (mins)', 'Half-length'):
            self.assertTrue(game_settings.is_half_length(label), label)

    def test_labels_that_do_not(self):
        # Half time is the break, not the length.
        for label in ('Half time', 'Halftime', 'Team rating', 'Match length', '', None):
            self.assertFalse(game_settings.is_half_length(label), label)

    def test_minutes_written_in_a_value(self):
        self.assertEqual(game_settings.minutes_in('6 minutes'), 6)
        self.assertEqual(game_settings.minutes_in('6'), 6)
        self.assertEqual(game_settings.minutes_in(' 9 min '), 9)
        self.assertIsNone(game_settings.minutes_in('six'))
        self.assertIsNone(game_settings.minutes_in('0'))
        self.assertIsNone(game_settings.minutes_in('120'))


class HalvesOptionTests(TestCase):
    def test_clean(self):
        clean = tournament_options.clean
        self.assertEqual(clean({})['auto_confirm_halves'], 0)
        self.assertEqual(clean({'auto_confirm_halves': 1})['auto_confirm_halves'], 1)
        self.assertEqual(clean({'auto_confirm_halves': '2'})['auto_confirm_halves'], 2)
        self.assertEqual(clean({'auto_confirm_halves': 9})['auto_confirm_halves'], 4)
        self.assertEqual(clean({'auto_confirm_halves': -1})['auto_confirm_halves'], 0)


class HalvesTimerTests(TestCase):
    def reported(self, halves, settings=HALF, minutes=0, game='EA FC 26 Probe'):
        t, creator, regs = field(4)
        t.options = tournament_options.clean({'auto_confirm_halves': halves, 'auto_confirm_minutes': minutes})
        t.game_settings = settings
        t.tournament_game = Games.objects.get_or_create(game_title=game)[0]
        t.save(update_fields=['options', 'game_settings', 'tournament_game'])
        stage = add_stage(t, 0, 'single_elimination')
        draw(stage, creator)
        m = stage.matches.filter(round_number=1, participant_2__isnull=False).first()
        res = client_for(m.participant_1.user).post(
            '/tournament/match/%s/report-score/' % m.pk,
            {'score_p1': 2, 'score_p2': 0}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        at = timezone.now() - timedelta(minutes=1)
        MatchScore.objects.filter(match=m).update(submitted_at=at)
        return t, stage, m, at

    def test_one_half_is_the_half_length(self):
        t, stage, m, at = self.reported(1)
        self.assertEqual(tournament_options.auto_confirm_window(m), 6)
        self.assertEqual(stage_engine.sweep_auto_confirms(t, now=at + timedelta(minutes=5)), 0)
        self.assertEqual(stage_engine.sweep_auto_confirms(t, now=at + timedelta(minutes=7)), 1)
        m.refresh_from_db()
        self.assertEqual(m.status, 'completed')
        edit = BracketEdit.objects.get(tournament=t, kind='auto_confirm')
        self.assertEqual((edit.detail['minutes'], edit.detail['halves']), (6, 1))

    def test_two_halves_wait_a_whole_match(self):
        t, stage, m, at = self.reported(2)
        self.assertEqual(stage_engine.sweep_auto_confirms(t, now=at + timedelta(minutes=11)), 0)
        self.assertEqual(stage_engine.sweep_auto_confirms(t, now=at + timedelta(minutes=13)), 1)

    def test_a_stage_played_with_longer_halves_waits_longer(self):
        t, stage, m, at = self.reported(1)
        stage.game_settings = {'all': {'Half length': '9'}}
        stage.save(update_fields=['game_settings'])
        fresh = BracketMatch.objects.select_related('tournament', 'stage').get(pk=m.pk)
        self.assertEqual(tournament_options.auto_confirm_window(fresh), 9)

    def test_no_half_length_confirms_nothing(self):
        # Counted in halves with nothing to count: never on its own, rather
        # than quietly falling back to a minutes value nobody is looking at.
        t, stage, m, at = self.reported(1, settings=[], minutes=15)
        self.assertEqual(tournament_options.auto_confirm_window(m), 0)
        self.assertEqual(stage_engine.sweep_auto_confirms(t, now=at + timedelta(days=1)), 0)

    def test_halves_count_only_on_a_football_game(self):
        # Moved to another game, the tournament uses its minutes.
        t, stage, m, at = self.reported(1, minutes=15, game='Free Fire Probe')
        self.assertEqual(tournament_options.auto_confirm_window(m), 15)

    def test_minutes_when_not_counted_in_halves(self):
        t, stage, m, at = self.reported(0, minutes=15)
        self.assertEqual(tournament_options.auto_confirm_window(m), 15)
        edits = stage_engine.sweep_auto_confirms(t, now=at + timedelta(minutes=16))
        self.assertEqual(edits, 1)
        edit = BracketEdit.objects.get(tournament=t, kind='auto_confirm')
        self.assertNotIn('halves', edit.detail)


class TournamentPageTests(TestCase):
    def test_the_page_says_the_half_length_and_whether_it_is_football(self):
        t, creator, regs = field(2)
        t.game_settings = HALF
        t.save(update_fields=['game_settings'])
        body = client_for(creator).get('/tournament/view-tournament/%s/' % t.tournament_id).json()
        data = body['data'].get('tournament') or body['data']
        self.assertEqual(data['half_minutes'], 6)
        self.assertIn('football', data)
