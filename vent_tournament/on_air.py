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
import hashlib
import json
import re

from django.db.models import F

from .models import BracketMatch
from .overlay_vocabulary import RECORD_KEYS

OPEN = ('in_progress', 'scheduled')


def first_waiting(matches):
    """The one waiting to be played, out of scheduled matches in running
    order: the first with both sides known, and only when none has, the first
    of them. A final nobody has reached can sort ahead of the semi-finals (its
    running order is still 0), and would put a blank card on air. One rule for
    the station list, the station pin and the match on air."""
    matches = list(matches)
    return next((m for m in matches if m.participant_1_id and m.participant_2_id),
                matches[0] if matches else None)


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
        return first_waiting(here.filter(status='scheduled').order_by(*BracketMatch.SCHEDULE_ORDER))
    if session.on_air_match_id:
        return session.on_air_match
    return None


def _side(match, side, request, records):
    from . import match_shape
    from .views_overlay_feed import side_identity
    registration, score, penalties = (
        (match.participant_1, match.score_p1, match.penalties_p1) if side == 1
        else (match.participant_2, match.score_p2, match.penalties_p2))
    identity = side_identity(registration, request) if registration is not None else None
    group = records.get(registration.id) if registration is not None else None
    # Every side has the same keys, empty where there is no group stage behind it.
    standing = {
        'record': {k: (group['record'][k] if group else None) for k in RECORD_KEYS},
        'place': group['place'] if group else None,
        'group_name': group['group_name'] if group else '',
        # Who it is, or where they will come from: never empty.
        'shown': match_shape.side_shown(match, side),
        # Empty until it starts: a score bug drew "0 0" before kick off.
        'score_now': (score or 0) if match_shape.has_score(match) else '',
        # Half time of the game on, or the last played; empty when there is
        # none (inbox 653).
        'half_time': _half_time(match, side),
    }
    if identity is None:
        return dict({'name': '', 'tag': '', 'logo': '', 'score': score, 'penalties': penalties,
                     'decided': False}, **standing)
    return dict(identity, score=score, penalties=penalties, decided=True, **standing)


def _half_time(match, side):
    from .results import half_time_shown
    row = half_time_shown(match)
    return row['p%s' % side] if row else ''


def _records_for(match, request):
    """The group records a match's sides carry, when the caller has not built
    the tournament's tables already."""
    if match.stage_id is None:
        return {}
    from .views_overlay_feed import flat_groups, group_records, groups_for
    return group_records(flat_groups(groups_for(match.tournament, request)))


def match_shape(match, request, labels, records):
    """One match as `match`, `next` and `on_air.match` all describe it."""
    from .match_shape import outcome_note, state_word
    from .views_overlay_feed import _group_name
    return {
        'match_id': match.id,
        'round_label': labels.label(match),
        'round_number': match.round_number,
        'match_number': match.match_number,
        'status': match.status,
        'state': state_word(match),
        'note': outcome_note(match),
        'is_final': bool(match.is_final),
        'is_third_place': labels.is_third(match),
        'stage_label': match.stage.label if match.stage_id else '',
        'group_name': _group_name(match.group_number) if match.group_number else '',
        'station': match.station or '',
        # Above 1 the score counts games won; at 1 it is the score of the game.
        'best_of': match.best_of, 'legs': match.legs,
        'home': _side(match, 1, request, records),
        'away': _side(match, 2, request, records),
        'winner': ('home' if match.winner_id and match.winner_id == match.participant_1_id
                   else 'away' if match.winner_id and match.winner_id == match.participant_2_id
                   else None),
    }


def _waiting_after(match):
    """The match waiting behind this one at its station, or None."""
    if match is None or not match.station:
        return None
    return first_waiting(BracketMatch.objects.filter(
        tournament_id=match.tournament_id, station=match.station, status='scheduled')
        .exclude(pk=match.pk).order_by(*BracketMatch.SCHEDULE_ORDER))


#: How long one tournament's on-air block is reused. The public feed is polled
#: by every overlay on the page every few seconds; the block does not need to
#: be rebuilt for each of them.
FEED_CACHE_SECONDS = 2


def for_tournament(tournament, request, records=None, labels=None):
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
        found = _build_for_tournament(tournament, request, records, labels)
        cache.set(key, found, FEED_CACHE_SECONDS)
    return found


def _build_for_tournament(tournament, request, records=None, labels=None):
    from .models import BroadcastSession, TournamentStation
    session = (BroadcastSession.objects.filter(tournament=tournament, status='live')
               .order_by('-id').first())
    if session is not None:
        found = block(session, request, records, labels)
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
            here = [m for m in open_matches if m.station == name and m.status == wanted]
            if here:
                found = here[0] if wanted == 'in_progress' else first_waiting(here)
                return _describe(name, found, request, labels, records)
    return {'station': '', 'match': None, 'next': None}


def block(session, request, records=None, labels=None):
    """What the feed carries under `on_air`. None when nothing is on air."""
    match = resolve(session)
    if match is None:
        return {
            'station': session.on_air_station.name if session.on_air_station_id else '',
            'match': None,
            'next': None,
        }
    return _describe(session.on_air_station.name if session.on_air_station_id else (match.station or ''),
                     match, request, labels, records)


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


def _describe(station, match, request, labels=None, records=None):
    from .knockout_feed import Labels
    labels = labels or Labels(match.tournament_id)
    if records is None:
        records = _records_for(match, request)
    _preload_pictures(request, match.participant_1, match.participant_2)
    waiting = _waiting_after(match)
    return {
        'station': station,
        'next': match_shape(waiting, request, labels, records) if waiting else None,
        'match': match_shape(match, request, labels, records),
    }


# ---------------------------------------------------------------------------
# Which match a link shows (inbox 715, contract section 2)
# ---------------------------------------------------------------------------

PLAYED = ('completed', 'walkover_p1', 'walkover_p2')
_ORDER = ('day', 'running_order', 'stage__order', 'round_number', 'match_number')


#: The longest value an option on a link can hold: a broadcast token or a station's slug.
OPTION_MAX = 200


def query_option(request, name):
    """One option off the link, its name read case blind (`?M=` is `?m=`)."""
    if request is None:
        return ''
    for key, value in request.GET.items():
        if key.lower() == name:
            return str(value).strip()[:OPTION_MAX]
    return ''


def _rows(tournament):
    return BracketMatch.objects.filter(tournament=tournament).select_related(
        'stage', 'participant_1__user', 'participant_1__team', 'participant_1__squad',
        'participant_2__user', 'participant_2__team', 'participant_2__squad')


def _pinned(tournament, wanted, labels):
    """(match, note) for `?m=`."""
    from .knockout_feed import deciders
    word = wanted.lower()
    if word in ('final', 'third'):
        final, third = deciders(tournament, labels)
        found = final if word == 'final' else third
        if found is not None:
            return found, ''
        if word == 'final':
            return None, 'The final is not drawn yet.'
        return None, ('This tournament has no third place match.' if final is not None
                      else 'The third place match is not drawn yet.')
    # Not `isdigit()`: it says yes to characters int() cannot read.
    number = int(word) if re.fullmatch(r'[0-9]{1,11}', word) else None
    found = _rows(tournament).filter(pk=number).first() if number is not None else None
    return found, '' if found is not None else 'No match %s in this tournament.' % wanted[:20]


def _station_named(tournament, wanted):
    from .models import TournamentStation
    low = wanted.lower()
    return next((s for s in TournamentStation.objects.filter(tournament=tournament)
                 if low in (s.slug.lower(), s.name.lower())), None)


def _at_station(tournament, wanted):
    """(match, note) for `?station=`, by slug or name: what is being played
    there now, else the next one there."""
    station = _station_named(tournament, wanted)
    if station is None:
        return None, 'No station called %s.' % wanted[:40]
    here = _rows(tournament).filter(station=station.name)
    found = (here.filter(status='in_progress').order_by(*_ORDER).first()
             or first_waiting(here.filter(status='scheduled').order_by(*_ORDER)))
    return found, '' if found else 'Nothing is being played or waiting at %s.' % station.name


def _by_itself(tournament):
    """(match, source) when neither the link nor a broadcast says which."""
    rows = _rows(tournament)
    found = rows.filter(status='in_progress').order_by(*_ORDER).first()
    if found is not None:
        return found, 'playing'
    found = rows.filter(status='scheduled', participant_1__isnull=False,
                        participant_2__isnull=False).order_by(*_ORDER).first()
    if found is not None:
        return found, 'next_up'
    found = rows.filter(status__in=PLAYED).order_by(
        F('completed_at').desc(nulls_last=True), '-stage__order', '-round_number', '-match_number').first()
    return found, 'last' if found is not None else ''


def _finished(tournament, match, wanted, station, session):
    """The match a result card shows: the last one played. A pinned link is
    about its own match and no other; a station's link, or a broadcast on a
    station, is about that station."""
    if match is not None and match.status in PLAYED:
        return match
    if wanted:
        return None
    rows = _rows(tournament).filter(status__in=PLAYED, participant_1__isnull=False,
                                    participant_2__isnull=False)
    if station:
        found = _station_named(tournament, station)
        if found is None:
            return None
        rows = rows.filter(station=found.name)
    elif session is not None and session.on_air_station_id:
        rows = rows.filter(station=session.on_air_station.name)
    return rows.order_by(F('completed_at').desc(nulls_last=True), '-round_number',
                         '-match_number').first()


def for_link(tournament, request, session=None, records=None, labels=None):
    """`{match, next, last, match_source, match_note}` for the link that asked.

    A pin (`?m=`), then a station (`?station=`), then what the broadcast has on
    air, then what is being played, else what is played next, else the last.
    A pin or station that cannot be shown says so and shows nothing else.
    Never cached: it belongs to one link, not to the tournament.
    """
    from .knockout_feed import Labels
    labels = labels or Labels(tournament.pk)
    wanted, station = query_option(request, 'm'), query_option(request, 'station')
    note, source, match = '', '', None
    if wanted:
        match, note = _pinned(tournament, wanted, labels)
        source = 'pin' if match is not None else ''
    elif station:
        match, note = _at_station(tournament, station)
        source = 'station' if match is not None else ''
    else:
        if session is not None:
            match = resolve(session)
            source = 'on_air' if match is not None else ''
        if match is None:
            match, source = _by_itself(tournament)
    shown = following = done = None
    ended = _finished(tournament, match, wanted, station, session)
    if match is not None:
        if records is None:
            records = _records_for(match, request)
        _preload_pictures(request, match.participant_1, match.participant_2)
        shown = match_shape(match, request, labels, records)
        waiting = _waiting_after(match)
        if waiting is None and not match.station:
            waiting = (_rows(tournament).filter(status='scheduled', participant_1__isnull=False,
                                                participant_2__isnull=False)
                       .exclude(pk=match.pk).order_by(*_ORDER).first())
        if waiting is not None:
            following = match_shape(waiting, request, labels, records)
    if ended is not None:
        done = shown if match is not None and ended.pk == match.pk else match_shape(
            ended, request, labels, records if records is not None else _records_for(ended, request))
    return {'match': shown, 'next': following, 'last': done, 'match_source': source, 'match_note': note}


def link_stamp(link):
    """Moves when anything the resolved match shows moves."""
    return hashlib.sha1(json.dumps(link, sort_keys=True, default=str).encode('utf-8')).hexdigest()[:12]


def stamp(data):
    """A short string that changes whenever what the on-air graphic shows changes,
    so the element pages redraw (it joins the feed's version)."""
    if not data or not data.get('match'):
        return 'none:%s' % ((data or {}).get('station') or '')
    m = data['match']
    nxt = data.get('next') or {}
    return '%s:%s:%s-%s:%s-%s:%s-%s:%s' % (
        m['match_id'], m['status'], m['home']['score'], m['away']['score'],
        m['home']['penalties'], m['away']['penalties'],
        m['home'].get('half_time', ''), m['away'].get('half_time', ''), nxt.get('match_id') or '')
