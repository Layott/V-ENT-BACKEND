"""Tournaments pay organisers a share, and V-ENT takes a tournament fee.

CEO, 13 September 2026, asked whether tournaments should pay organisers a share
of entry fees so the tournament fee on the dashboard means something: "i want
it". Until then an entry fee left the player's wallet and reached nobody, and
prizes were minted out of nothing.

What these hold: a paid entry writes the organiser's take and the platform's
fee on the ledger; the organiser chooses who bears the fee; a refund returns
what the player actually paid; prizes come out of the pool the entries built,
with the organiser's own wallet covering any shortfall first; and the organiser
is paid what is left, once.
"""
from decimal import Decimal

from django.contrib.auth.hashers import make_password
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import AdminSetting, Transaction, UserWallet
from vent_event import ledger
from vent_event.models import EventLedgerEntry

from .models import PrizePayout, TournamentPrizeDistribution, TournamentRegistration
from .services import prizes as prize_service
from .tests import PrizeDistributionTests, client_for, make_tournament, make_user

PIN = '2468'


def a_player(i, coins):
    user = make_user(i, kyc=True)
    UserWallet.objects.filter(user=user).update(
        wallet_balance=coins, pin_hash=make_password(PIN))
    return user


def balance(user):
    return UserWallet.objects.get(user=user).wallet_balance


def join(user, tournament):
    return client_for(user).post('/tournament/join-tournament/', {
        'tournament_id': tournament.tournament_id, 'pin': PIN}, format='json')


class EntryLedgerTests(TestCase):
    """A paid entry is a sale: the organiser is owed it, less the fee."""

    def setUp(self):
        self.org = make_user(900)
        self.t = make_tournament(self.org, entry_fee='Paid', entry_fee_price=10)
        self.player = a_player(901, coins=50)

    def test_an_entry_writes_the_organiser_line_and_the_platform_line(self):
        res = join(self.player, self.t)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(balance(self.player), 40, 'the entry, and nothing on top')
        self.assertEqual(res.data['data']['coins_deducted'], 10)
        self.assertEqual(res.data['data']['fee_vc'], 0)

        lines = {l.kind: l for l in EventLedgerEntry.objects.filter(tournament=self.t)}
        self.assertEqual(set(lines), {'organiser', 'platform'})
        # 5% + 100 naira on a 10,000 naira entry is 600 naira.
        self.assertEqual(lines['platform'].amount_ngn, Decimal('600.00'))
        self.assertEqual(lines['organiser'].amount_ngn, Decimal('9400.00'))
        self.assertEqual(lines['organiser'].user_id, self.org.user_id)
        self.assertEqual(lines['organiser'].registration.user_id, self.player.user_id)
        self.assertEqual((lines['organiser'].fee_pct, lines['organiser'].fee_flat_ngn),
                         (5.0, Decimal('100.00')))
        self.assertIsNone(lines['organiser'].event_id)

    def test_the_rate_is_the_dashboard_rate_at_the_moment_of_entry(self):
        AdminSetting.put('platform_fees', tournament_fee_pct=10, tournament_fee_flat_ngn=0)
        join(self.player, self.t)
        line = EventLedgerEntry.objects.get(tournament=self.t, kind='platform')
        self.assertEqual(line.amount_ngn, Decimal('1000.00'))
        AdminSetting.put('platform_fees', tournament_fee_pct=50)
        line.refresh_from_db()
        self.assertEqual(line.amount_ngn, Decimal('1000.00'), 'a change never rewrites an entry')

    def test_a_free_entry_writes_nothing(self):
        free = make_tournament(self.org)
        res = join(self.player, free)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertFalse(EventLedgerEntry.objects.filter(tournament=free).exists())

    def test_a_cancel_refunds_what_was_paid_and_reverses_the_lines(self):
        join(self.player, self.t)
        # The price goes up after they entered; the refund is what THEY paid.
        self.t.entry_fee_price = 25
        self.t.save(update_fields=['entry_fee_price'])
        res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id,
                                        {'reason': 'rain'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['data']['total_refunded'], 10)
        self.assertEqual(balance(self.player), 50)
        figures = ledger.balances(self.t)
        self.assertEqual(figures['organiser_owed_ngn'], Decimal('0'))
        self.assertEqual(figures['platform_fee_ngn'], Decimal('0'))
        reg = TournamentRegistration.objects.get(tournament=self.t)
        self.assertEqual(reg.status, 'withdrawn')

    def _waiting(self):
        self.t.approve_registrations = True
        self.t.save(update_fields=['approve_registrations'])
        join(self.player, self.t)
        reg = TournamentRegistration.objects.get(tournament=self.t)
        self.assertEqual((reg.status, balance(self.player)), ('pending', 40))
        return reg

    def _decide(self, reg, decision):
        return client_for(self.org).post(
            '/tournament/%s/registrations/' % self.t.tournament_id,
            {'decision': decision, 'registration_ids': [reg.pk]}, format='json')

    def test_a_decline_gives_the_fee_back_once_and_says_so(self):
        from vent_auth.models import Notification
        reg = self._waiting()
        self.assertEqual(self._decide(reg, 'decline').data['data']['refunded_vc'], 10)
        self.assertEqual(balance(self.player), 50)
        self.assertEqual(ledger.balances(self.t)['organiser_owed_ngn'], Decimal('0'))
        self.assertTrue(Notification.objects.filter(
            user=self.player, title__contains='was declined', body__contains='10 VENT COINS').exists())
        self.assertEqual(self._decide(reg, 'decline').data['data']['refunded_vc'], 0)
        self.assertEqual(balance(self.player), 50)
        res = self._decide(reg, 'accept')
        self.assertEqual((res.status_code, res.data['code']), (409, 'ENTRY_REFUNDED'))

    def test_the_page_says_the_fee_on_top_and_when_a_ticket_is_the_only_way_in(self):
        def page():
            return client_for(self.player).get('/tournament/view-tournament/%s/' % self.t.tournament_id).json()['data']
        self.assertEqual((page()['entry_service_fee_vc'], page()['entry_needs_ticket']), (0, False))
        type(self.t).objects.filter(pk=self.t.pk).update(fee_bearer='player', entry_fee_price=100)
        # 5% + 100 naira on 100,000 naira: 5,100, of which five whole coins from a wallet.
        self.assertEqual(page()['entry_service_fee_vc'], 5)
        from datetime import timedelta
        from django.utils import timezone
        from vent_event.models import Event, EventTournamentLink
        start = timezone.now() + timedelta(days=3)
        event = Event.objects.create(name='Door Pass Day', creator=self.org, event_type='physical', desc='x',
                                     entry_fee=0, capacity=10, start_date=start, end_date=start,
                                     reg_start_date=start, reg_end_date=start)
        link = EventTournamentLink.objects.create(event=event, tournament=self.t, linked_by=self.org,
                                                  shared_ticketing=True)
        self.assertEqual((page()['shared_ticketing'], page()['entry_needs_ticket']), (True, False))
        link.entry_mode = EventTournamentLink.ENTRY_TICKET
        link.save(update_fields=['entry_mode'])
        self.assertTrue(page()['entry_needs_ticket'])

    def test_a_cancel_refunds_somebody_still_waiting(self):
        reg = self._waiting()
        client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id, {}, format='json')
        reg.refresh_from_db()
        self.assertEqual((balance(self.player), reg.status), (50, 'withdrawn'))

    def test_everybody_in_is_told_what_came_back_and_why(self):
        from vent_auth.models import Notification
        self._waiting()
        with self.captureOnCommitCallbacks(execute=True):
            res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id,
                                            {'reason': 'The hall flooded.'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        note = Notification.objects.get(user=self.player, title__endswith='was cancelled')
        self.assertIn('Reason: The hall flooded.', note.body)
        self.assertIn('10 VENT COINS are back in your wallet.', note.body)
        self.assertFalse(Notification.objects.filter(user=self.org, title__contains='cancelled').exists())
        # pressed again: refused, nobody paid twice
        res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id, {}, format='json')
        self.assertEqual((res.status_code, res.json()['code']), (409, 'TOURNAMENT_CANCELLED'))
        self.assertEqual(balance(self.player), 50)

    def test_a_cancel_pays_nothing_to_an_entry_that_cost_nothing(self):
        # Covered by an event ticket, a membership or a qualifier: the flag is
        # set and no coin ever left a wallet.
        TournamentRegistration.objects.create(
            tournament=self.t, user=self.player, status='confirmed', entry_fee_paid=True)
        res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id, {}, format='json')
        self.assertEqual(res.data['data']['total_refunded'], 0)
        self.assertEqual(balance(self.player), 50)

    def test_an_entry_older_than_the_ledger_gets_back_what_was_charged(self):
        join(self.player, self.t)
        EventLedgerEntry.objects.filter(tournament=self.t).delete()
        self.t.entry_fee_price = 25
        self.t.save(update_fields=['entry_fee_price'])
        client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id, {}, format='json')
        self.assertEqual(balance(self.player), 50)

    def test_the_quote_is_public_and_matches_the_charge(self):
        from rest_framework.test import APIClient
        res = APIClient().get('/tournament/%s/entry-quote/' % self.t.tournament_id)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.data['data']
        self.assertEqual((data['entry_vc'], data['fee_ngn'], data['total_vc']), (10, 600.0, 10))
        self.assertEqual(data['fee_bearer'], 'organiser')
        self.assertFalse(data['buyer_pays_fee'])


class WhoBearsTheFeeTests(TestCase):

    def setUp(self):
        self.org = make_user(910)
        self.t = make_tournament(self.org, entry_fee='Paid', entry_fee_price=30)
        self.player = a_player(911, coins=50)

    def test_the_organiser_can_put_it_on_the_player(self):
        res = client_for(self.org).put(
            '/tournament/edit-tournament/%s/' % self.t.tournament_id,
            {'fee_bearer': 'player'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.t.refresh_from_db()
        self.assertEqual(self.t.fee_bearer, 'player')
        res = client_for(self.org).put(
            '/tournament/edit-tournament/%s/' % self.t.tournament_id,
            {'fee_bearer': 'somebody'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'VALIDATION_ERROR')

    def test_on_the_player_the_whole_coins_go_on_top_and_the_rest_off_the_organiser(self):
        # 5% of 30,000 + 100 = 1,600 naira: the player pays 1 coin on top, the
        # 600 under a coin comes off the organiser, told before the PIN.
        self.t.fee_bearer = 'player'
        self.t.save(update_fields=['fee_bearer'])
        from rest_framework.test import APIClient
        quote = APIClient().get('/tournament/%s/entry-quote/' % self.t.tournament_id).data['data']
        self.assertTrue(quote['buyer_pays_fee'])
        self.assertEqual((quote['buyer_fee_vc'], quote['total_vc']), (1, 31))

        res = join(self.player, self.t)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.data['data']['coins_deducted'], 31)
        self.assertEqual(res.data['data']['fee_vc'], 1)
        self.assertEqual(balance(self.player), 19)
        lines = {l.kind: l for l in EventLedgerEntry.objects.filter(tournament=self.t)}
        self.assertEqual(lines['platform'].amount_ngn, Decimal('1600.00'))
        self.assertEqual(lines['organiser'].amount_ngn, Decimal('29400.00'))
        self.assertEqual(lines['organiser'].buyer_fee_ngn, Decimal('1000.00'))

    def test_a_refund_returns_the_fee_the_player_bore_too(self):
        self.t.fee_bearer = 'player'
        self.t.save(update_fields=['fee_bearer'])
        join(self.player, self.t)
        self.assertEqual(balance(self.player), 19)
        client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id,
                                  {'reason': 'off'}, format='json')
        self.assertEqual(balance(self.player), 50)

    def test_a_decline_returns_the_service_fee_too(self):
        """CEO, 24 December 2026: a declined player gets everything back,
        "including the service fee"."""
        self.t.fee_bearer = 'player'
        self.t.approve_registrations = True
        self.t.save(update_fields=['fee_bearer', 'approve_registrations'])
        join(self.player, self.t)
        self.assertEqual(balance(self.player), 19)
        reg = TournamentRegistration.objects.get(tournament=self.t)
        res = client_for(self.org).post(
            '/tournament/%s/registrations/' % self.t.tournament_id,
            {'decision': 'decline', 'registration_ids': [reg.pk]}, format='json')
        self.assertEqual(res.data['data']['refunded_vc'], 31)
        self.assertEqual(balance(self.player), 50)
        page = client_for(self.player).get(
            '/tournament/view-tournament/%s/' % self.t.tournament_id).json()['data']
        self.assertEqual((page['place_ended'], page['place_refund_vc']), ('not_accepted', 31))
        # The organiser's own list says they declined it, not that the player left.
        row = client_for(self.org).get(
            '/tournament/%s/registrations/' % self.t.tournament_id).json()['data']['registrations'][0]
        self.assertEqual((row['status'], row['status_said']), ('withdrawn', 'not_accepted'))
        figures = ledger.balances(self.t)
        self.assertEqual((figures['organiser_owed_ngn'], figures['platform_fee_ngn']),
                         (Decimal('0'), Decimal('0')))

    def test_a_free_entry_let_in_after_a_decline_is_no_longer_declined(self):
        self.t.entry_fee, self.t.approve_registrations = 'Free', True
        self.t.save(update_fields=['entry_fee', 'approve_registrations'])
        reg = TournamentRegistration.objects.create(tournament=self.t, user=self.player)
        for decision, said in (('decline', 'not_accepted'), ('accept', 'confirmed')):
            client_for(self.org).post(
                '/tournament/%s/registrations/' % self.t.tournament_id,
                {'decision': decision, 'registration_ids': [reg.pk]}, format='json')
            reg.refresh_from_db()
            self.assertEqual(reg.status_said, said)
        reg.status = 'withdrawn'
        self.assertEqual(reg.status_said, 'withdrawn')

    def test_the_short_balance_counts_the_fee(self):
        self.t.fee_bearer = 'player'
        self.t.save(update_fields=['fee_bearer'])
        UserWallet.objects.filter(user=self.player).update(wallet_balance=30)
        res = join(self.player, self.t)
        self.assertEqual(res.status_code, 422, res.content)
        self.assertEqual(res.data['code'], 'INSUFFICIENT_BALANCE')
        self.assertEqual(balance(self.player), 30)
        self.assertFalse(TournamentRegistration.objects.filter(tournament=self.t).exists())


class PrizesFromThePoolTests(TestCase):
    """A prize comes out of what the entries brought in, then out of the
    organiser's own wallet, and never out of nothing."""

    def _finished(self, *, entry=0, prizes=(1000, 500), organiser_coins=0):
        org, t = PrizeDistributionTests()._completed_tournament_with_prizes()
        TournamentPrizeDistribution.objects.filter(tournament=t).delete()
        for pos, amount in enumerate(prizes, start=1):
            TournamentPrizeDistribution.objects.create(tournament=t, position=pos, prize=amount)
        UserWallet.objects.filter(user=org).update(wallet_balance=organiser_coins)
        if entry:
            # The four entrants paid, on the ledger, as if they had entered
            # through the door with the fee on the organiser.
            t.entry_fee, t.entry_fee_price = 'Paid', entry
            t.save(update_fields=['entry_fee', 'entry_fee_price'])
            for reg in TournamentRegistration.objects.filter(tournament=t):
                ledger.record_entry(reg, ledger.quote_entry(t))
        return org, t

    def test_a_free_tournament_pays_prizes_from_the_organisers_wallet(self):
        org, t = self._finished(organiser_coins=1500)
        plan = prize_service.plan(t)
        self.assertEqual((plan['from_pool_vc'], plan['from_wallet_vc']), (0, 1500))
        self.assertTrue(plan['wallet_can_cover'])
        prize_service.distribute(t, triggered_by=org)
        self.assertEqual(balance(org), 0)
        champ = TournamentRegistration.objects.get(tournament=t, final_position=1)
        self.assertEqual(balance(champ.user), 1000)
        topup = EventLedgerEntry.objects.get(tournament=t, note=ledger.PRIZE_TOPUP_NOTE)
        self.assertEqual(topup.amount_vc, 1500)
        self.assertEqual(EventLedgerEntry.objects.filter(tournament=t, prize__isnull=False).count(), 2)
        # Nothing left owed: the top-up went straight out as prizes.
        self.assertEqual(ledger.balances(t)['organiser_owed_ngn'], Decimal('0'))

    def test_an_organiser_who_cannot_cover_it_is_refused_before_any_coin_moves(self):
        org, t = self._finished(organiser_coins=100)
        plan = prize_service.plan(t)
        self.assertIn('pool_short', plan['problems'])
        with self.assertRaises(prize_service.PrizeError) as caught:
            prize_service.distribute(t, triggered_by=org)
        self.assertEqual(caught.exception.code, 'pool_short')
        self.assertIn('1500', caught.exception.message)
        self.assertEqual(balance(org), 100)
        self.assertEqual(PrizePayout.objects.filter(tournament=t).count(), 0)
        champ = TournamentRegistration.objects.get(tournament=t, final_position=1)
        self.assertEqual(balance(champ.user), 0)
        self.assertFalse(EventLedgerEntry.objects.filter(tournament=t).exists())

    def test_the_console_answers_402_with_the_code(self):
        org, t = self._finished(organiser_coins=100)
        res = client_for(org).post('/tournament/%s/distribute-prizes/' % t.tournament_id,
                                   {'confirm': True}, format='json')
        self.assertEqual(res.status_code, 402, res.content)
        self.assertEqual(res.data['code'], 'POOL_SHORT')

    def test_entries_fund_the_prizes_and_the_organiser_keeps_the_rest(self):
        # Four entries at 500 coins: 2,000,000 naira gross, fee 5% + 100 each
        # = 100,400 naira, pool 1,899,600. Prizes 1,500 coins = 1,500,000.
        org, t = self._finished(entry=500, prizes=(1000, 500), organiser_coins=0)
        plan = prize_service.plan(t)
        self.assertEqual(plan['pool_ngn'], 1899600.0)
        self.assertEqual((plan['from_pool_vc'], plan['from_wallet_vc']), (1500, 0))
        prize_service.distribute(t, triggered_by=org)
        self.assertEqual(balance(org), 0, 'nothing from the wallet')
        self.assertEqual(ledger.balances(t)['organiser_owed_ngn'], Decimal('399600.00'))

    def test_a_pool_that_covers_part_takes_the_rest_from_the_wallet_in_whole_coins(self):
        # Four entries at 100 coins: pool 400,000 - 4 x 5,100 = 379,600 naira.
        # Prizes 1,500,000: 1,120,400 short = 1,121 coins, rounded up.
        org, t = self._finished(entry=100, prizes=(1000, 500), organiser_coins=2000)
        plan = prize_service.plan(t)
        self.assertEqual(plan['from_wallet_vc'], 1121)
        self.assertEqual(plan['from_pool_vc'], 379)
        prize_service.distribute(t, triggered_by=org)
        self.assertEqual(balance(org), 2000 - 1121)
        # 379,600 + 1,121,000 - 1,500,000 = 600 naira left, under a coin.
        self.assertEqual(ledger.balances(t)['organiser_owed_ngn'], Decimal('600.00'))


class OrganiserIsPaidTests(TestCase):

    def setUp(self):
        self.org = make_user(920)
        self.t = make_tournament(self.org, entry_fee='Paid', entry_fee_price=10)
        for i in range(3):
            join(a_player(921 + i, coins=20), self.t)

    def test_earnings_say_what_the_entries_earned(self):
        res = client_for(self.org).get('/tournament/%s/earnings/' % self.t.tournament_id)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.data['data']
        self.assertEqual(data['entries_paid'], 3)
        self.assertEqual(data['entries_ngn'], 30000.0)
        self.assertEqual(data['fee_ngn'], 1800.0)
        self.assertEqual(data['organiser_owed_ngn'], 28200.0)
        self.assertEqual(data['organiser_owed_vc'], 28)
        self.assertEqual(data['organiser_paid_vc'], 0)
        self.assertEqual((data['fee_pct'], data['fee_flat_ngn'], data['fee_bearer']),
                         (5.0, 100.0, 'organiser'))

    def test_earnings_are_not_public(self):
        stranger = client_for(make_user(930))
        res = stranger.get('/tournament/%s/earnings/' % self.t.tournament_id)
        self.assertEqual(res.status_code, 403)

    def test_settle_pays_whole_coins_carries_the_rest_and_never_pays_twice(self):
        res = client_for(self.org).post('/tournament/%s/settle/' % self.t.tournament_id,
                                        {}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['data']['amount_vc'], 28)
        self.assertEqual(balance(self.org), 28)
        self.assertEqual(res.data['data']['organiser_owed_ngn'], 200.0)
        self.assertEqual(res.data['data']['organiser_paid_ngn'], 28000.0)
        tx = Transaction.objects.get(wallet__user=self.org)
        self.assertEqual(tx.amount, 28)
        self.assertIn(self.t.tournament_title, tx.description)

        again = client_for(self.org).post('/tournament/%s/settle/' % self.t.tournament_id,
                                          {}, format='json')
        self.assertEqual(again.data['data']['amount_vc'], 0)
        self.assertEqual(balance(self.org), 28)

        # Another entry brings the carry over a coin.
        join(a_player(925, coins=20), self.t)
        third = client_for(self.org).post('/tournament/%s/settle/' % self.t.tournament_id,
                                          {}, format='json')
        self.assertEqual(third.data['data']['amount_vc'], 9)
        self.assertEqual(balance(self.org), 37)
        self.assertEqual(third.data['data']['organiser_owed_ngn'], 600.0)


class NoShowKeepsTheFeeTests(TestCase):
    """A paid entrant who never checks in keeps no refund.

    CEO decision D-1, "Keep that" (28 September 2026) and again "they shouldnt
    get a refund" (29 September 2026). The close confirmation already said so;
    nothing held it, and a later cancel refunding the no-show too would have
    quietly undone the rule.
    """

    def setUp(self):
        from datetime import timedelta
        self.org = make_user(950)
        self.t = make_tournament(self.org, entry_fee='Paid', entry_fee_price=10)
        # Check-in opens an hour before the start; the start is 30 minutes
        # away, so the window is open now.
        self.t.start_date_and_time = timezone.now() + timedelta(minutes=30)
        self.t.options = {'check_in_minutes': 60, 'forfeit_without_check_in': True}
        self.t.save(update_fields=['start_date_and_time', 'options'])
        self.players = [a_player(951 + i, coins=50) for i in range(3)]
        for p in self.players:
            self.assertEqual(join(p, self.t).status_code, 201)

    def _check_in(self, user):
        return client_for(user).post('/tournament/%s/check-in/' % self.t.tournament_id)

    def test_status_tells_a_paid_entrant_the_fee_is_at_stake(self):
        res = client_for(self.players[0]).get('/tournament/%s/check-in/status/' % self.t.tournament_id)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.data['data']['entry_fee_paid'])
        self.assertTrue(res.data['data']['forfeit_without_check_in'])

    def test_closing_check_in_keeps_the_no_shows_fee(self):
        self._check_in(self.players[0])
        self._check_in(self.players[1])
        res = client_for(self.org).post('/tournament/%s/close-check-in/' % self.t.tournament_id)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.data['data']['forfeited']), 1)

        no_show = TournamentRegistration.objects.get(tournament=self.t, user=self.players[2])
        self.assertEqual(no_show.status, 'disqualified')
        self.assertEqual(balance(self.players[2]), 40, 'the fee stays with the tournament')
        self.assertFalse(Transaction.objects.filter(
            wallet__user=self.players[2], type='refund').exists())
        # The organiser is still owed the no-show's entry.
        self.assertFalse(EventLedgerEntry.objects.filter(
            tournament=self.t, registration=no_show, amount_ngn__lt=0).exists())

    def test_a_later_cancel_refunds_those_who_showed_and_not_the_no_show(self):
        self._check_in(self.players[0])
        self._check_in(self.players[1])
        client_for(self.org).post('/tournament/%s/close-check-in/' % self.t.tournament_id)
        res = client_for(self.org).post('/tournament/%s/cancel/' % self.t.tournament_id,
                                        {'reason': 'venue lost'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['data']['refunded_count'], 2)
        self.assertEqual(balance(self.players[0]), 50)
        self.assertEqual(balance(self.players[1]), 50)
        self.assertEqual(balance(self.players[2]), 40)


class OrganiserRefundsNoShowsTests(NoShowKeepsTheFeeTests):
    """The organiser may choose to refund no-shows (CEO, 29 September 2026).

    Inherits the setUp; every inherited test is re-stated below for the
    refunding case, so the class runs only its own.
    """

    def setUp(self):
        super().setUp()
        opts = dict(self.t.options, refund_no_shows=True)
        self.t.options = opts
        self.t.save(update_fields=['options'])

    # The parent's assertions are the opposite rule; do not inherit them.
    test_closing_check_in_keeps_the_no_shows_fee = None
    test_a_later_cancel_refunds_those_who_showed_and_not_the_no_show = None

    def test_closing_refunds_the_no_show_and_reverses_their_lines(self):
        self._check_in(self.players[0])
        self._check_in(self.players[1])
        res = client_for(self.org).post('/tournament/%s/close-check-in/' % self.t.tournament_id)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['data']['refunded_count'], 1)
        self.assertEqual(res.data['data']['forfeited'][0]['refunded'], 10)

        no_show = TournamentRegistration.objects.get(tournament=self.t, user=self.players[2])
        self.assertEqual(no_show.status, 'disqualified')
        self.assertFalse(no_show.entry_fee_paid)
        self.assertEqual(balance(self.players[2]), 50)
        self.assertEqual(balance(self.players[0]), 40, 'those who showed still paid')
        self.assertTrue(Transaction.objects.filter(
            wallet__user=self.players[2], type='refund').exists())

    def test_the_status_says_refunds_are_on(self):
        res = client_for(self.players[0]).get('/tournament/%s/check-in/status/' % self.t.tournament_id)
        self.assertTrue(res.data['data']['refund_no_shows'])

    def _edit_options(self, **opts):
        return client_for(self.org).put(
            '/tournament/edit-tournament/%d/' % self.t.tournament_id,
            {'options': opts}, format='json')

    def test_refunds_cannot_be_switched_off_once_somebody_paid(self):
        res = self._edit_options(refund_no_shows=False)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertTrue(self.t.options['refund_no_shows'],
                        'paid entrants were promised a refund; it holds')

    def test_refunds_can_be_switched_off_before_anybody_paid(self):
        free_of_entries = make_tournament(self.org, entry_fee='Paid', entry_fee_price=10)
        free_of_entries.options = {'refund_no_shows': True}
        free_of_entries.save(update_fields=['options'])
        res = client_for(self.org).put(
            '/tournament/edit-tournament/%d/' % free_of_entries.tournament_id,
            {'options': {'refund_no_shows': False}}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        free_of_entries.refresh_from_db()
        self.assertFalse(free_of_entries.options['refund_no_shows'])


class KeepFeeCanBecomeRefundTests(NoShowKeepsTheFeeTests):
    test_closing_check_in_keeps_the_no_shows_fee = None
    test_a_later_cancel_refunds_those_who_showed_and_not_the_no_show = None
    test_status_tells_a_paid_entrant_the_fee_is_at_stake = None

    def test_refunds_can_be_switched_on_after_people_paid(self):
        res = client_for(self.org).put(
            '/tournament/edit-tournament/%d/' % self.t.tournament_id,
            {'options': {'refund_no_shows': True}}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertTrue(self.t.options['refund_no_shows'])


class EntryWhileCancellingTests(TestCase):
    def test_an_entry_that_races_a_cancel_is_refused_and_costs_nothing(self):
        """The door read the status, then opened its transaction: an entry in
        between was charged after the refunds had run (25 December 2026)."""
        from unittest.mock import patch
        org = make_user(960)
        t = make_tournament(org, entry_fee='Paid', entry_fee_price=10)
        player = a_player(961, coins=50)

        def cancelled_meanwhile(*args, **kwargs):
            type(t).objects.filter(pk=t.pk).update(status='cancelled')
            return None

        with patch('vent_tournament.next_actions.registration_closed_for',
                   side_effect=cancelled_meanwhile):
            res = join(player, t)
        self.assertEqual((res.status_code, res.json()['code']), (409, 'STATE_CONFLICT'))
        self.assertEqual(balance(player), 50)
        self.assertFalse(t.registrations.exists())
