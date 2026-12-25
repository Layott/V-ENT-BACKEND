"""Which game house's own system is connected to V-ENT, and what it is told
(inbox 757).

The one owner of `HouseLink` and `HouseSystem`. A system is an approved partner
with `houses:manage`; one serves many houses, one house has one. Nothing here
names any system. What a connected system may read or set is still asked of
the house's own endpoints alone: hosting widens no other one.
"""
import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from vent_auth.models import Organization
from vent_auth.views_notifications import create_notification

from . import house_read, studio_delivery
from .models import HouseLink, HouseSystem, Partner

logger = logging.getLogger(__name__)

SCOPE = 'houses:manage'

#: code: (what it says, the status it is answered with)
REFUSALS = {
    'HOUSE_ALREADY_CONNECTED': ('A system is already connected. Disconnect it first.', 409),
    'HOUSE_NOT_CONNECTED': ('No system is connected.', 404),
    'NOT_A_GAME_HOUSE': ('That is not a game house on V-ENT.', 400),
}


class LinkRefused(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def eligible():
    return [p for p in Partner.objects.filter(status='approved').order_by('name') if p.allows(SCOPE)]


def live(**filters):
    return (HouseLink.objects
            .filter(ended_at__isnull=True, organization__org_type=Organization.GAME_HOUSE, **filters)
            .select_related('organization', 'partner'))


def connection(org):
    return live(organization=org).first()


def connected(org):
    return live(organization=org).exists()


def system_of(partner):
    return HouseSystem.objects.get_or_create(partner=partner)[0]


def connect(org, partner, user):
    """IntegrityError when a system is already connected."""
    with transaction.atomic():
        locked = Organization.objects.select_for_update().get(pk=org.pk)
        if locked.org_type != Organization.GAME_HOUSE:
            raise LinkRefused('NOT_A_GAME_HOUSE')
        HouseLink.objects.create(organization=org, partner=partner, connected_by=user,
                                 live_key=str(org.pk))
        tell(org, 'house_connected')
    if partner.owner_id != user.user_id:
        create_notification(partner.owner_id, 'system', '%s connected %s' % (org.org_name, partner.name),
                            body='Send it its branches and stations.', link='/partners',
                            metadata={'kind': 'game_house'})


def disconnect(org, user):
    """End the live link, leaving the list to be edited by hand. False when none."""
    from vent_tournament import house_stations

    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=org.pk)
        link = (HouseLink.objects.filter(organization=org, ended_at__isnull=True)
                .select_related('partner', 'organization').first())
        if link is None:
            return False
        _queue(link, 'house_disconnected')
        link.ended_at, link.ended_by, link.live_key = timezone.now(), user, None
        link.save(update_fields=['ended_at', 'ended_by', 'live_key'])
        house_stations.forget_ids(org)
    if link.partner.owner_id != getattr(user, 'user_id', None):
        create_notification(link.partner.owner_id, 'system',
                            '%s disconnected %s' % (org.org_name, link.partner.name),
                            link='/partners', metadata={'kind': 'game_house'})
    return True


def send_structure(link, data):
    """The system's whole list, if it is still connected."""
    from vent_tournament import house_stations

    with transaction.atomic():
        house_stations.replace(link.organization, data)
        if not HouseLink.objects.filter(pk=link.pk, ended_at__isnull=True).update(
                last_sent_at=timezone.now()):
            raise LinkRefused('HOUSE_NOT_CONNECTED')


# -- telling it ----------------------------------------------------------------

def _may_tell(link):
    return link is not None and link.partner.is_active and link.partner.allows(SCOPE)


def _queue(link, event, data=None, *, kick=True):
    """A signed delivery to the link's system, in the caller's transaction."""
    if not _may_tell(link):
        return
    system = system_of(link.partner)
    delivery = studio_delivery.queue(system, 'event', data or {}, event=event,
                                     house=link.organization.slug)
    if delivery is not None and kick:
        studio_delivery.kick([delivery.ref])


def tell(org, event, data=None):
    """Never raises: a system's trouble costs nobody anything."""
    try:
        with transaction.atomic():
            link = HouseLink.objects.filter(organization=org, ended_at__isnull=True).select_related(
                'partner', 'organization').first()
            if link is not None:
                _queue(link, event, data)
    except Exception:
        logger.warning('game house system not told %s about %s', event, org.pk, exc_info=True)


def tournament_event(org, event, tournament, **more):
    tell(org, event, {'slug': tournament.slug, 'title': tournament.tournament_title, **more})


def _listening(rows):
    """Of these hostings, the ones whose house has a system with an address."""
    return rows.filter(organization__house_links__ended_at__isnull=True,
                       organization__house_links__partner__house_system__webhook_url__gt='')


def stamp(row):
    """Note what a hosting looks like now, so only a later change is news."""
    try:
        with transaction.atomic():
            link = connection(row.organization)
            # Unstamped while it may not be told, so it hears once it may.
            if not _may_tell(link) or row.accepted_at is None:
                return
            fresh = type(row.tournament).objects.get(pk=row.tournament_id)
            row.told_stamp = house_read.stamp(house_read.view(link, fresh))
            type(row).objects.filter(pk=row.pk).update(told_stamp=row.told_stamp)
    except Exception:
        logger.warning('could not stamp hosting %s', row.pk, exc_info=True)


def tell_if_changed(tournament, *, kick=True):
    """One `tournament_changed` to each house system whose picture of this
    tournament is out of date. Never raises. Returns how many were told."""
    from vent_tournament import houses

    told = 0
    try:
        for row in _listening(houses.accepted(tournament=tournament)):
            with transaction.atomic():
                link = connection(row.organization)
                if not _may_tell(link):
                    continue
                new = house_read.stamp(house_read.view(link, tournament))
                if new == row.told_stamp:
                    continue
                # Only one of two passes at once sends it.
                if not type(row).objects.filter(
                        pk=row.pk, told_stamp=row.told_stamp, ended_at__isnull=True
                ).update(told_stamp=new):
                    continue
                _queue(link, 'tournament_changed', {'slug': tournament.slug,
                                                    'title': tournament.tournament_title}, kick=kick)
                told += 1
    except Exception:
        logger.warning('house systems not told of tournament %s', tournament.pk, exc_info=True)
    return told


def tell_changes(now=None):
    """The cron pass, which catches bulk writes: every hosted tournament that is
    not long over. `studio_run` sends what this queues."""
    from vent_tournament import houses
    from vent_tournament.models import Tournament

    now = now or timezone.now()
    ids = (_listening(houses.accepted(tournament__deleted_at__isnull=True))
           .filter(Q(tournament__completed_at__isnull=True)
                   | Q(tournament__completed_at__gte=now - timedelta(days=1)))
           .exclude(tournament__status='cancelled')
           .exclude(tournament__completed_at__isnull=True,
                    tournament__end_date_and_time__lt=now - timedelta(days=7))
           .values_list('tournament_id', flat=True).distinct())
    return sum(tell_if_changed(t, kick=False) for t in Tournament.objects.filter(pk__in=list(ids)))


def touched(tournament_id):
    """Something in a tournament changed: look once, after the commit. No query
    until then."""
    connection_ = transaction.get_connection()
    pending = connection_.__dict__.setdefault('_houses_touched', set())
    pending.add(tournament_id)
    transaction.on_commit(lambda: _flush(pending, tournament_id), robust=True)


def _flush(pending, tournament_id):
    if tournament_id not in pending:
        return
    pending.discard(tournament_id)
    from vent_tournament import houses
    from vent_tournament.models import Tournament

    if not _listening(houses.accepted(tournament_id=tournament_id)).exists():
        return
    tournament = Tournament.objects.filter(pk=tournament_id).first()
    if tournament is not None:
        tell_if_changed(tournament)
