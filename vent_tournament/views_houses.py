"""The doors of a game house (inbox 753).

    GET  /tournament/<ref>/houses/                       who runs it: where it is played, and what can be picked
    POST /tournament/<ref>/houses/                       {house: slug}: ask it to host (inbox 757)
    POST /tournament/<ref>/houses/<row>/stations/        {stations: [refs]}: use the house's stations
    POST /tournament/<ref>/houses/<row>/take-back/       it is not any more
    GET  /tournament/<ref>/floor/                        whoever may set stations: the stations and the open matches
    POST /tournament/<ref>/floor/<match_id>/station/     {station: name or slug, '' clears; allow_clash}
    POST /tournament/<ref>/floor/<match_id>/start/       it is being played (inbox 758); allow_clash
    POST /tournament/<ref>/floor/<match_id>/start/undo/  a wrong press, while there is no score
    GET  /organization/<org>/hosting/                    the house's people: what is asked and played there
    POST /organization/<org>/hosting/<row>/accept/       the house says yes
    POST /organization/<org>/hosting/<row>/leave/        the house does not host it

Somebody with nothing to do with a tournament gets the answer one that does not
exist gets (R88).
"""
from django.db import IntegrityError
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.actors import actor_from_request
from vent_auth.models import OrgMember
from vent_auth.throttle import limited
from vent_auth.views_orgs_manage import _require

from . import house_stations, houses, match_start, stations
from .access import may_manage, role_of
from .lookup import find
from .models import BracketMatch, TournamentStation


def _ok(data, message='OK', http=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message}, status=http)


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, data=None):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': data}, status=http)


def _tournament(request, ref, allowed):
    """(user, tournament, error). `allowed(user, tournament)` decides who gets in."""
    user, error = actor_from_request(request)
    if error is not None:
        return None, None, error
    tournament = find(ref)
    if tournament is None or not allowed(user, tournament):
        return user, None, _err('Tournament not found.', 'TOURNAMENT_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return user, tournament, None


def _house(org):
    return {'slug': org.slug, 'name': org.org_name, 'location': org.location or None}


def _state(row):
    return 'asked' if row.accepted_at is None else 'accepted'


def _pickable(tournament, row):
    """What the organiser may use of an accepted house."""
    from vent_partners import house_links

    added = set(TournamentStation.objects.filter(tournament=tournament)
                .values_list('house_station_id', flat=True))
    link = house_links.connection(row.organization)
    listed = [s for b in house_stations.branches(row.organization)
              for s in b.stations.filter(removed_at__isnull=True)]
    return {
        'stations': [{'ref': s.ref, 'name': s.name, 'branch': s.branch.name, 'kind': s.kind,
                      'consoles': s.consoles, 'working': s.working, 'added': s.pk in added}
                     for s in listed],
        'system': link.partner.name if link else None,
    }


def _card(tournament):
    rows = []
    for row in houses.live(tournament=tournament):
        rows.append({'ref': row.ref, 'house': _house(row.organization), 'added_at': row.added_at,
                     'added_by': row.added_by.username if row.added_by_id else None,
                     'state': _state(row), 'accepted_at': row.accepted_at,
                     **(_pickable(tournament, row) if row.accepted_at else {})})
    return {'houses': [_house(org) for org in houses.eligible()], 'rows': rows}


@api_view(['GET', 'POST'])
@limited('game-houses', 60)
def tournament_houses(request, tournament_id):
    user, tournament, error = _tournament(request, tournament_id, may_manage)
    if error is not None:
        return error
    if request.method == 'GET':
        return _ok(_card(tournament), 'Where it is played')
    slug = inputs.read_text(request.data, 'house', max_length=160, required=True)
    org = houses.eligible().filter(slug=slug).first()
    if org is None:
        return _err('That is not a game house on V-ENT.', 'NOT_A_GAME_HOUSE')
    try:
        houses.add(tournament, org, user)
    except houses.NotAGameHouse:
        return _err('That is not a game house on V-ENT.', 'NOT_A_GAME_HOUSE')
    except IntegrityError:
        return _err('This tournament is already played there.', 'HOUSE_ALREADY_ADDED', status.HTTP_409_CONFLICT)
    return _ok(_card(tournament), 'Added.', status.HTTP_201_CREATED)


def _house_refused(exc):
    message, http = house_stations.REFUSALS[exc.code]
    return _err(message, exc.code, http)


@api_view(['POST'])
@limited('game-houses', 60)
def house_stations_add(request, tournament_id, row_ref):
    user, tournament, error = _tournament(request, tournament_id, may_manage)
    if error is not None:
        return error
    refs = request.data.get('stations') if hasattr(request.data, 'keys') else None
    if (not isinstance(refs, list) or not refs or len(refs) > house_stations.MAX_STATIONS
            or not all(isinstance(ref, str) and len(ref) <= 24 for ref in refs)):
        raise inputs.BadInput('stations', 'not a list of stations')
    try:
        found = house_stations.add_to_tournament(tournament, row_ref, refs)
    except house_stations.HouseRefused as exc:
        return _house_refused(exc)
    if not found:
        return _err('That game house is not on this tournament.', 'HOUSE_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok(_card(tournament), 'Stations added.')


@api_view(['POST'])
@limited('game-houses', 60)
def house_take_back(request, tournament_id, row_ref):
    user, tournament, error = _tournament(request, tournament_id, may_manage)
    if error is not None:
        return error
    if houses.take_back(tournament, row_ref, user) is None:
        return _err('That game house is not on this tournament.', 'HOUSE_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok(_card(tournament), 'Taken back.')


def _clashes_for(user, found):
    """A clash can name a match in a tournament joined by a feed. One that is
    private and nothing to do with this person says only that there is a clash."""
    readable = set()
    for slug in {row['tournament']['slug'] for row in found if row.get('tournament')}:
        other = find(slug)
        if other is not None and (other.tournament_visibility != 'private'
                                  or role_of(user, other) is not None or houses.hosts(user, other)):
            readable.add(slug)
    return stations.clashes_shown(found, readable)


def _floor(tournament):
    return {'tournament': {'slug': tournament.slug, 'title': tournament.tournament_title},
            'closed': stations.closed(tournament),
            **stations.floor(tournament)}


@api_view(['GET'])
def floor(request, tournament_id):
    _user, tournament, error = _tournament(request, tournament_id, houses.may_set_stations)
    if error is not None:
        return error
    return _ok(_floor(tournament), 'Stations')


def _floor_match(request, tournament_id, match_id):
    """(user, tournament, match, error) for a press on one match of the floor."""
    user, tournament, error = _tournament(request, tournament_id, houses.may_set_stations)
    if error is not None:
        return user, None, None, error
    # Looked up inside this tournament, so another one's match is just missing.
    match = (BracketMatch.objects.select_related('tournament')
             .filter(pk=match_id, tournament=tournament).first())
    if match is None:
        return user, tournament, None, _err('No such match.', 'MATCH_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return user, tournament, match, None


def _floor_start(request, tournament_id, match_id, taking_back):
    _user, tournament, match, error = _floor_match(request, tournament_id, match_id)
    if error is not None:
        return error
    refused, said = match_start.press(match, request.data, taking_back)
    if refused:
        code, message, http, data = refused
        return _err(message, code, http, data)
    return _ok(_floor(tournament), said)


@api_view(['POST'])
@limited('floor', 240)
def floor_start(request, tournament_id, match_id):
    return _floor_start(request, tournament_id, match_id, False)


@api_view(['POST'])
@limited('floor', 240)
def floor_start_undo(request, tournament_id, match_id):
    return _floor_start(request, tournament_id, match_id, True)


@api_view(['POST'])
@limited('floor', 240)
def floor_station(request, tournament_id, match_id):
    user, tournament, match, error = _floor_match(request, tournament_id, match_id)
    if error is not None:
        return error
    body = request.data
    if not hasattr(body, 'keys') or body.get('station') is None:
        return _err('Say which station, or none.', 'STATION_REQUIRED')
    key = inputs.read_text(request.data, 'station', max_length=60)
    try:
        found = stations.place_by_key(match, key, allow_clash=inputs.read_bool(request.data, 'allow_clash'))
    except stations.PlaceRefused as exc:
        message, http = stations.REFUSALS[exc.code]
        return _err(message, exc.code, http,
                    {'clashes': _clashes_for(user, exc.clashes)} if exc.code == 'MATCH_CLASH' else None)
    return _ok({**_floor(tournament), 'clashes': _clashes_for(user, found)}, 'Station set.')


def _hosted(org):
    # A join reads past the manager that hides a deleted tournament.
    rows = (houses.live(organization=org, tournament__deleted_at__isnull=True).select_related('tournament__tournament_game')
            .order_by('tournament__start_date_and_time', 'id'))
    return {'rows': [{
        'ref': row.ref, 'added_at': row.added_at, 'state': _state(row),
        'asked_by': row.added_by.username if row.added_by_id else None,
        'tournament': {'slug': row.tournament.slug, 'title': row.tournament.tournament_title,
                       'game': row.tournament.tournament_game.game_title if row.tournament.tournament_game_id else None,
                       'start_date': row.tournament.start_date_and_time,
                       'status': row.tournament.status},
    } for row in rows]}


@api_view(['GET'])
def house_tournaments(request, org_ref):
    org, _me, error = _require(request, org_ref, area=OrgMember.SCOPE_TOURNAMENTS)
    if error is not None:
        return error
    return _ok(_hosted(org), 'Played here')


@api_view(['POST'])
@limited('game-houses', 60)
def house_accept(request, org_ref, row_ref):
    org, me, error = _require(request, org_ref, area=OrgMember.SCOPE_TOURNAMENTS)
    if error is not None:
        return error
    if houses.accept(org, row_ref, me.user) is None:
        return _err('That tournament is not played here.', 'HOUSE_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok(_hosted(org), 'Accepted.')


@api_view(['POST'])
@limited('game-houses', 60)
def house_leave(request, org_ref, row_ref):
    org, me, error = _require(request, org_ref, area=OrgMember.SCOPE_TOURNAMENTS)
    if error is not None:
        return error
    if houses.leave(org, row_ref, me.user) is None:
        return _err('That tournament is not played here.', 'HOUSE_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok(_hosted(org), 'No longer hosted.')
