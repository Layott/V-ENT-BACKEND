"""Game settings the organiser writes (build list B5, inbox 608-4).

"Something the organizers can set on the site and decide if they want
participants to be able to see it." What would hurt on the day:
* a setting the organiser kept to the staff reaches a player's screen;
* a value changed for the final reads as the tournament's value on the final;
* a stranger rewrites the half length.
"""
import itertools

from django.test import TestCase
from rest_framework.test import APIClient

from . import game_settings
from .match_shape import match_row
from .models import BracketMatch, Tournament, TournamentStage, TournamentStaff
from .tests import client_for, make_tournament, make_user
from .tests_p4b_stations import match

_N = itertools.count(4890000)


def person():
    return make_user(next(_N))


LIST = [
    {'label': 'Half length', 'value': '6 minutes', 'shown': True},
    {'label': 'Team rating', 'value': '85 cap', 'shown': True},
    {'label': 'Referee notes', 'value': 'Watch the lag', 'shown': False},
]


class GameSettingsTests(TestCase):
    def setUp(self):
        self.org = person()
        self.t = make_tournament(self.org)
        self.ref = self.t.slug or self.t.tournament_id
        self.base = '/tournament/%s/game-settings/' % self.ref
        self.stranger = person()
        self.helper = person()
        TournamentStaff.objects.create(tournament=self.t, user=self.helper, permissions=['report'])

    def save(self, who=None, settings=LIST):
        return client_for(who or self.org).post(self.base, {'settings': settings}, format='json')

    def test_the_organiser_writes_the_list_and_players_see_only_what_is_shown(self):
        res = self.save()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.json()['data']['settings']), 3)
        public = APIClient().get(self.base).json()['data']
        self.assertEqual([s['label'] for s in public['settings']], ['Half length', 'Team rating'])
        self.assertFalse(public['may_edit'])
        own = client_for(self.org).get(self.base).json()['data']
        self.assertEqual(len(own['settings']), 3)
        self.assertTrue(own['may_edit'])

    def test_the_tournament_page_carries_them_for_players_and_all_for_the_organiser(self):
        self.save()
        Tournament.objects.filter(pk=self.t.pk).update(is_draft=False)
        url = '/tournament/view-tournament/%s/' % self.ref
        public = APIClient().get(url).json()['data']
        public = public.get('tournament') or public
        self.assertEqual([s['label'] for s in public['game_settings']], ['Half length', 'Team rating'])
        own = client_for(self.org).get(url).json()['data']
        own = own.get('tournament') or own
        self.assertEqual(len(own['game_settings']), 3)

    def test_bad_lists_are_refused_with_a_code(self):
        self.assertEqual(self.save(settings='x').json()['code'], 'SETTINGS_NOT_A_LIST')
        self.assertEqual(self.save(settings=[{'label': ' ', 'value': '1'}]).json()['code'],
                         'SETTING_NEEDS_A_NAME')
        twice = [{'label': 'Half length', 'value': '6'}, {'label': 'half length', 'value': '8'}]
        self.assertEqual(self.save(settings=twice).json()['code'], 'SETTING_NAMED_TWICE')
        self.t.refresh_from_db()
        self.assertEqual(self.t.game_settings, [])

    def test_nobody_but_the_structure_right_writes(self):
        self.assertEqual(self.save(who=self.stranger).status_code, 403)
        self.assertEqual(self.save(who=self.helper).status_code, 403)
        self.assertIn(APIClient().post(self.base, {'settings': LIST}, format='json').status_code, (401, 403))
        self.t.refresh_from_db()
        self.assertEqual(self.t.game_settings, [])

    def test_the_nearest_value_wins_and_says_where_it_came_from(self):
        self.save()
        stage = TournamentStage.objects.create(tournament=self.t, order=0, label='Knockout',
                                               format='single_elimination')
        a, b, c, d = person(), person(), person(), person()
        m1 = match(self.t, a, b)
        m2 = match(self.t, c, d, number=2)
        BracketMatch.objects.filter(pk__in=[m1.pk, m2.pk]).update(stage=stage)
        m1.refresh_from_db()
        m2.refresh_from_db()
        org = client_for(self.org)
        url = '/tournament/%s/stages/%d/game-settings/' % (self.ref, stage.id)
        self.assertEqual(org.post(url, {'values': {'Half length': '7 minutes'}}, format='json').status_code, 200)
        self.assertEqual(org.post(url, {'round': 1, 'values': {'Team rating': 'No cap'}},
                                  format='json').status_code, 200)
        res = org.post('/tournament/%s/matches/%d/game-settings/' % (self.ref, m1.id),
                       {'values': {'Half length': '8 minutes'}}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        m1.refresh_from_db()
        m2.refresh_from_db()
        one = {s['label']: (s['value'], s['from']) for s in game_settings.for_match(m1, everyone=False)}
        two = {s['label']: (s['value'], s['from']) for s in game_settings.for_match(m2, everyone=False)}
        self.assertEqual(one['Half length'], ('8 minutes', 'match'))
        self.assertEqual(two['Half length'], ('7 minutes', 'stage'))
        self.assertEqual(two['Team rating'], ('No cap', 'round'))
        self.assertEqual(two['Referee notes'], ('Watch the lag', 'tournament'))
        # The match row a player reads leaves the staff's notes out.
        self.assertEqual([s['label'] for s in match_row(m2)['game_settings']], ['Half length', 'Team rating'])
        self.assertEqual(len(match_row(m2, private=True)['game_settings']), 2)
        self.assertEqual(len(match_row(m2, staff=True)['game_settings']), 3)

    def test_a_player_in_the_match_never_sees_the_staffs_settings(self):
        self.save()
        a, b = person(), person()
        m = match(self.t, a, b)
        seen = client_for(a).get('/tournament/match/%d/' % m.id).json()['data']['game_settings']
        self.assertEqual([s['label'] for s in seen], ['Half length', 'Team rating'])
        staff = client_for(self.helper).get('/tournament/match/%d/' % m.id).json()['data']['game_settings']
        self.assertEqual(len(staff), 3)

    def test_saving_some_values_keeps_the_others_and_a_blank_clears_one(self):
        self.save()
        a, b = person(), person()
        m = match(self.t, a, b)
        url = '/tournament/%s/matches/%d/game-settings/' % (self.ref, m.id)
        org = client_for(self.org)
        org.post(url, {'values': {'Half length': '8 minutes', 'Referee notes': 'Final'}}, format='json')
        org.post(url, {'values': {'Team rating': 'No cap'}}, format='json')
        m.refresh_from_db()
        self.assertEqual(m.game_settings, {'Half length': '8 minutes', 'Referee notes': 'Final',
                                           'Team rating': 'No cap'})
        org.post(url, {'values': {'Half length': ''}}, format='json')
        m.refresh_from_db()
        self.assertNotIn('Half length', m.game_settings)
        self.assertEqual(m.game_settings['Referee notes'], 'Final')

    def test_a_value_for_a_setting_not_on_the_list_is_refused(self):
        self.save()
        a, b = person(), person()
        m = match(self.t, a, b)
        res = client_for(self.org).post('/tournament/%s/matches/%d/game-settings/' % (self.ref, m.id),
                                        {'values': {'Weather': 'Rain'}}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'UNKNOWN_SETTING')

    def test_a_whole_round_takes_the_value(self):
        self.save()
        a, b, c, d = person(), person(), person(), person()
        m1 = match(self.t, a, b)
        m2 = match(self.t, c, d, number=2)
        res = client_for(self.org).post('/tournament/%s/matches/%d/game-settings/' % (self.ref, m1.id),
                                        {'values': {'Half length': '5 minutes'}, 'whole_round': True},
                                        format='json')
        self.assertEqual(res.json()['data']['changed'], 2)
        m2.refresh_from_db()
        self.assertEqual(m2.game_settings, {'Half length': '5 minutes'})

    def test_another_tournaments_match_is_not_reached(self):
        self.save()
        other = make_tournament(person())
        a, b = person(), person()
        theirs = match(other, a, b)
        res = client_for(self.org).post('/tournament/%s/matches/%d/game-settings/' % (self.ref, theirs.id),
                                        {'values': {'Half length': '1 minute'}}, format='json')
        self.assertEqual(res.status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.game_settings, {})
