"""Event ticketing - tiers, purchase, my tickets, organizer check-in.

Money path mirrors tournament registration exactly: the wallet row is locked with
select_for_update, the PIN is verified against the stored hash, the debit and the
ticket rows are written in one transaction, and a Transaction row records it.
Tier prices are set in NGN; the charge is in VENT COINS at the platform rate, and
both are stored on the ticket so a later rate change never rewrites history.
"""
import secrets
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from vent_auth import wallets
from vent_auth.models import Users, UserWallet, Transaction
from . import checkout, ticket_seal
from .live import hold_live
from .models import Event, TicketTier, Ticket
from vent_auth.text import count as _count
from vent_auth import coins
from vent_auth import inputs


def _event_by_ref(ref, **extra):
    """An event by slug, by id, or by a slug it used to have.

    One resolver for the whole app, in `refs.py`: sixteen copies of this
    each missed the slug history (18 September 2026).
    """
    from .refs import event_by_ref

    return event_by_ref(ref, **extra)



SESSION_TIMEOUT_MINUTES = 120
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no look-alikes
MAX_PER_PURCHASE = 10


def _error(message, code, http_status, extra=None, field=None):
    body = {'status': 'error', 'data': extra or {}, 'message': message, 'code': code}
    # Which field was refused, so the form can point at it rather than making
    # somebody hunt the page for what they missed. Same shape the guest
    # checkout answers with, because it is the same form.
    if field is not None:
        body['field'] = field
    return Response(body, status=http_status)


def _ok(data, message):
    return Response({'status': 'success', 'data': data, 'message': message}, status=status.HTTP_200_OK)


def _authenticate(request):
    header = request.headers.get('Authorization')
    if not header or not header.startswith('Bearer '):
        return None, _error('Authorization header with a Bearer token is required.',
                            'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED)
    token = header.split(' ', 1)[1].strip()
    user = Users.objects.filter(login_session_token=token).first() if token else None
    if user is None:
        return None, _error('Invalid session token.', 'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED)
    if user.login_session_created_at is None or \
            timezone.now() - user.login_session_created_at > timedelta(minutes=SESSION_TIMEOUT_MINUTES):
        return None, _error('Session token has expired.', 'SESSION_EXPIRED', status.HTTP_401_UNAUTHORIZED)
    return user, None


def _maybe_viewer(request):
    """Whoever is asking, or None. Never an error.

    For the endpoints that are public but answer a better question when they
    know who is reading - the quote, which has to price a member's discount
    for a member and the list price for everybody else, from one place. A
    signed-out reader is a normal case here, not a refusal.
    """
    user, _err = _authenticate(request)
    return user


def _ngn_to_coins(amount_ngn):
    # Single source of truth: the wallet app owns the rate.
    from vent_auth.views_wallet import NGN_PER_COIN
    return int(float(amount_ngn) // NGN_PER_COIN)


def _fee_rate():
    from . import ledger as _ledger
    return _ledger.platform_rate()


def _ledger_fee():
    from . import ledger as _ledger
    return _ledger.platform_fee()


def _new_code():
    while True:
        code = 'VT-' + ''.join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if not Ticket.objects.filter(code=code).exists():
            return code


def serialize_tier(tier, viewer=None):
    # `remaining` is what somebody can ACTUALLY buy, which is the lower of this
    # type's own room and the room left in the venue.
    #
    # It used to be `quantity - sold` alone, and that is how a page came to
    # advertise "4814 remaining" on a type while the checkout answered "This
    # event is sold out": two tiers of 5000 against a venue capacity of 400,
    # 300 sold and 100 held. Both numbers were correct about different
    # questions, and the one the buyer was shown was not the one that decided
    # whether they could pay. That is a false advertisement of stock, which
    # costs a sale and the trust with it.
    #
    # `availability.available()` was already the single answer to this and this
    # function simply was not asking it. Availability is one function.
    from . import availability

    # For the viewer: a place their own waitlist offer holds is room THEY
    # can buy into, and nobody else can.
    remaining = availability.available(tier, for_user=viewer)
    # The type's own room, kept separately: an organiser looking at the console
    # still needs to see 186 of 5000 sold rather than a number the venue
    # ceiling has already flattened.
    tier_only = availability.tier_available(tier)
    room = availability.event_room(tier.event, getattr(tier, 'day', None))

    # An event priced in another currency (inbox 642): the tier's numbers are
    # in that currency, and the naira and coin figures are today's conversion,
    # shown beside it and never charged. None when the rate cannot be asked.
    from . import money as _money
    currency = _money.currency_of(tier.event)
    list_ngn = _money.tier_ngn(tier.event, tier.price)
    now_ngn = _money.tier_ngn(tier.event, tier.price_for(1))

    def _vc(amount_ngn):
        return _ngn_to_coins(amount_ngn) if amount_ngn is not None else None

    return {
        'id': tier.id,
        'name': tier.name,
        'currency': currency,
        # The price as the organiser set it and the buyer pays it, in
        # `currency`. For a naira event it is the naira price.
        'price_local': float(tier.price),
        'price_now_local': float(tier.price_for(1)),
        'is_free': not tier.price_for(1) > 0,
        'price_ngn': float(list_ngn) if list_ngn is not None else None,
        'price_vc': _vc(list_ngn),
        'price': _vc(list_ngn),   # VC - the list price
        # What ONE ticket costs right now, once an early bird has ended. The
        # card showed `price` while the checkout quoted `price_for(1)`, so on
        # 12 September a card read "2 VC" and the modal under it "3 VC". One
        # number, computed once, for both.
        'price_now_vc': _vc(now_ngn),
        'early_bird_ended': bool(tier.early_bird_quantity and tier.early_bird_price is not None
                                 and int(tier.sold) >= int(tier.early_bird_quantity)),
        'quantity': tier.quantity,
        'sold': tier.sold,
        'remaining': remaining,
        'tier_remaining': tier_only,
        # Why it cannot be bought, so a screen can say "the venue is full"
        # rather than "sold out" next to a type that plainly has thousands
        # left. A bare contradiction reads as a broken site.
        'unavailable_reason': (
            None if remaining > 0
            else 'venue_full' if (room is not None and room <= 0)
            else 'tier_sold_out'),
        'sold_out': remaining == 0,
        'perks': [p.strip() for p in (tier.perks or '').split(',') if p.strip()],
        # Which day this ticket is for. A multi-day event sells "Day 1" and
        # "Day 2" side by side, and two cards differing only in a number tell
        # a buyer nothing about which date they are actually buying. Stored
        # since the wizard wrote it and never sent, so no screen could show it.
        'day': tier.day.isoformat() if tier.day else None,
        'day_label': tier.day_label or '',
        # How many of this type one address may hold. Null means this type sets
        # no rule of its own; the day's and the event's still apply, so the
        # screen says "no limit of its own" rather than "no limit".
        'max_tickets_per_email': tier.max_tickets_per_email,
        # What the price does, so the buy screen can say "12 left at this price"
        # and the console can edit it rather than render an empty box.
        'early_bird_quantity': tier.early_bird_quantity,
        'early_bird_price': float(tier.early_bird_price) if tier.early_bird_price is not None else None,
        'group_min': tier.group_min,
        'group_price': float(tier.group_price) if tier.group_price is not None else None,
        # The same two prices in VENT COINS, which is the unit every screen
        # actually renders. Sent rather than derived, because a panel dividing
        # naira by a rate to get coins is a second copy of the conversion and
        # the two round differently on the tiers where it matters.
        'group_price_vc': (_vc(_money.tier_ngn(tier.event, tier.group_price))
                           if tier.group_price is not None else None),
        'early_bird_price_vc': (_vc(_money.tier_ngn(tier.event, tier.early_bird_price))
                                if tier.early_bird_price is not None else None),
        # The code itself is never sent. Whether one exists is not a secret;
        # what it is, is.
        'is_hidden': tier.is_hidden,
        # Which influencer's audience this type belongs to, if any. The name
        # only: their code is the key and is never published.
        'unlocked_by': ({'id': tier.unlocked_by_id, 'name': tier.unlocked_by.name}
                        if tier.unlocked_by_id else None),
        'price_now_ngn': float(now_ngn) if now_ngn is not None else None,
    }


def _holder(ticket):
    """Who this ticket is for, whether or not they have an account.

    A guest has no username, so anything that reached for one would 500 on the
    first guest through the door.
    """
    return (ticket.attendee_name
            or (ticket.user.username if ticket.user_id else '')
            or ticket.attendee_email
            or ticket.code)


def serialize_ticket(ticket):
    event = ticket.event
    return {
        'id': ticket.id,
        'code': ticket.code,
        # What the QR carries: the code and V-ENT's seal over it (525).
        'qr': ticket_seal.seal(ticket.code),
        'status': ticket.status,
        'checked_in_gate': ticket.checked_in_gate,
        'price_vc': ticket.price_vc,
        'price_ngn': float(ticket.price_ngn),
        # What it cost in the currency the event is priced in (inbox 642).
        'price_currency': ticket.price_currency or 'NGN',
        'price_local': float(ticket.price_local),
        'purchased_at': ticket.purchased_at,
        'checked_in_at': ticket.checked_in_at,
        # Which day this ticket admits, from the tier. My tickets drew the
        # event's first day on a Day 2 pass (18 September 2026).
        'tier': {'id': ticket.tier_id, 'name': ticket.tier.name,
                 'day': ticket.tier.day.isoformat() if ticket.tier.day else None,
                 'day_label': ticket.tier.day_label or ''},
        'attendee_name': ticket.attendee_name,
        'attendee_email': ticket.attendee_email,
        'attendee_phone': ticket.attendee_phone,
        'event': {
            'id': event.event_id,
            'event_id': event.event_id,
            'name': event.name,
            'event_type': event.event_type,
            'location': event.location,
            'event_link': event.event_link,
            # start_date/end_date are canonical; the split date+time columns are
            # legacy and drift, so derive from the canonical pair when present.
            'start_date': event.start_date,
            'end_date': event.end_date,
            'event_date': (event.start_date.date() if event.start_date else event.event_date),
            'start_time': (event.start_date.time() if event.start_date else event.start_time),
            'end_time': (event.end_date.time() if event.end_date else event.end_time),
            # The slug, so a ticket can link back to the thing it admits to.
            'slug': event.slug,
            # Whether this event lets people admit themselves.
            #
            # On the ticket because that is where the decision is made: My
            # Tickets should offer "check yourself in" only where pressing it
            # will work. The page at /events/check-in/<code> has existed and
            # been correct for days, and NOTHING LINKED TO IT, which is the
            # same fault as the scanner nobody could find and the settings
            # endpoint no screen could reach.
            'self_check_in': bool(event.self_check_in),
        },
    }


# ---------------------------------------------------------------------------
# GET /event/<id>/ticket-types/
# ---------------------------------------------------------------------------

def _live_event_or_error(event_id):
    """(event, error). A cancelled event is refused by name, not as missing:
    somebody holding a ticket to it deserves the reason (18 September)."""
    event = _event_by_ref(event_id)
    if event is None:
        return None, _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not event.is_active:
        return None, _error('This event was cancelled.', 'EVENT_CANCELLED',
                            status.HTTP_409_CONFLICT)
    return event, None


@api_view(['GET'])
def ticket_types(request, event_id):
    event, err = _live_event_or_error(event_id)
    if err:
        return err

    tiers = list(event.ticket_tiers.all().order_by('price'))

    # A type with an access code is not listed until somebody types it. That is
    # the whole feature: a members' presale that appears in the public list is
    # not a presale.
    #
    # The same code can be an influencer's referral: a type locked to them is
    # invisible until somebody arrives with their link or their code, which is
    # the whole point of giving a creator something their audience alone can
    # buy.
    code = inputs.read_text(request.GET, 'code', max_length=40)
    visible = [tier for tier in tiers if tier.opened_by(code)]
    unlocked = [t for t in visible if t.is_hidden]

    return _ok(
        {
            'event_id': event.event_id,
            'event_name': event.name,
            'entry_fee_ngn': float(event.entry_fee or 0),
            'tiers': [serialize_tier(t, viewer=_maybe_viewer(request)) for t in visible],
            'ticket_types': [serialize_tier(t, viewer=_maybe_viewer(request)) for t in visible],  # alias
            'count': len(visible),
            # So the buy screen can say "code accepted" rather than leaving
            # somebody wondering whether anything happened.
            'unlocked': [t.name for t in unlocked],
            'hidden_count': len(tiers) - len(visible),
            # Who bears the platform fee, and how much it is. Sent with the
            # PRICES rather than discovered at the checkout, because the buy
            # panel has to say the number before somebody commits to a
            # quantity, never as a surprise line after they have typed their
            # details. 0 per cent is the ordinary case and the panel says
            # nothing at all.
            'fee_bearer': event.fee_bearer,
            'fee_pct': _fee_rate(),
            'fee_flat_ngn': float(_ledger_fee()[1]),
        },
        'Ticket tiers retrieved.',
    )


# ---------------------------------------------------------------------------
# GET /event/<id>/quote/
# ---------------------------------------------------------------------------

@api_view(['GET'])
def ticket_quote(request, event_id):
    """What this purchase costs, answered by the code that does the charging.

    The buy panel used to work the total out for itself, as price times
    quantity. That is not the question the checkout answers: a group rate, an
    early bird price and the platform fee all move the number. At quantity 4 on
    a tier with a group rate the panel said "20 VC x 4, total 80" while
    `price_for(4)` returned 16 and the server took 64. Neither side was wrong.
    They were two answers to one question, which is the fault that reads as
    "sold out" with 4814 tickets left.

    Public, and deliberately so: a guest buying without an account has to be
    told the same number as a member, from the same place.
    """
    event, err = _live_event_or_error(event_id)
    if err:
        return err

    tier_ref = (inputs.read_int(request.GET, 'tier', minimum=1)
                or inputs.read_int(request.GET, 'tier_id', minimum=1))
    tier = event.ticket_tiers.filter(id=tier_ref).first() if tier_ref else None
    if tier is None:
        return _error('Ticket type not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    # A hidden tier is priced only for somebody holding the code. Quoting it to
    # anybody who guesses its id would publish the presale it exists to hide.
    code = inputs.read_text(request.GET, 'code', max_length=40)
    if tier.is_hidden and not tier.opened_by(code):
        return _error('That ticket type needs an access code.', 'CODE_REQUIRED',
                      status.HTTP_403_FORBIDDEN)

    try:
        quantity = (inputs.read_int(request.GET, 'quantity')
                    or inputs.read_int(request.GET, 'qty') or 1)
    except (TypeError, ValueError):
        quantity = 1
    quantity = max(1, min(quantity, MAX_PER_PURCHASE))

    from . import ledger as _ledger
    # `channel=naira` is the guest checkout asking; a wallet buyer is the
    # default. The fee lands in a different place on each, and the panel has
    # to say the right one.
    channel = 'naira' if inputs.read_text(request.query_params, 'channel', max_length=10) == 'naira' else 'wallet'
    # An event priced in another currency is paid by card in it (inbox 642),
    # so its fee lands where a card's does.
    from . import money as _money
    if _money.is_foreign(event):
        channel = 'naira'
    # A promo code, quoted rather than refused: the panel shows the price
    # without it and says why the code did not take.
    from . import promos as _promos
    promo, promo_error = None, None
    promo_code = inputs.read_text(request.GET, 'promo', max_length=60)
    if promo_code:
        promo, promo_error = _promos.resolve(event, promo_code, tier, quantity)
    from vent_auth import flutterwave_currency as _fx
    try:
        priced = _ledger.quote(tier, quantity, event, buyer=_maybe_viewer(request),
                               channel=channel, promo=promo)
    except _fx.CurrencyError as exc:
        return _error(exc.message, exc.code, status.HTTP_503_SERVICE_UNAVAILABLE)

    # Why the unit price is what it is, as a code rather than a sentence, so
    # the screen says it in the reader's language. `list` means nothing moved
    # it, which is the ordinary case and needs no line on the panel at all.
    unit_ngn = float(priced['unit_ngn'])
    reason = 'list'
    if (tier.group_min and tier.group_price is not None
            and quantity >= tier.group_min):
        reason = 'group'
    elif (tier.early_bird_quantity and tier.early_bird_price is not None
            and int(tier.sold) >= int(tier.early_bird_quantity)):
        reason = 'early_bird'

    # What the SAME purchase would cost at the plain list price, so a panel can
    # say what the group rate saved without doing arithmetic of its own.
    list_unit_vc = _ngn_to_coins(_money.to_ngn(tier.price, priced['rate']))

    return _ok(
        {
            # The same purchase in the currency the event is priced in: what a
            # card is charged for a GBP event. Equal to the naira for a naira one.
            'currency': priced['currency'],
            'rate': str(priced['rate']),
            'unit_local': float(priced['unit_local']),
            'list_unit_local': float(priced['list_unit_local']),
            'tickets_local': float(priced['tickets_local']),
            'buyer_fee_local': float(priced['buyer_fee_local']),
            'total_local': float(priced['total_local']),
            'pay_by_card_only': _money.is_foreign(event),
            'tier_id': tier.id,
            'tier_name': tier.name,
            'quantity': quantity,
            'unit_ngn': unit_ngn,
            'unit_vc': priced['unit_vc'],
            'list_unit_vc': list_unit_vc,
            'tickets_vc': priced['tickets_vc'],
            'tickets_ngn': float(priced['tickets_ngn']),
            'fee_vc': priced['fee_vc'],
            # The fee as it is: naira, 5% of the price plus the flat amount
            # per ticket. `fee_vc` is its whole-coin floor and reads 0 on
            # most tickets; a panel should say the naira.
            'fee_ngn': float(priced['fee_ngn']),
            'fee_pct': priced['fee_pct'],
            'fee_flat_ngn': float(priced['fee_flat_ngn']),
            'fee_bearer': priced['fee_bearer'],
            'buyer_pays_fee': priced['buyer_pays_fee'],
            # Of the fee, what THIS buyer pays on top (all of it at a card, the
            # whole coins from a wallet) and what the organiser absorbs.
            'buyer_fee_ngn': float(priced['buyer_fee_ngn']),
            'buyer_fee_vc': priced['buyer_fee_vc'],
            'seller_fee_ngn': float(priced['seller_fee_ngn']),
            'channel': priced['channel'],
            'total_vc': priced['total_vc'],
            'total_ngn': float(priced['total_ngn']),
            'price_reason': reason,
            # A membership discount is reported BESIDE `price_reason` rather
            # than inside it, because it stacks on top of whatever the tier
            # rule already decided: somebody buying four at a group rate and
            # holding a member discount got both, and a single reason code
            # could only name one of them.
            'member_discount_pct': priced['member_discount_pct'],
            'member_saving_vc': priced['member_saving_vc'],
            # The promo code, as applied or as refused. `error` is one of
            # the PROMO_* codes so the panel can say why in the reader's
            # language; `saving` is what it took off this order.
            'promo': {
                'code': priced['promo_code'],
                'applied': promo is not None,
                'error': promo_error,
                'saving_ngn': float(priced['promo_saving_ngn']),
                'saving_local': float(priced['promo_saving_local']),
                'saving_vc': priced['promo_saving_vc'],
            } if promo_code else None,
            # The two rules a panel needs in order to SAY what is on offer
            # before somebody has typed a quantity that reaches it.
            'group_min': tier.group_min,
            'group_unit_vc': (_ngn_to_coins(_money.to_ngn(tier.group_price, priced['rate']))
                              if tier.group_price is not None else None),
            'group_unit_local': (float(tier.group_price)
                                 if tier.group_price is not None else None),
            'early_bird_quantity': tier.early_bird_quantity,
            'early_bird_unit_vc': (_ngn_to_coins(_money.to_ngn(tier.early_bird_price, priced['rate']))
                                   if tier.early_bird_price is not None else None),
            'early_bird_unit_local': (float(tier.early_bird_price)
                                      if tier.early_bird_price is not None else None),
            'sold': int(tier.sold),
        },
        'Quote ready.',
    )


# ---------------------------------------------------------------------------
# POST /event/<id>/buy-ticket/
# ---------------------------------------------------------------------------

@api_view(['POST'])
def buy_ticket(request, event_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    event, err = _live_event_or_error(event_id)
    if err:
        return err

    # Doors close when the event ends: no selling a ticket to something over.
    # Walk-ups stay open while it is running, even past the registration cutoff.
    now = timezone.now()
    started = bool(event.start_date and now >= event.start_date)
    if event.end_date and now > event.end_date:
        return _error('This event has ended.', 'STATE_CONFLICT', status.HTTP_409_CONFLICT)
    if not started and event.reg_end_date and now > event.reg_end_date:
        return _error('Ticket sales have closed for this event.',
                      'STATE_CONFLICT', status.HTTP_409_CONFLICT)

    tier_id = inputs.read_int(request.data, 'tier_id', minimum=1)
    pin = inputs.read_text(request.data, 'pin', max_length=12, strip=False) or None
    attendees = request.data.get('attendees') or []
    if not isinstance(attendees, list):
        attendees = []
    attendees = attendees[:MAX_PER_PURCHASE]
    raw_qty = request.data.get('quantity', request.data.get('qty', len(attendees) or 1))
    try:
        quantity = inputs.read_int({'quantity': raw_qty}, 'quantity', required=True)
    except (TypeError, ValueError):
        return _error('Quantity must be a number.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)

    if not tier_id:
        return _error('Pick a ticket type.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    if quantity < 1 or quantity > MAX_PER_PURCHASE:
        return _error(f'Choose between 1 and {MAX_PER_PURCHASE} tickets.',
                      'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    # The party games ticked in checkout (inbox 434, G2). Read now, before any
    # money moves, so a malformed list is refused while refusing costs nothing.
    from . import game_entries as _games
    game_picks = _games.read_picks(request.data)

    with transaction.atomic():
        # The EVENT row first, then the type. The venue's capacity is counted
        # across every type, so two buyers of two different types on the
        # same day each locking only their own type could both read one
        # seat of room and both take it. Locking the event serialises the
        # room count the way locking the type serialises the allocation.
        # Found by reading on 12 September 2026; sqlite cannot show it.
        if not hold_live(event):
            return _error('This event was cancelled.', 'EVENT_CANCELLED',
                          status.HTTP_409_CONFLICT)
        tier = TicketTier.objects.select_for_update().filter(id=tier_id, event=event).first()
        if tier is None:
            return _error('That ticket type is not available for this event.',
                          'NOT_FOUND', status.HTTP_404_NOT_FOUND)

        # One function decides what is sellable, because three rules in three
        # files could disagree about the same number - and one of them, the
        # venue's capacity, was not enforced at all.
        #
        # It accounts for the type's own allocation, the venue's ceiling (a
        # SECOND ceiling, and the lower one wins), and everything held back:
        # guest list, press, venue, an influencer's allocation.
        from . import availability

        remaining = availability.tier_available(tier)
        if remaining <= 0:
            return _error(f'{tier.name} is sold out.', 'SOLD_OUT', status.HTTP_409_CONFLICT,
                          extra={'name': tier.name})
        if quantity > remaining:
            return _error(f'Only {remaining} left of {tier.name}.',
                          'INSUFFICIENT_STOCK', status.HTTP_409_CONFLICT,
                          extra={'remaining': remaining, 'name': tier.name})

        # Somebody holding a waitlist offer is buying into the room their own
        # offer is holding open, so the ceiling does not apply to them. Without
        # this the offer is unusable: the event is sold out by definition, which
        # is why they are in the queue.
        from .views_waitlist import expire_stale_offers
        expire_stale_offers(event)
        offer = event.waitlist.filter(
            user=user, status='offered',
            offer_expires_at__gt=timezone.now()).first()

        # Same day as the type being bought, so this and the listing
        # answer the same question. They disagreed once already.
        room = availability.event_room(event, getattr(tier, 'day', None))
        if room is not None and offer is None:
            if room <= 0:
                return _error('This event is sold out.', 'EVENT_FULL',
                              status.HTTP_409_CONFLICT)
            if quantity > room:
                return _error(
                    f'Only {room} left for this event.',
                    'EVENT_FULL', status.HTTP_409_CONFLICT)
        # And the seats other people's live offers are holding. The one
        # number the listing showed this buyer, asked again at the till.
        sellable = availability.available(tier, for_user=user)
        if quantity > sellable:
            return _error('This event is sold out.' if sellable <= 0
                          else f'Only {sellable} left for this event.',
                          'EVENT_FULL', status.HTTP_409_CONFLICT)

        # The access code, checked at the purchase and not only at the listing.
        # A hidden type that can be bought by anybody who guesses its id is not
        # hidden.
        if tier.is_hidden:
            given = inputs.read_text(request.data, 'code', max_length=40)
            if not tier.opened_by(given):
                return _error('That ticket type needs an access code.',
                              'CODE_REQUIRED', status.HTTP_403_FORBIDDEN)

        # How many one address may hold. The same rule as the guest checkout,
        # because it is a property of the event and not of the door somebody
        # came through. A signed-in buyer's address is their account's.
        buyer_email = (inputs.read_text(request.data, 'email', max_length=254)
                       or (user.email or ''))
        ok, refusal = checkout.room_for_email(event, buyer_email, quantity,
                                              tier=tier)
        if not ok:
            from .views_guest import _email_limit_or_error
            # One refusal, written once. A signed-in buyer and a guest are
            # refused by the same three rules for the same reasons, and two
            # copies of that sentence is how the two checkouts start
            # disagreeing about what the organiser set.
            return _email_limit_or_error(event, buyer_email, quantity,
                                         tier=tier)

        # What the organiser asked for. A signed-in buyer answers exactly the
        # same questions a guest does: the fields belong to the event, not to
        # the checkout somebody happened to arrive through. Skipping them here
        # would give the door a shirt size for half the queue and nothing for
        # the other half, which is the same feature built for half the product.
        #
        # Checked before any money moves. Refusing after the wallet is debited
        # means a refund for a question that could have been asked first.
        try:
            order_answers = checkout.collect(event, request.data.get('answers'))
            per_person = [
                checkout.collect(
                    event,
                    (attendees[i] or {}).get('answers')
                    if i < len(attendees) and isinstance(attendees[i], dict) else {},
                    per_ticket_index=i)
                for i in range(quantity)
            ]
        except checkout.CheckoutError as exc:
            return _error(str(exc), getattr(exc, 'code', None) or 'FIELD_REQUIRED',
                          status.HTTP_400_BAD_REQUEST, field=exc.field,
                          extra={'label': getattr(exc, 'label', None) or ''})

        # A promo code the buyer typed. Refused with its reason rather than
        # charged the full price in silence: they typed it on purpose.
        from . import promos as _promos
        promo = None
        promo_code = inputs.read_text(request.data, 'promo', max_length=60)
        if promo_code:
            promo, promo_error = _promos.resolve(event, promo_code, tier, quantity)
            if promo is None:
                return _error('That promo code cannot be used on this purchase.',
                              promo_error, status.HTTP_400_BAD_REQUEST,
                              field='promo')

        # Early bird and group rates, and who bears the platform fee. `quote`
        # decides both, so the screen showing a price and the code charging one
        # cannot drift. That is not hypothetical: the listing and the checkout
        # answered different questions about availability once, and it read as
        # "sold out" with 4814 tickets left.
        from . import ledger as _ledger
        # The buyer, so a member is CHARGED the discount the quote showed
        # them. Passing nobody here is how a panel and a checkout end up
        # answering two different questions about one price.
        from . import money as _money
        from vent_auth import flutterwave_currency as _fx
        try:
            priced = _ledger.quote(tier, quantity, event, buyer=user, promo=promo)
        except _fx.CurrencyError as exc:
            return _error(exc.message, exc.code, status.HTTP_503_SERVICE_UNAVAILABLE)
        # Priced in pounds (inbox 642): coins cannot pay it. The buyer pays
        # the organiser's price exactly, by card, at the card checkout, which
        # attaches the tickets to this account the same way.
        if _money.is_foreign(event) and priced['total_local'] > 0:
            return _error(
                'Tickets for this event are paid by card in %s.' % priced['currency'],
                _money.CODE_PAY_BY_CARD, status.HTTP_409_CONFLICT,
                extra={'currency': priced['currency'],
                       'total_local': float(priced['total_local'])})
        unit_ngn = priced['unit_ngn']
        unit_vc = priced['unit_vc']
        # What leaves the buyer's wallet. With the fee on the organiser this is
        # the ticket price; with it on the buyer it is the price plus the fee,
        # and the panel told them the number before they got here.
        total_vc = priced['total_vc']

        wallet = UserWallet.objects.select_for_update().filter(user=user).first()
        if wallet is None:
            return _error('No wallet found for this account.', 'NO_WALLET', status.HTTP_400_BAD_REQUEST)

        if total_vc > 0:
            if not wallet.pin_hash:
                return _error('Set a wallet PIN before buying tickets.',
                              'PIN_REQUIRED', status.HTTP_400_BAD_REQUEST)
            try:
                wallets.check_pin(wallet, pin)
            except wallets.WalletError as exc:
                return _error(str(exc), exc.code, status.HTTP_400_BAD_REQUEST, extra=exc.params)
            if wallet.wallet_balance < total_vc:
                # The numbers ride with the code so the screen can offer a
                # card for exactly the shortfall. See vent_auth/pay.py.
                return _error(
                    f'You need {total_vc} VC for this purchase - your balance is {coins.label(wallet.wallet_balance)} VC.',
                    'INSUFFICIENT_BALANCE', status.HTTP_400_BAD_REQUEST,
                    extra={'needed_vc': total_vc, 'balance_vc': coins.as_json(wallet.wallet_balance)},
                )
            wallet.wallet_balance -= total_vc
            wallet.save(update_fields=['wallet_balance'])

            Transaction.objects.create(
                wallet=wallet,
                type='deduction',
                amount=-total_vc,
                description=f'{quantity}x {tier.name} - {event.name}',
                status='completed',
            )

        tickets = []
        for i in range(quantity):
            who = attendees[i] if i < len(attendees) and isinstance(attendees[i], dict) else {}
            mine = {**order_answers, **per_person[i]}
            tickets.append(Ticket.objects.create(
                event=event, tier=tier, user=user, code=_new_code(),
                price_vc=unit_vc, price_ngn=unit_ngn, promo=promo,
                price_currency=priced['currency'], price_local=priced['unit_local'],
                # No name given means the buyer is the attendee, which is what
                # the door needs to see on the pass.
                attendee_name=((who.get('name') or '').strip()
                               or user.full_name or user.username)[:120],
                attendee_email=((who.get('email') or '').strip() or user.email or '')[:254],
                attendee_phone=((who.get('phone') or '').strip()[:40]
                                or checkout.phone_from(event, mine)),
                answers=mine,
            ))

        TicketTier.objects.filter(id=tier.id).update(sold=F('sold') + quantity)

        # Credit the influencer link this buyer came through, in the same
        # transaction as the purchase. A signed-in buyer reaches checkout the
        # same way a guest does, so the same `ref` the page has been holding
        # since they arrived is sent here too. An unknown or switched-off code
        # credits nobody and is never a reason to refuse the sale.
        from . import referrals as _refs
        _referral = _refs.resolve(event, inputs.read_text(request.data, 'ref', max_length=200) or None)
        # A promo tied to an influencer credits them when no link did: the
        # code is how a viewer with no link arrives.
        if _referral is None and promo is not None and promo.referral_id:
            _referral = _refs.resolve(event, promo.referral.code)
        _refs.attribute(tickets, _referral)
        # The code is spent inside the same transaction as the tickets.
        _promos.redeem(promo, quantity)

        # Who is owed what, written in the same transaction as the sale. A
        # ticket with no ledger line is money that arrived and is owed to
        # nobody, which is invisible until somebody asks where their takings
        # are.
        _ledger.record_sale(event, tickets, priced, referral=_referral)

        # The offer is spent, inside the same transaction as the purchase.
        # Leaving it standing would let one person in the queue buy every
        # ticket that comes back.
        if offer is not None:
            offer.status = 'taken'
            offer.resolved_at = timezone.now()
            offer.save(update_fields=['status', 'resolved_at'])

    # The games ticked in checkout, on the first ticket: the buyer's own. After
    # the sale's transaction, and unable to undo it (join_picks never raises).
    if tickets:
        _games.join_picks(tickets[0], game_picks)
    games_joined = _games.ticket_games(tickets[0] if tickets else None)

    # Fire-and-forget: a failed notification must never undo a paid purchase.
    try:
        from vent_auth.views_notifications import create_notification
        create_notification(
            user=user,
            category='event',
            title=f'{_count(quantity, "ticket")} for {event.name}',
            body=f'{tier.name} · {total_vc} VC',
            link='/events/my-tickets',
            metadata={'event_id': event.event_id, 'tier': tier.name},
            email=False,
        )
        # One email per ticket: each carries its own code and admits one person,
        # and a buyer booking for friends needs to forward them individually.
        from vent_auth import emails
        for ticket in tickets:
            emails.send_ticket_purchased(ticket)
    except Exception:
        pass

    return Response({
        'status': 'success',
        'data': {
            'tickets': [serialize_ticket(t) for t in tickets],
            'quantity': quantity,
            'total_vc': total_vc,
            'tickets_vc': priced['tickets_vc'],
            'fee_vc': priced['fee_vc'] if priced['fee_bearer'] == 'buyer' else 0,
            'fee_bearer': priced['fee_bearer'],
            'wallet_balance': UserWallet.objects.get(user=user).wallet_balance,
            'new_balance': UserWallet.objects.get(user=user).wallet_balance,
            'games': games_joined,
        },
        'message': f'{_count(quantity, "ticket")} booked for {event.name}.',
    }, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# GET /event/my-tickets/
# ---------------------------------------------------------------------------

@api_view(['GET'])
def my_tickets(request):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    # Anything bought as a guest at this account's own address becomes theirs
    # before the list is built. `claim_for` used to run only at email
    # verification, which happens once and usually before the ticket exists, so
    # a member who checked out as a guest was told they had no tickets while
    # holding one. The update matches nothing on the common path and costs a
    # single statement.
    try:
        from .views_guest import claim_for
        claim_for(user)
    except Exception:
        pass

    wanted = inputs.read_text(request.GET, 'status', max_length=20)
    qs = Ticket.objects.filter(user=user).select_related('event', 'tier')
    if wanted in {'valid', 'checked_in', 'refunded', 'cancelled'}:
        qs = qs.filter(status=wanted)

    tickets = [serialize_ticket(t) for t in qs]
    today = timezone.now().date()
    upcoming = [t for t in tickets if t['event']['event_date'] and t['event']['event_date'] >= today]
    past = [t for t in tickets if not (t['event']['event_date'] and t['event']['event_date'] >= today)]

    # The counts under the filters, computed from the same rows the list is
    # built from rather than from a second query that can disagree with it.
    counts = {'all': len(tickets), 'active': 0, 'used': 0, 'refunded': 0}
    for t in tickets:
        if t['status'] == 'valid':
            counts['active'] += 1
        elif t['status'] == 'checked_in':
            counts['used'] += 1
        elif t['status'] in ('refunded', 'cancelled'):
            counts['refunded'] += 1

    return _ok(
        {'tickets': tickets, 'upcoming': upcoming, 'past': past,
         'count': len(tickets), 'counts': counts},
        'Tickets retrieved.',
    )


# ---------------------------------------------------------------------------
# POST /event/ticket/<code>/check-in/  - organizer only
# ---------------------------------------------------------------------------

@api_view(['POST'])
def check_in_ticket(request, code):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    try:
        code = ticket_seal.read(code)
    except ticket_seal.SealError:
        # A sealed code whose seal is not V-ENT's: forged or altered (525).
        return _error('This code was not issued by V-ENT.', 'TICKET_TAMPERED',
                      status.HTTP_400_BAD_REQUEST)

    ticket = Ticket.objects.select_related('event', 'tier', 'user').filter(code=code.upper()).first()
    if ticket is None:
        from .transfers import transferred_away
        moved = transferred_away(code)
        if moved is not None:
            return _error('That code was transferred and no longer works.',
                          'TICKET_TRANSFERRED', status.HTTP_409_CONFLICT,
                          extra=moved)
        return _error('No ticket with that code.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    # The creator, somebody they put on the door, or the organisation's own
    # people. EventManager has had a `door` role since it was written, "check
    # tickets in, nothing else", and this path never consulted it, so in
    # practice one person scanned or the organiser handed over their account.
    from .permissions import may_work_the_door
    if not may_work_the_door(user, ticket.event):
        return _error('Only the event organizer or their door staff can check '
                      'tickets in.', 'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    gate = inputs.read_text(request.data, 'gate', max_length=inputs.LONGEST_TEXT)[:60]

    # WHICH DAY this door is admitting for.
    #
    # CEO, 4 September 2026: "maybe there should also be different scanners for
    # different days. so that people dont come and show day 2 tickets on day one
    # and its work because tehre is just one scanner."
    #
    # `TicketTier.day` has carried the date since the tier was written, and
    # nothing had ever read it at the door, so a Saturday ticket opened Friday's
    # gate. A tier with no day admits on any day, which is what a single day
    # event and a full run pass both want, so the check only ever narrows.
    #
    # The scanner sends the day; without one, today at the venue is meant. The
    # API decides it either way, because a door that enforces this only in the
    # browser is a door anybody can walk through with a second browser.
    scan_day, day_error = _scan_day(request)
    if day_error:
        return day_error

    tier_day = ticket.tier.day if ticket.tier_id else None
    if tier_day and scan_day and tier_day != scan_day:
        return _error(
            'This ticket is for another day.', 'WRONG_DAY',
            status.HTTP_409_CONFLICT,
            extra={
                'ticket': serialize_ticket(ticket),
                # The frontend translates by code and builds the sentence from
                # these, because a date formatted in Python is a date in the
                # server's language.
                'ticket_day': tier_day.isoformat(),
                'ticket_day_label': ticket.tier.day_label or '',
                'scanning_day': scan_day.isoformat(),
            },
        )

    if ticket.status == 'checked_in':
        # WHEN, WHERE and WHO. "Already scanned" sends a steward to a
        # supervisor; this lets them decide at the gate.
        when = timezone.localtime(ticket.checked_in_at).strftime('%H:%M') \
            if ticket.checked_in_at else 'an unrecorded time'
        where = ticket.checked_in_gate or ''
        who = ticket.checked_in_by.username if ticket.checked_in_by_id else ''

        detail = 'Already checked in at %s' % when
        if where:
            detail += ' on %s' % where
        if who:
            detail += ' by %s' % who
        detail += '.'

        return _error(
            detail,
            'ALREADY_CHECKED_IN', status.HTTP_409_CONFLICT,
            extra={
                'ticket': serialize_ticket(ticket),
                'first_used': {
                    'at': ticket.checked_in_at,
                    'gate': where,
                    'by': who,
                    'holder': _holder(ticket),
                    'attendee_name': ticket.attendee_name,
                },
            },
        )
    if ticket.status != 'valid':
        return _error(f'This ticket is {ticket.status}.', 'INVALID_TICKET', status.HTTP_409_CONFLICT)

    # WHEN they walked in. A scanner with no signal queues the check-in and
    # sends it when signal returns, minutes or hours later; stamping it with
    # the arrival of the request recorded everybody from an outage as
    # arriving at once, and a duplicate's "first used at" then lied.
    # Honoured only when it is a real instant in the past and not older than
    # a day, so a phone with a wrong clock cannot write the future.
    now = timezone.now()
    when = now
    raw_at = inputs.read_text(request.data, 'at', max_length=40)
    if raw_at:
        parsed = parse_datetime(raw_at)
        if parsed is not None:
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed, timezone.utc)
            if now - timedelta(days=1) <= parsed <= now:
                when = parsed
    ticket.status = 'checked_in'
    ticket.checked_in_at = when
    ticket.checked_in_by = user
    ticket.checked_in_gate = gate
    ticket.save(update_fields=['status', 'checked_in_at', 'checked_in_by',
                               'checked_in_gate'])

    # The shops holding an order of this person hear that they are here, and
    # the door sees who it just let in (inbox 553).
    from . import shop as _shop
    _shop.tell_stalls_here(ticket)
    return _ok({'ticket': serialize_ticket(ticket),
                'holder': _holder(ticket),
                'attendee_name': ticket.attendee_name,
                'gate': gate,
                'story': _shop.ticket_story(ticket)},
               '%s checked in.' % _holder(ticket))


# ---------------------------------------------------------------------------
# GET /event/<id>/attendees/ - organizer only
# ---------------------------------------------------------------------------

def _scan_day(request):
    """The date this door is admitting for, or an error.

    Explicit beats implicit: a steward may open Saturday's door on Friday night
    to test it, and a scanner pinned to a date is the only way that is possible.
    Absent, it is today, which is what a door standing open right now means.
    """
    raw = inputs.read_text(request.data, 'day', max_length=40)
    if not raw:
        return timezone.localdate(), None
    try:
        return datetime.strptime(raw[:10], '%Y-%m-%d').date(), None
    except ValueError:
        return None, _error('That day could not be read.', 'INVALID_DAY',
                            status.HTTP_400_BAD_REQUEST)


def _event_days(event):
    """Every calendar day the event runs, as ISO dates in the active zone."""
    from datetime import timedelta

    if not event.start_date:
        return []
    first = timezone.localtime(event.start_date).date()
    last = timezone.localtime(event.end_date).date() if event.end_date else first
    if last < first:
        last = first
    days = []
    cursor = first
    while cursor <= last and len(days) < 31:
        days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return days


@api_view(['GET'])
def event_attendees(request, event_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    # The named address (/events/naija-anime-con/attendees) passes the slug
    # through, and this route was int-only, so every slug URL answered 404.
    event = _event_by_ref(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    # The creator, somebody on the door, or the organisation's own people. The
    # scanner downloads this list before the gates open, so a steward who
    # cannot load it cannot scan at all, which is the same fault the check-in
    # path had until tonight.
    from .permissions import may_work_the_door
    if not may_work_the_door(user, event):
        return _error('Only the event organizer or their door staff can see the '
                      'attendee list.', 'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    tickets = (Ticket.objects.filter(event=event)
               .select_related('tier', 'user', 'checked_in_by'))

    # ONLY WHAT CHANGED, when the caller says what it already has.
    #
    # CEO, 6 September 2026: "it took too long for the listto load on the
    # people managing the event", and separately that every event page should
    # keep itself current without anybody reloading it. Those two pull against
    # each other: this payload was 648KB, and re-fetching it on a timer would
    # starve the very connection the door needs. So a refresh asks for the
    # delta, and the full download happens once.
    #
    # A bad timestamp is ignored rather than refused. A door that stops
    # answering because a clock is odd is worse than one that sends a little
    # too much.
    since_raw = inputs.read_text(request.query_params, 'since', max_length=40)
    since = None
    if since_raw:
        parsed = parse_datetime(since_raw)
        if parsed is not None:
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
            since = parsed
            tickets = tickets.filter(updated_at__gt=since)

    # The answers are described per row, turning field ids into the organiser's
    # own labels, and on a list this size that is most of the cost. A door
    # refreshing every few seconds does not need them; the full list on first
    # load does. Asking for `lean` is asking for the door's version.
    lean = inputs.read_bool(request.query_params, 'lean')

    # The stamp to send back next time. Taken BEFORE the rows are built so a
    # ticket bought while this response is being assembled is not skipped: it
    # will simply arrive again in the next delta, which is the safe direction
    # to be wrong in.
    asked_at = timezone.now()

    def row_for(t):
        row = {
            'code': t.code,
            'username': t.user.username if t.user_id else '',
            'guest': not t.user_id,
            'full_name': t.user.full_name if t.user_id else '',
            'attendee_name': (t.attendee_name
                              or (t.user.full_name or t.user.username if t.user_id else '')
                              or t.attendee_email),
            'attendee_email': t.attendee_email,
            # The number, on the row rather than only inside the answers. A
            # steward ringing a no-show at the gate should not have to read a
            # labelled list to find it.
            'attendee_phone': t.attendee_phone,
            'tier': t.tier.name,
            # Which day this ticket admits on, so a scanner with no network can
            # still refuse a ticket for another day. Null means the whole run.
            'tier_day': t.tier.day.isoformat() if t.tier.day else None,
            'tier_day_label': t.tier.day_label or '',
            'status': t.status,
            'purchased_at': t.purchased_at,
            'checked_in_at': t.checked_in_at,
            # Where and by whom, so an offline scanner can tell a steward more
            # than "already scanned". Without these the duplicate warning has
            # only half of what it exists to say.
            'checked_in_gate': t.checked_in_gate,
            'checked_in_by': t.checked_in_by.username if t.checked_in_by_id else '',
            # Whether they admitted themselves, named the same way everywhere.
            'self_check_in': t.checked_in_gate == 'self',
        }
        # What the organiser asked at checkout, with labels rather than
        # field ids: a door list showing {"7": "Large"} helps nobody.
        #
        # A lean row carries NO `answers` key rather than an empty one. The
        # door list merges a delta over what it holds, and `[]` read as "this
        # ticket answered nothing": one press of Check in wiped the shirt
        # size off the row (walk, 18 September). Absent means "not asked".
        if not lean:
            row['answers'] = checkout.describe(event, t.answers)
        return row

    rows = [row_for(t) for t in tickets]

    # The totals are counted in the database, never off `rows`.
    #
    # They used to be `len(rows)` and a sum over them, which was right only
    # while the response carried every ticket. The moment a delta returns four
    # changed rows, counting those four would tell an organiser that four
    # people bought tickets and none came. The headcount is the number this
    # whole change exists to make trustworthy, so it does not get to be a
    # by-product of what happened to be sent.
    everyone = Ticket.objects.filter(event=event)
    return _ok(
        {
            'attendees': rows,
            # The event's days, in the caller's zone, so a scanner can offer
            # "which day am I admitting for" as a choice rather than as
            # `?day=` in the address (walk, 18 September 2026).
            'event': {
                'name': event.name,
                'start_date': event.start_date,
                'end_date': event.end_date,
                'days': _event_days(event),
            },
            'count': everyone.count(),
            'checked_in': everyone.filter(status='checked_in').count(),
            'returned': len(rows),
            # Hand this back as `since` on the next request and only what has
            # moved since comes down.
            'asked_at': asked_at,
            'delta': since is not None,
        },
        'Attendees retrieved.',
    )
