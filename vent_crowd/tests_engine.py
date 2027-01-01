import json
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Users

from . import engine, kinds
from .kinds import CrowdError
from .models import CrowdGame, CrowdShow

QUESTIONS = [
    {'text': 'Capital of Ghana?', 'options': ['Lagos', 'Accra', 'Lome'], 'answer': 1},
    {'text': 'Players in a football side?', 'options': ['9', '11'], 'answer': 1},
]


class Base(TestCase):
    def setUp(self):
        self.host = Users.objects.create(username='host', email='host@example.com')
        self.show = CrowdShow.objects.create(name='Friday quiz', host=self.host,
                                             status=CrowdShow.LIVE)
        self.now = timezone.now()

    def game(self, kind, config):
        return CrowdGame.objects.create(show=self.show, kind=kind, config=kinds.clean(kind, config))

    def people(self, count, teams=False):
        return [engine.join(self.show, 'Player %d' % i, team=i % 2 if teams else None)[0]
                for i in range(count)]

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(CrowdError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def opened(self, game):
        """Open the next step and return it with a time inside its window."""
        game = engine.open_step(game, self.now)
        self.now = game.opens_at + timedelta(seconds=1)
        return game


class JoinTests(Base):
    def test_secret_finds_the_player_and_is_not_stored(self):
        player, secret = engine.join(self.show, 'Ada')
        self.assertEqual(engine.player_for(self.show, secret), player)
        self.assertNotEqual(player.secret_hash, secret)
        self.assertIsNone(engine.player_for(self.show, 'wrong'))

    def test_one_name_whatever_the_capitals(self):
        engine.join(self.show, 'Ada')
        self.refused('CROWD_NAME_TAKEN', engine.join, self.show, 'ADA')

    def test_an_account_plays_once(self):
        engine.join(self.show, 'Ada', user=self.host)
        self.refused('CROWD_ALREADY_IN', engine.join, self.show, 'Ada two', user=self.host)

    def test_who_may_join(self):
        self.show.access = CrowdShow.ACCOUNT
        self.refused('CROWD_NEEDS_ACCOUNT', engine.join, self.show, 'Ada')
        self.show.access = CrowdShow.TICKET
        self.refused('CROWD_NEEDS_TICKET', engine.join, self.show, 'Ada')
        self.show.status = CrowdShow.DRAFT
        self.refused('CROWD_NOT_LIVE', engine.join, self.show, 'Ada')

    def test_a_side_is_needed_when_there_are_sides(self):
        self.show.teams = ['Red', 'Green']
        self.refused('CROWD_PICK_TEAM', engine.join, self.show, 'Ada')
        self.refused('CROWD_PICK_TEAM', engine.join, self.show, 'Ada', team=2)


class TriviaTests(Base):
    def test_start_to_finish(self):
        ada, ben = self.people(2)
        game = self.opened(self.game('trivia', {'questions': QUESTIONS}))
        fast = engine.answer(game, ada, 1, 1, self.now)
        slow = engine.answer(game, ben, 1, 1, self.now + timedelta(seconds=8))
        self.assertGreater(fast.points, slow.points)
        game = engine.reveal(game, self.now + timedelta(seconds=20))
        self.now += timedelta(seconds=25)
        game = self.opened(game)
        engine.answer(game, ben, 2, 0, self.now)
        engine.reveal(game, self.now)
        game = engine.finish(game, self.now)
        names = [r['name'] for r in game.result['standings']]
        self.assertEqual(names, ['Player 0', 'Player 1'])
        self.refused('CROWD_GAME_DONE', engine.open_step, game, self.now)

    def test_one_answer_inside_the_window(self):
        ada, ben = self.people(2)
        game = engine.open_step(self.game('trivia', {'questions': QUESTIONS}), self.now)
        self.refused('CROWD_TOO_EARLY', engine.answer, game, ada, 1, 1, self.now)
        inside = game.opens_at + timedelta(seconds=1)
        engine.answer(game, ada, 1, 0, inside)
        self.refused('CROWD_ANSWERED', engine.answer, game, ada, 1, 1, inside)
        self.refused('CROWD_CLOSED', engine.answer, game, ben, 1, 1,
                     game.closes_at + timedelta(seconds=2))
        self.refused('CROWD_ANSWER', engine.answer, game, ben, 1, 7, inside)

    def test_the_answer_never_leaves_early(self):
        ada, = self.people(1)
        game = self.game('trivia', {'questions': QUESTIONS})
        seen = [engine.public_game(game, self.now)]
        game = engine.open_step(game, self.now)
        seen.append(engine.public_game(game, self.now))
        inside = game.opens_at + timedelta(seconds=1)
        engine.answer(game, ada, 1, 1, inside)
        seen += [engine.public_game(game, inside),
                 engine.public_game(game, game.closes_at + timedelta(seconds=5))]
        self.assertEqual([s['phase'] for s in seen], ['waiting', 'ready', 'open', 'closed'])
        for state in seen:
            text = json.dumps(state, default=str)
            self.assertNotIn('"answer"', text)
            self.assertNotIn('"counts"', text)
            self.assertEqual(state['standings'], [])
        shown = engine.public_game(engine.reveal(game, game.closes_at), game.closes_at)
        self.assertEqual(shown['question']['answer'], 1)
        self.assertEqual(shown['counts'], [0, 1, 0])


class LastStandingTests(Base):
    def start(self, count):
        people = self.people(count)
        return people, self.opened(self.game('last_standing', {'questions': QUESTIONS}))

    def test_a_miss_or_silence_is_out(self):
        (ada, ben, cy), game = self.start(3)
        for who, value in ((ada, 1), (ben, 0), (cy, 1)):
            engine.answer(game, who, 1, value, self.now)
        game = self.opened(engine.reveal(game, self.now))
        self.refused('CROWD_OUT', engine.answer, game, ben, 2, 1, self.now)
        engine.answer(game, ada, 2, 1, self.now)
        engine.reveal(game, self.now)
        game = engine.finish(game, self.now)
        self.assertEqual([(r['name'], r['out']) for r in game.result['standings']],
                         [('Player 0', False), ('Player 2', True), ('Player 1', True)])

    def test_nobody_goes_out_when_everybody_misses(self):
        people, game = self.start(2)
        for who in people:
            engine.answer(game, who, 1, 0, self.now)
        engine.reveal(game, self.now)
        self.assertEqual(engine.public_game(game, self.now)['left'], 2)

    def test_somebody_late_watches(self):
        (ada,), game = self.start(1)
        engine.answer(game, ada, 1, 1, self.now)
        late, _ = engine.join(self.show, 'Late')
        game = self.opened(engine.reveal(game, self.now))
        self.refused('CROWD_OUT', engine.answer, game, late, 2, 1, self.now)


class TugTests(Base):
    def setUp(self):
        super().setUp()
        self.show.teams = ['Red', 'Green']
        self.show.save()

    def test_the_harder_pull_wins_not_the_bigger_side(self):
        red, green, red2 = self.people(3, teams=True)
        game = self.opened(self.game('tug_of_war', {}))
        late = game.opens_at + timedelta(seconds=10)
        engine.taps(game, red, 60, late)
        engine.taps(game, red2, 60, late)
        engine.taps(game, green, 100, late)
        game = engine.finish(game, late)
        self.assertEqual(game.result['winner_name'], 'Green')

    def test_taps_only_rise_and_stop_at_what_a_thumb_can_do(self):
        red, _ = self.people(2, teams=True)
        game = self.opened(self.game('tug_of_war', {}))
        self.assertEqual(engine.taps(game, red, 20, self.now), 20)
        self.assertEqual(engine.taps(game, red, 5, self.now), 20)
        self.assertEqual(engine.taps(game, red, 99999, self.now), 30)
        self.refused('CROWD_CLOSED', engine.taps, game, red, 40,
                     game.closes_at + timedelta(seconds=2))

    def test_it_needs_two_sides(self):
        self.show.teams = []
        self.show.save()
        self.refused('CROWD_TWO_TEAMS', engine.open_step, self.game('tug_of_war', {}), self.now)


class WheelTests(Base):
    def test_it_picks_different_people_from_the_room(self):
        self.people(5)
        game = engine.open_step(self.game('wheel', {'source': 'players', 'picks': 3}), self.now)
        self.assertEqual(game.stage, CrowdGame.DONE)
        self.assertEqual(len(set(game.result['winners'])), 3)

    def test_every_entry_can_come_up(self):
        seen = set()
        for _ in range(60):
            game = engine.open_step(self.game('wheel', {'entries': ['a', 'b', 'c']}), self.now)
            seen.update(game.result['winners'])
        self.assertEqual(seen, {'a', 'b', 'c'})

    def test_too_few_names(self):
        self.refused('CROWD_WHEEL_SHORT', engine.open_step,
                     self.game('wheel', {'source': 'players'}), self.now)


class SettingsTests(Base):
    def test_bad_settings_are_refused(self):
        for code, kind, config in (
                ('CROWD_KIND', 'chess', {}),
                ('CROWD_NO_QUESTIONS', 'trivia', {}),
                ('CROWD_QUESTION_OPTIONS', 'trivia', {'questions': [{'text': 'x', 'options': ['a']}]}),
                ('CROWD_QUESTION_ANSWER', 'trivia',
                 {'questions': [{'text': 'x', 'options': ['a', 'b'], 'answer': 2}]}),
                ('CROWD_QUESTION_REPEAT', 'trivia',
                 {'questions': [{'text': 'x', 'options': ['a', 'A'], 'answer': 0}]}),
                ('CROWD_NUMBER_RANGE', 'tug_of_war', {'seconds': 1}),
                ('CROWD_WHEEL_ENTRIES', 'wheel', {'entries': ['one']})):
            self.refused(code, kinds.clean, kind, config)

    def test_one_game_at_a_time_and_never_in_a_closed_show(self):
        self.opened(self.game('trivia', {'questions': QUESTIONS}))
        other = self.game('trivia', {'questions': QUESTIONS})
        self.refused('CROWD_OTHER_RUNNING', engine.open_step, other, self.now)
        self.show.status = CrowdShow.ENDED
        self.show.save()
        self.refused('CROWD_NOT_LIVE', engine.open_step, other, self.now)
