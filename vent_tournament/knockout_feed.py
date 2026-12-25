"""What a knockout gives a broadcast (build list B8).

The feed already carried the live list, the teams and the drawn bracket. A
knockout show needs more, in one block every graphic can read by name, so an
uploaded design (B9) can bind "first place's name" or "the MVP's picture" to a
field that always exists:

    stations        each station: what is playing there now, and what is next
    rounds          the bracket by round, each match marked top or bottom half,
                    any size (64 entrants is six rounds)
    results_today   finished today, newest first (the venue's day)
    places          the finishing order, with the prize each place pays and
                    whether it sends the player on (Division 2, by a feed);
                    a place is named only once it is settled
    lower_rounds    the losers' side of a double elimination, by round; empty
                    for any other bracket. `final` is then the grand final
    champion        whoever holds first place, once first place is settled
    mvp             the player the organiser named, with their picture

One definition of a side (`side_identity`) for all of it, so a name never reads
two ways on two graphics.
"""
import copy
from collections import Counter
from decimal import ROUND_DOWN, Decimal

from django.utils import timezone

from . import match_shape, match_slots
from .models import BracketMatch, Progression, TournamentPrizeDistribution, TournamentStation
from .on_air import first_waiting
from .stations import house_fields

ROUND_WORDS = {1: 'Final', 2: 'Semi-finals', 3: 'Quarter-finals'}

# What side_identity reads off a registration, joined once so a match list is not
# a query per person (the feed polls every few seconds).
_PARTICIPANT_PARTS = tuple('%s__%s' % (p, part) for p in ('participant_1', 'participant_2', 'winner')
                          for part in ('user', 'team', 'squad'))


def _side(m, side, request):
    from .views_overlay_feed import side_identity
    registration, score, penalties = (
        (m.participant_1, m.score_p1, m.penalties_p1) if side == 1
        else (m.participant_2, m.score_p2, m.penalties_p2))
    identity = side_identity(registration, request) if registration is not None else None
    return dict(identity or {'name': '', 'tag': '', 'logo': ''}, score=score,
                penalties=penalties, shown=match_shape.side_shown(m, side))


THIRD_PLACE = 'Third place'


class Labels:
    """What each match of one tournament is called, and which one is for third.
    One query, shared by every shape that names a round, so a third place match
    is never called the final (inbox 715).

    The match for third is a winners-side match in the final's own round that is
    not the final, the same rule `stage_engine` places third and fourth by; one
    that settles another place (a match for fifth) is not it.
    """

    def __init__(self, tournament_id):
        from .stage_settings import is_table
        rows = list(BracketMatch.objects.filter(tournament_id=tournament_id).values_list(
            'id', 'stage_id', 'stage__format', 'bracket_side', 'round_number', 'is_final',
            'winner_place'))
        self._last, self._tables, finals, self.third_ids = {}, set(), set(), set()
        self._last_lower, self._grand = {}, {}
        for _id, stage, fmt, side, number, is_final, _place in rows:
            if fmt and is_table(fmt):
                self._tables.add(stage)
            if side == 'winners':
                self._last[stage] = max(number, self._last.get(stage, 0))
                if is_final:
                    finals.add((stage, number))
            elif side == 'losers':
                self._last_lower[stage] = max(number, self._last_lower.get(stage, 0))
            elif side == 'grand_final':
                self._grand.setdefault(stage, set()).add(number)
        for pk, stage, _fmt, side, number, is_final, place in rows:
            if side == 'winners' and not is_final and place in (None, 3) and (stage, number) in finals:
                self.third_ids.add(pk)

    def is_third(self, match):
        return match.id in self.third_ids

    def label(self, match):
        if self.is_third(match):
            return THIRD_PLACE
        if match.group_number or match.stage_id in self._tables:
            return 'Round %d' % match.round_number
        return self.round_name(match.stage_id, match.bracket_side, match.round_number,
                               match.is_final)

    def round_name(self, stage, side, number, is_final=False):
        """A knockout round in the words the bracket on the site uses. The last
        round of the winners' side of a double elimination is no final: a grand
        final follows it."""
        grand = self._grand.get(stage)
        if side == 'grand_final':
            return 'Grand final, reset' if len(grand) > 1 and number == max(grand) else 'Grand final'
        if side == 'losers':
            return ('Losers final' if grand and number == self._last_lower.get(stage)
                    else 'Losers round %d' % number)
        last = self._last.get(stage) or number
        if grand:
            return 'Winners final' if number == last else 'Winners round %d' % number
        return 'Final' if is_final else _round_label(number, last)


def brief(m, request, labels=None):
    """One match, the way every part of this block describes it."""
    from .views_overlay_feed import _group_name
    labels = labels or Labels(m.tournament_id)
    winner = None
    if m.winner_id and m.winner_id == m.participant_1_id:
        winner = 'home'
    elif m.winner_id and m.winner_id == m.participant_2_id:
        winner = 'away'
    return {
        'match_id': m.id,
        'round': m.round_number,
        'round_label': labels.label(m),
        'is_third_place': labels.is_third(m),
        'match': m.match_number,
        'status': m.status,
        'note': match_shape.outcome_note(m),
        'group_name': _group_name(m.group_number) if m.group_number else '',
        'station': m.station or '',
        'home': _side(m, 1, request),
        'away': _side(m, 2, request),
        'winner': winner,
        'scheduled_at': m.scheduled_at.isoformat() if m.scheduled_at else None,
        'completed_at': m.completed_at.isoformat() if m.completed_at else None,
    }


def _stage_rows(tournament):
    """The matches of the knockout's own stage, both sides of the draw."""
    rows = BracketMatch.objects.filter(tournament=tournament).select_related(
        'participant_1', 'participant_2', 'winner',
        *_PARTICIPANT_PARTS)
    stage = tournament.stages.order_by('-order', '-id').first() if hasattr(tournament, 'stages') else None
    if stage is not None and rows.filter(stage__isnull=False).exists():
        from .stage_settings import is_table
        if is_table(stage.format):
            return rows.none()
        rows = rows.filter(stage=stage)
    return rows


def deciders(tournament, labels=None):
    """(final, third place match), either of them None before the draw. A grand
    final that may be played again is the first one until the second has its
    two sides."""
    labels = labels or Labels(tournament.pk)
    rows = list(_stage_rows(tournament).order_by('round_number', 'match_number'))
    finals = sorted((m for m in rows if m.is_final),
                    key=lambda m: (bool(m.participant_1_id and m.participant_2_id), m.round_number))
    final = finals[-1] if finals else None
    if final is not None and final.bracket_side == 'grand_final' and not (
            final.participant_1_id and final.participant_2_id and final.status != 'bye'):
        # A reset nobody has to play is not the final: the first one decided it.
        final = next((m for m in rows if m.bracket_side == 'grand_final'), final)
    third = next((m for m in rows if labels.is_third(m)), None)
    return final, third


def _main_matches(tournament):
    """The knockout's own matches: the winners' side of its last stage, or the
    whole tournament when it has no stages.

    A staged tournament reads its LAST stage only, even while that stage has
    no matches yet. It used to fall back to every match in the tournament, so
    during a group stage the bracket graphic drew the group rounds as
    quarter-finals, semi-finals and a final, and the champion graphic named
    whoever won a group's last round (inbox 680, found on the Challengers Cup
    rehearsal, 11 December 2026). A last stage that is a table (league, round
    robin, Swiss) has no knockout to draw at all. Matches carrying no stage
    (a tournament run before stages existed) still read as one bracket.
    """
    rows = _stage_rows(tournament)
    if rows.filter(bracket_side='winners').exists():
        rows = rows.filter(bracket_side='winners')
    return list(rows.order_by('round_number', 'match_number'))


def _round_label(round_number, last_round):
    from_end = last_round - round_number + 1
    if from_end in ROUND_WORDS:
        return ROUND_WORDS[from_end]
    return 'Round of %d' % (2 ** from_end) if from_end <= 7 else 'Round %d' % round_number


def rounds(matches, request, labels=None):
    if not matches:
        return []
    labels = labels or Labels(matches[0].tournament_id)
    match_shape.attach_slots(matches)
    out = []
    for number in sorted({m.round_number for m in matches}):
        # The final first, the match for third after it, and outside the halves.
        here = sorted((m for m in matches if m.round_number == number),
                      key=lambda x: (labels.is_third(x), x.match_number))
        drawn = sum(1 for m in here if not labels.is_third(m))
        half = drawn / 2.0
        rows = []
        for i, m in enumerate(here):
            row = brief(m, request, labels)
            row['half'] = None if drawn < 2 or i >= drawn else ('top' if i < half else 'bottom')
            rows.append(row)
        first = here[0]
        out.append({'round': number, 'matches': rows,
                    'label': labels.round_name(first.stage_id, first.bracket_side, number)})
    return out


def stations_now_next(tournament, request, labels=None):
    labels = labels or Labels(tournament.pk)
    out = []
    for station in (TournamentStation.objects.filter(tournament=tournament)
                    .select_related('house_station__branch__organization').order_by('position', 'id')):
        here = BracketMatch.objects.filter(tournament=tournament, station=station.name).select_related(
            'participant_1', 'participant_2', 'winner',
        *_PARTICIPANT_PARTS)
        now = here.filter(status='in_progress').order_by(*BracketMatch.SCHEDULE_ORDER).first()
        waiting = first_waiting(here.filter(status='scheduled').order_by(*BracketMatch.SCHEDULE_ORDER))
        out.append({
            'name': station.name, 'slug': station.slug, 'consoles': station.consoles,
            'streamed': station.streamed,
            **house_fields(station),
            'now': brief(now, request, labels) if now else None,
            'next': brief(waiting, request, labels) if waiting else None,
        })
    return out


def _finished(tournament):
    """Every match two sides were down to play and that has ended, whether it
    was played, given to one side or missed by both. A free pass is no result."""
    return BracketMatch.objects.filter(
        tournament=tournament,
        status__in=('completed', 'walkover_p1', 'walkover_p2', 'bye'),
        participant_1__isnull=False, participant_2__isnull=False)


def _finished_today(tournament):
    return _finished(tournament).filter(completed_at__date=timezone.localdate())


def _results(done, tournament, request, limit, labels=None):
    """Newest first."""
    labels = labels or Labels(tournament.pk)
    done = done.select_related(
        'participant_1', 'participant_2', 'winner',
        *_PARTICIPANT_PARTS).order_by('-completed_at', '-id')[:limit]
    return [brief(m, request, labels) for m in done]


def _qualifying_places(tournament):
    """How many places go on to another tournament by a feed (Division 2), or 0."""
    best = 0
    for line in Progression.objects.filter(source__tournament=tournament).select_related('target'):
        if line.target.tournament_id != tournament.pk:
            best = max(best, line.place_to or 0)
    return best


def _played_out(matches, slots, order, seeds, second_wins=False):
    """Copies of a bracket's matches with everything left decided, side one (or
    side two) winning and a stand-in for anybody not known yet. Never saved.

    The placing rule reads a finished bracket, so this is how it is asked mid
    play: there is no second copy of "which round means which place". `slots`
    (`match_slots.later_seats`) fill after a round, by the rules the stored
    bracket fills them by; `order` and `seeds` rank a reseeded round."""
    from .services.advance import _is_replay
    from .stage_engine import TERMINAL

    rows = {m.id: copy.copy(m) for m in matches}
    waiting = {m.id: m for m in rows.values() if m.status not in TERMINAL}
    feeds, sources = set(), {}
    for m in rows.values():
        for target, slot in ((m.winner_to_match_id, m.winner_to_slot),
                             (m.loser_to_match_id, m.loser_to_slot)):
            if target:
                feeds.add((target, 1 if slot == 1 else 2))
                sources.setdefault(target, set()).add(m.id)

    later = {}
    for s in slots:
        if s.match_id in waiting and waiting[s.match_id].status not in match_slots.PLAYED:
            later.setdefault(s.match_id, {})[s.slot] = s

    def put(target, slot, registration_id):
        if target in waiting and registration_id:
            setattr(waiting[target], 'participant_%d_id' % (1 if slot == 1 else 2), registration_id)

    while waiting:
        m = next((x for x in sorted(waiting.values(), key=lambda x: (x.round_number, x.id))
                  if not sources.get(x.id, set()) & set(waiting)), None)
        m = m or min(waiting.values(), key=lambda x: (x.round_number, x.id))
        if m.status == 'bye':                           # a reset nobody has to play
            del waiting[m.id]
            continue
        seats = later.get(m.id, {})
        ranks = {slot: s.source_place for slot, s in seats.items() if s.kind == 'reseed'}
        if ranks:
            _decided, pairs = match_slots.reseeded_pairs(
                rows.values(), {m.id: ranks}, m.round_number, order, seeds)
            m.participant_1_id, m.participant_2_id = pairs[m.id]
        for slot, s in seats.items():
            if s.kind == 'lost_to':
                final = rows[s.source_match_id]
                finalist = getattr(final, 'participant_%d_id' % s.source_group)
                setattr(m, 'participant_%d_id' % slot, match_slots.lost_to_want(
                    rows.values(), finalist, final, s.source_place) if finalist else None)
        for slot in (1, 2):
            if slot not in seats and getattr(m, 'participant_%d_id' % slot) is None \
                    and (m.id, slot) not in feeds:
                put(m.id, slot, -(2 * m.id + slot))     # a stand-in, unique across stages
        del waiting[m.id]
        sides = [s for s in (m.participant_1_id, m.participant_2_id) if s]
        if len(sides) < 2:
            m.status, m.winner_id = 'bye', (sides[0] if sides else None)
        else:
            m.status, m.winner_id = 'completed', sides[1 if second_wins else 0]
        target = waiting.get(m.winner_to_match_id)
        if (m.bracket_side == 'grand_final' and target is not None
                and target.bracket_side == 'grand_final' and _is_replay(m, target)):
            # The reset is played by the same two, and only when side two won.
            if m.winner_id == m.participant_1_id:
                target.participant_1_id = target.winner_id = m.winner_id
                target.status = 'bye'
            else:
                target.participant_1_id, target.participant_2_id = m.participant_1_id, m.participant_2_id
            continue
        put(m.winner_to_match_id, m.winner_to_slot, m.winner_id)
        if len(sides) == 2:
            put(m.loser_to_match_id, m.loser_to_slot,
                m.participant_2_id if m.winner_id == m.participant_1_id else m.participant_1_id)
    return list(rows.values())


def _settled_in(matches, slots, one, other):
    """Of the places `one` play-out gives, those nothing left can move: the
    side has played, has no match still to come, and lands on the same place
    when the rest goes the other way."""
    from .stage_engine import TERMINAL

    if match_slots.repechage_size_unknown(matches, slots):
        return {}
    done, open_ = set(), set()
    for m in matches:
        (done if m.status in TERMINAL else open_).update((m.participant_1_id, m.participant_2_id))
    waiting = match_slots.may_still_be_seated(matches, slots)
    return {rid: p for rid, p in one.items()
            if rid in done and rid not in open_ and rid not in waiting and other.get(rid) == p}


def _finishing_order(tournament):
    """(positions, settled) before the final places are written: the place of
    every finishing position of the deciding stage, best first, and
    {registration id: place} for those already decided."""
    from . import formats, progressions, stage_engine

    def seeds_in(matches):
        ids = {p for m in matches for p in (m.participant_1_id, m.participant_2_id)}
        return dict(tournament.registrations.filter(id__in=ids - {None}).values_list('id', 'seed'))

    if tournament.stages.exists():
        group = progressions.placement_order(tournament)[0]
        matches = {s.id: list(s.matches.all()) for s in group}
        finished = {s.id: stage_engine.stage_finished(s) for s in group}
        knockout = {s.id: s.drawn_at is not None and stage_engine.placed_by_matches(s) for s in group}
        # A table decides nothing until it is finished.
        if all(knockout[s.id] or finished[s.id] for s in group):
            every = [m for s in group for m in matches[s.id]]
            slots = match_slots.later_seats(every)
            seeds = seeds_in(every)
            order = {s.id: {int(rid): i for i, rid in enumerate(s.entrants or [])} for s in group}
            runs = []
            for second_wins in (False, True):
                played = {s.id: _played_out(matches[s.id], slots, order[s.id], seeds, second_wins)
                          for s in group if knockout[s.id]}
                runs.append(stage_engine.place_stages(
                    [group], lambda s: stage_engine.standings(s, played.get(s.id))))
            one, other = runs
            if all(finished.values()):
                return sorted(one.values()), one
            return sorted(one.values()), _settled_in(every, slots, one, other)
        entrants = sum(len(s.entrants or []) for s in group)
        return list(range(1, entrants + 1)), {}

    matches = list(tournament.bracket_matches.all())
    fmt = formats.get(tournament.bracket_type or 'single_elimination')
    if fmt is not None and fmt.advancement != 'knockout':
        # Everybody confirmed: winner stays on makes its matches one at a time.
        return list(range(1, len(stage_engine.seeds_of(tournament, None)) + 1)), {}
    # The rule services/advance.py writes these places with when it ends.
    slots = match_slots.later_seats(matches)
    seeds = seeds_in(matches)
    one, other = (stage_engine.knockout_places(_played_out(matches, slots, {}, seeds, second))
                  for second in (False, True))
    return sorted(one.values()), _settled_in(matches, slots, one, other)


def _prize_shown(prizes, place, sharing):
    """What each of the `sharing` entrants on `place` is paid, as the feed's
    prize fields. A shared place covers as many positions as it has people and
    splits those prizes equally, the rule `services/prizes.py` pays by: two on
    third showed the whole third prize each while the payout gave them half of
    third and fourth together (24 December 2026)."""
    from .money import amount_label
    from .views import prize_row
    rows = [prize_row(prizes[p]) for p in range(place, place + sharing) if p in prizes]
    if not rows:
        return {'prize': '', 'prize_currency': '', 'prize_vc': '', 'prize_label': '',
                'prize_extras': '', 'prize_shared': False}
    # As announced where every prize in it was typed in one currency, else in coins.
    typed = (all(r['amount'] is not None for r in rows)
             and len({r['currency'] for r in rows}) == 1)

    def share(field):
        if sharing == 1:
            return rows[0][field]
        total = sum(Decimal(r[field]) for r in rows)
        return str((total / sharing).quantize(Decimal('1'), rounding=ROUND_DOWN))

    amount, currency = share('amount' if typed else 'prize'), rows[0]['currency'] if typed else 'VC'
    return {'prize': amount, 'prize_currency': currency, 'prize_vc': share('prize'),
            'prize_label': amount_label(amount, currency),
            'prize_extras': ', '.join(r['extras'] for r in rows if r['extras']),
            'prize_shared': sharing > 1}


def places(tournament, request):
    """The finishing order, a row per position, first place first. A row keeps
    its place and prize from the start and names somebody only once that
    position is settled (inbox 711: the live standings put quarter-final losers
    in third, beside the third place prize, before the match that decided it).
    """
    from . import stage_engine
    from .models import TournamentRegistration
    # The places the tournament wrote when it finished (results.py
    # assign_final_positions), the same ones the champion and the payout read.
    finished = dict(TournamentRegistration.objects.filter(
        tournament=tournament, final_position__isnull=False).values_list('id', 'final_position'))
    if finished:
        positions, settled = sorted(finished.values()), finished
    else:
        positions, settled = _finishing_order(tournament)
    prizes = {p.position: p for p in TournamentPrizeDistribution.objects.filter(tournament=tournament)}
    through = _qualifying_places(tournament)
    # A threshold knockout or a GSL says who has gone through before it ends.
    stage = None if finished else tournament.stages.order_by('-order', '-id').first()
    sent_on = {r['registration_id'] for r in (stage_engine.standings(stage) if stage else [])
               if r.get('status') == 'qualified'}
    regs = TournamentRegistration.objects.select_related('user', 'team', 'squad').in_bulk(list(settled))
    holders = {}
    for reg in sorted(regs.values(), key=lambda r: (r.seed if r.seed is not None else 10 ** 6, r.id)):
        holders.setdefault(settled[reg.id], []).append(reg)
    # Every prize position has a row, even one nobody is drawn into yet, unless
    # a shared place already covers it.
    sharing = Counter(positions)
    covered = {p for place, n in sharing.items() for p in range(place, place + n)}
    positions = sorted(positions + [p for p in prizes if p not in covered])
    from .views_overlay_feed import side_identity
    out = []
    for rank in positions:
        waiting = holders.get(rank)
        reg = waiting.pop(0) if waiting else None
        identity = side_identity(reg, request) or {'name': '', 'tag': '', 'logo': ''}
        # Through prize_row, the one reader every screen uses: the prize as
        # the organiser announced it ("500000" NGN), and the coins that pay it.
        # This sent the coin figure beside the typed currency, so a prize of
        # 500,000 naira reached the broadcast as "500 NGN" (B13, 4 December 2026).
        out.append(dict(
            identity,
            place=rank,
            **_prize_shown(prizes, rank, sharing.get(rank, 1)),
            qualified=reg is not None and bool(reg.id in sent_on or (through and rank <= through)),
            settled=reg is not None,
        ))
    return out


def mvp(tournament, request):
    registration = getattr(tournament, 'mvp_registration', None)
    if registration is None:
        return None
    from .views_overlay_feed import side_identity
    identity = side_identity(registration, request)
    if identity is None:
        return None
    return dict(identity, note=getattr(tournament, 'mvp_note', '') or '')


def block(tournament, request, labels=None):
    labels = labels or Labels(tournament.pk)
    matches = _main_matches(tournament)
    decider, third = deciders(tournament, labels)
    order = places(tournament, request)
    # First place is the one definition of a champion, for every format: read
    # off "the last match of the winners' side", a double elimination was won
    # before its grand final and a league never at all.
    first = [r for r in order if r['place'] == 1 and r['settled']]
    champion = ({k: first[0][k] for k in ('name', 'tag', 'logo')} if len(first) == 1 else None)
    lower = list(
        _stage_rows(tournament).filter(bracket_side='losers')
        .order_by('round_number', 'match_number'))
    return {
        'stations': stations_now_next(tournament, request, labels),
        'rounds': rounds(matches, request, labels),
        'lower_rounds': rounds(lower, request, labels),
        'final': brief(decider, request, labels) if decider else None,
        'third_place': brief(third, request, labels) if third else None,
        'results_today': _results(_finished_today(tournament), tournament, request, 20, labels),
        'results_today_count': _finished_today(tournament).count(),
        # Every result of the tournament, whatever the day, the format or the
        # stage: 64 at most, and how many there really are.
        'results': _results(_finished(tournament), tournament, request, 64, labels),
        'results_count': _finished(tournament).count(),
        'places': order,
        'champion': champion,
        'mvp': mvp(tournament, request),
    }


def stamp(data):
    """Changes whenever anything a knockout graphic draws changes."""
    parts = []
    for r in data.get('rounds', []) + data.get('lower_rounds', []):
        for m in r['matches']:
            parts.append('%s%s%s%s%s' % (m['match_id'], m['status'][:1], m['home']['score'],
                                         m['away']['score'], m['winner'] or ''))
    for s in data.get('stations', []):
        parts.append('%s:%s:%s' % (s['slug'], (s['now'] or {}).get('match_id'), (s['next'] or {}).get('match_id')))
    parts.append('%s/%s' % (len(data.get('results_today', [])), data.get('results_count')))
    parts.append(str(len(data.get('places', []))))
    parts.append(((data.get('mvp') or {}).get('name') or ''))
    import hashlib
    return hashlib.sha1('|'.join(parts).encode('utf-8')).hexdigest()[:12]
