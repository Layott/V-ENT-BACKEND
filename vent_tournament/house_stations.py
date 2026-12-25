"""The branches and stations of a game house (inbox 757).

The house owns this list; this is the only module that writes `HouseBranch`,
`HouseStation` and the ties from a tournament's stations to them. Its connected
system replaces the whole list (`replace`); with no system connected it is
edited by hand. Either way a change follows into every tournament that is not
over. A tournament never writes back.
"""
import unicodedata

from django.db import IntegrityError, transaction
from django.utils import timezone

from vent_auth import inputs
from vent_auth.models import Organization

from . import stations
from .models import (BracketMatch, HouseBranch, HouseStation, Tournament, TournamentHouse,
                     TournamentStation)

MAX_BRANCHES = 50
MAX_STATIONS = 300
KINDS = [key for key, _ in HouseStation.KINDS]

#: code: (what it says, the status it is answered with)
REFUSALS = {
    'HOUSE_KEPT_BY_SYSTEM': ('Your system keeps this list. Change it there, or disconnect it.', 409),
    'HOUSE_NOT_ACCEPTED': ('The game house has not accepted this tournament yet.', 409),
    'BRANCH_NOT_FOUND': ('No such branch.', 404),
    'HOUSE_STATION_NOT_FOUND': ('No such station in this game house.', 404),
    'HOUSE_STATION_NAME_TAKEN': ('This branch already has a station with that name.', 409),
    'BRANCH_NAME_TAKEN': ('This game house already has a branch with that name.', 409),
    'TOO_MANY_HOUSE_STATIONS': ('A game house can have at most %d stations.' % MAX_STATIONS, 400),
    'TOO_MANY_STATIONS': ('A tournament can have at most %d stations.' % stations.MAX_PER_TOURNAMENT, 400),
    'TOO_MANY_BRANCHES': ('A game house can have at most %d branches.' % MAX_BRANCHES, 400),
    'BAD_STRUCTURE': ('The list could not be read.', 400),
}


class HouseRefused(Exception):
    def __init__(self, code, problems=None):
        super().__init__(code)
        self.code = code
        self.problems = problems


def is_working(row):
    return row.working and row.removed_at is None and row.branch.removed_at is None


def branches(org):
    return list(HouseBranch.objects.filter(organization=org, removed_at__isnull=True))


def _live_stations(org):
    return HouseStation.objects.filter(branch__organization=org, removed_at__isnull=True,
                                       branch__removed_at__isnull=True).select_related('branch')


def station_row(row):
    return {'ref': row.ref, 'name': row.name, 'kind': row.kind, 'consoles': row.consoles,
            'players': row.players, 'working': row.working, 'id': row.external_id or None}


def structure(org):
    mine = {}
    for row in _live_stations(org):
        mine.setdefault(row.branch_id, []).append(station_row(row))
    return {'branches': [{'ref': b.ref, 'id': b.external_id or None, 'name': b.name,
                          'location': b.location, 'stations': mine.get(b.id, [])}
                         for b in branches(org)]}


# -- reading what was sent ---------------------------------------------------

def _object(data):
    """A number or a list sent as the whole body is refused before it is read."""
    if not hasattr(data, 'keys'):
        raise inputs.BadInput('body', 'not an object')


def _branch_fields(data, partial=False):
    _object(data)
    out = {}
    if not partial or 'name' in data:
        out['name'] = inputs.read_text(data, 'name', max_length=80, required=True)
    if not partial or 'location' in data:
        out['location'] = inputs.read_text(data, 'location', max_length=120)
    return out


def _station_fields(data, partial=False):
    _object(data)
    out = {}
    if not partial or 'name' in data:
        out['name'] = inputs.read_text(data, 'name', max_length=40, required=True)
    if not partial or 'kind' in data:
        out['kind'] = inputs.read_choice(data, 'kind', KINDS, default='console')
    if not partial or 'consoles' in data:
        out['consoles'] = inputs.read_int(data, 'consoles', minimum=1, maximum=2, default=1)
    if not partial or 'players' in data:
        out['players'] = inputs.read_int(data, 'players', minimum=1, maximum=64,
                                         default=out.get('consoles', 1))
    if not partial or 'working' in data:
        out['working'] = inputs.read_bool(data, 'working', default=True)
    return out


def _fold(name):
    """How MySQL's collation reads a name, no case and no accents, for names
    that are not stored yet."""
    return ''.join(c for c in unicodedata.normalize('NFKD', name)
                   if not unicodedata.combining(c)).casefold()


def _read_structure(data):
    """[(branch fields, [station fields])], or HouseRefused. All or nothing."""
    problems = []

    def read(item, path, fields):
        if not hasattr(item, 'keys'):
            problems.append({'path': path, 'problem': 'not an object'})
            return None
        try:
            return dict(fields(item), external_id=inputs.read_text(
                item, 'id', max_length=80, required=True))
        except inputs.BadInput as exc:
            problems.append({'path': '%s.%s' % (path, exc.field), 'problem': exc.reason})
            return None

    def unique(row, path, key, seen, what):
        value = _fold(row[key]) if key == 'name' else row[key]
        if value in seen:
            problems.append({'path': '%s.%s' % (path, 'id' if key == 'external_id' else key),
                             'problem': 'duplicate %s' % what})
        seen.add(value)

    listed = data.get('branches') if hasattr(data, 'keys') else None
    if not isinstance(listed, list):
        raise HouseRefused('BAD_STRUCTURE', [{'path': 'branches', 'problem': 'not a list'}])
    if len(listed) > MAX_BRANCHES:
        raise HouseRefused('TOO_MANY_BRANCHES')
    inside = [item.get('stations', []) if hasattr(item, 'keys') else [] for item in listed]
    if sum(len(rows) for rows in inside if isinstance(rows, list)) > MAX_STATIONS:
        raise HouseRefused('TOO_MANY_HOUSE_STATIONS')

    out, branch_ids, branch_names, ids = [], set(), set(), set()
    for i, (item, rows) in enumerate(zip(listed, inside)):
        path = 'branches[%d]' % i
        branch = read(item, path, _branch_fields)
        if branch is None:
            continue
        unique(branch, path, 'external_id', branch_ids, 'id')
        unique(branch, path, 'name', branch_names, 'name')
        if not isinstance(rows, list):
            problems.append({'path': path + '.stations', 'problem': 'not a list'})
            continue
        found, names = [], set()
        for j, raw in enumerate(rows):
            at = '%s.stations[%d]' % (path, j)
            station = read(raw, at, _station_fields)
            if station is None:
                continue
            unique(station, at, 'external_id', ids, 'id')
            unique(station, at, 'name', names, 'name')
            found.append(station)
        out.append((branch, found))
    if problems:
        raise HouseRefused('BAD_STRUCTURE', problems[:50])
    return out


# -- writing -----------------------------------------------------------------

def _lock(org):
    """Every change to a house's list and ties takes this first, then a tournament."""
    return Organization.objects.select_for_update().get(pk=org.pk)


def _match(existing, named_in, wanted, used):
    """The row a sent item is: by its id anywhere in the house (a removed one
    comes back), else a live hand-made one of the same name in `named_in`."""
    by_id = sorted((row for row in existing
                    if row.pk not in used and row.external_id == wanted['external_id']),
                   key=lambda row: row.removed_at is not None)
    if by_id:
        return by_id[0]
    return (named_in.filter(external_id='', removed_at__isnull=True, name__iexact=wanted['name'])
            .exclude(pk__in=used).first())


def replace(org, data):
    """The house's system sends its whole list. What is left out is removed."""
    wanted = _read_structure(data)
    now = timezone.now()
    with transaction.atomic():
        _lock(org)
        mine = HouseBranch.objects.filter(organization=org)
        old_branches = list(mine)
        old_stations = list(HouseStation.objects.filter(branch__organization=org))
        kept_branches, kept_stations, renamed = set(), set(), []
        for position, (fields, rows) in enumerate(wanted):
            branch = (_match(old_branches, mine, fields, kept_branches)
                      or HouseBranch(organization=org))
            new_name = branch.pk is not None and branch.name != fields['name']
            for key, value in fields.items():
                setattr(branch, key, value)
            branch.position, branch.removed_at = position, None
            branch.save()
            kept_branches.add(branch.pk)
            for place, sent in enumerate(rows):
                station = (_match(old_stations, HouseStation.objects.filter(branch=branch),
                                  sent, kept_stations)
                           or HouseStation(branch=branch))
                if station.pk is not None and (
                        new_name or station.branch_id != branch.pk
                        or station.name != sent['name'] or station.consoles != sent['consoles']):
                    renamed.append(station.pk)
                station.branch = branch
                for key, value in sent.items():
                    setattr(station, key, value)
                station.position, station.removed_at = place, None
                station.save()
                kept_stations.add(station.pk)
        (HouseStation.objects.filter(branch__organization=org, removed_at__isnull=True)
         .exclude(pk__in=kept_stations).update(removed_at=now))
        (HouseBranch.objects.filter(organization=org, removed_at__isnull=True)
         .exclude(pk__in=kept_branches).update(removed_at=now))
        _follow(renamed)
        _floors_changed(org)


def _by_hand(org):
    """Lock the house, and refuse while its system keeps the list."""
    from vent_partners import house_links

    _lock(org)
    if house_links.connected(org):
        raise HouseRefused('HOUSE_KEPT_BY_SYSTEM')


def _branch(org, ref):
    row = HouseBranch.objects.filter(organization=org, ref=ref, removed_at__isnull=True).first()
    if row is None:
        raise HouseRefused('BRANCH_NOT_FOUND')
    return row


def _station(org, ref):
    row = _live_stations(org).filter(ref=ref).first()
    if row is None:
        raise HouseRefused('HOUSE_STATION_NOT_FOUND')
    return row


def _name_free(rows, name, own, code):
    """`rows` is a queryset: the database says what counts as the same name."""
    if rows.filter(name__iexact=name).exclude(pk=own).exists():
        raise HouseRefused(code)


def add_branch(org, data):
    fields = _branch_fields(data)
    with transaction.atomic():
        _by_hand(org)
        live = HouseBranch.objects.filter(organization=org, removed_at__isnull=True)
        if live.count() >= MAX_BRANCHES:
            raise HouseRefused('TOO_MANY_BRANCHES')
        _name_free(live, fields['name'], None, 'BRANCH_NAME_TAKEN')
        HouseBranch.objects.create(organization=org, position=live.count(), **fields)


def edit_branch(org, ref, data):
    fields = _branch_fields(data, partial=True)
    with transaction.atomic():
        _by_hand(org)
        row = _branch(org, ref)
        renamed = 'name' in fields and fields['name'] != row.name
        if renamed:
            _name_free(HouseBranch.objects.filter(organization=org, removed_at__isnull=True),
                       fields['name'], row.pk, 'BRANCH_NAME_TAKEN')
        for key, value in fields.items():
            setattr(row, key, value)
        row.save()
        if renamed:
            _follow(list(row.stations.filter(removed_at__isnull=True).values_list('pk', flat=True)))


def remove_branch(org, ref):
    with transaction.atomic():
        _by_hand(org)
        row = _branch(org, ref)
        now = timezone.now()
        row.stations.filter(removed_at__isnull=True).update(removed_at=now)
        row.removed_at = now
        row.save(update_fields=['removed_at'])
        _floors_changed(org)


def add_station(org, branch_ref, data):
    fields = _station_fields(data)
    with transaction.atomic():
        _by_hand(org)
        branch = _branch(org, branch_ref)
        if _live_stations(org).count() >= MAX_STATIONS:
            raise HouseRefused('TOO_MANY_HOUSE_STATIONS')
        here = branch.stations.filter(removed_at__isnull=True)
        _name_free(here, fields['name'], None, 'HOUSE_STATION_NAME_TAKEN')
        HouseStation.objects.create(branch=branch, position=here.count(), **fields)


def edit_station(org, ref, data):
    fields = _station_fields(data, partial=True)
    with transaction.atomic():
        _by_hand(org)
        row = _station(org, ref)
        follow = any(key in fields and fields[key] != getattr(row, key)
                     for key in ('name', 'consoles'))
        if 'name' in fields:
            _name_free(row.branch.stations.filter(removed_at__isnull=True), fields['name'],
                       row.pk, 'HOUSE_STATION_NAME_TAKEN')
        for key, value in fields.items():
            setattr(row, key, value)
        row.save()
        if follow:
            _follow([row.pk])
        _floors_changed(org)


def remove_station(org, ref):
    with transaction.atomic():
        _by_hand(org)
        row = _station(org, ref)
        row.removed_at = timezone.now()
        row.save(update_fields=['removed_at'])
        _floors_changed(org)


def forget_ids(org):
    """A disconnected system's ids mean nothing any more: the list is hand-made
    again, so the next system adopts it by name."""
    HouseBranch.objects.filter(organization=org).update(external_id='')
    HouseStation.objects.filter(branch__organization=org).update(external_id='')


# -- in tournaments -----------------------------------------------------------

def _with_branch(station):
    return '%s, %s' % (station.name, station.branch.name)


def _free_name(tournament, station, own=None):
    """"PS5 1", then "PS5 1, <branch>", then that numbered; 40 letters at most."""
    others = TournamentStation.objects.filter(tournament=tournament).exclude(pk=own)

    def taken(name):
        return others.filter(name__iexact=name).exists()

    with_branch = _with_branch(station)
    for name in (station.name[:40], with_branch[:40].rstrip()):
        if not taken(name):
            return name
    n = 2
    while True:
        suffix = ' %d' % n
        name = with_branch[:40 - len(suffix)].rstrip() + suffix
        if not taken(name):
            return name
        n += 1


def _follow(station_ids):
    """Carry new names and consoles into every tournament that is not over."""
    if not station_ids:
        return
    tied = list(TournamentStation.objects.filter(house_station_id__in=station_ids,
                                                 tournament__deleted_at__isnull=True)
                .order_by('tournament_id', 'position', 'id').values_list('pk', flat=True))
    # Twice: a second pass gives a station the name another has just let go.
    for pk in tied + tied:
        row = (TournamentStation.objects.select_related('house_station__branch')
               .filter(pk=pk, house_station__isnull=False).first())
        if row is None:
            continue
        tournament = Tournament.objects.select_for_update().get(pk=row.tournament_id)
        if stations.closed(tournament):
            continue
        row.tournament = tournament
        name = _free_name(tournament, row.house_station, own=row.pk)
        if name == row.name and row.consoles == row.house_station.consoles:
            continue
        stations.rename(row, name)
        row.consoles = row.house_station.consoles
        row.save()


def _floors_changed(org):
    """Out of order and removed change nothing on a tournament's own rows, so
    say which tournaments look different."""
    from vent_partners import house_links

    for tournament_id in (TournamentStation.objects.filter(house_station__branch__organization=org)
                          .values_list('tournament_id', flat=True).distinct()):
        house_links.touched(tournament_id)


def _take_over(tournament, picked):
    """An untied station here with the name becomes the house's one, so taking a
    house back and adding it again leaves the same list. Returns the picked ones
    that still have to be made."""
    untied = TournamentStation.objects.filter(tournament=tournament, house_station__isnull=True)
    left = list(picked)
    # "PS5 1, Yaba" first: it says which branch's it was.
    for suffixed in (True, False):
        for station in list(left):
            name = _with_branch(station)[:40].rstrip() if suffixed else station.name[:40]
            row = untied.filter(name__iexact=name).first()
            if row is None:
                continue
            row.tournament = tournament
            stations.rename(row, name)
            row.house_station, row.consoles = station, station.consoles
            row.save()
            left.remove(station)
    return left


def add_to_tournament(tournament, row_ref, refs):
    """The organiser picks some of an accepted house's stations. Returns False
    when that house is not on this tournament."""
    # Read before the transaction: a read inside it, ahead of the lock, would
    # fix what the rest of it sees (MySQL) and let two presses both add one.
    row = (TournamentHouse.objects.select_related('organization')
           .filter(tournament=tournament, ref=row_ref, ended_at__isnull=True).first())
    if row is None:
        return False
    try:
        _add_picked(tournament, row, refs)
    except IntegrityError:
        # Somebody typed the same station in at the same moment.
        raise HouseRefused('HOUSE_STATION_NAME_TAKEN')
    return True


def _add_picked(tournament, row, refs):
    with transaction.atomic():
        _lock(row.organization)
        Tournament.objects.select_for_update().get(pk=tournament.pk)
        if not (TournamentHouse.objects.select_for_update()
                .filter(pk=row.pk, ended_at__isnull=True, accepted_at__isnull=False,
                        organization__org_type=Organization.GAME_HOUSE).exists()):
            raise HouseRefused('HOUSE_NOT_ACCEPTED')
        found = {s.ref: s for s in _live_stations(row.organization).filter(ref__in=refs, working=True)}
        if any(ref not in found for ref in refs):
            raise HouseRefused('HOUSE_STATION_NOT_FOUND')
        here = TournamentStation.objects.filter(tournament=tournament)
        already = set(here.values_list('house_station_id', flat=True))
        new = _take_over(tournament, [found[ref] for ref in dict.fromkeys(refs)
                                      if found[ref].pk not in already])
        count = here.count()
        if count + len(new) > stations.MAX_PER_TOURNAMENT:
            raise HouseRefused('TOO_MANY_STATIONS')
        for place, station in enumerate(new, start=count + 1):
            name = _free_name(tournament, station)
            TournamentStation.objects.create(
                tournament=tournament, name=name, slug=stations.slug_for(tournament, name),
                consoles=station.consoles, position=place, house_station=station)


def untie(tournament, org):
    """The house no longer hosts. A station of its that a match points at stays
    as the tournament's own; the others go with the house."""
    Tournament.objects.select_for_update().get(pk=tournament.pk)
    matches = BracketMatch.objects.filter(tournament=tournament)
    for row in TournamentStation.objects.filter(tournament=tournament,
                                                house_station__branch__organization=org):
        if matches.filter(station__iexact=row.name).exists():
            row.house_station = None
            row.save(update_fields=['house_station'])
        else:
            row.delete()


def out_of_order(tournament, name):
    """Whether the station of that name here is a house's one that is broken or gone."""
    row = (TournamentStation.objects.select_related('house_station__branch')
           .filter(tournament=tournament, name=name, house_station__isnull=False).first())
    return row is not None and not is_working(row.house_station)


def name_for_external_id(tournament, org, key):
    """The tournament station that is this house's station `key`, or None."""
    rows = TournamentStation.objects.filter(
        tournament=tournament, house_station__branch__organization=org,
        house_station__external_id=key).values_list('name', 'house_station__external_id')
    names = [name for name, external_id in rows if external_id == key]
    return names[0] if key and len(names) == 1 else None


def is_house_id(org, key):
    """Whether `key` is the house's system's id for one of its stations."""
    return bool(key) and key in _live_stations(org).filter(
        external_id=key).values_list('external_id', flat=True)
