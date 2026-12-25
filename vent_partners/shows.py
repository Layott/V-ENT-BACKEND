"""Which partner may show which private tournament or event (inbox 651).

The one owner of that question. The partner API asks it on every read and the
organiser's card writes through it; nobody else queries the grants.
"""
from django.utils import timezone

from .models import Partner, PartnerShowGrant

TOURNAMENT = 'tournament'
EVENT = 'event'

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
                .filter(partner=partner, taken_back_at__isnull=True,
                        **{f'{field}__isnull': False})
                .values_list(field, 'show_on'))


def live_grants(kind, record):
    return (PartnerShowGrant.objects
            .filter(taken_back_at__isnull=True, **{kind: record})
            .select_related('partner', 'given_by'))


def give(partner, kind, record, show_on, user):
    """A new live grant. IntegrityError when the pair already has one."""
    return PartnerShowGrant.objects.create(
        partner=partner, show_on=show_on, given_by=user,
        live_key=f'{partner.pk}:{kind}:{record.pk}', **{kind: record})


def take_back(kind, record, ref, user):
    """The grant `ref` of this record, now ended, or None when it is not one of
    this record's. Ending an ended grant changes nothing."""
    rows = PartnerShowGrant.objects.filter(ref=ref, **{kind: record})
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
    PartnerShowGrant.objects.filter(taken_back_at__isnull=True, **{kind: record}).update(
        taken_back_at=timezone.now(), taken_back_by=user, live_key=None)
