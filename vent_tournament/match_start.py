"""Starting a match (inbox 758): the one owner of "it is being played".

A match used to become "in progress" only with its first score, so whoever ran
the room typed 0-0 to say it had begun. Starting is a fact of its own: both
sides are at the machine, check-in is over, there is no score yet. Several
matches are started and played at once, each on its own station.

`started_at` says when. A result keeps it; taking the result back clears it, so
a later start is always a new one to a game house's system.
"""
from django.db import transaction
from django.utils import timezone

from . import stations
from .models import BracketMatch, Tournament

#: What each refusal says and the status it is answered with, for the console,
#: a game house's floor and its own system alike.
REFUSALS = {
    'MATCH_NOT_OPEN': stations.REFUSALS['MATCH_NOT_OPEN'],
    'TOURNAMENT_CANCELLED': stations.REFUSALS['TOURNAMENT_CANCELLED'],
    'TOURNAMENT_FINISHED': stations.REFUSALS['TOURNAMENT_FINISHED'],
    'SIDES_NOT_KNOWN': ('Both sides must be known before the match is played.', 409),
    'STATION_BUSY': ('Another match is being played on that station.', 409),
    'MATCH_NOT_STARTED': ('This match has not been started.', 409),
    'MATCH_HAS_SCORE': ('This match has a score, so its start can no longer be taken back.', 409),
}


class StartRefused(Exception):
    """Why: `code`, and for STATION_BUSY the match that is on the station."""

    def __init__(self, code, playing=None):
        super().__init__(code)
        self.code = code
        self.playing = playing


def mark(match, fields):
    """Set `match` as being played, naming what changed in `fields`. Whatever
    puts a match in progress (a start, a live score, an agreed half time) comes
    through here, under its own lock."""
    if match.status == 'scheduled':
        match.status = 'in_progress'
        fields.append('status')
    if match.started_at is None:
        match.started_at = timezone.now()
        fields.append('started_at')
    if match.check_in_deadline is not None:
        # It is being played, so its check-in is over.
        match.check_in_deadline = None
        fields.append('check_in_deadline')


def _scored(match):
    # A tie of several games has no score of its own until the last one is in.
    return bool(match.score_p1 or match.score_p2 or match.games or match.half_time
                or match.penalties_p1 is not None or match.penalties_p2 is not None
                or match.fixtures.exclude(status='scheduled').exists())


def offer(match):
    """What may be pressed on a match as it stands: 'start', 'undo' or None.
    Who may press it is asked by each door."""
    if match.status not in stations.OPEN or stations.closed(match.tournament):
        return None
    if match.status == 'scheduled':
        return 'start' if match.participant_1_id and match.participant_2_id else None
    return None if _scored(match) else 'undo'


def _locked(match):
    """The match as stored, under the lock `stations.place` takes too, so a
    start and a move cannot each miss the other."""
    Tournament.objects.select_for_update().get(pk=match.tournament_id)
    locked = (BracketMatch.objects.select_for_update()
              .select_related('tournament').get(pk=match.pk))
    over = stations.closed(locked.tournament)
    if over:
        raise StartRefused(over)
    return locked


def start(match, allow_clash=False):
    """The match is being played from now. Twice is harmless. True when this
    press is the one that started it."""
    with transaction.atomic():
        locked = _locked(match)
        if locked.status == 'in_progress':
            return False
        if locked.status != 'scheduled':
            raise StartRefused('MATCH_NOT_OPEN')
        if offer(locked) is None:
            raise StartRefused('SIDES_NOT_KNOWN')
        if not allow_clash:
            playing = stations.playing_on(locked, locked.station).select_related('stage').first()
            if playing is not None:
                raise StartRefused('STATION_BUSY', playing)
        fields = []
        mark(locked, fields)
        locked.save(update_fields=fields)
    match.refresh_from_db()
    return True


def undo(match):
    """A wrong press taken back, while nothing has been scored. Twice is
    harmless. Nobody is put back on the check-in clock: it was already over."""
    with transaction.atomic():
        locked = _locked(match)
        if locked.status == 'scheduled':
            return False
        if locked.status != 'in_progress':
            raise StartRefused('MATCH_NOT_STARTED')
        if _scored(locked):
            raise StartRefused('MATCH_HAS_SCORE')
        locked.status = 'scheduled'
        locked.started_at = None
        locked.save(update_fields=['status', 'started_at'])
    match.refresh_from_db()
    return True


def press(match, data, taking_back):
    """One press at any door. Returns (refusal or None, message): the refusal is
    (code, message, http status, data)."""
    from vent_auth import inputs
    try:
        if taking_back:
            undo(match)
            return None, 'Start taken back.'
        start(match, allow_clash=inputs.read_bool(data, 'allow_clash'))
        return None, 'Match started.'
    except StartRefused as exc:
        message, http = REFUSALS[exc.code]
        on = exc.playing
        return (exc.code, message, http, None if on is None else {
            'playing': {'match_id': on.id, 'label': stations.match_label(on),
                        'station': on.station}}), ''
