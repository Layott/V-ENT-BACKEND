"""A game house's own system (inbox 757): connecting it, its API, what it may
read and set, and what it is told."""
import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.utils import timezone

from vent_partners import house_links, house_read, studio_signing
from vent_partners.models import (HouseLink, HouseSystem, PartnerApiKey, StudioDelivery)
from vent_partners.tests_api import make_partner
from vent_partners.tests_studio_delivery import POST, PUBLIC, answer
from vent_tournament.models import (BracketMatch, HouseStation, TournamentHouse, TournamentStation)
from vent_tournament.tests_house_link import HouseBase

HOOK = 'https://arena.test/vent'


def system(name, scopes=('houses:manage',), owner=None):
    extra = {'owner': owner} if owner else {}
    partner = make_partner(name=name, approved_scopes=list(scopes), **extra)
    _key, secret = PartnerApiKey.issue(partner, scopes=list(scopes))
    return partner, {'HTTP_AUTHORIZATION': 'Bearer %s' % secret}


def station(sid, name, **more):
    return {'id': sid, 'name': name, **more}


class SystemBase(HouseBase):
    def setUp(self):
        super().setUp()
        self.partner, self.key = system('Arena Software')
        self.stranger_partner, self.stranger_key = system('Other Software')
        self.posted = []

        def post(url, data=None, headers=None, **kwargs):
            self.posted.append((url, data, headers))
            return answer(200)

        for target, stand_in in ((POST, post), (PUBLIC, lambda url: True)):
            patcher = mock.patch(target, side_effect=stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def api(self, tail='', body=None, method=None, key=None):
        method = method or ('get' if body is None else 'post')
        kwargs = {} if body is None else {'data': json.dumps(body), 'content_type': 'application/json'}
        return getattr(self.client, method)('/api/v1/houses/' + tail, **kwargs, **(key or self.key))

    def mine(self, tail):
        return '%s/%s' % (self.house.slug, tail)

    def connect(self):
        self.ok(self.call(self.owner, self.page('connect/'), {'system': self.partner.slug}), 201)

    def hook(self):
        return self.ok(self.api('webhook/', {'url': HOOK}, 'put'))['signing_secret']

    def send(self, *branches):
        return self.api(self.mine('structure/'), {'branches': list(branches)}, 'put')

    def ikeja(self, *stations):
        return {'id': 'b1', 'name': 'Ikeja', 'stations': list(stations)}

    def events(self):
        return [d.event for d in StudioDelivery.objects.filter(system__isnull=False).order_by('id')]

    def private(self):
        type(self.t).objects.filter(pk=self.t.pk).update(tournament_visibility='private')


class ConnectTests(SystemBase):
    def test_only_the_owner_or_an_admin_connects(self):
        body = {'system': self.partner.slug}
        for who in (self.manager, self.member, self.stranger):
            self.assertEqual(self.call(who, self.page('connect/'), body).status_code, 403)
            self.assertEqual(self.call(who, self.page('disconnect/'), {}).status_code, 403)
        self.assertEqual(self.call(None, self.page('connect/'), body).status_code, 401)
        plain, _ = system('No Scope', scopes=['tournaments:read'])
        self.refused(self.call(self.owner, self.page('connect/'), {'system': plain.slug}), 400,
                     'SYSTEM_NOT_AVAILABLE')
        self.refused(self.call(self.owner, self.page('disconnect/'), {}), 404, 'HOUSE_NOT_CONNECTED')
        data = self.ok(self.call(self.owner, self.page('connect/'), body), 201)
        self.assertEqual(data['system']['name'], 'Arena Software')
        self.refused(self.call(self.owner, self.page('connect/'), body), 409, 'HOUSE_ALREADY_CONNECTED')

    def test_the_list_is_the_systems_while_connected(self):
        branch, refs = self.build('PS5 1')
        self.connect()
        for method, tail in (('post', 'branches/'), ('patch', 'branches/%s/' % branch),
                             ('delete', 'branches/%s/' % branch),
                             ('post', 'branches/%s/stations/' % branch),
                             ('patch', 'stations/%s/' % refs['PS5 1']),
                             ('delete', 'stations/%s/' % refs['PS5 1'])):
            self.refused(self.call(self.manager, self.page(tail), {'name': 'X'}, method), 409,
                         'HOUSE_KEPT_BY_SYSTEM')
        self.ok(self.call(self.owner, self.page('disconnect/'), {}))
        self.ok(self.call(self.manager, self.page('branches/'), {'name': 'Lekki'}), 201)
        self.refused(self.api(self.mine('structure/')), 404, 'HOUSE_NOT_CONNECTED')
        self.assertIsNotNone(HouseLink.objects.get().ended_at)

    def test_connecting_and_leaving_are_told(self):
        self.hook()
        with self.captureOnCommitCallbacks(execute=True):
            self.connect()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok(self.call(self.owner, self.page('disconnect/'), {}))
        self.assertEqual(self.events(), ['house_connected', 'house_disconnected'])
        self.assertEqual(json.loads(self.posted[0][1])['house'], self.house.slug)

    def test_a_partner_deleted_or_suspended(self):
        self.connect()
        self.partner.status = 'suspended'
        self.partner.save()
        self.assertEqual(self.api(self.mine('structure/')).status_code, 403)
        self.ok(self.call(self.owner, self.page('disconnect/'), {}))
        self.hook_owner = None
        self.partner.delete()
        self.assertFalse(HouseLink.objects.exists())


class StructureTests(SystemBase):
    def test_keys_and_scope(self):
        self.connect()
        self.assertEqual(self.api(key={'HTTP_AUTHORIZATION': 'Bearer nonsense'}).status_code, 401)
        _plain, key = system('Reader', scopes=['tournaments:read'])
        self.refused(self.api(key=key), 403, 'SCOPE_REQUIRED')
        self.assertEqual([h['slug'] for h in self.ok(self.api())['houses']], [self.house.slug])
        self.assertEqual(self.ok(self.api(key=self.stranger_key))['houses'], [])
        for method, body in (('get', None), ('put', {'branches': []})):
            self.refused(self.api(self.mine('structure/'), body, method, key=self.stranger_key),
                         404, 'HOUSE_NOT_CONNECTED')
            self.refused(self.api('nowhere/structure/', body, method), 404, 'HOUSE_NOT_CONNECTED')

    def test_adopted_by_name_matched_by_id_and_removed(self):
        _, refs = self.build('PS5 1', 'Old')
        self.connect()
        data = self.ok(self.send(self.ikeja(station('s1', 'ps5 1', players=2, price=500),
                                            station('s2', 'PC', kind='pc'))))
        rows = data['branches'][0]['stations']
        self.assertEqual(rows[0]['ref'], refs['PS5 1'])
        self.assertEqual([(r['id'], r['name'], r['kind']) for r in rows],
                         [('s1', 'ps5 1', 'console'), ('s2', 'PC', 'pc')])
        self.assertIsNotNone(HouseStation.objects.get(ref=refs['Old']).removed_at)
        self.assertIsNotNone(HouseLink.objects.get().last_sent_at)

        again = self.ok(self.send(self.ikeja(station('s2', 'PC 9', kind='pc'))))
        self.assertEqual(again['branches'][0]['stations'][0]['ref'], rows[1]['ref'])
        back = self.ok(self.send(self.ikeja(station('s1', 'PS5 1'), station('s2', 'PC 9'))))
        self.assertEqual(back['branches'][0]['stations'][0]['ref'], refs['PS5 1'])
        self.assertEqual(self.ok(self.send())['branches'], [])

    def test_bad_lists_change_nothing(self):
        self.connect()
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'))))
        before = self.ok(self.api(self.mine('structure/')))
        twice_id = self.ikeja(station('s1', 'A'), station('s1', 'B'))
        twice_name = self.ikeja(station('s1', 'A'), station('s2', 'a'))
        for bad in (None, [], 'x', 5, {}, {'branches': None}, {'branches': [None]},
                    {'branches': ['x']}, {'branches': [{'id': 'b1', 'name': 'I', 'stations': None}]},
                    {'branches': [{'name': 'No id'}]}, {'branches': [twice_id]},
                    {'branches': [twice_name]},
                    {'branches': [self.ikeja(), {'id': 'b1', 'name': 'Two'}]},
                    {'branches': [self.ikeja(station('s1', 'A', consoles=5))]},
                    {'branches': [self.ikeja(station('s1', 'N' * 41))]},
                    {'branches': [self.ikeja(station('s1', 'A', working='perhaps'))]}):
            res = self.client.put('/api/v1/houses/' + self.mine('structure/'), json.dumps(bad),
                                  content_type='application/json', **self.key)
            self.refused(res, 400, 'BAD_STRUCTURE')
            self.assertTrue(res.json()['data']['problems'], bad)
        self.refused(self.send(*[{'id': 'b%d' % n, 'name': 'b%d' % n} for n in range(51)]), 400,
                     'TOO_MANY_BRANCHES')
        self.refused(self.send(self.ikeja(*[station(str(n), str(n)) for n in range(301)])), 400,
                     'TOO_MANY_HOUSE_STATIONS')
        self.assertEqual(self.ok(self.api(self.mine('structure/'))), before)

    def test_a_rename_is_carried_into_the_tournament(self):
        self.connect()
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'))))
        row = self.host()
        ref = HouseStation.objects.get().ref
        self.ok(self.pick(row, ref))
        self.ok(self.place(self.match, 'PS5 1'))
        self.ok(self.send(self.ikeja(station('s1', 'Booth', consoles=2))))
        found = self.tied('Booth')
        self.assertEqual((found.consoles, found.previous_slugs), (2, ['ps5-1']))
        self.match.refresh_from_db()
        self.assertEqual(self.match.station, 'Booth')
        self.ok(self.send(self.ikeja()))
        self.refused(self.place(self.other, 'Booth'), 409, 'STATION_NOT_WORKING')


class TournamentTests(SystemBase):
    def setUp(self):
        super().setUp()
        self.private()
        self.connect()
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'), station('s2', 'PS5 2'))))
        self.row = self.ask()

    def one(self, tail='', body=None, key=None):
        return self.api(self.mine('tournaments/%s/%s' % (self.t.slug, tail)), body, key=key)

    def write(self, body, match=None, **kwargs):
        return self.one('matches/%d/station/' % (match or self.match).id, body, **kwargs)

    def test_while_asked_only_the_summary(self):
        listed = self.ok(self.api(self.mine('tournaments/')))['tournaments']
        self.assertEqual(listed[0]['state'], 'asked')
        self.assertEqual(sorted(listed[0]['tournament']), ['end_date', 'entrants', 'game', 'organiser',
                                                           'slug', 'start_date', 'status', 'title'])
        self.refused(self.one(), 409, 'HOUSE_NOT_ACCEPTED')
        self.refused(self.write({'station': 's1'}), 409, 'HOUSE_NOT_ACCEPTED')
        res = self.client.get('/api/v1/tournaments/%s/structure/' % self.t.slug, **self.key)
        self.assertNotEqual(res.status_code, 200)

    def test_accept_read_and_set_by_the_houses_own_id(self):
        self.ok(self.one('accept/', {}))
        self.ok(self.pick(self.row, *HouseStation.objects.values_list('ref', flat=True)))
        self.ok(self.write({'station': 's2'}))
        data = self.ok(self.one())
        self.assertEqual(data['show_on'], 'screens')
        self.assertEqual(data['tournament']['slug'], self.t.slug)
        self.assertEqual(data['stages'][0]['order'], 0)
        first = next(m for m in data['matches'] if m['match_id'] == self.match.id)
        self.assertEqual(first['station'], {'slug': 'ps5-2', 'name': 'PS5 2', 'house_station_id': 's2'})
        self.assertTrue(first['participant_1'] and first['participant_2_name'])
        self.assertEqual(len(data['standings']), 1)
        self.assertEqual([s['house_station_id'] for s in data['stations']], ['s1', 's2'])
        self.ok(self.write({'station': 'ps5-1'}))
        self.ok(self.write({'station': ''}))
        self.refused(self.write({'station': 'The sofa'}), 400, 'UNKNOWN_STATION')
        for body in ({}, {'station': None}, [1]):
            self.refused(self.write(body), 400, 'STATION_REQUIRED')
        self.refused(self.one('matches/999999/station/', {'station': ''}), 404, 'MATCH_NOT_FOUND')

    def test_a_clash_and_a_broken_station(self):
        self.ok(self.one('accept/', {}))
        self.ok(self.pick(self.row, *HouseStation.objects.values_list('ref', flat=True)))
        BracketMatch.objects.filter(pk__in=[self.match.pk, self.other.pk]).update(scheduled_at=timezone.now())
        self.ok(self.write({'station': 's1'}))
        self.refused(self.write({'station': 's1'}, self.other), 409, 'MATCH_CLASH')
        self.ok(self.write({'station': 's1', 'allow_clash': True}, self.other))
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'), station('s2', 'PS5 2', working=False))))
        self.refused(self.write({'station': 's2'}), 409, 'STATION_NOT_WORKING')

    def test_a_private_tournament_stays_404_on_the_ordinary_endpoints(self):
        both, key = system('Both', scopes=[
            'houses:manage', 'tournaments:read', 'tournaments:brackets:read',
            'tournaments:participants:read', 'tournaments:structure:read',
            'tournaments:stations:write'])
        HouseLink.objects.update(partner=both)
        self.ok(self.api(self.mine('tournaments/%s/accept/' % self.t.slug), {}, key=key))
        self.ok(self.api(self.mine('tournaments/%s/' % self.t.slug), key=key))
        base = '/api/v1/tournaments/%s/' % self.t.slug
        for tail in ('', 'participants/', 'bracket/', 'stations/', 'structure/'):
            res = self.client.get(base + tail, **key)
            self.assertEqual(res.status_code, 404, (tail, res.content))
        res = self.client.post(base + 'matches/%d/station/' % self.match.id, json.dumps({'station': ''}),
                               content_type='application/json', **key)
        self.assertEqual(res.status_code, 404, res.content)
        self.assertNotIn(self.t.slug, self.client.get('/api/v1/tournaments/', **key).content.decode())

    def test_an_id_of_the_houses_own_never_falls_back_to_a_name(self):
        self.ok(self.one('accept/', {}))
        refs = dict(HouseStation.objects.values_list('external_id', 'ref'))
        self.ok(self.pick(self.row, refs['s1']))
        TournamentStation.objects.create(tournament=self.t, name='s2', slug='s2')
        self.refused(self.write({'station': 's2'}), 400, 'UNKNOWN_STATION')
        self.ok(self.write({'station': 's1'}))

    def test_another_house_and_another_partner_are_missing(self):
        self.ok(self.one('accept/', {}))
        other_owner = self.stranger
        elsewhere = self.make_house('Other Den', other_owner)
        self.ok(self.call(other_owner, '/organization/%s/house/connect/' % elsewhere.slug,
                          {'system': self.stranger_partner.slug}), 201)
        for tail, body in (('', None), ('accept/', {}), ('decline/', {}),
                           ('matches/%d/station/' % self.match.id, {'station': ''})):
            path = '%s/tournaments/%s/%s' % (elsewhere.slug, self.t.slug, tail)
            self.refused(self.api(path, body, key=self.stranger_key), 404, 'TOURNAMENT_NOT_FOUND')
            self.refused(self.one(tail, body, key=self.stranger_key), 404, 'HOUSE_NOT_CONNECTED')
        self.assertEqual(TournamentHouse.objects.filter(ended_at__isnull=True).count(), 1)

    def test_decline_ends_it(self):
        self.ok(self.one('decline/', {}))
        self.refused(self.one(), 404, 'TOURNAMENT_NOT_FOUND')
        self.assertIsNotNone(TournamentHouse.objects.get().ended_at)


class ToldTests(SystemBase):
    def setUp(self):
        super().setUp()
        self.private()
        self.secret = self.hook()
        self.connect()
        StudioDelivery.objects.all().delete()

    def told(self):
        return [e for e in self.events() if e != 'ping']

    def run_cron(self):
        out = StringIO()
        call_command('studio_run', stdout=out)

    def test_asked_accepted_ended_signed_and_small(self):
        with self.captureOnCommitCallbacks(execute=True):
            row = self.ask()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok(self.call(self.manager, self.hosting(row + '/accept/'), {}))
        url, body, headers = self.posted[-1]
        self.assertEqual(url, HOOK)
        studio_signing.verify([self.secret], 'POST', '/vent', 'arena.test', headers, body,
                              now=int(headers['V-Ent-Timestamp']))
        sent = json.loads(body)
        self.assertEqual((sent['event'], sent['house'], sent['environment']),
                         ('tournament_accepted', self.house.slug, 'live'))
        self.assertNotIn('game', sent)
        self.assertEqual(sent['data'], {'slug': self.t.slug, 'title': self.t.tournament_title})
        with self.captureOnCommitCallbacks(execute=True):
            self.ok(self.call(self.organiser, self.at('houses/%s/take-back/' % row), {}))
        self.assertEqual(self.told(), ['tournament_asked', 'tournament_accepted', 'tournament_ended'])
        self.assertEqual(json.loads(self.posted[-1][1])['data']['reason'], 'taken_back')

    def test_the_other_reasons(self):
        row = self.ask()
        self.ok(self.call(self.manager, self.hosting(row + '/leave/'), {}))
        row = self.host()
        self.ok(self.call(self.manager, self.hosting(row + '/leave/'), {}))
        self.host()
        self.house.change_type('team', self.owner)
        ended = StudioDelivery.objects.filter(event='tournament_ended').order_by('id')
        self.assertEqual([d.payload['reason'] for d in ended], ['declined', 'left', 'not_a_game_house'])
        self.assertEqual(self.events()[-1], 'house_disconnected')

    def test_one_change_told_once(self):
        self.host()
        StudioDelivery.objects.all().delete()
        self.run_cron()
        self.assertEqual(self.told(), [])
        with self.captureOnCommitCallbacks(execute=True):
            self.match.scheduled_at = timezone.now()
            self.match.save()
            self.match.save()
        self.assertEqual(self.told(), ['tournament_changed'])
        self.assertEqual(json.loads(self.posted[-1][1])['data']['slug'], self.t.slug)
        with self.captureOnCommitCallbacks(execute=True):
            self.match.save()
        self.run_cron()
        self.assertEqual(self.told(), ['tournament_changed'])

    def test_a_bulk_write_is_caught_by_the_cron(self):
        self.host()
        StudioDelivery.objects.all().delete()
        BracketMatch.objects.filter(pk=self.match.pk).update(score_p1=3)
        self.run_cron()
        self.run_cron()
        self.assertEqual(self.told(), ['tournament_changed'])
        self.assertEqual(StudioDelivery.objects.get().status, 'delivered')

    def test_out_of_order_is_told(self):
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'))))
        row = self.host()
        self.ok(self.pick(row, HouseStation.objects.get().ref))
        self.run_cron()
        StudioDelivery.objects.all().delete()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok(self.send(self.ikeja(station('s1', 'PS5 1', working=False))))
        self.assertEqual(self.told(), ['tournament_changed'])

    def test_telling_never_breaks_a_save_and_costs_nothing_elsewhere(self):
        self.host()
        with mock.patch('vent_partners.house_read.view', side_effect=RuntimeError('boom')), \
                self.assertLogs('vent_partners.house_links', 'WARNING'), \
                self.captureOnCommitCallbacks(execute=True):
            self.match.score_p1 = 1
            self.match.save()
        with self.assertNumQueries(0):
            house_links.touched(self.t.pk)


class ReviewTests(SystemBase):
    def setUp(self):
        super().setUp()
        self.connect()

    def lekki(self, *stations):
        return {'id': 'b2', 'name': 'Lekki', 'stations': list(stations)}

    def test_a_station_id_is_used_once_in_the_house(self):
        res = self.send(self.ikeja(station('s1', 'A')), self.lekki(station('s1', 'B')))
        self.refused(res, 400, 'BAD_STRUCTURE')
        self.assertFalse(HouseStation.objects.exists())

    def test_names_that_differ_only_by_accent_are_one_name(self):
        res = self.send(self.ikeja(station('s1', 'Cafe'), station('s2', 'Caf\u00e9')))
        self.refused(res, 400, 'BAD_STRUCTURE')

    def test_a_moved_station_is_the_same_station_and_keeps_its_ties(self):
        self.ok(self.send(self.ikeja(station('s1', 'PS5 1'), station('s2', 'PS5 2')),
                          self.lekki(station('s3', 'PS5 1'))))
        before = HouseStation.objects.get(external_id='s1').ref
        row = self.host()
        self.ok(self.pick(row, before, HouseStation.objects.get(external_id='s3').ref))
        self.ok(self.send(self.ikeja(station('s2', 'PS5 2')),
                          self.lekki(station('s3', 'PS5 1'), station('s1', 'PS5 1 bis'))))
        moved = HouseStation.objects.get(external_id='s1')
        self.assertEqual((moved.ref, moved.branch.name, moved.removed_at), (before, 'Lekki', None))
        self.assertEqual(self.tied('PS5 1 bis').house_station, moved)
        self.assertEqual(HouseStation.objects.count(), 3)

    def test_connect_reads_the_type_from_the_locked_row(self):
        self.ok(self.call(self.owner, self.page('disconnect/'), {}))
        type(self.house).objects.filter(pk=self.house.pk).update(org_type='team')
        with self.assertRaises(house_links.LinkRefused) as caught:
            house_links.connect(self.house, self.partner, self.owner)
        self.assertEqual(caught.exception.code, 'NOT_A_GAME_HOUSE')

    def test_told_once_it_may_be_again(self):
        self.hook()
        self.host()
        StudioDelivery.objects.all().delete()
        row = TournamentHouse.objects.get()
        BracketMatch.objects.filter(pk=self.match.pk).update(score_p1=3)
        for field, lost, back in (('approved_scopes', [], ['houses:manage']),
                                  ('status', 'suspended', 'approved')):
            type(self.partner).objects.filter(pk=self.partner.pk).update(**{field: lost})
            self.assertEqual(house_links.tell_changes(), 0)
            self.assertEqual(TournamentHouse.objects.get().told_stamp, row.told_stamp)
            type(self.partner).objects.filter(pk=self.partner.pk).update(**{field: back})
        self.assertEqual(house_links.tell_changes(), 1)

    def test_the_cron_leaves_cancelled_and_long_ended_tournaments(self):
        self.hook()
        self.host()
        BracketMatch.objects.filter(pk=self.match.pk).update(score_p1=3)
        mine = type(self.t).objects.filter(pk=self.t.pk)
        was = mine.values('status', 'end_date_and_time').get()
        mine.update(status='cancelled')
        self.assertEqual(house_links.tell_changes(), 0)
        mine.update(status=was['status'], end_date_and_time=timezone.now() - timedelta(days=8))
        self.assertEqual(house_links.tell_changes(), 0)
        mine.update(end_date_and_time=timezone.now() - timedelta(days=6))
        self.assertEqual(house_links.tell_changes(), 1)

    def test_level_rows_always_come_in_the_same_order(self):
        rows = [{'group': None, 'rank': 1, 'registration_id': 4},
                {'group': None, 'rank': None, 'registration_id': 9},
                {'group': None, 'rank': None, 'registration_id': 2}]
        self.assertEqual([r['registration_id'] for r in house_read._settled(rows)], [4, 2, 9])


class WebhookTests(SystemBase):
    def test_set_read_rotate_ping_remove(self):
        self.assertIsNone(self.ok(self.api('webhook/'))['url'])
        self.refused(self.api('webhook/ping/', {}), 400, 'STUDIO_NO_ADDRESS')
        self.refused(self.api('webhook/', {}, 'put'), 400, 'STUDIO_NO_ADDRESS')
        self.refused(self.api('webhook/', {'url': 'http://arena.test/x'}, 'put'), 400, 'URL_NOT_HTTPS')
        self.refused(self.api('webhook/', {'url': 'https://127.0.0.1/x'}, 'put'), 400, 'URL_PRIVATE_HOST')
        first = self.hook()
        self.assertTrue(first.startswith('vent_whsec_'))
        data = self.ok(self.api('webhook/'))
        self.assertEqual((data['url'], data['secret_hint']), (HOOK, first[-4:]))
        self.assertNotIn('signing_secret', data)
        self.assertNotIn('signing_secret', self.ok(self.api('webhook/', {'url': HOOK}, 'put')))
        second = self.ok(self.api('webhook/', {'rotate': True}, 'put'))['signing_secret']
        self.assertEqual(HouseSystem.objects.get(partner=self.partner).signing_secrets(), [second, first])
        sent = self.ok(self.api('webhook/ping/', {}))['delivery']
        self.assertEqual((sent['event'], sent['status']), ('ping', 'delivered'))
        self.assertIsNone(json.loads(self.posted[-1][1])['house'])
        self.assertIsNone(self.ok(self.api('webhook/', method='delete'))['url'])
        self.refused(self.api('webhook/ping/', {}), 400, 'STUDIO_NO_ADDRESS')
