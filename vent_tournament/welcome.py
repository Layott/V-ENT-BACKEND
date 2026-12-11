"""The welcome an entrant gets when their place is confirmed (inbox 663).

CEO: "there is no welcome message for when people join? there should be a
welcome message." Signing up already welcomed people to V-ENT; joining a
tournament sent nothing beyond a receipt.

One function, `welcome_registration`, is the only place that sends it, and each
door that turns a registration into `confirmed` calls it: the player joining
(views.join_tournament) and the organiser accepting a waiting entrant
(views_access.registrations). It sends an in-app notification and an email, and
claims `welcomed_at` first so a second confirmation never sends again. A failure
to send is logged and never breaks the join.
"""
import logging
from zoneinfo import ZoneInfo

from django.utils import timezone

logger = logging.getLogger(__name__)

MESSAGE_MAX = 1000
# The platform's own zone, the one every tournament here is run in.
ZONE = 'Africa/Lagos'


def default_message(tournament):
    """The sentence used when the organiser wrote nothing."""
    title = tournament.tournament_title
    starts = tournament.start_date_and_time
    if starts is None:
        return ('You are in. %s is open for you. Check the tournament page for '
                'your matches and check-in.' % title)
    local = timezone.localtime(starts, ZoneInfo(ZONE))
    return ('You are in. %s starts %s. Check the tournament page for your '
            'matches and check-in.'
            % (title, local.strftime('%d %b %Y, %H:%M ') + local.tzname()))


def message_for(tournament):
    """The organiser's words, or the default when they wrote none."""
    written = (tournament.welcome_message or '').strip()
    return written or default_message(tournament)


def _recipient(registration):
    """Whoever holds the entry: the player, or the team's owner."""
    if registration.team_id:
        return registration.team.team_owner
    return registration.user


def welcome_registration(registration):
    """Send the welcome for one confirmed registration, once. Never raises."""
    try:
        from .models import TournamentRegistration

        if registration.status != 'confirmed':
            return False
        recipient = _recipient(registration)
        if recipient is None:
            return False

        # Claim before sending: of two racing confirmations only one updates.
        claimed = (TournamentRegistration.objects
                   .filter(pk=registration.pk, welcomed_at__isnull=True)
                   .update(welcomed_at=timezone.now()))
        if not claimed:
            return False

        tournament = registration.tournament
        message = message_for(tournament)

        from vent_auth.views_notifications import create_notification
        create_notification(
            recipient, 'tournament',
            'Welcome to %s' % tournament.tournament_title,
            body=message,
            link='/tournaments/%s' % (tournament.slug or tournament.tournament_id),
            metadata={'tournament_id': tournament.tournament_id,
                      'kind': 'join_welcome'},
            email=False,
        )
        from vent_auth import emails
        emails.send_tournament_welcome(recipient, tournament, message=message)
        return True
    except Exception:                                           # noqa: BLE001
        logger.exception('join welcome failed for registration %s',
                         getattr(registration, 'pk', None))
        # Give the claim back, so a failed send can be tried again at the next
        # confirmation instead of being lost for good.
        try:
            from .models import TournamentRegistration
            TournamentRegistration.objects.filter(
                pk=registration.pk).update(welcomed_at=None)
        except Exception:                                       # noqa: BLE001
            logger.exception('could not release the welcome claim')
        return False
