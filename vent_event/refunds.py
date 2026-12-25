# -*- coding: utf-8 -*-
"""Refunds when an event is cancelled.

CEO, 18 September 2026: "if an event is cancelled then refunds must happen."
Before this, an admin cancel stopped the tickets admitting anybody and
nobody got anything back; the organiser's delete refused a sold event with
"Cancel the event first, which refunds the holders", and no cancel refunded.

One function per ticket, one per event, and every cancel path calls the
second: the admin's cancel, the organiser's cancel, and the retry door for
whatever a card network refused the first time.

What a refund is, per ticket:

- what the buyer PAID is the ticket's own price, plus (once per purchase,
  on the ticket that carries the purchase's ledger line) whatever of the
  service fee they bore;
- the sale's ledger lines are reversed (the organiser's take, the fee, an
  affiliate's share), so a settled organiser carries the debt on their next
  payout and an unsettled one is simply owed less;
- the buyer with a wallet is credited the coins (the person who paid: the
  original buyer of a ticket that was given away, not the friend holding
  it); a guest who paid by card is refunded by Paystack against the
  payment's reference, in naira; a free ticket is cancelled;
- the tier's sold count comes down, the ticket says where the money went.

A Paystack refusal does NOT undo the cancellation: the ticket stays live
with the outcome named, the admin console lists it, and the retry door asks
again. The network call happens outside any database transaction.
"""
import logging
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from vent_auth import paystack
from vent_auth.models import Transaction, UserWallet

from . import ledger, shop
from .models import Ticket, TicketTier, TicketTransfer

logger = logging.getLogger(__name__)

LIVE = ('valid', 'checked_in')

# While a card refund is with the gateway its ticket says so, or two people
# pressing at once would each ask for the money. A mark older than this was
# left by a request that died.
SENDING = 'sending:'
SENDING_FOR = 600


def _claim(ticket):
    """Mark this ticket's card refund as being sent. None when it is settled
    or somebody else is sending it."""
    now = int(timezone.now().timestamp())
    with transaction.atomic():
        row = Ticket.objects.select_for_update().get(pk=ticket.pk)
        held = row.refund_reference or ''
        if row.status not in LIVE or (
                held.startswith(SENDING) and now - int(held[len(SENDING):]) < SENDING_FOR):
            return None
        row.refund_reference = '%s%d' % (SENDING, now)
        row.save(update_fields=['refund_reference'])
        return row.refund_reference


def paid_for(ticket):
    """(coins, naira) the buyer actually paid for this ticket.

    The ticket's own price is what it cost (`price_vc` is the whole coins
    the wallet gave for it, `price_ngn` the naira). The service fee a buyer
    bore was paid once per PURCHASE, so each ticket carries back its share
    of it (CEO, 27 September 2026: a partial refund returns the buyer's share
    of the fee), cut so the shares add up to exactly what was paid.
    """
    fee_coins, fee_naira = ledger.fee_share(ticket)
    return (int(ticket.price_vc or 0) + fee_coins,
            Decimal(ticket.price_ngn or 0) + fee_naira)


def payer_of(ticket):
    """The account that paid: the original buyer, whoever holds it now."""
    first = (TicketTransfer.objects.filter(ticket=ticket)
             .order_by('at', 'id').first())
    if first is not None and first.from_user_id:
        return first.from_user_id
    return ticket.user_id


def refund_ticket(ticket, reason, *, by=None):
    """Refund one live ticket. Returns an outcome dict:

        {'code': ticket.code, 'outcome': 'wallet' | 'card' | 'free' | 'card_failed'
                                          | 'skipped' | 'no_way_back',
         'coins': int, 'ngn': str, 'reference': str, 'error': str}

    `no_way_back` is a paid ticket with neither a wallet to credit nor a card
    payment to reverse (a comp at a price, or a sale from before references
    were kept); it is cancelled and named so a person can settle it.
    """
    out = {'code': ticket.code, 'outcome': 'skipped', 'coins': 0, 'ngn': '0',
           'reference': '', 'error': ''}
    if ticket.status not in LIVE:
        return out

    coins, naira = paid_for(ticket)
    out['coins'] = coins
    out['ngn'] = str(naira)
    now = timezone.now()

    # Nothing was paid: cancel it, nothing to send back.
    if coins <= 0 and naira <= 0:
        with transaction.atomic():
            row = Ticket.objects.select_for_update().get(pk=ticket.pk)
            if row.status not in LIVE:
                return out
            ledger.reverse_sale(row, reason)
            row.status = 'cancelled'
            row.refunded_at = now
            row.save(update_fields=['status', 'refunded_at'])
            TicketTier.objects.filter(pk=row.tier_id, sold__gt=0).update(sold=F('sold') - 1)
        out['outcome'] = 'free'
        return out

    payer_id = payer_of(ticket)
    wallet = UserWallet.objects.filter(user_id=payer_id).first() if payer_id else None

    if wallet is not None:
        with transaction.atomic():
            row = Ticket.objects.select_for_update().get(pk=ticket.pk)
            if row.status not in LIVE:
                return out
            locked = UserWallet.objects.select_for_update().get(pk=wallet.pk)
            ledger.reverse_sale(row, reason)
            if coins > 0:
                locked.wallet_balance += coins
                locked.save(update_fields=['wallet_balance'])
                Transaction.objects.create(
                    wallet=locked, type='refund', amount=coins, status='completed',
                    description=('Refund - %s cancelled: %s'
                                 % (row.event.name, row.code))[:255])
            row.status = 'refunded'
            row.refunded_at = now
            row.refund_reference = 'wallet'
            row.save(update_fields=['status', 'refunded_at', 'refund_reference'])
            TicketTier.objects.filter(pk=row.tier_id, sold__gt=0).update(sold=F('sold') - 1)
        out['outcome'] = 'wallet'
        return out

    if ticket.payment_reference and naira > 0:
        # The network call first and outside any transaction: a slow gateway
        # must not hold a lock, and a refusal must leave the ticket live and
        # named rather than half-refunded.
        # Back through the gateway that took it: an FLW- reference was taken by
        # Flutterwave and can only be refunded there.
        from vent_auth import flutterwave
        gateway = flutterwave if flutterwave.owns(ticket.payment_reference) else paystack
        claim = _claim(ticket)
        if claim is None:
            return out
        try:
            data = gateway.refund(ticket.payment_reference, naira)
        except (gateway.Unreachable, gateway.Refused) as exc:
            Ticket.objects.filter(pk=ticket.pk, refund_reference=claim).update(refund_reference='')
            out['outcome'] = 'card_failed'
            # The gateway's words are logged below; the console shows ours.
            out['error'] = 'The card gateway did not accept the refund. It can be tried again.'
            logger.warning('refund of %s refused by the gateway: %s', ticket.code, exc)
            return out
        reference = str(data.get('id') or data.get('reference') or ticket.payment_reference)[:64]
        with transaction.atomic():
            row = Ticket.objects.select_for_update().get(pk=ticket.pk)
            if row.status not in LIVE:
                return out
            ledger.reverse_sale(row, reason)
            row.status = 'refunded'
            row.refunded_at = now
            row.refund_reference = reference
            row.save(update_fields=['status', 'refunded_at', 'refund_reference'])
            TicketTier.objects.filter(pk=row.tier_id, sold__gt=0).update(sold=F('sold') - 1)
        out['outcome'] = 'card'
        out['reference'] = reference
        return out

    # Paid, and no way to send it back by itself. Cancelled and named.
    with transaction.atomic():
        row = Ticket.objects.select_for_update().get(pk=ticket.pk)
        if row.status not in LIVE:
            return out
        ledger.reverse_sale(row, reason)
        row.status = 'cancelled'
        row.refunded_at = now
        row.refund_reference = 'no way back'
        row.save(update_fields=['status', 'refunded_at', 'refund_reference'])
        TicketTier.objects.filter(pk=row.tier_id, sold__gt=0).update(sold=F('sold') - 1)
    out['outcome'] = 'no_way_back'
    return out


def refund_event(event, reason, *, by=None):
    """Refund every live ticket on an event (its game fees come with it) and
    every stall order nobody can collect any more. Returns a summary:

        {'refunded': n, 'wallet': n, 'card': n, 'free': n, 'card_failed': n,
         'no_way_back': n, 'coins': total, 'ngn': str(total),
         'failed': [{'code', 'error'}, ...], 'outcomes': [...],
         'orders': n, 'orders_coins': total,
         'orders_short': [order code, ...],
         'pitches': n, 'pitches_coins': total, 'pitches_short': coins}

    Safe to run again: a ticket already refunded is skipped, so the retry
    door after a gateway refusal asks only about what is still live.
    """
    summary = {'refunded': 0, 'wallet': 0, 'card': 0, 'free': 0, 'card_failed': 0,
               'no_way_back': 0, 'skipped': 0, 'coins': 0, 'ngn': Decimal(0),
               'failed': [], 'outcomes': []}
    live = (Ticket.objects.filter(event=event, status__in=LIVE)
            .select_related('tier', 'user', 'event').order_by('id'))
    for ticket in live:
        out = refund_ticket(ticket, reason, by=by)
        summary['outcomes'].append(out)
        summary[out['outcome']] = summary.get(out['outcome'], 0) + 1
        if out['outcome'] in ('wallet', 'card'):
            summary['refunded'] += 1
            summary['coins'] += out['coins']
            summary['ngn'] += Decimal(out['ngn'])
        elif out['outcome'] == 'card_failed':
            summary['failed'].append({'code': out['code'], 'error': out['error']})
    summary['ngn'] = str(summary['ngn'])
    # Orders to collect at a stall. Until 25 December 2026 they stayed paid.
    # (A game's fee comes back with its ticket: game_entries, on the refund.)
    orders = shop.refund_event_orders(event)
    summary['orders'], summary['orders_coins'] = orders['orders'], orders['coins']
    summary['orders_short'] = orders['short']
    # After the orders: a stall is closed when its pitch is paid back.
    summary.update(shop.refund_event_pitches(event))
    return summary


def owed(event):
    """What the retry door has left on a cancelled event. Counted apart: a
    ticket waits on the card network, an order on the stall's wallet and a
    pitch on the organiser's."""
    return {'tickets': tickets_owed(event), 'orders': shop.orders_owed(event).count(),
            'pitches': shop.pitches_owed(event).count()}


def still_owed(event):
    return sum(owed(event).values())


def tickets_owed(event):
    return (Ticket.objects.filter(event=event, status__in=LIVE)
            .filter(price_vc__gt=0) | Ticket.objects.filter(event=event, status__in=LIVE, price_ngn__gt=0)).distinct().count()
