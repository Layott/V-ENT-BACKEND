"""An organisation's tournaments people run its tournaments (inbox 645).

CEO, 31 August 2026: "I should be able to invite people and give them different
roles to manage different things. An organization can have different teams,
events, tournaments, clubs". Events honoured that from 4 September
(vent_event/permissions.py); tournaments knew only the creator, an admin
override and named helpers, so the "tournaments" area granted nothing.

The catcher here is the twin of `vent_event/tests_manager_every_door.py`: every
tournament address is called as each role and the SHAPE of the answers is
asserted, so a door built later cannot forget the area holder, and cannot open
money, delete or handing out help to them either.

Roles: signed out, stranger, player, organiser, the organisation's tournaments
person, admin.
"""
import re
import uuid
from datetime import timedelta

from django.db import transaction
from django.test import TestCase
from django.urls import URLPattern
from django.utils import timezone

from vent_auth.models import Games, Organization, OrgMember, Users

from . import access
from . import urls as tournament_urls
from .models import (BracketMatch, Tournament, TournamentPrizeDistribution,
                     TournamentRegistration, TournamentStaff)


def a_user(tag, **extra):
    user = Users.objects.create(
        username='%s_%s' % (tag, uuid.uuid4().hex[:5]),
        email='%s@vent.test' % uuid.uuid4().hex[:8], is_active=True,
        login_session_token=('tk%s' % uuid.uuid4().hex)[:16], **extra)
    user.login_session_created_at = timezone.now()
    user.login_session_2fa_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class Fixture(TestCase):
    def setUp(self):
        self.creator, self.creator_auth = a_user('oa_creator')
        self.holder, self.holder_auth = a_user('oa_holder')
        self.other_area, self.other_area_auth = a_user('oa_events')
        self.member, self.member_auth = a_user('oa_member')
        self.org_admin, self.org_admin_auth = a_user('oa_orgadmin')
        self.org_owner, self.org_owner_auth = a_user('oa_orgowner')
        self.admin, self.admin_auth = a_user('oa_admin', is_staff=True, admin_role='mod_admin')
        self.player, self.player_auth = a_user('oa_player')
        self.opponent, _ = a_user('oa_opponent')
        self.stranger, self.stranger_auth = a_user('oa_stranger')

        self.org = Organization.objects.create(
            org_name='Area Org %s' % uuid.uuid4().hex[:4],
            org_owner=self.org_owner, org_creator=self.org_owner)
        self.holder_row = OrgMember.objects.create(
            org=self.org, user=self.holder, role='manager', scopes=['tournaments'])
        OrgMember.objects.create(org=self.org, user=self.other_area, role='manager',
                                 scopes=['events', 'teams', 'clubs', 'finance'])
        OrgMember.objects.create(org=self.org, user=self.member, role='member',
                                 scopes=['tournaments'])
        OrgMember.objects.create(org=self.org, user=self.org_admin, role='admin')

        game, _ = Games.objects.get_or_create(game_title='EA FC 25')
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Area Cup %s' % uuid.uuid4().hex[:4], tournament_game=game,
            tournament_creator=self.creator, tournament_organization=self.org,
            tournament_type='online', tournament_access='individual',
            tournament_visibility='public', entry_fee='Free', entry_fee_price=0,
            prize_type='no_prize', bracket_type='single_elimination',
            min_number_of_teams=2, max_number_of_teams=16,
            start_date_and_time=now + timedelta(days=5),
            end_date_and_time=now + timedelta(days=6),
            is_draft=False, status='registration_open')
        first = TournamentRegistration.objects.create(
            tournament=self.tournament, user=self.player, status='confirmed')
        second = TournamentRegistration.objects.create(
            tournament=self.tournament, user=self.opponent, status='confirmed')
        self.match = BracketMatch.objects.create(
            tournament=self.tournament, round_number=1, match_number=1,
            participant_1=first, participant_2=second)

    def lose_the_area(self):
        self.holder_row.scopes = ['events']
        self.holder_row.save(update_fields=['scopes'])

    def get_access(self, auth):
        res = self.client.get('/tournament/%s/access/' % self.tournament.slug, **auth)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()['data']


class WhoRunsItTests(Fixture):
    def test_the_area_holder_and_the_organisations_owner_and_admin_run_it(self):
        for user in (self.holder, self.org_owner, self.org_admin):
            self.assertEqual(access.role_of(user, self.tournament), 'org', user.username)
            self.assertEqual(access.permissions_of(user, self.tournament),
                             frozenset(access.PERMISSIONS))
            self.assertTrue(access.may_manage(user, self.tournament))
            self.assertFalse(access.may_own(user, self.tournament))

    def test_another_area_and_a_plain_member_run_nothing(self):
        for user in (self.other_area, self.member, self.stranger):
            self.assertIsNone(access.role_of(user, self.tournament), user.username)
            self.assertEqual(access.permissions_of(user, self.tournament), frozenset())

    def test_a_personal_tournament_is_not_the_organisations(self):
        self.tournament.tournament_organization = None
        self.tournament.save(update_fields=['tournament_organization'])
        self.assertIsNone(access.role_of(self.holder, self.tournament))

    def test_the_access_answer_for_six_roles(self):
        rows = (
            ('signed out', {}, None, False, False),
            ('stranger', self.stranger_auth, None, False, False),
            ('player', self.player_auth, None, False, False),
            ('organiser', self.creator_auth, 'organiser', True, True),
            ('area holder', self.holder_auth, 'org', True, False),
            ('admin', self.admin_auth, 'admin', True, True),
        )
        for name, auth, role, manages, owns in rows:
            got = self.get_access(auth)
            self.assertEqual((got['role'], got['can_manage'], got['may_own']),
                             (role, manages, owns), name)

    def test_losing_the_area_closes_the_doors_at_once(self):
        self.assertTrue(self.get_access(self.holder_auth)['can_manage'])
        url = '/tournament/%s/registrations/' % self.tournament.slug
        self.assertEqual(self.client.get(url, **self.holder_auth).status_code, 200)
        self.lose_the_area()
        got = self.get_access(self.holder_auth)
        self.assertEqual((got['role'], got['can_manage'], got['permissions']), (None, False, []))
        self.assertEqual(self.client.get(url, **self.holder_auth).status_code, 403)

    def test_a_helper_who_is_also_the_area_holder_keeps_everything(self):
        TournamentStaff.objects.create(tournament=self.tournament, user=self.holder,
                                       added_by=self.creator, permissions=['report'])
        self.assertEqual(access.role_of(self.holder, self.tournament), 'org')


class EditTests(Fixture):
    def edit(self, auth, **fields):
        return self.client.put('/tournament/edit-tournament/%s/' % self.tournament.slug,
                               fields, content_type='application/json', **auth)

    def test_the_area_holder_edits_the_details(self):
        res = self.edit(self.holder_auth, tournament_description='Doors open at six.')
        self.assertEqual(res.status_code, 200, res.content)
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.tournament_description, 'Doors open at six.')

    def test_the_area_holder_cannot_change_the_money(self):
        for fields in (
                {'entry_fee': 'Paid', 'entry_fee_price': 5},
                {'entry_type': 'Paid'},
                {'prize_type': 'winner_takes_all', 'winner_prize': 100},
                {'prize_type': 'distributed',
                 'prize_data': [{'position': 1, 'amount': 10, 'currency': 'VC'}]},
                {'prize_pool_total': 500, 'prize_currency': 'VC'},
                {'fee_bearer': 'player'},
                {'prize_type': 'distributed', 'prize_currency': 'VC',
                 'prize_data': [{'position': 1, 'amount': 10, 'extras': 'A phone'}]},
                {'options': {'refund_no_shows': True}},
        ):
            res = self.edit(self.holder_auth, tournament_description='changed', **fields)
            self.assertEqual(res.status_code, 403, '%s %s' % (fields, res.content))
            self.assertEqual(res.json()['code'], 'CREATOR_ONLY_MONEY', fields)
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.entry_fee, 'Free')
        self.assertNotEqual(self.tournament.tournament_description, 'changed')
        self.assertFalse(TournamentPrizeDistribution.objects.filter(
            tournament=self.tournament).exists())

    def test_sending_the_money_back_unchanged_is_not_a_change(self):
        res = self.edit(self.holder_auth, entry_fee='Free', entry_fee_price='0',
                        prize_type='no_prize', tournament_description='same money')
        self.assertEqual(res.status_code, 200, res.content)

    def test_the_organiser_still_changes_the_money(self):
        res = self.edit(self.creator_auth, fee_bearer='player')
        self.assertEqual(res.status_code, 200, res.content)

    def test_the_area_holder_cannot_move_it_out_of_the_organisation(self):
        res = self.edit(self.holder_auth, organization='')
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(res.json()['code'], 'CREATOR_ONLY_ORGANISATION')
        res = self.edit(self.holder_auth, organization=str(self.org.org_id))
        self.assertEqual(res.status_code, 200, res.content)
        self.tournament.refresh_from_db()
        self.assertEqual(self.tournament.tournament_organization_id, self.org.org_id)

    def test_the_area_holder_cannot_add_helpers_through_the_edit(self):
        res = self.edit(self.holder_auth, staff=[
            {'who': self.stranger.username, 'permissions': ['report']}])
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(res.json()['code'], 'CREATOR_ONLY_HELPERS')
        self.assertFalse(TournamentStaff.objects.filter(tournament=self.tournament).exists())


class MyTournamentsTests(Fixture):
    def mine(self, auth):
        res = self.client.get('/tournament/get-organizer-tournaments/', **auth)
        self.assertEqual(res.status_code, 200, res.content)
        return {row['slug']: row for row in res.json()['data']}

    def test_the_area_holder_finds_it_with_the_organisations_name(self):
        row = self.mine(self.holder_auth)[self.tournament.slug]
        self.assertEqual(row['organization'], self.org.org_name)
        self.assertEqual(row['role'], 'org')
        self.assertTrue(row['may_run_production'])

    def test_the_organisers_own_row_says_owner_and_names_the_organisation(self):
        row = self.mine(self.creator_auth)[self.tournament.slug]
        self.assertEqual(row['role'], 'owner')
        self.assertEqual(row['organization'], self.org.org_name)

    def test_drafts_are_listed_too(self):
        self.tournament.is_draft = True
        self.tournament.save(update_fields=['is_draft'])
        self.assertIn(self.tournament.slug, self.mine(self.holder_auth))

    def test_it_is_gone_from_the_list_when_the_area_is_lost(self):
        self.lose_the_area()
        self.assertNotIn(self.tournament.slug, self.mine(self.holder_auth))

    def test_nobody_else_gets_it(self):
        for auth in (self.other_area_auth, self.member_auth, self.stranger_auth,
                     self.player_auth):
            self.assertNotIn(self.tournament.slug, self.mine(auth))

    def test_it_is_not_listed_twice_for_an_area_holder_who_also_helps(self):
        TournamentStaff.objects.create(tournament=self.tournament, user=self.holder,
                                       added_by=self.creator, permissions=['report'])
        res = self.client.get('/tournament/get-helping-tournaments/', **self.holder_auth)
        self.assertEqual(res.json()['data'], [])


# The creator's alone (an admin override aside), each with its reason:
# deleting and restoring it, cancelling and refunding it, taking its money out
# or reading it, paying prizes, handing out help, and copying it under the
# copier's own name.
CREATOR_ONLY = {
    '<str:tournament_id>/delete/',
    '<str:tournament_id>/restore/',
    '<str:tournament_id>/cancel/',
    '<str:tournament_id>/duplicate/',
    '<str:tournament_id>/distribute-prizes/',
    '<str:tournament_id>/prizes/plan/',
    '<str:tournament_id>/prizes/schedule/',
    '<str:tournament_id>/earnings/',
    '<str:tournament_id>/settle/',
    '<str:tournament_id>/staff/',
    '<str:tournament_id>/staff/<int:user_id>/',
    'delete-draft/<str:tournament_id>/',
}

# What somebody who runs nothing reaches: the public page's reads, and their
# own actions as somebody who might enter. Each decides for itself what a
# stranger sees.
PUBLIC = {
    '<str:tournament_id>/standings/',
    '<str:tournament_id>/metrics/',          # the MVP table's weights
    '<str:tournament_id>/mvp/',
    '<str:tournament_id>/running-order/',
    '<str:tournament_id>/overlay-feed/',     # what OBS polls
    '<str:tournament_id>/overlays/library/', # names of ready designs
    '<str:tournament_id>/next-actions/',     # the viewer's own, or nothing
    '<str:tournament_id>/invitations/mine/', # the viewer's own, or nothing
    '<str:tournament_id>/lineups/',          # the broadcast reads them
    '<str:tournament_id>/lineup-rules/',     # a deadline is read by everybody
    '<str:tournament_id>/squad-rules/',
    # A player's own squad. This tournament uses no lineups, so both answer
    # LINEUPS_OFF to everybody before anything of anyone's is read.
    '<str:tournament_id>/lineup/',
    '<str:tournament_id>/lineup/submit/',
    # The rest of the public page.
    'view-tournament/<str:tournament_id>/',
    'get-tournament-brackets/<str:tournament_id>/',
    'get-tournament-participants/<str:tournament_id>/',
    '<str:tournament_id>/requirements/',
    '<str:tournament_id>/requirements/mine/',
    '<str:tournament_id>/entry-quote/',
    '<str:tournament_id>/check-in/status/',
    '<str:tournament_id>/stats/',
    '<str:tournament_id>/stats/head-to-head/',
    '<str:tournament_id>/game-settings/',    # the public ones only, to a stranger
    '<str:tournament_id>/stations/',
    '<str:tournament_id>/registration-draft/',  # the viewer's own, or nothing
    '<str:tournament_id>/access/',           # every flag false for a stranger
    '<str:tournament_id>/rules/',
    '<str:tournament_id>/stages/',
    '<str:tournament_id>/stages/preset/',
    '<str:tournament_id>/feeds/',
    '<str:tournament_id>/br/',
    '<str:tournament_id>/stat-settings/',    # how the table scores
    '<str:tournament_id>/head-to-head/',
    '<str:tournament_id>/matches/<int:match_id>/stats/',
    '<str:tournament_id>/join/<str:code>/claim/',  # the caller says which name is theirs
}

ADMITTED = (200, 201, 204, 400, 402, 404, 405, 409, 415, 422)
REFUSED = (401, 403, 404)

# Walked by hand, because a success would remove the fixture under the walk.
# The only writes among them: each acts on the caller's own row. A write on any
# other public address is a leak.
PUBLIC_WRITES = ('<str:tournament_id>/lineup/', '<str:tournament_id>/lineup/submit/',
                 '<str:tournament_id>/registration-draft/',
                 '<str:tournament_id>/join/<str:code>/claim/')
BY_HAND = ('delete/', 'restore/', 'cancel/', 'delete-draft/<str:tournament_id>/')


# Addresses outside vent_tournament.urls that take a tournament. Cards and short
# links sit inside it (lineups, short-links). Circuits need a circuit as well,
# so they have their own test below.
ELSEWHERE = (
    '/auth/discord/webhooks/tournament/{slug}/',
    '/auth/discord/webhooks/tournament/{slug}/1/',
    '/partners/studios/tournament/{slug}/',
    '/partners/studios/tournament/{slug}/connect/',
    '/partners/studios/tournament/{slug}/disconnect/',
)


def tournament_doors():
    out = []
    for entry in tournament_urls.urlpatterns:
        if not isinstance(entry, URLPattern):
            continue
        route = str(entry.pattern)
        if '<str:tournament_id>' in route or '<int:match_id>' in route:
            out.append(route)
    return out


class EveryDoorTests(Fixture):
    def fill(self, route):
        path = route.replace('<str:tournament_id>', self.tournament.slug)
        path = path.replace('<int:match_id>', str(self.match.pk))
        path = re.sub(r'<int:[^>]+>', '1', path)
        path = re.sub(r'<str:[^>]+>', 'x', path)
        return '/tournament/' + path

    def answer(self, auth, route, method):
        # Undone after every call, so each role meets the same tournament.
        with transaction.atomic():
            res = getattr(self.client, method)(self.fill(route), data={},
                                               content_type='application/json', **auth)
            transaction.set_rollback(True)
        return res.status_code

    def walk(self, roles):
        """{(route, method): {role: status}} for every door the creator has."""
        table = {}
        for route in tournament_doors():
            if route.endswith(BY_HAND):
                continue
            for method in ('get', 'post', 'put', 'patch', 'delete'):
                creator = self.answer(self.creator_auth, route, method)
                if creator == 405:
                    continue
                got = {'creator': creator}
                for name, auth in roles.items():
                    got[name] = self.answer(auth, route, method)
                table[(route, method)] = got
        return table

    def test_the_route_list_is_not_empty(self):
        self.assertGreater(len(tournament_doors()), 110)

    def test_the_area_holder_is_refused_nowhere_the_organiser_is_admitted(self):
        table = self.walk({'holder': self.holder_auth})
        admitted = [k for k, v in table.items() if v['creator'] in ADMITTED]
        # The differential is only as good as the organiser's side.
        self.assertGreater(len(admitted), 110, sorted(table.items())[:5])
        failing = ['%s %s: creator %s, holder %s' % (m.upper(), r, v['creator'], v['holder'])
                   for (r, m), v in table.items()
                   if r not in CREATOR_ONLY and (
                       (v['creator'] not in (401, 403) and v['holder'] in (401, 403))
                       # "Not found" to one who runs it is a refusal too.
                       or (v['creator'] < 300 and v['holder'] == 404))]
        self.assertEqual(failing, [], 'doors still asking for the creator:\n' + '\n'.join(failing))

    def test_money_delete_and_handing_out_help_stay_the_organisers(self):
        leaks = []
        for route in sorted(CREATOR_ONLY):
            for method in ('get', 'post', 'patch', 'delete'):
                got = self.answer(self.holder_auth, route, method)
                if got != 405 and got not in REFUSED:
                    leaks.append('%s %s: holder %s' % (method.upper(), route, got))
        self.assertEqual(leaks, [], 'creator-only doors open to the area holder:\n' + '\n'.join(leaks))
        self.tournament.refresh_from_db()
        self.assertIsNone(self.tournament.deleted_at)
        self.assertEqual(self.tournament.status, 'registration_open')

    def test_every_creator_only_route_exists(self):
        routes = {str(e.pattern) for e in tournament_urls.urlpatterns}
        self.assertEqual(sorted(CREATOR_ONLY - routes), [])

    def test_everybody_else_reaches_only_what_is_public(self):
        self.lose_the_area()
        table = self.walk({'stranger': self.stranger_auth, 'signed_out': {},
                           'other_area': self.other_area_auth,
                           'lost_area': self.holder_auth})
        leaks = []
        for (route, method), got in table.items():
            public = route in PUBLIC and (method == 'get' or route in PUBLIC_WRITES)
            if got['creator'] in (401, 403) or public:
                continue
            for name in ('stranger', 'signed_out', 'other_area', 'lost_area'):
                if got[name] not in REFUSED:
                    leaks.append('%s %s: %s %s (creator %s)' % (
                        method.upper(), route, name, got[name], got['creator']))
        self.maxDiff = None
        self.assertEqual(leaks, [], 'doors open to outsiders:\n' + '\n'.join(leaks))


class ElsewhereTests(Fixture):
    METHODS = ('get', 'post', 'patch', 'delete')

    def test_doors_outside_the_tournament_urls_open_to_the_area_holder(self):
        wrong = []
        for template in ELSEWHERE:
            url = template.format(slug=self.tournament.slug)
            for method in self.METHODS:
                call = getattr(self.client, method)
                holder = call(url, content_type='application/json', **self.holder_auth) \
                    if method != 'get' else call(url, **self.holder_auth)
                stranger = call(url, content_type='application/json', **self.stranger_auth) \
                    if method != 'get' else call(url, **self.stranger_auth)
                if holder.status_code == 405:
                    continue
                if holder.status_code in (401, 403):
                    wrong.append('%s %s: holder %s' % (method, template, holder.status_code))
                if stranger.status_code not in REFUSED:
                    wrong.append('%s %s: stranger %s' % (method, template, stranger.status_code))
        self.assertEqual(wrong, [])

    def test_an_area_holder_puts_it_in_their_own_circuit_and_a_stranger_cannot(self):
        from vent_circuits.models import Circuit
        for user, auth, ok in ((self.holder, self.holder_auth, True),
                               (self.stranger, self.stranger_auth, False)):
            circuit = Circuit.objects.create(name='Road %s' % user.username, owner=user,
                                             game=self.tournament.tournament_game)
            res = self.client.post('/circuits/%s/tournaments/' % circuit.slug,
                                   {'tournament': self.tournament.slug},
                                   content_type='application/json', **auth)
            self.assertEqual(res.status_code < 300, ok, res.content)


class LinkedEventTests(Fixture):
    """Linking changes who enters free, so it is the organiser's (review 1)."""

    def setUp(self):
        super().setUp()
        from vent_event.models import Event
        now = timezone.now()
        self.event = Event.objects.create(
            name='Own %s' % uuid.uuid4().hex[:4], game=self.tournament.tournament_game,
            creator=self.creator, event_type='physical', desc='x', entry_fee=0,
            reg_start_date=now, reg_end_date=now + timedelta(days=4),
            start_date=now + timedelta(days=5), end_date=now + timedelta(days=6))
        self.tournament.is_draft = True
        self.tournament.wizard_answers = {}
        self.tournament.save(update_fields=['is_draft', 'wizard_answers'])

    def edit(self, auth, **fields):
        return self.client.put('/tournament/edit-tournament/%s/' % self.tournament.slug,
                               fields, content_type='application/json', **auth)

    def linked(self):
        from vent_event.models import EventTournamentLink
        return EventTournamentLink.objects.filter(tournament=self.tournament).exists()

    def test_the_holder_cannot_choose_the_event_and_publish(self):
        res = self.edit(self.holder_auth, wizard_answers={'linked_event': self.event.slug},
                        is_draft=False)
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(res.json()['code'], 'CREATOR_ONLY_EVENT_LINK')
        self.assertFalse(self.linked())

    def test_the_holder_cannot_leave_a_choice_for_the_creator_to_publish(self):
        res = self.edit(self.holder_auth, wizard_answers={'linked_event': self.event.slug})
        self.assertEqual(res.status_code, 403, res.content)
        self.tournament.refresh_from_db()
        self.assertNotIn('linked_event', self.tournament.wizard_answers)

    def test_the_holder_cannot_drop_the_organisers_choice(self):
        self.tournament.wizard_answers = {'linked_event': self.event.slug}
        self.tournament.save(update_fields=['wizard_answers'])
        res = self.edit(self.holder_auth, wizard_answers={'linked_event': ''})
        self.assertEqual(res.status_code, 403, res.content)

    def test_the_holder_publishes_with_the_organisers_stored_choice(self):
        self.tournament.wizard_answers = {'linked_event': self.event.slug}
        self.tournament.save(update_fields=['wizard_answers'])
        # Answers sent back without the key leave the stored choice alone.
        res = self.edit(self.holder_auth, wizard_answers={'hide_location': False}, is_draft=False)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(self.linked())


class PlayingHolderTests(Fixture):
    """Somebody who plays never settles their own side's result (review 1)."""

    def a_disputed_match(self, user):
        from .models import TournamentDispute
        mine = TournamentRegistration.objects.create(
            tournament=self.tournament, user=user, status='confirmed')
        theirs = self.match.participant_1
        match = BracketMatch.objects.create(
            tournament=self.tournament, round_number=1, match_number=2 + BracketMatch.objects.count(),
            participant_1=mine, participant_2=theirs)
        dispute = TournamentDispute.objects.create(
            tournament=self.tournament, match=match, raised_by=self.player,
            description='Not the score', status='open')
        return mine, match, dispute

    def test_an_area_holder_and_the_organisations_owner_cannot_rule_their_own(self):
        for user, auth in ((self.holder, self.holder_auth), (self.org_owner, self.org_owner_auth)):
            mine, match, dispute = self.a_disputed_match(user)
            res = self.client.post(
                '/tournament/%s/matches/%s/disputes/%s/rule/'
                % (self.tournament.slug, match.pk, dispute.pk),
                {'ruling': 'dismissed'}, content_type='application/json', **auth)
            self.assertEqual(res.status_code, 403, res.content)
            self.assertEqual(res.json()['code'], 'OWN_DISPUTE')
            res = self.client.post(
                '/tournament/update-bracket/%s/' % self.tournament.slug,
                {'match_id': match.pk, 'score_p1': 3, 'score_p2': 0,
                 'winner_registration_id': mine.pk},
                content_type='application/json', **auth)
            self.assertEqual(res.status_code, 403, res.content)
            self.assertEqual(res.json()['code'], 'OWN_DISPUTE')


class MoneyOutDoorTests(Fixture):
    """Declining a paid entrant and closing check-in give money back out of the
    organiser's take. A named helper can do neither, so the area cannot."""

    def decide(self, auth, decision):
        row = self.match.participant_1
        return self.client.post(
            '/tournament/%s/registrations/' % self.tournament.slug,
            {'registration_ids': [row.pk], 'decision': decision},
            content_type='application/json', **auth)

    def test_a_named_helper_can_do_neither(self):
        TournamentStaff.objects.create(tournament=self.tournament, user=self.stranger,
                                       added_by=self.creator, permissions=list(access.PERMISSIONS))
        self.assertEqual(self.decide(self.stranger_auth, 'decline').status_code, 403)
        res = self.client.post('/tournament/%s/close-check-in/' % self.tournament.slug,
                               **self.stranger_auth)
        self.assertEqual(res.status_code, 403, res.content)

    def charge(self):
        self.tournament.entry_fee = 'Paid'
        self.tournament.entry_fee_price = 5
        self.tournament.options = {'refund_no_shows': True, 'check_in_minutes': 30}
        self.tournament.save(update_fields=['entry_fee', 'entry_fee_price', 'options'])
        self.tournament.registrations.update(entry_fee_paid=True)

    def test_the_holder_declines_who_paid_nothing(self):
        self.assertEqual(self.decide(self.holder_auth, 'decline').status_code, 200)

    def test_the_holder_cannot_decline_a_paid_entry_and_still_accepts(self):
        self.charge()
        res = self.decide(self.holder_auth, 'decline')
        self.assertEqual(res.status_code, 403, res.content)
        self.assertEqual(res.json()['code'], 'CREATOR_ONLY_MONEY')
        self.assertEqual(self.decide(self.holder_auth, 'accept').status_code, 200)
        self.assertEqual(self.decide(self.creator_auth, 'decline').status_code, 200)

    def test_closing_is_the_holders_unless_it_pays_back(self):
        path = '/tournament/%s/check-in/status/' % self.tournament.slug
        self.tournament.options = {'check_in_minutes': 30}
        self.tournament.save(update_fields=['options'])
        self.assertIs(self.client.get(path, **self.holder_auth).json()['data']['can_close'], True)
        self.assertIs(self.client.get(path, **self.player_auth).json()['data']['can_close'], False)
        self.charge()
        self.assertIs(self.client.get(path, **self.holder_auth).json()['data']['can_close'], False)
        self.assertIs(self.client.get(path, **self.creator_auth).json()['data']['can_close'], True)

    def test_the_holder_cannot_close_check_in_that_refunds(self):
        self.charge()
        res = self.client.post('/tournament/%s/close-check-in/' % self.tournament.slug,
                               **self.holder_auth)
        self.assertEqual(res.status_code, 403, res.content)


class TheOrganiserCanSeeWhoTests(Fixture):
    def test_the_staff_answer_names_the_organisation_and_its_people(self):
        res = self.client.get('/tournament/%s/staff/' % self.tournament.slug, **self.creator_auth)
        org = res.json()['data']['organisation']
        self.assertEqual((org['name'], org['slug']), (self.org.org_name, self.org.slug))
        names = {p['username'] for p in org['people']}
        self.assertEqual(names, {self.holder.username, self.org_admin.username,
                                 self.org_owner.username})

    def test_a_personal_tournament_has_none(self):
        self.tournament.tournament_organization = None
        self.tournament.save(update_fields=['tournament_organization'])
        res = self.client.get('/tournament/%s/staff/' % self.tournament.slug, **self.creator_auth)
        self.assertIsNone(res.json()['data']['organisation'])

    def test_attaching_needs_the_tournaments_area_or_ownership(self):
        from vent_auth import org_link
        for user, ok in ((self.holder, True), (self.org_owner, True), (self.org_admin, True),
                         (self.other_area, False), (self.member, False), (self.stranger, False)):
            org, code = org_link.resolve(self.org.slug, user, area=OrgMember.SCOPE_TOURNAMENTS)
            self.assertEqual(org is not None, ok, user.username)
        self.tournament.tournament_organization = None
        self.tournament.tournament_creator = self.other_area
        self.tournament.save(update_fields=['tournament_organization', 'tournament_creator'])
        res = self.client.put('/tournament/edit-tournament/%s/' % self.tournament.slug,
                              {'organization': self.org.slug},
                              content_type='application/json', **self.other_area_auth)
        self.assertEqual(res.status_code, 403, res.content)
        mine = self.client.get('/organization/mine/?for=tournaments', **self.other_area_auth)
        self.assertEqual(mine.json()['data']['organizations'], [])
        mine = self.client.get('/organization/mine/?for=tournaments', **self.holder_auth)
        self.assertEqual(len(mine.json()['data']['organizations']), 1)

    def test_a_tournament_already_there_saves_without_the_area(self):
        self.tournament.tournament_creator = self.other_area
        self.tournament.save(update_fields=['tournament_creator'])
        res = self.client.put('/tournament/edit-tournament/%s/' % self.tournament.slug,
                              {'organization': self.org.slug},
                              content_type='application/json', **self.other_area_auth)
        self.assertEqual(res.status_code, 200, res.content)

    def test_the_role_notice_names_tournaments_and_links_to_them(self):
        from vent_auth.models import Notification
        url = '/organization/%s/role/' % self.org.slug
        res = self.client.post(url, {'username': self.member.username, 'role': 'manager',
                                     'scopes': ['tournaments']},
                               content_type='application/json', **self.org_owner_auth)
        self.assertEqual(res.status_code, 200, res.content)
        note = Notification.objects.filter(user=self.member).latest('pk')
        self.assertIn('tournaments', note.body)
        self.assertEqual(note.link, '/tournaments/my-tournaments')


class OneQuestionPerRequestTests(Fixture):
    def test_a_list_of_twenty_asks_once_which_organisations_are_run(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for n in range(19):
            self.tournament.pk = None
            self.tournament.slug = None
            self.tournament.tournament_title = 'Area Cup copy %s' % n
            self.tournament.save()
        with CaptureQueriesContext(connection) as seen:
            res = self.client.get('/tournament/get-organizer-tournaments/', **self.holder_auth)
        self.assertEqual(len(res.json()['data']), 20)
        member_table = OrgMember._meta.db_table
        asked = [q for q in seen.captured_queries if member_table in q['sql']]
        self.assertLessEqual(len(asked), 1, len(asked))


class DisputeNoticeTests(Fixture):
    """A dispute used to tell the creator alone, whoever was running the desk."""

    def test_everybody_who_can_rule_is_told_and_nobody_else(self):
        scorer, _ = a_user('oa_scorer')
        caster, _ = a_user('oa_caster')
        TournamentStaff.objects.create(tournament=self.tournament, user=scorer, permissions=['report'])
        TournamentStaff.objects.create(tournament=self.tournament, user=caster, permissions=['caster'])
        told = access.people_who_record(self.tournament)
        self.assertEqual(told, {u.user_id for u in (
            self.creator, self.holder, self.org_admin, self.org_owner, scorer)})
        for who in (self.creator, self.holder, self.org_admin, self.org_owner, scorer):
            self.assertTrue(access.may_record_results(who, self.tournament))
        for who in (self.member, self.other_area, caster, self.stranger):
            self.assertFalse(access.may_record_results(who, self.tournament))
