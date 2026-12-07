"""Events priced in pounds (inbox 642, CEO 7 December 2026).

`Event.currency` is the currency the ticket prices are set and charged in.
What these hold:

* the price rule follows the currency: whole coins in naira, the hundredth and
  the gateway's minimum in pounds;
* an organiser can only price in a currency the account has proven;
* the quote prices a GBP ticket in GBP (discounts and promo included) and
  converts once, at a pinned rate when there is one; naira is unchanged;
* the card checkout charges exactly the GBP total, pinned, through
  Flutterwave whatever provider was asked for, and issues the tickets at the
  rate the card was charged at, keeping GBP on each ticket;
* the wallet door refuses a paid GBP ticket and still gives a free one;
* changing the currency converts the tier prices; the tier editor follows it.

Flutterwave is faked at the HTTP layer and its rate is patched, as in
vent_auth/tests_local_currency.py.
"""
import os
from datetime import time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from vent_auth import flutterwave_currency as fx
from vent_auth.models import AdminSetting, ForeignCharge, Games, UserWallet
from vent_auth.tests_flutterwave import ENV, a_user, link, paid

from . import ledger, money
from .models import Event, EventLedgerEntry, EventPromo, Ticket, TicketTier
from .views_guest import fulfil_flutterwave

#: Naira per pound, as Flutterwave's rates call would give it.
GBP_RATE = Decimal('1800')


def fake_rate(currency):
    return {'NGN': Decimal('1'), 'GBP': GBP_RATE, 'USD': Decimal('1500')}[currency]


@override_settings(DEBUG=True)
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.env = patch.dict(os.environ, ENV)
        self.env.start()
        AdminSetting.put(fx.SETTING_SECTION, currencies=['GBP', 'USD'])
        self.rate = patch.object(fx, 'rate', side_effect=fake_rate)
        self.rate.start()
        self.organiser, self.auth = a_user('gbp_org')
        self.buyer, self.buyer_auth = a_user('gbp_buyer')
        game = Games.objects.create(game_title='GBP Probe Game')
        now = timezone.localtime(timezone.now())
        self.event = Event.objects.create(
            name='Tee Tee Night', game=game, creator=self.organiser,
            event_type='physical', desc='Glasgow', entry_fee=0, currency='GBP',
            reg_start_date=timezone.now(),
            reg_end_date=timezone.now() + timedelta(days=30),
            event_date=(now + timedelta(days=30)).date(),
            start_date=timezone.now() + timedelta(days=30),
            end_date=timezone.now() + timedelta(days=30, hours=5),
            start_time=time(18, 0), end_time=time(23, 0), location='Paisley')
        self.tier = TicketTier.objects.create(
            event=self.event, name='Early birds', price=Decimal('10.00'), quantity=100)

    def tearDown(self):
        self.rate.stop()
        self.env.stop()


class PriceRuleTests(Base):
    def test_naira_keeps_whole_coins(self):
        self.assertIsNone(money.price_problem('NGN', 5000))
        self.assertEqual(money.price_problem('NGN', 1500)[0], 'PRICE_NOT_WHOLE_COINS')

    def test_pounds_go_to_the_penny_and_the_gateway_floor(self):
        self.assertIsNone(money.price_problem('GBP', '10'))
        self.assertIsNone(money.price_problem('GBP', '10.50'))
        self.assertIsNone(money.price_problem('GBP', 0))
        self.assertEqual(money.price_problem('GBP', '10.555')[0], money.CODE_PRECISION)
        self.assertEqual(money.price_problem('GBP', '0.50')[0], money.CODE_MINIMUM)
        self.assertEqual(money.price_problem('GBP', '-1')[0], money.CODE_INVALID)

    def test_whole_unit_currencies_refuse_fractions(self):
        self.assertEqual(money.price_problem('XOF', '100.5')[0], money.CODE_PRECISION)

    def test_the_pickers_are_told_the_same_list(self):
        res = self.client.get('/event/price-currencies/')
        self.assertEqual(res.status_code, 200, res.content[:200])
        rows = res.json()['data']['currencies']
        self.assertEqual([r['code'] for r in rows], ['NGN', 'GBP', 'USD'])
        self.assertEqual(rows[1]['minimum'], '1')

    def test_only_proven_currencies_may_be_used(self):
        self.assertTrue(money.may_price_in('GBP'))
        self.assertTrue(money.may_price_in('NGN'))
        self.assertFalse(money.may_price_in('CAD'))
        self.assertEqual([c['code'] for c in money.chargeable()], ['NGN', 'GBP', 'USD'])


class QuoteTests(Base):
    def test_a_pound_ticket_is_quoted_in_pounds_and_converted_once(self):
        q = ledger.quote(self.tier, 2, self.event, channel='naira')
        self.assertEqual(q['currency'], 'GBP')
        self.assertEqual(q['unit_local'], Decimal('10.00'))
        self.assertEqual(q['tickets_local'], Decimal('20.00'))
        self.assertEqual(q['unit_ngn'], Decimal('18000.00'))
        self.assertEqual(q['tickets_ngn'], Decimal('36000.00'))
        self.assertEqual(q['total_local'], Decimal('20.00'))  # fee on the organiser

    def test_the_buyers_fee_is_rounded_up_in_pounds(self):
        Event.objects.filter(pk=self.event.pk).update(fee_bearer='buyer')
        self.event.refresh_from_db()
        q = ledger.quote(self.tier, 1, self.event, channel='naira')
        # 5% of 18,000 plus 100 = 1,000 naira = 0.5555 pounds, charged 0.56.
        self.assertEqual(q['buyer_fee_ngn'], Decimal('1000.00'))
        self.assertEqual(q['buyer_fee_local'], Decimal('0.56'))
        self.assertEqual(q['total_local'], Decimal('10.56'))

    def test_a_promo_in_pounds_comes_off_before_the_conversion(self):
        promo = EventPromo.objects.create(event=self.event, code='TWO', kind='amount',
                                          value=Decimal('2'))
        q = ledger.quote(self.tier, 1, self.event, channel='naira', promo=promo)
        self.assertEqual(q['unit_local'], Decimal('8.00'))
        self.assertEqual(q['unit_ngn'], Decimal('14400.00'))

    def test_a_pinned_rate_wins_over_todays(self):
        q = ledger.quote(self.tier, 1, self.event, channel='naira', rate=Decimal('2000'))
        self.assertEqual(q['unit_ngn'], Decimal('20000.00'))
        self.assertEqual(q['rate'], Decimal('2000'))

    def test_naira_is_unchanged(self):
        Event.objects.filter(pk=self.event.pk).update(currency='NGN')
        self.event.refresh_from_db()
        TicketTier.objects.filter(pk=self.tier.pk).update(price=Decimal('5000'))
        self.tier.refresh_from_db()
        q = ledger.quote(self.tier, 1, self.event)
        self.assertEqual((q['currency'], q['unit_ngn'], q['unit_vc'], q['unit_local']),
                         ('NGN', Decimal('5000'), 5, Decimal('5000.00')))

    def test_a_free_ticket_needs_no_rate(self):
        free = TicketTier.objects.create(event=self.event, name='Guest', price=0, quantity=5)
        with patch.object(fx, 'rate', side_effect=fx.CurrencyError('RATE_UNAVAILABLE', 'x')):
            q = ledger.quote(free, 1, self.event)
        self.assertEqual(q['total_local'], Decimal('0.00'))

    def test_the_quote_endpoint_says_the_currency_and_the_card(self):
        res = self.client.get('/event/%s/quote/?tier=%s&quantity=1' % (self.event.slug, self.tier.id))
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        self.assertEqual((data['currency'], data['total_local'], data['pay_by_card_only'],
                          data['channel']), ('GBP', 10.0, True, 'naira'))

    def test_the_tier_list_carries_the_pound_price(self):
        res = self.client.get('/event/%s/ticket-types/' % self.event.slug)
        self.assertEqual(res.status_code, 200, res.content[:300])
        body = res.json()['data']
        rows = body if isinstance(body, list) else (body.get('tiers') or body.get('results') or [])
        row = [r for r in rows if r['id'] == self.tier.id][0]
        self.assertEqual((row['currency'], row['price_local'], row['price_ngn'], row['is_free']),
                         ('GBP', 10.0, 18000.0, False))


class CardDoorTests(Base):
    def buy(self, auth=None, **extra):
        body = {'tier_id': self.tier.id, 'quantity': 1, 'email': 'fan@example.test',
                'provider': 'paystack'}
        body.update(extra)
        return self.client.post('/event/%s/guest-buy/' % self.event.slug, body,
                                content_type='application/json', **(auth or {}))

    def test_the_card_is_charged_exactly_ten_pounds_through_flutterwave(self):
        with patch('requests.request', return_value=link()) as sent:
            res = self.buy()
        self.assertEqual(res.status_code, 200, res.content[:400])
        payload = sent.call_args.kwargs['json']
        self.assertEqual((payload['currency'], payload['amount']), ('GBP', '10.00'))
        data = res.json()['data']
        self.assertEqual((data['provider'], data['currency'], data['amount']),
                         ('flutterwave', 'GBP', '10.00'))
        charge = ForeignCharge.objects.get(reference=data['reference'])
        self.assertEqual((charge.currency, charge.amount, charge.amount_ngn),
                         ('GBP', Decimal('10.00'), Decimal('18000.00')))

    def test_tickets_are_issued_at_the_rate_the_card_was_charged_at(self):
        with patch('requests.request', return_value=link()):
            reference = self.buy(auth=self.buyer_auth).json()['data']['reference']
        # The rate moves before the money is confirmed.
        with patch.object(fx, 'rate', return_value=Decimal('2500')), \
                patch('requests.get', return_value=paid(reference, 10.00, currency='GBP')):
            code, tickets = fulfil_flutterwave(reference)
        self.assertEqual(code, 'issued')
        ticket = tickets[0]
        self.assertEqual((ticket.price_currency, ticket.price_local, ticket.price_ngn),
                         ('GBP', Decimal('10.00'), Decimal('18000.00')))
        organiser_line = EventLedgerEntry.objects.get(ticket=ticket, kind=EventLedgerEntry.KIND_ORGANISER)
        self.assertEqual(organiser_line.gross_ngn, Decimal('18000.00'))

    def test_a_price_changed_after_paying_does_not_change_the_ticket(self):
        # Found by the walk of 7 December: charged GBP 10, the organiser moved
        # the price to GBP 12.50, and the ticket was recorded at GBP 12.50.
        with patch('requests.request', return_value=link()):
            reference = self.buy().json()['data']['reference']
        TicketTier.objects.filter(pk=self.tier.pk).update(price=Decimal('12.50'))
        with patch('requests.get', return_value=paid(reference, 10.00, currency='GBP')):
            code, tickets = fulfil_flutterwave(reference)
        self.assertEqual(code, 'issued')
        self.assertEqual((tickets[0].price_local, tickets[0].price_ngn),
                         (Decimal('10.00'), Decimal('18000.00')))

    def test_a_short_payment_issues_nothing(self):
        with patch('requests.request', return_value=link()):
            reference = self.buy().json()['data']['reference']
        with patch('requests.get', return_value=paid(reference, 9.99, currency='GBP')):
            code, _ = fulfil_flutterwave(reference)
        self.assertEqual(code, 'not_paid')
        self.assertFalse(Ticket.objects.filter(event=self.event, payment_reference=reference).exists())

    def test_no_rate_means_no_charge(self):
        with patch.object(fx, 'rate', side_effect=fx.CurrencyError('RATE_UNAVAILABLE', 'x')), \
                patch('requests.request', return_value=link()) as sent:
            res = self.buy()
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json()['code'], 'RATE_UNAVAILABLE')
        sent.assert_not_called()


class WalletDoorTests(Base):
    def buy(self, tier):
        UserWallet.objects.filter(user=self.buyer).update(wallet_balance=Decimal('100'))
        return self.client.post('/event/%s/buy-ticket/' % self.event.slug,
                                {'tier_id': tier.id, 'quantity': 1, 'pin': '1234'},
                                content_type='application/json', **self.buyer_auth)

    def test_coins_cannot_pay_a_pound_ticket(self):
        res = self.buy(self.tier)
        self.assertEqual(res.status_code, 409, res.content[:300])
        self.assertEqual(res.json()['code'], 'PAY_IN_EVENT_CURRENCY')
        self.assertEqual(res.json()['data']['currency'], 'GBP')
        self.assertEqual(UserWallet.objects.get(user=self.buyer).wallet_balance, Decimal('100'))
        self.assertFalse(Ticket.objects.filter(event=self.event).exists())

    def test_a_free_ticket_is_still_given(self):
        free = TicketTier.objects.create(event=self.event, name='Guest list', price=0, quantity=5)
        res = self.buy(free)
        self.assertIn(res.status_code, (200, 201), res.content[:300])
        ticket = Ticket.objects.get(event=self.event, tier=free)
        self.assertEqual((ticket.price_currency, ticket.price_local), ('GBP', Decimal('0.00')))


class OrganiserTests(Base):
    def create(self, **extra):
        start = timezone.now() + timedelta(days=10)
        body = {'name': 'Glasgow Night', 'event_type': 'physical', 'description': 'x',
                'start_date': start.isoformat(),
                'end_date': (start + timedelta(hours=5)).isoformat(), 'location': 'Paisley'}
        body.update(extra)
        return self.client.post('/event/create-event/', data=body,
                                content_type='application/json', **self.auth)

    def test_an_event_is_created_in_pounds(self):
        res = self.create(currency='gbp', ticket_types=[
            {'name': 'Early birds', 'price': '10', 'quantity': 50}])
        self.assertEqual(res.status_code, 201, res.content[:400])
        event = Event.objects.get(name='Glasgow Night')
        self.assertEqual(event.currency, 'GBP')
        self.assertEqual(event.ticket_tiers.get().price, Decimal('10.00'))

    def test_a_currency_the_account_cannot_charge_is_refused(self):
        res = self.create(currency='CAD', ticket_types=[{'name': 'A', 'price': '10', 'quantity': 5}])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'CURRENCY_NOT_CHARGEABLE')
        self.assertFalse(Event.objects.filter(name='Glasgow Night').exists())

    def test_a_pound_price_below_the_floor_is_refused(self):
        res = self.create(currency='GBP', ticket_types=[{'name': 'A', 'price': '0.50', 'quantity': 5}])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'PRICE_BELOW_MINIMUM')
        self.assertFalse(Event.objects.filter(name='Glasgow Night').exists())

    def test_naira_still_wants_whole_coins(self):
        res = self.create(ticket_types=[{'name': 'A', 'price': 1500, 'quantity': 5}])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'PRICE_NOT_WHOLE_COINS')

    def edit(self, payload):
        return self.client.put('/event/edit-event/%s/' % self.event.event_id, payload,
                               content_type='application/json', **self.auth)

    def test_changing_the_currency_converts_the_prices(self):
        TicketTier.objects.filter(pk=self.tier.pk).update(early_bird_price=Decimal('8.00'))
        res = self.edit({'currency': 'NGN'})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.tier.refresh_from_db()
        # 10 pounds is 18,000 naira: whole coins already.
        self.assertEqual(self.tier.price, Decimal('18000'))
        # 8 pounds is 14,400 naira, rounded UP to 15,000: a price a wallet can pay.
        self.assertEqual(self.tier.early_bird_price, Decimal('15000'))
        res = self.edit({'currency': 'USD'})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.tier.refresh_from_db()
        self.assertEqual(self.tier.price, Decimal('12.00'))  # 18,000 / 1,500

    def test_a_currency_the_account_cannot_charge_is_refused_on_edit(self):
        res = self.edit({'currency': 'CAD'})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'CURRENCY_NOT_CHARGEABLE')
        self.event.refresh_from_db()
        self.assertEqual(self.event.currency, 'GBP')

    def test_the_tier_editor_follows_the_currency(self):
        url = '/event/%s/tiers/%s/' % (self.event.slug, self.tier.id)
        res = self.client.patch(url, {'price': '12.50'}, content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.tier.refresh_from_db()
        self.assertEqual(self.tier.price, Decimal('12.50'))
        res = self.client.patch(url, {'price': '12.505'}, content_type='application/json', **self.auth)
        self.assertEqual(res.json()['code'], 'PRICE_TOO_PRECISE')
