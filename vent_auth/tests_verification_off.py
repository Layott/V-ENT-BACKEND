"""Nobody is verified while verification is off, people or organisations.

The site and the payout queue were switched off on 27 August 2026 and three
doors were not: a paid or prize tournament, claiming a name in one, and asking
for a withdrawal kept refusing people who had nowhere left to be verified
(inbox 751, 752). Every door is pressed here with an unverified account, and
again with the switch on, so the switch is proven to be what decides.
"""
from django.contrib.auth.hashers import make_password
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from vent_tournament import options, requirements
from vent_tournament.models import TournamentRegistration
from vent_tournament.tests import client_for, make_tournament, make_user

from . import kyc
from .models import KYCDocument, Organization, UserWallet, WithdrawalRequest

ON = override_settings(VERIFICATION_ENABLED=True)
OFF = override_settings(VERIFICATION_ENABLED=False)


class Base(TestCase):
    def setUp(self):
        self.organiser = make_user(1)
        self.player = make_user(2)
        self.wallet = UserWallet.objects.get(user=self.player)
        self.wallet.wallet_balance = 200
        self.wallet.pin_hash = make_password('4321')
        self.wallet.save()
        self.client = client_for(self.player)

    def join(self, tournament):
        return self.client.post('/tournament/register-tournament/',
                                {'tournament_id': tournament.tournament_id, 'pin': '4321',
                                 'acknowledge_overlap': True}, format='json')

    def withdraw(self):
        return self.client.post('/auth/wallet/withdraw/initiate/', {
            'amount': 40, 'pin': '4321', 'bank_name': 'GTBank',
            'account_number': '0123456789', 'account_name': 'Payee Payee'}, format='json')


class PersonTests(Base):
    def test_the_switch_ships_off(self):
        self.assertFalse(kyc.is_on())

    @OFF
    def test_a_paid_and_a_prize_tournament_let_an_unverified_player_in(self):
        for more in ({'entry_fee': 'Paid', 'entry_fee_price': 50}, {'prize_type': 'fiat'}):
            t = make_tournament(self.organiser, **more)
            res = self.join(t)
            self.assertIn(res.status_code, (200, 201), res.content)
            self.assertTrue(TournamentRegistration.objects.filter(tournament=t, user=self.player).exists())

    @ON
    def test_switched_on_the_same_player_is_refused(self):
        res = self.join(make_tournament(self.organiser, entry_fee='Paid', entry_fee_price=50))
        self.assertEqual((res.status_code, res.json()['code']), (403, 'KYC_REQUIRED'))

    @OFF
    def test_a_withdrawal_asks_for_the_pin_and_nothing_more(self):
        res = self.withdraw()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(WithdrawalRequest.objects.get().status, 'pending')

    @ON
    def test_switched_on_the_withdrawal_is_refused(self):
        self.assertEqual(self.withdraw().status_code, 403)
        self.assertFalse(WithdrawalRequest.objects.exists())

    def test_a_saved_rule_waits_while_it_is_off(self):
        t = make_tournament(self.organiser)
        t.options = options.clean({'require_kyc': True})
        t.save()
        t.entry_requirements.create(kind='verified_identity', config={})
        listed = '/tournament/%s/requirements/' % t.slug
        with OFF:
            self.assertIsNone(requirements.entry_gate(t, self.player))
            data = self.client.get(listed).json()['data']
            self.assertEqual((data['requirements'], data['open_to_everyone']), ([], True))
            self.assertNotIn('verified_identity', [k['kind'] for k in data['catalogue']])
            # The organiser saves the list they were shown: the waiting rule is kept.
            res = client_for(self.organiser).put(listed + 'set/', {'requirements': [{'kind': 'profile_image'}]}, format='json')
            self.assertEqual([r['kind'] for r in res.json()['data']['requirements']], ['profile_image'])
        with ON:
            kinds = [r['kind'] for r in self.client.get(listed).json()['data']['requirements']]
            self.assertEqual(sorted(kinds), ['profile_image', 'verified_identity'])
            self.assertIsNotNone(requirements.entry_gate(t, self.player))

    @OFF
    def test_no_identity_document_is_taken(self):
        res = self.client.post('/auth/wallet/kyc/submit/', {'document_type': 'passport'})
        self.assertEqual((res.status_code, res.json()['code']), (409, 'VERIFICATION_OFF'))
        self.assertFalse(KYCDocument.objects.exists())

    def test_the_site_is_told(self):
        for switch, said in ((OFF, False), (ON, True)):
            with switch:
                flags = APIClient().get('/auth/platform/modules/').json()['data']['feature_flags']
                self.assertIs(flags['verification_enabled'], said)


class OrganisationTests(Base):
    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(org_name='Marked House', org_owner=self.organiser,
                                               org_creator=self.organiser, verified=True)
        self.owner = client_for(self.organiser)

    def shown(self):
        rows = APIClient().get('/organization/list/').json()['data']['organizations']
        return [r['verified'] for r in rows]

    @OFF
    def test_no_organisation_wears_the_mark(self):
        self.assertEqual(self.shown(), [False])

    @OFF
    def test_the_filter_hides_nobody(self):
        rows = APIClient().get('/organization/list/?verified=true').json()['data']['organizations']
        self.assertEqual(len(rows), 1)

    @ON
    def test_the_mark_comes_back_with_the_switch(self):
        self.assertEqual(self.shown(), [True])

    @OFF
    def test_an_organisation_cannot_ask(self):
        Organization.objects.update(verified=False)
        url = '/organization/%s/request-verification/' % self.org.slug
        self.assertEqual((lambda r: (r.status_code, r.json()['code']))(self.owner.post(url)), (409, 'VERIFICATION_OFF'))
        # Somebody who does not own it is still refused for that reason first.
        self.assertEqual(self.client.post(url).status_code, 403)
        self.org.refresh_from_db()
        self.assertFalse(self.org.verification_requested)
