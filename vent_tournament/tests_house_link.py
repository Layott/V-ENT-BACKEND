"""A game house's list, its tournaments, and the doors of both (inbox 757):
asked and accepted, hand edits, the organiser picking stations, and what
follows a change. The system's side is in tests_house_system."""
import json
from unittest import mock

from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Notification, Organization, OrgMember
from vent_tournament import house_stations, houses
from vent_tournament.models import (BracketMatch, HouseBranch, HouseStation, TournamentHouse,
                                    TournamentStation)
from vent_tournament.tests_game_houses import person
from vent_tournament.tests_stage_engine import add_stage, draw, field


class HouseBase(TestCase):
    def setUp(self):
        self.t = field(4)[0]
        self.organiser = person('hl_org')
        self.t.tournament_creator = self.organiser
        self.t.is_draft = False
        self.t.save()
        self.stage = add_stage(self.t, 0, 'single_elimination')
        draw(self.stage, self.organiser)
        self.match, self.other = list(
            self.stage.matches.filter(round_number=1).order_by('match_number')[:2])
        self.owner, self.manager, self.member = person('hl_owner'), person('hl_manager'), person('hl_member')
        self.stranger = person('hl_stranger')
        self.house = self.make_house('Gamers Den', self.owner)
        OrgMember.objects.create(org=self.house, user=self.manager, role='manager', scopes=['tournaments'])
        OrgMember.objects.create(org=self.house, user=self.member, role='member')

    def make_house(self, name, owner):
        org = Organization.objects.create(org_name=name, org_owner=owner, org_creator=owner,
                                          org_type='game_house')
        OrgMember.objects.create(org=org, user=owner, role='owner')
        return org

    def call(self, user, path, body=None, method=None):
        headers = {'HTTP_AUTHORIZATION': 'Bearer ' + user.login_session_token} if user else {}
        method = method or ('get' if body is None else 'post')
        kwargs = {} if body is None else {'data': json.dumps(body), 'content_type': 'application/json'}
        return getattr(self.client, method)(path, **kwargs, **headers)

    def ok(self, res, status=200):
        self.assertEqual(res.status_code, status, res.content)
        return res.json()['data']

    def refused(self, res, status, code):
        self.assertEqual((res.status_code, res.json().get('code')), (status, code), res.content)

    def page(self, tail='', org=None):
        return '/organization/%s/house/%s' % ((org or self.house).slug, tail)

    def at(self, tail=''):
        return '/tournament/%s/%s' % (self.t.slug, tail)

    def hosting(self, tail=''):
        return '/organization/%s/hosting/%s' % (self.house.slug, tail)

    def build(self, *names, branch='Ikeja'):
        """A branch with these stations, typed in by hand."""
        data = self.ok(self.call(self.manager, self.page('branches/'), {'name': branch}), 201)
        ref = next(b['ref'] for b in data['structure']['branches'] if b['name'] == branch)
        for name in names:
            data = self.ok(self.call(self.manager, self.page('branches/%s/stations/' % ref),
                                     {'name': name}), 201)
        found = next(b for b in data['structure']['branches'] if b['ref'] == ref)
        return found['ref'], {s['name']: s['ref'] for s in found['stations']}

    def ask(self):
        return self.ok(self.call(self.organiser, self.at('houses/'), {'house': self.house.slug}),
                       201)['rows'][0]['ref']

    def host(self):
        row = self.ask()
        self.ok(self.call(self.manager, self.hosting(row + '/accept/'), {}))
        return row

    def pick(self, row, *refs):
        return self.call(self.organiser, self.at('houses/%s/stations/' % row), {'stations': list(refs)})

    def place(self, match, station, user=None):
        return self.call(user or self.organiser, self.at('floor/%d/station/' % match.id),
                         {'station': station})

    def tied(self, name):
        return TournamentStation.objects.get(tournament=self.t, name=name)


class AskedAndAcceptedTests(HouseBase):
    def test_asked_grants_nothing_until_accepted(self):
        row = self.ask()
        self.assertFalse(houses.hosts(self.manager, self.t))
        self.assertEqual(self.call(self.manager, self.at('floor/')).status_code, 404)
        listed = self.ok(self.call(self.manager, self.hosting()))['rows'][0]
        self.assertEqual((listed['state'], listed['asked_by']), ('asked', 'hl_org'))
        card = self.ok(self.call(self.organiser, self.at('houses/')))['rows'][0]
        self.assertEqual((card['state'], card['accepted_at']), ('asked', None))
        self.assertNotIn('stations', card)
        self.refused(self.pick(row, 'hs_x'), 409, 'HOUSE_NOT_ACCEPTED')

        self.ok(self.call(self.manager, self.hosting(row + '/accept/'), {}))
        self.ok(self.call(self.manager, self.hosting(row + '/accept/'), {}))
        self.assertTrue(houses.hosts(self.manager, self.t))
        self.assertEqual(Notification.objects.filter(user=self.organiser, title__contains='accepted').count(), 1)

    def test_whoever_runs_the_house_is_accepted_at_once(self):
        OrgMember.objects.create(org=self.house, user=self.organiser, role='manager', scopes=['tournaments'])
        self.ask()
        self.assertEqual(TournamentHouse.objects.get().accepted_by, self.organiser)

    def test_only_the_house_answers_and_declining_ends_it(self):
        row = self.ask()
        self.assertEqual(self.call(self.member, self.hosting(row + '/accept/'), {}).status_code, 403)
        self.assertEqual(self.call(self.stranger, self.hosting(row + '/accept/'), {}).status_code, 403)
        self.assertEqual(self.call(None, self.hosting(row + '/accept/'), {}).status_code, 401)
        elsewhere = self.make_house('Other Den', self.stranger)
        self.refused(self.call(self.stranger, '/organization/%s/hosting/%s/accept/' % (elsewhere.slug, row), {}),
                     404, 'HOUSE_NOT_FOUND')
        self.ok(self.call(self.manager, self.hosting(row + '/leave/'), {}))
        self.assertIsNotNone(TournamentHouse.objects.get().ended_at)
        self.assertTrue(Notification.objects.filter(user=self.organiser, title__contains='declined').exists())
        self.refused(self.call(self.manager, self.hosting(row + '/accept/'), {}), 404, 'HOUSE_NOT_FOUND')


class ByHandTests(HouseBase):
    def test_who_may_edit_and_see(self):
        self.assertEqual(self.call(None, self.page()).status_code, 401)
        for who in (self.member, self.stranger):
            self.assertEqual(self.call(who, self.page()).status_code, 403)
            self.assertEqual(self.call(who, self.page('branches/'), {'name': 'X'}).status_code, 403)
        data = self.ok(self.call(self.manager, self.page()))
        self.assertEqual((data['may_connect'], data['system']), (False, None))
        self.assertNotIn('systems', data)
        self.assertEqual(self.ok(self.call(self.owner, self.page()))['systems'], [])
        club = Organization.objects.create(org_name='A Club', org_owner=self.owner,
                                           org_creator=self.owner, org_type='team')
        OrgMember.objects.create(org=club, user=self.owner, role='owner')
        self.refused(self.call(self.owner, self.page(org=club)), 400, 'NOT_A_GAME_HOUSE')

    def test_edit_and_remove(self):
        branch, refs = self.build('PS5 1', 'PS5 2')
        self.refused(self.call(self.manager, self.page('branches/'), {'name': 'ikeja'}), 409,
                     'BRANCH_NAME_TAKEN')
        self.refused(self.call(self.manager, self.page('branches/%s/stations/' % branch), {'name': 'ps5 1'}),
                     409, 'HOUSE_STATION_NAME_TAKEN')
        self.refused(self.call(self.manager, self.page('stations/%s/' % refs['PS5 2']), {'name': 'PS5 1'},
                               'patch'), 409, 'HOUSE_STATION_NAME_TAKEN')
        data = self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 2']),
                                 {'kind': 'pc', 'players': 4, 'working': False}, 'patch'))
        second = data['structure']['branches'][0]['stations'][1]
        self.assertEqual((second['name'], second['kind'], second['players'], second['working']),
                         ('PS5 2', 'pc', 4, False))
        self.ok(self.call(self.manager, self.page('branches/%s/' % branch), {'location': 'Lagos'}, 'patch'))
        data = self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']), method='delete'))
        self.assertEqual(len(data['structure']['branches'][0]['stations']), 1)
        data = self.ok(self.call(self.manager, self.page('branches/%s/' % branch), method='delete'))
        self.assertEqual(data['structure']['branches'], [])
        self.assertEqual(HouseStation.objects.filter(removed_at__isnull=True).count(), 0)

    def test_bad_bodies_are_400(self):
        branch, _ = self.build()
        for body in (None, [], 'x', 5, {'name': None}, {'name': ['a']}):
            for path in ('branches/', 'branches/%s/stations/' % branch):
                res = self.client.post(self.page(path), json.dumps(body), content_type='application/json',
                                       HTTP_AUTHORIZATION='Bearer ' + self.manager.login_session_token)
                self.assertEqual(res.status_code, 400, (body, path, res.content))
        for wrong in ({'consoles': 3}, {'players': 0}, {'kind': 'sofa'}):
            res = self.call(self.manager, self.page('branches/%s/stations/' % branch), dict(name='A', **wrong))
            self.refused(res, 400, 'INVALID_INPUT')

    def test_another_houses_rows_are_missing(self):
        branch, refs = self.build('PS5 1')
        elsewhere = self.make_house('Other Den', self.stranger)
        for method, tail, code in (
                ('patch', 'branches/%s/' % branch, 'BRANCH_NOT_FOUND'),
                ('delete', 'branches/%s/' % branch, 'BRANCH_NOT_FOUND'),
                ('patch', 'stations/%s/' % refs['PS5 1'], 'HOUSE_STATION_NOT_FOUND'),
                ('delete', 'stations/%s/' % refs['PS5 1'], 'HOUSE_STATION_NOT_FOUND')):
            res = self.call(self.stranger, self.page(tail, elsewhere), {'name': 'Mine'}, method)
            self.refused(res, 404, code)
        self.refused(self.call(self.stranger, self.page('branches/%s/stations/' % branch, elsewhere),
                               {'name': 'Mine'}), 404, 'BRANCH_NOT_FOUND')


class InTournamentTests(HouseBase):
    def test_the_organiser_picks_and_names_never_clash(self):
        _, ikeja = self.build('PS5 1', 'PS5 2')
        _, lekki = self.build('PS5 1', branch='Lekki')
        row = self.host()
        TournamentStation.objects.create(tournament=self.t, name='Desk', slug='desk')
        data = self.ok(self.pick(row, ikeja['PS5 1'], lekki['PS5 1'], ikeja['PS5 2']))
        self.assertEqual([s.name for s in TournamentStation.objects.filter(tournament=self.t)],
                         ['Desk', 'PS5 1', 'PS5 1, Lekki', 'PS5 2'])
        self.assertTrue(all(s['added'] for s in data['rows'][0]['stations']))
        self.assertIsNone(data['rows'][0]['system'])
        self.ok(self.pick(row, ikeja['PS5 1']))
        self.assertEqual(TournamentStation.objects.filter(tournament=self.t).count(), 4)
        shown = self.ok(self.call(None, self.at('stations/')))['stations']
        self.assertEqual([(s['from_house'], s['working']) for s in shown[:2]],
                         [(None, True), ('Gamers Den', True)])

    def test_every_station_payload_says_working_and_whose(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']), {'working': False}, 'patch'))
        listed = self.ok(self.call(None, self.at('stations/')))['stations'][0]
        board = self.ok(self.call(None, self.at('stations/ps5-1/board/')))
        floor = self.ok(self.call(self.manager, self.at('floor/')))['stations'][0]
        studio = self.ok(self.call(self.organiser, self.at('studio/matches/')))['stations'][0]
        for payload in (listed, board, floor, studio):
            self.assertEqual((payload['working'], payload['from_house']), (False, 'Gamers Den'))

    def test_only_working_stations_of_that_house(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']), {'working': False}, 'patch'))
        self.refused(self.pick(row, refs['PS5 1']), 404, 'HOUSE_STATION_NOT_FOUND')
        self.refused(self.pick(row, 'hs_nothing'), 404, 'HOUSE_STATION_NOT_FOUND')
        for body in ({}, {'stations': 'x'}, {'stations': []}, {'stations': [1]}, [1]):
            res = self.call(self.organiser, self.at('houses/%s/stations/' % row), body)
            self.refused(res, 400, 'INVALID_INPUT')
        self.assertEqual(self.call(self.manager, self.at('houses/%s/stations/' % row),
                                   {'stations': [refs['PS5 1']]}).status_code, 404)
        self.refused(self.pick('gh_nothing', refs['PS5 1']), 404, 'HOUSE_NOT_FOUND')

    def test_a_rename_follows_with_its_old_address_and_matches(self):
        branch, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))
        self.ok(self.place(self.match, 'PS5 1', self.manager))
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']),
                          {'name': 'Stage left', 'consoles': 2}, 'patch'))
        station = self.tied('Stage left')
        self.assertEqual((station.slug, station.previous_slugs, station.consoles), ('stage-left', ['ps5-1'], 2))
        self.match.refresh_from_db()
        self.assertEqual(self.match.station, 'Stage left')

    def test_a_tournament_that_is_over_keeps_its_names(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))
        type(self.t).objects.filter(pk=self.t.pk).update(status='completed')
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']), {'name': 'New'}, 'patch'))
        self.tied('PS5 1')

    def test_name_and_consoles_are_the_houses(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))
        path = self.at('stations/ps5-1/')
        for body in ({'name': 'Mine'}, {'consoles': 2}):
            self.refused(self.call(self.organiser, path, body), 409, 'STATION_FROM_HOUSE')
        self.ok(self.call(self.organiser, path, {'name': 'PS5 1', 'consoles': 1, 'note': 'by the door',
                                                 'streamed': True}))
        self.ok(self.call(self.organiser, path + 'delete/', {}))

    def test_a_broken_or_removed_station_takes_no_new_match(self):
        _, refs = self.build('PS5 1', 'PS5 2')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1'], refs['PS5 2']))
        self.ok(self.place(self.match, 'PS5 1'))
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']), {'working': False}, 'patch'))
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 2']), method='delete'))
        self.ok(self.place(self.match, 'PS5 1'))
        for name in ('PS5 1', 'PS5 2'):
            self.refused(self.place(self.other, name), 409, 'STATION_NOT_WORKING')
        self.assertEqual([s['working'] for s in self.ok(self.call(None, self.at('stations/')))['stations']],
                         [False, False])
        self.ok(self.place(self.match, ''))

    def test_however_hosting_ends_unused_stations_go_and_used_ones_stay(self):
        _, refs = self.build('PS5 1', 'PS5 2')

        def change_type():
            self.assertTrue(self.house.change_type('team', self.owner))

        row = self.host()
        for end in (lambda: self.call(self.organiser, self.at('houses/%s/take-back/' % row), {}),
                    lambda: self.call(self.manager, self.hosting(row + '/leave/'), {}),
                    change_type):
            if not houses.live(tournament=self.t).exists():
                row = self.host()
            self.ok(self.pick(row, refs['PS5 1'], refs['PS5 2']))
            self.ok(self.place(self.match, 'PS5 1'))
            end()
            self.assertFalse(houses.live(tournament=self.t).exists())
            self.assertEqual(list(TournamentStation.objects.filter(tournament=self.t)
                                  .values_list('name', 'house_station')), [('PS5 1', None)])

    def test_taking_a_house_back_and_adding_it_again_leaves_the_same_list(self):
        _, ikeja = self.build('PS5 1', 'PS5 2')
        _, lekki = self.build('PS5 1', branch='Lekki')
        picked = (ikeja['PS5 1'], lekki['PS5 1'], ikeja['PS5 2'])

        def listed():
            return sorted(TournamentStation.objects.filter(tournament=self.t)
                          .values_list('name', 'house_station__ref'))

        row = self.host()
        self.ok(self.pick(row, *picked))
        first = listed()
        self.ok(self.place(self.match, 'PS5 1, Lekki'))
        self.ok(self.place(self.other, 'PS5 2'))
        for _ in range(2):
            self.ok(self.call(self.organiser, self.at('houses/%s/take-back/' % row), {}))
            row = self.host()
            self.ok(self.pick(row, *picked))
            self.assertEqual(listed(), first)

    def test_a_typed_station_of_the_same_name_becomes_the_houses(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        typed = TournamentStation.objects.create(tournament=self.t, name='ps5 1', slug='ps5-1')
        self.ok(self.place(self.match, 'ps5 1'))
        self.ok(self.pick(row, refs['PS5 1']))
        station = TournamentStation.objects.get(tournament=self.t)
        self.assertEqual((station.pk, station.name, station.house_station.ref),
                         (typed.pk, 'PS5 1', refs['PS5 1']))
        self.match.refresh_from_db()
        self.assertEqual(self.match.station, 'PS5 1')

    def test_a_station_typed_in_at_the_same_moment_is_a_409(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        with mock.patch.object(TournamentStation.objects, 'create', side_effect=IntegrityError):
            self.refused(self.pick(row, refs['PS5 1']), 409, 'HOUSE_STATION_NAME_TAKEN')

    def test_a_station_that_vanishes_while_a_rename_follows_is_skipped(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))

        def vanish(tournament):
            TournamentStation.objects.all().delete()
            return None

        with mock.patch('vent_tournament.house_stations.stations.closed', side_effect=vanish):
            self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']),
                              {'name': 'New'}, 'patch'))

    def test_saving_a_station_cannot_write_an_old_name_back(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))
        stale = self.tied('PS5 1')
        self.ok(self.call(self.manager, self.page('stations/%s/' % refs['PS5 1']), {'name': 'New'}, 'patch'))
        with mock.patch('vent_tournament.views_stations.stations.resolve', return_value=(stale, False)):
            self.ok(self.call(self.organiser, self.at('stations/ps5-1/'), {'note': 'by the door'}))
        self.assertEqual(self.tied('New').note, 'by the door')

    def test_bodies_that_are_not_objects_are_400_never_500(self):
        branch, refs = self.build('PS5 1')
        row = self.host()
        taking = (
            (self.manager, 'post', self.page('branches/')),
            (self.manager, 'patch', self.page('branches/%s/' % branch)),
            (self.manager, 'post', self.page('branches/%s/stations/' % branch)),
            (self.manager, 'patch', self.page('stations/%s/' % refs['PS5 1'])),
            (self.owner, 'post', self.page('connect/')),
            (self.organiser, 'post', self.at('houses/%s/stations/' % row)))
        bodyless = ((self.owner, self.page('disconnect/')),
                    (self.manager, self.hosting(row + '/accept/')))
        for raw in ('5', 'true', 'null', '"x"', '[]'):
            for user, method, path in taking:
                res = getattr(self.client, method)(
                    path, raw, content_type='application/json',
                    HTTP_AUTHORIZATION='Bearer ' + user.login_session_token)
                self.assertEqual(res.status_code, 400, (raw, method, path, res.content))
                self.assertTrue(res.json().get('code'), (raw, path, res.content))
            for user, path in bodyless:
                res = self.client.post(path, raw, content_type='application/json',
                                       HTTP_AUTHORIZATION='Bearer ' + user.login_session_token)
                self.assertLess(res.status_code, 500, (raw, path, res.content))

    def test_deleting_the_house_or_the_tournament_still_works(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        self.ok(self.pick(row, refs['PS5 1']))
        self.house.delete()
        self.assertIsNone(TournamentStation.objects.get(tournament=self.t).house_station_id)
        self.assertFalse(HouseBranch.objects.exists())
        self.t.delete()

    def test_one_tournament_keeps_64_stations(self):
        _, refs = self.build('PS5 1')
        row = self.host()
        TournamentStation.objects.bulk_create(
            [TournamentStation(tournament=self.t, name=str(n), slug=str(n)) for n in range(64)])
        self.refused(self.pick(row, refs['PS5 1']), 400, 'TOO_MANY_STATIONS')
        # Room for one of the two: neither is added.
        TournamentStation.objects.filter(name='0').delete()
        _, more = self.build('A', 'B', branch='Lekki')
        self.refused(self.pick(row, more['A'], more['B']), 400, 'TOO_MANY_STATIONS')
        self.assertEqual(TournamentStation.objects.filter(tournament=self.t).count(), 63)

    def test_hand_limits(self):
        branch, _ = self.build()
        HouseStation.objects.bulk_create(
            [HouseStation(branch_id=HouseBranch.objects.get().pk, name=str(n), ref='hs_%d' % n)
             for n in range(house_stations.MAX_STATIONS)])
        self.refused(self.call(self.manager, self.page('branches/%s/stations/' % branch), {'name': 'More'}),
                     400, 'TOO_MANY_HOUSE_STATIONS')
        HouseBranch.objects.bulk_create(
            [HouseBranch(organization=self.house, name='b%d' % n, ref='hb_%d' % n)
             for n in range(house_stations.MAX_BRANCHES)])
        self.refused(self.call(self.manager, self.page('branches/'), {'name': 'More'}), 400, 'TOO_MANY_BRANCHES')
