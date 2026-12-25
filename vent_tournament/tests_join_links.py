"""The join link (inbox 742): its times, its uses, and who may change it."""
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from vent_auth.models import Games, TeamMembers, Teams

from . import invite_codes
from .models import Tournament, TournamentInvite, TournamentRegistration, TournamentStaff
from .tests_access import a_user


class Base(TestCase):
    def setUp(self):
        self.organiser, self.auth = a_user('jl_org')
        self.player, self.player_auth = a_user('jl_player')
        self.stranger, self.stranger_auth = a_user('jl_other')
        self.game = Games.objects.create(game_title='EA FC JL')
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Join Link Cup', tournament_game=self.game,
            tournament_creator=self.organiser,
            start_date_and_time=now + timedelta(days=5),
            end_date_and_time=now + timedelta(days=7),
            bracket_type='single_elimination', is_draft=False, status='registration_open',
            tournament_access='individual', tournament_visibility='protected',
            entry_fee='Free', entry_fee_price=0,
            min_number_of_teams=2, max_number_of_teams=32)
        self.ref = self.tournament.slug

    def invite(self, code='LINK1', **more):
        return TournamentInvite.objects.create(tournament=self.tournament, code=code, **more)

    def url(self, tail):
        return '/tournament/%s/%s' % (self.ref, tail)

    def post(self, url, body, auth=None):
        return self.client.post(url, data=body, content_type='application/json', **(auth or {}))

    def register(self, auth=None, **extra):
        return self.post('/tournament/register-tournament/',
                         dict(tournament_id=self.tournament.tournament_id, **extra),
                         auth or self.player_auth)

    def used(self, invite):
        invite.refresh_from_db()
        return invite.used_count


class DoorTests(Base):
    def refused(self, res, code):
        self.assertEqual((res.status_code, res.json()['code']), (403, code), res.json())
        self.assertFalse(TournamentRegistration.objects.filter(
            tournament=self.tournament).exists())

    def test_no_code_and_unknown_code(self):
        self.refused(self.register(), 'INVITE_REQUIRED')
        self.refused(self.register(invite_code='NOPE'), 'INVITE_REQUIRED')

    def test_not_open_yet_says_when(self):
        inv = self.invite(opens_at=timezone.now() + timedelta(hours=1))
        res = self.register(invite_code='LINK1')
        self.refused(res, 'INVITE_NOT_OPEN')
        self.assertTrue(res.json()['data']['opens_at'])
        self.assertEqual(self.used(inv), 0)

    def test_over_says_when(self):
        inv = self.invite(closes_at=timezone.now() - timedelta(seconds=5))
        res = self.register(invite_code='LINK1')
        self.refused(res, 'INVITE_OVER')
        self.assertTrue(res.json()['data']['closes_at'])
        self.assertEqual(self.used(inv), 0)

    def test_spent(self):
        inv = self.invite(used_count=1)
        self.refused(self.register(invite_code='LINK1'), 'INVITE_SPENT')
        self.assertEqual(self.used(inv), 1)

    def test_an_open_link_counts_one_use(self):
        inv = self.invite(opens_at=timezone.now() - timedelta(hours=1),
                          closes_at=timezone.now() + timedelta(hours=1))
        self.assertEqual(self.register(invite_code=' link1 ').status_code, 201)
        self.assertEqual(self.used(inv), 1)

    def test_already_registered_does_not_burn_a_use(self):
        inv = self.invite(max_uses=5)
        TournamentRegistration.objects.create(
            tournament=self.tournament, user=self.player, status='confirmed')
        res = self.register(invite_code='LINK1')
        self.assertEqual(res.json()['code'], 'ALREADY_REGISTERED', res.json())
        self.assertEqual(self.used(inv), 0)

    def test_team_already_registered_does_not_burn_a_use(self):
        self.tournament.tournament_access = 'team'
        self.tournament.save()
        team = Teams.objects.create(
            team_name='JL Side', game=self.game, team_creator=self.player,
            team_owner=self.player, description='x', penalty_points=0, number_of_members=1)
        TeamMembers.objects.create(team=team, user=self.player)
        TournamentRegistration.objects.create(
            tournament=self.tournament, team=team, status='confirmed')
        inv = self.invite(max_uses=5)
        res = self.register(invite_code='LINK1', team_id=team.team_id)
        self.assertEqual(res.json()['code'], 'TEAM_ALREADY_REGISTERED', res.json())
        self.assertEqual(self.used(inv), 0)

    def test_two_at_once_cannot_both_pass_a_single_use_code(self):
        # Both read the code as free; the second finds it taken at the write.
        inv = self.invite()
        first = TournamentInvite.objects.get(pk=inv.pk)
        second = TournamentInvite.objects.get(pk=inv.pk)
        self.assertTrue(invite_codes.spend(first))
        self.assertFalse(invite_codes.spend(second))
        self.assertEqual(self.used(inv), 1)

    def test_the_door_refuses_a_code_taken_since_it_was_read(self):
        inv = self.invite()
        stale = TournamentInvite.objects.get(pk=inv.pk)
        TournamentInvite.objects.filter(pk=inv.pk).update(used_count=1)
        with mock.patch.object(invite_codes, 'find', return_value=stale):
            res = self.register(invite_code='LINK1')
        self.refused(res, 'INVITE_SPENT')

    def test_public_counts_a_good_code_and_ignores_a_bad_one(self):
        self.tournament.tournament_visibility = 'public'
        self.tournament.save()
        good = self.invite()
        gone = self.invite('GONE', closes_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.register(invite_code='GONE').status_code, 201)
        self.assertEqual(self.used(gone), 0)
        self.assertEqual(self.register(auth=self.stranger_auth, invite_code='LINK1').status_code, 201)
        self.assertEqual(self.used(good), 1)


class OrganiserTests(Base):
    def test_making_a_link_with_terms(self):
        opens = timezone.now() + timedelta(hours=1)
        closes = opens + timedelta(hours=2)
        res = self.post(self.url('invites/'), {
            'count': 1, 'opens_at': opens.isoformat(), 'closes_at': closes.isoformat(),
            'lets_claim': True, 'approve_claims': False, 'max_uses': 8, 'label': 'LAN'},
            self.auth)
        self.assertEqual(res.status_code, 201, res.json())
        row = res.json()['data']['invites'][0]
        self.assertEqual((row['state'], row['lets_claim'], row['approve_claims'], row['max_uses']),
                         ('not_yet', True, False, 8))
        self.assertEqual(row['path'], '/tournaments/%s/join/%s' % (self.ref, row['code']))
        self.assertIn('url', row)

    def test_defaults(self):
        res = self.post(self.url('invites/'), {'count': 1}, self.auth)
        row = res.json()['data']['invites'][0]
        self.assertEqual((row['opens_at'], row['closes_at'], row['lets_claim'],
                          row['approve_claims'], row['state']),
                         (None, None, False, True, 'open'))

    def test_bad_times_are_refused(self):
        now = timezone.now()
        for body, code in (
                ({'opens_at': (now + timedelta(hours=2)).isoformat(),
                  'closes_at': (now + timedelta(hours=1)).isoformat()}, 'INVITE_TIMES_WRONG'),
                ({'closes_at': (now - timedelta(hours=1)).isoformat()}, 'INVITE_TIME_PAST'),
                ({'opens_at': '2027-01-01T10:00'}, 'INVITE_TIME_INVALID'),
                ({'closes_at': 'soon'}, 'INVITE_TIME_INVALID'),
                ({'closes_at': '2027-13-45T10:00:00Z'}, 'INVITE_TIME_INVALID')):
            res = self.post(self.url('invites/'), dict(body, count=1), self.auth)
            self.assertEqual((res.status_code, res.json()['code']), (400, code), res.json())
        self.assertFalse(TournamentInvite.objects.exists())

    def test_changing_one_code(self):
        inv = self.invite(label='old', max_uses=4, used_count=2,
                          closes_at=timezone.now() + timedelta(days=1))
        url = self.url('invites/LINK1/')
        res = self.post(url, {'closes_at': None, 'lets_claim': True}, self.auth)
        self.assertEqual(res.status_code, 200, res.json())
        inv.refresh_from_db()
        # Left out is left alone; null clears.
        self.assertEqual((inv.closes_at, inv.lets_claim, inv.label, inv.max_uses, inv.used_count),
                         (None, True, 'old', 4, 2))
        res = self.post(url, {'max_uses': 1}, self.auth)
        self.assertEqual(res.json()['code'], 'INVITE_USES_TOO_FEW', res.json())
        self.assertEqual(self.post(url, {'max_uses': 2}, self.auth).status_code, 200)

    def test_change_checks_against_the_time_already_stored(self):
        self.invite(opens_at=timezone.now() + timedelta(days=2))
        res = self.post(self.url('invites/LINK1/'),
                        {'closes_at': (timezone.now() + timedelta(days=1)).isoformat()},
                        self.auth)
        self.assertEqual(res.json()['code'], 'INVITE_TIMES_WRONG', res.json())

    def test_removing(self):
        self.invite('USED', used_count=1)
        self.invite('FRESH')
        res = self.client.delete(self.url('invites/USED/'), **self.auth)
        self.assertEqual((res.status_code, res.json()['code']), (409, 'INVITE_USED'))
        self.assertEqual(self.client.delete(self.url('invites/FRESH/'), **self.auth).status_code, 200)
        res = self.client.delete(self.url('invites/FRESH/'), **self.auth)
        self.assertEqual((res.status_code, res.json()['code']), (404, 'INVITE_NOT_FOUND'))

    def test_only_the_organiser(self):
        self.invite()
        TournamentStaff.objects.create(
            tournament=self.tournament, user=self.player, permissions=['place'])
        for auth in (None, self.stranger_auth, self.player_auth):
            res = self.post(self.url('invites/LINK1/'), {'label': 'mine'}, auth)
            self.assertIn(res.status_code, (401, 403), res.json())
            res = self.client.delete(self.url('invites/LINK1/'), **(auth or {}))
            self.assertIn(res.status_code, (401, 403), res.json())


class PublicLinkTests(Base):
    def test_a_stranger_reads_it(self):
        self.invite(lets_claim=True)
        res = self.client.get(self.url('join/link1/'))
        self.assertEqual(res.status_code, 200, res.json())
        data = res.json()['data']
        self.assertEqual(data['state'], 'open')
        self.assertEqual(data['tournament']['slug'], self.ref)
        self.assertEqual(data['tournament']['game'], 'EA FC JL')
        self.assertEqual((data['tournament']['entry_fee_vc'], data['tournament']['individual']),
                         (0, True))
        self.assertEqual((data['slots'], data['slots_open'], data['my_entry'], data['my_claim']),
                         ([], 0, False, None))

    def test_states(self):
        now = timezone.now()
        self.invite('A', opens_at=now + timedelta(hours=1))
        self.invite('B', closes_at=now - timedelta(hours=1))
        self.invite('C', used_count=1)
        for code, state in (('A', 'not_yet'), ('B', 'over'), ('C', 'spent')):
            res = self.client.get(self.url('join/%s/' % code))
            self.assertEqual(res.json()['data']['state'], state, code)

    def test_one_answer_for_unknown_draft_and_deleted(self):
        self.invite()
        answers = [self.client.get(self.url('join/NOPE/'))]
        answers.append(self.client.get('/tournament/no-such-cup/join/LINK1/'))
        self.tournament.is_draft = True
        self.tournament.save()
        answers.append(self.client.get(self.url('join/LINK1/')))
        self.tournament.is_draft = False
        self.tournament.deleted_at = timezone.now()
        self.tournament.save()
        answers.append(self.client.get(self.url('join/LINK1/')))
        self.assertEqual({(r.status_code, r.json()['code']) for r in answers},
                         {(404, 'INVITE_NOT_FOUND')})

    def test_it_says_when_you_are_already_in(self):
        self.invite()
        TournamentRegistration.objects.create(
            tournament=self.tournament, user=self.player, status='confirmed')
        res = self.client.get(self.url('join/LINK1/'), **self.player_auth)
        self.assertTrue(res.json()['data']['my_entry'])


@override_settings(AUTH_THROTTLE_ENABLED=True)
class ManyAtOneVenueTests(Base):
    """Players in one hall share one address; each has the link open."""

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)
        self.invite()

    def ask(self, auth, times):
        return [self.client.get(self.url('join/LINK1/'), **auth).status_code for _ in range(times)]

    def test_one_busy_phone_does_not_shut_the_others_out(self):
        self.assertEqual(self.ask(self.player_auth, 61)[-1], 429)
        _other, other_auth = a_user('jl_beside')
        self.assertEqual(self.ask(other_auth, 1), [200])
        self.assertEqual(set(self.ask({}, 150)), {200})

    def test_a_code_with_a_space_or_an_accent_is_refused(self):
        for code in ('LAGOS CUP', 'CAFÉ', 'A/B', 'A.B'):
            res = self.post(self.url('invites/'), {'codes': [code]}, self.auth)
            self.assertEqual((res.status_code, res.json()['code']), (400, 'VALIDATION_ERROR'), code)
