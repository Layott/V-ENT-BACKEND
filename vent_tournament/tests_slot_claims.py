"""Claiming a named slot (inbox 743)."""
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from vent_auth import placeholders
from vent_auth.models import Notification, Users, UserWallet
from vent_event.models import Event, EventTournamentLink

from . import invite_codes, slot_claims
from .models import (BracketMatch, MatchPlayerStat, SlotClaim, Tournament, TournamentInvite,
                     TournamentMVP, TournamentRegistration, TournamentStaff)
from .tests_access import a_user
from .tests_join_links import Base


class ClaimBase(Base):
    def setUp(self):
        super().setUp()
        self.helper, self.helper_auth = a_user('jl_helper')
        TournamentStaff.objects.create(
            tournament=self.tournament, user=self.helper, permissions=['place'])
        self.scorer, self.scorer_auth = a_user('jl_scorer')
        TournamentStaff.objects.create(
            tournament=self.tournament, user=self.scorer, permissions=['report'])
        self.stand_in = placeholders.make('Chidi', 'Chidi O')
        self.slot = self.entry(self.stand_in)
        self.link = self.invite(lets_claim=True, max_uses=10)

    def entry(self, user, **more):
        return TournamentRegistration.objects.create(
            tournament=self.tournament, user=user, status='confirmed', **more)

    def claim(self, auth=None, slot=None, code='LINK1'):
        return self.post(self.url('join/%s/claim/' % code),
                         {'registration_id': (slot or self.slot).pk},
                         self.player_auth if auth is None else auth)

    def answer(self, token, decision, auth=None):
        return self.post(self.url('claims/%s/' % token), {'decision': decision},
                         auth or self.auth)

    def refused(self, res, status, code):
        self.assertEqual((res.status_code, res.json()['code']), (status, code), res.json())

    def nothing_written(self):
        self.assertFalse(SlotClaim.objects.exists())
        self.assertEqual(self.used(self.link), 0)
        self.slot.refresh_from_db()
        self.assertEqual(self.slot.user_id, self.stand_in.pk)


class AskTests(ClaimBase):
    def test_signed_out(self):
        res = self.claim(auth={})
        self.assertEqual(res.status_code, 401, res.json())
        self.nothing_written()

    def test_a_claim_waits_and_staff_who_place_are_told(self):
        res = self.claim()
        self.assertEqual(res.status_code, 201, res.json())
        claim = res.json()['data']['claim']
        self.assertEqual((claim['status'], claim['name']), ('pending', 'Chidi O'))
        self.assertTrue(claim['token'].startswith('sc_'))
        self.assertEqual(self.used(self.link), 1)
        told = set(Notification.objects.values_list('user_id', flat=True))
        self.assertEqual(told, {self.organiser.pk, self.helper.pk})
        self.assertIn(self.ref, Notification.objects.first().link)

    def test_the_link_shows_names_only_to_somebody_signed_in(self):
        data = self.client.get(self.url('join/LINK1/')).json()['data']
        self.assertEqual((data['slots'], data['slots_open']), ([], 1))
        data = self.client.get(self.url('join/LINK1/'), **self.player_auth).json()['data']
        self.assertEqual(data['slots'], [{'registration_id': self.slot.pk, 'name': 'Chidi O'}])
        self.claim()
        data = self.client.get(self.url('join/LINK1/'), **self.player_auth).json()['data']
        self.assertEqual((data['my_claim']['status'], data['my_entry']), ('pending', False))

    def test_the_link_refusals(self):
        for field, value, code in (
                ('opens_at', timezone.now() + timedelta(hours=1), 'INVITE_NOT_OPEN'),
                ('closes_at', timezone.now() - timedelta(hours=1), 'INVITE_OVER'),
                ('max_uses', 0, 'INVITE_SPENT'),
                ('lets_claim', False, 'CLAIMS_OFF')):
            before = getattr(self.link, field)
            TournamentInvite.objects.filter(pk=self.link.pk).update(**{field: value})
            self.refused(self.claim(), 403, code)
            TournamentInvite.objects.filter(pk=self.link.pk).update(**{field: before})
        self.refused(self.claim(code='NOPE'), 403, 'INVITE_REQUIRED')
        self.nothing_written()

    def test_a_google_account_is_not_claimable(self):
        google, _auth = a_user('jl_google')
        google.set_unusable_password()
        google.login_session_token = None
        google.login_session_created_at = None
        google.save()
        theirs = self.entry(google)
        self.refused(self.claim(slot=theirs), 404, 'SLOT_NOT_FOUND')
        self.assertNotIn(theirs.pk, [s['registration_id']
                                     for s in slot_claims.slots(self.tournament)])

    def test_a_stand_in_who_has_signed_in_is_not_claimable(self):
        Users.objects.filter(pk=self.stand_in.pk).update(login_session_created_at=timezone.now())
        self.refused(self.claim(), 404, 'SLOT_NOT_FOUND')

    def test_another_tournaments_place(self):
        other = Tournament.objects.create(
            tournament_title='Elsewhere JL', tournament_creator=self.organiser,
            start_date_and_time=timezone.now() + timedelta(days=1),
            end_date_and_time=timezone.now() + timedelta(days=2), is_draft=False,
            entry_fee='Free', entry_fee_price=0)
        theirs = TournamentRegistration.objects.create(
            tournament=other, user=placeholders.make('Away'), status='confirmed')
        self.refused(self.claim(slot=theirs), 404, 'SLOT_NOT_FOUND')
        self.nothing_written()

    def test_already_registered(self):
        self.entry(self.player)
        self.refused(self.claim(), 409, 'ALREADY_REGISTERED')
        self.assertEqual(self.used(self.link), 0)

    def test_one_waiting_claim_each_even_on_a_single_use_link(self):
        TournamentInvite.objects.filter(pk=self.link.pk).update(max_uses=1)
        second = self.entry(placeholders.make('Bola'))
        self.claim()
        self.refused(self.claim(slot=second), 409, 'CLAIM_WAITING')
        self.assertEqual(self.used(self.link), 1)

    def test_over_tournament(self):
        for state in ('completed', 'cancelled'):
            Tournament.objects.filter(pk=self.tournament.pk).update(status=state)
            self.refused(self.claim(), 409, 'STATE_CONFLICT')
        self.nothing_written()

    @override_settings(VERIFICATION_ENABLED=True)
    def test_entry_rules_answer_as_the_join_door_does(self):
        self.tournament.options = {'require_kyc': True}
        self.tournament.save()
        self.refused(self.claim(), 403, 'NOT_ELIGIBLE')
        self.nothing_written()
        self.tournament.options = {}
        self.tournament.save()
        self.tournament.entry_requirements.create(kind='profile_image', config={})
        res = self.claim()
        self.refused(res, 403, 'REQUIREMENTS_NOT_MET')
        self.assertTrue(res.json()['data']['outstanding'])
        self.nothing_written()

    @override_settings(VERIFICATION_ENABLED=True)
    def test_a_prize_or_paid_tournament_asks_for_a_checked_identity(self):
        Tournament.objects.filter(pk=self.tournament.pk).update(
            entry_fee='Paid', entry_fee_price=50)
        UserWallet.objects.filter(user=self.player).update(kyc_verified=False)
        self.refused(self.claim(), 403, 'KYC_REQUIRED')
        self.nothing_written()
        UserWallet.objects.filter(user=self.player).update(kyc_verified=True)
        res = self.claim()
        self.assertEqual(res.status_code, 201, res.json())

    def test_when_the_event_ticket_is_the_entry_a_claim_needs_one(self):
        now = timezone.now()
        event = Event.objects.create(
            name='Festival', creator=self.organiser, event_type='physical', desc='x',
            entry_fee=0, start_date=now + timedelta(days=5), end_date=now + timedelta(days=6),
            reg_start_date=now - timedelta(days=1), reg_end_date=now + timedelta(days=4))
        EventTournamentLink.objects.create(
            event=event, tournament=self.tournament,
            entry_mode=EventTournamentLink.ENTRY_TICKET)
        res = self.claim()
        self.refused(res, 403, 'EVENT_TICKET_REQUIRED')
        self.assertEqual(res.json()['data']['event_name'], 'Festival')
        self.nothing_written()

    def test_a_banned_account(self):
        Users.objects.filter(pk=self.player.pk).update(is_active=False)
        self.refused(self.claim(), 403, 'ACCOUNT_NOT_CONFIRMED_PLEASE')
        self.nothing_written()

    def test_the_last_use_taken_since_the_link_was_read(self):
        TournamentInvite.objects.filter(pk=self.link.pk).update(max_uses=1)
        with mock.patch.object(invite_codes, 'spend', return_value=False):
            res = self.claim()
        self.assertEqual(res.status_code, 403, res.json())
        self.nothing_written()


class AnswerTests(ClaimBase):
    def token(self, auth=None, slot=None):
        res = self.claim(auth=auth, slot=slot)
        self.assertEqual(res.status_code, 201, res.json())
        return res.json()['data']['claim']['token']

    def test_approving_keeps_the_bracket_and_moves_this_tournaments_rows(self):
        other_side = self.entry(placeholders.make('Tayo'))
        match = BracketMatch.objects.create(
            tournament=self.tournament, round_number=1, match_number=1,
            participant_1=self.slot, participant_2=other_side)
        stat = MatchPlayerStat.objects.create(
            match=match, player=self.stand_in, registration=self.slot, key='kills', value=3)
        TournamentMVP.objects.create(tournament=self.tournament, player=self.stand_in)
        TournamentRegistration.objects.filter(pk=self.slot.pk).update(
            seed=4, welcomed_at=timezone.now())
        token = self.token()
        Notification.objects.all().delete()

        res = self.answer(token, 'approve', self.helper_auth)
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.json()['data']['claim']['status'], 'approved')
        self.slot.refresh_from_db()
        match.refresh_from_db()
        stat.refresh_from_db()
        self.stand_in.refresh_from_db()
        self.assertEqual((self.slot.user_id, self.slot.seed, self.slot.status,
                          self.slot.entry_fee_paid),
                         (self.player.pk, 4, 'confirmed', False))
        self.assertEqual(match.participant_1_id, self.slot.pk)
        self.assertEqual(stat.player_id, self.player.pk)
        self.assertEqual(TournamentMVP.objects.get().player_id, self.player.pk)
        self.assertFalse(self.stand_in.is_active)
        self.assertIsNotNone(self.slot.welcomed_at)
        self.assertEqual(self.used(self.link), 1)
        titles = list(Notification.objects.filter(user=self.player)
                      .values_list('title', flat=True))
        self.assertIn('Welcome to Join Link Cup', titles)
        self.assertEqual(len(titles), 2, titles)

    def test_a_stand_in_still_entered_elsewhere_stays_and_keeps_those_rows(self):
        other = Tournament.objects.create(
            tournament_title='Second JL', tournament_creator=self.organiser,
            start_date_and_time=timezone.now() + timedelta(days=20),
            end_date_and_time=timezone.now() + timedelta(days=21), is_draft=False,
            entry_fee='Free', entry_fee_price=0)
        kept = TournamentRegistration.objects.create(
            tournament=other, user=self.stand_in, status='confirmed')
        TournamentMVP.objects.create(tournament=other, player=self.stand_in)
        self.assertEqual(self.answer(self.token(), 'approve').status_code, 200)
        kept.refresh_from_db()
        self.stand_in.refresh_from_db()
        self.assertEqual(kept.user_id, self.stand_in.pk)
        self.assertEqual(TournamentMVP.objects.get(tournament=other).player_id, self.stand_in.pk)
        self.assertTrue(self.stand_in.is_active)

    def test_refusing_gives_the_use_back(self):
        token = self.token()
        Notification.objects.all().delete()
        self.assertEqual(self.answer(token, 'refuse').status_code, 200)
        self.assertEqual(self.used(self.link), 0)
        self.assertEqual(list(Notification.objects.values_list('user_id', flat=True)),
                         [self.player.pk])
        self.refused(self.answer(token, 'approve'), 409, 'CLAIM_ANSWERED')
        self.assertEqual(self.used(self.link), 0)
        # They may ask again.
        self.assertEqual(self.claim().status_code, 201)

    def test_two_rivals(self):
        first = self.token()
        second = self.token(auth=self.stranger_auth)
        res = self.client.get(self.url('claims/'), **self.helper_auth)
        data = res.json()['data']
        self.assertEqual(data['waiting'], 2)
        self.assertEqual(data['claims'][0]['rivals'][0]['token'], second)
        self.assertEqual(data['claims'][0]['claimant']['username'], 'jl_player')
        self.assertIn('picture', data['claims'][0]['claimant'])

        self.assertEqual(self.answer(first, 'approve').status_code, 200)
        self.assertEqual(SlotClaim.objects.get(token=second).status, 'refused')
        self.assertEqual(self.used(self.link), 1)
        self.assertTrue(Notification.objects.filter(
            user=self.stranger, title__contains='declined').exists())
        self.refused(self.claim(auth=self.stranger_auth), 409, 'SLOT_TAKEN')

    def test_approving_twice_with_stale_objects(self):
        token = self.token()
        slot_claims.answer(self.tournament, token, self.organiser, True)
        with self.assertRaises(slot_claims.ClaimError) as caught:
            slot_claims.answer(self.tournament, token, self.helper, True)
        self.assertEqual(caught.exception.code, 'CLAIM_ANSWERED')

    def test_everything_is_asked_again_at_approval(self):
        token = self.token()
        entered = self.entry(self.player)
        self.refused(self.answer(token, 'approve'), 409, 'ALREADY_REGISTERED')
        entered.delete()
        Users.objects.filter(pk=self.stand_in.pk).update(login_session_created_at=timezone.now())
        self.refused(self.answer(token, 'approve'), 404, 'SLOT_NOT_FOUND')
        Tournament.objects.filter(pk=self.tournament.pk).update(status='completed')
        self.refused(self.answer(token, 'approve'), 409, 'STATE_CONFLICT')
        self.assertEqual(SlotClaim.objects.get().status, 'pending')

    def test_a_waiting_claim_ends_when_the_player_enters_another_way(self):
        self.token()
        self.entry(self.player)
        res = self.client.get(self.url('claims/'), **self.auth)
        self.assertEqual((res.json()['data']['waiting'], SlotClaim.objects.get().status),
                         (0, 'withdrawn'))
        self.assertEqual(self.used(self.link), 0)

    def test_a_waiting_claim_ends_when_the_place_is_gone(self):
        self.token()
        TournamentRegistration.objects.filter(pk=self.slot.pk).update(status='withdrawn')
        res = self.client.get(self.url('join/LINK1/'), **self.player_auth)
        self.assertEqual(res.json()['data']['my_claim']['status'], 'refused')
        self.assertEqual(self.used(self.link), 0)
        # Not stuck behind it: another name can be asked for.
        other = self.entry(placeholders.make('Ngozi', 'Ngozi U'))
        self.assertEqual(self.claim(slot=other).status_code, 201)

    def test_taken_on_the_spot_when_the_link_does_not_ask(self):
        TournamentInvite.objects.filter(pk=self.link.pk).update(approve_claims=False)
        res = self.claim()
        self.assertEqual(res.json()['data']['claim']['status'], 'approved', res.json())
        self.slot.refresh_from_db()
        self.assertEqual(self.slot.user_id, self.player.pk)
        self.assertEqual(self.used(self.link), 1)
        self.assertEqual(list(Notification.objects.values_list('title', flat=True)),
                         ['Welcome to Join Link Cup'])

    def test_who_may_read_and_answer(self):
        token = self.token()
        for auth in ({}, self.stranger_auth, self.scorer_auth, self.player_auth):
            res = self.client.get(self.url('claims/'), **auth)
            self.assertIn(res.status_code, (401, 403), res.json())
            res = self.post(self.url('claims/%s/' % token), {'decision': 'approve'}, auth)
            self.assertIn(res.status_code, (401, 403), res.json())
        self.assertEqual(SlotClaim.objects.get().status, 'pending')
        self.refused(self.answer('sc_nothing', 'approve'), 404, 'CLAIM_NOT_FOUND')
        self.refused(self.answer(token, 'maybe'), 400, 'VALIDATION_ERROR')

    def test_only_the_claimant_takes_it_back(self):
        token = self.token()
        url = self.url('claims/%s/withdraw/' % token)
        self.refused(self.post(url, {}, self.stranger_auth), 404, 'CLAIM_NOT_FOUND')
        self.assertEqual(self.post(url, {}, {}).status_code, 401)
        self.assertEqual(self.post(url, {}, self.player_auth).status_code, 200)
        self.assertEqual(self.used(self.link), 0)
        self.refused(self.post(url, {}, self.player_auth), 409, 'CLAIM_ANSWERED')
        self.assertEqual(self.used(self.link), 0)

    def test_deleting_the_tournament_takes_its_claims(self):
        self.token()
        self.tournament.delete()
        self.assertFalse(SlotClaim.objects.exists())
