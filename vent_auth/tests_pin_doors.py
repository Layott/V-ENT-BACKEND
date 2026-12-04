# -*- coding: utf-8 -*-
"""The wallet PIN at the three doors that moved coins without it (inbox 636).

CEO, 4 December 2026, on the PIN settings now saves: "it should also be what
is actually used for payments and it work severywhere necessaary". Tickets,
entry fees, stalls, vendor orders, game fees, sends, withdrawals and shared
wallets all called wallets.check_pin. Three doors did not:

* buying Premium with coins,
* a subscription's first charge when the wallet pays it,
* Pay prizes when the organiser's wallet tops the pool up.

A missing PIN is PIN_NEEDED and is not counted as a wrong try, so a screen can
press first and ask only when the wallet is what pays. A wrong one counts, as
at every door. What runs later on an earlier say-so (renewals, a scheduled
payout) does not come through these doors.
"""
from django.contrib.auth.hashers import make_password
from django.test import TestCase

from vent_auth.models import UserWallet
import vent_auth.tests_premium_sale as premium_fixtures
import vent_tournament.tests as tournament_fixtures

PIN = '2468'


def wallet_of(user):
    return UserWallet.objects.get(user=user)


class PremiumDoorTests(TestCase):

    def setUp(self):
        premium_fixtures.set_price(monthly=25, yearly=250)
        self.user = premium_fixtures.make_user(70, coins=100)
        self.client = premium_fixtures.client_for(self.user)

    def buy(self, **extra):
        return self.client.post('/auth/premium/buy/', dict({'months': 1}, **extra), format='json')

    def test_no_pin_is_asked_for_and_not_counted(self):
        res = self.buy()
        self.assertEqual((res.status_code, res.data['code']), (400, 'PIN_NEEDED'))
        self.assertEqual(wallet_of(self.user).wallet_balance, 100)
        self.assertEqual(wallet_of(self.user).pin_failures, 0)

    def test_a_wrong_pin_is_refused_and_counted(self):
        res = self.buy(pin='0000')
        self.assertEqual((res.status_code, res.data['code']), (400, 'INVALID_PIN'))
        self.assertEqual(res.data['data']['tries_left'], 4)
        self.assertEqual(wallet_of(self.user).wallet_balance, 100)
        self.assertEqual(wallet_of(self.user).pin_failures, 1)

    def test_the_right_pin_buys_it(self):
        res = self.buy(pin=premium_fixtures.TEST_PIN)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(wallet_of(self.user).wallet_balance, 75)

    def test_a_wallet_with_no_pin_is_told_to_set_one(self):
        UserWallet.objects.filter(user=self.user).update(pin_hash=None)
        res = self.buy(pin='1234')
        self.assertEqual((res.status_code, res.data['code']), (400, 'PIN_REQUIRED'))

    def test_short_of_coins_is_said_with_the_numbers_not_a_pin_question(self):
        UserWallet.objects.filter(user=self.user).update(wallet_balance=5)
        res = self.buy()
        self.assertEqual((res.status_code, res.data['code']), (402, 'INSUFFICIENT_FUNDS'))


class SubscriptionDoorTests(TestCase):

    def setUp(self):
        from vent_billing.factories import a_plan, a_user
        self.organiser, _ = a_user('pd_org')
        self.member, self.auth = a_user('pd_member', coins=50)
        UserWallet.objects.filter(user=self.member).update(pin_hash=make_password(PIN))
        self.plan = a_plan(self.organiser, name='PIN Plan', price_vc=5)
        self.url = '/billing/plan/%s/subscribe/' % self.plan.slug

    def test_the_wallet_paying_asks_for_the_pin(self):
        res = self.client.post(self.url, {}, content_type='application/json', **self.auth)
        self.assertEqual((res.status_code, res.json()['code']), (400, 'PIN_NEEDED'))
        self.assertEqual(wallet_of(self.member).wallet_balance, 50)

    def test_a_wrong_pin_charges_nothing(self):
        res = self.client.post(self.url, {'pin': '0000'}, content_type='application/json',
                               **self.auth)
        self.assertEqual(res.json()['code'], 'INVALID_PIN')
        self.assertEqual(wallet_of(self.member).wallet_balance, 50)

    def test_the_right_pin_subscribes(self):
        res = self.client.post(self.url, {'pin': PIN}, content_type='application/json',
                               **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(wallet_of(self.member).wallet_balance, 45)

    def test_a_card_paying_is_not_asked_for_the_wallet_pin(self):
        """Short of coins with a saved card: the card is charged through
        Paystack, so no wallet PIN stands in front of it."""
        from unittest import mock
        from vent_billing import charging
        from vent_billing.factories import a_card
        UserWallet.objects.filter(user=self.member).update(wallet_balance=0)
        a_card(self.member)
        with mock.patch.object(charging, '_collect_from_card',
                               return_value=(True, 'REF-T', '', '')):
            res = self.client.post(self.url, {}, content_type='application/json', **self.auth)
        self.assertNotEqual(res.json().get('code'), 'PIN_NEEDED', res.content[:300])


class PrizeTopUpDoorTests(TestCase):
    """The pool has no entries, so every prize comes from the organiser's wallet."""

    def setUp(self):
        self.org, self.t = tournament_fixtures.PrizeDistributionTests._completed_tournament_with_prizes(self)
        self.url = '/tournament/%s/distribute-prizes/' % self.t.tournament_id

    def pay(self, user, **extra):
        return tournament_fixtures.client_for(user).post(
            self.url, dict({'confirm': True}, **extra), format='json')

    def test_the_top_up_asks_for_the_organisers_pin(self):
        res = self.pay(self.org)
        self.assertEqual((res.status_code, res.json()['code']), (400, 'PIN_NEEDED'))
        self.assertEqual(res.json()['data']['from_wallet_vc'], 1500)
        self.assertEqual(wallet_of(self.org).wallet_balance, 1500)

    def test_a_wrong_pin_pays_nobody(self):
        res = self.pay(self.org, pin='0000')
        self.assertEqual(res.json()['code'], 'INVALID_PIN')
        self.assertEqual(wallet_of(self.org).wallet_balance, 1500)

    def test_the_right_pin_pays(self):
        res = self.pay(self.org, pin='2468')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(wallet_of(self.org).wallet_balance, 0)

    def test_an_admin_cannot_spend_the_organisers_wallet(self):
        admin = tournament_fixtures.make_user(90, staff=True)
        res = self.pay(admin, pin='2468')
        self.assertEqual((res.status_code, res.json()['code']), (403, 'TOPUP_ORGANISER_ONLY'))
        self.assertEqual(wallet_of(self.org).wallet_balance, 1500)

    def test_a_wallet_that_cannot_cover_it_is_told_so_without_a_pin(self):
        UserWallet.objects.filter(user=self.org).update(wallet_balance=10)
        res = self.pay(self.org)
        self.assertEqual((res.status_code, res.json()['code']), (402, 'POOL_SHORT'))
