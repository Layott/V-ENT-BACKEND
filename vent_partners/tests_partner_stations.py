"""A partner setting which station a match is played on (inbox 744).

Allowed for the key's owner where they may record results, and for a partner the
organiser gave a live station permission; refused for everybody else.
"""
import itertools
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_partners.models import PartnerApiKey, PartnerShowGrant
from vent_partners.tests_api import make_partner
from vent_tournament import stations
from vent_tournament.access import may_record_results
from vent_tournament.models import (BracketMatch, TournamentRegistration, TournamentStaff,
                                    TournamentStation)
from vent_tournament.tests import client_for, make_tournament, make_user, register

SCOPES = ['tournaments:brackets:read', 'tournaments:read', 'tournaments:stations:write']
_N = itertools.count(7440000)


def person():
    return make_user(next(_N))


def venue(name, scopes=SCOPES, owner=None, status='approved'):
    extra = {'owner': owner} if owner else {'owner': person()}
    partner = make_partner(name=name, approved_scopes=scopes, status=status, **extra)
    _key, secret = PartnerApiKey.issue(partner, scopes=scopes)
    return partner, {'HTTP_AUTHORIZATION': f'Bearer {secret}'}


def entry(t, user):
    found = TournamentRegistration.objects.filter(tournament=t, user=user).first()
    return found or register(t, user)


def a_match(t, a=None, b=None, when=None, number=1, **extra):
    return BracketMatch.objects.create(
        tournament=t, round_number=1, match_number=number,
        participant_1=entry(t, a or person()), participant_2=entry(t, b or person()),
        scheduled_at=when, **extra)


class Base(TestCase):
    def setUp(self):
        self.organiser = person()
        self.tournament = make_tournament(self.organiser)
        self.when = timezone.now() + timedelta(days=2)
        self.match = a_match(self.tournament, when=self.when)
        for name, slug in (('PC 1', 'pc-1'), ('PC 2', 'pc-2')):
            TournamentStation.objects.create(tournament=self.tournament, name=name, slug=slug)
        self.partner, self.key = venue('Gemini Arena')
        self.doors = f'/partners/stations/tournament/{self.tournament.slug}/'

    def give(self, partner=None, who=None):
        return client_for(who or self.organiser).post(
            self.doors, {'partner': (partner or self.partner).slug}, format='json')

    def write(self, body, key=None, match=None, ref=None):
        match = match or self.match
        ref = ref or self.tournament.slug
        return self.client.post(
            f'/api/v1/tournaments/{ref}/matches/{match.id}/station/', body,
            content_type='application/json', **(key or self.key))

    def station_of(self, match=None):
        return BracketMatch.objects.get(pk=(match or self.match).pk).station

    def refused(self, res, status, code):
        self.assertEqual((res.status_code, res.json().get('code')), (status, code), res.content)


class WriteTests(Base):
    def test_a_partner_without_permission_is_refused(self):
        self.refused(self.write({'station': 'PC 1'}), 403, 'STATIONS_NOT_ALLOWED')
        self.assertEqual(self.station_of(), '')

    def test_the_key_owner_who_runs_it_needs_no_permission(self):
        _partner, key = venue('Own Venue', owner=self.organiser)
        res = self.write({'station': 'PC 1'}, key=key)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.station_of(), 'PC 1')

    def test_a_permitted_partner_sets_it_by_slug_and_it_is_logged(self):
        self.assertEqual(self.give().status_code, 201)
        with self.assertLogs('vent_partners.views_api', 'INFO') as logs:
            res = self.write({'station': 'pc-2'})
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()['data']
        self.assertEqual(set(data['match']), {'match_id', 'station', 'scheduled_at', 'status'})
        self.assertEqual(data['match']['station'], 'PC 2')
        self.assertIn(self.partner.slug, logs.output[0])
        self.assertIn(str(self.match.id), logs.output[0])

    def test_taken_back_stops_the_very_next_write(self):
        ref = self.give().json()['data']['grants'][0]['ref']
        self.assertEqual(self.write({'station': 'PC 1'}).status_code, 200)
        res = client_for(self.organiser).post(f'{self.doors}{ref}/take-back/', {}, format='json')
        self.assertEqual(res.json()['data']['grants'], [])
        self.refused(self.write({'station': 'PC 2'}), 403, 'STATIONS_NOT_ALLOWED')
        self.assertEqual(self.station_of(), 'PC 1')

    def test_a_key_without_the_scope(self):
        self.give()
        _key, secret = PartnerApiKey.issue(self.partner, scopes=['tournaments:brackets:read'])
        self.refused(self.write({'station': 'PC 1'},
                                key={'HTTP_AUTHORIZATION': f'Bearer {secret}'}),
                     403, 'SCOPE_REQUIRED')

    def test_a_suspended_partner(self):
        self.give()
        self.partner.status = 'suspended'
        self.partner.save(update_fields=['status'])
        self.refused(self.write({'station': 'PC 1'}), 403, 'PARTNER_INACTIVE')

    def test_another_tournaments_match_is_missing(self):
        self.give()
        other = a_match(make_tournament(self.organiser))
        self.refused(self.write({'station': 'PC 1'}, match=other), 404, 'MATCH_NOT_FOUND')
        self.assertEqual(self.station_of(other), '')

    def test_a_private_tournament_needs_a_show_permission_as_well(self):
        self.give()
        self.tournament.tournament_visibility = 'private'
        self.tournament.save(update_fields=['tournament_visibility'])
        self.refused(self.write({'station': 'PC 1'}), 404, 'TOURNAMENT_NOT_FOUND')
        self.refused(self.client.get(f'/api/v1/tournaments/{self.tournament.slug}/stations/',
                                     **self.key), 404, 'TOURNAMENT_NOT_FOUND')

    def test_unknown_station_and_no_station_key(self):
        self.give()
        self.refused(self.write({'station': 'PC 9'}), 400, 'UNKNOWN_STATION')
        self.refused(self.write({}), 400, 'STATION_REQUIRED')

    def test_with_no_stations_set_up_only_clearing_works(self):
        self.give()
        TournamentStation.objects.filter(tournament=self.tournament).delete()
        BracketMatch.objects.filter(pk=self.match.pk).update(station='PC 3')
        self.refused(self.write({'station': 'Anything'}), 400, 'UNKNOWN_STATION')
        self.assertEqual(self.station_of(), 'PC 3')
        self.assertEqual(self.write({'station': ''}).status_code, 200)
        self.assertEqual(self.station_of(), '')

    def test_null_is_not_a_clear(self):
        self.give()
        self.write({'station': 'PC 1'})
        self.refused(self.write({'station': None}), 400, 'STATION_REQUIRED')
        self.assertEqual(self.station_of(), 'PC 1')

    def test_an_admins_override_does_not_count_for_their_venue(self):
        admin = make_user(next(_N), staff=True)
        admin.is_superuser = True
        # An override needs a session that met the authenticator.
        admin.login_session_2fa_at = timezone.now()
        admin.save()
        self.assertTrue(may_record_results(admin, self.tournament))
        partner, key = venue('Admin Venue', owner=admin)
        self.refused(self.write({'station': 'PC 1'}, key=key), 403, 'STATIONS_NOT_ALLOWED')
        ref = next(g['ref'] for g in self.give(partner=partner).json()['data']['grants'])
        self.assertEqual(self.write({'station': 'PC 1'}, key=key).status_code, 200)
        client_for(self.organiser).post(f'{self.doors}{ref}/take-back/', {}, format='json')
        self.refused(self.write({'station': 'PC 2'}, key=key), 403, 'STATIONS_NOT_ALLOWED')

    def test_a_helper_who_records_results_needs_no_permission(self):
        for permissions, status in ((['report'], 200), (['structure'], 403)):
            helper = person()
            TournamentStaff.objects.create(tournament=self.tournament, user=helper,
                                           permissions=permissions)
            _partner, key = venue(f'Helper {permissions[0]}', owner=helper)
            self.assertEqual(self.write({'station': 'PC 1'}, key=key).status_code, status)

    def test_clash_and_allow_clash(self):
        self.give()
        other = a_match(self.tournament, when=self.when, number=2, station='PC 1')
        res = self.write({'station': 'PC 1'})
        self.refused(res, 409, 'MATCH_CLASH')
        self.assertEqual(res.json()['data']['clashes'][0]['match_id'], other.id)
        self.assertEqual(self.station_of(), '')
        res = self.write({'station': 'PC 1', 'allow_clash': True})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.json()['data']['clashes']), 1)

    def test_clearing(self):
        self.give()
        self.write({'station': 'PC 1'})
        self.assertEqual(self.write({'station': ''}).status_code, 200)
        self.assertEqual(self.station_of(), '')

    def test_a_finished_match(self):
        self.give()
        BracketMatch.objects.filter(pk=self.match.pk).update(status='completed')
        self.refused(self.write({'station': 'PC 1'}), 409, 'MATCH_NOT_OPEN')


class PlaceUnderLockTests(Base):
    def test_a_stale_match_is_read_again_before_the_clash_check(self):
        stale = a_match(self.tournament, number=2)
        # Since it was read: it got a time, and another match took the station.
        BracketMatch.objects.filter(pk=stale.pk).update(scheduled_at=self.when)
        BracketMatch.objects.filter(pk=self.match.pk).update(station='PC 1')
        with self.assertRaises(stations.PlaceRefused) as caught:
            stations.place(stale, station='PC 1')
        self.assertEqual(caught.exception.code, 'MATCH_CLASH')
        self.assertEqual(self.station_of(stale), '')

    def test_a_match_finished_since_it_was_read_is_refused(self):
        stale = BracketMatch.objects.get(pk=self.match.pk)
        BracketMatch.objects.filter(pk=self.match.pk).update(status='completed')
        with self.assertRaises(stations.PlaceRefused) as caught:
            stations.place(stale, station='PC 1')
        self.assertEqual(caught.exception.code, 'MATCH_NOT_OPEN')

    def test_the_console_door_takes_no_slug(self):
        res = client_for(self.organiser).post(
            f'/tournament/match/{self.match.id}/place/', {'station': 'pc-1'}, format='json')
        self.refused(res, 400, 'UNKNOWN_STATION')


class ReadTests(Base):
    def test_stations_and_open_matches(self):
        done = a_match(self.tournament, number=2, status='completed')
        res = self.client.get(f'/api/v1/tournaments/{self.tournament.slug}/stations/', **self.key)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()['data']
        self.assertEqual([s['slug'] for s in data['stations']], ['pc-1', 'pc-2'])
        self.assertEqual(set(data['stations'][0]), {'slug', 'name', 'consoles', 'streamed', 'working', 'from_house'})
        ids = [m['match_id'] for m in data['matches']]
        self.assertEqual(ids, [self.match.id])
        self.assertNotIn(done.id, ids)
        self.assertEqual(data['matches'][0]['label'], 'Round 1, match 1')
        side = self.match.participant_1.user
        self.assertEqual((data['matches'][0]['participant_1'],
                          data['matches'][0]['participant_1_name']),
                         (side.username, side.full_name or side.username))

    def test_the_bracket_carries_the_station(self):
        BracketMatch.objects.filter(pk=self.match.pk).update(station='PC 2')
        res = self.client.get(
            f'/api/v1/tournaments/{self.tournament.tournament_id}/bracket/', **self.key)
        self.assertEqual(res.json()['data']['rounds'][0]['matches'][0]['station'], 'PC 2')


class OrganiserTests(Base):
    def test_the_card(self):
        venue('No Scope', scopes=['tournaments:read'])
        card = client_for(self.organiser).get(self.doors).json()['data']
        self.assertEqual(card, {'private': False, 'grants': [],
                                'partners': [{'slug': self.partner.slug, 'name': 'Gemini Arena'}]})
        grant = self.give().json()['data']['grants'][0]
        self.assertEqual(set(grant), {'ref', 'partner', 'given_by', 'given_at'})

    def test_refusals(self):
        no_scope, _key = venue('No Scope', scopes=['tournaments:read'])
        self.refused(self.give(partner=no_scope), 400, 'PARTNER_NOT_ALLOWED')
        self.give()
        self.refused(self.give(), 409, 'STATIONS_ALREADY_GIVEN')

    def test_strangers_and_helpers_are_told_nothing(self):
        stranger, helper = person(), person()
        TournamentStaff.objects.create(tournament=self.tournament, user=helper,
                                       permissions=['structure', 'report', 'place'])
        ref = self.give().json()['data']['grants'][0]['ref']
        for who in (stranger, helper):
            self.refused(client_for(who).get(self.doors), 404, 'TOURNAMENT_NOT_FOUND')
            self.refused(self.give(who=who), 404, 'TOURNAMENT_NOT_FOUND')
            self.refused(client_for(who).post(f'{self.doors}{ref}/take-back/', {}, format='json'),
                         404, 'TOURNAMENT_NOT_FOUND')
        self.assertIsNone(PartnerShowGrant.objects.get(ref=ref).taken_back_at)
        self.assertEqual(self.client.get(self.doors).status_code, 401)

    def test_show_and_station_permissions_stay_apart(self):
        from vent_partners import shows

        self.tournament.tournament_visibility = 'private'
        self.tournament.save(update_fields=['tournament_visibility'])
        ref = self.give().json()['data']['grants'][0]['ref']
        self.assertEqual(shows.granted(self.partner, shows.TOURNAMENT), {})
        base = f'/partners/shows/tournament/{self.tournament.slug}/'
        self.assertEqual(client_for(self.organiser).get(base).json()['data']['grants'], [])
        self.refused(client_for(self.organiser).post(f'{base}{ref}/take-back/', {}, format='json'),
                     404, 'SHOW_NOT_FOUND')
        client_for(self.organiser).post(
            base, {'partner': self.partner.slug, 'show_on': 'screens'}, format='json')
        self.assertEqual(self.write({'station': 'PC 1'}).status_code, 200)
        # Going public ends what was allowed to be shown, not the stations.
        self.tournament.tournament_visibility = 'public'
        self.tournament.save(update_fields=['tournament_visibility'])
        shows.end_if_public(shows.TOURNAMENT, self.tournament, self.organiser)
        self.assertEqual(shows.granted(self.partner, shows.TOURNAMENT), {})
        self.assertTrue(shows.stations_allowed(self.partner, self.tournament))
