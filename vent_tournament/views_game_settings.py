"""Doors for the organiser's game settings (build list B5, inbox 608-4).

    GET  /tournament/<ref>/game-settings/                    anybody: what players see;
                                                             the structure right: all of it
    POST /tournament/<ref>/game-settings/                    structure: the list
    POST /tournament/<ref>/stages/<id>/game-settings/        structure: a stage's, or a round's
    POST /tournament/<ref>/matches/<id>/game-settings/       structure: one match's, or its round's
"""
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.actors import actor_from_request

from . import game_settings as rules
from .access import may
from .lookup import find
from .models import BracketMatch, TournamentStage

_SAY = {
    'SETTINGS_NOT_A_LIST': 'Send the settings as a list.',
    'TOO_MANY_SETTINGS': 'A tournament can have at most %d settings.' % rules.MAX_SETTINGS,
    'SETTING_NOT_AN_OBJECT': 'Each setting needs a name and a value.',
    'SETTING_NEEDS_A_NAME': 'Every setting needs a name.',
    'SETTING_NAMED_TWICE': 'Two settings have the same name.',
    'VALUES_NOT_AN_OBJECT': 'Send the values by setting name.',
    'UNKNOWN_SETTING': 'That setting is not on the tournament\'s list.',
}


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message})


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, extra=None):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': extra or {}},
                    status=http)


def _viewer(request):
    if not request.headers.get('Authorization'):
        return None
    user, error = actor_from_request(request)
    return None if error is not None else user


def _guard(request, tournament_id):
    user, error = actor_from_request(request)
    if error is not None:
        return None, None, error
    tournament = find(tournament_id)
    if tournament is None:
        return None, None, _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may(user, tournament, 'structure'):
        return None, None, _err('Only the organiser or a helper who sets the structure can change game settings.',
                                'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    return user, tournament, None


def _refuse(err):
    return _err(_SAY.get(err.code, err.code), err.code, extra={'detail': err.detail})


@api_view(['GET', 'POST'])
def tournament_settings(request, tournament_id):
    if request.method == 'GET':
        tournament = find(tournament_id)
        if tournament is None:
            return _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        user = _viewer(request)
        staff = bool(user and may(user, tournament, 'structure'))
        return _ok({'settings': rules.for_tournament(tournament, everyone=not staff), 'may_edit': staff})
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    try:
        tournament.game_settings = rules.clean_list(request.data.get('settings'))
    except rules.SettingsError as err:
        return _refuse(err)
    tournament.save(update_fields=['game_settings'])
    return _ok({'settings': tournament.game_settings, 'may_edit': True}, 'Game settings saved.')


@api_view(['POST'])
def stage_settings(request, tournament_id, stage_id):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    stage = TournamentStage.objects.filter(pk=stage_id, tournament=tournament).first()
    if stage is None:
        return _err('Stage not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    try:
        values = rules.clean_values(tournament, request.data.get('values'))
    except rules.SettingsError as err:
        return _refuse(err)
    store = dict(stage.game_settings or {})
    if 'round' in request.data and request.data.get('round') not in (None, ''):
        number = inputs.read_int(request.data, 'round', minimum=1, maximum=64)
        rounds = dict(store.get('rounds') or {})
        rounds[str(number)] = rules.merge(rounds.get(str(number)), values)
        store['rounds'] = {n: v for n, v in rounds.items() if v}
    else:
        store['all'] = rules.merge(store.get('all'), values)
    stage.game_settings = store
    stage.save(update_fields=['game_settings'])
    return _ok({'stage_id': stage.id, 'game_settings': store}, 'Saved for this stage.')


@api_view(['POST'])
def match_settings(request, tournament_id, match_id):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    match = BracketMatch.objects.filter(pk=match_id, tournament=tournament).first()
    if match is None:
        return _err('Match not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    try:
        values = rules.clean_values(tournament, request.data.get('values'))
    except rules.SettingsError as err:
        return _refuse(err)
    targets = [match]
    if inputs.read_bool(request.data, 'whole_round'):
        targets = list(BracketMatch.objects.filter(tournament=tournament, stage_id=match.stage_id,
                                                   round_number=match.round_number,
                                                   bracket_side=match.bracket_side))
    for m in targets:
        m.game_settings = rules.merge(m.game_settings, values)
        m.save(update_fields=['game_settings'])
    match.refresh_from_db()
    return _ok({'match_id': match.id, 'changed': len(targets),
                'game_settings': rules.for_match(match, everyone=False)}, 'Saved.')
