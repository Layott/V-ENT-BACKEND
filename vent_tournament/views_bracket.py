import pathlib
"""Tournament lifecycle endpoints: bracket generation, participant-driven match
scoring (report/confirm), disputes, prize distribution, and organizer cancel.

Auth: Bearer `login_session_token` (16-char), 120-minute expiry - same pattern as
the rest of vent_tournament. Envelope: {status, data, message[, code]}.
"""
from datetime import timedelta
from vent_auth.views_helpers import session_timeout_minutes

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import (
    Tournament, TournamentRegistration, BracketMatch, TournamentDispute, MatchScore,
)
from . import bracket_edit, formats, results
from . import match_shape
from .access import match_for
from .services import bracket as bracket_service
from .services import prizes as prize_service
from .services import wallet as wallet_service
from vent_auth.models import Users

from . import lookup
from vent_auth.text import count as _count
from vent_auth import uploads
from vent_auth import inputs

SESSION_TIMEOUT = timedelta(minutes=session_timeout_minutes())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ok(data=None, message='', code=None, http_status=http.HTTP_200_OK):
    body = {'status': 'success', 'data': data if data is not None else {}, 'message': message}
    return Response(body, status=http_status)


def _err(message, code, http_status, field_errors=None, data=None):
    data = dict(data or {})
    if field_errors:
        data['field_errors'] = field_errors
    return Response(
        {'status': 'error', 'data': data, 'message': message, 'code': code},
        status=http_status,
    )


def _authenticate(request):
    """Return (user, None) or (None, error_response)."""
    header = request.headers.get('Authorization')
    if not header or not header.startswith('Bearer '):
        return None, _err('Authorization header is required', 'UNAUTHORIZED', http.HTTP_401_UNAUTHORIZED)
    token = header.split(' ', 1)[1].strip()
    if not token:
        return None, _err('Authorization header is required', 'UNAUTHORIZED', http.HTTP_401_UNAUTHORIZED)
    user = Users.objects.filter(login_session_token=token).first()
    if user is None:
        return None, _err('Invalid session token', 'UNAUTHORIZED', http.HTTP_401_UNAUTHORIZED)
    if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > SESSION_TIMEOUT:
        return None, _err('Session token has expired', 'SESSION_EXPIRED', http.HTTP_401_UNAUTHORIZED)
    return user, None


def _match_number_label(match):
    return {'round_number': match.round_number, 'match_number': match.match_number,
            'bracket_side': match.bracket_side}


def _participant_brief(reg):
    # Through the shared accessors: a hand-built branch here knew teams and
    # lone players only, so a squad came back as 'unknown' with no name.
    if reg is None:
        return None
    return {'registration_id': reg.id, 'type': reg.entrant_kind,
            'id': reg.entrant_id, 'name': match_shape.names(reg)[0]}


def _notify_dispute_raised(tournament, match):
    """Fire-and-forget: tell the tournament organizer a dispute was opened.
    Never breaks the dispute flow if the notification insert fails."""
    try:
        from vent_auth.views_notifications import create_notification
        create_notification(
            tournament.tournament_creator_id, 'dispute',
            f'New dispute on {tournament.tournament_title}',
            # The match in the organiser's own console, which they can open;
            # the admin queue is V-ENT's.
            link='/tournaments/%s/manage?tab=match-control&match=%s' % (
                tournament.slug or tournament.tournament_id, match.id),
            metadata={'tournament_id': tournament.tournament_id, 'match_id': match.id},
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# N1 - Generate bracket
# ---------------------------------------------------------------------------

# Kept in step with the frontend's uploadSpecs: PNG, JPG or WebP, up to 5 MB.
EVIDENCE_MAX_BYTES = 5 * 1024 * 1024


def _check_evidence_file(upload):
    """None when the file is fine, otherwise the sentence to send back."""
    # The bytes, not the content type the device claimed (R70).
    code = uploads.image_refusal(upload, EVIDENCE_MAX_BYTES)
    if code == 'IMAGE_TOO_LARGE':
        return 'The screenshot must be 5 MB or smaller.'
    if code:
        return 'The screenshot must be a PNG, JPG or WebP image.'
    return None


def _store_evidence(upload):
    """Save the screenshot and return the URL that will be stored on the score.

    Everything downstream reads `evidence_url`, so an uploaded file becomes a
    URL here and nothing else has to change.
    """
    import uuid as _uuid

    from django.conf import settings
    from django.core.files.storage import default_storage

    suffix = pathlib.Path(upload.name or '').suffix.lower() or '.png'
    name = 'match_evidence/%s%s' % (_uuid.uuid4().hex, suffix)
    saved = default_storage.save(name, upload)
    return '%s%s' % (settings.MEDIA_URL, saved)


@api_view(['POST'])
def generate_bracket(request, tournament_id):
    """POST /tournament/<id>/generate-bracket/ - organizer closes registration and
    builds the bracket tree."""
    user, err = _authenticate(request)
    if err:
        return err

    tournament = lookup.find(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'NOT_FOUND', http.HTTP_404_NOT_FOUND)

    # Placing the entrants into a bracket is 'place' (P7): the organiser, an
    # admin, or a helper given it.
    from .access import may
    if not may(user, tournament, 'place'):
        return _err('Only the tournament organizer can generate the bracket', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)
    refusal = bracket_edit.lifecycle_refusal(tournament)
    if refusal:
        return _err(bracket_edit.SENTENCES[refusal], refusal, http.HTTP_409_CONFLICT)

    # A format that needs a stage's own settings, or ends with several winners,
    # is played in stages (brackets 720, K3). The catalogue says which.
    bracket_service.drop_stale_one_format_stage(tournament)
    # A vote whose moment has come is settled here as it is on Brackets (K55).
    from . import format_later
    format_later.sweep(tournament)
    first = tournament.stages.order_by('order').first()
    if first is None:
        fmt = formats.get(bracket_service.normalize_bracket_type(tournament.bracket_type))
        if fmt is not None and not fmt.runs_alone:
            return _err(f'{fmt.label} is set up in stages. Open Brackets and press '
                        'Run this in stages.', 'FORMAT_NEEDS_STAGES', http.HTTP_409_CONFLICT)

    # A check-in window that nobody closes is a check-in window that does
    # nothing. If entrants have not checked in and the window has passed, say
    # so rather than seeding a bracket full of people who are not there.
    from . import options as tournament_options
    window = tournament_options.check_in_state(tournament, timezone.now())
    if window and window['closed'] and window['forfeit_without_check_in']:
        missing = tournament.registrations.filter(
            status__in=('pending', 'confirmed'), checked_in_at__isnull=True,
        ).count()
        if missing and not inputs.read_bool(request.data, 'ignore_check_in'):
            return _err(
                f'{missing} entrants never checked in. Close check-in first so they are '
                'forfeited, or send ignore_check_in to seed them anyway.',
                'CHECK_IN_OPEN', http.HTTP_409_CONFLICT,
            )

    # The organiser already chose a seeding method when they built the
    # tournament. Honour it, and let an explicit request override it.
    stored = tournament_options.clean(tournament.options)['seeding_method']
    seed_strategy = (inputs.read_text(request.data, 'seed_strategy', max_length=30)
                     or inputs.read_text(request.data, 'seeding', max_length=30) or stored)
    if seed_strategy == 'seed_field':
        seed_strategy = 'ranked'
    manual_order = request.data.get('manual_order')

    # A tournament in stages draws its FIRST stage here; the rest are drawn as
    # each one is advanced. Drawing the whole tournament as one format when it
    # had a plan would have thrown the plan away.
    if first is not None:
        from . import stage_engine
        try:
            with transaction.atomic():
                locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
                locked.status = 'registration_closed'
                locked.save(update_fields=['status'])
                summary = stage_engine.draw(first, user, seed_strategy, manual_order)
        except stage_engine.StageEngineError as e:
            code_map = {'STAGE_ALREADY_DRAWN': http.HTTP_409_CONFLICT,
                        'NOT_ENOUGH_ENTRANTS': http.HTTP_422_UNPROCESSABLE_ENTITY}
            extra = dict(e.extra or {})
            return _err(extra.pop('message', None) or 'The first stage cannot be drawn.', e.code,
                        code_map.get(e.code, http.HTTP_400_BAD_REQUEST), data=extra or None)
        return _ok(summary, 'First stage drawn.', http_status=http.HTTP_201_CREATED)

    try:
        with transaction.atomic():
            locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
            # Closing registration is implicit: the bracket freezes the field.
            locked.status = 'registration_closed'
            locked.save(update_fields=['status'])
            summary = bracket_service.generate(
                locked, generated_by=user,
                seed_strategy=seed_strategy, manual_order=manual_order,
            )
    except bracket_service.BracketError as e:
        code_map = {
            'bracket_already_generated': http.HTTP_409_CONFLICT,
            'not_enough_participants': http.HTTP_422_UNPROCESSABLE_ENTITY,
        }
        return _err(e.message, e.code.upper(), code_map.get(e.code, http.HTTP_400_BAD_REQUEST),
                    data=e.counts or None)

    return _ok(summary, 'Bracket generated.', http_status=http.HTTP_201_CREATED)


def _no_such_match():
    return _err('No such match.', 'MATCH_NOT_FOUND', http.HTTP_404_NOT_FOUND)


# ---------------------------------------------------------------------------
# N6 - Report score (participant)
# ---------------------------------------------------------------------------

@api_view(['POST'])
def report_match_score(request, match_id):
    """POST /tournament/match/<id>/report-score/ - a participant reports the result."""
    user, err = _authenticate(request)
    if err:
        return err

    match = match_for(match_id, user, BracketMatch.objects.select_related('tournament', 'participant_1', 'participant_2'))
    if match is None:
        return _no_such_match()
    tournament = match.tournament

    # Whose match it is first (R88): a stranger is refused the same way
    # whatever state the match or the tournament is in.
    slot = match.participant_owned_by(user)
    if slot is None:
        return _err('You are not a participant in this match', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)

    if not results.players_report(tournament):
        return _err('This tournament records results via the organizer', 'ORGANIZER_ONLY_MODE', http.HTTP_409_CONFLICT)

    period = inputs.read_text(request.data, 'period', max_length=8) or 'full'
    if period not in ('full', 'half'):
        return _err('Say whether this is the half-time or the full-time score.', 'VALIDATION_FAILED',
                    http.HTTP_400_BAD_REQUEST, field_errors={'period': ['full or half']})
    if period == 'half':
        return _report_half(request, user, match)

    if match.status in ('completed', 'bye'):
        return _err('This match is already finished', 'STATE_CONFLICT', http.HTTP_409_CONFLICT)
    if match.status == 'disputed':
        return _err('This match is under dispute', 'STATE_CONFLICT', http.HTTP_409_CONFLICT)

    score_p1 = request.data.get('score_p1')
    score_p2 = request.data.get('score_p2')
    evidence_url = (inputs.read_text(request.data, 'screenshot_url', max_length=1000)
                    or inputs.read_text(request.data, 'evidence_url', max_length=1000))

    # An uploaded screenshot beats a pasted link: the player has the picture on
    # the device they just played on, and a link they host themselves is the one
    # that stops resolving before the dispute it was meant to settle is read.
    upload = request.FILES.get('screenshot') or request.FILES.get('evidence')
    if upload is not None:
        problem = _check_evidence_file(upload)
        if problem:
            return _err(problem, 'VALIDATION_FAILED', http.HTTP_400_BAD_REQUEST,
                        field_errors={'screenshot': [problem]})
        evidence_url = _store_evidence(upload)

    # The whole result, checked by the one rule every door uses: a level
    # knockout needs penalties, a best-of cannot run past its length, the
    # games must add up. Checked here as well as on confirm, so a player is
    # told before the opponent is asked to agree to something impossible.
    try:
        decision = results.decide(
            match, score_p1, score_p2,
            penalties_p1=request.data.get('penalties_p1'),
            penalties_p2=request.data.get('penalties_p2'),
            games=request.data.get('games'))
    except results.ResultError as exc:
        return _err('That result cannot stand for this match.', exc.code,
                    http.HTTP_400_BAD_REQUEST,
                    field_errors={exc.field or 'score_p1': [exc.code]})
    if results.screenshot_required(tournament) and not evidence_url:
        return _err('A screenshot URL is required for this tournament', 'SCREENSHOT_REQUIRED', http.HTTP_400_BAD_REQUEST,
                    field_errors={'screenshot_url': ['required']})

    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
        # Supersede any of this reporter's earlier unconfirmed submissions.
        submission = MatchScore.objects.create(
            match=locked, submitted_by=user,
            score_p1=decision.score_p1, score_p2=decision.score_p2,
            penalties_p1=decision.penalties_p1, penalties_p2=decision.penalties_p2,
            games=decision.games, evidence_url=evidence_url,
        )
        (MatchScore.objects
            .filter(match=locked, confirmed=False, superseded_by__isnull=True, period='full')
            .exclude(pk=submission.pk)
            .update(superseded_by=submission))

        locked.score_p1 = decision.score_p1
        locked.score_p2 = decision.score_p2
        locked.penalties_p1 = decision.penalties_p1
        locked.penalties_p2 = decision.penalties_p2
        locked.games = decision.games
        locked.status = 'pending_opponent_confirm'
        locked.save(update_fields=['score_p1', 'score_p2', 'penalties_p1', 'penalties_p2',
                                   'games', 'status'])

    return _ok({
        'match_id': locked.id,
        'score_submission_id': submission.id,
        'status': 'pending_opponent_confirm',
        'awaiting_confirmation': True,
    }, 'Score reported. Awaiting opponent confirmation.')


# ---------------------------------------------------------------------------
# Half time (inbox 653): report-score and confirm-score with period 'half'
# ---------------------------------------------------------------------------

def _result_refused(exc, status_code=None):
    conflict = ('HALF_TIME_OFF', 'STATE_CONFLICT', 'FULL_TIME_ALREADY_REPORTED',
                'HALF_TIME_ALREADY_SET', 'HALF_TIME_DISPUTED', 'PARTICIPANTS_NOT_SET')
    return _err(exc.message or 'That half-time score cannot stand for this match.', exc.code,
                status_code or (http.HTTP_409_CONFLICT if exc.code in conflict
                                else http.HTTP_400_BAD_REQUEST),
                field_errors={exc.field: [exc.code]} if exc.field else None)


def _report_half(request, user, match):
    """A side's half-time score. It ends nothing and moves nobody on, so it
    needs no screenshot."""
    evidence_url = (inputs.read_text(request.data, 'screenshot_url', max_length=1000)
                    or inputs.read_text(request.data, 'evidence_url', max_length=1000))
    try:
        report = results.report_half(
            match, user, request.data.get('score_p1'), request.data.get('score_p2'),
            game=request.data.get('game'), evidence_url=evidence_url)
    except results.ResultError as exc:
        return _result_refused(exc)
    return _ok({'match_id': match.id, 'score_submission_id': report.id, 'period': 'half',
                'game': report.game, 'status': match.status, 'awaiting_confirmation': True},
               'Half-time score sent. Awaiting opponent confirmation.')


def _confirm_half(request, user, match):
    """The opponent agrees a half-time report, or rejects it, which puts it to
    the organiser and stops nothing else."""
    reports = results.pending_half_reports(match)
    game = inputs.read_int(request.data, 'game', minimum=1, maximum=99)
    if game:
        reports = reports.filter(game=game)
    report = reports.first()
    if report is None:
        return _err('No half-time score is waiting for you.', 'STATE_CONFLICT', http.HTTP_409_CONFLICT)
    if report.submitted_by_id == user.user_id:
        return _err('The opponent must confirm the score you reported', 'FORBIDDEN',
                    http.HTTP_403_FORBIDDEN)
    if results.disputed_half(match, report):
        return _err('The organiser is deciding the half-time score.', 'HALF_TIME_DISPUTED',
                    http.HTTP_409_CONFLICT)

    if not inputs.read_bool(request.data, 'agree'):
        description = (inputs.read_text(request.data, 'dispute_description', max_length=inputs.LONGEST_TEXT)
                       or inputs.read_text(request.data, 'description', max_length=inputs.LONGEST_TEXT))
        if not description:
            return _err('A reason is required when rejecting the score', 'VALIDATION_FAILED',
                        http.HTTP_400_BAD_REQUEST, field_errors={'dispute_description': ['required']})
        try:
            dispute = results.reject_half(match, report, user, description)
        except results.ResultError as exc:
            return _result_refused(exc)
        _notify_dispute_raised(match.tournament, match)
        return _ok({'match_id': match.id, 'status': match.status, 'period': 'half',
                    'dispute_id': dispute.id}, 'Half-time score rejected - dispute opened.')

    try:
        locked = results.confirm_half(match, report, confirmed_by=user)
    except results.ResultError as exc:
        return _result_refused(exc)
    return _ok({'match_id': locked.id, 'status': locked.status, 'period': 'half',
                'half_time': locked.half_time}, 'Half-time score confirmed.')


# ---------------------------------------------------------------------------
# N7 - Confirm score (opponent)
# ---------------------------------------------------------------------------

@api_view(['POST'])
def confirm_match_score(request, match_id):
    """POST /tournament/match/<id>/confirm-score/ - opponent agrees or rejects."""
    user, err = _authenticate(request)
    if err:
        return err

    match = match_for(match_id, user, BracketMatch.objects.select_related('tournament', 'participant_1', 'participant_2'))
    if match is None:
        return _no_such_match()
    tournament = match.tournament

    slot = match.participant_owned_by(user)
    if slot is None:
        return _err('You are not a participant in this match', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)

    if not results.players_report(tournament):
        return _err('This tournament records results via the organizer', 'ORGANIZER_ONLY_MODE', http.HTTP_409_CONFLICT)
    if inputs.read_text(request.data, 'period', max_length=8) == 'half':
        return _confirm_half(request, user, match)
    if match.status != 'pending_opponent_confirm':
        return _err('No score is awaiting confirmation on this match', 'STATE_CONFLICT', http.HTTP_409_CONFLICT)

    submission = (
        MatchScore.objects.filter(match=match, confirmed=False, superseded_by__isnull=True,
                                  period='full')
        .order_by('-submitted_at').first()
    )
    if submission is None:
        return _err('No pending score submission found', 'STATE_CONFLICT', http.HTTP_409_CONFLICT)
    if submission.submitted_by_id == user.user_id:
        return _err('The opponent must confirm the score you reported', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)

    agree = inputs.read_bool(request.data, 'agree')

    if not agree:
        description = (inputs.read_text(request.data, 'dispute_description', max_length=inputs.LONGEST_TEXT)
                       or inputs.read_text(request.data, 'description', max_length=inputs.LONGEST_TEXT))
        if not description:
            return _err('A reason is required when rejecting the score', 'VALIDATION_FAILED', http.HTTP_400_BAD_REQUEST,
                        field_errors={'dispute_description': ['required']})
        with transaction.atomic():
            locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
            dispute = TournamentDispute.objects.create(
                tournament=tournament, match=locked, raised_by=user,
                description=description[:500],
                evidence=[submission.evidence_url] if submission.evidence_url else [],
                status='open',
            )
            locked.status = 'disputed'
            locked.save(update_fields=['status'])
        _notify_dispute_raised(tournament, locked)
        return _ok({'match_id': match.id, 'status': 'disputed', 'dispute_id': dispute.id},
                   'Score rejected - dispute opened.')

    # Agree: the same rule every door uses. A level score is a draw where the
    # match allows one (a group, a league) and needs penalties where it does
    # not. This used to refuse every level score, so a group-stage football
    # draw, the most ordinary result there is, could never be confirmed.
    try:
        locked, decision = results.confirm_report(match, submission, confirmed_by=user)
    except results.ResultError as exc:
        status_for = (http.HTTP_409_CONFLICT if exc.code == 'PARTICIPANTS_NOT_SET'
                      else http.HTTP_422_UNPROCESSABLE_ENTITY)
        return _err('That result cannot stand for this match.', exc.code, status_for)
    winner = decision.winner

    advanced_to = None
    if locked.winner_to_match_id:
        nxt = BracketMatch.objects.filter(pk=locked.winner_to_match_id).first()
        if nxt:
            advanced_to = _match_number_label(nxt)

    tournament.refresh_from_db(fields=['status', 'completed_at'])
    return _ok({
        'match_id': locked.id,
        'status': 'completed',
        'winner_registration_id': winner.id if winner else None,
        'draw': winner is None,
        'advanced_to': advanced_to,
        'tournament_completed': tournament.completed_at is not None,
    }, 'Score confirmed.')


# ---------------------------------------------------------------------------
# N3 - Raise dispute (participant)
# ---------------------------------------------------------------------------

@api_view(['POST'])
def raise_dispute(request, match_id):
    """POST /tournament/match/<id>/raise-dispute/ - a participant files a dispute."""
    user, err = _authenticate(request)
    if err:
        return err

    match = match_for(match_id, user, BracketMatch.objects.select_related('tournament'))
    if match is None:
        return _no_such_match()
    tournament = match.tournament

    slot = match.participant_owned_by(user)
    if slot is None:
        return _err('You are not a participant in this match', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)

    if match.status == 'bye':
        return _err('A walkover match cannot be disputed', 'STATE_CONFLICT', http.HTTP_409_CONFLICT)
    # The window the organiser chose (`dispute_window_minutes`, 24 hours by
    # default). It was hard-coded to 24 hours while the wizard saved a number
    # nobody could see; the CEO settled it on 27 September 2026: 24 hours by
    # default, a real control, and this reads it.
    from . import options as tournament_options
    window = timedelta(minutes=tournament_options.clean(tournament.options)['dispute_window_minutes'])
    if match.status == 'completed' and match.completed_at and timezone.now() - match.completed_at > window:
        return _err('The time to dispute this result has passed.', 'DISPUTE_WINDOW_CLOSED',
                    http.HTTP_409_CONFLICT)

    description = inputs.read_text(request.data, 'description', max_length=inputs.LONGEST_TEXT)
    if not description:
        return _err('A description is required', 'VALIDATION_FAILED', http.HTTP_400_BAD_REQUEST,
                    field_errors={'description': ['required']})
    if len(description) > 500:
        return _err('Description must be 500 characters or fewer', 'VALIDATION_FAILED', http.HTTP_400_BAD_REQUEST,
                    field_errors={'description': ['max 500 characters']})

    evidence_urls = request.data.get('evidence_urls') or []
    if not isinstance(evidence_urls, list):
        return _err('evidence_urls must be a list', 'VALIDATION_FAILED', http.HTTP_400_BAD_REQUEST)
    evidence_urls = [inputs.read_text({'evidence_urls': u}, 'evidence_urls', max_length=1000)
                     for u in evidence_urls[:5]]

    if TournamentDispute.objects.filter(match=match, raised_by=user, period='full',
                                        status__in=('open', 'under_review')).exists():
        return _err('You already have an open dispute on this match', 'DISPUTE_ALREADY_OPEN',
                    http.HTTP_409_CONFLICT)

    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
        dispute = TournamentDispute.objects.create(
            tournament=tournament, match=locked, raised_by=user,
            description=description, evidence=evidence_urls, status='open',
        )
        # Pause advancement for this match until an admin resolves it.
        if locked.status not in ('completed', 'bye'):
            locked.status = 'disputed'
            locked.save(update_fields=['status'])

    _notify_dispute_raised(tournament, match)

    return _ok({'dispute_id': dispute.id, 'status': 'open', 'created_at': dispute.created_at},
               'Dispute filed.', http_status=http.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# N5 - Match detail
# ---------------------------------------------------------------------------

@api_view(['GET'])
def match_detail(request, match_id):
    """GET /tournament/match/<id>/ - match state + score submission history."""
    user, err = _authenticate(request)
    if err:
        return err

    match = match_for(
        match_id, user,
        BracketMatch.objects.select_related(
            'tournament', 'participant_1__user', 'participant_1__team',
            'participant_2__user', 'participant_2__team', 'winner',
        ))
    if match is None:
        return _no_such_match()
    from .access import may_manage, may_record_results, permissions_list, permissions_of
    is_staff = may_record_results(user, match.tournament)
    if match.side_of(user) is None and not is_staff:
        return _err('You cannot view this match', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)

    submissions = [
        {
            'id': s.id,
            'submitted_by': s.submitted_by_id,
            # Whether the viewer sent it: the side that sent a score waits,
            # the other side confirms, and the dialog needs only this.
            'mine': s.submitted_by_id == user.user_id,
            # Which side it came from, so a team mate reads who they wait on.
            'side': match.side_of(s.submitted_by) if s.submitted_by_id else None,
            'score_p1': s.score_p1,
            'score_p2': s.score_p2,
            'penalties_p1': s.penalties_p1,
            'penalties_p2': s.penalties_p2,
            'games': s.games or [],
            'evidence_url': s.evidence_url,
            'confirmed': s.confirmed,
            'submitted_at': s.submitted_at,
            # 'half' rows are half-time reports of one game (inbox 653).
            'period': s.period,
            'game': s.game,
        }
        for s in match.score_submissions.filter(superseded_by__isnull=True, rejected=False)
        .select_related('submitted_by')
    ]

    from . import match_shape, stage_engine, stage_settings
    from . import options as tournament_options
    from .services.bracket import normalize_bracket_type
    if stage_engine.settle_no_show(match) or stage_engine.settle_auto_confirm(match):
        match.refresh_from_db()
    body = match_shape.match_row(match, private=True)
    # A player in this match is "private" for the room code, never for the
    # game settings the organiser kept to the staff (B5).
    from .game_settings import for_match
    body['game_settings'] = for_match(match, everyone=not is_staff)
    settings = stage_settings.of_match(match)
    manages = bool(may_manage(user, match.tournament))
    neither = results.neither_refusal(match)
    from .bracket_edit import reopen_refusal
    fixed = reopen_refusal(match) if manages else None
    body.update({
        'score_submissions': submissions,
        # Whether half-time scores are kept here (football, the option on).
        'half_time_on': results.half_time_on(match),
        # Who records, so the room offers Report only where it works.
        'score_confirmation_mode': match.tournament.score_confirmation_mode,
        'players_report': results.players_report(match.tournament),
        'screenshot_required': results.screenshot_required(match.tournament),
        # What each side wrote, and its pictures. This door already refuses
        # anybody who is neither a side of the match nor its results staff.
        'disputes': [results.dispute_row(d) for d in
                     match.disputes.select_related('raised_by', 'match').order_by('created_at', 'id')],
        'can_rule_disputes': is_staff and not results.only_reads(match, user),
        'can_record_neither': is_staff and neither is None,
        # Why "neither turned up" is not offered, said before anybody presses.
        'neither_refusal': ({'code': neither[0], 'message': neither[1]}
                            if is_staff and neither else None),
        # Why this result can no longer be taken off, for whoever runs it.
        'reopen_refusal': ({'code': fixed.code, 'message': fixed.extra.get('message')
                            or 'This result can no longer be changed.'} if fixed else None),
        # Acts for a side (reports, confirms, disputes).
        'your_slot': match.participant_owned_by(user),
        # Plays on a side without acting for it: a club's member.
        'your_side': match.side_of(user),
        # The viewer's own latest dispute on this match, so the room says it
        # is with the organiser, or what they decided, instead of offering
        # the same button again.
        'my_dispute': (lambda d: {'status': d.status, 'note': d.resolution_note,
                                  'at': d.created_at} if d else None)(
            match.disputes.filter(raised_by=user, period='full').order_by('-created_at').first()),
        'room_host': settings.get('room_host', 'p1'),
        'room_settings': settings.get('room_settings', ''),
        'check_in_minutes': settings.get('check_in_minutes', 0),
        'draws': settings.get('draws'),
        # The break a player gets after their last match, which is how this
        # match's time was worked out.
        'break_minutes': tournament_options.clean(match.tournament.options)['match_interval_minutes'],
        # Whether either side has played before this one, which is when a
        # break means anything. A first match has no break to explain.
        'after_a_break': BracketMatch.objects.filter(
            tournament_id=match.tournament_id, status='completed',
            completed_at__isnull=False).filter(
            Q(participant_1_id__in=[p for p in (match.participant_1_id, match.participant_2_id) if p])
            | Q(participant_2_id__in=[p for p in (match.participant_1_id, match.participant_2_id) if p])
        ).exclude(pk=match.pk).exists(),
        'can_record': is_staff,
        # Taking a result back off and changing how the match is played
        # (inbox 452) belong to whoever runs the tournament, not to a
        # scorekeeper: the same question the bracket-edit doors ask.
        'can_manage': manages,
        # What this viewer may do to the match (P7): 'report' takes a result
        # back, 'structure' changes how it is played.
        'permissions': permissions_list(permissions_of(user, match.tournament)),
        # The format this match is played in (its stage's, or the
        # tournament's), so the room can call it what the bracket calls it:
        # "Rung 1", "Final", "For places 5 and 6", not "Round 4, match 1".
        'format': (match.stage.format if match.stage_id
                   else normalize_bracket_type(match.tournament.bracket_type)),
    })
    return _ok(body)


# ---------------------------------------------------------------------------
# N8 - Distribute prizes
# ---------------------------------------------------------------------------

@api_view(['POST'])
def distribute_prizes(request, tournament_id):
    """POST /tournament/<id>/distribute-prizes/ - organizer or staff pays winners."""
    user, err = _authenticate(request)
    if err:
        return err

    tournament = lookup.find(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'NOT_FOUND', http.HTTP_404_NOT_FOUND)
    is_creator = tournament.tournament_creator_id == user.user_id
    if not is_creator and not user.is_staff:
        return _err('Only the organizer or an admin can distribute prizes', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)

    force_recompute = inputs.read_bool(request.data, 'force_recompute') and user.is_staff

    # The warning the spec asks for, made structural rather than left to the
    # screen. Without `confirm` this answers with the list of who gets what and
    # changes nothing, so a payout cannot happen on one press with nothing seen
    # first. Same shape as the soft-delete guard: CONFIRM_REQUIRED plus the
    # facts needed to decide.
    if not inputs.read_bool(request.data, 'confirm'):
        plan = prize_service.plan(tournament)
        return _err('Check who is being paid what, then confirm.',
                    'CONFIRM_REQUIRED', http.HTTP_409_CONFLICT, data=plan)

    # When entries do not cover the prizes, the rest comes out of the
    # organiser's own wallet, so it takes their wallet PIN, like every spend a
    # person presses for (inbox 636). Theirs alone: nobody else knows it, and
    # nobody else should be spending it. A scheduled payout runs on the say-so
    # given when it was scheduled (pay_due_prizes), and does not come here.
    # A wallet that cannot cover the top-up is told so by distribute (402,
    # pool_short, with the numbers); a PIN would only stand in front of that.
    funding = prize_service.plan(tournament)
    topup = funding.get('from_wallet_vc') or 0
    if topup > 0 and funding.get('wallet_can_cover'):
        if not is_creator:
            return _err('Only the organiser can top the prize pool up from their own wallet.',
                        'TOPUP_ORGANISER_ONLY', http.HTTP_403_FORBIDDEN,
                        data={'from_wallet_vc': topup})
        from vent_auth import wallets
        from vent_auth.models import UserWallet
        refusal = wallets.refuse_without_pin(
            UserWallet.objects.filter(user_id=tournament.tournament_creator_id).first(),
            request.data.get('pin'))
        if refusal is not None:
            return _err(refusal['message'], refusal['code'], http.HTTP_400_BAD_REQUEST,
                        data=dict({k: v for k, v in refusal.items()
                                   if k not in ('status', 'code', 'message')},
                                  from_wallet_vc=topup))

    try:
        distributions = prize_service.distribute(
            tournament, triggered_by=user, auto=False, force_recompute=force_recompute,
        )
    except prize_service.PrizeError as e:
        code_map = {
            'tournament_not_completed': http.HTTP_409_CONFLICT,
            'no_prize_configured': http.HTTP_409_CONFLICT,
            'prize_distribution_missing': http.HTTP_409_CONFLICT,
            'already_distributed': http.HTTP_409_CONFLICT,
            'winner_wallet_missing': http.HTTP_422_UNPROCESSABLE_ENTITY,
            'pool_short': http.HTTP_402_PAYMENT_REQUIRED,
        }
        return _err(e.message, e.code.upper(), code_map.get(e.code, http.HTTP_400_BAD_REQUEST))

    return _ok(
        {'tournament_id': tournament.tournament_id, 'distributions': distributions},
        f'{_count(len(distributions), "prize position")} processed.',
    )


# ---------------------------------------------------------------------------
# Organizer cancel + refund
# ---------------------------------------------------------------------------

@api_view(['POST'])
def cancel_tournament(request, tournament_id):
    """POST /tournament/<id>/cancel/ - organizer cancels + refunds entry fees."""
    user, err = _authenticate(request)
    if err:
        return err

    tournament = lookup.find(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'NOT_FOUND', http.HTTP_404_NOT_FOUND)
    if tournament.tournament_creator_id != user.user_id:
        return _err('Only the organizer can cancel this tournament', 'FORBIDDEN', http.HTTP_403_FORBIDDEN)
    refusal = bracket_edit.cancel_refusal(tournament)
    if refusal:
        return _err(bracket_edit.SENTENCES[refusal], refusal, http.HTTP_409_CONFLICT)

    reason = inputs.read_text(request.data, 'reason', max_length=inputs.LONGEST_TEXT)[:500]
    entry_fee_coins = int(tournament.entry_fee_price) if tournament.entry_fee == 'Paid' else 0

    refunded_count = 0
    total_refunded = 0
    with transaction.atomic():
        locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
        if entry_fee_coins > 0:
            regs = list(locked.registrations
                        .filter(status__in=('pending', 'confirmed'), entry_fee_paid=True)
                        .select_related('user', 'team'))
            # Lock every recipient wallet up front in PK order (deadlock avoidance).
            locked_wallets = wallet_service.lock_wallets_for_registrations(regs)
            for reg in regs:
                refund = wallet_service.refund_entry(
                    reg, locked_wallets, reason='Tournament cancelled',
                    description=f'Refund - cancelled tournament: {locked.tournament_title}')
                if refund:
                    refunded_count += 1
                    total_refunded += refund
        # Everybody still in, the ones waiting for an answer with them.
        locked.registrations.filter(status__in=('pending', 'confirmed')).update(status='withdrawn')
        locked.status = 'cancelled'
        locked.cancelled_at = timezone.now()
        locked.cancelled_reason = reason
        locked.save(update_fields=['status', 'cancelled_at', 'cancelled_reason'])

    return _ok({
        'tournament_id': tournament.tournament_id,
        'refunded_count': refunded_count,
        'total_refunded': total_refunded,
    }, f'Tournament cancelled. {_count(refunded_count, "registration")} refunded.')


# ---------------------------------------------------------------------------
# §2.2 - My disputes (user)
# ---------------------------------------------------------------------------

@api_view(['GET'])
def my_disputes(request):
    """GET /tournament/my-disputes/ - every dispute the caller raised, newest first."""
    user, err = _authenticate(request)
    if err:
        return err

    disputes = (
        TournamentDispute.objects
        .filter(raised_by=user)
        .select_related('tournament', 'match')
        .order_by('-created_at')
    )

    rows = [
        {
            'dispute_id': d.id,
            'tournament_id': d.tournament_id,
            'tournament_title': d.tournament.tournament_title if d.tournament else None,
            'match_id': d.match_id,
            'round_number': d.match.round_number if d.match else None,
            'match_number': d.match.match_number if d.match else None,
            'description': d.description,
            'status': d.status,
            'resolution_note': d.resolution_note,
            'created_at': d.created_at,
            'resolved_at': d.resolved_at,
        }
        for d in disputes
    ]

    return _ok({'disputes': rows}, 'Disputes retrieved.')
