"""Money that arrives while an event or a tournament is being cancelled
(review of 25 December 2026).

Every selling door reads the event, then opens its transaction. The refunds
of a cancel cover what is there when they run, so whatever was sold just
after was charged and never came back. The race is played here by letting the
door's first look see the event as it was a moment ago.
"""
from decimal import Decimal
from unittest.mock import patch


from vent_auth import paystack
from vent_auth.models import Notification, UserWallet
from vent_event import refunds
from vent_event.models import Event, Ticket, Vendor, VendorOrder, VendorSlotPurchase
from vent_event.tests_cancel_refunds import CancelRefundBase
from vent_event.tests_event_shop import EventShopBase, balance
from vent_event.tests_vendor_slots import SlotBase, auth


def off(event):
    Event.objects.filter(pk=event.pk).update(is_active=False)


class StallTests(EventShopBase):
    def setUp(self):
        super().setUp()
        self.open_shop()
        self.stall = self.shop()
        self.hoodie = self.product(self.stall, price=Decimal('3000'))

    def test_a_stall_sells_nothing_once_the_event_is_off(self):
        off(self.event)
        before = balance(self.buyer)
        res = self.buy(self.stall, self.hoodie)
        self.assertEqual((res.status_code, res.json()['code']), (409, 'EVENT_CANCELLED'))
        self.assertEqual(balance(self.buyer), before)
        self.assertFalse(VendorOrder.objects.exists())

    def test_the_stall_page_says_so(self):
        off(self.event)
        res = self.client.get('/event/%s/vendor/%s/' % (self.event.slug, self.stall.slug))
        self.assertIs(res.json()['data']['vendor']['event_cancelled'], True)

    def test_a_wrong_pin_at_a_stall_is_counted(self):
        for tries in (1, 2):
            self.assertEqual(self.buy(self.stall, self.hoodie, pin='0000').status_code, 400)
            self.assertEqual(UserWallet.objects.get(user=self.buyer).pin_failures, tries)

    def test_what_is_owed_is_counted_apart(self):
        self.assertEqual(self.buy(self.stall, self.hoodie).status_code, 201)
        off(self.event)
        self.assertEqual(refunds.owed(self.event), {'tickets': 0, 'orders': 1, 'pitches': 0})


class TicketTests(CancelRefundBase):
    def test_a_ticket_bought_as_it_is_cancelled_is_refused(self):
        stale = Event.objects.get(pk=self.event.pk)
        off(self.event)
        with patch('vent_event.views_tickets._live_event_or_error', return_value=(stale, None)):
            res = self.client.post('/event/%s/buy-ticket/' % self.event.slug,
                                   {'tier_id': self.ga.id, 'quantity': 1, 'pin': '1234'},
                                   content_type='application/json', **self.buyer_auth)
        self.assertEqual((res.status_code, res.json()['code']), (409, 'EVENT_CANCELLED'))
        self.assertEqual(self.balance(self.buyer), 100)
        self.assertFalse(Ticket.objects.filter(event=self.event).exists())

    def test_a_refund_already_with_the_gateway_is_not_asked_for_again(self):
        ticket = self.guest_card_ticket()
        off(self.event)

        def pressed_twice(*args, **kwargs):
            # The second press arrives while the gateway is still answering.
            again = refunds.refund_ticket(Ticket.objects.get(pk=ticket.pk), 'x')
            self.assertEqual(again['outcome'], 'skipped')
            return {'id': 1}

        with patch.object(paystack, 'refund', side_effect=pressed_twice) as sent:
            self.assertEqual(refunds.refund_event(self.event, 'x')['card'], 1)
        self.assertEqual(sent.call_count, 1)

    def test_a_mark_left_by_a_request_that_died_does_not_hold_the_refund(self):
        ticket = self.guest_card_ticket()
        Ticket.objects.filter(pk=ticket.pk).update(refund_reference='sending:1000')
        ticket.refresh_from_db()
        with patch.object(paystack, 'refund', return_value={'id': 1}):
            self.assertEqual(refunds.refund_ticket(ticket, 'x')['outcome'], 'card')

    def test_editing_an_event_neither_cancels_nor_restores_it(self):
        for state in (True, False):
            Event.objects.filter(pk=self.event.pk).update(is_active=state)
            res = self.client.put('/event/edit-event/%s/' % self.event.slug,
                                  {'desc': 'edited', 'is_active': not state},
                                  content_type='application/json', **self.org_auth)
            self.assertEqual(res.status_code, 200, res.content[:300])
            self.event.refresh_from_db()
            self.assertIs(self.event.is_active, state)

    def test_the_payment_page_coming_back_twice_at_once_issues_once(self):
        from vent_event import live
        paid = {'status': True, 'data': {
            'status': 'success', 'customer': {'email': 'twice@example.test'},
            'metadata': {'event_id': self.event.pk, 'tier_id': self.ga.pk, 'quantity': 1}}}

        def the_other_one_won(event):
            self.guest_card_ticket('PSK_twice')
            return live.hold_live(event)

        with patch('vent_event.views_guest.http_requests.get') as got, \
                patch('vent_event.views_guest.hold_live', side_effect=the_other_one_won):
            got.return_value.json.return_value = paid
            res = self.client.post('/event/guest-verify/', {'reference': 'PSK_twice'},
                                   content_type='application/json')
        self.assertEqual(res.status_code, 201, res.content[:300])
        self.assertIs(res.json()['data']['already_issued'], True)
        self.assertEqual(Ticket.objects.filter(payment_reference='PSK_twice').count(), 1)

    def test_a_card_payment_that_lands_after_the_cancel_goes_back(self):
        off(self.event)
        paid = {'status': True, 'data': {
            'status': 'success', 'customer': {'email': 'late@example.test'},
            'metadata': {'event_id': self.event.pk, 'tier_id': self.ga.pk, 'quantity': 1}}}
        with patch('vent_event.views_guest.http_requests.get') as got, \
                patch.object(paystack, 'refund', return_value={'id': 9}) as sent, \
                patch('vent_event.views_guest._send_them') as mailed:
            got.return_value.json.return_value = paid
            for _ in range(2):              # the browser comes back twice
                res = self.client.post('/event/guest-verify/', {'reference': 'PSK_late'},
                                       content_type='application/json')
                self.assertEqual((res.status_code, res.json()['code']), (409, 'PAID_EVENT_CANCELLED'))
        self.assertEqual(sent.call_count, 1)
        self.assertFalse(mailed.called)
        self.assertEqual(Ticket.objects.get(payment_reference='PSK_late').status, 'refunded')


class PitchTests(SlotBase):
    def cancel(self):
        return self.client.post('/event/%s/cancel/' % self.event.slug, {'reason': 'No hall'},
                                format='json', **auth(self.organiser)).json()['data']['refunds']

    def coins(self, user):
        return UserWallet.objects.get(user=user).wallet_balance

    def test_a_pitch_is_not_sold_at_a_cancelled_event(self):
        off(self.event)
        res = self.buy()
        self.assertEqual((res.status_code, res.json()['code']), (409, 'EVENT_CANCELLED'))
        self.assertEqual(self.coins(self.buyer), 5000)

    def test_a_paid_pitch_comes_back_once_and_the_stall_closes(self):
        self.assertEqual(self.buy().status_code, 201)
        paid = VendorSlotPurchase.objects.get().price_vc
        self.assertGreater(paid, 0)
        out = self.cancel()
        self.assertEqual((out['pitches'], out['pitches_coins'], out['pitches_short']), (1, paid, 0))
        self.assertEqual((self.coins(self.buyer), self.coins(self.organiser)), (5000, 0))
        self.assertEqual(Vendor.objects.get().status, 'closed')
        self.slot.refresh_from_db()
        self.assertEqual(self.slot.sold, 0)
        self.assertEqual(refunds.refund_event(self.event, 'again')['pitches'], 0)
        self.assertEqual(self.coins(self.buyer), 5000)
        self.assertTrue(Notification.objects.filter(user=self.buyer, title__contains='refunded').exists())

    def test_a_stall_the_organiser_had_closed_is_not_refunded(self):
        self.buy()
        Vendor.objects.update(status='closed')
        self.assertEqual(self.cancel()['pitches'], 0)

    def test_an_organiser_who_spent_it_still_owes_it(self):
        self.buy()
        paid = VendorSlotPurchase.objects.get().price_vc
        UserWallet.objects.filter(user=self.organiser).update(wallet_balance=0)
        self.assertEqual(self.cancel()['pitches_short'], paid)
        self.assertEqual(refunds.owed(self.event)['pitches'], 1)
        self.assertEqual(self.coins(self.buyer), 5000 - paid)
        UserWallet.objects.filter(user=self.organiser).update(wallet_balance=paid)
        self.assertEqual(refunds.refund_event(self.event, 'again')['pitches'], 1)
        self.assertEqual(self.coins(self.buyer), 5000)
        self.assertEqual(refunds.still_owed(self.event), 0)
