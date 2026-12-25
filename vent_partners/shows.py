"""What a partner was allowed on one record: to show a private tournament or
event (inbox 651), or to set a tournament's stations (inbox 744).

The one owner of both questions. The partner API asks it and the organiser's
cards write through it; nobody else queries the grants. Every query names its
purpose, so one kind of permission never reads as the other.
"""
from django.utils import timezone

from .models import Partner, PartnerShowGrant

TOURNAMENT = 'tournament'
EVENT = 'event'
SHOW = PartnerShowGrant.SHOW

#: A partner is offered only when it holds the scope that would let it read.
READ_SCOPE = {TOURNAMENT: 'tournaments:read', EVENT: 'events:read'}


def is_private(kind, record):
    """Whether partners cannot read this record without a grant. An event has no
    private setting of its own: off "Listed publicly" is its private."""
    if kind == TOURNAMENT:
        return record.tournament_visibility == 'private'
    return not record.is_listed


def eligible_partners(kind):
    return [p for p in Partner.objects.filter(status='approved').order_by('name')
            if p.allows(READ_SCOPE[kind])]


def granted(partner, kind):
    """{record id: where it may be shown} for this partner's live grants."""
    field = f'{kind}_id'
    return dict(PartnerShowGrant.objects
                .filter(partner=partner, purpose=SHOW, taken_back_at__isnull=True,
                        **{f'{field}__isnull': False})
                .values_list(field, 'show_on'))


def live_grants(kind, record):
    return (PartnerShowGrant.objects
            .filter(purpose=SHOW, taken_back_at__isnull=True, **{kind: record})
            .select_related('partner', 'given_by'))


def give(partner, kind, record, show_on, user):
    """A new live grant. IntegrityError when the pair already has one."""
    return PartnerShowGrant.objects.create(
        partner=partner, show_on=show_on, given_by=user,
        live_key=f'{partner.pk}:{kind}:{record.pk}', **{kind: record})


def take_back(kind, record, ref, user):
    """The grant `ref` of this record, now ended, or None when it is not one of
    this record's. Ending an ended grant changes nothing."""
    return _end(PartnerShowGrant.objects.filter(ref=ref, purpose=SHOW, **{kind: record}), user)


def _end(rows, user):
    """Stamp the one grant in `rows` as taken back; None when there is none."""
    grant = rows.first()
    if grant is None:
        return None
    rows.filter(taken_back_at__isnull=True).update(
        taken_back_at=timezone.now(), taken_back_by=user, live_key=None)
    return grant


def end_if_public(kind, record, user):
    """Called by each door that saves who can see a record. Once it is public
    its live grants end, so making it private again later shows it to no venue
    until somebody allows one again."""
    if is_private(kind, record):
        return
    PartnerShowGrant.objects.filter(
        purpose=SHOW, taken_back_at__isnull=True, **{kind: record}).update(
        taken_back_at=timezone.now(), taken_back_by=user, live_key=None)


# ---------------------------------------------------------------------------
# Stations (inbox 744)
# ---------------------------------------------------------------------------

STATIONS_SCOPE = 'tournaments:stations:write'


def _station_rows(**filters):
    return PartnerShowGrant.objects.filter(purpose=PartnerShowGrant.STATIONS, **filters)


def stations_eligible():
    return [p for p in Partner.objects.filter(status='approved').order_by('name')
            if p.allows(STATIONS_SCOPE)]


def stations_allowed(partner, tournament):
    """Whether the organiser's permission is live for this partner here."""
    return _station_rows(partner=partner, tournament=tournament,
                         taken_back_at__isnull=True).exists()


def may_set_stations(partner, tournament):
    """Whether this partner may set which station a match is played on here:
    its key's owner runs the tournament (organiser, or through the
    organisation) or records its results as staff, or the organiser gave the
    partner a permission. V-ENT's admin override does not count: an admin who
    owns a venue must not make that venue's key work everywhere."""
    from vent_tournament.access import runs_it
    from vent_tournament.models import TournamentStaff

    owner = partner.owner
    if runs_it(owner, tournament):
        return True
    helper = TournamentStaff.objects.filter(tournament=tournament, user=owner).first()
    if helper is not None and 'report' in (helper.permissions or []):
        return True
    return stations_allowed(partner, tournament)


def station_grants(tournament):
    return (_station_rows(tournament=tournament, taken_back_at__isnull=True)
            .select_related('partner', 'given_by'))


def give_stations(partner, tournament, user):
    """A new live permission. IntegrityError when the partner already has one."""
    return PartnerShowGrant.objects.create(
        partner=partner, tournament=tournament, purpose=PartnerShowGrant.STATIONS,
        given_by=user, live_key=f'{partner.pk}:{PartnerShowGrant.STATIONS}:{tournament.pk}')


def take_back_stations(tournament, ref, user):
    return _end(_station_rows(ref=ref, tournament=tournament), user)
