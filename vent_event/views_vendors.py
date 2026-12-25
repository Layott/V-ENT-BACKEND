"""Vendor shops - stalls at an event, their products, and wallet-paid orders.

Same money discipline as ticketing: wallet row locked, PIN verified, stock and
debit written in one transaction, a Transaction row for the ledger.
"""
import secrets
from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from vent_auth import wallets
from vent_auth.models import UserWallet, Transaction
from .live import hold_live
from .models import Event, Vendor, VendorProduct, VendorOrder, VendorOrderItem
from .permissions import may_run_event
from .views_tickets import _authenticate, _error, _ok, _ngn_to_coins, CODE_ALPHABET
from vent_auth import inputs, uploads
from vent_auth import coins
from vent_reviews import service as reviews


def _event_by_ref(ref, **extra):
    """An event by slug, by id, or by a slug it used to have.

    One resolver for the whole app, in `refs.py`: sixteen copies of this
    each missed the slug history (18 September 2026).
    """
    from .refs import event_by_ref

    return event_by_ref(ref, **extra)




def _new_order_code():
    while True:
        code = 'VS-' + ''.join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if not VendorOrder.objects.filter(code=code).exists():
            return code


def _abs(request, filefield):
    if not filefield:
        return None
    try:
        return request.build_absolute_uri(filefield.url)
    except ValueError:
        return None


def serialize_product(request, p, vendor=None, ratings=None):
    """One item on a stall.

    `vendor` is passed in wherever the caller already holds it, because
    `p.vendor` on a prefetched product list is one query per product and these
    lists are drawn on the storefront.
    """
    stall = vendor if vendor is not None else (p.vendor if p.vendor_id else None)
    return {
        'id': p.id,
        'name': p.name,
        'description': p.description,
        'price_ngn': float(p.price),
        'price': _ngn_to_coins(p.price),      # VC - what the storefront renders
        'price_vc': _ngn_to_coins(p.price),
        'image': _abs(request, p.image),
        'stock': p.stock,
        'sold': p.sold,
        'in_stock': p.stock > 0,
        'is_active': p.is_active,
        # What the buyer has to choose, and whether it can be posted.
        'variants': p.variants or [],
        'can_deliver': p.can_deliver,
        # A sale price worked out on the server (inbox 550). `price_vc` stays
        # the full price so a strike-through has something to strike.
        'category': p.category or None,
        'discount': ({'kind': p.discount_kind, 'value': float(p.discount_value)}
                     if p.discount_kind and p.discount_value else None),
        'sale_price_ngn': float(p.sale_price),
        'sale_price_vc': _ngn_to_coins(p.sale_price),
        'low_stock': bool(p.low_stock_at) and p.stock <= p.low_stock_at,
        # Which stall sells it. The storefront draws a "see everything from
        # this stall" link off `vendor_slug`, and neither this nor `vendor_id`
        # was in the payload - so that link read `vendor=undefined` and opened
        # nothing. A product without its stall is not a product anybody can buy.
        'vendor_id': p.vendor_id,
        'vendor_slug': stall.slug if stall else None,
        'vendor_name': stall.name if stall else None,
        # A list passes `ratings`, asked once for all its products.
        'rating': ratings[p.id] if ratings is not None else reviews.rating_of('product', p),
    }


def serialize_vendor(request, v, include_products=False, product_ratings=None):
    data = {
        'rating': reviews.rating_of('stall', v),
        'id': v.id,
        'event_id': v.event_id,
        'name': v.name,
        'slug': v.slug,
        'category': v.category or None,
        'description': v.description,
        'booth': v.booth or None,
        'booth_number': v.booth or None,
        'logo': _abs(request, v.logo),
        'banner': _abs(request, v.banner),
        'status': v.status,
        # Nothing is sold at an event that was called off.
        'event_cancelled': not v.event.is_active,
        # Who bears the platform's fee on this stall, and the rule, so a cart
        # can say the number before the PIN.
        'fee_bearer': v.fee_bearer,
        'fee_pct': _fee_rule()[0],
        'fee_flat_ngn': float(_fee_rule()[1]),
        'owner': v.owner.username if v.owner else None,
        'product_count': v.products.filter(is_active=True).count(),
        # The event's own shop or a stall, what the buyer is promised about
        # refunds, and where and when orders are handed over (inbox 550).
        'kind': v.kind,
        'refund_policy': v.refund_policy,
        'pickup': {
            'location': v.pickup_location or None,
            'opens_at': v.pickup_opens_at,
            'closes_at': v.pickup_closes_at,
        },
        'categories': sorted({c for c in v.products.filter(is_active=True)
                              .values_list('category', flat=True) if c}),
    }
    if include_products:
        products = list(v.products.filter(is_active=True))
        if product_ratings is None:
            product_ratings = reviews.ratings('product', [p.pk for p in products])
        data['products'] = [
            serialize_product(request, p, vendor=v, ratings=product_ratings)
            for p in products
        ]
    return data


# ---------------------------------------------------------------------------
# GET /event/<event_id>/vendors/
# ---------------------------------------------------------------------------

@api_view(['GET'])
def event_vendors(request, event_id):
    event = _event_by_ref(event_id, is_active=True)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    # Open stalls only. A pending one is waiting for the organiser and a
    # closed one has gone; neither belongs on the event page.
    vendors = event.vendors.filter(status__in=Vendor.OPEN_STATUSES).prefetch_related('products')
    vendors = reviews.attach('stall', vendors)
    product_ratings = reviews.ratings('product', VendorProduct.objects.filter(
        vendor__in=vendors).values_list('pk', flat=True))

    return _ok(
        {
            'event_id': event.event_id,
            'event_name': event.name,
            # Products included: the shop page browses across every stall's
            # catalogue, not just the stall list.
            'vendors': [serialize_vendor(request, v, include_products=True,
                                         product_ratings=product_ratings)
                        for v in vendors],
            'count': len(vendors),
        },
        'Vendors retrieved.',
    )


# ---------------------------------------------------------------------------
def _fee_rule():
    from . import ledger as _ledger
    return _ledger.platform_fee()


def _vendor_by_ref(ref, **extra):
    """A stall, by slug or by primary key.

    Stalls were addressed by primary key everywhere. The address is the slug
    now, and the key still resolves so every link already shared - an order
    confirmation, a message to a stallholder - keeps opening the right stall.

    The slug is tried FIRST here, unlike the admin user resolver: a stall slug
    is never all digits, so there is no ambiguity to break, and trying the slug
    first means the common case is one query.
    """
    ref = str(ref)
    qs = Vendor.objects.select_related('event')
    found = qs.filter(slug=ref, **extra).first()
    if found is None and ref.isdecimal():
        found = qs.filter(id=int(ref), **extra).first()
    return found


# GET /event/<event_id>/vendor/<vendor_id>/
# ---------------------------------------------------------------------------

@api_view(['GET'])
def vendor_detail(request, event_id, vendor_id):
    # The event is resolved by slug or id like everywhere else. Until
    # 12 September this passed the raw address into `event_id=`, so every
    # stall page opened from an event page (which links by slug) was a 500.
    event = _event_by_ref(event_id)
    if event is None:
        return _error('Vendor not found for this event.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    vendor = _vendor_by_ref(vendor_id, event=event)
    if vendor is not None:
        vendor = Vendor.objects.filter(pk=vendor.pk).prefetch_related('products').first()
    if vendor is None:
        return _error('Vendor not found for this event.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    return _ok(
        {'vendor': serialize_vendor(request, vendor, include_products=True)},
        'Vendor retrieved.',
    )


# ---------------------------------------------------------------------------
# POST /event/<event_id>/vendors/create/   - organizer only
# ---------------------------------------------------------------------------

@api_view(['POST'])
def create_vendor(request, event_id):
    """The organiser adds a stall by hand, beside the pitches they sell.

    `owner` is an email address or a username, as every invite on the
    platform takes (CEO, row 145). Somebody on V-ENT already becomes the
    owner now; an address nobody has claimed becomes a `VendorInvite`, and
    `invites.claim_pending` turns it into this same stall the moment they sign
    up. Until 12 September this endpoint had no screen at all: the console's
    own blurb said "you can still invite people directly instead" and there
    was nothing to press.
    """
    from .views_promos import _actor_for_event
    event = _event_by_ref(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    # Whoever runs the event, which includes the organisation's own people,
    # rather than the one account that created it.
    user, err = _actor_for_event(request, event)
    if err:
        return err

    name = (request.data.get('name') or '').strip()
    if not name:
        return _error('A stall name is required.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)

    owner = None
    raw_owner = (request.data.get('owner') or request.data.get('owner_username') or '').strip()
    if raw_owner:
        from vent_auth.invites import invitee_for
        owner, email, why = invitee_for(raw_owner)
        if why:
            return _error(why, 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        if owner is None:
            from .models import VendorInvite
            invite = VendorInvite.objects.create(
                event=event, name=name[:100], email=email,
                booth=(request.data.get('booth') or '').strip()[:40])
            return Response(
                {'status': 'success',
                 'data': {'invite': {'id': invite.id, 'name': invite.name,
                                     'email': invite.email, 'booth': invite.booth}},
                 'message': 'Invited. The stall opens when %s joins V-ENT.' % email},
                status=status.HTTP_201_CREATED)

    vendor = Vendor.objects.create(
        event=event,
        owner=owner,
        name=name[:120],
        category=(request.data.get('category') or '').strip()[:60],
        description=(request.data.get('description') or '').strip(),
        booth=(request.data.get('booth') or '').strip()[:40],
        status=request.data.get('status') if request.data.get('status') in dict(Vendor.STATUS_CHOICES) else 'approved',
    )
    return Response(
        {'status': 'success', 'data': {'vendor': serialize_vendor(request, vendor)},
         'message': f'{vendor.name} added to {event.name}.'},
        status=status.HTTP_201_CREATED,
    )


# ---------------------------------------------------------------------------
# POST /event/vendor/<vendor_id>/products/  - vendor owner or event organizer
# ---------------------------------------------------------------------------


def read_variants(raw):
    """The choices a product comes in, as `(list, error)`. Accepts a list or
    a comma separated line, because the stall screen types them as one line
    and the API takes JSON. Absent is an empty list, not an error."""
    if raw in (None, ''):
        return [], ''
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(',')]
    if not isinstance(raw, list):
        return [], 'Choices have to be a list, or a comma separated line.'
    return [str(x).strip()[:60] for x in raw if str(x).strip()][:20], ''


def _truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


@api_view(['POST'])
def create_product(request, vendor_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    vendor = _vendor_by_ref(vendor_id)
    if vendor is None:
        return _error('Vendor not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if vendor.owner_id != user.user_id and not may_run_event(user, vendor.event):
        return _error('Only the stall owner or the event organizer can add products.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    name = (request.data.get('name') or '').strip()
    if not name:
        return _error('A product name is required.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    try:
        # read_float refuses NaN and infinity, which float() takes and which
        # then passed `price < 0` and were stored (R69, 30 September 2026).
        price = inputs.read_float(request.data, 'price', default=None)
        if price is None:
            price = inputs.read_float(request.data, 'price_ngn', default=0)
        stock = inputs.read_int(request.data, 'stock', default=0)
    except (TypeError, ValueError):
        return _error('Price and stock must be numbers.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    if price < 0 or stock < 0:
        return _error('Price and stock cannot be negative.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    from .pricing import refuse_if_not_whole
    refused = refuse_if_not_whole(price, field='price')
    if refused is not None:
        return refused

    # Everything the stall screen sends is read here. Until 12 September this
    # took name, price and stock and dropped the rest on the floor: a picture
    # sent with the product never landed, and the screen had grown a second
    # call to PATCH the choices and deliverability in afterwards.
    variants, why = read_variants(request.data.get('variants'))
    if why:
        return _error(why, 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)

    from . import shop as _shop
    extras, problem = _shop.read_product_extras(request.data)
    if problem:
        return _error(problem[1], problem[0], status.HTTP_400_BAD_REQUEST)

    refused = uploads.files_refusal(request, 'image')
    if refused:
        return refused
    product = VendorProduct.objects.create(
        vendor=vendor,
        name=name[:140],
        description=(request.data.get('description') or '').strip(),
        price=price,
        stock=stock,
        variants=variants,
        # The event's own shop hands everything over at the venue (spec).
        can_deliver=(vendor.kind != Vendor.KIND_ORGANISER
                     and _truthy(request.data.get('can_deliver'))),
        image=request.FILES.get('image'),
        **extras,
    )
    return Response(
        {'status': 'success', 'data': {'product': serialize_product(request, product)},
         'message': f'{product.name} listed.'},
        status=status.HTTP_201_CREATED,
    )


# ---------------------------------------------------------------------------
# POST /event/vendor/<vendor_id>/contact/   - a question for the stallholder
# ---------------------------------------------------------------------------

CONTACT_COOLDOWN_SECONDS = 60


@api_view(['POST'])
def contact_vendor(request, vendor_id):
    """A signed-in person asks a stall something. The stallholder gets it as
    a notification carrying the sender's username.

    The stall page has offered a Contact box since the shop was built, and
    until 12 September 2026 pressing Send set a flag and showed "Message sent"
    without a request leaving the browser. Found by the Chrome walk: the
    network tab was empty. There is no direct-message system on the platform,
    so this is one-way and says so; the notification is real and lands in
    the bell.
    """
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error
    vendor = _vendor_by_ref(vendor_id)
    if vendor is None or not vendor.is_open:
        return _error('Vendor not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if vendor.owner_id == user.user_id:
        return _error('That is your own stall.', 'OWN_STALL', status.HTTP_400_BAD_REQUEST)
    message = str(request.data.get('message') or '').strip()
    if not message:
        return _error('Write the message first.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    if len(message) > 400:
        return _error('Keep it under 400 characters.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)

    # One a minute per person per stall. A stall is a public page and the
    # box is one text field; without this it is a way to fill somebody's
    # bell from a loop.
    from vent_auth.models import Notification
    recent = Notification.objects.filter(
        user_id=vendor.owner_id, category='event',
        metadata__kind='vendor_message', metadata__from=user.username,
        created_at__gte=timezone.now() - timedelta(seconds=CONTACT_COOLDOWN_SECONDS)).exists()
    if recent:
        return _error('Give them a minute before sending another.', 'TOO_SOON',
                      status.HTTP_429_TOO_MANY_REQUESTS)

    from vent_auth.views_notifications import create_notification
    row = create_notification(
        vendor.owner_id, 'event',
        'Question for %s' % vendor.name,
        body='%s: %s' % (user.username, message),
        link='/u/%s' % user.username,
        metadata={'kind': 'vendor_message', 'from': user.username,
                  'stall': vendor.slug, 'event': vendor.event.slug})
    if row is None:
        return _error('That did not send. Try again.', 'SEND_FAILED',
                      status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({'status': 'success', 'data': {'sent': True},
                     'message': 'Sent to %s.' % vendor.name}, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# Pricing a basket: what the items come to, the platform's fee on every unit
# sold (5% + 100 naira, CEO 13 September: "should have a fee on everything
# sold"), who bears it, and what the stallholder keeps. One function for the
# quote the cart shows and the order that charges, so the two cannot drift.
# ---------------------------------------------------------------------------

def price_basket(vendor, priced, own_stall=False):
    """`priced` is `[(product, qty, unit_vc, variant, unit_ngn), ...]`, the
    naira being what one unit is charged at after any discount or code. Returns a dict
    with the naira, the fee split by the stall's choice, and the coin totals
    a wallet actually moves. A stallholder taking their own stock pays nothing
    and owes no fee: a shirt off the table is a shirt off the table."""
    from decimal import Decimal
    from . import ledger as _ledger
    pct, flat = _ledger.platform_fee()
    items_vc = sum(unit_vc * qty for _, qty, unit_vc, _, _ in priced)
    items_ngn = sum((_ledger._ngn(ngn) * qty for _, qty, _, _, ngn in priced), Decimal('0'))
    fee_ngn = (Decimal('0') if own_stall
               else sum((_ledger.fee_for(ngn, qty, pct, flat) for _, qty, _, _, ngn in priced),
                        Decimal('0')))
    bearer = getattr(vendor, 'fee_bearer', 'vendor') or 'vendor'
    buyer_fee_ngn, seller_fee_ngn, buyer_fee_vc = _ledger.split_fee(
        fee_ngn, bearer == 'buyer', 'wallet')
    return {
        'items_vc': 0 if own_stall else items_vc,
        'items_ngn': items_ngn,
        'fee_ngn': _ledger._ngn(fee_ngn),
        'fee_pct': pct,
        'fee_flat_ngn': flat,
        'fee_bearer': bearer,
        'buyer_fee_ngn': buyer_fee_ngn,
        'buyer_fee_vc': buyer_fee_vc,
        'seller_fee_ngn': seller_fee_ngn,
        'buyer_pays_fee': buyer_fee_ngn > 0,
        'total_vc': 0 if own_stall else items_vc + buyer_fee_vc,
        'vendor_ngn': _ledger._ngn(items_ngn - seller_fee_ngn) if not own_stall else Decimal('0.00'),
    }


def _basket_payload(quote):
    return {k: (float(v) if hasattr(v, 'quantize') else v) for k, v in quote.items()}


@api_view(['POST'])
def quote_order(request, vendor_id):
    """What a basket would cost, before the PIN: the same items payload the
    order takes, the same pricing function, no charge. The cart shows the fee
    line from this rather than working the rule out itself."""
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error
    vendor = _vendor_by_ref(vendor_id)
    if vendor is None:
        return _error('Vendor not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if vendor.status == 'closed':
        return _error(f'{vendor.name} is closed.', 'VENDOR_CLOSED', status.HTTP_409_CONFLICT)
    if not vendor.is_open:
        return _error(f'{vendor.name} is not open yet.', 'VENDOR_PENDING', status.HTTP_409_CONFLICT)
    if not vendor.event.is_active:
        return _error('This event was cancelled.', 'EVENT_CANCELLED', status.HTTP_409_CONFLICT)
    items = request.data.get('items') or []
    if not isinstance(items, list) or not items:
        return _error('Add at least one item to your order.', 'VALIDATION_ERROR',
                      status.HTTP_400_BAD_REQUEST)
    priced = []
    for raw in items:
        if not isinstance(raw, dict):
            return _error('Malformed order item.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
        try:
            qty = max(1, int(raw.get('quantity', raw.get('qty', 1))))
        except (TypeError, ValueError):
            return _error('Quantity must be a number.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
        product = VendorProduct.objects.filter(
            id=raw.get('product_id') or raw.get('id'), vendor=vendor, is_active=True).first()
        if product is None:
            return _error('One of those products is no longer available.',
                          'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        priced.append([product, qty, None, str(raw.get('variant') or ''), None])
    promo, refusal = _shop_promo(vendor, request.data, sum(row[1] for row in priced))
    if refusal:
        return _error(refusal[1], refusal[0], status.HTTP_400_BAD_REQUEST)
    priced = _apply_prices(priced, promo)
    own_stall = bool(vendor.owner_id) and vendor.owner_id == user.user_id
    quote = _basket_payload(price_basket(vendor, priced, own_stall))
    quote['promo'] = ({'code': promo.code, 'kind': promo.kind, 'value': float(promo.value)}
                      if promo else None)
    quote['discount_ngn'] = float(_discount_ngn(priced))
    return _ok(quote, 'Quoted.')


def _shop_promo(vendor, data, quantity):
    """The shop code in the request, resolved, or (None, None) when there is
    none. A code that does not work is refused rather than silently dropped:
    a buyer who typed one expects the price it promised."""
    from . import promos as _promos
    code = str(data.get('promo_code') or '').strip()
    if not code:
        return None, None
    promo, why = _promos.resolve_shop(vendor, code, quantity)
    if promo is None:
        return None, (why, 'That code does not work here.')
    return promo, None


def _apply_prices(priced, promo):
    """Fill each line's unit naira and coins from the one pricing rule."""
    from . import shop as _shop
    out = []
    for product, qty, _, variant, _ in priced:
        unit = _shop.unit_ngn(product, promo)
        out.append((product, qty, _ngn_to_coins(unit), variant, unit))
    return out


def _discount_ngn(priced):
    """What discounts and the code took off the full price, in naira."""
    from decimal import Decimal
    return sum(((Decimal(p.price or 0) - ngn) * qty for p, qty, _, _, ngn in priced),
               Decimal('0')).quantize(Decimal('0.01'))


# ---------------------------------------------------------------------------
# POST /event/vendor/<vendor_id>/order/
# ---------------------------------------------------------------------------

class Refused(Exception):
    """A refusal raised from inside `transaction.atomic()`.

    `return` inside an atomic block COMMITS. Every refusal after the wallet
    debit in `create_order` therefore kept the money: the buyer was charged,
    the response said "Nothing has been taken from your wallet", and it was not
    true. Caught by a delivery test on 7 September 2026 - the buyer was 2 VC
    down after being told the order was refused.

    Raising instead of returning makes every refusal roll back BY
    CONSTRUCTION, rather than by whoever writes the next check remembering to
    put it above the debit.
    """

    def __init__(self, message, code, http_status=status.HTTP_400_BAD_REQUEST,
                 extra=None):
        super().__init__(message)
        self.response = _error(message, code, http_status, extra)


def _refuse(message, code, http_status=status.HTTP_400_BAD_REQUEST, extra=None):
    raise Refused(message, code, http_status, extra)


@api_view(['POST'])
def create_order(request, vendor_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    # ONE guard for the whole function. Three refusals sat above the old,
    # narrower try - vendor missing, stall closed, empty basket - and raised
    # into nothing, which turned three clean 400s into 500s. A guard that
    # covers only part of a function is a guard somebody will step outside.
    try:

        vendor = _vendor_by_ref(vendor_id)
        if vendor is None:
            _refuse('Vendor not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        if vendor.status == 'closed':
            _refuse(f'{vendor.name} is closed.', 'VENDOR_CLOSED', status.HTTP_409_CONFLICT)
        if not vendor.is_open:
            _refuse(f'{vendor.name} is not open yet.', 'VENDOR_PENDING', status.HTTP_409_CONFLICT)

        items = request.data.get('items') or []
        pin = request.data.get('pin')
        if not isinstance(items, list) or not items:
            _refuse('Add at least one item to your order.', 'VALIDATION_ERROR',
                    status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            if not hold_live(vendor.event):
                _refuse('This event was cancelled.', 'EVENT_CANCELLED', status.HTTP_409_CONFLICT)
            # The stall before any wallet, the order every cancel takes them
            # in. The carry below is read and written on this row.
            vendor = Vendor.objects.select_for_update().get(pk=vendor.pk)
            priced = []
            total_vc = 0
            for raw in items:
                if not isinstance(raw, dict):
                    _refuse('Malformed order item.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
                try:
                    qty = int(raw.get('quantity', raw.get('qty', 1)))
                except (TypeError, ValueError):
                    _refuse('Quantity must be a number.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
                if qty < 1:
                    _refuse('Quantity must be at least 1.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)

                product = VendorProduct.objects.select_for_update().filter(
                    id=raw.get('product_id') or raw.get('id'), vendor=vendor, is_active=True
                ).first()
                if product is None:
                    _refuse('One of those products is no longer available.',
                                  'NOT_FOUND', status.HTTP_404_NOT_FOUND)
                if product.stock < qty:
                    _refuse(f'Only {product.stock} × {product.name} left.',
                                  'INSUFFICIENT_STOCK', status.HTTP_409_CONFLICT,
                                  extra={'remaining': product.stock, 'name': product.name})

                # Which choice they asked for. Checked against what the product
                # actually offers, so an order cannot carry a size the stall does
                # not sell - the stallholder reads this while packing and has no
                # way to query it.
                variant = str(raw.get('variant') or '').strip()
                offered = product.variants or []
                if offered and not variant:
                    _refuse('Choose an option for %s.' % product.name,
                                  'VARIANT_REQUIRED', status.HTTP_400_BAD_REQUEST)
                if variant and variant not in offered:
                    _refuse('%s does not come in %s.' % (product.name, variant),
                                  'VARIANT_UNKNOWN', status.HTTP_400_BAD_REQUEST)

                priced.append([product, qty, None, variant, None])
            promo, refusal = _shop_promo(vendor, request.data, sum(row[1] for row in priced))
            if refusal:
                _refuse(refusal[1], refusal[0], status.HTTP_400_BAD_REQUEST)
            priced = _apply_prices(priced, promo)
            if (vendor.kind == Vendor.KIND_ORGANISER
                    and request.data.get('fulfilment') == 'deliver'):
                _refuse('Orders from %s are collected at the venue.' % vendor.name,
                        'PICKUP_ONLY', status.HTTP_409_CONFLICT)

            wallet = UserWallet.objects.select_for_update().filter(user=user).first()
            if wallet is None:
                _refuse('No wallet found for this account.', 'NO_WALLET', status.HTTP_400_BAD_REQUEST)

            # Taking your own stock costs nothing.
            #
            # The stall owner buying from their own stall was charged and, since
            # there is nobody to pay, the coins went nowhere - the same money
            # destruction as the missing credit below, in the one case where it is
            # hardest to notice. The order is still recorded and stock still moves,
            # because a shirt off the table is a shirt off the table.
            own_stall = bool(vendor.owner_id) and vendor.owner_id == user.user_id
            basket = price_basket(vendor, priced, own_stall)
            total_vc = basket['total_vc']

            if total_vc > 0:
                if not wallet.pin_hash:
                    _refuse('Set a wallet PIN before buying.', 'PIN_REQUIRED', status.HTTP_400_BAD_REQUEST)
                try:
                    wallets.check_pin(wallet, pin)
                except wallets.WalletError as exc:
                    # Returned, not raised: raising rolls the block back, and
                    # with it the count of wrong tries that locks the wallet.
                    # Nothing else has been written yet.
                    return _error(str(exc), exc.code, status.HTTP_400_BAD_REQUEST, exc.params)
                if wallet.wallet_balance < total_vc:
                    # The numbers ride with the code so the cart can offer a
                    # card for exactly the shortfall. See vent_auth/pay.py.
                    _refuse(
                        f'You need {total_vc} VC - your balance is {coins.label(wallet.wallet_balance)} VC.',
                        'INSUFFICIENT_BALANCE', status.HTTP_400_BAD_REQUEST,
                        extra={'needed_vc': total_vc, 'balance_vc': coins.as_json(wallet.wallet_balance)},
                    )
                wallet.wallet_balance -= total_vc
                wallet.save(update_fields=['wallet_balance'])
                Transaction.objects.create(
                    wallet=wallet, type='deduction', amount=-total_vc,
                    description=f'Order at {vendor.name}', status='completed',
                )

                # Pay the stall.
                #
                # This was missing entirely: the buyer was debited, a row was
                # written for them, and the money reached nobody. Every purchase
                # destroyed it. Nothing raised, because the order still succeeded
                # and the buyer's side of the books balanced on its own.
                #
                # Inside the same transaction as the debit, and under the same lock
                # discipline, so a crash between the two cannot take the money
                # without delivering it. Skipped when the buyer owns the stall -
                # moving coins from a wallet to itself is a no-op that would leave
                # two rows implying a sale to yourself.
                # `own_stall` has already zeroed the total, so reaching here means
                # a real buyer and a real seller.
                if vendor.owner_id:
                    seller_wallet = UserWallet.objects.select_for_update().filter(
                        user_id=vendor.owner_id).first()
                    if seller_wallet is None:
                        # Refusing is the honest answer. Taking the money and
                        # working out where to put it later is how a platform ends
                        # up owing somebody an amount nobody recorded.
                        _refuse(
                            f'{vendor.name} cannot be paid right now. Nothing has '
                            'been taken from your wallet.',
                            'SELLER_HAS_NO_WALLET', status.HTTP_409_CONFLICT)
                    # What the stall earned on this order, after the part of the
                    # fee it bears, in naira; paid into the wallet in whole
                    # coins as soon as the carry reaches them. 1,800 naira on a
                    # first order pays 1 coin and carries 800; the next 1,800
                    # pays 2 and carries 600. Nothing under a coin is lost.
                    from . import ledger as _ledger
                    unit = _ledger.ngn_per_coin()
                    carry = _ledger._ngn(vendor.carry_ngn) + basket['vendor_ngn']
                    paid_vc = _ledger._floor_vc(carry)
                    vendor.carry_ngn = _ledger._ngn(carry - paid_vc * unit)
                    vendor.save(update_fields=['carry_ngn'])
                    if paid_vc > 0:
                        seller_wallet.wallet_balance += paid_vc
                        seller_wallet.save(update_fields=['wallet_balance'])
                        Transaction.objects.create(
                            wallet=seller_wallet, type='receive', amount=paid_vc,
                            description=f'Sale at {vendor.name}', status='completed',
                        )
                else:
                    paid_vc = 0
            else:
                paid_vc = 0

            # How they want it. `collect` unless they said otherwise, because most
            # people at an event are walking to the table.
            fulfilment = 'deliver' if request.data.get('fulfilment') == 'deliver' else 'collect'
            delivery = request.data.get('delivery') or {}
            if fulfilment == 'deliver':
                if not isinstance(delivery, dict):
                    _refuse('Delivery details are missing.', 'VALIDATION_ERROR',
                                  status.HTTP_400_BAD_REQUEST)
                missing = [k for k in ('name', 'phone', 'address')
                           if not str(delivery.get(k) or '').strip()]
                if missing:
                    # Named, so the screen can point at the empty box rather than
                    # saying "something is wrong".
                    _refuse('A delivery needs a name, a phone number and an '
                                  'address.', 'DELIVERY_DETAILS_REQUIRED',
                                  status.HTTP_400_BAD_REQUEST, {'missing': missing})
                undeliverable = [p.name for p, _, _, _, _ in priced if not p.can_deliver]
                if undeliverable:
                    # A plate of hot food cannot be posted, and finding that out
                    # after paying is worse than being told now.
                    _refuse('%s cannot be delivered.' % ', '.join(undeliverable),
                                  'NOT_DELIVERABLE', status.HTTP_409_CONFLICT)

            order = VendorOrder.objects.create(
                vendor=vendor, buyer=user, code=_new_order_code(), total_vc=total_vc,
                items_ngn=basket['items_ngn'], fee_ngn=basket['fee_ngn'],
                fee_pct=basket['fee_pct'], fee_flat_ngn=basket['fee_flat_ngn'],
                fee_bearer=basket['fee_bearer'], buyer_fee_vc=basket['buyer_fee_vc'],
                vendor_ngn=basket['vendor_ngn'], vendor_paid_vc=paid_vc,
                fulfilment=fulfilment,
                delivery_name=str(delivery.get('name') or '')[:120] if fulfilment == 'deliver' else '',
                delivery_phone=str(delivery.get('phone') or '')[:40] if fulfilment == 'deliver' else '',
                delivery_address=str(delivery.get('address') or '') if fulfilment == 'deliver' else '',
                delivery_note=str(delivery.get('note') or '')[:200] if fulfilment == 'deliver' else '',
                promo=promo, discount_ngn=_discount_ngn(priced),
            )
            if promo is not None:
                from . import promos as _promos
                _promos.redeem(promo, sum(row[1] for row in priced))
            for product, qty, unit_vc, variant, _ in priced:
                VendorOrderItem.objects.create(order=order, product=product,
                                               quantity=qty, unit_vc=unit_vc,
                                               variant=variant)
                VendorProduct.objects.filter(id=product.id).update(
                    stock=F('stock') - qty, sold=F('sold') + qty,
                )

    except Refused as refusal:
        # Everything the transaction did is unwound, so a refusal after the
        # debit really does leave the money where it was.
        return refusal.response

    from . import shop as _shop
    _shop.alert_low_stock([p for p, _, _, _, _ in priced])
    try:
        from vent_auth.views_notifications import create_notification
        create_notification(
            user=user, category='event',
            title=f'Order {order.code} confirmed',
            body=f'{vendor.name} · {total_vc} VC',
            link='/events/vendor-shop',
            metadata={'vendor_id': vendor.id, 'order_code': order.code},
        )
        if vendor.owner_id and vendor.owner_id != user.user_id:
            create_notification(
                user=vendor.owner, category='event',
                title=f'New order at {vendor.name}',
                body=f'{order.code} · {total_vc} VC',
                link='/events/vendor-shop',
                metadata={'vendor_id': vendor.id, 'order_code': order.code},
            )
    except Exception:
        pass

    return Response(
        {'status': 'success',
         'data': {'order': serialize_order(request, order), 'wallet_balance': wallet.wallet_balance,
                  'new_balance': wallet.wallet_balance},
         'message': f'Order {order.code} placed.'},
        status=status.HTTP_201_CREATED,
    )


def serialize_order(request, order):
    return {
        'id': order.id,
        'code': order.code,
        'status': order.status,
        'total_vc': order.total_vc,
        # The money on it, in naira: what the items came to, the platform's
        # fee, the whole coins of it the buyer paid on top, and what the stall
        # kept. Stamped at the sale.
        'items_ngn': float(order.items_ngn),
        'fee_ngn': float(order.fee_ngn),
        'fee_pct': order.fee_pct,
        'fee_flat_ngn': float(order.fee_flat_ngn),
        'fee_bearer': order.fee_bearer,
        'buyer_fee_vc': order.buyer_fee_vc,
        'vendor_ngn': float(order.vendor_ngn),
        'vendor_paid_vc': order.vendor_paid_vc,
        'created_at': order.created_at,
        'collected_at': order.collected_at,
        'vendor': {'id': order.vendor_id, 'name': order.vendor.name, 'booth': order.vendor.booth or None,
                   'slug': order.vendor.slug, 'kind': order.vendor.kind},
        'buyer': order.buyer.username,
        # Where and when to collect, what the code took off, and whether the
        # buyer may still cancel under the shop's refund policy (inbox 550).
        'fulfilment': order.fulfilment,
        'pickup': {
            'location': order.vendor.pickup_location or order.vendor.booth or None,
            'opens_at': order.vendor.pickup_opens_at,
            'closes_at': order.vendor.pickup_closes_at,
        },
        'promo_code': order.promo.code if order.promo_id else None,
        'discount_ngn': float(order.discount_ngn),
        'refund_policy': order.vendor.refund_policy,
        'can_cancel': _cancel_refusal(order) is None,
        'cancel_refusal': (_cancel_refusal(order) or (None,))[0],
        'items': [
            {
                'product_id': i.product_id,
                'name': i.product.name,
                # The option chosen, so a receipt reads "Suya plate (Chicken)"
                # and not the product alone (the stall's own order list already
                # carried it; the buyer's did not, 18 September 2026).
                'variant': i.variant or None,
                'quantity': i.quantity,
                'unit_vc': i.unit_vc,
                'line_vc': i.unit_vc * i.quantity,
            }
            for i in order.items.select_related('product')
        ],
    }


# ---------------------------------------------------------------------------
# GET /event/vendor-orders/  - the buyer's own orders
# ---------------------------------------------------------------------------

@api_view(['GET'])
def my_vendor_orders(request):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    orders = (
        VendorOrder.objects.filter(buyer=user)
        .select_related('vendor')
        .prefetch_related('items__product')
    )
    return _ok(
        {'orders': [serialize_order(request, o) for o in orders], 'count': orders.count()},
        'Orders retrieved.',
    )


# ---------------------------------------------------------------------------
# GET  /event/vendor/<vendor_id>/orders/          - stall owner
# POST /event/vendor/order/<code>/collect/        - stall owner marks collected
# ---------------------------------------------------------------------------

@api_view(['GET'])
def vendor_orders(request, vendor_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    vendor = _vendor_by_ref(vendor_id)
    if vendor is None:
        return _error('Vendor not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if vendor.owner_id != user.user_id and not may_run_event(user, vendor.event):
        return _error('Only the stall owner or the event organizer can see these orders.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    orders = vendor.orders.select_related('vendor', 'buyer').prefetch_related('items__product')
    return _ok(
        {
            'orders': [serialize_order(request, o) for o in orders],
            'count': orders.count(),
            'revenue_vc': sum(o.total_vc for o in orders if o.status != 'cancelled'),
            # In naira: what the items came to, what the platform took, what
            # the stall kept, and what is waiting on the stall under a coin.
            'items_ngn': float(sum(o.items_ngn for o in orders if o.status != 'cancelled')),
            'fees_ngn': float(sum(o.fee_ngn for o in orders if o.status != 'cancelled')),
            'kept_ngn': float(sum(o.vendor_ngn for o in orders if o.status != 'cancelled')),
            'paid_vc': sum(o.vendor_paid_vc for o in orders if o.status != 'cancelled'),
            'carry_ngn': float(vendor.carry_ngn),
        },
        'Vendor orders retrieved.',
    )


@api_view(['POST'])
def collect_order(request, code):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    order = VendorOrder.objects.select_related('vendor', 'vendor__event').filter(code=code.upper()).first()
    if order is None:
        return _error('No order with that code.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    from . import shop as _shop
    if (_shop.stall_role(user, order.vendor) is None
            and not may_run_event(user, order.vendor.event)):
        return _error('Only the people running the stall can mark an order collected.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    closed = _shop.pickup_refusal(order.vendor)
    if closed and order.status not in ('collected', 'cancelled'):
        return _error(closed[1], closed[0], status.HTTP_409_CONFLICT)
    if order.status == 'collected':
        return _error('That order was already collected.', 'ALREADY_COLLECTED', status.HTTP_409_CONFLICT)
    if order.status == 'cancelled':
        return _error('That order was cancelled.', 'INVALID_ORDER', status.HTTP_409_CONFLICT)

    # Only if it is still what was read: a refund may have landed since.
    now = timezone.now()
    if not VendorOrder.objects.filter(pk=order.pk, status=order.status).update(
            status='collected', collected_at=now):
        return _error('That order has just changed. Look it up again.', 'ORDER_CHANGED',
                      status.HTTP_409_CONFLICT)
    order.status, order.collected_at = 'collected', now

    return _ok({'order': serialize_order(request, order)}, f'Order {order.code} collected.')


def _cancel_refusal(order):
    from . import shop as _shop
    return _shop.refund_refusal(order)


# ---------------------------------------------------------------------------
# POST /event/vendor/order/<code>/cancel/  - the buyer cancels within the policy
# ---------------------------------------------------------------------------

@api_view(['POST'])
def cancel_my_order(request, code):
    """The buyer cancels their own order and is refunded, when the shop's
    refund policy allows it (inbox 554: the organiser or the vendor decides).
    The stall's own cancel is unchanged; this is the buyer's door."""
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error
    from .views_vendor_shop import _refund_cancelled
    from . import shop as _shop
    with transaction.atomic():
        order = (VendorOrder.objects.select_for_update().select_related('vendor', 'vendor__event')
                 .filter(code=str(code).upper(), buyer=user).first())
        if order is None:
            return _error('No order of yours with that code.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        why = _shop.refund_refusal(order)
        if why:
            return _error(why[1], why[0], status.HTTP_409_CONFLICT)
        stall = Vendor.objects.select_for_update().get(pk=order.vendor_id)
        refused = _refund_cancelled(order, stall)
        if refused is not None:
            transaction.set_rollback(True)
            return refused
        order.status = 'cancelled'
        order.save(update_fields=['status'])
    for person in _shop._people(order.vendor):
        _shop._notify(person, 'Order %s cancelled' % order.code,
                      'The buyer cancelled and was refunded %s VC.' % order.total_vc,
                      {'vendor_id': order.vendor_id, 'order_code': order.code, 'kind': 'buyer_cancelled'})
    return _ok({'order': serialize_order(request, order)}, 'Order %s cancelled and refunded.' % order.code)

