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


def block(session, request):
    """What the feed carries under `on_air`. None when nothing is on air."""
    match = resolve(session)
    if match is None:
        return {
            'station': session.on_air_station.name if session.on_air_station_id else '',
            'match': None,
        }
    return {
        'station': session.on_air_station.name if session.on_air_station_id else (match.station or ''),
        'match': {
            'match_id': match.id,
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
    return '%s:%s:%s-%s:%s-%s' % (m['match_id'], m['status'], m['home']['score'], m['away']['score'],
                                  m['home']['penalties'], m['away']['penalties'])
