"""The match on air, and the one score it shows (build list B7).

Until now the studio's scorebar showed whatever the operator typed into its
payload (`home_score`), and the result desk recorded the match somewhere else:
two score paths, which on a show day means the bar and the bracket disagree in
front of the audience. Now the broadcast is told what is on air, a station or a
match, and the scorebar and the versus card read that match: its names, its
pictures, its score while it is being played, its penalties. The moderator at
the station moves the score (`views_match_day.live_score`) and that IS the
match's score; when the result is recorded it is the same numbers.

A station on air follows the station: when one match there finishes and the
next starts, the broadcast moves with it and nobody has to press anything.
"""
from .models import BracketMatch

OPEN = ('in_progress', 'scheduled')


def resolve(session):
    """The match a broadcast has on air, or None.

    A station on air means the match being played there, else the next one in
    its running order (so the versus card can be up before kick off). A match
    on air means that match, whatever its state, so a finished one can stay up
    for the result.
    """
    if session.on_air_station_id:
        station = session.on_air_station
        here = BracketMatch.objects.filter(tournament_id=station.tournament_id, station=station.name)
        playing = here.filter(status='in_progress').order_by(*BracketMatch.SCHEDULE_ORDER).first()
        if playing is not None:
            return playing
        return here.filter(status='scheduled').order_by(*BracketMatch.SCHEDULE_ORDER).first()
    if session.on_air_match_id:
        return session.on_air_match
    return None


def _side(registration, score, penalties, request):
    from .views_overlay_feed import side_identity
    identity = side_identity(registration, request) if registration is not None else None
    if identity is None:
        return {'name': '', 'tag': '', 'logo': '', 'score': score, 'penalties': penalties,
                'decided': False}
    return dict(identity, score=score, penalties=penalties, decided=True)


def _last_round(tournament_id):
    return (BracketMatch.objects.filter(tournament_id=tournament_id)
            .order_by('-round_number').values_list('round_number', flat=True).first())


def _round_label(match, last=None):
    """`last` is the tournament's highest round, looked up once per feed
    build by the caller; asked for here only when nobody passed it."""
    from .knockout_feed import _round_label as label
    if last is None:
        last = _last_round(match.tournament_id)
    return label(match.round_number, last or match.round_number)


def _next_after(match, request, last=None):
    """The match waiting behind this one at its station, as the up next card
    draws it, or None."""
    if match is None or not match.station:
        return None
    waiting = list(BracketMatch.objects.filter(
        tournament_id=match.tournament_id, station=match.station, status='scheduled')
        .exclude(pk=match.pk).order_by(*BracketMatch.SCHEDULE_ORDER))
    waiting.sort(key=lambda m: 0 if (m.participant_1_id and m.participant_2_id) else 1)
    if not waiting:
        return None
    nxt = waiting[0]
    return {
        'match_id': nxt.id,
        'round_label': _round_label(nxt, last),
        'home': _side(nxt.participant_1, nxt.score_p1, nxt.penalties_p1, request),
        'away': _side(nxt.participant_2, nxt.score_p2, nxt.penalties_p2, request),
    }


#: How long one tournament's on-air block is reused. The public feed is polled
#: by every overlay on the page every few seconds; the block does not need to
#: be rebuilt for each of them.
FEED_CACHE_SECONDS = 2


def for_tournament(tournament, request):
    """What the public overlay feed carries under `on_air`, when the page was
    opened with no broadcast beside it (inbox 670: a design wired to the match
    on air showed nothing, because only the studio feed had this block).

    The newest live broadcast of the tournament decides what is on air; with
    none, the first station that has a match being played, else the first
    with one waiting. Inside a broadcast the studio feed replaces this.

    Built from one query for the stations, one for their open matches and one
    for the highest round, and reused for FEED_CACHE_SECONDS."""
    from django.core.cache import cache
    key = 'on_air:%s:%s' % (tournament.pk, request.build_absolute_uri('/') if request is not None else '')
    found = cache.get(key)
    if found is None:
        found = _build_for_tournament(tournament, request)
        cache.set(key, found, FEED_CACHE_SECONDS)
    return found


def _build_for_tournament(tournament, request):
    from .models import BroadcastSession, TournamentStation
    session = (BroadcastSession.objects.filter(tournament=tournament, status='live')
               .order_by('-id').first())
    if session is not None:
        found = block(session, request)
        if found.get('match') is not None:
            return found
    names = list(TournamentStation.objects.filter(tournament=tournament)
                 .order_by('position', 'id').values_list('name', flat=True))
    if not names:
        return {'station': '', 'match': None, 'next': None}
    open_matches = list(BracketMatch.objects.filter(
        tournament=tournament, station__in=names, status__in=('in_progress', 'scheduled'))
        .order_by(*BracketMatch.SCHEDULE_ORDER))
    for wanted in ('in_progress', 'scheduled'):
        for name in names:
            for m in open_matches:
                if m.station == name and m.status == wanted:
                    return _describe(name, m, request, last=_last_round(tournament.pk))
    return {'station': '', 'match': None, 'next': None}


def block(session, request):
    """What the feed carries under `on_air`. None when nothing is on air."""
    match = resolve(session)
    if match is None:
        return {
            'station': session.on_air_station.name if session.on_air_station_id else '',
            'match': None,
            'next': None,
        }
    return _describe(session.on_air_station.name if session.on_air_station_id else (match.station or ''),
                     match, request)


def _preload_pictures(request, *registrations):
    """Both sides' pictures in one read, before each side asks for its own."""
    regs = [r for r in registrations if r is not None]
    if request is None or not regs:
        return
    from .views_overlay_feed import load_picture_book, picture_user_ids
    ids = set(picture_user_ids(regs))
    shared = getattr(request, '_vent_picture_book', None)
    if not ids or (shared is not None and ids <= shared['ids']):
        return
    load_picture_book(ids, request)


def _describe(station, match, request, last=None):
    if last is None:
        last = _last_round(match.tournament_id)
    _preload_pictures(request, match.participant_1, match.participant_2)
    return {
        'station': station,
        'next': _next_after(match, request, last),
        'match': {
            'match_id': match.id,
            'round_label': _round_label(match, last),
            'round_number': match.round_number,
            'match_number': match.match_number,
            'status': match.status,
            'is_final': bool(getattr(match, 'is_final', False)),
            'home': _side(match.participant_1, match.score_p1, match.penalties_p1, request),
            'away': _side(match.participant_2, match.score_p2, match.penalties_p2, request),
            'winner': ('home' if match.winner_id and match.winner_id == match.participant_1_id
                       else 'away' if match.winner_id and match.winner_id == match.participant_2_id
                       else None),
        },
    }


def stamp(data):
    """A short string that changes whenever what the on-air graphic shows changes,
    so the element pages redraw (it joins the feed's version)."""
    if not data or not data.get('match'):
        return 'none:%s' % ((data or {}).get('station') or '')
    m = data['match']
    nxt = data.get('next') or {}
    return '%s:%s:%s-%s:%s-%s:%s' % (m['match_id'], m['status'], m['home']['score'], m['away']['score'],
                                     m['home']['penalties'], m['away']['penalties'],
                                     nxt.get('match_id') or '')
