"""Accounts for players who are entered by somebody else and have never signed in.

An organiser filling a bracket from a registration export (the Challengers Cup,
December 2026: 64 players registered on another app) has names, gamer tags and
sometimes an email, and no V-ENT accounts. Every entrant on V-ENT is a person
with an account, because that is what the bracket, the stats, the graphics and
the payouts read. So the person gets an account now, with no password, and
takes it over later.

This is the one place such an account is made. The roster command made them
with `email=''`, and `Users.email` is unique, so the second one in a run
failed. Here a player with no email gets an address under `.invalid` (RFC 2606:
reserved, never resolves, so nothing is ever delivered to it or bounced back),
unique per account.

Taking it over: when the import carried a real email, the player uses "forgot
password" with that address and sets one. With no email there is nothing to
prove ownership with, and the organiser can add the address later.
"""
import re
import secrets

from django.db import IntegrityError, transaction

from .models import Users

#: The reserved suffix every address made here ends in.
NO_MAIL_DOMAIN = 'players.invalid'
HANDLE_MAX = 30


def handle_from(text):
    """A username out of whatever the export called the player.

    Letters, digits, dot, dash and underscore, the way usernames are written on
    this site; anything else becomes an underscore and runs collapse."""
    raw = re.sub(r'[^A-Za-z0-9._-]+', '_', str(text or '').strip()).strip('._-')
    raw = re.sub(r'_+', '_', raw)
    return raw[:HANDLE_MAX] or 'player'


def free_handle(wanted):
    """`wanted` if nobody has it, else `wanted_123` with digits until free.

    Compared without case, because the site resolves usernames without case and
    two accounts that differ only in case are two people one link cannot tell
    apart."""
    # In order (_2, _3, ...), not at random: the import's check promises a
    # name, and the import must then give that same name. A random suffix
    # promised demo_chidi_7548 and made demo_chidi_8456 (walk, 3 Dec 2026).
    base = handle_from(wanted)
    if not Users.objects.filter(username__iexact=base).exists():
        return base
    for n in range(2, 100):
        handle = '%s_%d' % (base[:HANDLE_MAX - 3], n)
        if not Users.objects.filter(username__iexact=handle).exists():
            return handle
    return '%s_%s' % (base[:HANDLE_MAX - 9], secrets.token_hex(4))


def is_no_mail(email):
    return str(email or '').lower().endswith('@' + NO_MAIL_DOMAIN)


def is_placeholder(user):
    """Made here and never taken over: no usable password, and nobody has ever
    signed in to it. Google, Discord and outside sign-ins link an account by its
    email and set no password, so the password alone does not say."""
    if user is None or user.has_usable_password():
        return False
    if user.provider_id or user.login_session_created_at:
        return False
    return not (user.login_events.exists() or user.external_identities.exists())


def make(handle, name='', email=''):
    """A new account for a player who has none. Returns the Users row.

    `email` is used when given and nobody else holds it; otherwise the account
    gets a unique address that can never receive mail. The caller has already
    checked that no account matches the player."""
    from .views_helpers import create_user_wallet

    address = str(email or '').strip().lower()
    if address and Users.objects.filter(email__iexact=address).exists():
        address = ''
    for _ in range(5):
        username = free_handle(handle or name)
        mail = address or '%s.%s@%s' % (username.lower(), secrets.token_hex(3), NO_MAIL_DOMAIN)
        try:
            with transaction.atomic():
                user = Users.objects.create(
                    username=username,
                    full_name=(str(name or '').strip() or username)[:148],
                    email=mail,
                    is_active=True,
                )
                user.set_unusable_password()
                user.save(update_fields=['password'])
        except IntegrityError:
            # Somebody took the name or the address between the check and the
            # write. Try again with a fresh one rather than failing the row.
            address = ''
            continue
        try:
            create_user_wallet(user)
        except Exception:                                   # noqa: BLE001
            # A wallet is made on first use anywhere else too; a placeholder
            # without one yet is still a player.
            pass
        return user
    raise IntegrityError('Could not make a placeholder account for %r' % (handle or name))
