"""Starting a match (inbox 758): who may, what it refuses, several at once, and
what a game house's system is told."""
import json
from datetime import timedelta

from django.utils import timezone

from vent_partners.models import StudioDelivery
from vent_tournament import bracket_edit, match_start, next_actions
from vent_tournament.models import BracketMatch, HouseStation, TieFixture, TournamentStaff, TournamentStation
from vent_tournament.tests_game_houses import person
from vent_tournament.tests_house_link import HouseBase
from vent_tournament.tests_house_system import SystemBase, station


class Pressing:
    def start(self, match=None, user=None, **body):
        return self.call(user or self.organiser,
                         '/tournament/match/%d/start/' % (match or self.match).id, body)

    def undo(self, match=None, user=None):
        return self.call(user or self.organiser,
                         '/tournament/match/%d/start/undo/' % (match or self.match).id, {})

    def live(self, s1, s2, match=None):
        return self.call(self.organiser, '/tournament/match/%d/live/' % (match or self.match).id,
                         {'score_p1': s1, 'score_p2': s2})

    def fresh(self, match=None):
        return BracketMatch.objects.get(pk=(match or self.match).pk)


class StartTests(Pressing, HouseBase):
    def test_it_is_being_played_with_no_score(self):
        BracketMatch.objects.filter(pk=self.match.pk).update(
            check_in_deadline=timezone.now() + timedelta(minutes=5))
        row = self.ok(self.start())['match']
        self.assertEqual((row['status'], row['start']), ('in_progress', 'undo'))
        self.assertIsNotNone(row['started_at'])
        m = self.fresh()
        self.assertEqual((m.score_p1, m.score_p2, m.check_in_deadline, m.winner_id), (0, 0, None, None))

    def test_twice_is_harmless_and_keeps_when(self):
        self.ok(self.start())
        first = self.fresh().started_at
        self.ok(self.start())
        self.assertEqual(self.fresh().started_at, first)
        self.ok(self.undo())
        self.ok(self.undo())
        m = self.fresh()
        self.assertEqual((m.status, m.started_at), ('scheduled', None))
        self.ok(self.start())
        self.assertGreater(self.fresh().started_at, first)

    def test_who_may(self):
        self.assertEqual(self.call(None, '/tournament/match/%d/start/' % self.match.id, {}).status_code, 401)
        player = self.match.participant_1.acting_user
        self.refused(self.start(user=player), 403, 'FORBIDDEN')
        self.refused(self.undo(user=player), 403, 'FORBIDDEN')
        for who in (self.stranger, self.owner):
            self.refused(self.start(user=who), 404, 'MATCH_NOT_FOUND')
            self.refused(self.undo(user=who), 404, 'MATCH_NOT_FOUND')
        keeper = person('hl_keeper')
        TournamentStaff.objects.create(tournament=self.t, user=keeper, permissions=['report'])
        self.ok(self.start(user=keeper))

    def test_a_private_tournament_says_nothing_to_a_stranger(self):
        type(self.t).objects.filter(pk=self.t.pk).update(tournament_visibility='private')
        gone = self.call(self.stranger, '/tournament/match/999999/start/', {})
        here = self.start(user=self.stranger)
        self.assertEqual((here.status_code, here.json()), (gone.status_code, gone.json()))
        self.assertEqual(here.status_code, 404)

    def test_what_it_refuses(self):
        final = self.stage.matches.filter(round_number=2).first()
        self.refused(self.start(final), 409, 'SIDES_NOT_KNOWN')
        BracketMatch.objects.filter(pk=self.match.pk).update(status='completed')
        self.refused(self.start(), 409, 'MATCH_NOT_OPEN')
        self.refused(self.undo(), 409, 'MATCH_NOT_STARTED')
        type(self.t).objects.filter(pk=self.t.pk).update(status='cancelled')
        self.refused(self.start(self.other), 409, 'TOURNAMENT_CANCELLED')
        type(self.t).objects.filter(pk=self.t.pk).update(status='completed')
        self.refused(self.start(self.other), 409, 'TOURNAMENT_FINISHED')

    def test_no_undo_once_there_is_a_score(self):
        self.ok(self.start())
        self.ok(self.live(1, 0))
        self.assertIsNone(match_start.offer(self.fresh()))
        self.refused(self.undo(), 409, 'MATCH_HAS_SCORE')
        self.ok(self.live(0, 0))
        self.ok(self.undo())

    def test_a_live_score_starts_it_too_and_keeps_when(self):
        self.ok(self.live(1, 0))
        first = self.fresh().started_at
        self.assertIsNotNone(first)
        self.ok(self.live(2, 0))
        self.assertEqual(self.fresh().started_at, first)

    def test_a_result_keeps_when_and_taking_it_back_clears_it(self):
        self.ok(self.start())
        self.ok(self.live(2, 0))
        m = self.fresh()
        from vent_tournament import results
        results.apply(m, results.decide(m, 2, 0), recorded_by=self.organiser)
        m = self.fresh()
        self.assertEqual(m.status, 'completed')
        self.assertIsNotNone(m.started_at)
        bracket_edit.reopen(m, self.organiser)
        m = self.fresh()
        self.assertEqual((m.status, m.started_at), ('scheduled', None))

    def test_several_at_once_each_on_its_station(self):
        for n in (1, 2):
            TournamentStation.objects.create(tournament=self.t, name='PC %d' % n, slug='pc-%d' % n)
        self.ok(self.place(self.match, 'PC 1'))
        self.ok(self.place(self.other, 'PC 2'))
        self.ok(self.start())
        self.ok(self.start(self.other))
        self.assertEqual(self.t.bracket_matches.filter(status='in_progress').count(), 2)
        floor = self.ok(self.call(self.organiser, self.at('floor/')))['matches']
        self.assertEqual(sum(m['status'] == 'in_progress' for m in floor), 2)
        for slug, match in (('pc-1', self.match), ('pc-2', self.other)):
            now = self.ok(self.call(self.organiser, self.at('stations/%s/board/' % slug)))['now']
            self.assertEqual([m['match_id'] for m in now], [match.id])

    def test_a_station_plays_one_unless_told_otherwise(self):
        TournamentStation.objects.create(tournament=self.t, name='PC 1')
        BracketMatch.objects.filter(pk__in=[self.match.pk, self.other.pk]).update(station='PC 1')
        self.ok(self.start())
        res = self.start(self.other)
        self.refused(res, 409, 'STATION_BUSY')
        self.assertEqual(res.json()['data']['playing']['match_id'], self.match.id)
        self.ok(self.start(self.other, allow_clash=True))
        # No station is no station: two matches without one are not in each other's way.
        BracketMatch.objects.filter(pk__in=[self.match.pk, self.other.pk]).update(
            station='', status='scheduled', started_at=None)
        self.ok(self.start())
        self.ok(self.start(self.other))

    def test_a_match_being_played_moved_onto_a_busy_station(self):
        for name in ('PC 1', 'PC 2'):
            TournamentStation.objects.create(tournament=self.t, name=name, slug=name.lower().replace(' ', '-'))
        BracketMatch.objects.filter(pk=self.match.pk).update(station='PC 1', scheduled_at=None)
        BracketMatch.objects.filter(pk=self.other.pk).update(station='PC 2', scheduled_at=None)
        self.ok(self.start())
        self.ok(self.place(self.other, 'PC 1'))  # not started yet: nothing in the way
        self.ok(self.place(self.other, 'PC 2'))
        self.ok(self.start(self.other))
        res = self.place(self.other, 'PC 1')
        self.refused(res, 409, 'MATCH_CLASH')
        rows = res.json()['data']['clashes']
        self.assertEqual([(r['match_id'], r['kind']) for r in rows], [(self.match.id, 'station')])
        self.assertIsNotNone(rows[0]['scheduled_at'])
        self.ok(self.call(self.organiser, '/tournament/match/%d/place/' % self.other.id,
                          {'station': 'PC 1', 'allow_clash': True}))
        # Kept there on purpose: its wave can still be changed without asking again.
        self.ok(self.call(self.organiser, '/tournament/match/%d/place/' % self.other.id, {'wave': 'A'}))

    def test_nothing_is_offered_once_the_tournament_is_over(self):
        self.ok(self.start())
        for status in ('cancelled', 'completed'):
            type(self.t).objects.filter(pk=self.t.pk).update(status=status)
            self.assertEqual([match_start.offer(self.fresh(m)) for m in (self.match, self.other)],
                             [None, None], status)

    def test_a_tie_with_a_game_recorded_keeps_its_start(self):
        for slot in (1, 2):
            TieFixture.objects.create(tie=self.match, slot=slot)
        self.ok(self.start())
        self.assertEqual(match_start.offer(self.fresh()), 'undo')
        TieFixture.objects.filter(tie=self.match, slot=1).update(goals_1=2, status='completed')
        self.assertIsNone(match_start.offer(self.fresh()))
        self.refused(self.undo(), 409, 'MATCH_HAS_SCORE')

    def test_the_houses_people_start_from_the_floor(self):
        path = 'floor/%d/start/' % self.match.id
        self.refused(self.call(self.manager, self.at(path), {}), 404, 'TOURNAMENT_NOT_FOUND')
        self.host()
        for who in (self.member, self.stranger):
            self.refused(self.call(who, self.at(path), {}), 404, 'TOURNAMENT_NOT_FOUND')
        data = self.ok(self.call(self.manager, self.at(path), {}))
        mine = next(m for m in data['matches'] if m['match_id'] == self.match.id)
        self.assertEqual((mine['status'], mine['start']), ('in_progress', 'undo'))
        data = self.ok(self.call(self.manager, self.at(path + 'undo/'), {}))
        mine = next(m for m in data['matches'] if m['match_id'] == self.match.id)
        self.assertEqual((mine['status'], mine['start']), ('scheduled', 'start'))
        self.refused(self.call(self.manager, self.at('floor/999999/start/'), {}), 404, 'MATCH_NOT_FOUND')

    def test_odd_bodies_are_never_500(self):
        for body in ([], [1], 'x', 5, {'allow_clash': 'maybe'}, {'allow_clash': []}):
            self.assertLess(self.call(self.organiser, '/tournament/match/%d/start/' % self.match.id,
                                      body).status_code, 500, body)

    def test_late_counts_from_when_it_began(self):
        now = timezone.now()
        BracketMatch.objects.filter(pk=self.match.pk).update(scheduled_at=now - timedelta(hours=5))

        def late():
            return [a for a in next_actions._stuck(self.t, now) if a['kind'] == 'late']

        self.assertEqual(len(late()), 1)
        self.ok(self.start())
        self.assertEqual(late(), [])


class HouseSystemStartTests(Pressing, SystemBase):
    def setUp(self):
        super().setUp()
        self.private()
        self.hook()
        self.connect()
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'), station('s2', 'PS5 2'))))
        self.row = self.ask()

    def one(self, tail='', body=None, key=None):
        return self.api(self.mine('tournaments/%s/%s' % (self.t.slug, tail)), body, key=key)

    def accept(self):
        self.ok(self.one('accept/', {}))
        self.ok(self.pick(self.row, *HouseStation.objects.values_list('ref', flat=True)))

    def press(self, tail='', match=None, body=None, key=None):
        return self.one('matches/%d/start/%s' % ((match or self.match).id, tail), body or {}, key=key)

    def test_its_own_system_starts_and_takes_back(self):
        self.refused(self.press(), 409, 'HOUSE_NOT_ACCEPTED')
        self.accept()
        row = self.ok(self.press())['match']
        self.assertEqual(sorted(row), ['match_id', 'scheduled_at', 'started_at', 'station', 'status'])
        self.assertEqual(row['status'], 'in_progress')
        self.ok(self.press())
        self.assertEqual(self.ok(self.press('undo/'))['match']['started_at'], None)
        self.refused(self.one('matches/999999/start/', {}), 404, 'MATCH_NOT_FOUND')
        self.refused(self.press(key=self.stranger_key), 404, 'HOUSE_NOT_CONNECTED')
        self.ok(self.live(1, 0))
        self.refused(self.press('undo/'), 409, 'MATCH_HAS_SCORE')

    def test_two_at_once_are_both_read(self):
        self.accept()
        for sid, match in (('s1', self.match), ('s2', self.other)):
            self.ok(self.one('matches/%d/station/' % match.id, {'station': sid}))
            self.ok(self.press(match=match))
        on = {m['station']['house_station_id']: m for m in self.ok(self.one())['matches']
              if m['status'] == 'in_progress'}
        self.assertEqual(sorted(on), ['s1', 's2'])
        self.assertTrue(all(m['started_at'] for m in on.values()))
        BracketMatch.objects.filter(pk=self.other.pk).update(station='PS5 1', status='scheduled')
        self.refused(self.press(match=self.other), 409, 'STATION_BUSY')

    def test_it_is_told_of_every_step(self):
        self.accept()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok(self.one('matches/%d/station/' % self.match.id, {'station': 's1'}))
        from vent_tournament import results

        def result():
            m = self.fresh()
            results.apply(m, results.decide(m, 2, 0), recorded_by=self.organiser)

        def moved():
            t = type(self.t).objects.get(pk=self.t.pk)
            t.start_date_and_time += timedelta(hours=1)
            t.end_date_and_time += timedelta(hours=1)
            t.save()

        for step in (lambda: self.ok(self.start()), lambda: self.ok(self.undo()),
                     lambda: self.ok(self.start()), result,
                     lambda: bracket_edit.reopen(self.fresh(), self.organiser), moved):
            StudioDelivery.objects.all().delete()
            with self.captureOnCommitCallbacks(execute=True):
                step()
            self.assertEqual(self.events(), ['tournament_changed'], step)
        shown = self.ok(self.one())['tournament']
        t = type(self.t).objects.get(pk=self.t.pk)
        self.assertEqual(json.loads(json.dumps(shown['start_date'])),
                         t.start_date_and_time.isoformat().replace('+00:00', 'Z'))
        self.assertTrue(shown['end_date'])
