# -*- coding: utf-8 -*-
"""An organisation's console lists what the organisation runs.

CEO, 10 December 2026, inbox 643, with a screenshot of the CADE ESPORTS
console (Members, Invitations, Teams, Memberships, Wallet, Profile, Discord,
Verification): "there should be a way to view tournaments and/or events we
create". The console listed people and money and not one thing the
organisation runs; a draft lived only in its creator's own My tournaments.

`GET /organization/<ref>/tournaments/?view=manage` and the same for events are
that list. They answer only somebody who runs that part of the organisation,
and say per row whether the console would open for them, from the same rule
every tournament and event door asks.

The public lists stay as they were, with one fix found on the way: an unlisted
event showed on the public profile while every other listing hid it.
"""
import uuid
from datetime import date, time, timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, Organization, OrgMember, Users
from vent_event.models import Event
from vent_tournament.models import Tournament


def a_user(name):
    user = Users.objects.create(
        username='%s_%s' % (name, uuid.uuid4().hex[:5]),
        email='%s_%s@vent.test' % (name, uuid.uuid4().hex[:5]),
        full_name=name.title(), is_active=True,
        login_session_token=uuid.uuid4().hex[:16])
    user.login_session_created_at = timezone.now()
    user.save(update_fields=['login_session_created_at'])
    return user, {'HTTP_AUTHORIZATION': 'Bearer ' + user.login_session_token}


class OrganisationConsoleListsItsRunsTests(TestCase):

    def setUp(self):
        self.owner, self.owner_auth = a_user('runsowner')
        self.admin, self.admin_auth = a_user('runsadmin')
        self.t_manager, self.t_auth = a_user('tmgr')
        self.e_manager, self.e_auth = a_user('emgr')
        self.member, self.member_auth = a_user('runsmember')
        self.stranger, self.stranger_auth = a_user('runsstranger')

        self.game = Games.objects.create(game_title='Runs %s' % uuid.uuid4().hex[:4])
        self.org = Organization.objects.create(
            org_name='Runs Org %s' % uuid.uuid4().hex[:5],
            org_creator=self.owner, org_owner=self.owner)
        OrgMember.objects.create(org=self.org, user=self.admin, role='admin')
        OrgMember.objects.create(org=self.org, user=self.t_manager,
                                 role='manager', scopes=['tournaments'])
        OrgMember.objects.create(org=self.org, user=self.e_manager,
                                 role='manager', scopes=['events'])
        OrgMember.objects.create(org=self.org, user=self.member, role='member')

        now = timezone.now()

        def tournament(title, draft, creator):
            return Tournament.objects.create(
                tournament_title=title, tournament_game=self.game,
                tournament_creator=creator, tournament_organization=self.org,
                start_date_and_time=now + timedelta(days=5),
                end_date_and_time=now + timedelta(days=7),
                bracket_type='single_elimination', is_draft=draft,
                tournament_access='individual', tournament_visibility='public',
                entry_fee='Free', entry_fee_price=0,
                min_number_of_teams=2, max_number_of_teams=32)

        self.published = tournament('Runs Published', False, self.owner)
        self.draft = tournament('Runs Draft', True, self.owner)
        self.deleted = tournament('Runs Deleted', False, self.owner)
        self.deleted.deleted_at = now
        self.deleted.save(update_fields=['deleted_at'])

        def event(name, listed=True, active=True):
            return Event.objects.create(
                name=name, game=self.game, creator=self.owner,
                organization=self.org, event_type='physical',
                desc='An event the organisation runs', entry_fee=0,
                reg_start_date=now, reg_end_date=now + timedelta(days=1),
                start_date=date.today() + timedelta(days=2),
                start_time=time(10, 0), end_time=time(18, 0),
                is_listed=listed, is_active=active)

        self.listed = event('Runs Listed')
        self.unlisted = event('Runs Unlisted', listed=False)
        self.retired = event('Runs Retired', active=False)

        self.ref = self.org.slug or self.org.org_id

    def url(self, kind, manage=True):
        return '/organization/%s/%s/%s' % (self.ref, kind, '?view=manage' if manage else '')

    def titles(self, res, kind):
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body['status'], 'success')
        key = 'name'
        return sorted(row[key] for row in body['data'][kind])

    # ---------------------------------------------------------- tournaments

    def test_the_owner_sees_drafts_in_the_console(self):
        got = self.titles(self.client.get(self.url('tournaments'), **self.owner_auth),
                          'tournaments')
        self.assertEqual(got, ['Runs Draft', 'Runs Published'])

    def test_console_rows_carry_the_run_shape(self):
        res = self.client.get(self.url('tournaments'), **self.owner_auth)
        rows = {r['name']: r for r in res.json()['data']['tournaments']}
        self.assertEqual(rows['Runs Draft']['computed_status'], 'draft')
        self.assertEqual(rows['Runs Published']['computed_status'], 'upcoming')
        self.assertEqual(rows['Runs Draft']['created_by'], self.owner.username)
        self.assertTrue(rows['Runs Draft']['can_manage'])
        self.assertEqual(rows['Runs Published']['slug'], self.published.slug)

    def test_an_admin_and_a_tournaments_manager_see_the_list(self):
        for auth in (self.admin_auth, self.t_auth):
            got = self.titles(self.client.get(self.url('tournaments'), **auth), 'tournaments')
            self.assertEqual(got, ['Runs Draft', 'Runs Published'])

    def test_can_manage_follows_the_tournament_rule(self):
        """A manager the tournament side does not admit is told so per row,
        rather than offered a console that refuses them (inbox 645 is the
        tournament side honouring the organisation)."""
        from vent_tournament.access import may_manage
        res = self.client.get(self.url('tournaments'), **self.t_auth)
        for row in res.json()['data']['tournaments']:
            t = Tournament.objects.get(tournament_id=row['id'])
            self.assertEqual(row['can_manage'], may_manage(self.t_manager, t))

    def test_an_events_manager_is_refused_the_tournaments(self):
        res = self.client.get(self.url('tournaments'), **self.e_auth)
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(res.json()['code'], 'FORBIDDEN')

    def test_a_member_and_a_stranger_are_refused(self):
        for auth in (self.member_auth, self.stranger_auth):
            res = self.client.get(self.url('tournaments'), **auth)
            self.assertEqual(res.status_code, 403, res.content)

    def test_signed_out_is_401_for_the_console(self):
        self.assertEqual(self.client.get(self.url('tournaments')).status_code, 401)
        self.assertEqual(self.client.get(self.url('events')).status_code, 401)

    def test_the_public_list_is_published_only(self):
        got = self.titles(self.client.get(self.url('tournaments', manage=False)),
                          'tournaments')
        self.assertEqual(got, ['Runs Published'])

    def test_a_signed_in_owner_reading_the_public_list_gets_the_public_list(self):
        """The console is asked for by name, never inferred from who is
        reading: the owner looking at their own profile sees what everybody
        sees."""
        got = self.titles(self.client.get(self.url('tournaments', manage=False),
                                          **self.owner_auth), 'tournaments')
        self.assertEqual(got, ['Runs Published'])

    # --------------------------------------------------------------- events

    def test_the_console_lists_every_event_the_organisation_holds(self):
        got = self.titles(self.client.get(self.url('events'), **self.owner_auth), 'events')
        self.assertEqual(got, ['Runs Listed', 'Runs Retired', 'Runs Unlisted'])

    def test_event_rows_carry_the_run_shape(self):
        res = self.client.get(self.url('events'), **self.e_auth)
        rows = {r['name']: r for r in res.json()['data']['events']}
        self.assertFalse(rows['Runs Unlisted']['is_listed'])
        self.assertFalse(rows['Runs Retired']['is_active'])
        self.assertEqual(rows['Runs Listed']['created_by'], self.owner.username)
        self.assertEqual(rows['Runs Listed']['role'], 'org')
        # The organisation's events people run its events (vent_event.permissions).
        self.assertTrue(rows['Runs Listed']['can_manage'])

    def test_a_tournaments_manager_is_refused_the_events(self):
        res = self.client.get(self.url('events'), **self.t_auth)
        self.assertEqual(res.status_code, 403, res.content)

    def test_the_public_events_list_hides_unlisted_and_retired(self):
        got = self.titles(self.client.get(self.url('events', manage=False)), 'events')
        self.assertEqual(got, ['Runs Listed'])

    def test_an_unknown_organisation_is_404_both_ways(self):
        for manage in (True, False):
            res = self.client.get('/organization/no-such-org-%s/events/%s'
                                  % (uuid.uuid4().hex[:5], '?view=manage' if manage else ''),
                                  **self.owner_auth)
            self.assertEqual(res.status_code, 404, res.content)
