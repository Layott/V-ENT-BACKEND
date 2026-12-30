"""Admins keep the exchange rates.

Rates decide what a price looks like to a reader in Accra or Nairobi, so they
sit with the other structural powers rather than with day-to-day moderation.

The normal path is automatic: the CBN's dollar every 15 minutes, plus the margin
set here, and every other currency worked out through it (`rates.py`). Typing a
rate pins that one currency until somebody presses "Follow the CBN rate".

Money still moves in naira. These numbers change what somebody reads, never
what they are charged.
"""
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .decorators import ROLE_PERMISSIONS, admin_role_required
from .models import Currency
from .views_admin import _log_action
from . import rates
from .rates import refresh_rates
from . import inputs

# Adding a currency or moving a rate changes what every reader sees a price as,
# which is a platform-shaping decision rather than a moderation one.
RATE_ADMIN_ROLES = ROLE_PERMISSIONS['manage_rates']


def _row(c):
    return {
        'code': c.code,
        'name': c.name,
        'symbol': c.symbol,
        'rate_from_ngn': str(c.rate_from_ngn),
        'rate_updated': c.rate_updated,
        'is_active': c.is_active,
        'sort_order': c.sort_order,
        'set_by_hand': c.set_by_hand,
        # Whether "Follow the CBN rate" has something to follow.
        'can_follow': c.code == 'USD' or c.per_usd is not None,
    }


def _ok(data, message='OK', http_status=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message},
                    status=http_status)


def _err(message, code, http_status=status.HTTP_400_BAD_REQUEST):
    return Response({'status': 'error', 'data': {}, 'message': message, 'code': code},
                    status=http_status)


@api_view(['GET'])
@admin_role_required(RATE_ADMIN_ROLES)
def admin_rates(request):
    """GET /auth/admin/rates/ - every currency and how fresh its rate is."""
    rows = Currency.objects.all()
    return _ok({
        'results': [_row(c) for c in rows],
        'count': rows.count(),
        'base': 'NGN',
        'dollar': rates.dollar_now(private=True),
    })


@api_view(['PATCH'])
@admin_role_required(RATE_ADMIN_ROLES)
def admin_rate_margin(request):
    """PATCH /auth/admin/rates/margin/ {margin_pct} - what is added to the CBN's dollar."""
    before = rates.margin_pct()
    try:
        pct = inputs.read_decimal(request.data, 'margin_pct', required=True,
                                  minimum=0, maximum=rates.MARGIN_MAX_PCT)
    except inputs.BadInput:
        return _err('The margin has to be a number from 0 to %d.' % rates.MARGIN_MAX_PCT,
                    'MARGIN_INVALID')
    rates.set_margin(pct)
    _log_action(request.admin_user, 'update_settings', 'DollarRate', 'margin',
                reason='exchange rate margin', metadata={'from': str(before), 'to': str(pct)})
    return _ok(rates.dollar_now(private=True), 'Margin saved.')


@api_view(['PATCH'])
@admin_role_required(RATE_ADMIN_ROLES)
def admin_rate_detail(request, code):
    """PATCH /auth/admin/rates/{code}/ - set a rate by hand, or retire a currency.

    A typed rate is pinned: the automatic reads leave it alone until
    `follow: true` hands the currency back to them.
    """
    currency = get_object_or_404(Currency, code=str(code).upper())
    updated = []

    if 'rate_from_ngn' in request.data:
        if currency.code == 'NGN':
            return _err('The naira is the base and is always 1.', 'BASE_RATE_FIXED')
        try:
            value = inputs.read_float(request.data, 'rate_from_ngn', required=True)
        except (TypeError, ValueError):
            return _err('The rate must be a number.', 'VALIDATION_FAILED')
        if value <= 0:
            return _err('A rate has to be more than zero.', 'VALIDATION_FAILED')
        currency.rate_from_ngn = value
        # Typed by hand counts as fresh: somebody looked at it just now.
        from django.utils import timezone

        currency.rate_updated = timezone.now()
        currency.set_by_hand = True
        updated += ['rate_from_ngn', 'rate_updated', 'set_by_hand']
    elif inputs.read_bool(request.data, 'follow'):
        if currency.code != 'USD' and currency.per_usd is None:
            return _err('There is no automatic rate for this currency yet.', 'RATE_NOT_AUTOMATIC')
        currency.set_by_hand = False
        updated.append('set_by_hand')

    if 'is_active' in request.data:
        if currency.code == 'NGN':
            return _err('The naira cannot be switched off.', 'BASE_CURRENCY_REQUIRED')
        currency.is_active = str(request.data.get('is_active')).lower() in ('1', 'true', 'yes')
        updated.append('is_active')

    if 'sort_order' in request.data:
        try:
            currency.sort_order = inputs.read_int(request.data, 'sort_order', default=0)
        except (TypeError, ValueError):
            return _err('sort_order must be a number.', 'VALIDATION_FAILED')
        updated.append('sort_order')

    if not updated:
        return _err('Nothing to change.', 'NO_FIELDS_TO_UPDATE')

    currency.save(update_fields=updated)
    if 'set_by_hand' in updated and not currency.set_by_hand:
        rates.apply()
        currency.refresh_from_db()
    return _ok(_row(currency), 'Rate updated.')


@api_view(['POST'])
@admin_role_required(RATE_ADMIN_ROLES)
def admin_refresh_rates(request):
    """POST /auth/admin/rates/refresh/ - read the CBN and the feed now.

    A failure leaves every existing rate exactly as it was. Stale figures make a
    guide slightly wrong; blank ones would make prices unreadable.
    """
    updated, skipped, error = refresh_rates()
    cbn_error = rates.read_cbn()

    if error or cbn_error:
        # The one that answered has been used; say which one did not. Why it did
        # not is in the log, never on the screen.
        if cbn_error:
            return _err('The Central Bank of Nigeria could not be read. The last rate is still in use.',
                        'CBN_UNAVAILABLE', status.HTTP_502_BAD_GATEWAY)
        return _err('The rates service could not be reached. The rates already here have been left alone.',
                    'RATES_FEED_UNAVAILABLE', status.HTTP_502_BAD_GATEWAY)

    rows = Currency.objects.all()
    return _ok({
        'updated': updated,
        'skipped': skipped,
        'results': [_row(c) for c in rows],
        'dollar': rates.dollar_now(private=True),
    }, 'Updated %d rates.' % updated)
