"""Cancelling a tournament, for whoever does it.

The organiser and an admin each had their own copy. Neither told a player:
the coins came back with a wallet line and no word why. The admin's also
marked entries that had already ended (declined, no-show) as withdrawn, left
everybody in when the tournament was free, and could be pressed twice.
"""
import logging

from django.db import transaction
from django.utils import timezone

from vent_auth.text import count as _count

from . import wallet as wallet_service

logger = logging.getLogger(__name__)

#: Entries that still hold a place, waiting for an answer or not.
STILL_IN = ('pending', 'confirmed')


class CannotCancel(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def cancel(tournament, by, reason='', refusal=None):
    """Give every paid entry back, end every entry, mark the tournament, then
    tell people. All of the money lands or none of it does.

    `refusal(tournament)` is the door's own rule, asked again on the locked
    row, so two presses cannot both go through. Returns {refunded, coins}.
    """
    from vent_tournament import bracket_edit
    from vent_tournament.models import Tournament
    refusal = refusal or bracket_edit.lifecycle_refusal
    refunded, coins, told = 0, 0, []
    with transaction.atomic():
        locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
        code = refusal(locked)
        if code:
            raise CannotCancel(code)
        entries = list(locked.registrations.filter(status__in=STILL_IN)
                       .select_related('user', 'team', 'squad'))
        paid = [entry for entry in entries if entry.entry_fee_paid]
        # Every wallet locked up front, in one order (no deadlock).
        wallets = wallet_service.lock_wallets_for_registrations(paid)
        for entry in entries:
            back = 0
            if entry.entry_fee_paid:
                back = wallet_service.refund_entry(
                    entry, wallets, reason='Tournament cancelled',
                    description='Refund - cancelled tournament: %s' % locked.tournament_title) or 0
            if back:
                refunded += 1
                coins += back
            told.append((entry, back))
        locked.registrations.filter(status__in=STILL_IN).update(status='withdrawn')
        locked.status = 'cancelled'
        locked.cancelled_at = timezone.now()
        locked.cancelled_reason = reason[:500]
        locked.save(update_fields=['status', 'cancelled_at', 'cancelled_reason'])
        transaction.on_commit(lambda: _tell(locked, by, reason, told))
    return {'refunded': refunded, 'coins': coins}


def _tell(tournament, by, reason, entries):
    """Everybody who was in, and the organiser when somebody else cancelled."""
    from vent_auth.views_notifications import create_notification
    title = '%s was cancelled' % tournament.tournament_title
    why = ' Reason: %s.' % reason.strip().rstrip('.') if reason.strip() else ''
    link = '/tournaments/%s' % (tournament.slug or tournament.tournament_id)
    meta = {'tournament_id': tournament.tournament_id}
    done = {by.user_id} if by is not None else set()
    try:
        if by is None or tournament.tournament_creator_id != by.user_id:
            done.add(tournament.tournament_creator_id)
            create_notification(
                tournament.tournament_creator_id, 'tournament',
                '%s by V-ENT' % title,
                'Every entry has ended and what was paid went back.%s' % why,
                link=link, metadata=meta)
        # The one who paid is told what came back, once, however many places
        # they paid for; the rest of each side is told it is off.
        back_to, people = {}, {}
        for entry, back in entries:
            payer = entry.acting_user
            for person in entry.people + ([payer] if payer is not None else []):
                people[person.user_id] = person
            if payer is not None:
                back_to[payer.user_id] = back_to.get(payer.user_id, 0) + back
        for person_id, person in people.items():
            if person_id in done:
                continue
            coins = back_to.get(person_id, 0)
            money = ' %s back in your wallet.' % _count(
                coins, 'VENT COIN is', 'VENT COINS are') if coins else ''
            create_notification(person, 'tournament', title,
                                'Nothing more is played here.%s%s' % (why, money),
                                link=link, metadata=meta)
    except Exception:                                   # noqa: BLE001
        logger.exception('could not tell everybody that %s was cancelled', tournament.slug)
