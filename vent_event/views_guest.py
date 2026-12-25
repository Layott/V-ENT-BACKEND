"""Buying a ticket without an account.

CEO: "Hope people can get tickets without having to create accounts on the
website, but they'll need to submit emails and Maybe full name and number. Or
better still, the organizer decides what fields he wants to be collected."

Somebody buying a ticket to a one-off event should not have to make an account
to do it. A platform that insists loses the sale rather than gaining a member,
and the member it would have gained never comes back anyway.

Three paths, and the difference between them is only how the money moves:

  free      the ticket is issued immediately
  paid      Paystack, because a guest has no wallet to deduct from
  verify    Paystack calls back, or the browser returns, and the ticket issues

The signed-in wallet path in `views_tickets.buy_ticket` is untouched. A member
with coins should keep spending them, and running both through one endpoint
would mean one function holding two payment models and a branch on every line.
"""
import os
import secrets

import requests as http_requests
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import availability, checkout
from .live import hold_live
from .models import AbandonedCheckout, Event, Ticket, TicketTier
from vent_auth.errors import gateway_down, gateway_refused
from vent_auth import inputs

PAYSTACK_BASE = 'https://api.paystack.co'
MAX_PER_PURCHASE = 10


def _ok(data, message='OK', http_status=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message},
                    status=http_status)


def _err(message, code, http_status=status.HTTP_400_BAD_REQUEST, field=None,
         data=None):
    body = {'status': 'error', 'data': data or {}, 'message': message,
            'code': code}
    if field is not None:
        body['field'] = field
    return Response(body, status=http_status)


def _event(event_id):
    # The same door as the signed-in checkout: a cancelled event is refused
    # by name there, and here it reads as missing. The caller answers the
    # NOT_FOUND; `_cancelled` below is asked first.
    from .views import _event_by_ref
    return _event_by_ref(event_id, is_active=True)


def _cancelled(event_id):
    """The refusal for a cancelled event, or None when it is live or gone."""
    from .views import _event_by_ref
    event = _event_by_ref(event_id)
    if event is not None and not event.is_active:
        return _err('This event was cancelled.', 'EVENT_CANCELLED',
                    status.HTTP_409_CONFLICT)
    return None


def _referral_from(request, event):
    """The influencer link this order came through, if the page sent one.

    The page holds it because the buyer arrived through `?ref=CODE` and may
    have taken several minutes and several screens to reach checkout. An
    unknown or switched-off code resolves to None and the sale simply is not
    credited; it is never a reason to refuse somebody's money.
    """
    from . import referrals as _refs
    return _refs.resolve(event, request.data.get('ref'))


def _refs_resolve(event, code):
    from . import referrals as _refs
    return _refs.resolve(event, code)


def _paystack_headers():
    # One helper decides which key, so a test key in .env is visible to both
    # callers rather than to neither. See vent_auth/paystack.py for why the
    # test key is barred whenever DEBUG is off.
    from vent_auth import paystack
    return paystack.headers()


@api_view(['GET'])
@permission_classes([AllowAny])
def checkout_fields(request, event_id):
    """GET /event/<id>/checkout-fields/ - what this organiser asks for.

    Public, because the buy form needs it before anybody has done anything.
    """
    event = _event(event_id)
    if event is None:
        return _cancelled(event_id) or _err('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    return _ok({
        'fields': [
            {
                'id': f.id,
                'label': f.label,
                'kind': f.kind,
                'help_text': f.help_text,
                'required': f.required,
                'options': f.options,
                'per_ticket': f.per_ticket,
            }
            for f in event.checkout_fields.all()
        ],
        # Said explicitly rather than left for the form to assume. Email is
        # always collected and cannot be switched off.
        'email_required': True,
        'guest_checkout': True,
        # So the guest form can cap its own quantity box instead of letting
        # somebody pick four and be refused after filling everything in.
        'max_tickets_per_email': event.max_tickets_per_email,
    }, 'Checkout fields')


def _validate_order(event, request):
    """Everything about the order that is true before any money moves."""
    tier = event.ticket_tiers.filter(pk=request.data.get('tier_id')).first()
    if tier is None:
        return None, None, None, None, _err(
            'Pick a ticket type.', 'VALIDATION_ERROR', field='tier_id')

    # A guest is held to the same lock as anybody else. Two gates that check a
    # code differently is how one of them ends up letting people through.
    if tier.is_hidden:
        given = str(request.data.get('code') or '').strip()
        if not tier.opened_by(given):
            return None, None, None, None, _err(
                'That ticket type needs an access code.', 'CODE_REQUIRED',
                status.HTTP_403_FORBIDDEN)

    try:
        quantity = inputs.read_int(request.data, 'quantity', default=1)
    except (TypeError, ValueError):
        return None, None, None, None, _err(
            'How many has to be a number.', 'VALIDATION_ERROR', field='quantity')
    if quantity < 1 or quantity > MAX_PER_PURCHASE:
        return None, None, None, None, _err(
            'Between 1 and %s tickets.' % MAX_PER_PURCHASE, 'VALIDATION_ERROR',
            field='quantity')

    try:
        email = checkout.clean_email(request.data.get('email'))
    except checkout.CheckoutError as exc:
        return None, None, None, None, _err(str(exc), 'VALIDATION_ERROR',
                                            field='email')

    # One answer set per ticket, plus one for the order. A jersey size is per
    # person; a company name on the receipt is not, and asking it six times is
    # how somebody abandons a basket.
    attendees = request.data.get('attendees') or []
    if not isinstance(attendees, list):
        attendees = []
    while len(attendees) < quantity:
        attendees.append({})

    try:
        order_answers = checkout.collect(event, request.data.get('answers'))
        per_person = [
            checkout.collect(event, (attendees[i] or {}).get('answers'),
                             per_ticket_index=i)
            for i in range(quantity)
        ]
    except checkout.CheckoutError as exc:
        return None, None, None, None, _err(
            str(exc), getattr(exc, 'code', None) or 'FIELD_REQUIRED',
            field=getattr(exc, 'field', None),
            data={'label': getattr(exc, 'label', None) or ''})

    return tier, quantity, email, (order_answers, per_person, attendees), None


def _email_limit_or_error(event, email, quantity, tier=None):
    """Whether this address may hold this many, under every rule that applies.

    Checked against what the address ALREADY holds rather than against this
    request, because the case the organiser is guarding against is somebody
    refreshing the page and typing the same address again.

    Three rules can refuse it: the ticket type's own, the day's, and the
    event-wide one. The refusal names which, because "you already have a VIP"
    and "you already have two tickets for Saturday" send somebody to different
    next steps, and "you have reached a limit" sends them to neither.
    """
    ok, refusal = checkout.room_for_email(event, email, quantity, tier=tier)
    if ok:
        return None

    # A code per scope rather than one code and three sentences. A sentence
    # built here cannot be translated; a code with the numbers beside it can.
    #
    # Six codes, not three, because "you already hold two of these" and "nobody
    # may take three of these" are different sentences and a translation cannot
    # be both. The second happens when somebody asks for more in one go than
    # the rule allows, so they hold none and are still refused - and a
    # translation reading "you already have 0" would be nonsense.
    scope = refusal['scope']
    already, limit, name = refusal['already'], refusal['limit'], refusal['name']
    held = bool(already)
    codes = {
        ('tier', True): 'EMAIL_LIMIT_TIER',
        ('tier', False): 'EMAIL_LIMIT_TIER_MAX',
        ('day', True): 'EMAIL_LIMIT_DAY',
        ('day', False): 'EMAIL_LIMIT_DAY_MAX',
        ('event', True): 'EMAIL_LIMIT_REACHED',
        ('event', False): 'EMAIL_LIMIT',
    }

    # No noun after a number, so the sentence is finished whatever the
    # number is ("ticket(s)" was a sentence nobody finished writing).
    if scope == 'tier':
        message = (
            'That email address already holds %s of %s; the organiser\'s limit '
            'is %s per address.' % (already, name, limit) if held else
            'The organiser\'s limit for %s is %s per email address.'
            % (name, limit))
    elif scope == 'day':
        message = (
            'That email address already holds %s for %s; the organiser\'s limit '
            'that day is %s.' % (already, name, limit) if held else
            'The organiser\'s limit on %s is %s per email address.'
            % (name, limit))
    else:
        message = (
            'That email address already holds %s for this event; the '
            'organiser\'s limit is %s.' % (already, limit) if held else
            'The organiser\'s limit is %s per email address.' % limit)

    return _err(message, codes[(scope, held)], status.HTTP_409_CONFLICT,
                field='email',
                data={'scope': scope, 'already': already, 'limit': limit,
                      'name': name})


def _room_or_error(event, tier, quantity):
    remaining = availability.tier_available(tier)
    if remaining <= 0:
        return _err('%s is sold out.' % tier.name, 'SOLD_OUT',
                    status.HTTP_409_CONFLICT, data={'name': tier.name})
    if quantity > remaining:
        return _err('Only %s left of %s.' % (remaining, tier.name),
                    'INSUFFICIENT_STOCK', status.HTTP_409_CONFLICT,
                    data={'remaining': remaining, 'name': tier.name})

    # On the day this type admits, not across the whole engagement. A venue
    # that holds 400 holds 400 on each day of a two-day event. Guest checkout
    # and the signed-in one have to ask the identical question or a buyer is
    # refused by one and served by the other.
    room = availability.event_room(event, getattr(tier, 'day', None))
    if room is not None and room <= 0:
        return _err('This event is sold out.', 'EVENT_FULL',
                    status.HTTP_409_CONFLICT)
    if room is not None and quantity > room:
        return _err('Only %s left for this event.' % room,
                    'EVENT_FULL', status.HTTP_409_CONFLICT)
    # The seats live waitlist offers are holding for other people. A guest
    # holds no offer, so every one of them counts.
    sellable = availability.available(tier)
    if quantity > sellable:
        return _err('This event is sold out.' if sellable <= 0
                    else 'Only %s left for this event.' % sellable,
                    'EVENT_FULL', status.HTTP_409_CONFLICT)
    return None


def _buyer(request):
    """The signed-in person, if there is one.

    The guest checkout is called by signed-out visitors and by signed-in ones -
    it is the only checkout an event with a card price has. It set `user=None`
    unconditionally, so a member who bought through it ended up with a ticket
    attached to nobody, and "My tickets" told them they had none. That is the
    exact report from the CEO on 31 August.
    """
    try:
        from vent_auth.views_community import _optional_user
        return _optional_user(request)
    except Exception:
        return None


def _issue(event, tier, quantity, email, answers, unit_ngn, unit_vc, reference='',
           referral=None, buyer=None, promo=None, priced=None):
    """Turn a paid-for or free order into tickets.

    `priced` is the quote the order was charged at. Passed by every caller,
    because an event priced in pounds is converted at a rate, and the rate
    when the tickets are issued is not the rate the card was charged at."""
    from . import ledger as _ledger
    if priced is None:
        priced = _ledger.quote(tier, quantity, event, channel='naira', promo=promo)
    from .views_tickets import _new_code

    order_answers, per_person, attendees = answers
    tickets = []
    with transaction.atomic():
        for index in range(quantity):
            who = attendees[index] or {}
            mine = {**order_answers, **per_person[index]}
            tickets.append(Ticket.objects.create(
                event=event, tier=tier, user=buyer,
                code=_new_code(),
                price_vc=unit_vc, price_ngn=unit_ngn, promo=promo,
                price_currency=priced['currency'], price_local=priced['unit_local'],
                attendee_name=str(who.get('name') or '').strip()[:120],
                attendee_email=str(who.get('email') or email).strip()[:254],
                attendee_phone=(str(who.get('phone') or '').strip()[:40]
                                or checkout.phone_from(event, mine)),
                answers=mine,
                payment_reference=reference,
            ))
        TicketTier.objects.filter(pk=tier.pk).update(sold=tier.sold + quantity)
        # Inside the same transaction as the issue, so an influencer link is
        # credited if and only if the tickets it is being credited for exist.
        from . import referrals as _refs
        if referral is None and promo is not None and promo.referral_id:
            referral = _refs.resolve(event, promo.referral.code)
        _refs.attribute(tickets, referral)
        from . import promos as _promos
        _promos.redeem(promo, quantity)

        # Who is owed what. Written HERE rather than in each caller: a guest
        # buys a free ticket down one path and a paid one down another, and a
        # ledger built on one of them is the same feature built for half the
        # product. Both surfaces, one job. Priced WITH the promo, because the
        # organiser is owed what was paid, not the list price.
        _ledger.record_sale(event, tickets, priced, referral=referral)
    return tickets


def _ticket_row(ticket):
    return {
        'code': ticket.code,
        'attendee_name': ticket.attendee_name,
        'attendee_email': ticket.attendee_email,
        'tier': ticket.tier.name,
        'status': ticket.status,
        # Where the holder goes next (their games, the event): the address,
        # never the number (slug rule).
        'event_slug': ticket.event.slug,
    }


@api_view(['POST'])
@permission_classes([AllowAny])
def guest_buy(request, event_id):
    """POST /event/<id>/guest-buy/ - buy without an account.

    A free ticket is issued here and now. A paid one goes to Paystack, because a
    guest has no wallet to deduct from, and the ticket is issued when the
    payment is confirmed rather than when it is started.
    """
    event = _event(event_id)
    if event is None:
        return _cancelled(event_id) or _err('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    now = timezone.now()
    if event.end_date and now > event.end_date:
        return _err('This event has ended.', 'STATE_CONFLICT',
                    status.HTTP_409_CONFLICT)
    started = bool(event.start_date and now >= event.start_date)
    if not started and event.reg_end_date and now > event.reg_end_date:
        return _err('Ticket sales have closed for this event.',
                    'STATE_CONFLICT', status.HTTP_409_CONFLICT)

    tier, quantity, email, answers, err = _validate_order(event, request)
    if err:
        return err
    # The party games ticked in checkout (inbox 434, G2), carried to wherever
    # the tickets are issued: here for a free one, through the gateway for a
    # paid one. Read before the gateway so a bad list costs nothing.
    from . import game_entries as _games
    game_picks = _games.read_picks(request.data)

    err = _room_or_error(event, tier, quantity)
    if err:
        return err

    # Before the gateway, so nobody is sent to pay for a ticket that will be
    # refused on the way back.
    err = _email_limit_or_error(event, email, quantity, tier=tier)
    if err:
        return err

    # A promo code the guest typed. Refused with its reason: they typed it
    # on purpose, and a full-price charge in silence is the wrong answer.
    from . import promos as _promos
    promo = None
    promo_code = str(request.data.get('promo') or '').strip()
    if promo_code:
        promo, promo_error = _promos.resolve(event, promo_code, tier, quantity)
        if promo is None:
            return _err('That promo code cannot be used on this purchase.',
                        promo_error, field='promo')

    from . import ledger as _ledger
    # A naira checkout: with the fee on the buyer it is IN the amount the
    # card is charged, exact, not reconciled afterwards. A guest has no wallet
    # to take it from later, and a fee collected from nowhere is a fee nobody
    # paid. The quote knows the channel and puts the fee where it can go.
    from vent_auth import flutterwave_currency as _fx
    try:
        priced = _ledger.quote(tier, quantity, event, channel='naira', promo=promo)
    except _fx.CurrencyError as exc:
        return _err(exc.message, exc.code, status.HTTP_503_SERVICE_UNAVAILABLE)
    unit_ngn = priced['unit_ngn']
    unit_vc = priced['unit_vc']
    fee_ngn = priced['buyer_fee_ngn']
    total_ngn = float(priced['total_ngn'])

    # ------------------------------------------------------------------ free
    if total_ngn <= 0:
        with transaction.atomic():
            # Checked again inside the transaction that writes. The check above
            # catches somebody retyping their address; this catches two
            # requests arriving at once, which is what a double-tapped button
            # on a slow connection actually looks like.
            # The room, re-read under the lock. A free ticket is the one
            # kind two people can take in the same second with no gateway in
            # between, and the check above was made before the lock. Locking
            # the event first and the type second, as buy_ticket does.
            from .models import TicketTier as _Tier
            if not hold_live(event):
                return _err('This event was cancelled.', 'EVENT_CANCELLED',
                            status.HTTP_409_CONFLICT)
            tier = _Tier.objects.select_for_update().get(pk=tier.pk)
            err = _room_or_error(event, tier, quantity)
            if err:
                return err
            err = _email_limit_or_error(event, email, quantity, tier=tier)
            if err:
                return err
            tickets = _issue(event, tier, quantity, email, answers, unit_ngn, unit_vc,
                             buyer=_buyer(request),
                             referral=_referral_from(request, event),
                             promo=promo, priced=priced)
        _send_them(tickets)
        _games.join_picks(tickets[0] if tickets else None, game_picks)
        return _ok({
            'tickets': [_ticket_row(t) for t in tickets],
            'paid': False,
            'email': email,
            'games': _games_of(tickets),
        }, 'Your ticket is on its way to %s.' % email,
            status.HTTP_201_CREATED)

    # ------------------------------------------------------------------ paid
    from vent_auth.pay import choose_provider
    from . import money as _money
    if (_money.is_foreign(event)
            or choose_provider(request.data.get('provider')) == 'flutterwave'):
        return _start_flutterwave(request, event, tier, quantity, email, answers,
                                  promo, total_ngn, fee_ngn, priced, game_picks)

    from vent_auth import paystack
    if not paystack.configured():
        return _err('Card payment is not set up for this platform yet, so only '
                    'free tickets can be bought without an account.',
                    'PAYMENT_UNAVAILABLE', status.HTTP_503_SERVICE_UNAVAILABLE)

    reference = 'vt-%s' % secrets.token_hex(10)
    # Everything needed to issue the tickets, held against the reference. Kept
    # in metadata rather than in a pending row because a payment nobody
    # completes should leave nothing behind to clean up.
    payload = {
        'email': email,
        'amount': int(total_ngn * 100),          # Paystack works in kobo
        'reference': reference,
        'callback_url': request.data.get('callback_url') or '',
        'metadata': {
            'event_id': event.event_id,
            'tier_id': tier.id,
            'quantity': quantity,
            'answers': answers[0],
            'attendees': answers[2],
            # The influencer link, carried through the card payment. Paystack
            # hands the metadata back at verification, which is a different
            # request minutes later on a different device as often as not, and
            # the link is the whole reason that sale exists.
            'ref': (_referral_from(request, event).code
                    if _referral_from(request, event) else ''),
            # The promo code, for the same reason: the card was charged the
            # discounted price, so the tickets are issued at it.
            'promo': promo.code if promo is not None else '',
            # The games ticked in checkout, joined when the tickets are issued.
            'games': game_picks,
        },
    }

    # One initialize for every door. This copy called raise_for_status and
    # threw Paystack's reason away, so an address it would not take read as
    # "the gateway could not be reached" (18 September 2026).
    try:
        body = {'data': paystack.initialize(payload)}
    except paystack.Unreachable:
        return _err('The payment gateway did not answer. Nothing was charged.',
                    'GATEWAY_ERROR', status.HTTP_502_BAD_GATEWAY)
    except paystack.Refused as exc:
        if exc.about_the_email:
            return _err('That does not look like an email address the card '
                        'gateway will accept.', 'EMAIL_INVALID',
                        status.HTTP_400_BAD_REQUEST, field='email')
        return gateway_refused(exc)

    # Somebody reached the payment page. The ORDER still lives only in the
    # Paystack metadata, for the reason written above - but the FACT that they
    # tried is the one thing an organiser can act on, and the metadata takes it
    # to the grave. Smallest row that answers "who nearly bought", swept after
    # thirty days whether or not it converts.
    try:
        AbandonedCheckout.objects.create(
            event=event, tier=tier, email=email, quantity=quantity,
            reference=reference, total_ngn=total_ngn)
    except Exception:
        # A checkout must not fail because the bookkeeping did. The buyer is
        # already being sent to a gateway that has accepted the payment.
        pass

    return _ok({
        'authorization_url': body['data']['authorization_url'],
        'reference': reference,
        'paid': True,
        'fee_ngn': fee_ngn,
        'fee_bearer': priced['fee_bearer'],
        'total_ngn': total_ngn,
        # So the page can say it. A checkout running on test keys that looks
        # exactly like one taking real money is how somebody demonstrates a
        # sale to a client and neither of them notices no money moved.
        'test_mode': paystack.is_test(),
        'amount_ngn': float(total_ngn),
        'email': email,
    }, 'Continue to payment.')


#: Text fields of a quote; every other string in a frozen quote is a number.
_QUOTE_TEXT = {'currency', 'fee_bearer', 'channel', 'promo_code'}


def _freeze(priced):
    """A quote as JSON, kept with the order. Decimals as text so nothing is
    rounded through a float on the way."""
    from decimal import Decimal
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in priced.items()}


def _thaw(frozen):
    """The quote back from `_freeze`."""
    from decimal import Decimal, InvalidOperation
    out = {}
    for key, value in (frozen or {}).items():
        if isinstance(value, str) and key not in _QUOTE_TEXT:
            try:
                value = Decimal(value)
            except InvalidOperation:
                pass
        out[key] = value
    return out


def _start_flutterwave(request, event, tier, quantity, email, answers, promo, total_ngn,
                       fee_ngn, priced, game_picks=()):
    """A guest paying through Flutterwave. The order is kept against the
    reference (AbandonedCheckout.order) because Flutterwave does not carry it
    back; the tickets are issued by `fulfil_flutterwave` when the money is
    confirmed, by the browser returning or by the webhook, whichever is first."""
    from vent_auth import flutterwave, flutterwave_currency
    if not flutterwave.configured():
        return _err('Flutterwave is not set up on this platform yet.',
                    'PROVIDER_UNAVAILABLE', status.HTTP_503_SERVICE_UNAVAILABLE)
    reference = flutterwave.new_reference('TKT')
    referral = _referral_from(request, event)
    buyer = _buyer(request)
    order = {
        'event_id': event.event_id, 'tier_id': tier.id, 'quantity': quantity,
        'email': email, 'answers': answers[0], 'attendees': answers[2],
        'ref': referral.code if referral else '',
        'promo': promo.code if promo is not None else '',
        'buyer_id': buyer.user_id if buyer else None,
        'games': list(game_picks),
        # The quote the card is charged at. The tickets are issued at it,
        # whatever the tier costs by the time the money is confirmed: the
        # walk of 7 December charged GBP 10, the organiser changed the price
        # to GBP 12.50, and the re-quoted ticket said GBP 12.50.
        'priced': _freeze(priced),
    }
    # An event priced in pounds is charged its own price in pounds, pinned,
    # rather than a naira figure converted back (which lands a penny off).
    # A naira event lets the payer choose, as before (inbox 361).
    from . import money as _money
    amount_ngn = float(total_ngn)
    if _money.is_foreign(event):
        amount_ngn = priced['total_ngn']
        paying = {'currency': priced['currency'],
                  'quote_token': flutterwave_currency.pinned(
                      priced['currency'], priced['total_local'], priced['rate'],
                      amount_ngn)}
    else:
        paying = flutterwave_currency.choice(request)
    try:
        started = flutterwave.start(
            reference=reference, amount_ngn=amount_ngn, email=email,
            callback_url=request.data.get('callback_url') or '',
            title=event.name[:60], description='%s x %s' % (quantity, tier.name),
            meta={'event_id': event.event_id, 'tier_id': tier.id},
            **paying)
    except flutterwave_currency.CurrencyError as exc:
        return _err(exc.message, exc.code, status.HTTP_400_BAD_REQUEST)
    except flutterwave.Unreachable:
        return _err('The payment gateway did not answer. Nothing was charged.',
                    'GATEWAY_ERROR', status.HTTP_502_BAD_GATEWAY)
    except flutterwave.Refused as exc:
        return gateway_refused(exc)
    AbandonedCheckout.objects.create(
        event=event, tier=tier, email=email, quantity=quantity,
        reference=reference, total_ngn=total_ngn, order=order)
    return _ok({
        'authorization_url': started['authorization_url'], 'reference': reference,
        'paid': True, 'fee_ngn': fee_ngn, 'fee_bearer': priced['fee_bearer'],
        'total_ngn': total_ngn, 'test_mode': flutterwave.is_test(),
        'amount_ngn': float(total_ngn), 'email': email, 'provider': 'flutterwave',
        # What the card is charged, in the currency it is charged in.
        'currency': started.get('currency') or 'NGN',
        'amount': started.get('amount') or str(total_ngn),
    }, 'Continue to payment.')


def _stored_picks(raw):
    """Game ids kept with an order at the gateway. Read again on the way back,
    because a gateway's metadata is not something this code wrote last."""
    from . import game_entries as _games
    try:
        return _games.read_picks({'games': raw if isinstance(raw, list) else []})
    except ValueError:
        return []


def _games_of(tickets):
    """What the buyer's ticket (the first) is down for, for the page to say."""
    from . import game_entries as _games
    return _games.ticket_games(tickets[0] if tickets else None)


def fulfil_flutterwave(reference, request=None):
    """Confirm a Flutterwave ticket payment and issue the tickets, once.

    Returns (code, tickets): code is 'issued', 'already', 'cancelled',
    'not_paid', 'not_found' or 'unreachable'. The pending checkout row is locked, so the
    browser returning and the webhook arriving together issue one set.
    """
    from django.db import transaction as _tx
    from vent_auth import flutterwave
    from vent_auth.models import Users as _Users
    from . import ledger as _ledger
    from . import promos as _promos

    with _tx.atomic():
        pending = AbandonedCheckout.objects.select_for_update().filter(reference=reference).first()
        existing = list(Ticket.objects.filter(payment_reference=reference))
        if existing:
            return ('already' if existing[0].event.is_active else 'cancelled'), existing
        if pending is None or not pending.order:
            return 'not_found', []
        try:
            found = flutterwave.verify(reference, expected_ngn=float(pending.total_ngn))
        except flutterwave.Unreachable:
            return 'unreachable', []
        if not found['ok']:
            return 'not_paid', []
        order = pending.order
        event = Event.objects.filter(pk=order.get('event_id')).first()
        tier = TicketTier.objects.filter(pk=order.get('tier_id'), event=event).first() if event else None
        if event is None or tier is None:
            return 'not_found', []
        live = hold_live(event)
        quantity = int(order.get('quantity') or 1)
        attendees = order.get('attendees') or [{} for _ in range(quantity)]
        while len(attendees) < quantity:
            attendees.append({})
        per_person = []
        for index in range(quantity):
            try:
                per_person.append(checkout.collect(
                    event, (attendees[index] or {}).get('answers'), per_ticket_index=index))
            except checkout.CheckoutError:
                per_person.append({})
        promo = _promos.honour(event, order.get('promo'), tier)
        # The rate the card was charged at, for an event priced in another
        # currency: the naira the ledger records is what that charge was worth.
        from vent_auth.models import ForeignCharge
        charge = ForeignCharge.objects.filter(reference=reference).first()
        if order.get('priced'):
            priced = _thaw(order['priced'])
        else:
            # An order started before the quote was kept with it.
            priced = _ledger.quote(tier, quantity, event, channel='naira', promo=promo,
                                   rate=charge.rate if charge is not None else None)
        buyer = _buyer(request) if request is not None else None
        if buyer is None and order.get('buyer_id'):
            buyer = _Users.objects.filter(pk=order['buyer_id']).first()
        tickets = _issue(event, tier, quantity, order.get('email') or found['email'],
                         (order.get('answers') or {}, per_person, attendees),
                         priced['unit_ngn'], priced['unit_vc'], reference=reference,
                         referral=_refs_resolve(event, order.get('ref')),
                         buyer=buyer, promo=promo, priced=priced)
        pending.converted_at = timezone.now()
        pending.save(update_fields=['converted_at'])
    if not live:
        _send_back(tickets)
        return 'cancelled', tickets
    _send_them(tickets)
    from . import game_entries as _games
    _games.join_picks(tickets[0] if tickets else None, _stored_picks(order.get('games')))
    return 'issued', tickets


@api_view(['POST'])
@permission_classes([AllowAny])
def guest_verify(request):
    """POST /event/guest-verify/ - confirm a payment and issue the tickets.

    The tickets are created HERE, not when the payment was started. A payment
    that is abandoned halfway leaves nothing behind, and a ticket that exists
    before the money does is a ticket somebody can screenshot.

    Idempotent: the browser returning and Paystack calling back are two arrivals
    for one payment, and issuing twice would put two people through one door.
    """
    reference = str(request.data.get('reference') or '').strip()
    if not reference:
        return _err('Send the payment reference.', 'VALIDATION_ERROR',
                    field='reference')

    from vent_auth import flutterwave as _flw
    if _flw.owns(reference):
        code, tickets = fulfil_flutterwave(reference, request)
        if code == 'unreachable':
            return _err('The payment gateway could not be reached.', 'PAYMENT_GATEWAY',
                        status.HTTP_502_BAD_GATEWAY)
        if code == 'not_found':
            return _err('That payment does not match an event we can find.', 'NOT_FOUND',
                        status.HTTP_404_NOT_FOUND)
        if code == 'not_paid':
            return _err('That payment has not gone through.', 'PAYMENT_NOT_COMPLETE',
                        status.HTTP_402_PAYMENT_REQUIRED)
        if code == 'cancelled':
            return _paid_for_cancelled()
        return _ok({'tickets': [_ticket_row(t) for t in tickets],
                    'already_issued': code == 'already',
                    'games': _games_of(tickets)},
                   'Your tickets are ready.' if code == 'already'
                   else 'Paid. Your tickets are on their way.',
                   status.HTTP_200_OK if code == 'already' else status.HTTP_201_CREATED)

    existing = list(Ticket.objects.filter(payment_reference=reference))
    if existing:
        AbandonedCheckout.objects.filter(
            reference=reference, converted_at__isnull=True
        ).update(converted_at=timezone.now())
        if not existing[0].event.is_active:
            return _paid_for_cancelled()
        return _ok({'tickets': [_ticket_row(t) for t in existing],
                    'already_issued': True,
                    'games': _games_of(existing)},
                   'Your tickets are ready.')

    try:
        response = http_requests.get(
            '%s/transaction/verify/%s' % (PAYSTACK_BASE, reference),
            headers=_paystack_headers(), timeout=10)
        response.raise_for_status()
        body = response.json()
    except http_requests.RequestException as exc:
        return gateway_down(exc)

    data = (body or {}).get('data') or {}
    if not body.get('status') or data.get('status') != 'success':
        return _err('That payment has not gone through.', 'PAYMENT_NOT_COMPLETE',
                    status.HTTP_402_PAYMENT_REQUIRED)

    meta = data.get('metadata') or {}
    event = Event.objects.filter(pk=meta.get('event_id')).first()
    tier = TicketTier.objects.filter(pk=meta.get('tier_id'),
                                     event=event).first() if event else None
    if event is None or tier is None:
        return _err('That payment does not match an event we can find.',
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    quantity = int(meta.get('quantity') or 1)
    email = str(data.get('customer', {}).get('email') or meta.get('email') or '')
    attendees = meta.get('attendees') or [{} for _ in range(quantity)]
    while len(attendees) < quantity:
        attendees.append({})

    per_person = []
    for index in range(quantity):
        try:
            per_person.append(checkout.collect(
                event, (attendees[index] or {}).get('answers'),
                per_ticket_index=index))
        except checkout.CheckoutError:
            # The money is taken. Refusing the ticket now over a field would
            # leave somebody paid-up and empty-handed, so what was given is
            # kept and the organiser can chase the rest.
            per_person.append({})

    # Priced by the same quote that priced the card, promo included. This
    # read the list price, so a ticket bought with a code was recorded at
    # full price (18 September 2026). A code accepted when the money was
    # taken is honoured now whatever its limit has done since.
    from . import ledger as _ledger
    from . import promos as _promos
    promo = _promos.honour(event, meta.get('promo'), tier)
    priced = _ledger.quote(tier, quantity, event, channel='naira', promo=promo)
    from django.db import transaction as _tx
    with _tx.atomic():
        live = hold_live(event)
        # Asked again under the lock: the page can come back twice at once.
        existing = list(Ticket.objects.filter(payment_reference=reference))
        tickets = existing or _issue(event, tier, quantity, email,
                         (meta.get('answers') or {}, per_person, attendees),
                         priced['unit_ngn'], priced['unit_vc'], reference=reference,
                         referral=_refs_resolve(event, meta.get('ref')),
                         buyer=_buyer(request), promo=promo, priced=priced)
    if existing:
        pass                            # the other request sends them
    elif live:
        _send_them(tickets)
        from . import game_entries as _games
        _games.join_picks(tickets[0] if tickets else None, _stored_picks(meta.get('games')))
    else:
        _send_back(tickets)

    # They came back. The row stops being somebody to chase and becomes a
    # number in the funnel until it is swept.
    AbandonedCheckout.objects.filter(
        reference=reference, converted_at__isnull=True
    ).update(converted_at=timezone.now())

    if not live:
        return _paid_for_cancelled()
    return _ok({'tickets': [_ticket_row(t) for t in tickets],
                'already_issued': bool(existing),
                'games': _games_of(tickets)},
               'Paid. Your tickets are on their way to %s.' % email,
               status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([AllowAny])
def guest_lookup(request):
    """POST /event/guest-lookup/ - find a ticket again without an account.

    Email AND code, both. The code alone is the credential on the ticket, and
    email alone would let anybody type an address and read somebody's booking -
    which is the same shape of leak as an enumerable id.
    """
    email = str(request.data.get('email') or '').strip().lower()
    code = str(request.data.get('code') or '').strip().upper()
    if not email or not code:
        return _err('Both the email address and the ticket code are needed.',
                    'VALIDATION_ERROR')

    ticket = Ticket.objects.select_related('event', 'tier').filter(
        code=code, attendee_email__iexact=email).first()
    if ticket is None:
        # One message for "no such code" and "wrong email", deliberately.
        # Separate messages would say which half was right.
        # Its own code: the platform-wide NOT_FOUND translates to the two
        # words "Not found", which says nothing to somebody who mistyped
        # a ticket code (walk, 18 September 2026).
        return _err('No ticket found for that code and email address.',
                    'TICKET_NOT_FOUND', status.HTTP_404_NOT_FOUND)

    from .views_tickets import serialize_ticket
    return _ok({'ticket': serialize_ticket(ticket)}, 'Your ticket')


def _send_back(tickets):
    """The card was charged after the event was cancelled. The tickets are
    issued so the payment has a record, and refunded at once; one the gateway
    refuses waits for the admin's retry like any other."""
    from . import refunds
    for ticket in tickets:
        refunds.refund_ticket(ticket, 'Event cancelled before the payment arrived')


def _paid_for_cancelled():
    return _err('This event was cancelled. What you paid is on its way back to you.',
                'PAID_EVENT_CANCELLED', status.HTTP_409_CONFLICT)


def _send_them(tickets):
    """Email each ticket. A failure here must never undo a paid purchase."""
    try:
        from vent_auth import emails
        for ticket in tickets:
            emails.send_ticket_purchased(ticket)
    except Exception:
        pass


def claim_for(user):
    """Attach any guest tickets bought with this account's email address.

    Called when somebody signs up or verifies their email. Buying as a guest and
    then making an account should not leave the tickets stranded in an inbox,
    and asking somebody to forward themselves a code is not a flow.
    """
    if not user or not user.email:
        return 0
    return Ticket.objects.filter(
        user__isnull=True, attendee_email__iexact=user.email
    ).update(user=user)
