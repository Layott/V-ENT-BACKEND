"""The organiser's side of partner permissions: who may show this, and who may
set this tournament's stations; give and take back.

Only somebody who may manage the tournament or run the event gets in. Anybody
else gets the answer a record that does not exist gets (R88), before anything
about the body is read.
"""
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.actors import actor_from_request
from vent_auth.throttle import limited

from . import shows
from .models import PartnerShowGrant


def _ok(data, message='OK', http_status=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message}, status=http_status)


def _err(message, code, http_status=status.HTTP_400_BAD_REQUEST):
    return Response({'status': 'error', 'data': None, 'message': message, 'code': code},
                    status=http_status)


def _record(request, kind, ref):
    """(user, record, error)."""
    user, error = actor_from_request(request)
    if error is not None:
        return None, None, error
    if kind == shows.TOURNAMENT:
        from vent_tournament import lookup
        from vent_tournament.access import may_manage

        record = lookup.find(ref)
        allowed = record is not None and may_manage(user, record)
        missing = _err('Tournament not found.', 'TOURNAMENT_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    else:
        from vent_event.permissions import may_run_event
        from vent_event.refs import event_by_ref

        record = event_by_ref(ref, is_active=True)
        allowed = record is not None and may_run_event(user, record)
        missing = _err('Event not found.', 'EVENT_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not allowed:
        return user, None, missing
    return user, record, None


def _partner(partner):
    # The public name and the public address. Nothing else about a partner
    # reaches an organiser.
    return {'slug': partner.slug, 'name': partner.name}


def _card(kind, record):
    return {
        'private': shows.is_private(kind, record),
        'show_on_choices': [key for key, _ in PartnerShowGrant.SHOW_ON],
        'partners': [_partner(p) for p in shows.eligible_partners(kind)],
        'grants': [{
            'ref': g.ref,
            'partner': _partner(g.partner),
            'show_on': g.show_on,
            'given_by': g.given_by.username if g.given_by_id else None,
            'given_at': g.given_at,
        } for g in shows.live_grants(kind, record)],
    }


@api_view(['GET', 'POST'])
@limited('partner-shows', 60)
def show_grants(request, kind, ref):
    """GET lists who may show it and who could; POST {partner, show_on} gives."""
    user, record, error = _record(request, kind, ref)
    if error is not None:
        return error
    if request.method == 'GET':
        return _ok(_card(kind, record), 'Who may show this')

    slug = inputs.read_text(request.data, 'partner', max_length=160, required=True)
    show_on = inputs.read_choice(request.data, 'show_on',
                                 [key for key, _ in PartnerShowGrant.SHOW_ON], required=True)
    if not shows.is_private(kind, record):
        return _err('This one is public already, so there is nothing to allow.',
                    'SHOW_NOT_PRIVATE')
    partner = next((p for p in shows.eligible_partners(kind) if p.slug == slug), None)
    if partner is None:
        return _err('That partner cannot be given this.', 'PARTNER_NOT_ALLOWED')
    try:
        with transaction.atomic():
            shows.give(partner, kind, record, show_on, user)
    except IntegrityError:
        return _err('That partner can already show this.', 'SHOW_ALREADY_GIVEN',
                    status.HTTP_409_CONFLICT)
    return _ok(_card(kind, record), 'Allowed.', status.HTTP_201_CREATED)


@api_view(['POST'])
@limited('partner-shows', 60)
def show_take_back(request, kind, ref, grant_ref):
    """POST: end one grant. The partner's very next read is refused."""
    user, record, error = _record(request, kind, ref)
    if error is not None:
        return error
    if shows.take_back(kind, record, grant_ref, user) is None:
        return _err('That permission was not found.', 'SHOW_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok(_card(kind, record), 'Taken back.')


def _stations_card(tournament):
    return {
        # A private one also needs a show permission before a venue can reach it.
        'private': shows.is_private(shows.TOURNAMENT, tournament),
        'partners': [_partner(p) for p in shows.stations_eligible()],
        'grants': [{
            'ref': g.ref,
            'partner': _partner(g.partner),
            'given_by': g.given_by.username if g.given_by_id else None,
            'given_at': g.given_at,
        } for g in shows.station_grants(tournament)],
    }


@api_view(['GET', 'POST'])
@limited('partner-stations', 60)
def station_grants(request, ref):
    """GET lists which partners may set stations here and which could;
    POST {partner} allows one (inbox 744)."""
    user, record, error = _record(request, shows.TOURNAMENT, ref)
    if error is not None:
        return error
    if request.method == 'GET':
        return _ok(_stations_card(record), 'Who may set stations')

    slug = inputs.read_text(request.data, 'partner', max_length=160, required=True)
    partner = next((p for p in shows.stations_eligible() if p.slug == slug), None)
    if partner is None:
        return _err('That partner cannot be given this.', 'PARTNER_NOT_ALLOWED')
    try:
        with transaction.atomic():
            shows.give_stations(partner, record, user)
    except IntegrityError:
        return _err('That partner can already set stations here.', 'STATIONS_ALREADY_GIVEN',
                    status.HTTP_409_CONFLICT)
    return _ok(_stations_card(record), 'Allowed.', status.HTTP_201_CREATED)


@api_view(['POST'])
@limited('partner-stations', 60)
def station_take_back(request, ref, grant_ref):
    """POST: end one permission. The partner's very next write is refused."""
    user, record, error = _record(request, shows.TOURNAMENT, ref)
    if error is not None:
        return error
    if shows.take_back_stations(record, grant_ref, user) is None:
        return _err('That permission was not found.', 'SHOW_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok(_stations_card(record), 'Taken back.')
