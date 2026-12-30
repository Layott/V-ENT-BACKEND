"""Running a tournament made of stages: draw one, play it, carry people on.

`stages.py` checks a plan. This runs it. A stage used to be a line in a plan
with nowhere to put its matches, and advancing trusted whatever standings the
browser sent, which meant the page that happened to be open decided who went
through. Now:

  * **Drawing** a stage takes its entrants (the registrations for the first
    stage; the people the previous stage sent on, placed by the stage's rule,
    for every later one; plus anybody seeded straight into it) and draws them
    with the same generators a single-format tournament uses.
  * **Standings** are worked out here, on the server, from the stage's own
    matches, for every format: a table for groups and leagues, a record and
    Buchholz for Swiss, finishing places for a knockout and for GSL groups.
  * **Advancing** reads those standings. The organiser still presses it, sees
    the list first, may reorder it, and an open dispute still stops it.

Linking follows toornament's placement and start.gg's progressions: so many
per group go through, group winners meet runners-up of another group (1A v
2B), and an invited side can start in a later stage.
"""
from datetime import timedelta
import random

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import formats, ranking, results, stage_settings


class StageEngineError(ValueError):
    def __init__(self, code, field=None, **extra):
        super().__init__(code)
        self.code = code
        self.field = field
        self.extra = extra


TERMINAL = ('completed', 'bye', 'walkover_p1', 'walkover_p2', 'cancelled')


# ---------------------------------------------------------------------------
# Who enters a stage
# ---------------------------------------------------------------------------

def _stages(tournament):
    return list(tournament.stages.all().order_by('order'))


# The stages are a graph joined by progression lines (P1b, design section 6),
# not a chain by `order`. These two keep their old names so every caller that
# asks "the stage before" or "the stage after" follows the lines: the first
# line in and the first line out.

def previous_stage(stage):
    """The stage of this tournament that feeds this one. A feed from another
    tournament (P2) is not a previous stage."""
    from . import progressions
    feeding = [l for l in progressions.incoming(stage)
               if l.source_id and l.source.tournament_id == stage.tournament_id]
    return feeding[0].source if feeding else None


def next_stage(stage):
    """The stage of this tournament this one feeds. A feed into another
    tournament (P2) is not a next stage: a qualifier still finishes."""
    from . import progressions
    out = [l for l in progressions.outgoing(stage) if l.target.tournament_id == stage.tournament_id]
    return out[0].target if out else None


def _later_direct(stage):
    """Registration ids seeded straight into any other stage: a starting stage
    leaves them to the stage they were placed in."""
    ids = set()
    for other in stage.tournament.stages.exclude(pk=stage.pk):
        ids.update(int(i) for i in (other.direct_entrants or []))
    return ids


def entrants_for(stage, seed_strategy='registration', manual_order=None):
    """Who plays in this stage, best seed first (the upper bracket's, when
    some come in on the lower side: see `entrants_and_lower`)."""
    return entrants_and_lower(stage, seed_strategy, manual_order)[0]


def entrants_and_lower(stage, seed_strategy='registration', manual_order=None):
    """(entrants, lower side entrants), each best seed first.

    A stage no line feeds starts the tournament: its own invited entrants when
    it has them (one of two pools), else the confirmed registrations nobody
    was placed past. A fed stage takes what its lines sent, in line order,
    the lines into a double elimination's lower bracket kept apart.
    """
    from .models import TournamentRegistration
    from .services import bracket
    from . import progressions

    tournament = stage.tournament
    direct = [int(i) for i in (stage.direct_entrants or [])]
    feeding = progressions.incoming(stage)
    lower = []

    if not feeding:
        if direct:
            by_id = {r.id: r for r in bracket.confirmed_registrations(tournament)}
            return [by_id[i] for i in direct if i in by_id], []
        skip = _later_direct(stage)
        regs = [r for r in bracket.confirmed_registrations(tournament) if r.id not in skip]
        ordered = bracket.seed_registrations(regs, seed_strategy, manual_order)
    else:
        if any(line.fired_at is None for line in feeding):
            raise StageEngineError('PREVIOUS_STAGE_NOT_FINISHED')
        carried = [int(row['registration_id']) for line in feeding if line.side != 'losers'
                   for row in (line.sent or []) if row.get('registration_id')]
        low_ids = [int(row['registration_id']) for line in feeding if line.side == 'losers'
                   for row in (line.sent or []) if row.get('registration_id')]
        by_id = {r.id: r for r in TournamentRegistration.objects.filter(
            id__in=carried + low_ids + direct).select_related('user', 'team')}
        # Once each, however many lines sent somebody.
        ordered = [by_id[i] for i in dict.fromkeys(carried) if i in by_id]
        lower = [by_id[i] for i in dict.fromkeys(low_ids) if i in by_id and i not in set(carried)]
        if stage.placement == 'random':
            random.shuffle(ordered)
        elif stage.placement == 'manual' and manual_order:
            wanted = [int(i) for i in manual_order]
            ordered = [by_id[i] for i in wanted if i in by_id and i in carried] + \
                      [r for r in ordered if r.id not in wanted]
        # 'cross' and 'by_record' are already the order the lines sent.

    if direct:
        from .models import TournamentRegistration as TR
        by_id = {r.id: r for r in TR.objects.filter(id__in=direct)}
        # Seeded straight in means seeded at the top: that is what an invited
        # side or last year's champion is for.
        front = [by_id[i] for i in direct if i in by_id
                 and by_id[i].status == 'confirmed']
        ordered = front + [r for r in ordered if r.id not in set(direct)]
    return ordered, lower


def first_round_preview(stage):
    """Who would meet whom in round one of `stage`, a knockout not drawn yet,
    from what the lines into it would send now (inbox 705: the organiser
    places them by hand, and sees the pairs before sending). Read the same
    way the fed half of `entrants_and_lower` reads it (lines in order, the
    lower side apart, anybody seeded straight in at the front) and seated by
    `bracket.first_round_pairs`, the generators' own seating, so the pairs
    shown are the pairs drawn.

    [[{registration_id, name} or None, ...], ...] in bracket order, None for a
    bye; or None where nothing honest can be shown: not a seeded knockout,
    drawn already (or drawn early, its seats waiting), placed at random, or
    fed by a link whose people are not known yet."""
    from . import feeds, progressions
    from .models import TournamentRegistration
    from .services import bracket
    if stage is None or stage.drawn_at is not None or stage.matches.exists():
        return None
    if stage.format not in bracket.SEEDED_KNOCKOUTS or (stage.placement or 'cross') == 'random':
        return None
    feeding = progressions.incoming(stage)
    if not feeding:
        return None
    if stage.format != 'double_elimination' and any(l.side == 'losers' for l in feeding):
        # `draw_into` folds a lower side into anything but a double
        # elimination; saving refuses such a link, so do not guess at one.
        return None
    carried, names = [], {}
    for line in feeding:
        if line.side == 'losers':
            continue
        if line.fired_at is not None:
            rows = line.sent or []
        elif feeds.is_feed(line) or line.source is None or line.source.drawn_at is None:
            # A feed registers its qualifiers here only as it sends, and a
            # stage not drawn has nobody to send.
            return None
        else:
            rows = progressions.sending(line)
        for row in rows:
            if row.get('registration_id'):
                rid = int(row['registration_id'])
                carried.append(rid)
                names.setdefault(rid, row.get('name') or '')
    direct = [int(i) for i in (stage.direct_entrants or [])]
    regs = {r.id: r for r in TournamentRegistration.objects.filter(
        id__in=carried + direct).select_related('user', 'team')}
    ordered = [i for i in carried if i in regs]
    if direct:
        front = [i for i in direct if i in regs and regs[i].status == 'confirmed']
        ordered = front + [i for i in ordered if i not in set(direct)]
    if len(ordered) < 2:
        return None

    def side(rid):
        if rid is None:
            return None
        return {'registration_id': rid, 'name': names.get(rid) or _name(regs[rid])}
    return [[side(a), side(b)] for a, b in bracket.first_round_pairs(ordered)]


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

def _too_few(fmt, have):
    return StageEngineError(
        'NOT_ENOUGH_ENTRANTS', need=fmt.min_participants, have=have,
        message='%s needs at least %d entrants and there are %d.'
                % (fmt.label, fmt.min_participants, have))


def early_tokens(stage):
    """(upper, lower) tokens for a stage drawn before its links send: one per
    place each link will send, in the order `progressions.rows_for` sends
    them (place by place, group by group), so a seat waits for exactly the
    place the cross puts there."""
    from . import progressions
    upper, lower = [], []
    for line in progressions.incoming(stage):
        groups = line.source_groups or 0
        wanted = ([line.group] if line.group is not None
                  else list(range(1, groups + 1)) if groups > 1 else [None])
        out = lower if line.side == 'losers' else upper
        for place in range(line.place_from, line.place_to + 1):
            for group in wanted:
                out.append({'line': line, 'group': group, 'place': place})
    return upper, lower


EARLY_FORMATS = ('single_elimination', 'double_elimination')


def _draw_early(stage, user):
    """Draw a knockout before the stages that feed it finish (P1d, design
    section 4): every seat waits for its place and fills when its link sends."""
    from .models import BracketGeneration, TournamentRegistration
    from .services import bracket
    fmt = formats.get(stage.format)
    if fmt is None or fmt.key not in EARLY_FORMATS:
        raise StageEngineError('STAGE_EARLY_NOT_FOR_FORMAT', 'format')
    if (stage.placement or 'cross') != 'cross':
        raise StageEngineError('STAGE_EARLY_NEEDS_CROSS', 'placement')
    from . import progressions
    if any(line.source_id and line.group is None and line.source_groups is None
           for line in progressions.incoming(stage)):
        raise StageEngineError('PREVIOUS_STAGE_NOT_FINISHED')
    upper, lower = early_tokens(stage)
    direct = [int(i) for i in (stage.direct_entrants or [])]
    by_id = {r.id: r for r in TournamentRegistration.objects.filter(id__in=direct, status='confirmed')}
    upper = [by_id[i] for i in direct if i in by_id] + upper
    if len(upper) + len(lower) < fmt.min_participants:
        raise _too_few(fmt, len(upper) + len(lower))
    settings = stage.settings or stage_settings.clean(fmt.key, {})
    try:
        summary = bracket.draw_into(stage.tournament, stage, fmt.key, upper, settings,
                                    groups=0, lower=lower, early=True)
    except bracket.BracketError as exc:
        raise StageEngineError(exc.code.upper(), message=exc.message, **exc.counts)
    stage.entrants = [i for i in direct if i in by_id]
    stage.drawn_at = timezone.now()
    stage.settings = settings
    stage.save(update_fields=['entrants', 'drawn_at', 'settings'])
    BracketGeneration.objects.create(
        tournament=stage.tournament, generated_by=user, seed_strategy='registration',
        seed_payload={'registration_ids': stage.entrants, 'stage_id': stage.id, 'early': True},
        match_count=summary['matches_created'], rounds_count=summary['rounds_count'],
        notes='stage=%s format=%s early' % (stage.order, fmt.key))
    summary.update({'stage_id': stage.id, 'format': fmt.key, 'early': True})
    return summary


def draw(stage, user, seed_strategy='registration', manual_order=None, early=False):
    """Draw one stage. Runs inside transaction.atomic().

    `early` draws a knockout before the stages that feed it have sent their
    people, with every seat waiting for its place (P1d)."""
    # Every draw holds the tournament, so nobody is added or taken out under it
    # (partner_entries.closed is read under the same lock).
    from .models import Tournament
    Tournament.objects.select_for_update().only('pk').get(pk=stage.tournament_id)
    if stage.format == 'undecided':
        # Chosen later (P4c): the vote, the bands or the organiser settle it first.
        raise StageEngineError('STAGE_FORMAT_UNDECIDED', 'format')
    if early and stage.drawn_at is None and not stage.matches.exists():
        from . import progressions
        if any(line.fired_at is None for line in progressions.incoming(stage)):
            return _draw_early(stage, user)
    from .models import BracketGeneration
    from .services import bracket

    from . import br_engine

    if pair_due(stage):
        # A Swiss whose last round was deleted: the same press pairs it again.
        made = next_swiss_round(stage, skip_withdrawn=True)
        return dict(made, stage_id=stage.id, format=stage.format, paired_next=True,
                    rounds_count=1)
    if stage.drawn_at is not None or stage.matches.exists() or stage.br_lobbies.exists():
        raise StageEngineError('STAGE_ALREADY_DRAWN')
    fmt = formats.get(stage.format)
    if fmt is None:
        raise StageEngineError('UNKNOWN_FORMAT', 'format')
    key = fmt.key
    if key not in bracket.DRAWABLE and key != 'battle_royale':
        raise StageEngineError('FORMAT_HAS_NO_BRACKET', 'format')

    ordered, lower = entrants_and_lower(stage, seed_strategy, manual_order)
    everybody = ordered + lower
    if len(everybody) < fmt.min_participants:
        raise _too_few(fmt, len(everybody))
    if fmt.max_participants and len(everybody) > fmt.max_participants:
        raise StageEngineError(
            'TOO_MANY_ENTRANTS', need=fmt.max_participants, have=len(everybody),
            message='%s takes at most %d entrants and there are %d.'
                    % (fmt.label, fmt.max_participants, len(everybody)))

    from . import progressions
    settings = stage.settings or stage_settings.clean(key, {})
    if key == 'battle_royale':
        # The head start the stages before gave each squad, if they gave one.
        carried = {int(row['registration_id']): row.get('carry') or 0
                   for line in progressions.incoming(stage) for row in (line.sent or [])
                   if isinstance(row, dict) and row.get('registration_id')}
        stage.settings = settings
        try:
            summary = br_engine.draw(stage, ordered, carried)
        except br_engine.BRError as exc:
            raise StageEngineError(exc.code)
    else:
        try:
            summary = bracket.draw_into(stage.tournament, stage, key, ordered, settings,
                                        groups=stage.groups, lower=lower)
        except bracket.BracketError as exc:
            raise StageEngineError(exc.code.upper(), message=exc.message, **exc.counts)

    stage.entrants = [r.id for r in everybody]
    stage.drawn_at = timezone.now()
    stage.status = 'running'
    stage.settings = settings
    fields = ['entrants', 'drawn_at', 'status', 'settings']
    if key == 'bracket_groups' and (stage.groups or 0) < 2 and summary.get('groups', 0) > 1:
        # Groups worked out from the group size: kept, so the lines out of
        # the stage read them as any group stage's (P3 W1).
        stage.groups = summary['groups']
        fields.append('groups')
    stage.save(update_fields=fields)
    from . import happenings
    happenings.started(stage)

    for match in stage.matches.filter(participant_1__isnull=False,
                                      participant_2__isnull=False,
                                      status='scheduled'):
        arm_check_in(match)

    tournament = stage.tournament
    if tournament.status != 'live':
        tournament.status = 'live'
        tournament.save(update_fields=['status'])

    BracketGeneration.objects.create(
        tournament=tournament, generated_by=user,
        seed_strategy=seed_strategy if seed_strategy in ('random', 'ranked', 'rating', 'manual_order', 'registration') else 'random',
        seed_payload={'registration_ids': stage.entrants, 'stage_id': stage.id},
        match_count=summary['matches_created'], rounds_count=summary['rounds_count'],
        notes='stage=%s format=%s' % (stage.order, key),
    )
    summary.update({'stage_id': stage.id, 'format': key, 'entrants': len(ordered)})
    return summary


# ---------------------------------------------------------------------------
# Standings, per format
# ---------------------------------------------------------------------------

def _name(reg):
    from .match_shape import names
    return names(reg)[0] or ''


def _blank(reg, group=None):
    from .match_shape import names
    return {
        'registration_id': reg.id, 'name': _name(reg), 'handle': names(reg)[1],
        'group': group,
        'seed': reg.seed, 'played': 0, 'wins': 0, 'draws': 0, 'losses': 0,
        'goals_for': 0, 'goals_against': 0, 'goal_difference': 0, 'points': 0,
        'buchholz': 0, 'rank': None, 'status': 'playing', 'decided_by': None,
    }


def _points(stage):
    rules = ranking.stage_rules(stage)
    return (rules['points_win'], rules['points_draw'], rules['points_loss'])


def _tally(rows, match, pts):
    a, b = rows.get(match.participant_1_id), rows.get(match.participant_2_id)
    if a is None or b is None:
        return
    win, draw_pts, loss = pts
    for row, gf, ga in ((a, match.score_p1, match.score_p2), (b, match.score_p2, match.score_p1)):
        row['played'] += 1
        row['goals_for'] += gf
        row['goals_against'] += ga
    if match.winner_id is None:
        a['draws'] += 1
        b['draws'] += 1
        a['points'] += draw_pts
        b['points'] += draw_pts
    else:
        w, l = (a, b) if match.winner_id == match.participant_1_id else (b, a)
        w['wins'] += 1
        l['losses'] += 1
        w['points'] += win
        l['points'] += loss


def _played(stage):
    return [m for m in stage.matches.select_related('participant_1', 'participant_2')
            if m.status in ('completed', 'walkover_p1', 'walkover_p2')
            and m.participant_1_id and m.participant_2_id]


def _head_to_head_points(tied_ids, matches, pts):
    mini = {i: 0 for i in tied_ids}
    for m in matches:
        if m.participant_1_id in mini and m.participant_2_id in mini:
            if m.winner_id is None:
                mini[m.participant_1_id] += pts[1]
                mini[m.participant_2_id] += pts[1]
            else:
                mini[m.winner_id] += pts[0]
    return mini


def _rank_table(rows, matches, pts, tiebreakers=None):
    """Points, then the organiser's tie-breakers in their order (by default
    the result between the tied sides, goal difference, goals scored, wins,
    seed). Each row says which one separated it."""
    for row in rows:
        row['goal_difference'] = row['goals_for'] - row['goals_against']
    return ranking.order(rows, tiebreakers or ranking.TABLE_DEFAULT,
                         h2h=lambda ids: _head_to_head_points(ids, matches, pts))


def _table_standings(stage):
    from .models import TournamentRegistration

    rules = ranking.stage_rules(stage)
    pts = (rules['points_win'], rules['points_draw'], rules['points_loss'])
    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=stage.entrants or []).select_related('user', 'team', 'squad')}
    groups = {}
    for m in stage.matches.all():
        g = m.group_number or 0
        for pid in (m.participant_1_id, m.participant_2_id):
            if pid in regs:
                groups.setdefault(g, {}).setdefault(pid, _blank(regs[pid], m.group_number))
    played = _played(stage)
    carried = _carried_points(stage)
    out = []
    for g in sorted(groups):
        rows = groups[g]
        group_matches = [m for m in played if (m.group_number or 0) == g]
        for m in group_matches:
            _tally(rows, m, pts)
        # A split league starts each half with the points of the table before
        # (P1b, a line that carries points).
        for pid, row in rows.items():
            row['points'] += carried.get(pid, 0)
        _opponent_numbers(rows, group_matches, rules)
        ranked = _rank_table(list(rows.values()), group_matches, pts, rules['tiebreakers'])
        if not stage.matches.exclude(status__in=TERMINAL).exists():
            ranked = _nothing_played_last(
                ranked, {pid for m in group_matches
                         for pid in (m.participant_1_id, m.participant_2_id)})
        out.extend(ranked)
    return out


def _nothing_played_last(ranked, took_part):
    """A finished table: whoever played nothing is below whoever played, and
    a table with nothing played gives no places at all."""
    played = [r for r in ranked if r['registration_id'] in took_part]
    idle = [r for r in ranked if r['registration_id'] not in took_part]
    if not idle:
        return ranked
    for i, row in enumerate(played + idle, start=1):
        if not played:
            row['rank'], row['absent'] = None, True
        elif row in idle or row['rank'] > len(played):
            row['rank'] = i
    return played + idle


def _carried_points(stage):
    """{registration id: points} brought in by lines that carry points."""
    from . import progressions
    out = {}
    for line in progressions.incoming(stage):
        if line.carry_points:
            for row in (line.sent or []):
                out[int(row['registration_id'])] = out.get(int(row['registration_id']), 0) \
                    + (row.get('carry') or 0)
    return out


def _opponent_numbers(rows, matches, rules, byes=()):
    """The tie-break numbers read off who played whom (P3 W1, design section
    9; research catalogue 4.3 and 4.5), written on each row:

    - buchholz: the opponents' wins, points, or wins minus losses (Valve's
      Difficulty Score), as the stage's rules say; buchholz_cut1 without the
      weakest opponent, buchholz_median1 without the weakest and the strongest;
    - sonneborn_berger: the points of the opponents beaten, plus half those of
      the opponents drawn with;
    - progressive: the running points after every round, added up;
    - koya: the points taken from opponents on at least half the points they
      could have had;
    - opponents_win_pct: each opponent's wins over matches played, never
      below the floor (25 by default, the card game rule), byes not counted,
      averaged, as a percentage; opp_opp_win_pct: the opponents' own figure,
      averaged.

    `rows` maps registration id to row (points and record already counted);
    `matches` are the played matches between them; `byes` the bye matches.
    """
    win, draw_pts, _loss = rules['points_win'], rules['points_draw'], rules['points_loss']
    meetings = {rid: [] for rid in rows}
    played = {rid: 0 for rid in rows}
    won = {rid: 0 for rid in rows}
    by_round = {}
    for m in matches:
        a, b = m.participant_1_id, m.participant_2_id
        if a not in rows or b not in rows:
            continue
        for me, them in ((a, b), (b, a)):
            result = 0.5 if m.winner_id is None else (1 if m.winner_id == me else 0)
            meetings[me].append((them, result))
            played[me] += 1
            won[me] += 1 if result == 1 else 0
            gained = draw_pts if result == 0.5 else (win if result == 1 else rules['points_loss'])
            by_round.setdefault(m.round_number, {}).setdefault(me, 0)
            by_round[m.round_number][me] += gained
    for m in byes:
        by_round.setdefault(m.round_number, {}).setdefault(m.winner_id, 0)
        by_round[m.round_number][m.winner_id] += rules.get('points_bye', win)

    form = rules.get('buchholz') or 'wins'
    strength = {rid: (r['points'] if form == 'points'
                      else r['wins'] - r['losses'] if form == 'wins_minus_losses'
                      else r['wins']) for rid, r in rows.items()}
    floor = (rules.get('owp_floor') if rules.get('owp_floor') is not None else 25) / 100.0
    pct = {rid: max(floor, min(1.0, won[rid] / played[rid])) if played[rid] else floor
           for rid in rows}
    owp = {}
    for rid, row in rows.items():
        values = sorted(strength[o] for o, _r in meetings[rid])
        row['buchholz'] = sum(values)
        row['buchholz_cut1'] = sum(values[1:])
        row['buchholz_median1'] = sum(values[1:-1])
        sb = sum(rows[o]['points'] * r for o, r in meetings[rid])
        row['sonneborn_berger'] = int(sb) if sb == int(sb) else sb
        row['koya'] = sum((win if r == 1 else draw_pts if r == 0.5 else rules['points_loss'])
                          for o, r in meetings[rid]
                          if rows[o]['points'] * 2 >= played[o] * win)
        running = total = 0
        for rnd in sorted(by_round):
            running += by_round[rnd].get(rid, 0)
            total += running
        row['progressive'] = total
        opps = [o for o, _r in meetings[rid]]
        owp[rid] = sum(pct[o] for o in opps) / len(opps) if opps else 0
        row['opponents_win_pct'] = round(owp[rid] * 100, 2)
    for rid, row in rows.items():
        opps = [o for o, _r in meetings[rid]]
        row['opp_opp_win_pct'] = round(sum(owp[o] for o in opps) / len(opps) * 100, 2) if opps else 0


def _swiss_standings(stage):
    from .models import TournamentRegistration

    settings = stage.settings or {}
    rules = ranking.stage_rules(stage)
    pts = (rules['points_win'], rules['points_draw'], rules['points_loss'])
    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=stage.entrants or []).select_related('user', 'team', 'squad')}
    rows = {i: _blank(r) for i, r in regs.items()}
    opponents = {i: [] for i in regs}
    played = []
    for m in stage.matches.all():
        if m.status == 'bye' and m.winner_id in rows:
            rows[m.winner_id]['wins'] += 1
            rows[m.winner_id]['points'] += rules['points_bye']
            continue
        if m.status not in ('completed', 'walkover_p1', 'walkover_p2'):
            continue
        a, b = m.participant_1_id, m.participant_2_id
        if a in opponents and b in opponents:
            opponents[a].append(b)
            opponents[b].append(a)
        _tally(rows, m, pts)
        played.append(m)
    byes = [m for m in stage.matches.all() if m.status == 'bye' and m.winner_id in rows]
    # McMahon: each entrant's starting score counts as wins already had.
    from .services.bracket import mcmahon_starts
    starts = mcmahon_starts(stage.entrants or [], settings.get('mcmahon_bands'))
    for rid, row in rows.items():
        row['mcmahon_start'] = starts.get(rid, 0)
        row['points'] += starts.get(rid, 0) * rules['points_win']
    _opponent_numbers(rows, played, rules, byes)
    for i, row in rows.items():
        row['goal_difference'] = row['goals_for'] - row['goals_against']
        target, limit = settings.get('win_target') or 0, settings.get('loss_limit') or 0
        if target and row['wins'] >= target:
            row['status'] = 'qualified'
        elif limit and row['losses'] >= limit:
            row['status'] = 'eliminated'
    return ranking.order(list(rows.values()), rules['tiebreakers'] or ranking.SWISS_DEFAULT,
                         h2h=lambda ids: _head_to_head_points(ids, played, pts))


#: Ended with somebody beaten, on the pitch or by a walkover.
BEATEN = ('completed', 'walkover_p1', 'walkover_p2')


def _loser(m):
    if m.winner_id is None:
        return None
    return m.participant_2_id if m.winner_id == m.participant_1_id else m.participant_1_id


def threshold_exits(matches):
    """(upper, lower): the matches of a threshold knockout whose winners go
    through, the ones nothing is drawn after (P3 W1). Their winners are the
    stage's qualifiers, the upper bracket's ahead of the lower bracket's.

    Only a side's last round: a reseeded knockout has no winner pointers
    after any round, and its earlier winners have not gone through."""
    matches = list(matches)
    last = {}
    for m in matches:
        last[m.bracket_side] = max(last.get(m.bracket_side, 0), m.round_number)
    exits = [m for m in matches if not m.winner_to_match_id and not m.is_final
             and m.bracket_side in ('winners', 'losers') and m.round_number == last[m.bracket_side]]
    return ([m for m in exits if m.bracket_side == 'winners'],
            [m for m in exits if m.bracket_side == 'losers'])


def _threshold_places(matches):
    """Places of a knockout that stops at a threshold: the upper bracket's
    qualifiers share first, the lower bracket's share the place after them,
    and everybody knocked out shares a place by the round they went out in,
    later rounds first, as in a knockout played to the end."""
    upper, lower = threshold_exits(matches)
    place = {}
    for exits, at in ((upper, 1), (lower, len(upper) + 1)):
        for m in exits:
            if m.status in TERMINAL and m.winner_id:
                place[m.winner_id] = at
    nxt = len(upper) + len(lower) + 1
    rounds = {}
    for m in matches:
        if m.status not in BEATEN:
            continue
        if m.bracket_side == 'winners' and m.loser_to_match_id:
            continue
        rounds.setdefault((m.round_number, m.bracket_side), []).append(m)
    for key in sorted(rounds, key=lambda k: (-k[0], k[1])):
        out = [lost for lost in (_loser(m) for m in rounds[key]) if lost and lost not in place]
        for lost in out:
            place[lost] = nxt
        nxt += len(out)
    return place


def knockout_places(matches, threshold=0):
    """Finishing places from a knockout's matches: {registration id: place}.

    The final decides first and second, a third-place match third and fourth,
    and everybody else by the round they went out in, later rounds first.
    Losers of the same round SHARE their place (P0, 16 October 2026: "these
    are fine."): both semi-final losers are third, all four quarter-final
    losers fifth. They were given different places by match number, and prizes
    were paid by those places. A bracket whose matches state places (every
    place, stepladder, page playoff) keeps them. In double elimination a loss
    on the winners side is not an elimination. A stage that stops at a
    threshold (P3 W1) has no final: `_threshold_places`.
    """
    from .services.bracket import places_from_matches

    matches = list(matches)
    if threshold:
        return _threshold_places(matches)
    stated = places_from_matches(matches)
    if stated is not None:
        return stated
    place = {}
    final = next((m for m in matches if m.is_final), None)
    if final is None and matches:
        final = max(matches, key=lambda m: (m.round_number, m.match_number))
    if final is not None and final.status in TERMINAL and final.winner_id:
        place[final.winner_id] = 1
        runner = _loser(final)
        if runner is None and final.bracket_side == 'grand_final':
            first = next((m for m in matches if m.bracket_side == 'grand_final'
                          and not m.is_final), None)
            runner = _loser(first) if first else None
        if runner:
            place[runner] = 2
    third = next((m for m in matches if final is not None and m is not final and not m.is_final
                  and m.round_number == final.round_number
                  and m.bracket_side == final.bracket_side), None)
    nxt = 3
    if third is not None:
        # Third and fourth are this match's, played or not: nobody moves up
        # into a place it did not give.
        if third.status in TERMINAL and third.winner_id:
            place.setdefault(third.winner_id, 3)
        if third.status in BEATEN and _loser(third):
            place.setdefault(_loser(third), 4)
        nxt = 5
    emptied = results.reaches_from_neither(matches)
    rounds = {}
    for m in matches:
        if m is third or m is final:
            continue
        if m.status not in BEATEN and m.id not in emptied:
            continue
        if m.bracket_side == 'winners' and m.loser_to_match_id:
            continue
        rounds.setdefault((m.round_number, m.bracket_side), []).append(m)
    for key in sorted(rounds, key=lambda k: (-k[0], k[1])):
        out = [lost for lost in (_loser(m) for m in rounds[key]) if lost and lost not in place]
        for lost in out:
            place[lost] = nxt
        # A match "neither" emptied knocked nobody out who can be named; its
        # place stays empty.
        nxt += len(out) + sum(1 for m in rounds[key] if m.status == 'bye' and m.id in emptied)
    return place


def _stand_ins(matches):
    """A side for every seat a play-out filled (negative ids, never stored), so
    somebody not known yet still holds a finishing place."""
    from .models import TournamentRegistration

    return {rid: TournamentRegistration(id=rid) for m in matches
            for rid in (m.participant_1_id, m.participant_2_id) if rid and rid < 0}


def _knockout_standings(stage, matches=None):
    """Finishing places, as `knockout_places` decides them, with the record."""
    from .models import TournamentRegistration

    matches = list(stage.matches.all()) if matches is None else matches
    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=stage.entrants or []).select_related('user', 'team', 'squad')}
    regs.update(_stand_ins(matches))
    threshold = stage_settings.threshold_of(stage.settings)
    place = knockout_places(matches, threshold)
    qualified = set()
    if threshold:
        upper, lower = threshold_exits(matches)
        qualified = {m.winner_id for m in upper + lower if m.status in TERMINAL and m.winner_id}
    rows = []
    for rid, reg in regs.items():
        row = _blank(reg)
        row['rank'] = place.get(rid)
        row['status'] = ('qualified' if rid in qualified
                         else 'placed' if rid in place else 'playing')
        rows.append(row)
    _mark_absent(rows, matches)
    by_id = {r['registration_id']: r for r in rows}
    for m in matches:
        if m.status == 'completed' and m.participant_1_id in regs and m.participant_2_id in regs:
            _tally(by_id, m, (1, 0, 0))
    rows.sort(key=lambda r: (r['rank'] is None, r['rank'] or 0, r['seed'] or 10 ** 6))
    return rows


def _mark_absent(rows, matches):
    """The sides of a "neither" finish with no place and are sent nowhere."""
    absent = results.never_came(matches)
    for row in rows:
        if row['registration_id'] in absent:
            row.update(rank=None, status='eliminated', absent=True)


def custom_places(matches):
    """Places of a custom bracket (P3 W2): what its matches state first (the
    final's winner first and loser second when it states nothing), then
    everybody knocked out where nothing was stated, sharing a place by the
    round they went out in, later rounds first, after the last stated place."""
    place = {}
    # How many sides each stated place holds: two bronze matches in one round
    # put two sides on third and two on fifth, so the first place left after
    # them is seventh, not sixth (walk, 17 October 2026). A replay restates
    # its own match's places in a later round, which holds no second side, so
    # sides are counted round by round and the most any round puts there is
    # what the place holds.
    sides = {}
    # The final first, then later rounds before earlier ones: a replayed
    # final (a reset) states places that the first one's statement must not
    # take first.
    for m in sorted(matches, key=lambda x: (not x.is_final, -x.round_number)):
        win_at = m.winner_place or (1 if m.is_final else None)
        lose_at = m.loser_place or (2 if m.is_final else None)
        for p in (win_at, lose_at):
            if p:
                sides[(p, m.round_number)] = sides.get((p, m.round_number), 0) + 1
        if m.status in TERMINAL and m.winner_id and win_at:
            place.setdefault(m.winner_id, win_at)
        if m.status in BEATEN and lose_at and _loser(m):
            place.setdefault(_loser(m), lose_at)
    emptied = results.reaches_from_neither(matches)
    rounds = {}
    for m in matches:
        if m.loser_to_match_id or m.loser_place or m.is_final:
            continue
        if m.status not in BEATEN and m.id not in emptied:
            continue
        rounds.setdefault(m.round_number, []).append(m)
    nxt = max([0] + [p + held - 1 for (p, _rnd), held in sides.items()]) + 1
    for rnd in sorted(rounds, reverse=True):
        out = [lost for lost in (_loser(m) for m in rounds[rnd]) if lost and lost not in place]
        for lost in out:
            place[lost] = nxt
        nxt += len(out) + sum(1 for m in rounds[rnd] if m.status == 'bye' and m.id in emptied)
    return place


def _custom_standings(stage, matches=None):
    from .models import TournamentRegistration

    matches = list(stage.matches.all()) if matches is None else matches
    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=stage.entrants or []).select_related('user', 'team', 'squad')}
    regs.update(_stand_ins(matches))
    place = custom_places(matches)
    rows = []
    for rid, reg in regs.items():
        row = _blank(reg)
        row['rank'] = place.get(rid)
        row['status'] = 'placed' if rid in place else 'playing'
        rows.append(row)
    _mark_absent(rows, matches)
    by_id = {r['registration_id']: r for r in rows}
    for m in matches:
        if m.status == 'completed' and m.participant_1_id in regs and m.participant_2_id in regs:
            _tally(by_id, m, (1, 0, 0))
    rows.sort(key=lambda r: (r['rank'] is None, r['rank'] or 0, r['seed'] or 10 ** 6))
    return rows


def seeds_of(tournament, stage):
    """Registration ids best seed first, as the draw froze them."""
    if stage is not None:
        return [int(i) for i in (stage.entrants or [])]
    regs = tournament.registrations.filter(status='confirmed').order_by('seed', 'id')
    return [r.id for r in regs]


def streak_rows(tournament, stage, matches, settings):
    """Winner stays on: placed by wins, then the longest streak, then seed."""
    from .models import TournamentRegistration
    from .services import bracket

    seeds = seeds_of(tournament, stage)
    state = bracket.streak_state(matches, seeds, settings)
    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=seeds)
            .select_related('user', 'team', 'squad')}
    rows = []
    for rid in seeds:
        if rid not in regs:
            continue
        row = _blank(regs[rid])
        row['wins'] = state['wins'].get(rid, 0)
        row['losses'] = state['losses'].get(rid, 0)
        row['played'] = state['played'].get(rid, 0)
        row['points'] = row['wins']
        row['longest_streak'] = state['best_streak'].get(rid, 0)
        row['holder'] = rid == state['holder'] and not state['finished']
        cur = state['current']
        row['challenger'] = bool(cur is not None and rid != state['holder']
                                 and rid in (cur.participant_1_id, cur.participant_2_id))
        row['queue_position'] = (state['queue'].index(rid) + 1
                                 if rid in state['queue'] and not state['finished'] else None)
        row['status'] = ('holder' if row['holder'] else 'challenger' if row['challenger']
                         else 'queued' if row['queue_position']
                         else 'placed' if state['finished'] else 'out'
                         if row['losses'] and not state['target'] else 'playing')
        rows.append(row)
    # Points here are wins (set above), then the longest streak, then seed.
    rows = ranking.order(rows, ['longest_streak', 'seed'],
                         value=lambda r, k: r['longest_streak'] if k == 'longest_streak' else None)
    for row in rows:
        if row['decided_by'] == 'points':
            row['decided_by'] = 'wins'
    return rows, state


def tournament_standings(tournament):
    """Rows for a tournament that runs as ONE format, where a table means
    something: winner stays on (who holds the spot, the queue, wins and
    streaks) and any bracket whose matches state places (stepladder, page
    playoff, every place). None for a plain knockout or a league, whose pages
    read their own tables."""
    from .models import TournamentRegistration
    from .services.bracket import normalize_bracket_type, places_from_matches

    key = normalize_bracket_type(tournament.bracket_type)
    matches = list(tournament.bracket_matches.all())
    if not matches:
        return None
    if key == 'winner_stays_on':
        return streak_rows(tournament, None, matches,
                           stage_settings.for_tournament(tournament))[0]
    stated = places_from_matches(matches)
    if stated is None:
        return None
    regs = TournamentRegistration.objects.filter(
        tournament=tournament, status='confirmed').select_related('user', 'team', 'squad')
    rows = []
    for reg in regs:
        row = _blank(reg)
        row['rank'] = stated.get(reg.id)
        row['status'] = 'placed' if reg.id in stated else 'playing'
        rows.append(row)
    _mark_absent(rows, matches)
    rows.sort(key=lambda r: (r['rank'] is None, r['rank'] or 0, r['seed'] or 10 ** 6))
    return rows


def _streak_standings(stage):
    rows, _state = streak_rows(stage.tournament, stage, list(stage.matches.all()),
                               stage.settings or stage_settings.clean(stage.format, {}))
    return rows


def _gsl_standings(stage):
    from .models import TournamentRegistration

    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=stage.entrants or []).select_related('user', 'team', 'squad')}
    out = []
    for g in sorted({m.group_number for m in stage.matches.all() if m.group_number}):
        ms = {(m.round_number, m.match_number): m for m in stage.matches.filter(group_number=g)}
        members = {pid for m in ms.values() for pid in (m.participant_1_id, m.participant_2_id) if pid}
        place = {}
        wm, em, dec = ms.get((2, 1)), ms.get((2, 2)), ms.get((3, 1))
        if wm and wm.winner_id:
            place[wm.winner_id] = 1
        if dec and dec.winner_id:
            place[dec.winner_id] = 2
            if _loser(dec):
                place[_loser(dec)] = 3
        if em and em.status == 'completed' and _loser(em):
            place[_loser(em)] = 4
        rows = []
        for pid in members:
            row = _blank(regs[pid], g) if pid in regs else None
            if row is None:
                continue
            row['rank'] = place.get(pid)
            row['status'] = ('qualified' if place.get(pid) in (1, 2)
                             else 'eliminated' if place.get(pid) in (3, 4) else 'playing')
            rows.append(row)
        rows.sort(key=lambda r: (r['rank'] is None, r['rank'] or 0, r['seed'] or 10 ** 6))
        out.extend(rows)
    return out


def _bracket_groups_standings(stage, matches=None):
    """Each group ranked as the knockout it is (P3 W1): its qualifiers
    first, then everybody out by the round they went out in, sharing places as
    any knockout does. GSL is bracket groups with a threshold of two."""
    from .models import TournamentRegistration

    matches = list(stage.matches.all()) if matches is None else matches
    threshold = 2 if stage.format == 'gsl' else stage_settings.threshold_of(stage.settings)
    regs = {r.id: r for r in TournamentRegistration.objects.filter(id__in=stage.entrants or []).select_related('user', 'team', 'squad')}
    regs.update(_stand_ins(matches))
    out = []
    for g in sorted({m.group_number for m in matches if m.group_number}):
        ms = [m for m in matches if m.group_number == g]
        place = knockout_places(ms, threshold)
        if threshold:
            upper, lower = threshold_exits(ms)
            through = {m.winner_id for m in upper + lower if m.status in TERMINAL and m.winner_id}
        else:
            through = {rid for rid, p in place.items() if p == 1}
        members = {pid for m in ms for pid in (m.participant_1_id, m.participant_2_id) if pid}
        rows = []
        for pid in members:
            if pid not in regs:
                continue
            row = _blank(regs[pid], g)
            row['rank'] = place.get(pid)
            row['status'] = ('qualified' if pid in through
                             else 'eliminated' if pid in place else 'playing')
            rows.append(row)
        by_id = {r['registration_id']: r for r in rows}
        _mark_absent(rows, ms)
        for m in ms:
            if m.status == 'completed' and m.participant_1_id in by_id and m.participant_2_id in by_id:
                _tally(by_id, m, (1, 0, 0))
        rows.sort(key=lambda r: (r['rank'] is None, r['rank'] or 0, r['seed'] or 10 ** 6))
        out.extend(rows)
    return out


def placed_by_matches(stage):
    """Whether this stage's places are read off its matches by elimination, so
    `standings(stage, matches)` can be asked about matches not yet played. A
    table, a Swiss, a ladder or a GSL drawn by hand is not."""
    fmt = formats.get(stage.format)
    if not fmt or fmt.advancement != 'knockout':
        return False
    return fmt.key != 'gsl' or stage.matches.filter(bracket_side='losers').exists()


def standings(stage, matches=None):
    """Rows for this stage, whatever its format, ranked. `matches` stands in
    for the stage's own where `placed_by_matches` says so."""
    fmt = formats.get(stage.format)
    key = fmt.key if fmt else stage.format
    if stage.drawn_at is None:
        return []
    if key == 'battle_royale':
        from . import br_engine
        return br_engine.standings(stage)
    if key == 'winner_stays_on':
        return _streak_standings(stage)
    if key == 'challenge_ladder':
        from . import ladder
        return ladder.standings(stage)
    if key == 'swiss':
        return _swiss_standings(stage)
    if key == 'gsl' and not stage.matches.filter(bracket_side='losers').exists():
        return _gsl_standings(stage)            # drawn by hand before P3
    if key in ('gsl', 'bracket_groups'):
        return _bracket_groups_standings(stage, matches)
    if key in ('single_elimination', 'double_elimination', 'stepladder', 'page_playoff'):
        return _knockout_standings(stage, matches)
    if key == 'custom_bracket':
        return _custom_standings(stage, matches)
    return _table_standings(stage)


def stage_finished(stage):
    """Every match in the stage is decided, and a Swiss has run its rounds."""
    if stage.drawn_at is None:
        return False
    if stage.format == 'battle_royale':
        from . import br_engine
        return br_engine.finished(stage)
    if stage.format == 'challenge_ladder':
        from . import ladder
        return ladder.finished(stage)
    if stage.matches.exclude(status__in=TERMINAL).exists():
        return False
    if stage.format == 'swiss':
        return swiss_finished(stage)
    if stage.format == 'winner_stays_on':
        return streak_rows(stage.tournament, stage, list(stage.matches.all()),
                           stage.settings or {})[1]['finished']
    return True


# ---------------------------------------------------------------------------
# Advancing
# ---------------------------------------------------------------------------

def advancing(stage):
    """Who would go through, best first: every line that is not waiting for a
    press, in line order, each row saying which line sends it (P1b).

    Groups go rank by rank across groups (1A, 1B, 1C, 1D, 2A, 2B, ...): seeded
    into a knockout that way, every group winner meets a runner-up from a
    different group, which is the cross. `progressions.rows_for` decides a
    line's rows, the same function that sends them, so the preview and what is
    sent cannot differ.
    """
    from . import progressions
    if stage.drawn_at is None:
        return []
    out, seen = [], set()
    for line in progressions.outgoing(stage):
        if line.fire == 'manual' or line.fired_at is not None:
            continue
        for row in progressions.sending(line):
            if row['registration_id'] in seen:
                continue
            seen.add(row['registration_id'])
            out.append(dict(row, line_id=line.id, side=line.side))
    return out


def advance(stage, user, order=None, orders=None, ignore_disputes=False, draw_next=True,
            modes=('after_preview', 'on_close')):
    """Close `stage`, send its lines, and draw every stage they fill.

    `modes` are the lines this press sends: the organiser's Advance sends the
    lines that wait for a preview and those that go on close; the stage ending
    by itself sends only the second kind. A line that waits for "send" waits.
    `order` reorders or swaps what a single line sends, among the stage's own
    entrants; `orders` does it per line ({line id: [registration ids]}).
    """
    from . import progressions
    tournament = stage.tournament
    if stage.status == 'complete':
        raise StageEngineError('ALREADY_ADVANCED')
    out = progressions.outgoing(stage)
    if not out:
        raise StageEngineError('LAST_STAGE')
    if not stage_finished(stage):
        raise StageEngineError('STAGE_NOT_FINISHED', open=open_count(stage))
    open_disputes = results.gating_disputes(tournament.disputes.filter(match__stage=stage)).count()
    if open_disputes and not ignore_disputes:
        raise StageEngineError('DISPUTES_OPEN', count=open_disputes)

    due = [line for line in out if line.fire in modes and line.fired_at is None]
    for line in due:
        progressions.fire(line, user, order if (order and len(due) == 1)
                          else (orders or {}).get(str(line.id)))
    if due and not any(line.sent for line in due):
        raise StageEngineError('NOBODY_ADVANCES')
    return after_fire(stage, user, due, draw_next=draw_next)


def after_fire(stage, user, fired, draw_next=True):
    """What follows lines being sent: the stage's own record of who went
    through, the stage closed once nothing but a press is left, and every
    stage those lines fill drawn once all of its lines have arrived."""
    from . import progressions
    stage.advanced = progressions.sent_union(stage)
    fields = ['advanced']
    out = progressions.outgoing(stage)
    if stage.status != 'complete' and all(line.fired_at or line.fire == 'manual' for line in out):
        stage.status = 'complete'
        stage.completed_at = timezone.now()
        fields += ['status', 'completed_at']
    stage.save(update_fields=fields)
    if 'status' in fields:
        from . import happenings
        happenings.closed(stage)
    result = fill_targets(user, fired, draw_next, reach=fired or out)
    result['advanced'] = stage.advanced
    return result


def fill_targets(user, fired, draw_next=True, reach=None):
    """Every stage `fired` lines fill, drawn once all of its lines have
    arrived (or its early seats filled). The half of after_fire that is about
    the targets; a circuit ranking's line (P5c) has no source stage to close.
    `reach` names the targets when it is not the lines that sent: a stage
    closing with a line that waits for a press names its target and fills
    none of its seats."""
    from . import progressions
    draws, waiting, targets = {}, [], []
    for line in (fired if reach is None else reach):
        if line.target_id not in [t.id for t in targets]:
            targets.append(line.target)
    for target in targets:
        target.refresh_from_db()
        if target.drawn_at is not None and target.matches.filter(slots__kind='place').exists():
            # Drawn early (P1d): the seats waiting on these lines fill now.
            _fill_early(target, [line for line in fired if line.target_id == target.id])
            if not progressions.ready(target):
                waiting.append(target.id)
            continue
        if not progressions.ready(target):
            waiting.append(target.id)
            continue
        if draw_next and target.drawn_at is None:
            if _sends_nobody(target):
                # Its line is for places this table was too small to have. It
                # is left undrawn, and the tournament does not wait for it.
                continue
            draws[target.id] = draw(target, user)
    first = targets[0] if targets else None
    return {
        'next_stage_id': first.id if first else None,
        'draw': draws.get(first.id) if first else None,
        'draws': draws,
        'waiting': waiting,
        'lines': [{'id': line.id, 'target': line.target_id, 'sent': len(line.sent or [])}
                  for line in fired],
    }


def _fill_early(target, lines):
    """Fill a stage drawn early from the lines that just sent, start it, and
    keep its entrants: everybody seated in it, in seat order."""
    from . import match_slots
    if not lines:
        # Nothing was sent into it: a stage closing with a line that waits
        # for the organiser's press started the knockout with every seat
        # still empty (walk, 17 October 2026).
        return
    for line in lines:
        match_slots.fill(target, line)
    seated = []
    for m in target.matches.order_by('bracket_side', 'round_number', 'match_number'):
        for pid in (m.participant_1_id, m.participant_2_id):
            if pid and pid not in seated:
                seated.append(pid)
    target.entrants = seated
    fields = ['entrants']
    if target.status == 'pending':
        target.status = 'running'
        fields.append('status')
    target.save(update_fields=fields)
    if 'status' in fields:
        from . import happenings
        happenings.started(target)
    tournament = target.tournament
    if tournament.status != 'live':
        tournament.status = 'live'
        tournament.save(update_fields=['status'])


def _close_by_itself(stage):
    """The lines that go "as soon as the stage ends" go now, if the stage has
    ended and no dispute is open. Never raises into a result being recorded:
    a refusal here is logged and the organiser can still press Advance."""
    import logging
    from . import progressions
    try:
        due = [line for line in progressions.outgoing(stage)
               if line.fire == 'on_close' and line.fired_at is None]
        if not due or stage.status == 'complete' or not stage_finished(stage):
            return None
        if results.gating_disputes(stage.tournament.disputes.filter(match__stage=stage)).exists():
            return None
        with transaction.atomic():
            return advance(stage, stage.tournament.tournament_creator, modes=('on_close',))
    except Exception:                                       # noqa: BLE001
        logging.getLogger(__name__).exception('stage %s could not close by itself', stage.pk)
        return None


def open_count(stage):
    """What is still to be played: matches, or battle royale maps."""
    if stage.format == 'battle_royale':
        from . import br_engine
        return br_engine.open_maps(stage)
    return stage.matches.exclude(status__in=TERMINAL).count()


# ---------------------------------------------------------------------------
# When a tournament is over
# ---------------------------------------------------------------------------

def _sends_nobody(stage, seen=()):
    """An undrawn stage nobody can ever reach: everything feeding it is over
    and sends it nobody (a bottom league from place 4 of a table of 3)."""
    from . import progressions
    if stage.drawn_at is not None or stage.direct_entrants or stage.pk in seen:
        return False
    lines = progressions.incoming(stage)
    if not lines:
        return False
    for line in lines:
        source = line.source
        if source is None or source.tournament_id != stage.tournament_id:
            return False
        if _sends_nobody(source, seen + (stage.pk,)):
            continue
        if not stage_over(source):
            return False
        if line.sent if line.fired_at is not None else progressions.sending(line):
            return False
    return True


def endings(tournament):
    """The stages nobody leaves: no line goes from them to another stage of this
    tournament that anybody can reach. The tournament is over when every one of
    them is."""
    from . import progressions
    stages = _stages(tournament)
    unreachable = {s.pk for s in stages if _sends_nobody(s)}
    return [s for s in stages if s.pk not in unreachable and not any(
        line.target.tournament_id == s.tournament_id and line.target_id not in unreachable
        for line in progressions.outgoing(s))]


def stage_over(stage):
    """Drawn and finished. A battle royale has no final match, so it is over
    only once the organiser says so."""
    if stage.drawn_at is None:
        return False
    if stage.status == 'complete':
        return True
    if stage.format == 'battle_royale':
        return False
    return stage_finished(stage)


def _ready_to_complete(tournament, ends):
    from .services.advance import NON_TERMINAL_STATUSES
    return (all(stage_over(s) for s in ends)
            and not tournament.bracket_matches.filter(status__in=NON_TERMINAL_STATUSES).exists())


def _lock(tournament):
    """Lock the tournament's row and read again whether it is over, so two
    people asking at once close it once."""
    from .models import Tournament
    row = Tournament.objects.select_for_update().only(
        'tournament_id', 'status', 'completed_at').get(pk=tournament.pk)
    tournament.status, tournament.completed_at = row.status, row.completed_at


def complete_if_over(tournament, user=None):
    """Write the final places and close the tournament once every ending stage
    is drawn and finished, and not before. True when it did."""
    with transaction.atomic():
        _lock(tournament)
        if tournament.completed_at is not None or tournament.status == 'cancelled':
            return False
        ends = endings(tournament)
        if not ends or not _ready_to_complete(tournament, ends):
            return False
        from . import feeds, happenings
        assign_final_positions(tournament)
        now = timezone.now()
        for stage in ends:
            if stage.status != 'complete':
                stage.status = 'complete'
                stage.completed_at = now
                stage.save(update_fields=['status', 'completed_at'])
                happenings.closed(stage)
        tournament.status = 'completed'
        tournament.completed_at = now
        tournament.save(update_fields=['status', 'completed_at'])
        happenings.won(tournament)
        # A qualifier's last stage closing by itself sends its feeds that go on
        # close (P2): its result was the last thing they waited for.
        for stage in ends:
            feeds.send_on_close(stage, user)
        return True


def finish_last_stage(stage, user):
    """Close an ending stage by the organiser's press (a battle royale, a ladder,
    a stage opened again), and the tournament with it when it was the last one
    still being played.

    A knockout ends by itself when its final is played. A battle royale has no
    final match, and ending it on the last result entered would shut the door
    on correcting that result, so the organiser presses it.
    """
    tournament = stage.tournament
    if stage not in endings(tournament):
        raise StageEngineError('NOT_THE_LAST_STAGE')
    _lock(tournament)
    stage.refresh_from_db(fields=['status', 'completed_at'])
    if tournament.completed_at is not None:
        raise StageEngineError('ALREADY_FINISHED')
    if stage.status == 'complete':
        # Closed already with the tournament still open (a stage that could
        # get nobody was in the way): the press can still finish it.
        if complete_if_over(tournament, user):
            return tournament
        raise StageEngineError('ALREADY_FINISHED')
    if not stage_finished(stage):
        raise StageEngineError('STAGE_NOT_FINISHED', open=open_count(stage))
    stage.status = 'complete'
    stage.completed_at = timezone.now()
    stage.save(update_fields=['status', 'completed_at'])
    from . import feeds, happenings
    happenings.closed(stage)
    if not complete_if_over(tournament, user):
        feeds.send_on_close(stage, user)
    return tournament


def can_finish(stage):
    """Whether the organiser can press finish (or close) on this stage now."""
    if stage.drawn_at is None or stage.status == 'complete':
        return False
    from . import bracket_edit
    if bracket_edit.lifecycle_refusal(stage.tournament):
        return False
    if stage.format == 'challenge_ladder':
        if stage.matches.exclude(status__in=TERMINAL).exists():
            return False
        return next_stage(stage) is None or not stage_finished(stage)
    return stage in endings(stage.tournament) and stage_finished(stage)


def close_stage(stage, user):
    """The organiser's finish. A challenge ladder ends here, whatever its end
    date; one that feeds a later stage then waits to be advanced."""
    if stage.drawn_at is None:
        raise StageEngineError('STAGE_NOT_DRAWN')
    if stage.format == 'challenge_ladder' and stage.status != 'complete':
        if stage.matches.exclude(status__in=TERMINAL).exists():
            raise StageEngineError('STAGE_NOT_FINISHED', open=open_count(stage))
        if stage.ends_at is None or stage.ends_at > timezone.now():
            stage.ends_at = timezone.now()
            stage.save(update_fields=['ends_at'])
        if next_stage(stage) is not None:
            _close_by_itself(stage)
            return stage.tournament
    return finish_last_stage(stage, user)


def sweep_ended_ladders(tournament=None, now=None):
    """End every challenge ladder whose end date has passed with nothing left
    open. Nothing else would: a ladder ends on a date, not on a match."""
    from .models import TournamentStage

    now = now or timezone.now()
    qs = TournamentStage.objects.filter(
        format='challenge_ladder', status='running', ends_at__lte=now,
        tournament__completed_at__isnull=True).exclude(tournament__status='cancelled')
    if tournament is not None:
        qs = qs.filter(tournament=tournament)
    ended = 0
    for stage in qs.select_related('tournament'):
        if not stage_finished(stage):
            continue
        with transaction.atomic():
            _lock(stage.tournament)
            stage.refresh_from_db(fields=['status', 'completed_at'])
            if stage.status != 'running':
                continue
            _close_by_itself(stage)
            if complete_if_over(stage.tournament):
                ended += 1
    return ended


# ---------------------------------------------------------------------------
# Swiss rounds
# ---------------------------------------------------------------------------

def _swiss_active(stage, rows):
    settings = stage.settings or {}
    target, limit = settings.get('win_target') or 0, settings.get('loss_limit') or 0
    return [r for r in rows if not ((target and r['wins'] >= target)
                                    or (limit and r['losses'] >= limit))]


def swiss_finished(stage):
    from .services import bracket

    if stage.matches.exclude(status__in=TERMINAL).exists():
        return False
    last_round = max((m.round_number for m in stage.matches.all()), default=0)
    total = bracket.swiss_rounds_for(len(stage.entrants or []), stage.settings)
    if last_round >= total:
        return True
    return len(_swiss_active(stage, _swiss_standings(stage))) < 2


def pair_due(stage):
    """A running Swiss with every match decided, rounds still to play and no
    next round: it was deleted and waits to be paired."""
    return (stage.format == 'swiss' and stage.drawn_at is not None
            and stage.status != 'complete' and stage.matches.exists()
            and not stage.matches.exclude(status__in=TERMINAL).exists()
            and not swiss_finished(stage))


def next_swiss_round(stage, skip_withdrawn=False):
    """Pair and create the next round, when the current one is complete.

    `skip_withdrawn` leaves out entrants who withdrew (a round paired again
    after somebody dropped out, P4b)."""
    from .models import TournamentRegistration
    from .services import bracket
    from .bracket_edit import GONE

    if swiss_finished(stage):
        return None
    if stage.matches.exclude(status__in=TERMINAL).exists():
        return None
    rows = _swiss_standings(stage)
    active = _swiss_active(stage, rows)
    # A qualifier who turned the place down is never paired again.
    pool = TournamentRegistration.objects.filter(
        id__in=[r['registration_id'] for r in active]).exclude(status='declined')
    if skip_withdrawn:
        pool = pool.exclude(status__in=GONE)
    regs = {r.id: r for r in pool}
    players = [regs[r['registration_id']] for r in active if r['registration_id'] in regs]
    # McMahon pairs on starting score plus wins; an ordinary Swiss on the record.
    record = ({r['registration_id']: (r['wins'] + r['mcmahon_start'], 0) for r in rows}
              if (stage.settings or {}).get('mcmahon_bands') else
              {r['registration_id']: (r['wins'], r['losses']) for r in rows})
    played = set()
    had_bye = set()
    for m in stage.matches.all():
        if m.status == 'bye' and m.winner_id:
            had_bye.add(m.winner_id)
        elif m.participant_1_id and m.participant_2_id:
            played.add(frozenset((m.participant_1_id, m.participant_2_id)))
    pairs, bye = bracket.pair_swiss(players, record, played, had_bye,
                                    method=(stage.settings or {}).get('pairing') or 'monrad')
    round_number = max((m.round_number for m in stage.matches.all()), default=0) + 1
    total = bracket.swiss_rounds_for(len(stage.entrants or []), stage.settings)
    from .services import advance as adv
    with adv.suspend_advance():
        created = bracket._swiss_round(stage.tournament, stage, stage.settings, round_number,
                                       pairs, bye, total, record=record)
    # Each new round's seats say who was paired into them, with their seed.
    from . import match_slots
    match_slots.complete(stage.matches.filter(round_number=round_number),
                       {rid: i for i, rid in enumerate(stage.entrants or [], start=1)})
    for m in stage.matches.filter(round_number=round_number, status='scheduled'):
        arm_check_in(m)
    return {'round_number': round_number, 'matches_created': created}


def _adopt_unstaged_rounds(match):
    """A Swiss drawn as one format before it was given a stage holds round one
    and nothing to pair the next on, so it used to end there. Its matches become
    stage one as they stand, and pairing goes on. A finished one is left alone."""
    from .models import Tournament

    tournament = Tournament.objects.select_for_update().get(pk=match.tournament_id)
    if (tournament.completed_at is not None or tournament.status in ('completed', 'cancelled')
            or tournament.stages.exists()):
        return
    from . import bracket_edit
    from .models import BracketGeneration
    from .services import bracket
    # What was drawn, not what the format has been set to since.
    drawn = BracketGeneration.objects.filter(tournament=tournament).order_by('-id').first()
    key = bracket.normalize_bracket_type(tournament.bracket_type)
    if drawn is not None and drawn.notes and ('bracket_type=%s' % key) not in drawn.notes.split():
        return
    stage = bracket_edit.adopt(tournament, None)
    bracket.mark_automatic(stage)
    match.stage = stage      # so a later save of this object keeps it
    next_swiss_round(stage)


def on_match_resolved(match):
    stage = match.stage
    if stage is None:
        from .services.bracket import normalize_bracket_type
        key = normalize_bracket_type(match.tournament.bracket_type)
        if key == 'winner_stays_on':
            _next_challenge(match.tournament, None)
        elif formats.get(key) is not None and formats.get(key).paired_by_round:
            _adopt_unstaged_rounds(match)
        return
    if stage.format == 'swiss':
        # The last two results of a round, saved together, each see the other
        # still open. One waits here for the other, and the later one pairs.
        type(stage).objects.select_for_update().get(pk=stage.pk)
        next_swiss_round(stage)
    elif stage.format == 'challenge_ladder':
        from . import ladder
        ladder.on_resolved(match)
    elif stage.format == 'winner_stays_on':
        _next_challenge(stage.tournament, stage)
    elif (stage.settings or {}).get('reseed'):
        # A reseeded knockout seats the next round once this one is decided.
        from . import match_slots
        match_slots.sync_reseeded(stage)
    elif stage.format == 'custom_bracket' and stage.matches.filter(slots__kind='lost_to').exists():
        # A repechage seats its rounds once the finalists are known (P3 W2b).
        from . import match_slots
        match_slots.sync_lost_to(stage)
    # A line set to go as soon as the stage ends goes now (P1b, design 477).
    _close_by_itself(stage)


def _next_challenge(tournament, stage):
    from .services import bracket
    if stage is not None:
        settings = stage.settings or stage_settings.clean(stage.format, {})
        matches = list(stage.matches.all())
    else:
        settings = stage_settings.for_tournament(tournament)
        matches = list(tournament.bracket_matches.all())
    created = bracket.next_challenge(tournament, stage, settings,
                                     seeds_of(tournament, stage), matches)
    if created is not None:
        if stage is not None:
            arm_check_in(created)
        else:
            schedule(created)
    return created


# ---------------------------------------------------------------------------
# Match day: check-in and no-shows
# ---------------------------------------------------------------------------

def schedule(match):
    """Give a next-round match its start time: the break after the later of
    its two sides' last matches.

    CEO, 27 September 2026, on `match_interval_minutes` ("Minutes between
    rounds"), which was saved and read by nothing: players should see the
    break they get. The break counts from the end of each player's OWN last
    match rather than from the end of the whole round, so a quick match does
    not wait on a slow one. Never earlier than now, so a result recorded late
    does not open a check-in window that has already closed, and never
    earlier than the stage's own start.

    Only fills an empty time: a time the organiser set by hand is theirs, and
    a first-round match (nobody has played yet) keeps the stage's start.
    """
    from django.db.models import Max, Q
    from . import options as tournament_options
    if match.scheduled_at or match.status != 'scheduled':
        return None
    sides = [s for s in (match.participant_1_id, match.participant_2_id) if s]
    if len(sides) != 2:
        return None
    last = (type(match).objects
            .filter(tournament_id=match.tournament_id, completed_at__isnull=False,
                    status__in=('completed', 'bye'))
            .filter(Q(participant_1_id__in=sides) | Q(participant_2_id__in=sides))
            .exclude(pk=match.pk)
            .aggregate(at=Max('completed_at'))['at'])
    if last is None:
        return None
    minutes = tournament_options.clean(match.tournament.options)['match_interval_minutes']
    start = max(last + timedelta(minutes=minutes), timezone.now())
    # A stage with a start of its own (a playoff on Sunday) waits for it. The
    # tournament's start is not a floor: matches are already being played.
    if match.stage_id and match.stage.starts_at and match.stage.starts_at > start:
        start = match.stage.starts_at
    start = start.replace(second=0, microsecond=0) + timedelta(
        minutes=1 if start.second or start.microsecond else 0)
    match.scheduled_at = start
    type(match).objects.filter(pk=match.pk).update(scheduled_at=start)
    return start


def arm_check_in(match):
    """Fix the check-in deadline once both sides are known."""
    schedule(match)
    settings = stage_settings.of_match(match)
    minutes = int(settings.get('check_in_minutes') or 0)
    if not minutes or match.check_in_deadline or match.status != 'scheduled':
        return
    if not (match.participant_1_id and match.participant_2_id):
        return
    start = match.scheduled_at or timezone.now()
    # A match with a time of its own (the break after its players' last
    # matches, or one the organiser set) checks in against that time. Only a
    # match with no time waits for the stage, or the tournament, to start.
    if match.stage_id and not match.scheduled_at:
        stage_start = match.stage.effective_when()[0]
        if stage_start and stage_start > start:
            start = stage_start
    # A window that would already be shut opens now: a side seated late (a
    # result corrected) gets the whole of it.
    if start + timedelta(minutes=minutes) <= timezone.now():
        start = timezone.now()
    match.check_in_deadline = start + timedelta(minutes=minutes)
    type(match).objects.filter(pk=match.pk).update(check_in_deadline=match.check_in_deadline)


def check_in(match, user):
    """The side `user` plays for checks in. Returns the slot."""
    slot = match.participant_owned_by(user)
    if slot is None:
        raise StageEngineError('NOT_IN_THIS_MATCH')
    if match.status not in ('scheduled', 'in_progress'):
        raise StageEngineError('MATCH_NOT_OPEN')
    field = 'checked_in_p%s_at' % slot
    # Too late, and the other side was there: they have the match already.
    if settle_no_show(match):
        raise StageEngineError('CHECK_IN_MISSED')
    if getattr(match, field) is None:
        setattr(match, field, timezone.now())
        match.save(update_fields=[field])
    return slot


FORFEIT_SCORE = 3   # a no-show loses 0-3, as EA's FC Pro rules and most leagues have it


def on_time(match, slot):
    """Whether side `slot` checked in by the deadline. A check-in after it
    counts for playing the match, never for taking it from the other side."""
    at = getattr(match, 'checked_in_p%s_at' % slot)
    return at is not None and (match.check_in_deadline is None or at <= match.check_in_deadline)


def settle_no_show(match, now=None):
    """If the check-in deadline has passed with exactly one side checked in by
    it, that side wins by forfeit. Neither on time is left for the organiser:
    ejecting both is a decision, not a timer."""
    from . import results
    from .models import BracketMatch

    now = now or timezone.now()
    if match.status != 'scheduled' or match.check_in_deadline is None:
        return False
    if match.check_in_deadline > now:
        return False
    in1, in2 = on_time(match, 1), on_time(match, 2)
    if in1 == in2:
        return False
    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
        if locked.status != 'scheduled':
            return False
        winner = locked.participant_1 if in1 else locked.participant_2
        decision = results.Decision(
            winner=winner,
            score_p1=FORFEIT_SCORE if in1 else 0,
            score_p2=0 if in1 else FORFEIT_SCORE,
            penalties_p1=None, penalties_p2=None, games=[])
        results.apply(locked, decision, forfeit_reason='no_show')
    return True


def settle_declined(match):
    """A side whose place was turned down plays nothing: the other side has the
    match, once it is known. A place waiting for the organiser to fill it is
    left, because somebody will play it."""
    from . import results
    from .models import BracketMatch
    from .services import advance

    with transaction.atomic():
        locked = (BracketMatch.objects.select_for_update()
                  .filter(pk=match.pk, status='scheduled').first())
        if locked is None:
            return False
        sides = [locked.participant_1, locked.participant_2]
        if None in sides:
            return False
        gone = [reg for reg in sides if reg.status == 'declined']
        if len(gone) != 1:
            return False
        line = gone[0].qualified_via
        if line is not None and any(
                spot.get('declined_registration_id') == gone[0].id for spot in line.waiting or []):
            return False
        first = sides[1] is gone[0]
        results.apply(locked, results.Decision(
            winner=sides[0] if first else sides[1],
            score_p1=FORFEIT_SCORE if first else 0, score_p2=0 if first else FORFEIT_SCORE,
            penalties_p1=None, penalties_p2=None, games=[]), forfeit_reason='withdrawn')
        # Inside a cascade the saving signal is held: go on from here.
        if advance._suspended():
            advance.cascade(locked)
    return True


def sweep_no_shows(tournament=None, now=None):
    from .models import BracketMatch

    now = now or timezone.now()
    qs = BracketMatch.objects.filter(status='scheduled', check_in_deadline__lte=now)
    if tournament is not None:
        qs = qs.filter(tournament=tournament)
    return sum(1 for m in qs.select_related('participant_1', 'participant_2') if settle_no_show(m, now))


def settle_auto_confirm(match, now=None):
    """Confirm a reported score nobody contested within the organiser's window
    (`auto_confirm_minutes`, P4b): the full-time one, and each half-time one
    (inbox 653), each on its own. It goes through the function the opponent's
    agreement calls. A disputed report is never touched, and one that cannot
    stand is left for the organiser. True when anything was confirmed."""
    from . import options as tournament_options

    now = now or timezone.now()
    # Minutes, or halves of this match's half length (inbox 652).
    minutes = tournament_options.auto_confirm_window(match)
    if not minutes:
        return False
    half = _auto_confirm_halves(match, minutes, now)
    full = _auto_confirm_full(match, minutes, now)
    return half or full


def _auto_confirm_full(match, minutes, now):
    from . import results
    from .models import BracketMatch, MatchScore

    if match.status != 'pending_opponent_confirm':
        return False
    with transaction.atomic():
        locked = BracketMatch.objects.select_for_update().select_related(
            'tournament', 'participant_1', 'participant_2').get(pk=match.pk)
        if locked.status != 'pending_opponent_confirm':
            return False
        submission = (MatchScore.objects
                      .filter(match=locked, confirmed=False, superseded_by__isnull=True, period='full')
                      .order_by('-submitted_at').first())
        if submission is None or submission.submitted_at + timedelta(minutes=minutes) > now:
            return False
        try:
            results.confirm_report(locked, submission, automatic=True)
        except results.ResultError:
            return False
    return True


def _auto_confirm_halves(match, minutes, now):
    from . import results

    # Before kick off with a check-in running, a side that is not there is the
    # forfeit's to settle: its report must not start the match and stop that.
    if (match.status == 'scheduled' and match.check_in_deadline
            and not (on_time(match, 1) and on_time(match, 2))):
        return False
    due = list(results.pending_half_reports(match)
               .filter(submitted_at__lte=now - timedelta(minutes=minutes)))
    confirmed = False
    for report in due:
        if results.ever_disputed(match, report):
            continue
        try:
            results.confirm_half(match, report, automatic=True)
        except results.ResultError:
            continue
        match.refresh_from_db()
        confirmed = True
    return confirmed


def sweep_auto_confirms(tournament=None, now=None):
    from .models import BracketMatch

    now = now or timezone.now()
    qs = BracketMatch.objects.filter(
        Q(status='pending_opponent_confirm')
        | Q(score_submissions__period='half', score_submissions__confirmed=False,
            score_submissions__rejected=False, score_submissions__superseded_by__isnull=True)
    ).distinct()
    if tournament is not None:
        qs = qs.filter(tournament=tournament)
    return sum(1 for m in qs.select_related('tournament') if settle_auto_confirm(m, now))


# ---------------------------------------------------------------------------
# Final positions for a tournament played in stages
# ---------------------------------------------------------------------------

def assign_final_positions(tournament):
    """Final places for a tournament run in stages.

    The stages are placed in `progressions.placement_order`: the stage that
    decides the top places first, then each stage below it. Within a group of
    stages, everybody who went out on the same rank shares one place: the
    third of every group, both semi-final losers (P0), the thirds of two
    parallel pools (P1b). Somebody a stage sent on is placed by the stage they
    went to.
    """
    from .models import TournamentRegistration
    from . import progressions

    absent = set()
    placed = place_stages(progressions.placement_order(tournament), absent=absent)
    for rid, p in placed.items():
        TournamentRegistration.objects.filter(pk=rid).update(final_position=p)
    TournamentRegistration.objects.filter(pk__in=absent - set(placed)).update(final_position=None)
    return placed


def place_stages(groups, rows_of=standings, absent=None):
    """{registration id: place} for stage groups in placement order, best
    first. Writes nothing: the feed asks this mid play (inbox 711). `absent`,
    a set, collects the sides of a "neither" match, who have no place."""
    absent = set() if absent is None else absent
    placed = {}
    pos = 1
    for group in groups:
        by_rank, passed = {}, []
        for stage in group:
            rows = rows_of(stage)
            carried = {row['registration_id'] for row in (stage.advanced or [])
                       if isinstance(row, dict)}
            for row in rows:
                rid = row['registration_id']
                if rid in placed or rid in carried:
                    passed.append(row['rank'])
                elif row.get('absent'):
                    absent.add(rid)
                else:
                    by_rank.setdefault(row['rank'], []).append(rid)
        # Where a "neither" left places empty, the ranks say which: closing
        # the gap would move somebody up into a place nobody played for.
        holes = len(group) == 1 and any(
            results.neither_recorded(m) for m in group[0].matches.all())
        offset = pos - 1
        for rank in sorted(by_rank, key=lambda r: (r is None, r or 0)):
            if holes and rank is not None:
                pos = max(pos, offset + rank - sum(1 for r in passed if r and r < rank))
            for rid in by_rank[rank]:
                placed[rid] = pos
            pos += len(by_rank[rank])
    return placed
