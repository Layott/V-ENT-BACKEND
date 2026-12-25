"""Stations and waves, and the clash check (P4b part 4, design section 12).

"Stations and waves; a conflict check for players entered in linked
tournaments at the same time." A station is where a match is played ("PC 3",
"Table 2"), a wave the slot it belongs to ("Wave A"); both are labels staff set
on the match from the console.

A clash is one of two things inside one break of the match's start (the
tournament's match_interval_minutes, the same break the automatic times use),
or a match already being played moved onto a station where another one is:

  * a person due at another open match, in this tournament or in any
    tournament joined to it by a feed, either way, however far along the chain;
  * the same station holding another open match (compared without case, so
    "PC 3" and "pc 3" are one machine).

The place door and the time door both refuse a clash with MATCH_CLASH and the
list below unless the organiser says to keep it. A match with no time has
nothing to clash with yet; a finished one is never in the way.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q

from . import options as tournament_options
from .models import BracketMatch, Progression

OPEN = ('scheduled', 'in_progress')
#: Stations one tournament can have.
MAX_PER_TOURNAMENT = 64
#: Started and not settled.
UNSETTLED = ('in_progress', 'pending_opponent_confirm', 'disputed')
# A chain of feeds longer than this is not a real event, and the walk must end.
LINKED_AT_MOST = 50


def linked_tournament_ids(tournament_id):
    """This tournament and every one joined to it by feeds, in either direction."""
    seen, todo = {tournament_id}, [tournament_id]
    while todo and len(seen) < LINKED_AT_MOST:
        rows = (Progression.objects
                .filter(Q(source__tournament_id__in=todo) | Q(target__tournament_id__in=todo))
                .values_list('source__tournament_id', 'target__tournament_id'))
        todo = []
        for pair in rows:
            for other in pair:
                if other is not None and other not in seen:
                    seen.add(other)
                    todo.append(other)
    return seen


def _people(match):
    """{user_id: username} of everybody due at a match: every member of a club
    or squad, as reminders reach them (TournamentRegistration.people)."""
    out = {}
    for side in (match.participant_1, match.participant_2):
        if side is not None:
            for user in side.people:
                out[user.user_id] = user.username
    return out


def playing_on(match, station):
    """The other matches of this tournament being played on `station` now."""
    station = (station or '').strip()
    others = BracketMatch.objects.filter(tournament_id=match.tournament_id, status='in_progress')
    others = others.filter(station__iexact=station) if station else others.none()
    return others.exclude(pk=match.pk).order_by(*BracketMatch.SCHEDULE_ORDER)


def clashes(match, when=None, station=None):
    """What `match` clashes with if it starts at `when` on `station`.

    Either left out means the match's own. Each row names the other match, its
    tournament, its time and station, and what clashes: kind 'station', or kind
    'person' with that person's username (one row per person).
    """
    when = when or match.scheduled_at
    moved = station is not None and station.strip().lower() != match.station.strip().lower()
    station = (match.station if station is None else station).strip().lower()

    def about(other, at):
        return {'match_id': other.id, 'scheduled_at': at, 'station': other.station,
                'wave': other.wave, 'tournament': {'slug': other.tournament.slug,
                                                   'title': other.tournament.tournament_title}}

    # Both are being played, so their times do not matter: it says when the
    # other one began.
    out = [{**about(other, other.started_at or other.scheduled_at), 'kind': 'station', 'person': ''}
           for other in playing_on(match, station).select_related('tournament')
           ] if moved and match.status == 'in_progress' else []
    said = {row['match_id'] for row in out}
    if when is None:
        return out
    minutes = tournament_options.clean(match.tournament.options)['match_interval_minutes']
    window = timedelta(minutes=minutes)
    others = (BracketMatch.objects
              .filter(tournament_id__in=linked_tournament_ids(match.tournament_id),
                      tournament__deleted_at__isnull=True,
                      status__in=OPEN,
                      scheduled_at__gt=when - window,
                      scheduled_at__lt=when + window)
              .exclude(pk=match.pk)
              .select_related('tournament', 'participant_1', 'participant_2')
              .order_by('scheduled_at', 'id'))
    mine = _people(match)
    for other in others:
        row = about(other, other.scheduled_at)
        if station and other.id not in said and other.station.strip().lower() == station:
            out.append({**row, 'kind': 'station', 'person': ''})
        theirs = _people(other)
        for user_id in sorted(set(mine) & set(theirs)):
            out.append({**row, 'kind': 'person', 'person': mine[user_id]})
    return out


# ---------------------------------------------------------------------------
# Stations the organiser sets up (build list B6, inbox 608-3)
# ---------------------------------------------------------------------------
#
# A station used to be a label typed on a match and nothing else. These are the
# stations a tournament actually has. The label on a match stays the one place a
# match says where it is played, and once a tournament has stations that label
# must be one of their names, so nothing that reads it (the clash check above,
# the export, the match room) needs to know stations became a model.

def defined(tournament):
    from .models import TournamentStation
    return list(TournamentStation.objects.filter(tournament=tournament)
                .select_related('house_station__branch__organization')
                .prefetch_related('moderators'))


def rename(station, name):
    """Give a station a new name; its old address keeps working and its matches
    go with it. The caller saves."""
    old = station.name
    if name == old:
        return
    station.name = name
    new_slug = slug_for(station.tournament, name, exclude_id=station.pk)
    if new_slug != station.slug:
        station.previous_slugs = list(dict.fromkeys((station.previous_slugs or []) + [station.slug]))[-10:]
        station.slug = new_slug
    rename_on_matches(station.tournament, old, name)


def slug_for(tournament, name, exclude_id=None):
    """A slug unique inside this tournament. The name decides it (R22)."""
    from django.utils.text import slugify
    from .models import TournamentStation
    base = (slugify(name or '') or 'station')[:52]
    taken = set(TournamentStation.objects.filter(tournament=tournament)
                .exclude(pk=exclude_id).values_list('slug', flat=True))
    slug, n = base, 2
    while slug in taken:
        slug = '%s-%d' % (base, n)
        n += 1
    return slug


def resolve(tournament, key):
    """(station, moved). A station by its slug, or by one it used to have, so a
    link to "station-3" still opens it after it was renamed "Stage left"."""
    from .models import TournamentStation
    key = (key or '').strip().lower()
    rows = TournamentStation.objects.filter(tournament=tournament)
    found = rows.filter(slug=key).first()
    if found is not None:
        return found, False
    for row in rows:
        if key in (row.previous_slugs or []):
            return row, True
    return None, False


def placement_problem(tournament, label):
    """A code when `label` cannot be a station here, else None. A blank label
    always clears; any label is fine while the tournament has no stations."""
    from .models import TournamentStation
    label = (label or '').strip()
    if not label:
        return None
    names = list(TournamentStation.objects.filter(tournament=tournament)
                 .values_list('name', flat=True))
    if names and label not in names:
        return 'UNKNOWN_STATION'
    return None


#: What each refusal of `place` says, and the status it is answered with. One
#: list for the console, a game house and the partner API.
REFUSALS = {
    'MATCH_NOT_OPEN': ('This match is not open.', 409),
    'MATCH_CLASH': ('That puts a person or a station in two matches at once.', 409),
    'UNKNOWN_STATION': ("That is not one of this tournament's stations.", 400),
    'TOURNAMENT_CANCELLED': ('This tournament was cancelled, so nothing more can be done to it.', 409),
    'TOURNAMENT_FINISHED': ('This tournament has finished.', 409),
    'STATION_NOT_WORKING': ('That station is out of order.', 409),
}


def closed(tournament):
    """The code for why no match here can be placed any more, or None. A draft
    is not closed: the organiser sets the room up before publishing."""
    from .bracket_edit import lifecycle_refusal
    code = lifecycle_refusal(tournament)
    return code if code in REFUSALS else None


class PlaceRefused(Exception):
    """Why a match could not be placed: `code`, and the clashes for MATCH_CLASH."""

    def __init__(self, code, clashes=None):
        super().__init__(code)
        self.code = code
        self.clashes = clashes or []


def place(match, station=None, wave=None, allow_clash=False):
    """Set where `match` is played. The one owner of that: the console and the
    partner API both call it, after each has decided who may.

    None leaves a label alone and '' clears it. `allow_clash` may be a callable,
    asked only when there is a clash. Returns the clashes that were kept, or
    raises PlaceRefused.

    Everything is checked under a lock on the tournament, against the match as
    it is stored then, so two writes at once cannot both take one station.
    """
    from .models import Tournament

    with transaction.atomic():
        Tournament.objects.select_for_update().get(pk=match.tournament_id)
        locked = (BracketMatch.objects.select_for_update()
                  .select_related('tournament', 'participant_1', 'participant_2')
                  .get(pk=match.pk))
        if locked.status not in OPEN:
            raise PlaceRefused('MATCH_NOT_OPEN')
        over = closed(locked.tournament)
        if over:
            raise PlaceRefused(over)
        if station is not None and placement_problem(locked.tournament, station):
            raise PlaceRefused('UNKNOWN_STATION')
        if station and station != locked.station:
            from . import house_stations
            if house_stations.out_of_order(locked.tournament, station):
                raise PlaceRefused('STATION_NOT_WORKING')
        found = clashes(locked, station=station)
        if found and not (allow_clash() if callable(allow_clash) else allow_clash):
            raise PlaceRefused('MATCH_CLASH', found)
        changes = {key: value for key, value in (('station', station), ('wave', wave))
                   if value is not None}
        for key, value in changes.items():
            setattr(locked, key, value)
        if changes:
            locked.save(update_fields=list(changes))
    match.refresh_from_db()
    return found


def place_by_key(match, key, allow_clash=False, named=None):
    """`place`, for somebody who may only use the stations the organiser set up,
    never free text: a game house or a venue partner. `key` is a station's name
    or slug, '' to clear; `named(key)` may turn another kind of key into one.

    The name is looked up under the lock `place` takes, so a rename at the same
    moment is either before or after, never between."""
    from .models import Tournament

    with transaction.atomic():
        Tournament.objects.select_for_update().get(pk=match.tournament_id)
        if key and named is not None:
            key = named(key)
        if key:
            names = [row.name for row in defined(match.tournament)]
            if key not in names:
                row = resolve(match.tournament, key)[0] if names else None
                if row is None:
                    raise PlaceRefused('UNKNOWN_STATION')
                key = row.name
        return place(match, station=key, allow_clash=allow_clash)


def clashes_shown(found, readable):
    """The clash list for somebody who may read only the tournaments in
    `readable` (slugs). Any other says only that there is a clash, when, and on
    which station."""
    return [row if row['tournament']['slug'] in readable
            else dict(row, match_id=None, person='', tournament=None) for row in found]


def match_label(m):
    side = {'losers': 'Losers ', 'grand_final': 'Grand final ',
            'placement': 'Placement '}.get(m.bracket_side, '')
    group = f'Group {m.group_number}, ' if m.group_number else ''
    stage = f'{m.stage.label}: ' if m.stage_id and m.stage.label else ''
    words = f'{side}round {m.round_number}, match {m.match_number}'
    return f'{stage}{group}{words[0].upper()}{words[1:]}'


def floor(tournament):
    """The stations and the open matches, with where each is played: what a
    venue partner reads over the API and a game house sees on its floor."""
    from .match_shape import names
    from .match_start import offer

    def sides(m):
        """`participant_1` is what the bracket answers; `_name` is what to show."""
        out = {}
        for side, reg in (('participant_1', m.participant_1), ('participant_2', m.participant_2)):
            name, username = names(reg)
            out[side], out[side + '_name'] = username or name, name
        return out

    matches = (BracketMatch.objects
               .filter(tournament=tournament, status__in=OPEN)
               .select_related('stage', 'tournament', 'participant_1__team', 'participant_1__user',
                               'participant_1__squad', 'participant_2__team',
                               'participant_2__user', 'participant_2__squad')
               .order_by(*BracketMatch.SCHEDULE_ORDER))
    return {
        'stations': [{'slug': s.slug, 'name': s.name, 'consoles': s.consoles,
                      'streamed': s.streamed, **house_fields(s)} for s in defined(tournament)],
        'matches': [{'match_id': m.id, 'label': match_label(m), **sides(m),
                     'status': m.status, 'scheduled_at': m.scheduled_at,
                     'started_at': m.started_at, 'start': offer(m),
                     'station': m.station} for m in matches],
    }


def rename_on_matches(tournament, old, new):
    """A renamed station takes its matches with it."""
    if old and new and old != new:
        BracketMatch.objects.filter(tournament=tournament, station=old).update(station=new)


def board(tournament, station, *, private=False):
    """What a station's phone shows: the match being played, what is next in the
    running order (both sides known first), and the last results here."""
    from . import match_shape
    here = BracketMatch.objects.filter(tournament=tournament, station=station.name) \
        .select_related('tournament', 'participant_1', 'participant_2', 'winner')
    # A reported or disputed match is still this station's until it is
    # settled; each row carries its status so the screen can say which it is.
    playing = list(here.filter(status__in=UNSETTLED).order_by(*BracketMatch.SCHEDULE_ORDER))
    # The match being played now comes before one waiting to be settled.
    playing.sort(key=lambda m: m.status != 'in_progress')
    waiting = list(here.filter(status='scheduled').order_by(*BracketMatch.SCHEDULE_ORDER))
    waiting.sort(key=lambda m: 0 if (m.participant_1_id and m.participant_2_id) else 1)
    done = list(here.filter(status='completed').order_by('-completed_at', '-id')[:5])
    row = station_row(station)
    row.update({
        'now': [match_shape.match_row(m, private=private, staff=private) for m in playing],
        'next': [match_shape.match_row(m, private=private, staff=private) for m in waiting[:6]],
        'results': [match_shape.match_row(m, private=private, staff=private) for m in done],
        'waiting_count': len(waiting),
    })
    return row


def house_fields(station):
    """Whether it can take a match, and whose game house it is, if any."""
    from . import house_stations
    ours = station.house_station if station.house_station_id else None
    return {'working': ours is None or house_stations.is_working(ours),
            'from_house': ours.branch.organization.org_name if ours else None}


def station_row(station):
    return {
        'slug': station.slug,
        'name': station.name,
        'consoles': station.consoles,
        'streamed': station.streamed,
        'position': station.position,
        'note': station.note,
        'moderators': [{'username': u.username} for u in station.moderators.all()],
        **house_fields(station),
    }
