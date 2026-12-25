"""The broadcast's match list, and holding a played match on air (production
audit package P4, inbox 715).

The on-air picker offered one `<select>` of scheduled matches with both sides
known: on a 64 match cup at its final it offered one line, a semi-final, with
no played match to hold for a result card.
"""
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from vent_auth.models import Games, Teams

from .models import BracketMatch
from .tests import client_for
from .tests_overlay_match_rule import Base
from .tests_stage_engine import add_stage, draw, field, play, play_out


class MatchListBase(Base):
    def listing(self, t, user):
        cache.clear()
        client = client_for(user) if user is not None else APIClient()
        return client.get('/tournament/%s/studio/matches/' % self.ref(t))

    def played_cup(self):
        """Groups played out, the semi-finals played, final and third to come."""
        t, organiser, regs, groups, knockout = self.cup()
        play_out(groups)
        self.advance(groups, organiser)
        knockout.refresh_from_db()
        for m in knockout.matches.filter(round_number=1):
            play(m, 2, 0)
        return t, organiser, regs, groups, knockout

    def every_match(self, data):
        return [m for s in data['stages'] for r in s['rounds'] for m in r['matches']]


class MatchListTests(MatchListBase):
    def test_both_stages_group_names_third_place_and_played_matches(self):
        t, organiser, _regs, groups, knockout = self.played_cup()
        self.station(t, 'Station 1', 1)
        third = knockout.matches.get(round_number=2, match_number=2)
        BracketMatch.objects.filter(pk=third.pk).update(station='Station 1')

        res = self.listing(t, organiser)
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']

        self.assertEqual([s['stage_id'] for s in data['stages']], [groups.id, knockout.id])
        self.assertEqual(data['stages'][0]['label'], 'Group league stage')
        self.assertEqual(data['stages'][0]['format'], 'round_robin')
        first = data['stages'][0]['rounds'][0]
        self.assertEqual((first['group_name'], first['label']), ('Group A', 'Round 1'))
        group_keys = [(r['group_name'], r['label']) for r in data['stages'][0]['rounds']]
        self.assertEqual(group_keys, sorted(group_keys), 'by group, then round')
        for r in data['stages'][0]['rounds']:
            for m in r['matches']:
                self.assertEqual(m['group_name'], r['group_name'])
                self.assertEqual(m['phase'], 'played')
                self.assertTrue(m['home']['name'] and m['away']['name'])

        labels = [r['label'] for r in data['stages'][1]['rounds']]
        self.assertEqual(labels, ['Semi-finals', 'Final', 'Third place'])
        rows = {m['match_id']: m for m in self.every_match(data)}
        self.assertEqual(len(rows), BracketMatch.objects.filter(tournament=t)
                         .exclude(status__in=('bye', 'cancelled')).count())
        self.assertTrue(rows[third.id]['is_third_place'])
        self.assertEqual(rows[third.id]['round_label'], 'Third place')
        self.assertEqual(rows[third.id]['station'], 'Station 1')
        self.assertEqual(rows[third.id]['phase'], 'to_come')
        self.assertEqual([s['slug'] for s in data['stations']], ['station-1'])

    def test_byes_and_cancelled_matches_are_not_offered(self):
        t, organiser, regs = field(3)
        stage = add_stage(t, 0, 'single_elimination', label='Knockout')
        draw(stage, organiser)
        data = self.listing(t, organiser).json()['data']
        statuses = {m['status'] for m in self.every_match(data)}
        self.assertNotIn('bye', statuses)
        BracketMatch.objects.filter(tournament=t).exclude(status='bye').update(status='cancelled')
        self.assertEqual(self.listing(t, organiser).json()['data']['stages'], [])

    def test_a_stranger_and_a_signed_out_caller_are_refused(self):
        t, _organiser, _regs, _groups, _knockout = self.cup()
        _other, stranger, _ = field(2)
        for who in (stranger, None):
            res = self.listing(t, who)
            self.assertEqual(res.status_code, 403, res.content[:300])
            self.assertEqual(res.json()['code'], 'NOT_TOURNAMENT_ORGANIZER')
            self.assertNotIn('stages', res.json()['data'])

    def test_the_answer_says_what_is_on_air(self):
        t, organiser, _regs, _groups, knockout = self.played_cup()
        data = self.listing(t, organiser).json()['data']
        self.assertIsNone(data['on_air']['session_id'])
        self.assertIsNone(data['on_air']['match'])
        session = self.session(t, organiser)
        final = knockout.matches.get(round_number=2, match_number=1)
        url = '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref(t), session['id'])
        client_for(organiser).post(url, {'match_id': final.id}, format='json')
        data = self.listing(t, organiser).json()['data']
        self.assertEqual(data['on_air']['session_id'], session['id'])
        self.assertEqual(data['on_air']['setting'], {'station': None, 'match_id': final.id})
        self.assertEqual(data['on_air']['match']['match_id'], final.id)

    def test_the_queries_do_not_grow_with_the_matches(self):
        def build(entrants, groups_count):
            t, organiser, _regs = field(entrants)
            stage = add_stage(t, 0, 'round_robin', advances=2, groups=groups_count, label='Groups')
            add_stage(t, 1, 'single_elimination', label='Knockout')
            draw(stage, organiser)
            self.station(t, 'Station 1', 1)
            return t, organiser

        small, small_org = build(6, 2)
        big, big_org = build(16, 2)
        with CaptureQueriesContext(connection) as seen:
            first = self.listing(small, small_org)
        with self.assertNumQueries(len(seen.captured_queries)):
            second = self.listing(big, big_org)
        self.assertGreater(len(self.every_match(second.json()['data'])),
                           3 * len(self.every_match(first.json()['data'])))

    def test_teams_and_a_live_broadcast_add_no_query_per_match(self):
        def build(entrants):
            t, organiser, regs = field(entrants)
            stage = add_stage(t, 0, 'round_robin', advances=2, groups=2, label='Groups')
            add_stage(t, 1, 'single_elimination', label='Knockout')
            draw(stage, organiser)
            game, _ = Games.objects.get_or_create(game_title='Match list game')
            for reg in regs:
                captain = reg.user
                reg.team = Teams.objects.create(
                    team_name='Side %s' % reg.pk, game=game,
                    team_creator=captain, team_owner=captain)
                reg.user = None
                reg.save()
            session = self.session(t, organiser)
            held = BracketMatch.objects.filter(tournament=t, stage=stage).order_by('id').first()
            res = client_for(organiser).post(
                '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref(t), session['id']),
                {'match_id': held.id}, format='json')
            self.assertEqual(res.status_code, 200, res.content[:300])
            return t, organiser

        small, small_org = build(6)
        big, big_org = build(16)
        with CaptureQueriesContext(connection) as seen:
            first = self.listing(small, small_org)
        with self.assertNumQueries(len(seen.captured_queries)):
            second = self.listing(big, big_org)
        data = second.json()['data']
        self.assertTrue(data['on_air']['match']['home']['name'].startswith('Side '))
        self.assertTrue(all(m['home']['name'].startswith('Side ')
                            for m in data['stages'][0]['rounds'][0]['matches']))
        self.assertGreater(len(self.every_match(data)),
                           3 * len(self.every_match(first.json()['data'])))


class HoldingAPlayedMatchTests(MatchListBase):
    def test_a_played_match_can_be_held_and_both_feeds_answer_it(self):
        t, organiser, _regs, _groups, knockout = self.played_cup()
        session = self.session(t, organiser)
        played = knockout.matches.filter(round_number=1).order_by('match_number').first()
        self.assertEqual(played.status, 'completed')
        url = '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref(t), session['id'])
        res = client_for(organiser).post(url, {'match_id': played.id}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        for data in (self.public(t), self.studio(session)):
            self.assertEqual(data['on_air']['match']['match_id'], played.id)
            self.assertEqual(data['match']['match_id'], played.id)
            self.assertEqual(data['match_source'], 'on_air')
            self.assertEqual(data['match']['status'], 'completed')
            self.assertEqual(data['match']['home']['score'], 2)
