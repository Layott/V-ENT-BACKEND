"""Editing a tournament's structure and its brackets after it has started.

CEO, 12 October 2026 (inbox 450): "i want users to be able to edit their
tournaments, including the formats/brackets, seeding and all that event after
the event has started, they should also be able to like pick or apply
different formats/brackets to different stages of an already existiing
bracket." And on 13 October (inbox 452): "the bracket system and format has to
be really fluid fr editing everything inside."

What used to happen: the stage plan froze the moment any stage was drawn, a
bracket drawn as one format could never gain a stage, the general edit door
relabelled a drawn bracket's format without redrawing a single match, and
inside a bracket the only edit was recording a result.

The rule everything here follows: **a result somebody has played is history.**
An edit may rearrange what has not been played yet, freely. It may throw a
played result away only when the organiser says so in the same request
(`discard_results`), never as a side effect. Correcting a result is still
`results.py`, which already refuses to rewrite a result a later match was
built on.

Every function raises `EditError` with a code the screen translates, and runs
inside the caller's `transaction.atomic()`. Every change writes a
`BracketEdit` row, so "who moved that player" has an answer afterwards.
"""
import hashlib
import json

from django.utils import timezone

from . import formats, match_slots, stage_engine, stage_settings, stages
from .models import (BracketEdit, BracketGeneration, BracketMatch, MatchSlot, Progression,
                     TournamentRegistration, TournamentStage)
from .services import advance
from .services import bracket as bracket_service

#: A match nobody has started: free to rearrange.
OPEN = ('scheduled',)
#: Something happened in it: a result, a report, a dispute, a game under way.
PLAYED = ('completed', 'walkover_p1', 'walkover_p2', 'in_progress',
          'pending_opponent_confirm', 'disputed')
FINISHED = ('completed', 'cancelled')


class EditError(ValueError):
    def __init__(self, code, field=None, **extra):
        super().__init__(code)
        self.code = code
        self.field = field
        self.extra = extra


def _log(tournament, user, kind, stage=None, **detail):
    BracketEdit.objects.create(tournament=tournament, stage=stage, user=user, kind=kind,
                               detail={k: v for k, v in detail.items() if v is not None})


def not_finished(tournament):
    if tournament.status in FINISHED or tournament.completed_at is not None:
        raise EditError('TOURNAMENT_FINISHED')


#: What an organiser is told when the tournament's own state is the refusal.
SENTENCES = {
    'TOURNAMENT_IS_DRAFT': 'This tournament is still a draft. Publish it first.',
    'TOURNAMENT_CANCELLED': 'This tournament was cancelled, so nothing more can be done to it.',
    'TOURNAMENT_FINISHED': 'This tournament has finished.',
    'MATCHES_PLAYED': ('Matches have already been played, so you cannot cancel it yourself. '
                       'Ask V-ENT support to cancel it.'),
}


def lifecycle_refusal(tournament):
    """The code for why nothing may be drawn, closed, sent, cancelled or
    refunded on this tournament, or None. One answer for every door."""
    if tournament.status == 'cancelled':
        return 'TOURNAMENT_CANCELLED'
    if tournament.status == 'completed' or tournament.completed_at is not None:
        return 'TOURNAMENT_FINISHED'
    if tournament.is_draft:
        return 'TOURNAMENT_IS_DRAFT'
    return None


def cancel_refusal(tournament):
    """Why the organiser cannot cancel and refund, or None."""
    code = lifecycle_refusal(tournament)
    if code:
        return code
    if tournament.bracket_matches.filter(status='completed').exists():
        return 'MATCHES_PLAYED'
    return None


def send_refusal(stage, lines):
    """Why `lines` out of `stage` cannot send, or None. What is being changed is
    the tournament that receives: a finished qualifier still sends its places
    into another tournament that is running."""
    source = stage.tournament if stage is not None else None
    if source is not None and source.status == 'cancelled':
        return 'TOURNAMENT_CANCELLED'
    if source is not None and source.is_draft:
        return 'TOURNAMENT_IS_DRAFT'
    for line in lines:
        code = lifecycle_refusal(line.target.tournament)
        if code == 'TOURNAMENT_IS_DRAFT' and source is not None \
                and line.target.tournament_id != source.pk:
            continue
        if code:
            return code
    if not lines and source is not None:
        return lifecycle_refusal(source)
    return None


def finished(tournament):
    return tournament.status == 'completed' or tournament.completed_at is not None


def results_editable(tournament, error=EditError):
    """Results stay editable after the tournament has ended (inbox 521).

    CEO, 17 October 2026: "even after a tournament has ended, organizers,
    should still be able to edit or change results". Two things still close
    them: a cancelled tournament, and prizes already paid, because money has
    moved on the old places and changing them now would leave it with the
    wrong people. `error` is the class the caller raises (EditError here,
    ResultError at the result door).
    """
    if tournament.status == 'cancelled':
        raise error('TOURNAMENT_CANCELLED')
    if finished(tournament):
        from .models import PrizePayout
        if PrizePayout.objects.filter(tournament=tournament).exists():
            raise error('PRIZES_PAID')


def sent_on(stage):
    """Whether a closed stage has sent anybody on: into the next stage, or
    into another tournament (a qualifier's feeds go when its last stage
    closes). Its results are then built on and stay as they are."""
    return bool(stage.advanced) or stage.outgoing.filter(fired_at__isnull=False).exists()


def reopen_finished(tournament, stage):
    """A result came off a tournament that had ended: it is live again, the
    stage that held the result is running, and the final places come off
    until the last result is entered again, which finishes it the usual way.
    True when the tournament itself was reopened."""
    if stage is not None and stage.status == 'complete':
        stage.status = 'running'
        stage.completed_at = None
        stage.save(update_fields=['status', 'completed_at'])
    if not finished(tournament):
        return False
    tournament.status = 'live'
    tournament.completed_at = None
    tournament.save(update_fields=['status', 'completed_at'])
    tournament.registrations.update(final_position=None)
    return True


def reopen_block(stage):
    """The code for why a stage cannot be opened again, or None when it can.
    The same answer for every format: until prizes are paid (inbox 521), and
    while nothing it feeds has been drawn."""
    tournament = stage.tournament
    try:
        results_editable(tournament)
    except EditError as exc:
        return exc.code
    if stage.status != 'complete':
        return 'STAGE_NOT_CLOSED'
    if _next_drawn(stage):
        return 'NEXT_STAGE_DRAWN'
    return None


def closed_stage(stage):
    """(code, sentence, data) for a change refused because `stage` is closed.
    Says whether it can be opened again, so the screen can offer it."""
    block = reopen_block(stage)
    data = {'stage_id': stage.id, 'stage_label': stage.label, 'can_reopen': block is None}
    if block is None:
        return ('STAGE_CLOSED_REOPEN',
                'This stage is closed. Open it again to change a result.', data)
    if block == 'PRIZES_PAID':
        return block, 'Prizes have been paid, so results can no longer change.', data
    if block in SENTENCES:
        return block, SENTENCES[block], data
    return ('STAGE_CLOSED',
            'This stage is closed and the next one has been drawn from it. Undo that draw, '
            'then open this stage again.', data)


def _closed_error(stage):
    code, message, data = closed_stage(stage)
    return EditError(code, message=message, **data)


def scope(tournament, stage):
    """The matches an edit works on: a stage's own, or a one-format bracket's."""
    if stage is not None:
        return stage.matches.all()
    return tournament.bracket_matches.filter(stage__isnull=True)


def played_count(tournament, stage):
    """How many results an undo would throw away."""
    count = scope(tournament, stage).filter(status__in=PLAYED).count()
    if stage is not None and stage.format == 'battle_royale':
        from .models import BRResult
        count += BRResult.objects.filter(map__lobby__stage=stage).values('map').distinct().count()
    return count


def _named_by(match):
    """What `matchName` on the site reads to call a match by its name ("Final")."""
    return {'is_final': match.is_final, 'winner_place': match.winner_place,
            'loser_place': match.loser_place}


def _brief(match):
    return {'id': match.id, 'round_number': match.round_number,
            'match_number': match.match_number, 'group_number': match.group_number,
            'bracket_side': match.bracket_side, 'status': match.status, **_named_by(match),
            'participant_1': match.participant_1_id, 'participant_2': match.participant_2_id,
            'p1': _who(match.participant_1_id), 'p2': _who(match.participant_2_id)}


def _preview(matches=(), cleared=0, entrants=(), **extra):
    """What a change would undo, answered instead of the change (P4b): the
    matches it would remove or empty, the played results it would clear and
    the entrants it would move. Nothing is written."""
    matches = list(matches)
    return {'preview': True, 'matches_undone': [_brief(m) for m in matches],
            'matches_removed': len(matches), 'results_cleared': cleared,
            'entrants_moved': list(entrants), **extra}


def _cascade_preview(match, later):
    """What one press would take back (B10): this result and every played
    one built on it, each named with its score, and nothing written."""
    taken = [match] + list(later)
    return _preview(taken, len(taken), [m.winner_id for m in taken if m.winner_id],
                    results_taken=[_result_of(m) for m in taken], cascade=True)


def _ids(rows):
    return [r['registration_id'] if isinstance(r, dict) else r for r in rows or []]


def _is_drawn(stage):
    return stage.drawn_at is not None or stage.matches.exists() or stage.br_lobbies.exists()


# ---------------------------------------------------------------------------
# A bracket drawn as one format becomes stage 1
# ---------------------------------------------------------------------------

def adopt(tournament, user):
    """Turn the one-format bracket into the first stage, without touching a
    match: every pairing, score and route stays exactly as played. After this
    the stage tools apply to it, and stages can follow it where its format can
    feed another."""
    not_finished(tournament)
    if tournament.stages.exists():
        raise EditError('ALREADY_IN_STAGES')
    matches = tournament.bracket_matches.filter(stage__isnull=True)
    if not matches.exists():
        raise EditError('NO_BRACKET_YET')
    key = bracket_service.normalize_bracket_type(tournament.bracket_type)
    fmt = formats.get(key)
    if fmt is None or key == 'battle_royale':
        raise EditError('FORMAT_HAS_NO_BRACKET', 'format')

    generation = (BracketGeneration.objects.filter(tournament=tournament)
                  .order_by('-id').first())
    payload = (generation.seed_payload or {}) if generation else {}
    entrants = [int(i) for i in payload.get('registration_ids') or []]
    if not entrants:
        seen = []
        for m in matches.order_by('round_number', 'match_number'):
            for rid in (m.participant_1_id, m.participant_2_id):
                if rid and rid not in seen:
                    seen.append(rid)
        entrants = seen

    stage = TournamentStage.objects.create(
        tournament=tournament, order=0, label=fmt.label, format=key,
        advances=0, groups=0, settings=stage_settings.for_tournament(tournament),
        placement='cross', entrants=entrants, status='running',
        drawn_at=getattr(generation, 'generated_at', None) or timezone.now())
    moved = matches.update(stage=stage)
    _log(tournament, user, 'adopt', stage, format=key, matches=moved)
    return stage


# ---------------------------------------------------------------------------
# Undoing a draw, and undoing an advance
# ---------------------------------------------------------------------------

def _next_drawn(stage):
    """Whether any stage this one's lines feed has been drawn (P1b)."""
    from . import progressions
    for line in progressions.outgoing(stage):
        nxt = line.target
        if nxt.drawn_at is not None or nxt.matches.exists() or nxt.br_lobbies.exists():
            return True
    return False


def undraw(stage, user, discard_results=False, preview=False):
    """Take a stage back to undrawn: its matches go, its plan stays, and it can
    be changed and drawn again. Returns what was removed. With `preview` it
    answers what would be undone and changes nothing (P4b): the guards that
    cannot be waived still refuse, results to throw away are reported."""
    tournament = stage.tournament
    not_finished(tournament)
    if stage.drawn_at is None and not stage.matches.exists() and not stage.br_lobbies.exists():
        raise EditError('STAGE_NOT_DRAWN')
    if _next_drawn(stage):
        raise EditError('NEXT_STAGE_DRAWN')
    from . import results
    disputes = results.gating_disputes(tournament.disputes.filter(match__stage=stage)).count()
    if disputes:
        raise EditError('DISPUTES_OPEN', count=disputes)
    played = played_count(tournament, stage)
    if played and not discard_results and not preview:
        raise EditError('STAGE_HAS_RESULTS', played=played)
    if preview:
        return _preview(stage.matches.all(), played, stage.entrants or [],
                        needs_discard_results=bool(played))

    removed = stage.matches.count()
    stage.matches.all().delete()
    stage.br_lobbies.all().delete()
    stage.entrants = []
    stage.drawn_at = None
    stage.status = 'pending'
    stage.advanced = []
    stage.completed_at = None
    stage.save(update_fields=['entrants', 'drawn_at', 'status', 'advanced', 'completed_at'])
    # Its lines send again when it is played again (P1b).
    from . import progressions
    progressions.clear(stage)

    # Nothing drawn anywhere any more: the tournament is back to waiting for
    # its draw, as it was before the first one.
    if not tournament.is_drawn and tournament.status == 'live':
        tournament.status = 'registration_closed'
        tournament.save(update_fields=['status'])
    _log(tournament, user, 'undraw', stage, matches=removed, results_discarded=played or None)
    return {'matches_removed': removed, 'results_discarded': played}


def unadvance(stage, user, preview=False):
    """Open a closed stage again, so its results can be corrected and who goes
    through decided afresh. Only while the next stage is still undrawn, and on
    a finished tournament only until prizes are paid (`reopen_block`)."""
    tournament = stage.tournament
    block = reopen_block(stage)
    if block:
        raise EditError(block)
    if preview:
        return _preview(entrants=_ids(stage.advanced))
    stage.status = 'running'
    stage.advanced = []
    stage.completed_at = None
    fields = ['status', 'advanced', 'completed_at']
    # A ladder that ended on its date would end again at once: it now runs
    # until the organiser closes it or gives it a new end.
    if stage.format == 'challenge_ladder' and stage.ends_at and stage.ends_at <= timezone.now():
        stage.ends_at = None
        fields.append('ends_at')
    stage.save(update_fields=fields)
    from . import progressions
    progressions.clear(stage)
    reopen_finished(tournament, stage)
    _log(tournament, user, 'unadvance', stage)
    return stage


# ---------------------------------------------------------------------------
# Changing a stage's format in one press
# ---------------------------------------------------------------------------

def reformat(stage, user, *, fmt_key, settings=None, groups=None, advances=None,
             seed_strategy='registration', manual_order=None, discard_results=False,
             draw=True, preview=False):
    """Give a stage a different format (and its rules), and draw it again.

    The plan as a whole must still hold with the new format in it: what feeds
    this stage, and what this stage feeds, are checked the same way the plan
    editor checks them.
    """
    tournament = stage.tournament
    not_finished(tournament)
    was_drawn = _is_drawn(stage)
    from . import progressions
    # Seeding does nothing on a stage a link feeds, so choosing one is named
    # as dropped rather than quietly ignored (K61).
    unseeded = (['seeding'] if seed_strategy not in (None, '', 'registration')
                and stage.pk in progressions.fed_ids(tournament) else [])
    if preview:
        report = (undraw(stage, user, discard_results=discard_results, preview=True)
                  if was_drawn else _preview(needs_discard_results=False))
        mine, dropped, _lines = _planned(stage, fmt_key, settings, groups, advances)
        report.update(format_from=stage.format, format_to=mine['format'], will_redraw=bool(draw),
                      dropped=dropped + unseeded)
        return report
    if was_drawn:
        undraw(stage, user, discard_results=discard_results)
        stage.refresh_from_db()

    mine, dropped, moved_lines = _planned(stage, fmt_key, settings, groups, advances)
    for line_id, place_to in moved_lines:
        Progression.objects.filter(pk=line_id).update(place_to=place_to)
    old = stage.format
    stage.format = mine['format']
    stage.settings = mine['settings']
    stage.groups = mine['groups']
    stage.advances = mine['advances']
    if not stage.label or stage.label == _format_label(old):
        stage.label = mine['label']
    stage.save(update_fields=['format', 'settings', 'groups', 'advances', 'label'])

    summary = None
    if draw:
        prev = stage_engine.previous_stage(stage)
        if prev is None or prev.status == 'complete':
            try:
                summary = stage_engine.draw(stage, user, seed_strategy, manual_order)
            except stage_engine.StageEngineError as exc:
                raise EditError(exc.code, exc.field, **(exc.extra or {}))
    _log(tournament, user, 'reformat', stage, old=old, new=stage.format,
         drawn=bool(summary), seeding=seed_strategy if summary else None)
    return {'stage_id': stage.id, 'format': stage.format, 'draw': summary,
            'dropped': dropped + unseeded}


# ---------------------------------------------------------------------------
# Inside a drawn bracket: moving people
# ---------------------------------------------------------------------------

def _line_refusal(exc):
    return EditError(exc.code, exc.field, line_index=exc.index, message=exc.message,
                     **exc.counts)


def _planned(stage, fmt_key, settings, groups, advances):
    """(the stage's row in the plan once it has this format, the play settings
    it loses, [(line id, new place_to)]): the plan as a whole must still hold,
    checked the way the plan editor checks it, against the plan's own links."""
    from . import progressions
    tournament = stage.tournament
    rows = list(tournament.stages.all().order_by('order'))
    index = next(i for i, s in enumerate(rows) if s.pk == stage.pk)
    stored = progressions.lines_of(tournament).exists()
    wanted, dropped = stage_settings.carry(stage.format, stage.settings, fmt_key, settings)
    proposed = []
    for other in rows:
        row = {'format': other.format, 'label': other.label, 'advances': other.advances,
               'groups': other.groups, 'settings': other.settings, 'placement': other.placement,
               'direct_entrants': other.direct_entrants or []}
        if other.pk == stage.pk:
            row['format'] = fmt_key
            row['settings'] = wanted
            if groups is not None:
                row['groups'] = groups
            if advances is not None:
                row['advances'] = advances
            if fmt_key != stage.format and row['label'] == _format_label(stage.format):
                row['label'] = ''    # the new format's own name, rather than the old one's
        proposed.append(row)
    cleaned = _checked_plan(proposed, lines=stored)
    mine = cleaned[index]
    if not stored:
        return mine, dropped, []

    lines = progressions.plan_lines(tournament, rows)
    out = [l for l in lines if l['source'] == index]
    moved = []
    if out and not stage_settings.feeds_into(mine['format'], mine['settings']):
        label = formats.get(mine['format'])
        raise EditError(
            'FORMAT_FEEDS_NOTHING', 'format', stage=stage.label, stage_index=index,
            message='%s decides a tournament on its own, so nothing can follow it.'
                    % (label.label if label else mine['format']))
    if advances is not None and advances != stage.advances:
        # How many go through is what the link carries (K62): one link from the
        # top of the whole stage moves with it, anything else is refused.
        if not (len(out) == 1 and out[0]['group'] is None and out[0]['place_from'] == 1
                and advances >= 1):
            raise EditError(
                'ADVANCES_SET_BY_LINKS', 'advances',
                message='How many go through is set by the links of this plan. '
                        'Change the links on the plan instead.')
        out[0]['place_to'] = advances
        moved.append((out[0]['id'], advances))
    try:
        progressions.clean(lines, cleaned)
    except progressions.LineError as exc:
        raise _line_refusal(exc)
    mine['advances'] = max([l['place_to'] for l in out], default=0)
    return mine, dropped, moved


def _stage_for(tournament, stage_id):
    if stage_id in (None, '', 0):
        return None
    stage = tournament.stages.filter(pk=stage_id).first()
    if stage is None:
        raise EditError('STAGE_NOT_FOUND')
    return stage


def _registration(tournament, rid, field):
    reg = TournamentRegistration.objects.filter(pk=rid, tournament=tournament).first()
    if reg is None:
        raise EditError('NOT_AN_ENTRANT', field)
    return reg


def _touching(matches, rid):
    from django.db.models import Q
    return matches.filter(Q(participant_1_id=rid) | Q(participant_2_id=rid) | Q(winner_id=rid))


def _movable(match):
    """A match a person can be moved out of or into: not started, or a bye
    (nobody played a bye; it only carried somebody on)."""
    from . import results
    return match.status in OPEN or (match.status == 'bye' and not results.neither_recorded(match))


def _rewrite(match, mapping):
    """Put people where `mapping` ({old registration id: new}) says, in one
    write per match, so two people trading places never pass through a value
    no registration has (MySQL checks a foreign key on every write)."""
    update = {}
    for field in ('participant_1_id', 'participant_2_id', 'winner_id'):
        current = getattr(match, field)
        if current in mapping:
            update[field] = mapping[current]
    if not update:
        return False
    if match.status in OPEN:
        # A side moved into a pairing has not checked in for it.
        update.update(checked_in_p1_at=None, checked_in_p2_at=None)
    BracketMatch.objects.filter(pk=match.pk).update(**update)
    return True


def _no_br(stage):
    if stage is not None and stage.format == 'battle_royale':
        raise EditError('FORMAT_NOT_SUPPORTED', 'format')


def swap(tournament, user, a_id, b_id, stage_id=None):
    """Two entrants trade places in everything of this bracket neither has
    played yet: a knockout seat, a group and all its fixtures, a Swiss pairing.
    """
    not_finished(tournament)
    stage = _stage_for(tournament, stage_id)
    _no_br(stage)
    if a_id == b_id:
        raise EditError('SAME_ENTRANT')
    a = _registration(tournament, a_id, 'a')
    b = _registration(tournament, b_id, 'b')
    matches = scope(tournament, stage)
    if not _touching(matches, a.id).exists() or not _touching(matches, b.id).exists():
        # Somebody not in this bracket is a replacement, not a swap.
        raise EditError('NOT_IN_THIS_BRACKET')
    from django.db.models import Q
    ids = (a.id, b.id)
    touched = list(matches.filter(Q(participant_1_id__in=ids) | Q(participant_2_id__in=ids)
                                  | Q(winner_id__in=ids)))
    played = [m.id for m in touched if not _movable(m)]
    if played:
        raise EditError('ENTRANT_HAS_PLAYED', matches=played)
    for m in touched:
        _rewrite(m, {a.id: b.id, b.id: a.id})

    if stage is not None and stage.entrants:
        order = [int(i) for i in stage.entrants]
        order = [b.id if i == a.id else a.id if i == b.id else i for i in order]
        stage.entrants = order
        stage.save(update_fields=['entrants'])
    _log(tournament, user, 'swap', stage, a=a.id, b=b.id, matches=len(touched))
    return {'matches_changed': len(touched)}


def replace(tournament, user, out_id, in_id, stage_id=None):
    """Somebody takes another entrant's place in everything still to play. What
    the one leaving already played stays theirs; the one coming in must be an
    entrant of this tournament who is not already in this bracket."""
    not_finished(tournament)
    stage = _stage_for(tournament, stage_id)
    _no_br(stage)
    out = _registration(tournament, out_id, 'out')
    incoming = _registration(tournament, in_id, 'in')
    if incoming.status not in ('pending', 'confirmed'):
        raise EditError('NOT_AN_ACTIVE_ENTRANT', 'in')
    matches = scope(tournament, stage)
    if _touching(matches, incoming.id).exists():
        raise EditError('ALREADY_IN_THIS_BRACKET', 'in')
    touched = [m for m in _touching(matches, out.id) if _movable(m)]
    if not touched:
        raise EditError('NOTHING_LEFT_TO_PLAY', 'out')
    if incoming.status == 'pending':
        # Putting them in a match is the organiser letting them in.
        incoming.status = 'confirmed'
        incoming.save(update_fields=['status'])
        from .welcome import welcome_registration
        welcome_registration(incoming)
    for m in touched:
        _rewrite(m, {out.id: incoming.id})
    if stage is not None:
        order = [int(i) for i in (stage.entrants or [])]
        stage.entrants = [incoming.id if i == out.id else i for i in order]
        stage.save(update_fields=['entrants'])
    _log(tournament, user, 'replace', stage, out=out.id, incoming=incoming.id, matches=len(touched))
    return {'matches_changed': len(touched)}


# ---------------------------------------------------------------------------
# Inside a drawn bracket: one match
# ---------------------------------------------------------------------------

def _who(registration_id):
    """The name a side plays under, for the record of a result taken back."""
    if not registration_id:
        return ''
    from .models import TournamentRegistration
    reg = TournamentRegistration.objects.filter(pk=registration_id).first()
    # The name every screen shows a side by (full name for a player, the
    # team's or squad's own name), never the username.
    from .match_shape import names
    return (names(reg)[0] or '') if reg is not None else ''


def _result_of(match):
    """What a match said before it was taken back (B10): kept in the edit
    record with who had entered it, so a correction never loses the old one."""
    return {
        'match': match.id, 'round_number': match.round_number, 'match_number': match.match_number,
        'bracket_side': match.bracket_side, 'group_number': match.group_number, **_named_by(match),
        'p1': _who(match.participant_1_id), 'p2': _who(match.participant_2_id),
        'score': [match.score_p1, match.score_p2],
        'penalties': ([match.penalties_p1, match.penalties_p2]
                      if match.penalties_p1 is not None or match.penalties_p2 is not None else None),
        'half_time': match.half_time or [],
        'winner': _who(match.winner_id), 'status': match.status,
        'recorded_by': (match.recorded_by.username if getattr(match, 'recorded_by_id', None) else None),
        'recorded_at': (match.recorded_at.isoformat() if getattr(match, 'recorded_at', None) else None),
    }


def _links(match, get):
    """[(target, seats)] this match sends somebody into. Both seats of a reset
    grand final come from the first one."""
    out = []
    for target_id, slot, winner in ((match.winner_to_match_id, match.winner_to_slot, True),
                                    (match.loser_to_match_id, match.loser_to_slot, False)):
        if not target_id:
            continue
        target = get(target_id)
        reset = (winner and match.bracket_side == 'grand_final'
                 and target.bracket_side == 'grand_final'
                 and advance._is_replay(match, target))
        out.append((target, [1, 2] if reset else [slot or 1]))
    return out


def _downstream(match, lock=True):
    """(seats, played): everything that rests on this match's outcome.

    `seats` is {match id: [match, {seats filled from here}]}, followed through
    every walkover the bracket settled by itself, since a match can only have
    been settled once what feeds it was. `played` is the matches among them
    that hold a result or a decision, nearest first (B10)."""
    from . import results
    found = {}
    rows = BracketMatch.objects.select_for_update() if lock else BracketMatch.objects

    def get(pk):
        return found[pk][0] if pk in found else rows.get(pk=pk)

    seats, played, queue, seen = {}, [], [match], {match.id}
    while queue:
        here = queue.pop(0)
        links = _links(here, get)
        for target, slots in list(links):
            # A repechage is seated from the finalists (P3 W2b).
            for row in MatchSlot.objects.filter(kind='lost_to', source_match_id=target.id,
                                                source_group__in=slots):
                links.append((get(row.match_id), [row.slot]))
        for target, slots in links:
            found.setdefault(target.id, [target, set()])[1].update(slots)
            if target.id in seen:
                continue
            seen.add(target.id)
            if results.recorded(target):
                played.append(target)
                queue.append(target)
            elif target.status == 'bye':
                queue.append(target)
    seats.update(found)
    return seats, played


def built_on(match, lock=True):
    """The played matches this result sent somebody into, and the ones
    those sent on, nearest first (B10). Taking the result back takes these
    back too."""
    return _downstream(match, lock)[1]


def withdraw(match):
    """Take what `match` sent on back out of the bracket: every seat filled
    from it, and every walkover that was settled because of it. Refused when a
    played result rests on it."""
    seats, played = _downstream(match)
    if played:
        # Say how many results one press would take back with it (B10).
        raise EditError('NEXT_MATCH_ALREADY_PLAYED', next_match=played[0].id,
                        built_on=len(played))
    for target, slots in seats.values():
        update = {}
        for slot in slots:
            update['participant_%d_id' % slot] = None
            update['checked_in_p%d_at' % slot] = None
        update['check_in_deadline'] = None
        if target.status == 'bye':
            update.update(status='scheduled', winner_id=None, completed_at=None)
        BracketMatch.objects.filter(pk=target.pk).update(**update)
    return [target for target, _slots in seats.values()]


def reopen_refusal(match):
    """Why no result can come off this match at all, or None: the prizes are
    paid, the tournament is cancelled, or its stage has sent players on. The
    match room says it before anybody presses (K97)."""
    try:
        results_editable(match.tournament)
    except EditError as exc:
        return exc
    stage = match.stage
    if stage is not None and stage.status == 'complete' and sent_on(stage):
        return _closed_error(stage)
    return None


def reopen(match, user, preview=False, cascade=False, because=None):
    """Take a result back off a match, so it can be played or entered again.

    The winner it sent on comes back out of the next match. When that match
    has been played, `cascade` takes it back too, and everything built on it
    (build list B10: "one press takes back a result and everything built on
    it, naming what it clears"); without it the press is refused and the
    preview names what a cascade would clear. Every result taken back stays in
    the edit record: what it was, who entered it, who took it back.
    """
    if cascade:
        later = built_on(match)
        if later:
            if preview:
                return _cascade_preview(match, later)
            # Furthest first, so each one's next match is open again by the
            # time it is taken back. Any refusal rolls the whole press back.
            for m in reversed(later):
                reopen(BracketMatch.objects.select_for_update().get(pk=m.pk), user, because=match.id)
            match = BracketMatch.objects.select_for_update().get(pk=match.pk)
            reopened = reopen(match, user)
            reopened.cascaded = len(later)
            return reopened
    tournament = match.tournament
    refused = reopen_refusal(match)
    if refused:
        raise refused
    from . import results
    if not results.neither_recorded(match) and match.status not in (
            'completed', 'walkover_p1', 'walkover_p2', 'pending_opponent_confirm',
            'disputed', 'in_progress'):
        raise EditError('NOTHING_TO_REOPEN')
    stage = match.stage
    if stage is not None and stage.format == 'swiss' and stage.matches.filter(
            round_number__gt=match.round_number).exists():
        raise EditError('NEXT_ROUND_ALREADY_DRAWN')
    if stage is not None and stage.format == 'custom_bracket' and match_slots.repechage_built_on(match):
        raise EditError('NEXT_MATCH_ALREADY_PLAYED')
    reseeded = stage is not None and bool((stage.settings or {}).get('reseed'))
    if reseeded and any(results.recorded(m) for m in stage.matches.filter(
            round_number=match.round_number + 1, slots__kind='reseed')):
        # The next round was paired from this one and has been played.
        raise EditError('NEXT_MATCH_ALREADY_PLAYED')
    # Taking the result off is a ruling on any open dispute, so whoever plays
    # in the match cannot make it unless they also run the tournament.
    open_disputes = list(tournament.disputes.filter(match=match,
                                                    status__in=results.OPEN_DISPUTE))
    if (results.gating_disputes(tournament.disputes.filter(match=match)).exists()
            and results.only_reads(match, user)):
        raise EditError('DISPUTES_OPEN')

    seats, played = _downstream(match)
    if played:
        raise EditError('NEXT_MATCH_ALREADY_PLAYED', next_match=played[0].id,
                        built_on=len(played))

    if preview:
        return _preview([match] + [t for t, _slots in seats.values()], 1,
                        [match.winner_id] if match.winner_id else [],
                        results_taken=[_result_of(match)] if match.winner_id or match.status != 'scheduled' else [])

    was = _result_of(match)

    withdraw(match)

    BracketMatch.objects.filter(pk=match.pk).update(
        status='scheduled', winner_id=None, score_p1=0, score_p2=0,
        penalties_p1=None, penalties_p2=None, games=[], half_time=None, started_at=None,
        completed_at=None, forfeit_reason='', recorded_by=None, recorded_at=None,
        # No automatic forfeit on a match somebody took back, and nobody is
        # held to a check-in made for the result that is gone.
        check_in_deadline=None, checked_in_p1_at=None, checked_in_p2_at=None)
    match.score_submissions.all().delete()
    if open_disputes:
        note = 'Upheld: %s took the result off.' % user.username
        tournament.disputes.filter(pk__in=[d.pk for d in open_disputes]).update(
            status='resolved', resolved_at=timezone.now(), resolution_note=note)
        results.announce_ruling(match, open_disputes, 'upheld', user, note)
    if stage is not None and stage.format == 'custom_bracket':
        # Seats the other half of a repechage again.
        match_slots.sync_lost_to(stage)
    if reseeded:
        # Its round is undecided again, so the pairing made from it comes out.
        match_slots.sync_reseeded(stage)
    reopened = reopen_finished(tournament, stage)
    _log(tournament, user, 'reopen', stage, match=match.id,
         tournament_reopened=True if reopened else None,
         was=was, because=because)
    match.refresh_from_db()
    return match


def set_rules(match, user, *, best_of=None, legs=None, draw_allowed=None, whole_round=False):
    """How a match is played, after the draw: best of, two legs, whether it
    may end level. For one match, or every unplayed match of its round."""
    tournament = match.tournament
    not_finished(tournament)
    if match.status not in OPEN:
        raise EditError('MATCH_ALREADY_PLAYED')
    low, high = stage_settings.BEST_OF_RANGE
    update = {}
    if best_of is not None:
        if not low <= best_of <= high:
            raise EditError('OUT_OF_RANGE', 'best_of', low=low, high=high)
        update['best_of'] = best_of
    if legs is not None:
        if legs not in (1, 2):
            raise EditError('OUT_OF_RANGE', 'legs', low=1, high=2)
        update['legs'] = legs
    if draw_allowed is not None:
        if draw_allowed and (match.winner_to_match_id or match.loser_to_match_id or match.is_final):
            # A knockout match sends somebody on; level, it would send nobody.
            raise EditError('KNOCKOUT_NEEDS_A_WINNER', 'draw_allowed')
        update['draw_allowed'] = bool(draw_allowed)
    if not update:
        raise EditError('NOTHING_TO_CHANGE')

    # Where each changed rule was set, so the screen can say so (P1c).
    level = 'round' if whole_round else 'match'
    if whole_round:
        group = (scope(tournament, match.stage).filter(
            round_number=match.round_number, bracket_side=match.bracket_side,
            status__in=OPEN))
        if update.get('draw_allowed'):
            group = group.filter(winner_to_match__isnull=True, loser_to_match__isnull=True,
                                 is_final=False)
        # A round's best of has one store, the stage's per round list the
        # planner writes too, so a match the round makes later (a Swiss round)
        # follows it.
        if 'best_of' in update and match.stage_id:
            stage = match.stage
            settings = dict(stage.settings or {})
            per_round = dict(settings.get('round_best_of') or {})
            per_round[str(match.round_number)] = update['best_of']
            settings['round_best_of'] = per_round
            stage.settings = settings
            stage.save(update_fields=['settings'])
        changed = 0
        for row in group:
            marked = dict(row.settings or {})
            marked.update({k: level for k in update if k != 'best_of' or not match.stage_id})
            BracketMatch.objects.filter(pk=row.pk).update(settings=marked, **update)
            changed += 1
    else:
        marked = dict(match.settings or {})
        marked.update({k: level for k in update})
        changed = BracketMatch.objects.filter(pk=match.pk).update(settings=marked, **update)
    _log(tournament, user, 'rules', match.stage, match=match.id, whole_round=whole_round or None,
         **update)
    return {'matches_changed': changed}


# ---------------------------------------------------------------------------
# Repairs: one group, the last Swiss round (P4b)
# ---------------------------------------------------------------------------

def reopen_group(stage, group, user, discard_results=False, preview=False):
    """Take back what one finished group sent on, so its results can be
    corrected and its places decided afresh.

    The lines that cover the group (its own, or the stage's whole) are un-sent,
    the stage runs again, and a stage in this tournament those lines filled is
    undrawn the way `undraw` does it, so a played result there is thrown away
    only when the organiser says so. Whatever else the stage sent through other
    lines stays sent.
    """
    from . import feeds, progressions
    tournament = stage.tournament
    not_finished(tournament)
    if stage.drawn_at is None:
        raise EditError('STAGE_NOT_DRAWN')
    in_group = stage.matches.filter(group_number=group)
    if not in_group.exists():
        raise EditError('GROUP_NOT_FOUND', 'group')
    if in_group.exclude(status__in=stage_engine.TERMINAL).exists():
        raise EditError('GROUP_NOT_FINISHED', 'group')
    lines = [l for l in progressions.outgoing(stage)
             if l.fired_at is not None and l.group in (None, group)]
    if not lines:
        raise EditError('NOTHING_TO_REOPEN', 'group')

    targets = []
    for line in lines:
        target = line.target
        if target.tournament_id == tournament.tournament_id and _is_drawn(target) \
                and target.id not in [t.id for t in targets]:
            targets.append(target)
    if preview:
        matches, cleared = [], 0
        for target in targets:
            part = undraw(target, user, discard_results=True, preview=True)
            matches += list(target.matches.all())
            cleared += part['results_cleared']
        sent = []
        for line in lines:
            sent += [i for i in _ids(line.sent) if i not in sent]
        return _preview(matches, cleared, sent, needs_discard_results=bool(cleared))

    for target in targets:
        undraw(target, user, discard_results=discard_results)
    for line in lines:
        if feeds.is_feed(line):
            feeds.unqualify(line)
        line.sent = []
        line.fired_at = None
        line.save(update_fields=['sent', 'fired_at'])
    stage.advanced = progressions.sent_union(stage)
    stage.status = 'running'
    stage.completed_at = None
    stage.save(update_fields=['advanced', 'status', 'completed_at'])
    _log(tournament, user, 'reopen_group', stage, group=group, lines=len(lines),
         stages_undrawn=len(targets) or None)
    return {'group': group, 'lines_reopened': len(lines), 'stages_undrawn': len(targets)}


def _last_unplayed_round(stage, round_number):
    """The Swiss round a repair works on: the last one, with no result in it.
    Returns its matches."""
    if stage.format != 'swiss':
        raise EditError('FORMAT_NOT_SUPPORTED', 'format')
    not_finished(stage.tournament)
    if stage.status == 'complete':
        raise _closed_error(stage)
    rounds = sorted(set(stage.matches.values_list('round_number', flat=True)))
    if round_number not in rounds:
        raise EditError('ROUND_NOT_FOUND', 'round')
    if round_number != rounds[-1]:
        raise EditError('NOT_THE_LAST_ROUND', 'round')
    matches = stage.matches.filter(round_number=round_number)
    # A bye is the pairing's, not a result: nobody played it.
    if matches.exclude(status__in=('scheduled', 'bye')).exists():
        raise EditError('ROUND_HAS_RESULTS', 'round')
    return matches


def delete_round(stage, round_number, user, preview=False):
    """Delete the last Swiss round when none of its matches has a result. The
    round before it is complete again; the next round is paired when it is."""
    matches = _last_unplayed_round(stage, round_number)
    if round_number == min(stage.matches.values_list('round_number', flat=True)):
        # The first round is the draw: undo that instead.
        raise EditError('FIRST_ROUND', 'round')
    rows = list(matches)
    people = []
    for m in rows:
        people += [i for i in (m.participant_1_id, m.participant_2_id, m.winner_id)
                   if i and i not in people]
    if preview:
        return _preview(rows, 0, people)
    matches.delete()
    _log(stage.tournament, user, 'drop_round', stage, round=round_number, matches=len(rows))
    return {'round': round_number, 'matches_removed': len(rows)}


#: Entrants a round is paired again without.
GONE = TournamentRegistration.GONE


def _gone(people):
    return list(TournamentRegistration.objects.filter(id__in=people, status__in=GONE)
                .values_list('id', flat=True))


def round_repairs(stage):
    """What can be done to a Swiss stage's rounds right now, so a screen offers
    only what would work: the round that can be paired (after the last one was
    deleted), and the rounds that may be deleted or paired again."""
    out = {'pair_next': None, 'delete': [], 'regenerate': []}
    if stage.format != 'swiss' or stage.drawn_at is None:
        return out
    if lifecycle_refusal(stage.tournament) or stage.status == 'complete':
        return out
    rounds = sorted(set(stage.matches.values_list('round_number', flat=True)))
    if not rounds:
        return out
    if stage_engine.pair_due(stage):
        out['pair_next'] = rounds[-1] + 1
    if len(rounds) < 2:
        return out
    try:
        matches = _last_unplayed_round(stage, rounds[-1])
    except EditError:
        return out
    out['delete'] = [rounds[-1]]
    people = [i for pair in matches.values_list('participant_1_id', 'participant_2_id')
              for i in pair if i]
    if _gone(people):
        out['regenerate'] = [rounds[-1]]
    return out


def regenerate_round(stage, round_number, user, preview=False):
    """Pair the last Swiss round again without an entrant who withdrew or was
    disqualified, while none of its matches has a result."""
    matches = _last_unplayed_round(stage, round_number)
    if round_number == min(stage.matches.values_list('round_number', flat=True)):
        raise EditError('FIRST_ROUND', 'round')
    rows = list(matches)
    people = []
    for m in rows:
        people += [i for i in (m.participant_1_id, m.participant_2_id, m.winner_id)
                   if i and i not in people]
    gone = _gone(people)
    if not gone:
        raise EditError('NOTHING_TO_REGENERATE', 'round')
    if preview:
        return _preview(rows, 0, [i for i in people if i not in gone], withdrawn=gone)
    matches.delete()
    made = stage_engine.next_swiss_round(stage, skip_withdrawn=True)
    if made is None:
        raise EditError('NOTHING_TO_REGENERATE', 'round')
    _log(stage.tournament, user, 'regen_round', stage, round=round_number,
         withdrawn=gone, matches=made['matches_created'])
    return {'round': round_number, 'matches_removed': len(rows),
            'matches_created': made['matches_created'], 'withdrawn': gone}


# ---------------------------------------------------------------------------
# The plan, after the start
# ---------------------------------------------------------------------------

#: What a drawn stage may still change: nothing a played match depends on.
DRAWN_FREE = ('label', 'rules', 'starts_at', 'ends_at', 'place_type', 'location', 'virtual_link')


def _drawn(stage):
    return stage.drawn_at is not None or stage.status != 'pending'


PLAN_FIELDS = ('id', 'format', 'label', 'advances', 'groups', 'rules', 'settings',
               'game_settings', 'placement', 'direct_entrants', 'starts_at', 'ends_at',
               'place_type', 'location', 'virtual_link')


def plan_version(tournament):
    """A short name for the plan as it is stored now: what the organiser
    wrote, not how far it has been played. The planner sends back the one it
    opened with, so a plan somebody else changed meanwhile is not lost."""
    from . import progressions
    rows = list(tournament.stages.all().order_by('order'))
    at = {s.id: i for i, s in enumerate(rows)}
    stored = list(progressions.lines_of(tournament))
    # Lines nobody stored yet are the chain the engine will follow, so storing
    # that chain does not read as a change.
    lines = ([(at.get(l.source_id), at.get(l.target_id), l.group, l.place_from, l.place_to,
               l.side, l.carry_points, l.fire) for l in stored] if stored else
             [(l['source'], l['target'], l['group'], l['place_from'], l['place_to'],
               l['side'], l['carry_points'], l['fire']) for l in progressions.chain(rows)])
    said = [[[getattr(s, f) for f in PLAN_FIELDS] for s in rows], lines]
    return hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()[:16]


def save_plan(tournament, raw_stages, user, participants=None, raw_lines=None, version=None):
    """Save the stage plan at any point before the tournament ends.

    Stages already drawn stay first, in their order, with their format, groups,
    match rules, placement and invited entrants; their name, rules text, time
    and place still change, and while one runs, how many go through. Stages
    not drawn yet change freely, and are added, removed and reordered.
    """
    not_finished(tournament)
    if not isinstance(raw_stages, list):
        raise EditError('NOT_A_LIST', 'stages')
    # One save at a time, so two people saving together cannot both be told
    # their version is the current one.
    type(tournament).objects.select_for_update().only('pk').get(pk=tournament.pk)
    if version and version != plan_version(tournament):
        raise EditError('PLAN_CHANGED', message=(
            'Somebody else changed this plan while you had it open. '
            'Look at their version before you save yours.'))
    existing = list(tournament.stages.all().order_by('order'))
    drawn = [s for s in existing if _drawn(s)]
    by_id = {s.id: s for s in existing}

    # Drawn stages hold the first places, in the order they were played.
    for index, stage in enumerate(drawn):
        if index >= len(raw_stages):
            raise EditError('DRAWN_STAGE_REMOVED', 'stages', stage_index=index)
        sent = raw_stages[index] if isinstance(raw_stages[index], dict) else {}
        try:
            sent_id = int(sent.get('id') or 0)
        except (TypeError, ValueError):
            sent_id = 0
        if sent_id != stage.id:
            raise EditError('STAGE_ORDER_LOCKED', 'stages', stage_index=index)

    merged = []
    for index, raw in enumerate(raw_stages):
        raw = dict(raw) if isinstance(raw, dict) else {}
        stage = by_id.get(int(raw.get('id') or 0)) if str(raw.get('id') or '').isdecimal() else None
        if stage is not None and _drawn(stage):
            # Its shape is what was played. A different format or group count is
            # refused rather than ignored, because the screen offers a way to
            # change it (undo the draw, or change the format) and somebody
            # sending one meant it.
            for field, value in (('format', stage.format), ('groups', stage.groups)):
                if raw.get(field) not in (None, '') and _differs(field, raw[field], value):
                    raise EditError('STAGE_DRAWN_FIELD', field, stage_index=index)
            # The rest of its shape is kept as drawn, whatever arrived with it.
            raw.update({
                'format': stage.format, 'groups': stage.groups, 'placement': stage.placement,
                'direct_entrants': [int(i) for i in (stage.direct_entrants or [])],
                'settings': stage.settings or stage_settings.clean(stage.format, {}),
            })
            if stage.status == 'complete':
                raw['advances'] = stage.advances    # who went through is decided
        merged.append(raw)

    cleaned = _checked_plan(merged, participants=participants if not drawn else None,
                            lines=raw_lines is not None)

    # A stage left to be decided (P4c): everything it could become must fit the
    # size limits the tournament already states.
    from . import format_later
    for index, row in enumerate(cleaned):
        if row['format'] == format_later.UNDECIDED:
            try:
                format_later.check_fit(tournament, row['settings'])
            except format_later.FormatLaterError as exc:
                raise EditError(exc.code, 'settings.%s' % exc.field, stage_index=index, **exc.detail)

    # The lines between the stages (P1b). None is the old planner, which only
    # ever meant the chain its order and advances describe.
    from . import progressions
    if raw_lines is None:
        lines = progressions.chain(cleaned)
    else:
        try:
            lines = progressions.clean(raw_lines, cleaned,
                                       participants=participants if not drawn else None)
        except progressions.LineError as exc:
            raise _line_refusal(exc)
        # `advances` stays meaningful for every reader that still asks it: the
        # most places any line takes out of the stage.
        for index, stage in enumerate(cleaned):
            stage['advances'] = max([l['place_to'] for l in lines if l['source'] == index],
                                    default=0)

    own = set(tournament.registrations.values_list('id', flat=True))
    for index, stage in enumerate(cleaned):
        if stage['direct_entrants'] and index == 0:
            raise EditError('DIRECT_INTO_FIRST_STAGE', 'direct_entrants', stage_index=index)
        if any(i not in own for i in stage['direct_entrants']):
            raise EditError('NOT_AN_ENTRANT', 'direct_entrants', stage_index=index)

    # A stage another tournament feeds, or that feeds another (P2): removing
    # it would delete the feed without anybody deciding to. Asked before
    # anything is written.
    from django.db.models import Q
    from .models import Progression
    keeping = {int(r['id']) for r in merged if str(r.get('id') or '').isdecimal()}
    leaving = [s.id for s in existing if s.id not in keeping]
    if leaving and Progression.objects.filter(
            Q(source_id__in=leaving) & ~Q(target__tournament=tournament)
            | Q(target_id__in=leaving) & ~Q(source__tournament=tournament)).exists():
        raise EditError('STAGE_HAS_FEED', 'stages')

    # Two stages cannot hold one place, even halfway through a save: a stage
    # taken out or moved up still held the number the next one needed, and the
    # save failed. They step aside first (B5 review 2).
    from django.db.models import F
    if existing:
        aside = 1 + max(max(s.order for s in existing), len(cleaned))
        for stage in reversed(existing):
            TournamentStage.objects.filter(pk=stage.pk).update(order=F('order') + aside)

    kept = set()
    for order, (raw, row) in enumerate(zip(merged, cleaned)):
        stage = by_id.get(int(raw.get('id') or 0)) if str(raw.get('id') or '').isdecimal() else None
        if stage is not None and _drawn(stage):
            for field in DRAWN_FREE:
                setattr(stage, field, row[field])
            if stage.status != 'complete':
                stage.advances = row['advances']
            stage.order = order
            stage.save(update_fields=list(DRAWN_FREE) + ['advances', 'order'])
            kept.add(stage.id)
            continue
        if stage is None:
            stage = TournamentStage(tournament=tournament)
        for field in ('label', 'format', 'advances', 'groups', 'rules', 'starts_at', 'ends_at',
                      'place_type', 'location', 'virtual_link', 'settings', 'placement',
                      'direct_entrants'):
            setattr(stage, field, row[field])
        stage.order = order
        stage.save()
        kept.add(stage.id)

    removed = [s.id for s in existing if s.id not in kept]
    TournamentStage.objects.filter(pk__in=removed).delete()
    _save_lines(tournament, lines)
    if removed:
        stage_engine.complete_if_over(tournament, user)
    if drawn or removed:
        _log(tournament, user, 'plan', None, stages=len(cleaned), removed=len(removed) or None)
    return list(tournament.stages.all().order_by('order'))


def _save_lines(tournament, lines):
    """Write the plan's lines. A line that already sent people is what
    happened: it must come back unchanged, and it is kept as it was.

    A line sent again as it was keeps its row. A knockout drawn early has seats
    waiting on that row (`MatchSlot.progression`); replacing it emptied them, and
    the Cup's knockout started with nobody in it (inbox 708, 11 December 2026).
    So the lines into a stage with waiting seats stay as drawn until its draw is
    undone: another line would send people no seat waits for.
    """
    from .models import MatchSlot, Progression
    saved = list(tournament.stages.all().order_by('order'))
    wanted = [(saved[l['source']].id, saved[l['target']].id, l['group'], l['place_from'],
               l['place_to'], l['side']) for l in lines]
    existing = list(Progression.objects.filter(source__tournament=tournament,
                                               target__tournament=tournament))
    fired = {(l.source_id, l.target_id, l.group, l.place_from, l.place_to, l.side): l
             for l in existing if l.fired_at is not None}
    if any(shape not in wanted for shape in fired):
        raise EditError('PROGRESSION_FIRED_LOCKED', 'progressions')
    open_lines = {(l.source_id, l.target_id, l.group, l.place_from, l.place_to, l.side): l
                  for l in existing if l.fired_at is None}
    seated = {}
    for slot in (MatchSlot.objects.filter(kind='place', progression__in=list(open_lines.values()))
                 .select_related('match__stage')):
        seated[slot.match.stage_id] = slot.match.stage
    for target_id, stage in seated.items():
        if ({s for s in open_lines if s[1] == target_id}
                != {s for s in wanted if s[1] == target_id and s not in fired}):
            raise EditError('SEATS_WAIT_ON_LINK', 'progressions', stage=stage.label or stage.order + 1)
    Progression.objects.filter(
        pk__in=[l.id for shape, l in open_lines.items() if shape not in wanted]).delete()
    for line, shape in zip(lines, wanted):
        if shape in fired or shape in open_lines:
            kept = fired.get(shape) or open_lines[shape]
            kept.fire, kept.carry_points, kept.order = line['fire'], line['carry_points'], line['order']
            kept.save(update_fields=['fire', 'carry_points', 'order'])
            continue
        Progression.objects.create(
            source_id=shape[0], target_id=shape[1], group=line['group'],
            place_from=line['place_from'], place_to=line['place_to'], side=line['side'],
            carry_points=line['carry_points'], fire=line['fire'], order=line['order'])


def _format_label(key):
    fmt = formats.get(key)
    return fmt.label if fmt else ''


def _checked_plan(rows, participants=None, lines=False):
    """`stages.plan`, refusing the way the plan door always has: a refusal that
    is a code goes as the code, a sentence goes as VALIDATION_FAILED with the
    sentence beside it and the row it is about."""
    try:
        return stages.plan(rows, participants=participants, lines=lines)
    except stages.StageError as exc:
        text = str(exc)
        if getattr(exc, 'code', None):
            # A sentence with its code: the code is translated, the numbers
            # and names it carries go along for the translation to fill.
            raise EditError(exc.code, getattr(exc, 'field', None), message=text,
                            stage_index=getattr(exc, 'index', None), **exc.params)
        is_code = text.replace('_', '').isalpha() and text.isupper()
        raise EditError(text if is_code else 'VALIDATION_FAILED', getattr(exc, 'field', None),
                        message=None if is_code else text,
                        stage_index=getattr(exc, 'index', None))


def _differs(field, sent, stored):
    if field == 'groups':
        try:
            return int(sent) != int(stored)
        except (TypeError, ValueError):
            return True
    fmt = formats.get(str(sent))
    return (fmt.key if fmt else str(sent)) != stored
