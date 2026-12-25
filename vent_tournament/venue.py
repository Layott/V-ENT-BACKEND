"""The venue fallback: one tournament copied down to a venue PC, and its results
sent back (build list B15, inbox 608-2).

Layo, 3 December 2026, asked whether a LAN fallback is allowed: "err it can but
we'll be using a completely different design and format too". So the fallback is
V-ENT itself, run on a PC at the venue, with the event's own uploaded designs:

1. **snapshot** (live): the tournament and everything a day of play reads, as
   one JSON file, every row with live's own id. People travel as names and
   pictures only: no password, no session, no email, no phone, no wallet.
2. **load** (venue): a fresh V-ENT database takes the file as it is, files
   included, so the venue site shows the same bracket and the same broadcast.
3. **results** (venue): every result played there, with who entered it and when.
4. **apply** (live): those results, in playing order, through the same
   `results.decide` and `results.apply` a typed score goes through, so winners
   advance exactly as they would have. A result live already has differently is
   refused and named, never overwritten.

What is in the copy is decided here and nowhere else: SCOPE says which of this
app's rows belong to a tournament, OUTSIDE which rows of other apps may come
along when a row points at them. A link that leads anywhere else is cleared if
it may be empty, and the row is left out if it may not.
"""
import base64
import contextlib
import json

from django.core import serializers
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

FORMAT = 'vent-venue-1'
#: Files carried in the copy, together. Past this the rest are named in
#: `files_left_out` and the venue site shows their place empty.
MAX_FILE_BYTES = 60 * 1024 * 1024


class VenueError(Exception):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _scope(tournament):
    """This app's rows that belong to the tournament, parents before children."""
    from . import models as m
    t = tournament
    sessions = m.BroadcastSession.objects.filter(tournament=t)
    return [
        m.Tournament.objects.filter(pk=t.pk),
        m.LeagueRules.objects.filter(tournament=t),
        m.TournamentPrizeDistribution.objects.filter(tournament=t),
        m.TournamentStage.objects.filter(tournament=t),
        m.TournamentStation.objects.filter(tournament=t),
        # The helpers, so a moderator can sign in at the venue as themselves.
        m.TournamentStaff.objects.filter(tournament=t),
        m.TournamentSquad.objects.filter(tournament=t),
        m.TournamentRegistration.objects.filter(tournament=t),
        m.SquadMember.objects.filter(squad__tournament=t),
        m.BracketMatch.objects.filter(tournament=t),
        m.TieFixture.objects.filter(tie__tournament=t),
        m.BracketEdit.objects.filter(tournament=t),
        # Lines inside the tournament only; a feed to another one stays on live.
        m.Progression.objects.filter(source__tournament=t, target__tournament=t),
        m.TournamentOverlay.objects.filter(tournament=t),
        m.ProductionKit.objects.filter(tournament=t),
        m.StudioAsset.objects.filter(tournament=t) if _has_field(m.StudioAsset, 'tournament')
        else m.StudioAsset.objects.none(),
        sessions,
        m.BroadcastElement.objects.filter(session__in=sessions),
        # A layer belongs to a graphic or to an uploaded overlay.
        m.OverlayLayer.objects.filter(Q(element__session__in=sessions) | Q(overlay__tournament=t)),
        m.BroadcastSlot.objects.filter(session__in=sessions),
    ]


def _has_field(model, name):
    return any(f.name == name for f in model._meta.get_fields())


def _outside():
    """Rows of other apps a copied row may point at, and come along."""
    from vent_auth.models import Games, Organization, Teams, UserProfile, Users
    return {Users, Games, Teams, Organization, UserProfile}


def _sanitised_user(user):
    """A person as the venue needs them: a name and a face, nothing to sign in
    with and nothing private."""
    user.password = '!'
    user.email = '%s@venue.invalid' % user.username
    user.login_session_token = None
    user.login_session_created_at = None
    user.login_session_2fa_at = None
    user.admin_session_token = None
    user.admin_session_created_at = None
    user.last_login_ip = None
    user.provider_id = None
    user.tst = None
    user.social_id = None
    user.state = ''
    user.is_superuser = False
    user.is_staff = False
    user.admin_role = ''
    user.last_login = None
    return user


def _collect(tournament):
    """Every row in the copy, in an order the venue can save it in."""
    from vent_auth.models import UserProfile, Users
    outside = _outside()
    ordered, seen = [], set()

    def add(obj):
        key = (obj._meta.label, obj.pk)
        if obj is None or key in seen:
            return
        seen.add(key)
        ordered.append(obj)

    scoped = []
    for qs in _scope(tournament):
        scoped.extend(list(qs))
    scoped_keys = {(o._meta.label, o.pk) for o in scoped}

    # Outside rows first (they are parents), found by following links.
    queue = list(scoped)
    outside_rows = []
    while queue:
        obj = queue.pop(0)
        for field in obj._meta.concrete_fields:
            if not field.is_relation or not field.many_to_one and not field.one_to_one:
                continue
            target_id = getattr(obj, field.attname)
            if target_id is None:
                continue
            model = field.related_model
            if model in outside:
                key = (model._meta.label, target_id)
                if key not in {(o._meta.label, o.pk) for o in outside_rows}:
                    target = model.objects.filter(pk=target_id).first()
                    if target is not None:
                        outside_rows.append(target)
                        queue.append(target)
    # A person's profile comes with them, for the picture.
    user_ids = [o.pk for o in outside_rows if isinstance(o, Users)]
    for profile in UserProfile.objects.filter(user_id__in=user_ids):
        if (profile._meta.label, profile.pk) not in {(o._meta.label, o.pk) for o in outside_rows}:
            outside_rows.append(profile)

    def rank(o):
        order = ['vent_auth.Users', 'vent_auth.Games', 'vent_auth.Organization', 'vent_auth.Teams',
                 'vent_auth.UserProfile']
        return order.index(o._meta.label) if o._meta.label in order else len(order)

    for o in sorted(outside_rows, key=rank):
        add(_sanitised_user(o) if isinstance(o, Users) else o)
    for o in scoped:
        add(o)
    collected = {(o._meta.label, o.pk) for o in ordered}

    # A link to anything not in the copy is cleared when it may be empty; a row
    # whose required link leads outside the copy is left out.
    kept = []
    for obj in ordered:
        keep = True
        for field in obj._meta.concrete_fields:
            if not field.is_relation or not (field.many_to_one or field.one_to_one):
                continue
            target_id = getattr(obj, field.attname)
            if target_id is None:
                continue
            if (field.related_model._meta.label, target_id) in collected:
                continue
            if field.null:
                setattr(obj, field.attname, None)
            else:
                keep = False
                break
        if keep:
            kept.append(obj)
    return kept, scoped_keys


def _files(objects):
    """The files the copied rows name (overlay files, pictures, logos), each once."""
    from django.core.files.storage import default_storage
    out, left_out, total = {}, [], 0
    for obj in objects:
        for field in obj._meta.concrete_fields:
            if field.get_internal_type() not in ('FileField', 'ImageField'):
                continue
            value = getattr(obj, field.attname)
            name = str(value or '')
            if not name or name in out or name.startswith(('http://', 'https://')):
                continue
            try:
                with default_storage.open(name, 'rb') as handle:
                    raw = handle.read()
            except Exception:
                left_out.append(name)
                continue
            if total + len(raw) > MAX_FILE_BYTES:
                left_out.append(name)
                continue
            total += len(raw)
            out[name] = base64.b64encode(raw).decode('ascii')
    return out, left_out


def snapshot(tournament):
    """The copy down: one JSON-ready dict."""
    objects, _scoped = _collect(tournament)
    files, left_out = _files(objects)
    return {
        'format': FORMAT,
        'made_at': timezone.now().isoformat(),
        'tournament': {'id': tournament.pk, 'slug': tournament.slug,
                       'title': tournament.tournament_title},
        'objects': json.loads(serializers.serialize('json', objects)),
        'files': files,
        'files_left_out': left_out,
    }


def load(data, *, replace=False):
    """Load a copy into this (venue) database. Returns what was saved.

    Only on a machine marked as a venue PC (VENT_VENUE=1), and only into a
    database that does not already hold the tournament unless No files replaced: a copy
    replaces people with their anonymous versions, which must never reach live.
    """
    from django.conf import settings
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage
    from .models import Tournament
    if not getattr(settings, 'VENT_VENUE', False):
        raise VenueError('NOT_A_VENUE_PC')
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise VenueError('NOT_A_VENUE_COPY')
    if not replace and Tournament.objects.filter(pk=(data.get('tournament') or {}).get('id')).exists():
        raise VenueError('ALREADY_HERE')
    saved = 0
    with transaction.atomic():
        with connection.constraint_checks_disabled():
            for item in serializers.deserialize('json', json.dumps(data.get('objects') or [])):
                item.save()
                saved += 1
        connection.check_constraints()
    for name, encoded in (data.get('files') or {}).items():
        if default_storage.exists(name):
            default_storage.delete(name)
        default_storage.save(name, ContentFile(base64.b64decode(encoded)))
    return {'objects': saved, 'files': len(data.get('files') or {}),
            'tournament': data.get('tournament')}


def results(tournament):
    """Every result played here, in playing order, for live."""
    from .models import BracketEdit, BracketMatch
    edits = {}
    for edit in BracketEdit.objects.filter(tournament=tournament, kind='reopen').select_related('user'):
        match_id = (edit.detail or {}).get('match')
        if match_id:
            edits.setdefault(match_id, []).append({
                'at': edit.at.isoformat(), 'by': edit.user.username if edit.user_id else '',
                'was': (edit.detail or {}).get('was')})
    rows = []
    for match in (BracketMatch.objects.filter(tournament=tournament, status__in=('completed',))
                  .select_related('recorded_by').order_by(*BracketMatch.SCHEDULE_ORDER)):
        rows.append({
            'match': match.pk, 'round': match.round_number, 'match_number': match.match_number,
            'stage': match.stage_id,
            'participant_1': match.participant_1_id, 'participant_2': match.participant_2_id,
            'score_p1': match.score_p1, 'score_p2': match.score_p2,
            'penalties_p1': match.penalties_p1, 'penalties_p2': match.penalties_p2,
            'winner': match.winner_id, 'station': match.station or '',
            'half_time': match.half_time or [],
            'recorded_by': match.recorded_by.username if match.recorded_by_id else '',
            'recorded_at': match.recorded_at.isoformat() if match.recorded_at else None,
            'corrections': edits.get(match.pk, []),
        })
    return {'format': FORMAT + '-results', 'made_at': timezone.now().isoformat(),
            'tournament': {'id': tournament.pk, 'slug': tournament.slug}, 'results': rows}


def _order_key(row):
    return (row.get('stage') or 0, row.get('round') or 0, row.get('match_number') or 0)


def apply_results(tournament, data, *, actor, commit=False):
    """Send-back on live. Each row: applied, already there, or refused with a code.

    In playing order, one row at a time, because a winner placed by an earlier
    row is who a later row's match expects. With `commit` False nothing is
    written, and later rows are judged as if earlier ones had been applied
    (each row runs in a savepoint that is rolled back).
    """
    from django.utils.dateparse import parse_datetime
    from vent_auth.models import Users
    from vent_auth.views_notifications import nobody_told
    from . import results as result_rules
    from .models import BracketMatch

    if not isinstance(data, dict) or data.get('format') != FORMAT + '-results':
        raise VenueError('NOT_A_RESULTS_FILE')
    if (data.get('tournament') or {}).get('id') != tournament.pk:
        raise VenueError('OTHER_TOURNAMENT')
    rows = sorted([r for r in (data.get('results') or []) if isinstance(r, dict)], key=_order_key)
    out = []
    try:
        with (contextlib.nullcontext() if commit else nobody_told()), transaction.atomic():
            for row in rows:
                outcome = {'match': row.get('match'), 'round': row.get('round'),
                           'match_number': row.get('match_number')}
                match = BracketMatch.objects.select_for_update().filter(
                    pk=row.get('match'), tournament=tournament).first()
                if match is None:
                    out.append(dict(outcome, code='NOT_THIS_TOURNAMENT'))
                    continue
                same_sides = (match.participant_1_id, match.participant_2_id) == (
                    row.get('participant_1'), row.get('participant_2'))
                if match.status == 'completed':
                    same = same_sides and (match.score_p1, match.score_p2, match.penalties_p1,
                                           match.penalties_p2, match.winner_id) == (
                        row.get('score_p1'), row.get('score_p2'), row.get('penalties_p1'),
                        row.get('penalties_p2'), row.get('winner'))
                    # A half time taken at the venue and missing here is taken;
                    # another one is a difference. A file without one says nothing.
                    half = row.get('half_time') or []
                    if same and half and half != (match.half_time or []):
                        if match.half_time:
                            same = False
                        else:
                            recorder = Users.objects.filter(
                                username=row.get('recorded_by') or '').first() or actor
                            try:
                                with transaction.atomic():
                                    result_rules.set_half_times(match, half, recorder)
                            except result_rules.ResultError as exc:
                                out.append(dict(outcome, code='RESULT_REFUSED', reason=exc.code))
                            else:
                                out.append(dict(outcome, code='APPLIED'))
                            continue
                    out.append(dict(outcome, code='ALREADY_THERE' if same else 'LIVE_DIFFERS'))
                    continue
                if not same_sides:
                    out.append(dict(outcome, code='SIDES_DIFFER'))
                    continue
                half = row.get('half_time') or []
                if half and match.half_time and half != match.half_time:
                    out.append(dict(outcome, code='LIVE_DIFFERS'))
                    continue
                recorder = Users.objects.filter(username=row.get('recorded_by') or '').first() or actor
                try:
                    with transaction.atomic():
                        before = match.half_time
                        if half and not before:
                            match.half_time = result_rules.clean_half_times(match, half)
                        decision = result_rules.decide(
                            match, row.get('score_p1'), row.get('score_p2'),
                            penalties_p1=row.get('penalties_p1'), penalties_p2=row.get('penalties_p2'),
                            winner_id=row.get('winner'))
                        if half and not before:
                            match.half_time = before
                            result_rules.set_half_times(match, half, recorder, beside_result=True)
                        result_rules.apply(match, decision, recorded_by=recorder)
                except result_rules.ResultError as exc:
                    out.append(dict(outcome, code='RESULT_REFUSED', reason=getattr(exc, 'code', str(exc))))
                    continue
                at = parse_datetime(row.get('recorded_at') or '')
                if at is not None:
                    BracketMatch.objects.filter(pk=match.pk).update(recorded_at=at)
                out.append(dict(outcome, code='APPLIED'))
            if not commit:
                raise _Preview()
    except _Preview:
        pass
    counts = {}
    for r in out:
        counts[r['code']] = counts.get(r['code'], 0) + 1
    return {'rows': out, 'counts': counts, 'committed': bool(commit)}


class _Preview(Exception):
    """Rolls a preview back after every row has been judged."""
