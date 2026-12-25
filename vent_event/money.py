"""Event money: what currency an event's ticket prices are in, and how a price
in it becomes the naira the till works in (inbox 642).

CEO, 7 December 2026, after a Glasgow promoter asked to sell GBP 10 tickets:
"Next I'd build a GBP price on events - build this".

## What `Event.currency` means

Before 7 December it was a label: the prices were naira whatever it said, and
an organiser who chose GBP and typed 10 was refused as "not whole coins". Now
it is **the currency the prices are set in and charged in**.

* `NGN`, the default: exactly as before. Prices are naira, whole VENT COINS,
  paid from a wallet or by card.
* Anything else has to be a currency the Flutterwave account has proven
  (`flutterwave_currency.enabled()`, recorded by `manage.py flw_currencies`).
  Prices are kept in that currency to its smallest step, at least the
  gateway's minimum unless free, and the buyer pays exactly that, by card.

Behind the till everything stays naira, as it always was: the quote converts
the price once, at Flutterwave's own rate (the rate the charge is made at), and
the ledger, the fee, the organiser's take and refunds work in that naira. The
price in its own currency is kept on the ticket and on the charge, so paying
an organiser in pounds later reads pounds rather than reconstructing them.

Every screen and every door asks this module. Nothing else decides which
currencies an event may use or what a valid price in one looks like.
"""
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation

from rest_framework import status
from rest_framework.response import Response

NGN = 'NGN'

#: A price in a non-naira currency with more precision than the currency has.
CODE_PRECISION = 'PRICE_TOO_PRECISE'
#: A price under what the gateway will charge in that currency.
CODE_MINIMUM = 'PRICE_BELOW_MINIMUM'
#: A negative price, or something that is not a number.
CODE_INVALID = 'PRICE_INVALID'
#: A currency the account cannot charge in.
CODE_CURRENCY = 'CURRENCY_NOT_CHARGEABLE'
#: The wallet door, asked for a paid ticket on an event priced in another currency.
CODE_PAY_BY_CARD = 'PAY_IN_EVENT_CURRENCY'


def _fx():
    from vent_auth import flutterwave_currency
    return flutterwave_currency


def code_of(value):
    """A currency code, upper case, NGN when empty."""
    return (str(value or '').strip().upper() or NGN)[:3]


def currency_of(event):
    """The currency this event's prices are in."""
    return code_of(getattr(event, 'currency', None))


def is_foreign(event_or_code):
    """True when the prices are in something other than naira."""
    code = event_or_code if isinstance(event_or_code, str) else currency_of(event_or_code)
    return code_of(code) != NGN


def step(code):
    """The smallest amount a price in `code` moves by."""
    code = code_of(code)
    if code == NGN:
        return Decimal('0.01')
    return Decimal('1') if code in _fx().WHOLE_UNITS else Decimal('0.01')


def minimum(code):
    """The least a paid price in `code` may be: the gateway's floor."""
    code = code_of(code)
    if code == NGN:
        return Decimal('0')
    return _fx().MINIMUM.get(code, step(code))


def chargeable():
    """The currencies an organiser may price an event in, naira first, with
    their names. Only what the live account has proven: offering one the
    gateway then refuses would leave an event nobody can pay for."""
    fx = _fx()
    out = []
    for code in fx.enabled():
        label = 'Nigerian naira' if code == NGN else fx.CURRENCIES.get(code, {}).get('label', code)
        out.append({'code': code, 'label': label, 'step': str(step(code)),
                    'minimum': str(minimum(code))})
    return out


def may_price_in(code):
    """Whether an event may be priced in `code` on this platform today."""
    code = code_of(code)
    return code == NGN or code in _fx().enabled()


def rate(code):
    """Naira per one unit of `code`, Flutterwave's own figure (cached ten
    minutes by flutterwave_currency). Raises CurrencyError RATE_UNAVAILABLE
    when it cannot be asked, so nobody is quoted a guessed price."""
    code = code_of(code)
    if code == NGN:
        return Decimal('1')
    fx = _fx()
    from vent_auth import flutterwave
    try:
        return fx.rate(code)
    except fx.CurrencyError:
        raise
    except (flutterwave.Unreachable, flutterwave.Refused):
        raise fx.CurrencyError('RATE_UNAVAILABLE', 'No rate for %s just now.' % code) from None


def to_ngn(amount, per_unit):
    """`amount` in a currency worth `per_unit` naira each, as naira."""
    value = Decimal(str(amount or 0)) * Decimal(str(per_unit))
    return value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def from_ngn(amount_ngn, per_unit, code):
    """`amount_ngn` in `code`, rounded UP to the currency's step so what is
    charged never falls short of the naira it stands for."""
    per_unit = Decimal(str(per_unit))
    if per_unit <= 0:
        return Decimal('0')
    raw = Decimal(str(amount_ngn or 0)) / per_unit
    return raw.quantize(step(code), rounding=ROUND_UP)


def local(amount, code):
    """A price in `code` at that currency's precision (halves rounded up)."""
    return Decimal(str(amount or 0)).quantize(step(code), rounding=ROUND_HALF_UP)


def price_problem(code, value):
    """`None` when `value` is a price an event in `code` may carry, else
    `(error_code, message, data)`. Zero is always allowed: it means free."""
    code = code_of(code)
    if value in (None, ''):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return CODE_INVALID, 'The price has to be a number.', {}
    if amount < 0:
        return CODE_INVALID, 'A price cannot be negative.', {}
    if code == NGN:
        from .pricing import nearest, whole_coins, CODE
        ok, why = whole_coins(amount)
        return None if ok else (CODE, why, nearest(amount))
    if amount == 0:
        return None
    unit = step(code)
    if amount != amount.quantize(unit, rounding=ROUND_HALF_UP):
        return (CODE_PRECISION,
                'A price in %s goes to %s at most.' % (code, 'whole units' if unit == 1 else 'the hundredth'),
                {'currency': code, 'step': str(unit)})
    least = minimum(code)
    if amount < least:
        return (CODE_MINIMUM,
                'The least a card can be charged in %s is %s.' % (code, least),
                {'currency': code, 'minimum': str(least)})
    return None


def refuse_price(code, value, field=None, prefix=''):
    """The refusal as a Response, or None when the price is fine. Every door a
    ticket price comes through calls this, so each currency is refused with the
    same code and the same fields wherever it is typed."""
    problem = price_problem(code, value)
    if problem is None:
        return None
    error_code, why, data = problem
    body = {'status': 'error', 'data': data,
            'message': (prefix + ': ' + why) if prefix else why, 'code': error_code}
    if field:
        body['field'] = field
    return Response(body, status=status.HTTP_400_BAD_REQUEST)


def refuse_currency(code, field='currency'):
    """The refusal for a currency the account cannot charge, or None."""
    if may_price_in(code):
        return None
    return Response({
        'status': 'error', 'code': CODE_CURRENCY, 'field': field,
        'message': 'Ticket prices cannot be set in %s here yet. Choose one of the '
                   'currencies listed.' % code_of(code),
        'data': {'currencies': chargeable()},
    }, status=status.HTTP_400_BAD_REQUEST)


def convert_price(value, from_code, to_code, per_from=None, per_to=None):
    """A tier price moved from one currency to another at today's rates, for
    an organiser changing the event's currency. Naira lands on whole coins and
    anything else on its own step, both rounded UP (and up to the gateway's
    minimum) so a converted price is always one the new currency can charge."""
    if value is None:
        return None
    from_code, to_code = code_of(from_code), code_of(to_code)
    amount = Decimal(str(value))
    if amount <= 0 or from_code == to_code:
        return amount
    per_from = Decimal(str(per_from if per_from is not None else rate(from_code)))
    per_to = Decimal(str(per_to if per_to is not None else rate(to_code)))
    as_ngn = amount * per_from
    if to_code == NGN:
        from .pricing import ngn_per_coin
        coin = Decimal(ngn_per_coin())
        return ((as_ngn / coin).quantize(Decimal('1'), rounding=ROUND_UP) * coin)
    converted = from_ngn(as_ngn, per_to, to_code)
    return max(converted, minimum(to_code))


def tier_ngn(event, amount):
    """`amount` (a tier price in the event's currency) in naira now, or None
    when the rate cannot be asked. For screens that show a naira figure beside
    a foreign price; never for a charge, which goes through `ledger.quote`."""
    code = currency_of(event)
    if amount is None:
        return None
    if code == NGN:
        return Decimal(str(amount))
    try:
        return to_ngn(amount, rate(code))
    except _fx().CurrencyError:
        return None
