"""Rate limiting for endpoints that answer without a key or a session.

The partner API already limits per key (`vent_partners/auth.py`), because every
request there carries one. The endpoints that do not are the problem: the SSO
consent screen has to draw a partner's name before anybody has signed in, so it
answers `AllowAny` - and in doing so it confirms whether a `client_id` exists.
Left unlimited that is an enumeration tool with no cost attached.

Counting in the cache rather than the database, for the same reason the partner
limiter does: a rate limit that writes a row per request is its own denial of
service.

The deliberate choice here is that **a cache outage opens the door rather than
closing it**. A limiter that fails shut turns one broken Redis into a site-wide
outage, and the thing being protected is enumeration of public client ids, not
anybody's money.
"""
import functools
import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from . import security_log

logger = logging.getLogger(__name__)


def client_ip(request):
    """The caller's address, trusting the first hop of X-Forwarded-For.

    nginx sets the header in front of this, and since 12 November 2026 (inbox
    597) it sets it to the caller's own address, never to a chain the caller
    began: only the box itself (the Next server forwarding a sign-in) may hand
    on a chain, whose first entry is then the person signing in. Before that,
    nginx appended to whatever the caller sent, so a visitor could choose the
    first entry and with it the address their sign-in limit was counted on.
    See $vent_forwarded_for in deploy/nginx-limits.conf.
    """
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        first = forwarded.split(',')[0].strip()
        if first:
            return first[:45]          # an IPv6 address is at most 45 characters
    return (request.META.get('REMOTE_ADDR') or 'unknown')[:45]


def too_many(request, name, per_minute, *, extra=''):
    """True when this caller has already had its minute's worth of `name`.

    `extra` narrows the bucket further - pass a client_id and one noisy partner
    cannot spend everybody else's allowance.
    """
    minute = timezone.now().strftime('%Y%m%d%H%M')
    key = 'throttle:%s:%s:%s:%s' % (name, client_ip(request), extra, minute)
    try:
        cache.get_or_set(key, 0, timeout=120)
        used = cache.incr(key)
    except ValueError:
        # The entry expired between get_or_set and incr. Rare, and one request
        # slipping through a boundary is not worth a lock.
        cache.set(key, 1, timeout=120)
        used = 1
    except Exception:
        logger.warning('rate limiting unavailable for %s', name, exc_info=True)
        return False
    return used > max(1, per_minute)


def over_limit(request, name, per_minute, *, extra=''):
    """The 429 for a caller past this minute's allowance, else None. For a door
    that counts by person (`extra`): a venue's players share one address."""
    if not getattr(settings, 'AUTH_THROTTLE_ENABLED', True) \
            or not too_many(request, name, per_minute, extra=extra):
        return None
    security_log.refused('rate_limited', request, door=name)
    return Response(
        {'status': 'error', 'code': 'TOO_MANY_ATTEMPTS',
         'message': 'Too many attempts. Wait a minute and try again.',
         'retry_after_seconds': 60},
        status=status.HTTP_429_TOO_MANY_REQUESTS,
        headers={'Retry-After': '60'})


def limited(name, per_minute):
    """Refuse the caller's (per_minute + 1)th request in a minute with 429.

    Owner rule R59 (17 September 2026): login, signup, OTP, reset and token
    endpoints sit behind a limiter. nginx already holds the `auth` zone at
    5 requests a minute in front of login, signup and forgot-password on
    production; this is the same promise made by the handler itself, so it
    holds on a box with no nginx, covers the endpoints the nginx regex does
    not (resend a link, send a code, confirm 2FA), and can be proven from a
    test. The allowances here are looser than nginx's on purpose: in
    production nginx answers first, and this is the floor under it.

    Off under the test runner (`AUTH_THROTTLE_ENABLED`), because the cache
    outlives a test and a suite that signs in two hundred times in a minute
    would be refused by its own limiter. `tests_throttle` switches it on.

    Goes UNDER `@api_view`, so it sees DRF's request.
    """
    def decorate(view):
        @functools.wraps(view)
        def guarded(request, *args, **kwargs):
            refused = over_limit(request, name, per_minute)
            return refused if refused is not None else view(request, *args, **kwargs)
        return guarded
    return decorate
