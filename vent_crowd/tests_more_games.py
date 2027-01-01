"""Penalty shoot-out, higher or lower, the sprint, the live numbers, the
organiser's options and the admin switches (inbox 769 to 775)."""
import json
from datetime import timedelta

from django.utils import timezone

from vent_auth.models import AdminSetting, Users

from . import engine, switch
from .models import CrowdGame, CrowdShow
from .tests_engine import QUESTIONS, Base


class PenaltyTests(Base):
    def setUp(self):
        super().setUp()
        self.show.teams = ['Red', 'Gold']
        self.show.save()

    def kick(self, game, aims, dives):
        """Play one round. `aims` and `dives` are the picks of each side in order."""
        game = self.opened(game)
        side = engine.shooter(game.step)
        for team, picks in ((side, aims), (1 - side, dives)):
            for player, pick in zip(self.show.players.filter(team=team), picks):
                engine.answer(game, player, game.step, pick, self.now)
        before = json.dumps(engine.public_game(game, self.now), default=str)
        self.assertNotIn('"aim"', before)
        game = engine.reveal(game, self.now)
        self.now += timedelta(seconds=30)
        return game

    def test_most_votes_decide_and_each_person_is_scored_on_their_own_pick(self):
        self.people(6, teams=True)
        game = self.kick(self.game('penalty', {'kicks': 2}), [0, 0, 2], [2, 2, 0])
        kick = engine.public_game(game)['kick']
        self.assertEqual((kick['result']['shot'], kick['result']['dive']), (0, 2))
        self.assertEqual((kick['before'], kick['goals']), ([0, 0], [1, 0]))
        got = {a.player.nickname: a.correct for a in game.answers.select_related('player')}
        # Shooters beat the keeper's dive; keepers had to read the shot.
        self.assertEqual([got['Player %d' % i] for i in (0, 2, 4)], [True, True, False])
        self.assertEqual([got['Player %d' % i] for i in (1, 3, 5)], [False, False, True])
        game = self.kick(game, [1, 1, 1], [1, 1, 1])
        game = engine.finish(game, self.now)
        self.assertEqual((game.result['goals'], game.result['winner_name']), ([1, 0], 'Red'))

    def test_a_level_score_goes_on_two_kicks_at_a_time(self):
        self.people(2, teams=True)
        game = self.game('penalty', {'kicks': 2})
        for _ in range(2):
            game = self.kick(game, [0], [0])
        self.assertEqual(engine.steps_in(game), 4)
        game = self.kick(game, [0], [1])
        game = self.kick(game, [0], [0])
        self.assertEqual(engine.steps_in(game), 4)
        self.refused('CROWD_NO_MORE', engine.open_step, game, self.now)

    def test_nobody_answering_still_gives_a_kick(self):
        self.people(2, teams=True)
        game = self.kick(self.game('penalty', {'kicks': 2}), [], [])
        self.assertIn(game.hidden['kicks'][0]['shot'], (0, 1, 2))


class HigherLowerTests(Base):
    def test_every_deal_has_a_right_answer(self):
        for _ in range(300):
            deck = engine._deal(21)
            self.assertEqual(len({(c['r'], c['s']) for c in deck}), 21)
            self.assertTrue(all(a['r'] != b['r'] for a, b in zip(deck, deck[1:])))

    def test_a_run_pays_more_and_the_next_card_never_leaves_early(self):
        ada, ben = self.people(2)
        game = self.game('higher_lower', {'cards': 3})
        for step in (1, 2, 3):
            game = self.opened(game)
            right = engine._call(game, step)
            engine.answer(game, ada, step, right, self.now)
            engine.answer(game, ben, step, right if step != 2 else 1 - right, self.now)
            shown = engine.public_game(game, self.now)
            self.assertIsNone(shown['cards']['next'])
            self.assertIsNone(shown['cards']['answer'])
            self.assertNotIn('deck', json.dumps(shown, default=str))
            self.assertEqual(len(shown['cards']['seen']), step - 1)
            game = engine.reveal(game, self.now)
            self.assertEqual(engine.public_game(game, self.now)['cards']['answer'], right)
            self.now += timedelta(seconds=30)
        rows = engine.finish(game, self.now).result['standings']
        self.assertEqual([(r['name'], r['points']) for r in rows],
                         [('Player 0', 1200), ('Player 1', 400)])


class SprintTests(Base):
    def test_first_over_the_line_ends_it(self):
        ada, ben = self.people(2)
        game = self.opened(self.game('sprint', {'goal': 50}))
        self.now = game.opens_at + timedelta(seconds=6)
        engine.taps(game, ben, 40, self.now)
        self.assertEqual(engine.taps(game, ada, 70, self.now), 50)
        game.refresh_from_db()
        self.assertEqual(game.closes_at, self.now)
        later = self.now + timedelta(milliseconds=500)
        engine.taps(game, ben, 50, later)
        rows = engine.finish(game, later).result['standings']
        self.assertEqual([r['name'] for r in rows], ['Player 0', 'Player 1'])


class LiveTests(Base):
    def test_the_rope_names_the_hardest_and_the_weakest_on_each_side(self):
        self.show.teams = ['Red', 'Gold']
        self.show.save()
        people = self.people(14, teams=True)
        game = self.opened(self.game('tug_of_war', {}))
        self.now = game.opens_at + timedelta(seconds=4)
        for i, player in enumerate(people):
            engine.taps(game, player, 4 + i * 2, self.now)
        red = engine.live(game, self.now)['sides'][0]
        self.assertEqual([r['taps'] for r in red['top']], [28, 24, 20, 16, 12])
        self.assertEqual((red['least']['name'], red['least']['taps']), ('Player 0', 4))
        self.assertEqual(red['top'][0]['rate'], 7)
        self.assertEqual(red['rate'], 4)
        # Somebody who stops tapping stops moving.
        still = engine.live(game, self.now + timedelta(seconds=3))['sides'][0]
        self.assertEqual(still['top'][0]['rate'], 0)
        self.show.show_last = False
        self.show.save()
        game.refresh_from_db()
        game.show.refresh_from_db()
        self.assertIsNone(engine.live(game, self.now)['sides'][0]['least'])

    def test_questions_say_how_many_are_in_and_never_what_they_chose(self):
        ada, _ = self.people(2)
        game = self.opened(self.game('trivia', {'questions': QUESTIONS}))
        engine.answer(game, ada, 1, 1, self.now)
        shown = engine.public_game(game, self.now)
        self.assertEqual(shown['live'], {'answered': 1, 'players': 2, 'latest': 'Player 0'})
        self.assertNotIn('counts', shown)


class OptionTests(Base):
    def setUp(self):
        super().setUp()
        self.show.teams = ['Red', 'Gold', 'Green']
        self.show.save()

    def test_random_sides_stay_even(self):
        self.show.grouping = CrowdShow.RANDOM
        self.show.save()
        self.people(20)
        self.assertEqual(sorted(engine.side_sizes(self.show)), [6, 7, 7])

    def test_a_side_that_runs_away_closes_until_the_others_catch_up(self):
        for i in range(3):
            engine.join(self.show, 'Red %d' % i, team=0)
        self.refused('CROWD_SIDE_FULL', engine.join, self.show, 'Red 4', team=0)
        engine.join(self.show, 'Gold', team=1)
        engine.join(self.show, 'Green', team=2)
        engine.join(self.show, 'Red 4', team=0)

    def test_the_host_places_people_and_nobody_is_left_out_at_the_start(self):
        self.show.teams, self.show.grouping = ['Red', 'Gold'], CrowdShow.PLACED
        self.show.save()
        people = self.people(5)
        self.assertEqual({p.team for p in people}, {None})
        engine.place(self.show, people[0], 1)
        self.refused('CROWD_PICK_TEAM', engine.place, self.show, people[1], 2)
        game = engine.open_step(self.game('tug_of_war', {}), self.now)
        self.assertEqual(sorted(engine.side_sizes(self.show)), [2, 3])
        people[0].refresh_from_db()
        self.assertEqual(people[0].team, 1)
        self.refused('CROWD_OTHER_RUNNING', engine.place, self.show, people[1], 0)
        self.assertEqual(game.stage, CrowdGame.STEP)

    def test_a_hidden_name_is_nowhere_on_the_screen(self):
        self.show.teams, self.show.hide_names = [], True
        self.show.save()
        ada, _ = engine.join(self.show, 'Adaeze')
        engine.join(self.show, 'Benedict')
        game = self.opened(self.game('trivia', {'questions': QUESTIONS}))
        engine.answer(game, ada, 1, 1, self.now)
        seen = [engine.public_game(game, self.now)]
        game = engine.reveal(game, self.now)
        seen.append(engine.public_game(game, self.now))
        seen.append(engine.public_game(engine.finish(game, self.now), self.now))
        wheel = engine.open_step(self.game('wheel', {'source': 'players'}), self.now)
        seen.append(engine.public_game(wheel, self.now))
        text = json.dumps(seen, default=str)
        self.assertIn('Player 1', text)
        self.assertNotIn('Adaeze', text)
        self.assertNotIn('Benedict', text)


class SwitchTests(Base):
    def test_off_until_turned_on_and_the_last_two_need_the_first(self):
        for flag in (switch.GAMES, switch.PAID, switch.DRAWS):
            self.refused('CROWD_OFF', switch.require, self.host, flag)
            self.refused('CROWD_OFF', switch.require, None, flag)
        AdminSetting.put('feature_flags', crowd_paid_enabled=True)
        self.refused('CROWD_OFF', switch.require, self.host, switch.PAID)
        AdminSetting.put('feature_flags', crowd_games_enabled=True)
        switch.require(self.host, switch.PAID)
        switch.require(None)
        self.refused('CROWD_OFF', switch.require, self.host, switch.DRAWS)

    def test_an_admin_can_test_it_while_it_is_off(self):
        admin = Users.objects.create(username='boss', email='boss@example.com', is_staff=True,
                                     admin_role='super_admin',
                                     login_session_2fa_at=timezone.now())
        switch.require(admin, switch.DRAWS)
        admin.login_session_2fa_at = None
        self.refused('CROWD_OFF', switch.require, admin, switch.GAMES)
