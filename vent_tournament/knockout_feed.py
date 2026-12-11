"""What a knockout gives a broadcast (build list B8).

The feed already carried the live list, the teams and the drawn bracket. A
knockout show needs more, in one block every graphic can read by name, so an
uploaded design (B9) can bind "first place's name" or "the MVP's picture" to a
field that always exists:

    stations        each station: what is playing there now, and what is next
    rounds          the bracket by round, each match marked top or bottom half,
                    any size (64 entrants is six rounds)
    results_today   finished today, newest first (the venue's day)
    places          the final places, with the prize each pays and whether it
                    sends the player on (Division 2, by a feed)
    champion        the final's winner, once there is one
    mvp             the player the organiser named, with their picture

One definition of a side (`side_identity`) for all of it, so a name never reads
two ways on two graphics.
"""
from django.utils import timezone

from .models import BracketMatch, Progression, TournamentPrizeDistribution, TournamentStation

ROUND_WORDS = {1: 'Final', 2: 'Semi-finals', 3: 'Quarter-finals'}

# What side_identity reads off a registration, joined once so a match list is not
# a query per person (the feed polls every few seconds).
_PARTICIPANT_PARTS = tuple('%s__%s' % (p, part) for p in ('participant_1', 'participant_2', 'winner')
                          for part in ('user', 'team', 'squad'))


def _side(registration, score, penalties, request):
    from .views_overlay_feed import side_identity
    identity = side_identity(registration, request) if registration is not None else None
    if identity is None:
        return {'name': '', 'tag': '', 'logo': '', 'score': score, 'penalties': penalties}
    return dict(identity, score=score, penalties=penalties)


def brief(m, request):
    """One match, the way every part of this block describes it."""
    winner = None
    if m.winner_id and m.winner_id == m.participant_1_id:
        winner = 'home'
    elif m.winner_id and m.winner_id == m.participant_2_id:
        winner = 'away'
    return {
        'match_id': m.id,
        'round': m.round_number,
        'match': m.match_number,
        'status': m.status,
        'station': m.station or '',
        'home': _side(m.participant_1, m.score_p1, m.penalties_p1, request),
        'away': _side(m.participant_2, m.score_p2, m.penalties_p2, request),
        'winner': winner,
        'scheduled_at': m.scheduled_at.isoformat() if m.scheduled_at else None,
        'completed_at': m.completed_at.isoformat() if m.completed_at else None,
    }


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
    rows = BracketMatch.objects.filter(tournament=tournament).select_related(
        'participant_1', 'participant_2', 'winner',
        *_PARTICIPANT_PARTS)
    stage = tournament.stages.order_by('-order', '-id').first() if hasattr(tournament, 'stages') else None
    if stage is not None and rows.filter(stage__isnull=False).exists():
        from .stage_settings import is_table
        if is_table(stage.format):
            return []
        rows = rows.filter(stage=stage)
    if rows.filter(bracket_side='winners').exists():
        rows = rows.filter(bracket_side='winners')
    return list(rows.order_by('round_number', 'match_number'))


def _round_label(round_number, last_round):
    from_end = last_round - round_number + 1
    if from_end in ROUND_WORDS:
        return ROUND_WORDS[from_end]
    return 'Round of %d' % (2 ** from_end) if from_end <= 7 else 'Round %d' % round_number


def rounds(matches, request):
    if not matches:
        return []
    last = max(m.round_number for m in matches)
    out = []
    for number in sorted({m.round_number for m in matches}):
        here = [m for m in matches if m.round_number == number]
        half = len(here) / 2.0
        rows = []
        for i, m in enumerate(sorted(here, key=lambda x: x.match_number)):
            row = brief(m, request)
            row['half'] = None if len(here) < 2 else ('top' if i < half else 'bottom')
            rows.append(row)
        out.append({'round': number, 'label': _round_label(number, last), 'matches': rows})
    return out


def stations_now_next(tournament, request):
    out = []
    for station in TournamentStation.objects.filter(tournament=tournament).order_by('position', 'id'):
        here = BracketMatch.objects.filter(tournament=tournament, station=station.name).select_related(
            'participant_1', 'participant_2', 'winner',
        *_PARTICIPANT_PARTS)
        now = here.filter(status='in_progress').order_by(*BracketMatch.SCHEDULE_ORDER).first()
        waiting = list(here.filter(status='scheduled').order_by(*BracketMatch.SCHEDULE_ORDER))
        waiting.sort(key=lambda m: 0 if (m.participant_1_id and m.participant_2_id) else 1)
        out.append({
            'name': station.name, 'slug': station.slug, 'consoles': station.consoles,
            'streamed': station.streamed,
            'now': brief(now, request) if now else None,
            'next': brief(waiting[0], request) if waiting else None,
        })
    return out


def results_today(tournament, request, limit=20):
    today = timezone.localdate()
    done = BracketMatch.objects.filter(tournament=tournament, status='completed',
                                       completed_at__date=today).select_related(
        'participant_1', 'participant_2', 'winner',
        *_PARTICIPANT_PARTS).order_by('-completed_at', '-id')[:limit]
    return [brief(m, request) for m in done]


def _qualifying_places(tournament):
    """How many places go on to another tournament by a feed (Division 2), or 0."""
    best = 0
    for line in Progression.objects.filter(source__tournament=tournament).select_related('target'):
        if line.target.tournament_id != tournament.pk:
            best = max(best, line.place_to or 0)
    return best


def places(tournament, request):
    from . import stage_engine
    from .models import TournamentRegistration
    # The places the tournament wrote when it finished (results.py
    # assign_final_positions), the same ones the champion and the payout read.
    # Until then, the live standings, which name who has already qualified.
    finished = list(TournamentRegistration.objects.filter(tournament=tournament,
                                                          final_position__isnull=False))
    if finished:
        rows = [{'registration_id': r.id, 'rank': r.final_position, 'status': 'placed'} for r in finished]
    else:
        stage = tournament.stages.order_by('-order', '-id').first() if hasattr(tournament, 'stages') else None
        rows = (stage_engine.standings(stage) if stage is not None else None) or \
            stage_engine.tournament_standings(tournament) or []
    prizes = {p.position: p for p in TournamentPrizeDistribution.objects.filter(tournament=tournament)}
    through = _qualifying_places(tournament)
    regs = TournamentRegistration.objects.in_bulk([r['registration_id'] for r in rows if r.get('registration_id')])
    from .views_overlay_feed import side_identity
    out = []
    from .money import amount_label
    from .views import prize_row
    for r in rows:
        rank = r.get('rank')
        if not rank:
            continue
        identity = side_identity(regs.get(r['registration_id']), request) or {'name': '', 'tag': '', 'logo': ''}
        prize = prizes.get(rank)
        # Through prize_row, the one reader every screen uses: the prize as
        # the organiser announced it ("500000" NGN), and the coins that pay it.
        # This sent the coin figure beside the typed currency, so a prize of
        # 500,000 naira reached the broadcast as "500 NGN" (B13, 4 December 2026).
        shown = prize_row(prize) if prize is not None else None
        typed = shown is not None and shown['amount'] is not None
        out.append(dict(
            identity,
            place=rank,
            prize=(shown['amount'] if typed else shown['prize']) if shown else '',
            prize_currency=(shown['currency'] if typed else 'VC') if shown else '',
            prize_vc=shown['prize'] if shown else '',
            prize_label=(amount_label(shown['amount'] if typed else shown['prize'],
                                      shown['currency'] if typed else 'VC') if shown else ''),
            prize_extras=(prize.extras if prize is not None else ''),
            qualified=bool(r.get('status') == 'qualified' or (through and rank <= through)),
        ))
    out.sort(key=lambda row: row['place'])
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


def block(tournament, request):
    matches = _main_matches(tournament)
    final = next((m for m in sorted(matches, key=lambda x: -x.round_number)), None)
    champion = None
    if final is not None and final.status == 'completed' and final.winner_id:
        from .views_overlay_feed import side_identity
        champion = side_identity(final.winner, request)
    return {
        'stations': stations_now_next(tournament, request),
        'rounds': rounds(matches, request),
        'results_today': results_today(tournament, request),
        'places': places(tournament, request),
        'champion': champion,
        'mvp': mvp(tournament, request),
    }


def stamp(data):
    """Changes whenever anything a knockout graphic draws changes."""
    parts = []
    for r in data.get('rounds', []):
        for m in r['matches']:
            parts.append('%s%s%s%s%s' % (m['match_id'], m['status'][:1], m['home']['score'],
                                         m['away']['score'], m['winner'] or ''))
    for s in data.get('stations', []):
        parts.append('%s:%s:%s' % (s['slug'], (s['now'] or {}).get('match_id'), (s['next'] or {}).get('match_id')))
    parts.append(str(len(data.get('results_today', []))))
    parts.append(str(len(data.get('places', []))))
    parts.append(((data.get('mvp') or {}).get('name') or ''))
    import hashlib
    return hashlib.sha1('|'.join(parts).encode('utf-8')).hexdigest()[:12]
