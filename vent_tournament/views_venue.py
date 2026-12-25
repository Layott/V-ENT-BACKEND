"""The doors of the venue fallback (build list B15). `venue.py` does the work.

    GET  /tournament/<ref>/venue/snapshot/   the copy down, as a file
    POST /tournament/<ref>/venue/results/    the send back: {results: <file>, preview: true|false}

The organiser's own work (MANAGE): the copy names every entrant, and the send
back changes results.
"""
import json

from django.http import HttpResponse
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.actors import actor_from_request
from vent_auth.throttle import limited
from vent_auth.uploads import file_refusal

from . import venue
from .access import MANAGE, may
from .lookup import find

#: The biggest results file taken.
MAX_RESULTS_BYTES = 5 * 1024 * 1024


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message})


def _err(message, code, http=status.HTTP_400_BAD_REQUEST):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': {}}, status=http)


_SAY = {
    'NOT_A_VENUE_COPY': 'That is not a V-ENT venue copy.',
    'NOT_A_RESULTS_FILE': 'That is not a results file from a V-ENT venue copy.',
    'OTHER_TOURNAMENT': 'That results file is for another tournament.',
    'FILE_TOO_LARGE': 'That file is too large to be a results file. Send the one the venue copy made.',
}


def _guard(request, tournament_id):
    user, error = actor_from_request(request)
    if error is not None:
        return None, None, error
    tournament = find(tournament_id)
    if tournament is None:
        return None, None, _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may(user, tournament, MANAGE):
        return None, None, _err('Only the organiser can do that.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    return user, tournament, None


@api_view(['GET'])
@limited('venue-snapshot', 10)
def snapshot(request, tournament_id):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    data = venue.snapshot(tournament)
    response = HttpResponse(json.dumps(data), content_type='application/json; charset=utf-8')
    name = '%s-venue-copy.json' % (tournament.slug or tournament.pk)
    response['Content-Disposition'] = 'attachment; filename="%s"' % name
    return response


@api_view(['POST'])
@limited('venue-results', 20)
def send_back(request, tournament_id):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    body = request.data if isinstance(request.data, dict) else {}
    upload = request.FILES.get('file') if hasattr(request, 'FILES') else None
    if upload is not None:
        # Its bytes and its size before a character of it is read (R70).
        code = file_refusal(upload, MAX_RESULTS_BYTES, ('text',))
        if code:
            code = 'FILE_TOO_LARGE' if code == 'FILE_TOO_LARGE' else 'NOT_A_RESULTS_FILE'
            return _err(_SAY[code], code)
    try:
        if upload is not None:
            data = json.loads(upload.read().decode('utf-8'))
        else:
            data = body.get('results')
            if isinstance(data, str):
                data = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return _err(_SAY['NOT_A_RESULTS_FILE'], 'NOT_A_RESULTS_FILE')
    preview = inputs.read_bool(body, 'preview', default=True)
    try:
        result = venue.apply_results(tournament, data, actor=user, commit=not preview)
    except venue.VenueError as exc:
        return _err(_SAY.get(exc.code, 'That file could not be used.'), exc.code)
    applied = result['counts'].get('APPLIED', 0)
    return _ok(result, ('Preview only. %d would be applied.' if preview else '%d applied.') % applied)
