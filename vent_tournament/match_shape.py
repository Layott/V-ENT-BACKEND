"""One description of a bracket match, for every screen that draws one.

The public bracket built its own dict and knew two kinds of entrant, a team and
a lone player, so a squad came back as nothing; it also dropped which side of
a double elimination a match was on, so the losers bracket was drawn as more
of the winners bracket. Every screen reads this now: the public bracket, the
console, the match page.

What is private stays private here, decided once: the room code and password
go only to the two sides and to staff, because a code on a public page is an
invitation to walk into somebody else's match.
"""
from . import match_start


def names(reg):
    """(display name, handle) for an entrant.

    CEO, 27 September 2026, on brackets showing the username and the
    participants tab the full name: "both". A person shows their full name with
    their @username beside it; a team or squad has one name and no handle.
    """
    if reg is None:
        return None, None
    if reg.user_id and reg.user is not None:
        handle = reg.user.username
        return (reg.user.full_name or handle), handle
    return (reg.entrant_name or None), None


def entrant(reg):
    if reg is None:
        return None
    display, handle = names(reg)
    return {
        'registration_id': reg.id,
        'type': reg.entrant_kind,
        'id': reg.entrant_id,
        'name': display,
        'handle': handle,
        'seed': reg.seed,
    }


def _from_place(slot, match):
    """Where a waiting seat's place comes from: a stage (named with its
    tournament when it is another one), or a circuit's ranking (P5c)."""
    line = slot.progression
    if line.is_circuit_line:
        return {'stage': None, 'group': None, 'place': slot.source_place,
                'circuit': line.source_circuit.name, 'tournament': None}
    return {
        'stage': line.source.label, 'group': slot.source_group, 'place': slot.source_place,
        'tournament': (line.source.tournament.tournament_title
                       if line.source.tournament_id != match.tournament_id else None),
    }


def attach_slots(matches):
    """Fetch every match's slots and their source matches in two queries."""
    from django.db.models import Prefetch, prefetch_related_objects
    from .models import MatchSlot
    prefetch_related_objects(list(matches), Prefetch(
        'slots', queryset=MatchSlot.objects.select_related(
            'source_match', 'progression__source__tournament', 'progression__source_circuit')))


def slot_rows(m):
    """Where each side comes from (P1a): a seed, the winner or loser of a match,
    a bye. The screen turns it into words ("Winner of Round 1, match 2"); the
    server sends the facts, never a sentence. Empty for a match not yet
    converted, which the screen reads as "To be decided"."""
    rows = []
    for s in m.slots.all():
        src = s.source_match
        rows.append({
            'slot': s.slot,
            'kind': s.kind,
            'seed': s.seed,
            # A seat of a reseeded knockout: the survivor at this rank of seed.
            'rank': s.source_place if s.kind == 'reseed' else None,
            # A repechage seat: lost to the finalist in this seat of `from`, in
            # this round (P3 W2b).
            'lost_to': ({'side': s.source_group, 'round': s.source_place}
                        if s.kind == 'lost_to' else None),
            'from': None if src is None else {
                'match_id': src.id, 'round': src.round_number, 'side': src.bracket_side,
                'group': src.group_number, 'number': src.match_number,
                'is_final': src.is_final, 'winner_place': src.winner_place,
                'loser_place': src.loser_place,
                # The part of a custom bracket it is in (P3 W2): "Loser of
                # West round 2" and "Loser of East round 2" are two seats.
                'branch': src.branch or '',
            },
            # A seat in a stage drawn early waits for a place (P1d), named
            # with its tournament when the place comes from another one (P2):
            # "Lagos Qualifier, League: place 1".
            'from_place': None if s.kind != 'place' or s.progression is None else _from_place(s, m),
        })
    return rows


def side_shown(m, side):
    """The name to print for a side: who it is, or where they will come from.
    An overlay file prints one name and works nothing out."""
    registration = m.participant_1 if side == 1 else m.participant_2
    if registration is not None:
        return names(registration)[0] or 'To be decided'
    slot = next((row for row in slot_rows(m) if row['slot'] == side), {})
    src, place = slot.get('from'), slot.get('from_place')
    if slot.get('kind') in ('winner', 'loser') and src:
        return '%s of round %s, match %s' % (slot['kind'].capitalize(), src['round'], src['number'])
    if place and place['stage'] and place['place']:
        return '%s, place %s' % (place['stage'], place['place'])
    return 'Bye' if slot.get('kind') == 'bye' else 'To be decided'


def outcome_note(m):
    """How a match ended when nobody played it, in words, or ''. A graphic
    reads this rather than guessing from an empty score: a match neither side
    came to was drawn as a win for the home side (overlay packs, 24 December
    2026)."""
    if m.forfeit_reason == 'both_no_show':
        return 'Nobody turned up'
    if m.status == 'bye':
        return 'Bye'
    if m.status in ('walkover_p1', 'walkover_p2') or (m.forfeit_reason and m.winner_id):
        return 'Walkover'
    return 'Cancelled' if m.status == 'cancelled' else ''


def has_score(m):
    """Whether there is a score to print: not before kick off, and not for a
    match given away or missed with nothing on the board."""
    if m.status == 'scheduled':
        return False
    return not outcome_note(m) or bool(m.score_p1 or m.score_p2)


def state_word(m):
    """Where a match is, in the words a graphic prints."""
    return {'scheduled': 'Next', 'completed': 'Full time'}.get(m.status) or outcome_note(m) or 'Live'


def _rules(m):
    from .match_rules import rules_of
    return rules_of(m)


def _game_settings(m, staff):
    from .game_settings import for_match
    return for_match(m, everyone=not staff)


def _qualifies(m):
    """Whether this match's winner goes through a stage that stops at a
    threshold (P3 W1): nothing is drawn after it and it is not a final."""
    if m.winner_to_match_id or m.is_final or m.bracket_side not in ('winners', 'losers'):
        return False
    stage = m.stage if m.stage_id else None
    if stage is None:
        return False
    from .stage_settings import threshold_of
    return bool(threshold_of(stage.settings))


def _settles(m, slots):
    """(winner's place, loser's place) this match decides. A knockout's match for
    third stores neither, so the console called it "Final, match 2": it is the
    winners-side match both beaten semi-finalists are sent to."""
    if m.winner_place or m.loser_place or m.is_final or m.group_number:
        return m.winner_place, m.loser_place
    if m.bracket_side != 'winners' or m.winner_to_match_id or m.branch or len(slots) != 2:
        return None, None
    sent = all(s['kind'] == 'loser' and s['from'] and s['from']['side'] == 'winners' for s in slots)
    return (3, 4) if sent else (None, None)


def match_row(m, *, private=False, staff=False):
    slots = slot_rows(m)
    winner_place, loser_place = _settles(m, slots)
    row = {
        'match_id': m.id,
        'stage_id': m.stage_id,
        'group_number': m.group_number,
        # The part of a custom bracket it is in (P3 W2), blank elsewhere.
        'branch': m.branch,
        'round_number': m.round_number,
        'match_number': m.match_number,
        'bracket_side': m.bracket_side,
        'is_final': m.is_final,
        # The final place this match settles, when it settles one (a
        # stepladder rung, a match for fifth).
        'winner_place': winner_place,
        'loser_place': loser_place,
        # Its winner goes through a stage that stops at a threshold.
        'qualifies': _qualifies(m),
        'participant_1': entrant(m.participant_1),
        'participant_2': entrant(m.participant_2),
        'winner': entrant(m.winner),
        'winner_registration_id': m.winner_id,
        'score_p1': m.score_p1,
        'score_p2': m.score_p2,
        'penalties_p1': m.penalties_p1,
        'penalties_p2': m.penalties_p2,
        # [{game, p1, p2}], the half-time score of each game (inbox 653).
        'half_time': m.half_time or [],
        'games': m.games or [],
        'best_of': m.best_of,
        'legs': m.legs,
        'draw_allowed': m.draw_allowed,
        'status': m.status,
        'forfeit_reason': m.forfeit_reason,
        'scheduled_at': m.scheduled_at,
        # When it began, and what may be pressed about that: 'start', 'undo' or
        # None (inbox 758). Decided once, so no screen keeps its own list.
        'started_at': m.started_at,
        'start': match_start.offer(m),
        'completed_at': m.completed_at,
        # Where and in which slot (P4b): public, because a player needs to
        # find the machine and a spectator the table.
        'station': m.station,
        'wave': m.wave,
        'check_in': {
            'deadline': m.check_in_deadline,
            'p1_at': m.checked_in_p1_at,
            'p2_at': m.checked_in_p2_at,
        },
        # Whether there is a room yet, which a stranger may know; never what
        # it is.
        'has_room': bool(m.room_code),
        'slots': slots,
        # How it is played and where each rule comes from (P1c).
        'rules': _rules(m),
        # The organiser's game settings for this match (B5): what players may
        # see, or all of them for the people running it. `private` is the
        # room code, which the two sides get too, so it is not the test.
        'game_settings': _game_settings(m, staff),
    }
    if private:
        row['room_code'] = m.room_code
        row['room_password'] = m.room_password
    return row


def place_ranges(matches):
    """{match id: (best, worst)} for every match that leads to stated places.

    A match played for fifth to eighth leads to the match for fifth and the
    match for seventh; its range is what they settle between them. Worked out
    by following the pointers, so a screen can title a section "Places 5 to 8"
    without knowing how the bracket was built. Empty for a plain knockout.
    """
    by_id = {m.id: m for m in matches}
    if not any(m.winner_place or m.loser_place for m in matches):
        return {}
    memo = {}

    def reach(m, depth=0):
        if m.id in memo:
            return memo[m.id]
        found = {p for p in (m.winner_place, m.loser_place) if p}
        if depth < 64:
            for nxt in (m.winner_to_match_id, m.loser_to_match_id):
                if nxt in by_id:
                    found |= reach(by_id[nxt], depth + 1)
        memo[m.id] = found
        return found

    out = {}
    for m in matches:
        found = reach(m)
        if found:
            out[m.id] = (min(found), max(found))
    return out


def rounds_of(matches, *, private_for=None):
    """[{round, bracket_side, group_number, matches}] in playing order."""
    ranges = place_ranges(matches)
    attach_slots(matches)
    buckets = {}
    for m in matches:
        key = (m.group_number or 0, {'winners': 0, 'losers': 1, 'grand_final': 2,
                                     'placement': 3}
               .get(m.bracket_side, 0), m.round_number)
        buckets.setdefault(key, []).append(m)
    out = []
    for key in sorted(buckets):
        group, _side, rnd = key
        ms = sorted(buckets[key], key=lambda x: x.match_number)
        out.append({
            'round': rnd,
            'bracket_side': ms[0].bracket_side,
            'group_number': group or None,
            'matches': [dict(match_row(x, private=bool(private_for and private_for(x))),
                             places=list(ranges[x.id]) if x.id in ranges else None)
                        for x in ms],
        })
    return out


def select_related(qs):
    return qs.select_related(
        'participant_1__team', 'participant_1__user', 'participant_1__squad',
        'participant_2__team', 'participant_2__user', 'participant_2__squad',
        'winner__team', 'winner__user', 'winner__squad', 'stage', 'tournament')
