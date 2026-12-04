"""The knockout block in the broadcast feed (build list B8).

A graphic bound to "first place's name" or "the MVP's picture" (B9) needs those
fields to exist, the same names every time, for any bracket size. What would
hurt on the day:
* the bracket graphic splitting a round into the wrong halves;
* places or prizes disagreeing with the tournament's own standings;
* the clock reading differently on two browser sources.
"""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import BracketMatch, TournamentPrizeDistribution, TournamentStation
from .tests import client_for, gen_bracket
from .tests_shared_places import play_chalk
from .tests_stage_engine import field


class KnockoutFeedTests(TestCase):
    def setUp(self):
        self.t, self.creator, self.regs = field(8, 'single_elimination')
        gen_bracket(self.t, self.creator, 'registration')
        self.ref = self.t.slug or self.t.tournament_id

    def feed(self):
        res = APIClient().get('/tournament/%s/overlay-feed/' % self.ref)
        if res.status_code == 404:
            res = APIClient().get('/overlay/tournament/%s/' % self.ref)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def test_rounds_are_named_and_split_into_halves(self):
        k = self.feed()['knockout']
        self.assertEqual([r['label'] for r in k['rounds']], ['Quarter-finals', 'Semi-finals', 'Final'])
        quarters = k['rounds'][0]['matches']
        self.assertEqual([m['half'] for m in quarters], ['top', 'top', 'bottom', 'bottom'])
        self.assertIsNone(k['rounds'][2]['matches'][0]['half'])
        self.assertTrue(quarters[0]['home']['name'])

    def test_places_prizes_and_the_champion_follow_the_standings(self):
        # The shape the wizard stores (views._prize_rows): the coins that pay,
        # and beside them the naira as typed. This used 50000 coins marked NGN,
        # a row the site never writes, and passed while the feed paired the coin
        # figure with the typed currency (B13, 4 December 2026).
        TournamentPrizeDistribution.objects.create(tournament=self.t, position=1, prize=50,
                                                   amount_original=50000, currency='NGN')
        TournamentPrizeDistribution.objects.create(tournament=self.t, position=3, prize=10,
                                                   amount_original=10000, currency='NGN')
        play_chalk(self.t)
        k = self.feed()['knockout']
        by_place = {}
        for row in k['places']:
            by_place.setdefault(row['place'], []).append(row)
        self.assertEqual(len(by_place[1]), 1)
        self.assertEqual(len(by_place[3]), 2)
        self.assertEqual(len(by_place[5]), 4)
        self.assertEqual(by_place[1][0]['prize'], '50000.00')
        self.assertEqual(by_place[1][0]['prize_vc'], '50.00')
        self.assertEqual(by_place[3][0]['prize_currency'], 'NGN')
        self.assertEqual(k['champion']['name'], by_place[1][0]['name'])

    def test_results_of_today_newest_first(self):
        play_chalk(self.t)
        today = self.feed()['knockout']['results_today']
        self.assertEqual(len(today), 7)
        stamps = [r['completed_at'] for r in today]
        self.assertEqual(stamps, sorted(stamps, reverse=True))

    def test_each_station_says_now_and_next(self):
        TournamentStation.objects.create(tournament=self.t, name='Station 1', slug='station-1', position=1)
        quarters = list(BracketMatch.objects.filter(tournament=self.t, round_number=1).order_by('match_number'))
        for m in quarters[:2]:
            m.station = 'Station 1'
            m.save(update_fields=['station'])
        quarters[0].status = 'in_progress'
        quarters[0].save(update_fields=['status'])
        s = self.feed()['knockout']['stations'][0]
        self.assertEqual((s['now']['match_id'], s['next']['match_id']), (quarters[0].id, quarters[1].id))

    def test_the_mvp_is_named_by_production_and_carried_with_a_picture_field(self):
        reg = self.regs[0]
        res = client_for(self.creator).post('/tournament/%s/studio/mvp/' % self.ref,
                                            {'registration_id': reg.id, 'note': 'Six goals'}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        mvp = self.feed()['knockout']['mvp']
        self.assertEqual(mvp['note'], 'Six goals')
        self.assertIn('logo', mvp)
        from .tests_stage_engine import field as another_field
        other, _c, other_regs = another_field(4, 'single_elimination')
        refused = client_for(self.creator).post('/tournament/%s/studio/mvp/' % self.ref,
                                                {'registration_id': other_regs[0].id}, format='json')
        self.assertEqual(refused.status_code, 404)

    def test_the_version_moves_when_a_result_lands(self):
        before = self.feed()['version']
        m = BracketMatch.objects.filter(tournament=self.t, round_number=1).first()
        m.status, m.score_p1, m.score_p2, m.winner = 'completed', 2, 0, m.participant_1
        m.completed_at = timezone.now()
        m.save()
        self.assertNotEqual(before, self.feed()['version'])


class ClockTests(TestCase):
    def setUp(self):
        self.t, self.creator, _regs = field(4, 'single_elimination')
        self.ref = self.t.slug or self.t.tournament_id
        res = client_for(self.creator).post('/tournament/%s/studio/sessions/' % self.ref, {'name': 'Day 1'},
                                            format='json')
        self.session = res.json()['data']['session']
        self.url = '/tournament/%s/studio/sessions/%s/clock/' % (self.ref, self.session['id'])

    def test_a_count_down_runs_stops_and_resets(self):
        c = client_for(self.creator)
        res = c.post(self.url, {'action': 'start', 'mode': 'down', 'duration_s': 600, 'label': 'Half time'},
                     format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        running = APIClient().get('/studio/%s/feed/' % self.session['token']).json()['data']['clock']
        self.assertTrue(running['running'])
        self.assertEqual((running['mode'], running['label']), ('down', 'Half time'))
        self.assertLessEqual(running['seconds'], 600)
        stopped = c.post(self.url, {'action': 'stop'}, format='json').json()['data']['clock']
        self.assertFalse(stopped['running'])
        reset = c.post(self.url, {'action': 'reset'}, format='json').json()['data']['clock']
        self.assertEqual(reset['seconds'], 600)

    def test_only_production_runs_the_clock(self):
        from .tests import make_user
        stranger = make_user(4899991)
        self.assertEqual(client_for(stranger).post(self.url, {'action': 'start'}, format='json').status_code, 403)
        self.assertEqual(client_for(self.creator).post(self.url, {'mode': 'sideways'},
                                                       format='json').status_code, 400)
