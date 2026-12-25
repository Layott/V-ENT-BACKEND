"""A game house sets the stations of a tournament played there (inbox 753)."""
import uuid
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Notification, Organization, OrgMember, Users
from vent_tournament import houses
from vent_tournament.models import BracketMatch, TournamentHouse, TournamentStaff, TournamentStation
from vent_tournament.tests_stage_engine import add_stage, draw, field


def person(name):
    user = Users.objects.create(username=name, email=name + '@example.com', is_active=True, full_name=name)
    user.login_session_token = ('gh' + uuid.uuid4().hex)[:16]
    user.login_session_created_at = timezone.now()
    user.save()
    return user


class GameHouseTests(TestCase):
    def setUp(self):
        self.org, _c, _r = field(4)
        self.t = self.org
        self.organiser = person('gh_org')
        self.t.tournament_creator = self.organiser
        self.t.is_draft = False
        self.t.save()
        stage = add_stage(self.t, 0, 'single_elimination')
        draw(stage, self.organiser)
        for i, name in enumerate(('Station 1', 'Station 2')):
            TournamentStation.objects.create(
                tournament=self.t, name=name, slug=name.lower().replace(' ', '-'), position=i)
        self.match = stage.matches.filter(round_number=1).order_by('match_number').first()
        self.owner, self.manager = person('gh_owner'), person('gh_manager')
        self.member, self.stranger = person('gh_member'), person('gh_stranger')
        self.house = Organization.objects.create(
            org_name='Gamers Den', org_owner=self.owner, org_creator=self.owner, org_type='game_house')
        OrgMember.objects.create(org=self.house, user=self.owner, role='owner')
        OrgMember.objects.create(org=self.house, user=self.manager, role='manager', scopes=['tournaments'])
        OrgMember.objects.create(org=self.house, user=self.member, role='member')

    def call(self, user, path, body=None):
        headers = {'HTTP_AUTHORIZATION': 'Bearer ' + user.login_session_token} if user else {}
        if body is None:
            return self.client.get(path, **headers)
        return self.client.post(path, body, content_type='application/json', **headers)

    def at(self, tail=''):
        return '/tournament/%s/%s' % (self.t.slug, tail)

    def give(self, accept=True):
        res = self.call(self.organiser, self.at('houses/'), {'house': self.house.slug})
        self.assertEqual(res.status_code, 201, res.content)
        ref = res.json()['data']['rows'][0]['ref']
        if accept:
            done = self.call(self.owner, '/organization/%s/hosting/%s/accept/' % (self.house.slug, ref), {})
            self.assertEqual(done.status_code, 200, done.content)
        return ref

    def put(self, user, station='Station 1', **more):
        return self.call(user, self.at('floor/%d/station/' % self.match.id), {'station': station, **more})

    def test_the_house_sets_a_station_only_while_it_hosts(self):
        self.assertEqual(self.put(self.manager).status_code, 404)
        ref = self.give()
        for who, name in ((self.owner, 'Station 1'), (self.manager, 'station-2')):
            res = self.put(who, name)
            self.assertEqual(res.status_code, 200, res.content)
        self.match.refresh_from_db()
        self.assertEqual(self.match.station, 'Station 2')
        self.assertEqual(self.put(self.manager, '').status_code, 200)
        self.match.refresh_from_db()
        self.assertEqual(self.match.station, '')
        res = self.call(self.organiser, self.at('houses/%s/take-back/' % ref), {})
        self.assertEqual(res.json()['data']['rows'], [])
        self.assertEqual(self.put(self.manager).status_code, 404)

    def test_everybody_else_is_told_there_is_no_such_tournament(self):
        self.give()
        for who in (self.member, self.stranger):
            for path in ('floor/', 'houses/'):
                self.assertEqual(self.call(who, self.at(path)).status_code, 404)
            self.assertEqual(self.put(who).status_code, 404)
        self.assertEqual(self.call(self.manager, self.at('houses/')).status_code, 404)
        for path in ('floor/', 'houses/'):
            self.assertEqual(self.call(None, self.at(path)).status_code, 401)
        self.assertEqual(self.put(None).status_code, 401)

    def test_hosting_gives_nothing_but_stations(self):
        self.give()
        res = self.call(self.manager, '/tournament/match/%d/report-score/' % self.match.id,
                        {'score_p1': 3, 'score_p2': 0})
        self.assertIn(res.status_code, (403, 404))
        self.assertEqual(self.call(self.manager, self.at('stations/'), {'name': 'Mine'}).status_code, 403)
        access = self.call(self.manager, self.at('access/')).json()['data']
        self.assertEqual(access['permissions'], [])
        self.assertFalse(access['can_manage'])

    def test_a_helper_who_records_results_has_the_floor_too(self):
        TournamentStaff.objects.create(
            tournament=self.t, user=self.stranger, added_by=self.organiser, permissions=['report'])
        self.assertEqual(self.call(self.stranger, self.at('floor/')).status_code, 200)
        self.assertEqual(self.put(self.stranger).status_code, 200)

    def test_only_a_station_of_this_tournament(self):
        self.give()
        res = self.put(self.manager, 'The sofa')
        self.assertEqual((res.status_code, res.json()['code']), (400, 'UNKNOWN_STATION'))
        TournamentStation.objects.all().delete()
        self.assertEqual(self.put(self.manager, 'Anything').json()['code'], 'UNKNOWN_STATION')

    def test_a_match_of_another_tournament_is_missing(self):
        self.give()
        other, _c, _r = field(4)
        stage = add_stage(other, 0, 'single_elimination')
        draw(stage, self.organiser)
        theirs = stage.matches.first()
        res = self.call(self.manager, self.at('floor/%d/station/' % theirs.id), {'station': 'Station 1'})
        self.assertEqual((res.status_code, res.json()['code']), (404, 'MATCH_NOT_FOUND'))

    def test_a_clash_is_asked_about(self):
        self.give()
        when = timezone.now() + timedelta(hours=2)
        second = (BracketMatch.objects.filter(tournament=self.t, round_number=1)
                  .exclude(pk=self.match.pk).first())
        BracketMatch.objects.filter(pk__in=[self.match.pk, second.pk]).update(scheduled_at=when)
        BracketMatch.objects.filter(pk=second.pk).update(station='Station 1')
        res = self.put(self.manager)
        self.assertEqual((res.status_code, res.json()['code']), (409, 'MATCH_CLASH'))
        self.assertEqual(res.json()['data']['clashes'][0]['kind'], 'station')
        self.assertEqual(self.put(self.manager, allow_clash=True).status_code, 200)

    def test_a_finished_match_stays_where_it_was(self):
        self.give()
        BracketMatch.objects.filter(pk=self.match.pk).update(status='completed')
        self.assertEqual(self.put(self.manager).json()['code'], 'MATCH_NOT_OPEN')

    def test_a_tournament_that_is_over_takes_no_station(self):
        self.give()
        for state, code in (('cancelled', 'TOURNAMENT_CANCELLED'), ('completed', 'TOURNAMENT_FINISHED')):
            type(self.t).objects.filter(pk=self.t.pk).update(status=state)
            for who in (self.manager, self.organiser):
                res = self.put(who)
                self.assertEqual((res.status_code, res.json()['code']), (409, code))
            self.assertEqual(self.call(self.manager, self.at('floor/')).json()['data']['closed'], code)
        self.match.refresh_from_db()
        self.assertFalse(self.match.station)

    def test_a_body_that_names_no_station_is_refused(self):
        self.give()
        self.assertEqual(self.put(self.manager).status_code, 200)
        for body in ({}, {'station': None}, 5, ['Station 1']):
            res = self.call(self.manager, self.at('floor/%d/station/' % self.match.id), body)
            self.assertEqual((res.status_code, res.json()['code']), (400, 'STATION_REQUIRED'))
        self.match.refresh_from_db()
        self.assertEqual(self.match.station, 'Station 1')

    def test_a_deleted_tournament_leaves_the_houses_list(self):
        self.give()
        type(self.t).objects.filter(pk=self.t.pk).update(deleted_at=timezone.now())
        self.assertEqual(self.call(self.manager, '/organization/%s/hosting/' % self.house.slug).json()['data']['rows'], [])

    def test_only_a_game_house_and_only_once(self):
        club = Organization.objects.create(
            org_name='A Club', org_owner=self.owner, org_creator=self.owner, org_type='team')
        self.assertEqual(self.call(self.organiser, self.at('houses/'), {'house': club.slug}).json()['code'],
                         'NOT_A_GAME_HOUSE')
        self.give()
        res = self.call(self.organiser, self.at('houses/'), {'house': self.house.slug})
        self.assertEqual((res.status_code, res.json()['code']), (409, 'HOUSE_ALREADY_ADDED'))
        self.assertEqual([h['name'] for h in self.call(self.organiser, self.at('houses/')).json()['data']['houses']],
                         ['Gamers Den'])

    def test_the_house_is_told_with_a_door_and_sees_its_list(self):
        self.give(accept=False)
        told = {n.user.username: n for n in Notification.objects.filter(title__contains='asks to be played at')}
        self.assertEqual(set(told), {'gh_owner', 'gh_manager'})
        self.assertEqual(told['gh_manager'].link, '/organizations/%s/manage?tab=stations' % self.house.slug)
        path = '/organization/%s/hosting/' % self.house.slug
        rows = self.call(self.manager, path).json()['data']['rows']
        self.assertEqual([r['tournament']['slug'] for r in rows], [self.t.slug])
        self.assertEqual(self.call(self.member, path).status_code, 403)
        self.assertEqual(self.call(None, path).status_code, 401)
        res = self.call(self.member, '%s%s/leave/' % (path, rows[0]['ref']), {})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.call(self.manager, '%s%s/accept/' % (path, rows[0]['ref']), {}).status_code, 200)
        res = self.call(self.manager, '%s%s/leave/' % (path, rows[0]['ref']), {})
        self.assertEqual(res.json()['data']['rows'], [])
        self.assertTrue(Notification.objects.filter(user=self.organiser, title__contains='no longer hosting').exists())
        self.assertEqual(self.call(self.manager, '%s%s/leave/' % (path, rows[0]['ref']), {}).status_code, 404)

    def test_a_house_can_come_back_and_the_history_stays(self):
        ref = self.give()
        self.call(self.organiser, self.at('houses/%s/take-back/' % ref), {})
        self.give()
        self.assertEqual(TournamentHouse.objects.count(), 2)
        self.assertEqual(houses.live(tournament=self.t).count(), 1)

    def test_an_organisation_says_what_it_is(self):
        types = self.client.get('/organization/types/').json()['data']['types']
        self.assertIn({'value': 'game_house', 'label': 'Game house'}, types)
        res = self.call(self.stranger, '/organization/create/', {'name': 'New Den', 'org_type': 'game_house'})
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(res.json()['data']['organization']['capabilities']['hosting'])
        res = self.call(self.stranger, '/organization/create/', {'name': 'Odd', 'org_type': 'castle'})
        self.assertEqual(res.json()['code'], 'UNKNOWN_ORG_TYPE')

    def test_the_type_is_read_again_at_every_door(self):
        # A row left alive by a change nobody saw gives nothing.
        self.give()
        Organization.objects.filter(pk=self.house.pk).update(org_type='team')
        self.assertEqual(self.put(self.manager).status_code, 404)
        with self.assertRaises(houses.NotAGameHouse):
            houses.add(self.t, self.house, self.organiser)

    def test_stopping_being_a_game_house_ends_what_it_hosts(self):
        self.give()
        res = self.call(self.owner, '/organization/%s/update/' % self.house.slug, {'org_type': 'team'})
        self.assertEqual(res.json()['data']['organization']['org_type'], 'team')
        self.assertEqual(self.put(self.manager).status_code, 404)
        self.assertEqual(self.call(self.manager, '/organization/%s/update/' % self.house.slug,
                                   {'org_type': 'game_house'}).status_code, 403)
