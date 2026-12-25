"""The one owner of a tournament's invite code (inbox 742).

A code, and the join link that is the code on the end of the tournament's
address: its state, finding it, making and changing it, spending a use and
giving one back. The organiser's list (views_access), the join endpoint, the
claim on a named slot (slot_claims) and the admin listing all ask here.
"""
import re
import secrets
import string
from urllib.parse import quote

from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from vent_auth import inputs

from .models import TournamentInvite

# No I, O, 0 or 1. These get read off a phone screen and typed by somebody in a
# hurry, and those four are the pairs that get mistyped.
ALPHABET = ''.join(c for c in string.ascii_uppercase + string.digits
                   if c not in 'IO01')

#: What a code may be made of: it is the end of an address and gets typed.
SHAPE = re.compile(r'[A-Za-z0-9_-]+')

OPEN, NOT_YET, OVER, SPENT = 'open', 'not_yet', 'over', 'spent'

#: The most uses one code may be given.
MAX_USES = 1_000_000
CODE_LENGTH = TournamentInvite._meta.get_field('code').max_length


class InviteError(Exception):
    """A refusal the screen translates by `code`."""

    def __init__(self, code, message, http=400, data=None):
        super().__init__(code)
        self.code = code
        self.message = message
        self.http = http
        self.data = data or {}


def new_code(length=8):
    return ''.join(secrets.choice(ALPHABET) for _ in range(length))


def state(invite, now=None):
    """'open', 'not_yet', 'over' or 'spent'."""
    now = now or timezone.now()
    if invite.closes_at is not None and invite.closes_at <= now:
        return OVER
    if invite.opens_at is not None and invite.opens_at > now:
        return NOT_YET
    if invite.spent:
        return SPENT
    return OPEN


def find(tournament, given):
    """The tournament's invite this code names, whatever its state, or None."""
    given = str(given or '').strip()
    if not given:
        return None
    return TournamentInvite.objects.filter(
        tournament=tournament, code__iexact=given).first()


def refusal(invite, now=None):
    """Why this code does not open the door now, or None when it does."""
    if invite is None:
        return InviteError(
            'INVITE_REQUIRED',
            'This tournament is invitation only. Enter the code the organizer sent you.', 403)
    now_state = state(invite, now)
    if now_state == OVER:
        return InviteError('INVITE_OVER', 'This link has closed.', 403,
                           {'closes_at': invite.closes_at})
    if now_state == NOT_YET:
        return InviteError('INVITE_NOT_OPEN', 'This link is not open yet.', 403,
                           {'opens_at': invite.opens_at})
    if now_state == SPENT:
        return InviteError('INVITE_SPENT', 'This code has been used up.', 403)
    return None


def spend(invite, now=None):
    """Count one use, only if the code is still open as the database has it now.

    One conditional update, so two people at once cannot both take the last
    use. Call it inside the transaction that writes what the use pays for.
    """
    now = now or timezone.now()
    return TournamentInvite.objects.filter(
        Q(opens_at__isnull=True) | Q(opens_at__lte=now),
        Q(closes_at__isnull=True) | Q(closes_at__gt=now),
        pk=invite.pk, used_count__lt=F('max_uses'),
    ).update(used_count=F('used_count') + 1) == 1


def give_back(invite_id):
    """Return one use, when what it was counted for did not happen."""
    if invite_id:
        TournamentInvite.objects.filter(pk=invite_id, used_count__gt=0).update(
            used_count=F('used_count') - 1)


def path(tournament, code):
    return '/tournaments/%s/join/%s' % (
        tournament.slug or tournament.pk, quote(code, safe=''))


def row(invite, base_url=''):
    """The one shape of a code, everywhere it is listed."""
    return {
        'id': invite.pk,
        'code': invite.code,
        'label': invite.label,
        'max_uses': invite.max_uses,
        'used_count': invite.used_count,
        'spent': invite.spent,
        'opens_at': invite.opens_at,
        'closes_at': invite.closes_at,
        'lets_claim': invite.lets_claim,
        'approve_claims': invite.approve_claims,
        'state': state(invite),
        'path': path(invite.tournament, invite.code),
        # Kept for old callers: the code on the end of the address they sent.
        'url': ('%s?invite=%s' % (base_url, invite.code)) if base_url else None,
    }


# ------------------------------------------------------------ making, changing

def _instant(data, key):
    raw = data.get(key)
    if raw is None or raw == '':
        return None
    try:
        value = parse_datetime(raw.strip()) if isinstance(raw, str) else None
    except ValueError:
        value = None
    if value is None or timezone.is_naive(value):
        raise InviteError('INVITE_TIME_INVALID', 'That is not a date and time.')
    return value


def read_terms(data):
    """The terms this request carries. A key left out is left out; null clears
    a time. `max_uses` comes back as sent, for the caller's own floor."""
    terms = {}
    for key in ('opens_at', 'closes_at'):
        if key in data:
            terms[key] = _instant(data, key)
    for key in ('lets_claim', 'approve_claims'):
        if key in data:
            terms[key] = inputs.read_bool(data, key, default=key == 'approve_claims')
    if 'label' in data:
        terms['label'] = inputs.read_text(
            data, 'label', max_length=inputs.LONGEST_TEXT)[:120]
    try:
        max_uses = inputs.read_int(data, 'max_uses', maximum=MAX_USES)
    except (TypeError, ValueError):
        raise InviteError('INVALID_NUMBER', 'Uses has to be a whole number.') from None
    if max_uses is not None:
        terms['max_uses'] = max_uses
    return terms


def check_times(opens_at, closes_at, closes_given, now=None):
    if opens_at is not None and closes_at is not None and closes_at <= opens_at:
        raise InviteError('INVITE_TIMES_WRONG', 'It has to close after it opens.')
    if closes_given and closes_at is not None and closes_at <= (now or timezone.now()):
        raise InviteError('INVITE_TIME_PAST', 'That closing time has already gone.')


def change(invite, data):
    """Change any of one code's terms."""
    terms = read_terms(data)
    check_times(terms.get('opens_at', invite.opens_at),
                terms.get('closes_at', invite.closes_at), 'closes_at' in terms)
    wanted = terms.get('max_uses')
    if wanted is not None and wanted < max(1, invite.used_count):
        raise InviteError('INVITE_USES_TOO_FEW',
                          'It has already been used more times than that.', 400,
                          {'used_count': invite.used_count})
    if terms:
        for key, value in terms.items():
            setattr(invite, key, value)
        # Named fields only: `used_count` moves under its own conditional
        # update and a save here must not write a stale count back over it.
        invite.save(update_fields=list(terms))
    invite.refresh_from_db()
    return invite


def remove(invite):
    """Delete an unused code. A used one is the record of how somebody got in."""
    if not TournamentInvite.objects.filter(pk=invite.pk, used_count=0).delete()[0]:
        raise InviteError('INVITE_USED', 'Somebody has used this code, so it stays.', 409)
