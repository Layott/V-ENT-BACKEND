"""Stations a tournament is played on (build list B6, inbox 608-3).

    GET  /tournament/<ref>/stations/                   anybody: the stations, in order
    POST /tournament/<ref>/stations/                   structure: add one
    POST /tournament/<ref>/stations/<slug>/            structure: change one (a rename takes its matches)
    POST /tournament/<ref>/stations/<slug>/delete/     structure: remove one nobody is playing on
    GET  /tournament/<ref>/stations/<slug>/board/      anybody: playing now, next, latest results

The board is what a moderator's phone shows at the desk. It is public on
purpose: a player waiting at Gemini can open "station 3" and see when they are
up, which is the same thing the room's screen shows. What only staff may see
(room codes) stays out of it unless the viewer may record results.
"""
from django.db import transaction
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.actors import actor_from_request
from vent_auth.models import Users

from . import stations
from .access import may, may_record_results, role_of
from .lookup import find
from .models import BracketMatch, Tournament, TournamentStation

MAX_STATIONS = stations.MAX_PER_TOURNAMENT

_SAY = {
    'NAME_REQUIRED': 'Give the station a name.',
    'NAME_TAKEN': 'This tournament already has a station with that name.',
    'TOO_MANY_STATIONS': 'A tournament can have at most %d stations.' % MAX_STATIONS,
    'BAD_CONSOLES': 'A station has one console or two.',
    'MODERATOR_NOT_FOUND': 'There is no account called %s.',
    'MODERATOR_NOT_STAFF': '%s is not on this tournament\'s staff. Add them as staff first.',
    'STATION_IN_USE': 'A match still open on this station: move it first.',
    'STATION_FROM_HOUSE': "This station's name and consoles come from the game house.",
}


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message})


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, extra=None):
    return Response({'status': 'error', 'code': code, 'message': message,
                     'data': extra or {}}, status=http)


def _viewer(request):
    """The signed-in person, or None. A bad token on a public read is a stranger."""
    if not request.headers.get('Authorization'):
        return None
    user, error = actor_from_request(request)
    return None if error is not None else user


def _tournament_or_404(tournament_id):
    tournament = find(tournament_id)
    if tournament is None:
        return None, _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return tournament, None


def _guard(request, tournament_id):
    """(user, tournament, error): somebody who may set the tournament's structure."""
    user, error = actor_from_request(request)
    if error is not None:
        return None, None, error
    tournament, error = _tournament_or_404(tournament_id)
    if error is not None:
        return None, None, error
    if not may(user, tournament, 'structure'):
        return None, None, _err('Only the organiser or a helper who sets the structure can change stations.',
                                'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    return user, tournament, None


def _read_fields(request, tournament, station=None):
    """(fields, moderators, error). Only the named fields are read (R65)."""
    data = request.data
    fields = {}
    if station is None or 'name' in data:
        name = inputs.read_text(data, 'name', max_length=40).strip()
        if not name:
            return None, None, _err(_SAY['NAME_REQUIRED'], 'NAME_REQUIRED')
        clash = TournamentStation.objects.filter(tournament=tournament, name__iexact=name)
        if station is not None:
            clash = clash.exclude(pk=station.pk)
        if clash.exists():
            return None, None, _err(_SAY['NAME_TAKEN'], 'NAME_TAKEN', status.HTTP_409_CONFLICT)
        fields['name'] = name
    if 'consoles' in data or station is None:
        consoles = inputs.read_int(data, 'consoles', minimum=1, maximum=2) if 'consoles' in data else 1
        if consoles not in (1, 2):
            return None, None, _err(_SAY['BAD_CONSOLES'], 'BAD_CONSOLES')
        fields['consoles'] = consoles
    if 'streamed' in data:
        fields['streamed'] = inputs.read_bool(data, 'streamed')
    if 'note' in data:
        fields['note'] = inputs.read_text(data, 'note', max_length=140)
    if 'position' in data:
        fields['position'] = inputs.read_int(data, 'position', minimum=0, maximum=10000)

    moderators = None
    if 'moderators' in data:
        names = data.get('moderators')
        if not isinstance(names, list):
            names = []
        moderators = []
        for raw in names[:20]:
            username = str(raw or '').strip().lstrip('@')
            if not username:
                continue
            person = Users.objects.filter(username__iexact=username).first()
            if person is None:
                return None, None, _err(_SAY['MODERATOR_NOT_FOUND'] % username, 'MODERATOR_NOT_FOUND',
                                        extra={'username': username})
            if role_of(person, tournament) is None:
                return None, None, _err(_SAY['MODERATOR_NOT_STAFF'] % person.username, 'MODERATOR_NOT_STAFF',
                                        extra={'username': person.username})
            moderators.append(person)
    return fields, moderators, None


def _list_payload(tournament, user):
    rows = [stations.station_row(s) for s in stations.defined(tournament)]
    return {
        'stations': rows,
        'may_edit': bool(user and may(user, tournament, 'structure')),
        'max': MAX_STATIONS,
    }


@api_view(['GET', 'POST'])
def station_list(request, tournament_id):
    if request.method == 'GET':
        tournament, error = _tournament_or_404(tournament_id)
        if error is not None:
            return error
        return _ok(_list_payload(tournament, _viewer(request)))

    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    if TournamentStation.objects.filter(tournament=tournament).count() >= MAX_STATIONS:
        return _err(_SAY['TOO_MANY_STATIONS'], 'TOO_MANY_STATIONS')
    fields, moderators, error = _read_fields(request, tournament)
    if error is not None:
        return error
    if 'position' not in fields:
        fields['position'] = TournamentStation.objects.filter(tournament=tournament).count() + 1
    with transaction.atomic():
        station = TournamentStation.objects.create(
            tournament=tournament, slug=stations.slug_for(tournament, fields['name']), **fields)
        if moderators is not None:
            station.moderators.set(moderators)
    return _ok({'station': stations.station_row(station), **_list_payload(tournament, user)},
               'Station added.')


@api_view(['POST'])
def station_detail(request, tournament_id, station_slug):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    station, _moved = stations.resolve(tournament, station_slug)
    if station is None:
        return _err('Station not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    with transaction.atomic():
        # Locked and read again: a house renaming it at this moment must not be
        # undone by saving what was read before.
        tournament = Tournament.objects.select_for_update().get(pk=tournament.pk)
        station = (TournamentStation.objects.select_related('house_station__branch__organization')
                   .filter(pk=station.pk, tournament=tournament).first())
        if station is None:
            return _err('Station not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        station.tournament = tournament
        fields, moderators, error = _read_fields(request, tournament, station)
        if error is not None:
            return error
        if station.house_station_id and any(
                key in fields and fields[key] != getattr(station, key) for key in ('name', 'consoles')):
            return _err(_SAY['STATION_FROM_HOUSE'], 'STATION_FROM_HOUSE', status.HTTP_409_CONFLICT)
        name = fields.pop('name', station.name)
        for key, value in fields.items():
            setattr(station, key, value)
        stations.rename(station, name)
        station.save()
        if moderators is not None:
            station.moderators.set(moderators)
    return _ok({'station': stations.station_row(station), **_list_payload(tournament, user)},
               'Station saved.')


@api_view(['POST'])
def station_delete(request, tournament_id, station_slug):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    station, _moved = stations.resolve(tournament, station_slug)
    if station is None:
        return _err('Station not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    open_here = BracketMatch.objects.filter(tournament=tournament, station=station.name,
                                            status__in=stations.OPEN).count()
    if open_here:
        return _err(_SAY['STATION_IN_USE'], 'STATION_IN_USE', status.HTTP_409_CONFLICT,
                    extra={'open_matches': open_here})
    station.delete()
    return _ok(_list_payload(tournament, user), 'Station removed.')


@api_view(['GET'])
def station_board(request, tournament_id, station_slug):
    tournament, error = _tournament_or_404(tournament_id)
    if error is not None:
        return error
    station, moved = stations.resolve(tournament, station_slug)
    if station is None:
        return _err('Station not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if moved:
        # A renamed station: the page rewrites its address (R22, 200 not 301).
        return Response({'status': 'moved', 'data': {'slug': station.slug,
                                                    'url': '/tournaments/%s/stations/%s' % (
                                                        tournament.slug or tournament.tournament_id,
                                                        station.slug)},
                         'message': 'This station has a new name.'})
    user = _viewer(request)
    staff = bool(user and may_record_results(user, tournament))
    data = stations.board(tournament, station, private=staff)
    data.update({
        'tournament': {'slug': tournament.slug, 'title': tournament.tournament_title},
        'may_record': staff,
        'is_moderator': bool(user and station.moderators.filter(pk=user.pk).exists()),
    })
    return _ok(data)
