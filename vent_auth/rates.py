"""Keeping the exchange rates honest. The one owner of every figure in them.

The rates were seeded by hand and go stale the day they are written: the seeded
cedi rate was 0.0098 when the real one was 0.00827, which is a 15 per cent error
on every price a Ghanaian reader was shown.

Two sources (CEO, 30 December 2026, inbox 761: the CBN rate plus a margin):

* **The dollar** is the Central Bank of Nigeria's official rate of the day
  (`cbn.py`), read every 15 minutes, plus the margin an admin sets.
* **Every other currency** is worked out through that dollar, because the CBN
  prices only a few of the ones V-ENT shows. How many cedis a dollar buys comes
  from a published feed once a night:

    https://open.er-api.com/v6/latest/NGN   - no key, no account, daily updates

Nothing about V-ENT is sent to either. Each is a GET for public numbers.

**Both are allowed to fail.** A read that fails leaves the existing rates
exactly as they were and says so. Rates are display-only - money moves in naira,
and a foreign card is charged at Flutterwave's own quote - so a stale rate makes
a guide slightly wrong, while a blank one would make prices unreadable. Never
trade the second for the first.
"""
import json
import logging
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from . import cbn

logger = logging.getLogger(__name__)

FEED_URL = 'https://open.er-api.com/v6/latest/NGN'
TIMEOUT_SECONDS = 20

# A rate outside this range is not a currency move, it is a broken response or a
# base-currency change at the far end. Refuse it rather than write nonsense over
# figures somebody is reading prices from.
MIN_RATE = Decimal('0.0000001')
MAX_RATE = Decimal('100000')

#: A CBN day further than this from the last one used waits until the next day
#: agrees with it, so one slipped decimal never reaches a price.
JUMP_PCT = 20
#: Business days with no newer CBN rate before the admins are told, once.
STALE_AFTER_DAYS = 2
MARGIN_MAX_PCT = 100
HELD_DAYS = 40

_EIGHT = Decimal('0.00000001')


def fetch_rates(url=FEED_URL, timeout=TIMEOUT_SECONDS):
    """The feed's NGN table, or (None, reason).

    Returns (rates_dict, None) on success, where the dict maps currency code to
    how many of it one naira buys.
    """
    request = urllib.request.Request(url, headers={'User-Agent': 'V-ENT/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return None, 'The rates service answered %s.' % response.status
            payload = json.loads(response.read().decode('utf-8'))
    except urllib.error.URLError as exc:
        return None, 'Could not reach the rates service: %s' % exc.reason
    except (ValueError, TimeoutError) as exc:
        return None, 'The rates service sent something unreadable: %s' % exc

    if payload.get('result') != 'success':
        return None, 'The rates service reported: %s' % payload.get('result')

    if payload.get('base_code') != 'NGN':
        # Everything here is stored against the naira. A feed answering in some
        # other base would be silently wrong rather than obviously wrong.
        return None, 'The rates service answered in %s, not NGN.' % payload.get('base_code')

    rates = payload.get('rates') or {}
    if not rates:
        return None, 'The rates service sent no rates.'

    return rates, None


def _near(a, b):
    return abs(a - b) * 100 <= b * JUMP_PCT


def in_use():
    """(the DollarRate prices are worked out from or None, [days held back])."""
    from .models import DollarRate

    used, waiting, before = None, [], None
    newest = list(DollarRate.objects.filter(source='cbn').order_by('-day')[:HELD_DAYS])
    for row in reversed(newest):
        if used is None or _near(row.naira, used.naira) or _near(row.naira, before.naira):
            used, waiting = row, []
        else:
            waiting.append(row)
        before = row
    if used is None:
        used = DollarRate.objects.filter(source='feed').first()
    return used, waiting


def margin_pct():
    """The percent added to the dollar, as an admin set it."""
    from .models import AdminSetting

    return Decimal(str(AdminSetting.load().merged()['exchange_rates']['margin_pct']))


def set_margin(pct):
    """Store the margin and work every rate out again with it."""
    from .models import AdminSetting

    with transaction.atomic():
        AdminSetting.put('exchange_rates', margin_pct=float(pct))
        apply()


def with_margin(naira, pct):
    return (naira * (100 + pct) / 100).quantize(Decimal('0.0001'))


def apply():
    """Work out every currency from the dollar in use. Returns how many.

    A currency an admin set by hand is left alone, and so is one the feed has
    never priced. A rate is as fresh as the older of the two figures in it.
    """
    from .models import Currency

    dollar, _waiting = in_use()
    if dollar is None:
        return 0
    cost = with_margin(dollar.naira, margin_pct())
    done = 0
    for currency in Currency.objects.exclude(code='NGN').filter(set_by_hand=False):
        if currency.code == 'USD':
            per_usd, fresh = Decimal(1), dollar.checked_at
        elif currency.per_usd is None:
            continue
        else:
            per_usd, fresh = currency.per_usd, min(dollar.checked_at, currency.per_usd_at)
        # The filter again in the write: an admin may type a rate meanwhile.
        done += Currency.objects.filter(pk=currency.pk, set_by_hand=False).update(
            rate_from_ngn=(per_usd / cost).quantize(_EIGHT), rate_updated=fresh)
    return done


def refresh_rates(url=FEED_URL, timeout=TIMEOUT_SECONDS):
    """Read the feed: what a dollar buys in every currency we show.

    Returns (updated_count, skipped, error). `error` is None on success; when it
    is set nothing was written at all.
    """
    from .models import Currency, DollarRate

    rates, error = fetch_rates(url, timeout)
    if error:
        logger.warning('Rate refresh failed: %s', error)
        return 0, [], error

    def value_of(code):
        try:
            value = Decimal(str(rates.get(code)))
        except InvalidOperation:
            return None
        return value if value.is_finite() else None

    usd = value_of('USD')
    naira = (1 / usd).quantize(Decimal('0.0001')) if usd and usd > 0 else None
    if naira is None or not cbn.RATE_MIN <= naira <= cbn.RATE_MAX:
        return 0, [], 'The rates service sent no dollar rate that makes sense.'

    skipped = []
    now = timezone.now()
    with transaction.atomic():
        for currency in Currency.objects.exclude(code__in=('NGN', 'USD')):
            if rates.get(currency.code) is None:
                skipped.append('%s (not in the feed)' % currency.code)
                continue
            value = value_of(currency.code)
            if value is None:
                skipped.append('%s (unreadable rate)' % currency.code)
                continue
            if not (MIN_RATE <= value <= MAX_RATE):
                skipped.append('%s (rate out of range: %s)' % (currency.code, value))
                continue
            Currency.objects.filter(pk=currency.pk).update(
                per_usd=(value / usd).quantize(_EIGHT), per_usd_at=now)
        # One row, moved along: only used until the CBN has been read.
        feed = DollarRate.objects.filter(source='feed').first() or DollarRate(source='feed')
        feed.day, feed.naira, feed.checked_at = timezone.localdate(), naira, now
        feed.save()
        updated = apply()
    return updated, skipped, None


def read_cbn():
    """Read the CBN and move every price that follows it.

    Returns the reason it could not be read, or None. A failed read changes
    nothing; the admins hear about it only when the rate has gone stale.
    """
    from .models import DollarRate

    error = None
    try:
        days = cbn.fetch()
    except cbn.CbnError as exc:
        error, days = str(exc), {}
        logger.warning('CBN rate not read: %s (%r)', error, exc.__cause__)
    if days:
        now = timezone.now()
        with transaction.atomic():
            for day, naira in days.items():
                # A day the CBN revised takes its new figure.
                DollarRate.objects.update_or_create(
                    source='cbn', day=day, defaults={'naira': naira, 'checked_at': now})
            apply()
    _warn_admins()
    return error


def business_days_missed(day, today):
    """Weekdays after `day` and before `today`."""
    return sum(1 for n in range(1, (today - day).days)
               if (day + timedelta(days=n)).weekday() < 5)


def _warn_admins():
    """Tell whoever keeps the rates, once per day's figure, that it is old or held."""
    from .decorators import ROLE_PERMISSIONS
    from .models import DollarRate, Users
    from .views_notifications import create_notification

    dollar, waiting = in_use()
    if dollar is None or dollar.source != 'cbn':
        return
    notes = []
    if business_days_missed(dollar.day, timezone.localdate()) >= STALE_AFTER_DAYS:
        notes.append((dollar, 'No new dollar rate from the CBN',
                      'Prices in other currencies still use the CBN rate of %s (N%s for $1). '
                      'Check the Exchange rates page.' % (dollar.day, dollar.naira)))
    for row in waiting:
        notes.append((row, 'A CBN dollar rate is being held',
                      'The CBN rate of %s (N%s for $1) is more than %d%% away from the one in use '
                      '(N%s). Prices stay as they are until the next day agrees with it.'
                      % (row.day, row.naira, JUMP_PCT, dollar.naira)))
    for row, title, body in notes:
        # The write decides who tells them, so two reads at once tell them once.
        if not DollarRate.objects.filter(pk=row.pk, warned_at=None).update(warned_at=timezone.now()):
            continue
        for admin in Users.objects.filter(is_staff=True, is_active=True,
                                          admin_role__in=ROLE_PERMISSIONS['manage_rates']):
            create_notification(admin, 'system', title, body, link='/admin/rates')


def dollar_now(private=False):
    """The dollar behind the prices, for a screen. `private` adds the admin's figures."""
    dollar, waiting = in_use()
    pct = margin_pct()
    if dollar is None:
        out = {'source': None, 'day': None, 'has_margin': pct > 0}
    else:
        out = {'source': dollar.source, 'day': dollar.day, 'has_margin': pct > 0}
    if private:
        out.update({
            'margin_pct': str(pct.normalize().__format__('f')),
            'naira': str(dollar.naira) if dollar else None,
            'naira_with_margin': str(with_margin(dollar.naira, pct)) if dollar else None,
            'checked_at': dollar.checked_at if dollar else None,
            'waiting': [{'day': r.day, 'naira': str(r.naira)} for r in waiting],
        })
    return out
