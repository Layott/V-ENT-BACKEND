"""What two players need on the day: say they are here, and find the room.

eFootball's Friend Match room and FC Mobile's quick match code are how two
people on phones actually meet in the game. Until now the platform had no
place for either, so the code went through a group chat and a no-show was the
organiser's word against a player's. Now:

  * **Check in** on the match. When the stage sets check-in minutes, the clock
    starts once both sides are known, and a side that never checks in loses
    0-3 to one that did (EA's FC Pro rule). Neither checked in is left for the
    organiser, because ejecting both is a decision, not a timer.
  * **The room**: the host side (the stage says which) or staff posts the code
    and password. Only the two sides and staff ever see it.
  * **The place** (P4b): staff name the station and the wave, and neither a
    new time nor a new station may put a person or a station in two matches at
    once unless the organiser says to keep it (stations.py).
"""
from django.db import transaction
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth.actors import actor_from_request
from vent_auth.throttle import limited

from . import lookup, match_shape, match_start, results, stage_engine, stage_settings, stations
from .access import match_for, may_record_results
from .models import BracketMatch, TournamentDispute
from vent_auth import inputs


def _ok(data, message='OK'):
    return Response({'status': 'success', 'data': data, 'message': message})


def _err(message, code, http_status=status.HTTP_400_BAD_REQUEST, field=None):
    body = {'status': 'error', 'data': {}, 'message': message, 'code': code}
    if field:
        body['field'] = field
    return Response(body, status=http_status)


def _clash(found):
    """The refusal for a clash, carrying what it clashes with."""
    return Response({'status': 'error', 'data': {'clashes': found},
                     'message': 'That puts a person or a station in two matches at once.',
                     'code': 'MATCH_CLASH'}, status=status.HTTP_409_CONFLICT)


def _match(match_id, user):
    """(match, None), or (None, the refusal): `access.match_for` says whose it is."""
    match = match_for(match_id, user, match_shape.select_related(
        BracketMatch.objects.select_related('tournament')))
    if match is None:
        return None, _err('No such match.', 'MATCH_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return match, None


@api_view(['POST'])
def check_in(request, match_id):
    """POST /tournament/match/<id>/check-in/ - the caller's side is here."""
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    try:
        slot = stage_engine.check_in(match, user)
    except stage_engine.StageEngineError as exc:
        code_status = {'NOT_IN_THIS_MATCH': status.HTTP_403_FORBIDDEN,
                       'CHECK_IN_MISSED': status.HTTP_409_CONFLICT,
                       'MATCH_NOT_OPEN': status.HTTP_409_CONFLICT}
        said = {'CHECK_IN_MISSED': ('Check-in closed and the other side was there, so they '
                                    'were given the match. Ask the organiser if that is wrong.')}
        return _err(said.get(exc.code, 'You cannot check in to this match.'), exc.code,
                    code_status.get(exc.code, status.HTTP_400_BAD_REQUEST))
    match.refresh_from_db()
    return _ok({'slot': slot,
                'match': match_shape.match_row(match, private=True)}, 'Checked in.')


@api_view(['POST'])
def set_time(request, match_id):
    """POST /tournament/match/<id>/time/ - staff move one match.

    Body: {"scheduled_at": ISO instant, "allow_clash": bool}. The automatic
    time (the break after the players' last matches) only ever fills an empty
    time, so a time set here stays. The check-in window moves with it, and both
    sides are told. A time that puts a person in two matches at once, here or
    in a tournament joined by a feed, is refused with MATCH_CLASH unless
    allow_clash says to keep it.
    """
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    if not may_record_results(user, match.tournament):
        return _err('Only the people running this tournament can move a match.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    if match.status not in ('scheduled', 'in_progress'):
        return _err('This match is not open.', 'MATCH_NOT_OPEN', status.HTTP_409_CONFLICT)
    raw = inputs.read_text(request.data, 'scheduled_at', max_length=40)
    when = parse_datetime(raw) if raw else None
    if when is None or when.tzinfo is None:
        return _err('Say when the match starts.', 'MATCH_TIME_INVALID', field='scheduled_at')
    found = stations.clashes(match, when=when)
    if found and not inputs.read_bool(request.data, 'allow_clash'):
        return _clash(found)

    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
        locked.scheduled_at = when
        locked.check_in_deadline = None
        locked.save(update_fields=['scheduled_at', 'check_in_deadline'])
        stage_engine.arm_check_in(locked)
    match.refresh_from_db()

    try:
        from vent_auth.views_notifications import create_notification
        for side in (match.participant_1, match.participant_2):
            person = side.acting_user if side else None
            if person is not None and person.user_id != user.user_id:
                create_notification(
                    person.user_id, 'match', 'Your match time has changed',
                    body=match.tournament.tournament_title,
                    link='/tournaments/%s' % (match.tournament.slug or match.tournament_id),
                    metadata={'match_id': match.id,
                              'scheduled_at': match.scheduled_at.isoformat()})
    except Exception:                                           # noqa: BLE001
        pass
    return _ok({'match': match_shape.match_row(match, private=True), 'clashes': found},
               'Match moved.')


@api_view(['POST'])
def set_place(request, match_id):
    """POST /tournament/match/<id>/place/ - staff name the station and the wave.

    Body: {"station": text, "wave": text, "allow_clash": bool}, each label at
    most 40 characters; a key left out is left alone and a blank one clears it.
    A station already holding another open match inside the break is refused
    with MATCH_CLASH unless allow_clash says to keep it; so is a person due
    elsewhere, which only a match with a time can show.
    """
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    if not may_record_results(user, match.tournament):
        return _err('Only the people running this tournament can place a match.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    # A key sent blank clears the label, so presence decides, not emptiness.
    station = (inputs.read_text(request.data, 'station', max_length=40)
               if 'station' in request.data else None)
    wave = (inputs.read_text(request.data, 'wave', max_length=40)
            if 'wave' in request.data else None)
    try:
        found = stations.place(match, station=station, wave=wave,
                               allow_clash=lambda: inputs.read_bool(request.data, 'allow_clash'))
    except stations.PlaceRefused as exc:
        if exc.code == 'MATCH_CLASH':
            return _clash(exc.clashes)
        message, http = stations.REFUSALS[exc.code]
        return _err(message, exc.code, http)
    return _ok({'match': match_shape.match_row(match, private=True), 'clashes': found},
               'Match placed.')


@api_view(['POST'])
def live_score(request, match_id):
    """POST /tournament/match/<id>/live/ - the score while the match is played (B7).

    Body: {"score_p1": n, "score_p2": n} and, in a shoot-out,
    {"penalties_p1": n, "penalties_p2": n}. The match's own score: the broadcast
    reads it, and recording the result later is the same numbers. A scheduled
    match becomes "in progress" with its first live score. A finished one is
    refused; taking a result back is the reopen door.
    """
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    if not may_record_results(user, match.tournament):
        return _err('Only the people running this tournament can keep the score.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    if match.status not in ('scheduled', 'in_progress'):
        return _err('This match is not open.', 'MATCH_NOT_OPEN', status.HTTP_409_CONFLICT)
    if not (match.participant_1_id and match.participant_2_id):
        return _err('Both sides must be known before the match is played.', 'SIDES_NOT_KNOWN',
                    status.HTTP_409_CONFLICT)
    s1 = inputs.read_int(request.data, 'score_p1', required=True, minimum=0, maximum=999)
    s2 = inputs.read_int(request.data, 'score_p2', required=True, minimum=0, maximum=999)
    p1 = inputs.read_int(request.data, 'penalties_p1', minimum=0, maximum=99)
    p2 = inputs.read_int(request.data, 'penalties_p2', minimum=0, maximum=99)
    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
        if locked.status not in ('scheduled', 'in_progress'):
            return _err('This match is not open.', 'MATCH_NOT_OPEN', status.HTTP_409_CONFLICT)
        try:
            results.check_live_score(locked, s1, s2)
        except results.ResultError as exc:
            return _err(exc.message, exc.code, field=exc.field)
        locked.score_p1, locked.score_p2 = s1, s2
        fields = ['score_p1', 'score_p2']
        if 'penalties_p1' in request.data or 'penalties_p2' in request.data:
            locked.penalties_p1, locked.penalties_p2 = p1, p2
            fields += ['penalties_p1', 'penalties_p2']
        match_start.mark(locked, fields)
        locked.save(update_fields=fields)
    match.refresh_from_db()
    return _ok({'match': match_shape.match_row(match, private=True)}, 'Score updated.')


def _start(request, match_id, taking_back):
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    if not may_record_results(user, match.tournament):
        return _err('Only the people running this tournament can start a match.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    refused, said = match_start.press(match, request.data, taking_back)
    if refused:
        code, message, http, data = refused
        return Response({'status': 'error', 'code': code, 'message': message,
                         'data': data or {}}, status=http)
    return _ok({'match': match_shape.match_row(match, private=True)}, said)


@api_view(['POST'])
@limited('match_start', 120)
def start_match(request, match_id):
    """POST /tournament/match/<id>/start/ - staff say it is being played (inbox 758).

    No score is written, and pressing it twice is harmless. A station with
    another match being played on it is refused with STATION_BUSY and that
    match, unless {"allow_clash": true} says to start this one as well.
    """
    return _start(request, match_id, False)


@api_view(['POST'])
@limited('match_start', 120)
def undo_start(request, match_id):
    """POST /tournament/match/<id>/start/undo/ - a wrong press, taken back
    while there is no score."""
    return _start(request, match_id, True)


@api_view(['POST'])
@limited('match_half_time', 30)
def set_half_time(request, match_id):
    """POST /tournament/match/<id>/half-time/ - staff write the half-time score.

    Body: {"half_time": [{"game": 1, "p1": 1, "p2": 0}]}, the whole list; [] takes
    it off. It ends nothing and moves nobody on (inbox 653).
    """
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    if not may_record_results(user, match.tournament):
        return _err('Only the people running this tournament can record that.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    if 'half_time' not in request.data:
        return _err('Say what the half-time score was.', 'VALIDATION_FAILED', field='half_time')
    try:
        with transaction.atomic():
            locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
            results.set_half_times(locked, request.data.get('half_time'), user)
    except results.ResultError as exc:
        return _err(exc.message or 'That half-time score cannot stand for this match.', exc.code,
                    status.HTTP_403_FORBIDDEN if exc.code == 'OWN_DISPUTE'
                    else status.HTTP_409_CONFLICT if exc.code in ('HALF_TIME_OFF', 'STATE_CONFLICT',
                                                                  'PARTICIPANTS_NOT_SET')
                    else status.HTTP_400_BAD_REQUEST, field=exc.field)
    match.refresh_from_db()
    return _ok({'match': match_shape.match_row(match, private=True)}, 'Half-time score saved.')


@api_view(['POST'])
def set_room(request, match_id):
    """POST /tournament/match/<id>/room/ - post the room code and password.

    Who may: staff always; of the two players, the side the stage names as
    host ('p1' by default, the first-listed side, as in "home"). Anybody else
    is refused, and a stranger cannot even learn whether there is a room.
    """
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    staff = may_record_results(user, match.tournament)
    slot = match.participant_owned_by(user)
    if not staff and slot is None:
        return _err('This is not your match.', 'NOT_IN_THIS_MATCH',
                    status.HTTP_403_FORBIDDEN)
    host = stage_settings.of_match(match).get('room_host', 'p1')
    if not staff and host != 'p%s' % slot:
        return _err('The other side hosts the room for this match.', 'NOT_THE_HOST',
                    status.HTTP_403_FORBIDDEN)
    if match.status not in ('scheduled', 'in_progress'):
        return _err('This match is not open.', 'MATCH_NOT_OPEN', status.HTTP_409_CONFLICT)

    code = inputs.read_text(request.data, 'room_code', max_length=64)
    password = inputs.read_text(request.data, 'room_password', max_length=64)
    if not code:
        return _err('Say what the room is.', 'ROOM_CODE_REQUIRED', field='room_code')
    if len(code) > 64 or len(password) > 64:
        return _err('That is too long for a room code.', 'TOO_LONG', field='room_code')

    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
        locked.room_code = code
        locked.room_password = password
        locked.save(update_fields=['room_code', 'room_password'])
    match.refresh_from_db()

    # Tell the opponent, who is the one waiting for it. Swallowed: a failed
    # notification must not lose a room code somebody just typed.
    try:
        from vent_auth.views_notifications import create_notification
        other = match.participant_2 if slot == 1 else match.participant_1
        person = other.acting_user if other else None
        if person is not None and person.user_id != user.user_id:
            create_notification(
                person.user_id, 'match',
                'Your match room is ready',
                body=match.tournament.tournament_title,
                link='/tournaments/%s' % (match.tournament.slug or match.tournament_id),
                metadata={'match_id': match.id})
    except Exception:                                           # noqa: BLE001
        pass
    return _ok({'match': match_shape.match_row(match, private=True)}, 'Room posted.')


@api_view(['POST'])
def neither_turned_up(request, match_id):
    """POST /tournament/match/<id>/neither/ - staff close a match neither side
    came to. No score is made up: nobody goes through, and whoever was waiting
    for the winner gets a walkover. Taking the result off undoes it."""
    user, err = actor_from_request(request)
    if err:
        return err
    match, err = _match(match_id, user)
    if err:
        return err
    if not may_record_results(user, match.tournament):
        return _err('Only the people running this tournament can record that.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    # A side that was there on time has the match already.
    stage_engine.settle_no_show(match)
    try:
        with transaction.atomic():
            locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
            results.record_neither(locked, user)
    except results.ResultError as exc:
        return _err(exc.message, exc.code, status.HTTP_409_CONFLICT)
    match.refresh_from_db()
    return _ok({'match': match_shape.match_row(match, private=True)},
               'Recorded: neither side turned up.')


@api_view(['POST'])
def rule_on_dispute(request, tournament_id, match_id, dispute_id):
    """POST /tournament/<ref>/matches/<mid>/disputes/<did>/rule/ - the
    organiser's side upholds or dismisses a dispute.

    Body: {"ruling": "upheld"|"dismissed", "note": text}. Asked of whoever
    records results; somebody playing in the match cannot rule on it unless
    they also run the tournament.
    """
    user, err = actor_from_request(request)
    if err:
        return err
    tournament = lookup.find(tournament_id)
    if tournament is None:
        return _err('No such tournament.', 'TOURNAMENT_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may_record_results(user, tournament):
        return _err('Only the people running this tournament can settle a dispute.',
                    'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    dispute = (TournamentDispute.objects.select_related('match', 'raised_by')
               .filter(pk=dispute_id, match_id=match_id, tournament=tournament).first())
    if dispute is None:
        return _err('No such dispute on this match.', 'DISPUTE_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)
    if results.only_reads(dispute.match, user):
        return _err('You play in this match, so somebody else has to settle it.',
                    'OWN_DISPUTE', status.HTTP_403_FORBIDDEN)
    ruling = inputs.read_text(request.data, 'ruling', max_length=20)
    if ruling not in results.RULINGS:
        return _err('Say whether the dispute is upheld or dismissed.', 'VALIDATION_FAILED',
                    field='ruling')
    if dispute.status not in results.OPEN_DISPUTE:
        return _err('This dispute is already settled.', 'DISPUTE_SETTLED',
                    status.HTTP_409_CONFLICT)
    note = inputs.read_text(request.data, 'note', max_length=500)
    try:
        results.rule_on_dispute(dispute, results.RULINGS[ruling], note, user)
    except results.ResultError as exc:
        return _err(exc.message, exc.code, status.HTTP_409_CONFLICT)
    match = dispute.match
    match.refresh_from_db()
    return _ok({'dispute': results.dispute_row(dispute),
                'match': match_shape.match_row(match, private=True)},
               'Dispute %s.' % ruling)
