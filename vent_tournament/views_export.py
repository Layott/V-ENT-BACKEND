"""Taking the data out.

PRD: "extract data from the platform in different forms... Excel or CSV Formats:
Exportable spreadsheets providing detailed results and statistics."

CSV first, because it opens in Excel, Sheets, Numbers and a text editor, and
because the organiser's next step is almost always a pivot table or a mail
merge.

The spec also asks for "Documents (PDF, DOCX)", and that is a different job
from a spreadsheet: a sheet is for working on, a document is for SENDING - to a
sponsor, to a venue, to a federation. So the same three sheets come out as
xlsx, docx and pdf through `documents.py`, which is the one place in this repo
that knows how to write any of those. CSV stays free; the formatted document is
one of the things the spec marks premium.

Three sheets answer the three questions an organiser is asked after an event:
who entered, what happened, and where does that leave everybody. Build list B11
(the record of the day, 4 December 2026) added the places with their prizes, an
activity sheet of every result entered and taken back, and `sheet=everything`
for all of them in one file.

Organiser only. A participant list carries contact details somebody handed over
to enter a competition, not to be published.
"""
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth.actors import actor_from_request, may_override
from vent_auth import premium

from .access import runs_it
from . import documents
from .models import BracketEdit, BracketMatch, TieFixture, Tournament, TournamentRegistration
from .results import half_text
from .services import league
from vent_auth import inputs


def _err(message, code, http=status.HTTP_400_BAD_REQUEST):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': {}},
                    status=http)


def _tournament(ref):
    from vent_auth.slugs import resolve_or_redirect
    try:
        found, _moved = resolve_or_redirect(
            ref, entity_type='tournament', id_field='tournament_id',
            model=Tournament)
        if found is not None:
            return found
    except Exception:
        pass
    from .lookup import find

    # One resolver, in lookup.py, which reads the slug history; this copy
    # did not (18 September 2026).
    return find(ref)


def _organiser(request, tournament):
    user, err = actor_from_request(request)
    if err:
        return None, err
    if runs_it(user, tournament):
        return user, None
    if may_override(user, 'cancel_tournament'):
        return user, None
    return None, _err('Only the tournament organizer can export this.',
                      'ONLY_TOURNAMENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)


def _entrant_name(reg):
    # `entrant_name` covers a club, a lone player and a squad. Branching
    # here by hand is how a squad came back blank.
    if reg is None:
        return ''
    return getattr(reg, 'entrant_name', '') or ''


#: What each sheet is called on the front of a document. A file somebody is
#: sent has to say what it is; a CSV never needed a title and a PDF always does.
SHEET_TITLES = {
    'participants': 'Participants',
    'results': 'Results',
    'standings': 'Standings',
    'places': 'Places',
    'activity': 'Activity',
}


def _deliver(tournament, sheet, header, rows, wanted):
    """The same rows, in whichever format was asked for.

    Written once rather than per sheet: three sheets times five formats is
    fifteen places to get a filename wrong, and the filename is the only thing
    the person who receives it sees before they open it.
    """
    stem = tournament.slug or str(tournament.pk)
    name = '%s-%s' % (stem, sheet)
    title = '%s: %s' % (tournament.tournament_title,
                        SHEET_TITLES.get(sheet, sheet))

    if wanted == 'csv':
        return documents.as_csv(header, rows, '%s.csv' % name)
    if wanted == 'xlsx':
        return documents.as_xlsx(header, rows, '%s.xlsx' % name,
                                 sheet_title=SHEET_TITLES.get(sheet, sheet))
    if wanted == 'docx':
        return documents.as_docx(title, header, rows, '%s.docx' % name)
    if wanted == 'pdf':
        return documents.as_pdf(title, header, rows, '%s.pdf' % name)
    # Unreachable: the caller has already checked the name against FORMATS.
    return documents.as_csv(header, rows, '%s.csv' % name)


@api_view(['GET'])
def export_tournament(request, tournament_id):
    """One sheet, `?sheet=participants|results|standings|places|activity`,
    or `?sheet=everything` for all of them in one file (build list B11).

    Not `?format=`: DRF reserves that name for content negotiation and answers
    404 for a renderer it does not have.
    """
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    _user, err = _organiser(request, tournament)
    if err:
        return err

    sheet = inputs.read_text(request.GET, 'sheet', max_length=40, default='participants').lower()

    if sheet == 'available':
        return Response({'status': 'success', 'message': 'The sheets with something in them.',
                         'data': {'sheets': _ready(tournament, request)}})

    # `?as=`, not `?format=`: DRF reserves that name for content negotiation
    # and answers 404 for a renderer it does not have.
    wanted = documents.FORMATS.get(
        inputs.read_text(request.GET, 'as', max_length=10, default='csv').lower())
    if wanted is None:
        return _err('That is not a format this exports as. Ask for csv, xlsx, '
                    'docx or pdf.', 'UNKNOWN_FORMAT')
    if wanted == 'txt':
        return _err('A sheet of results is not a list of lines. Ask for csv, '
                    'xlsx, docx or pdf.', 'UNKNOWN_FORMAT')

    # Checked before the rows are read, so a refusal costs nobody a query.
    if wanted in ('xlsx', 'docx', 'pdf') and not premium.has_premium(tournament):
        return Response(premium.refuse('export_documents'),
                        status=status.HTTP_402_PAYMENT_REQUIRED)

    if sheet == 'everything':
        # One download for everything (build list B11): a zip of CSVs, free,
        # or one workbook with a tab per sheet, premium like any Excel.
        stem = tournament.slug or str(tournament.pk)
        built = [(name, SHEET_TITLES[name]) + SHEETS[name](tournament, request)
                 for name in SHEET_ORDER]
        if wanted == 'csv':
            return documents.as_zip(
                [('%s-%s.csv' % (stem, name), documents.csv_text(header, rows))
                 for name, _title, header, rows in built],
                '%s-everything.zip' % stem)
        if wanted == 'xlsx':
            return documents.as_workbook(
                [(title, header, rows) for _name, title, header, rows in built],
                '%s-everything.xlsx' % stem)
        return _err('Everything comes as a zip of spreadsheets or one Excel '
                    'workbook. Ask for csv or xlsx.', 'UNKNOWN_FORMAT')

    build = SHEETS.get(sheet)
    if build is None:
        return _err('Ask for participants, results, standings, places, activity '
                    'or everything.', 'VALIDATION_ERROR')
    header, rows = build(tournament, request)
    return _deliver(tournament, sheet, header, rows, wanted)


def _participants(tournament, request):
    rows = (TournamentRegistration.objects.filter(tournament=tournament)
            .select_related('team', 'user').order_by('registered_at'))
    return (
        ['registration_id', 'type', 'name', 'email', 'status',
         'entry_fee_paid', 'seed', 'registered_at'],
        [[
            r.pk,
            # `entrant_kind` knows a squad; this read 'player' for one.
            'team' if r.entrant_kind == 'team' else r.entrant_kind,
            _entrant_name(r),
            r.user.email if r.user_id else '',
            r.status_said,
            'yes' if r.entry_fee_paid else 'no',
            r.seed if r.seed is not None else '',
            r.registered_at.isoformat() if r.registered_at else '',
        ] for r in rows])


def _when(value):
    return value.isoformat() if value else ''


def _pens(value):
    return '' if value is None else value


def _reopen_counts(tournament):
    """How many times each match's result was taken back (B10's record)."""
    counts = {}
    for detail in (BracketEdit.objects.filter(tournament=tournament, kind='reopen')
                   .values_list('detail', flat=True)):
        match_id = (detail or {}).get('match')
        if match_id:
            counts[match_id] = counts.get(match_id, 0) + 1
    return counts


def _results(tournament, request):
    # One row per MATCH, not per fixture. On an aggregate league a fixture
    # is several matches, and a sheet that collapsed them would throw away
    # exactly the detail somebody exports results to look at. The columns
    # after `status` came with B11 (the record of the day): who won, the
    # shoot-out, the station, who entered it and when, and how many times it
    # was taken back. Added at the end, so a sheet somebody already maps by
    # column keeps working.
    reopens = _reopen_counts(tournament)
    rows = []
    for tie in (BracketMatch.objects.filter(tournament=tournament)
                .select_related('participant_1__team', 'participant_1__user',
                                'participant_2__team', 'participant_2__user',
                                'winner__team', 'winner__user', 'recorded_by')
                .order_by(*BracketMatch.SCHEDULE_ORDER)):
        tail = [
            _entrant_name(tie.winner),
            _pens(tie.penalties_p1), _pens(tie.penalties_p2),
            tie.station or '',
            tie.recorded_by.username if tie.recorded_by_id else '',
            _when(tie.recorded_at),
            _when(tie.completed_at),
            reopens.get(tie.pk, 0),
            half_text(tie.half_time),
        ]
        seats = list(TieFixture.objects.filter(tie=tie)
                     .select_related('player_1', 'player_2').order_by('slot'))
        if seats:
            for seat in seats:
                rows.append([
                    tie.pk, tie.round_number, tie.match_number,
                    tie.day.isoformat() if tie.day else '',
                    tie.running_order,
                    seat.slot,
                    _entrant_name(tie.participant_1),
                    seat.player_1.username if seat.player_1_id else '',
                    seat.goals_1,
                    seat.goals_2,
                    seat.player_2.username if seat.player_2_id else '',
                    _entrant_name(tie.participant_2),
                    seat.status,
                ] + tail)
        else:
            rows.append([
                tie.pk, tie.round_number, tie.match_number,
                tie.day.isoformat() if tie.day else '',
                tie.running_order,
                '',
                _entrant_name(tie.participant_1), '',
                tie.score_p1, tie.score_p2,
                '', _entrant_name(tie.participant_2),
                tie.status,
            ] + tail)
    return ([
        'fixture_id', 'round', 'match_number', 'day', 'running_order',
        'seat', 'side_1', 'player_1', 'goals_1', 'goals_2', 'player_2',
        'side_2', 'status',
        'winner', 'penalties_1', 'penalties_2', 'station', 'recorded_by',
        'recorded_at', 'completed_at', 'times_reopened', 'half_time',
    ], rows)


def _standings(tournament, request):
    teams = league.team_table(tournament)
    players = league.player_table(tournament)
    rows = []
    for table_name, table in (('team', teams), ('player', players)):
        for row in table:
            rows.append([
                table_name, row.get('position'), row.get('name'),
                row.get('played'), row.get('won'), row.get('drawn'),
                row.get('lost'), row.get('goals_for'),
                row.get('goals_against'), row.get('goal_difference'),
                row.get('points'),
            ])
    return ([
        'table', 'position', 'name', 'played', 'won', 'drawn', 'lost',
        'goals_for', 'goals_against', 'goal_difference', 'points',
    ], rows)


def _places(tournament, request):
    # The same places the broadcast and the payout read (knockout_feed.places):
    # final positions once the tournament has written them, the live standings
    # before that. Five places sharing fifth come out as five rows at 5.
    from .knockout_feed import places
    return (
        ['place', 'name', 'tag', 'prize', 'currency', 'prize_coins', 'prize_extras', 'qualified'],
        [[p.get('place'), p.get('name', ''), p.get('tag', ''), p.get('prize', ''),
          p.get('prize_currency', ''), p.get('prize_vc', ''), p.get('prize_extras', ''),
          'yes' if p.get('qualified') else 'no']
         for p in places(tournament, request)])


def _score_line(p1, p2, score, penalties, half=None):
    line = '%s %s-%s %s' % (p1 or 'TBD', score[0], score[1], p2 or 'TBD')
    if half:
        line += ' (half time %s)' % half_text(half)
    if penalties and any(v is not None for v in penalties):
        line += ' (penalties %s-%s)' % (_pens(penalties[0]), _pens(penalties[1]))
    return line


def _edit_summary(kind, detail):
    """One plain line for a change, where the change has a shape worth saying."""
    if kind == 'reopen':
        was = detail.get('was') or {}
        line = 'Was %s' % _score_line(was.get('p1'), was.get('p2'),
                                      was.get('score') or ['', ''], was.get('penalties'),
                                      was.get('half_time'))
        if was.get('recorded_by'):
            line += ', entered by %s' % was['recorded_by']
        if detail.get('because'):
            line += '; taken back with match %s' % detail['because']
        return line
    if kind == 'dispute':
        line = 'Upheld' if detail.get('ruling') == 'upheld' else 'Dismissed'
        return '%s: %s' % (line, detail['note']) if detail.get('note') else line
    import json
    rest = {k: v for k, v in detail.items() if k != 'match'}
    return json.dumps(rest, sort_keys=True, default=str)[:300] if rest else ''


def _activity(tournament, request):
    """Everything that happened to the results, oldest first: each result as
    it was entered, each one taken back (with what it said), and every other
    change to the bracket. B10 keeps the old result in the record; this is
    where it is read."""
    labels = dict(BracketEdit.KINDS)
    events = []
    for m in (BracketMatch.objects.filter(tournament=tournament, recorded_at__isnull=False)
              .select_related('participant_1__team', 'participant_1__user',
                              'participant_2__team', 'participant_2__user', 'recorded_by')):
        events.append((m.recorded_at, [
            _when(m.recorded_at), m.recorded_by.username if m.recorded_by_id else '',
            'Result entered', m.pk, m.round_number, m.match_number,
            _score_line(_entrant_name(m.participant_1), _entrant_name(m.participant_2),
                        [m.score_p1, m.score_p2], [m.penalties_p1, m.penalties_p2], m.half_time),
        ]))
    for edit in (BracketEdit.objects.filter(tournament=tournament)
                 .select_related('user')):
        detail = edit.detail or {}
        was = detail.get('was') or {}
        if edit.kind == 'reopen' and was.get('recorded_at'):
            # The result that was taken back, at the time it was entered.
            from django.utils.dateparse import parse_datetime
            at = parse_datetime(was['recorded_at'])
            if at is not None:
                events.append((at, [
                    was['recorded_at'], was.get('recorded_by') or '',
                    'Result entered (later taken back)', detail.get('match', ''),
                    was.get('round_number', ''), was.get('match_number', ''),
                    _score_line(was.get('p1'), was.get('p2'), was.get('score') or ['', ''],
                                was.get('penalties'), was.get('half_time')),
                ]))
        events.append((edit.at, [
            _when(edit.at), edit.user.username if edit.user_id else '',
            labels.get(edit.kind, edit.kind), detail.get('match', ''),
            was.get('round_number', ''), was.get('match_number', ''),
            _edit_summary(edit.kind, detail),
        ]))
    events.sort(key=lambda pair: pair[0])
    return (['at', 'by', 'what', 'match_id', 'round', 'match_number', 'detail'],
            [row for _at, row in events])


#: Every sheet, one builder each, read by the single-sheet door and by
#: `everything`. A sheet added here is in the download for everything the
#: same day.
SHEETS = {
    'participants': _participants,
    'results': _results,
    'standings': _standings,
    'places': _places,
    'activity': _activity,
}
SHEET_ORDER = ['participants', 'results', 'places', 'standings', 'activity']


def _ready(tournament, request):
    """The sheets worth downloading now, in order. A table of noughts before the
    first result is a file with nothing in it, so what is played decides."""
    from . import br_engine
    matches = BracketMatch.objects.filter(tournament=tournament)
    played = (matches.filter(status='completed').exists()
              or TieFixture.objects.filter(tie__tournament=tournament, status='completed').exists())
    lobbies = any(br_engine.has_results(stage)
                  for stage in tournament.stages.filter(format='battle_royale'))
    ready = {
        'participants': tournament.registrations.exists(),
        'results': played,
        'places': (played or lobbies) and bool(_places(tournament, request)[1]),
        'standings': played and bool(_standings(tournament, request)[1]),
        'activity': (matches.filter(recorded_at__isnull=False).exists()
                     or BracketEdit.objects.filter(tournament=tournament).exists()),
    }
    return [name for name in SHEET_ORDER if ready[name]]
