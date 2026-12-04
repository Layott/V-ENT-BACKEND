"""The doors of the registration import. `intake.py` does the work.

    POST /tournament/<ref>/intake/read/      a file or pasted text -> headings, rows, a first mapping
    POST /tournament/<ref>/intake/preview/   rows + mapping -> what each row would become; writes nothing
    POST /tournament/<ref>/intake/import/    rows + mapping -> the entrants, row by row
    GET  /tournament/intake/mappings/        my saved mappings
    POST /tournament/intake/mappings/        save one {name, columns}
    DELETE /tournament/intake/mappings/<id>/ remove one of mine

Putting people into a tournament is the `place` right (the organiser, an admin,
or a helper given it), the same right that draws the bracket. A mapping belongs
to the person who saved it and nobody else can read or delete it (R58, R88).
"""
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth import inputs
from vent_auth.actors import actor_from_request

from . import intake
from .access import may
from .lookup import find
from .models import RegistrationIntakeMapping


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message})


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, extra=None):
    return Response({'status': 'error', 'code': code, 'message': message,
                     'data': extra or {}}, status=http)


# The sentence each refusal carries. The screen translates by code.
_SAY = {
    'NO_ROWS': 'There are no rows in that list.',
    'TOO_MANY_ROWS': 'That list has more than %d rows.' % intake.MAX_ROWS,
    'TOO_MANY_COLUMNS': 'That list has more than %d columns.' % intake.MAX_COLUMNS,
    'FILE_TOO_BIG': 'That file is larger than 5 MB.',
    'NOT_READABLE': 'That file could not be read. Send a CSV, Excel or JSON file, or paste the rows.',
    'LIST_NOT_FOUND': 'No list of players was found in that JSON.',
    'MAPPING_NOT_AN_OBJECT': 'The columns were not sent as a list of headings.',
    'UNKNOWN_FIELD': 'One column points at a field that does not exist.',
    'FIELD_TWICE': 'Two columns point at the same field.',
    'NO_NAME_COLUMN': 'Point at least one column at a gamer tag, username, name or email.',
    'ROWS_NOT_A_LIST': 'The rows were not sent as a list.',
}


def _refuse(error):
    return _err(_SAY.get(error.code, 'That list could not be used.'), error.code,
                extra={'detail': error.detail} if error.detail else None)


def _guard(request, tournament_id):
    """(user, tournament, error). The organiser's place right, or a refusal."""
    user, error = actor_from_request(request)
    if error is not None:
        return None, None, error
    tournament = find(tournament_id)
    if tournament is None:
        return None, None, _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may(user, tournament, 'place'):
        return None, None, _err('Only the organiser or a helper who places entrants can do that.',
                                'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    return user, tournament, None


def _rows(request):
    rows = request.data.get('rows')
    if not isinstance(rows, list):
        raise intake.IntakeError('ROWS_NOT_A_LIST')
    if len(rows) > intake.MAX_ROWS:
        raise intake.IntakeError('TOO_MANY_ROWS')
    clean = []
    for row in rows:
        if isinstance(row, dict):
            clean.append({str(k)[:200]: v if isinstance(v, (str, int, float)) or v is None else str(v)
                          for k, v in list(row.items())[:intake.MAX_COLUMNS]})
    if not clean:
        raise intake.IntakeError('NO_ROWS')
    return clean


def _fields():
    return [{'key': key, 'label': label, 'help': why} for key, label, why in intake.FIELDS]


def _mapping_row(row):
    return {'id': row.id, 'name': row.name, 'columns': row.columns,
            'updated_at': row.updated_at}


@api_view(['POST'])
def read(request, tournament_id):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    has_headings = inputs.read_bool(request.data, 'has_headings', default=True)
    path = inputs.read_text(request.data, 'path', max_length=200)
    try:
        upload = request.FILES.get('file')
        if upload is not None:
            table = intake.read_file(upload, has_headings, path)
        else:
            text = request.data.get('text')
            if not isinstance(text, str):
                raise intake.IntakeError('NO_ROWS')
            if len(text.encode('utf-8')) > intake.MAX_BYTES:
                raise intake.IntakeError('FILE_TOO_BIG')
            table = intake.read_text(text, has_headings)
    except intake.IntakeError as e:
        return _refuse(e)

    columns = intake.guess(table['headings'])
    # A saved mapping fills every heading it knows; anything new keeps the guess.
    chosen = None
    mapping_id = request.data.get('mapping_id')
    if mapping_id not in (None, ''):
        # rls: a saved mapping is read only through owner=user, the signed-in organiser _guard
        # returned after may('manage'); another person's mapping id finds nothing.
        chosen = RegistrationIntakeMapping.objects.filter(owner=user, pk=mapping_id).first() \
            if str(mapping_id).isdigit() else None
        if chosen is not None:
            for heading in table['headings']:
                if chosen.columns.get(heading) in intake.FIELD_KEYS:
                    columns[heading] = chosen.columns[heading]
    return _ok({'headings': table['headings'], 'rows': table['rows'],
                'row_count': len(table['rows']), 'columns': columns,
                'mapping_id': chosen.id if chosen else None, 'fields': _fields()},
               'Read %d rows.' % len(table['rows']))


def _run(request, tournament_id, commit):
    user, tournament, error = _guard(request, tournament_id)
    if error is not None:
        return error
    try:
        rows = _rows(request)
        columns = request.data.get('columns')
        result = intake.apply(tournament, rows, columns, commit=commit, actor=user)
    except intake.IntakeError as e:
        return _refuse(e)
    if commit:
        name = inputs.read_text(request.data, 'save_as', max_length=80)
        if name:
            RegistrationIntakeMapping.objects.update_or_create(
                owner=user, name=name, defaults={'columns': intake.clean_columns(columns, list(columns))})
        added = sum(1 for r in result['rows'] if r.get('done'))
        return _ok(result, '%d added.' % added)
    return _ok(result, 'Preview only. Nothing was saved.')


@api_view(['POST'])
def preview(request, tournament_id):
    return _run(request, tournament_id, commit=False)


@api_view(['POST'])
def run_import(request, tournament_id):
    return _run(request, tournament_id, commit=True)


@api_view(['GET', 'POST'])
def mappings(request):
    user, error = actor_from_request(request)
    if error is not None:
        return error
    if request.method == 'GET':
        rows = RegistrationIntakeMapping.objects.filter(owner=user)[:50]
        return _ok({'mappings': [_mapping_row(r) for r in rows]})
    name = inputs.read_text(request.data, 'name', max_length=80, required=False)
    columns = request.data.get('columns')
    if not name:
        return _err('Give the mapping a name.', 'NAME_REQUIRED')
    if not isinstance(columns, dict) or not columns:
        return _err(_SAY['MAPPING_NOT_AN_OBJECT'], 'MAPPING_NOT_AN_OBJECT')
    try:
        clean = intake.clean_columns(columns, list(columns)[:intake.MAX_COLUMNS])
    except intake.IntakeError as e:
        return _refuse(e)
    row, made = RegistrationIntakeMapping.objects.update_or_create(
        owner=user, name=name, defaults={'columns': clean})
    return _ok(_mapping_row(row), 'Mapping saved.' if made else 'Mapping updated.')


@api_view(['DELETE'])
def mapping_detail(request, mapping_id):
    user, error = actor_from_request(request)
    if error is not None:
        return error
    # Somebody else's mapping and a missing one answer the same (R88).
    deleted, _ = RegistrationIntakeMapping.objects.filter(owner=user, pk=mapping_id).delete()
    if not deleted:
        return _err('Mapping not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return _ok({}, 'Mapping removed.')
