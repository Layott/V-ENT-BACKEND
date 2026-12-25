"""A game house's own page: its branches, its stations and its system (inbox 757).

    GET    /organization/<org>/house/                              what it has, and what is connected
    POST   /organization/<org>/house/branches/                     {name, location}
    PATCH  DELETE /organization/<org>/house/branches/<ref>/
    POST   /organization/<org>/house/branches/<ref>/stations/      {name, kind, consoles, players, working}
    PATCH  DELETE /organization/<org>/house/stations/<ref>/
    POST   /organization/<org>/house/connect/                      {system: partner slug}
    POST   /organization/<org>/house/disconnect/

For the organisation's tournaments people; connecting is the owner or an admin.
Every one answers the whole of the first. While a system is connected the list
is its to keep, and the hand edits are refused.
"""
from django.db import IntegrityError
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.models import Organization, OrgMember
from vent_auth.throttle import limited
from vent_auth.views_orgs_manage import _require
from vent_partners import house_links

from . import house_stations


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, data=None):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': data}, status=http)


def _house_of(request, org_ref, minimum=None):
    """(org, membership, error) for a game house this person may run."""
    org, me, error = _require(request, org_ref, minimum=minimum, area=OrgMember.SCOPE_TOURNAMENTS)
    if error is None and org.org_type != Organization.GAME_HOUSE:
        error = _err('That is not a game house on V-ENT.', 'NOT_A_GAME_HOUSE')
    return org, me, error


def _page(org, me, message='OK', http=status.HTTP_200_OK):
    may_connect = me.rank >= OrgMember.RANK[OrgMember.ROLE_ADMIN]
    link = house_links.connection(org)
    data = {
        'structure': house_stations.structure(org),
        'system': None if link is None else {
            'ref': link.ref, 'name': link.partner.name, 'website': link.partner.website or None,
            'connected_at': link.connected_at, 'structure_sent_at': link.last_sent_at},
        'may_connect': may_connect,
    }
    if may_connect:
        data['systems'] = [{'slug': p.slug, 'name': p.name, 'website': p.website or None}
                           for p in house_links.eligible()]
    return Response({'status': 'success', 'data': data, 'message': message}, status=http)


def _change(org, me, write, message, http=status.HTTP_200_OK):
    try:
        write()
    except (house_stations.HouseRefused, house_links.LinkRefused) as exc:
        table = (house_stations.REFUSALS if isinstance(exc, house_stations.HouseRefused)
                 else house_links.REFUSALS)
        said, code_http = table[exc.code]
        return _err(said, exc.code, code_http)
    return _page(org, me, message, http)


@api_view(['GET'])
def house(request, org_ref):
    org, me, error = _house_of(request, org_ref)
    return error or _page(org, me)


@api_view(['POST'])
@limited('house-structure', 60)
def branch_add(request, org_ref):
    org, me, error = _house_of(request, org_ref)
    if error is not None:
        return error
    return _change(org, me, lambda: house_stations.add_branch(org, request.data), 'Branch added.',
                   status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
@limited('house-structure', 60)
def branch(request, org_ref, branch_ref):
    org, me, error = _house_of(request, org_ref)
    if error is not None:
        return error
    if request.method == 'DELETE':
        return _change(org, me, lambda: house_stations.remove_branch(org, branch_ref), 'Branch removed.')
    return _change(org, me, lambda: house_stations.edit_branch(org, branch_ref, request.data),
                   'Branch saved.')


@api_view(['POST'])
@limited('house-structure', 60)
def station_add(request, org_ref, branch_ref):
    org, me, error = _house_of(request, org_ref)
    if error is not None:
        return error
    return _change(org, me, lambda: house_stations.add_station(org, branch_ref, request.data),
                   'Station added.', status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
@limited('house-structure', 60)
def station(request, org_ref, station_ref):
    org, me, error = _house_of(request, org_ref)
    if error is not None:
        return error
    if request.method == 'DELETE':
        return _change(org, me, lambda: house_stations.remove_station(org, station_ref),
                       'Station removed.')
    return _change(org, me, lambda: house_stations.edit_station(org, station_ref, request.data),
                   'Station saved.')


@api_view(['POST'])
@limited('house-connect', 20)
def connect(request, org_ref):
    org, me, error = _house_of(request, org_ref, minimum=OrgMember.ROLE_ADMIN)
    if error is not None:
        return error
    slug = inputs.read_text(request.data, 'system', max_length=160, required=True)
    partner = next((p for p in house_links.eligible() if p.slug == slug), None)
    if partner is None:
        return _err('That system cannot be connected.', 'SYSTEM_NOT_AVAILABLE')

    def write():
        try:
            house_links.connect(org, partner, me.user)
        except IntegrityError:
            raise house_links.LinkRefused('HOUSE_ALREADY_CONNECTED')

    return _change(org, me, write, 'Connected.', status.HTTP_201_CREATED)


@api_view(['POST'])
@limited('house-connect', 20)
def disconnect(request, org_ref):
    org, me, error = _house_of(request, org_ref, minimum=OrgMember.ROLE_ADMIN)
    if error is not None:
        return error

    def write():
        if not house_links.disconnect(org, me.user):
            raise house_links.LinkRefused('HOUSE_NOT_CONNECTED')

    return _change(org, me, write, 'Disconnected.')
