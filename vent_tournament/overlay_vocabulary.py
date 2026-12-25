"""What an overlay can show. The one place that lists it (inbox 715).

The prompt a designer copies, the upload audit, the wiring picker, the "What it
can show" list and the tests all ask this module. A name is a dotted path the
overlay runtime (`static/overlay-runtime.js`) resolves against the feed, for
example `match.home.name`. `tests_overlay_match_rule.py` resolves every name
and every row field against a real feed, so a name the feed does not send fails
there rather than on air.

`<n>` in a name stands for a number counted from 0 (a place, a group, a
knockout round); `<name>` stands for a studio asset's own name.
"""
import re

TOURNAMENT = 'tournament'
EVENT = 'event'

MATCH_GROUP = 'The match this link shows'
NEXT_GROUP = 'The match after it'
LAST_GROUP = 'The last match finished'
CLOCK_GROUP = 'Clock'
TOURNAMENT_GROUP = 'Tournament'
TEAM_GROUP = 'The team this link points at'
CHAMPION_GROUP = 'Champion and MVP'
PLACES_GROUP = 'Final places'
MEDIA_GROUP = 'Studio pictures'
EVENT_GROUP = 'Event'
LISTS_GROUP = 'Lists and tables'

#: The order the wiring picker shows the groups in.
GROUPS = (MATCH_GROUP, NEXT_GROUP, LAST_GROUP, CLOCK_GROUP, TOURNAMENT_GROUP, TEAM_GROUP,
          CHAMPION_GROUP, PLACES_GROUP, LISTS_GROUP)

#: How far a wired name may count: places, groups (A to Z), knockout rounds.
MOST_PLACES, MOST_GROUPS, MOST_ROUNDS = 64, 26, 12

#: A wiring-only name: words the organiser typed for one text element, kept in
#: the binding itself. No feed sends it, so it is never in the prompt, the
#: "What it can show" list or `accepted()`.
OWN_WORDS, OWN_WORDS_MAX = 'own.words', 200
OWN_WORDS_ENTRY = {'key': OWN_WORDS, 'label': 'Write my own words', 'kind': 'text', 'group': ''}

#: The raw instants a script reads. Still accepted in a saved wiring and in a
#: file, no longer offered: a design prints `starts_time` and `starts_date`.
RAW_NAMES = {TOURNAMENT: ('tournament.starts_at',), EVENT: ('event.starts_at',)}
RAW_ROW_FIELDS = {'programme': ('starts_at', 'ends_at')}


def _e(group, key, label, detail, kind='text'):
    return {'group': group, 'key': key, 'label': label, 'detail': detail, 'kind': kind}


#: A side's group stage numbers, `match.home.record.<key>`.
RECORD_FIELDS = (('played', 'matches played'), ('won', 'matches won'),
                 ('drawn', 'matches drawn'), ('lost', 'matches lost'),
                 ('goals_for', 'goals scored'), ('goals_against', 'goals conceded'),
                 ('goal_difference', 'goal difference'), ('points', 'points'))
RECORD_KEYS = tuple(key for key, _label in RECORD_FIELDS)


def _match_names():
    out = []
    for side, word in (('home', 'Home'), ('away', 'Away')):
        base = 'match.%s.' % side
        low = side
        out += [
            _e(MATCH_GROUP, base + 'name', '%s player or team name' % word,
               'who is on the %s side' % low),
            _e(MATCH_GROUP, base + 'shown', '%s name or where they come from' % word,
               'the name, or "Winner of round 1, match 2" while nobody is there yet'),
            _e(MATCH_GROUP, base + 'score', '%s score' % word, 'their score'),
            _e(MATCH_GROUP, base + 'score_now', '%s score once it starts' % word,
               'their score, empty until the match starts'),
            _e(MATCH_GROUP, base + 'logo', '%s picture (player photo, or team logo in team games)' % word,
               'their picture or logo, on an img', 'picture'),
            _e(MATCH_GROUP, base + 'tag', '%s short name' % word, 'their short tag'),
            _e(MATCH_GROUP, base + 'penalties', '%s penalties' % word, 'their penalty score'),
            _e(MATCH_GROUP, base + 'half_time', '%s half-time score' % word,
               'their score at half time, empty until it is in'),
        ]
        for key, label in RECORD_FIELDS:
            out.append(_e(MATCH_GROUP, base + 'record.' + key, '%s group %s' % (word, label),
                          'their group stage %s' % label))
        out += [
            _e(MATCH_GROUP, base + 'place', '%s place in their group' % word, 'where they finished in their group'),
            _e(MATCH_GROUP, base + 'group_name', '%s group' % word, 'which group they came from'),
        ]
    for key, label, detail in (
            ('round_label', 'Round (Final, Third place, Semi-finals, ...)', 'which round it is, in words'),
            ('stage_label', 'Stage name', 'the name of the stage it belongs to'),
            ('group_name', 'Group', 'which group, for a group match'),
            ('round_number', 'Round number', 'the round as a number'),
            ('match_number', 'Match number', 'the match as a number'),
            ('station', 'Station', 'where it is being played'),
            ('status', 'Match status', 'scheduled, in_progress or completed'),
            ('state', 'Next, Live or Full time', 'where the match is, in words'),
            ('note', 'Walkover or nobody turned up', 'how it ended when nobody played it, else empty'),
            ('is_final', 'Is it the final', 'true when it is the final, for data-vent-show'),
            ('is_third_place', 'Is it for third place',
             'true when it is the third place match, for data-vent-show')):
        out.append(_e(MATCH_GROUP, 'match.' + key, label, detail))
    for side, word in (('home', 'home'), ('away', 'away')):
        out += [
            _e(NEXT_GROUP, 'next.%s.name' % side, 'Next match, %s player or team name' % word,
               'who is on the %s side next' % word),
            _e(NEXT_GROUP, 'next.%s.shown' % side, 'Next match, %s name or where they come from' % word,
               'the name, or "Winner of round 1, match 2" while nobody is there yet'),
            _e(NEXT_GROUP, 'next.%s.tag' % side, 'Next match, %s short name' % word, 'their short tag'),
            _e(NEXT_GROUP, 'next.%s.logo' % side, 'Next match, %s picture' % word,
               'their picture or logo, on an img', 'picture'),
        ]
    out += [
        _e(NEXT_GROUP, 'next.round_label', 'Next match round', 'which round the next match is'),
        _e(NEXT_GROUP, 'next.station', 'Next match station', 'where the next match is played'),
    ]
    for side, word in (('home', 'home'), ('away', 'away')):
        base = 'last.%s.' % side
        out += [
            _e(LAST_GROUP, base + 'name', 'Last result, %s player or team name' % word,
               'who was on the %s side of the match that just finished' % word),
            _e(LAST_GROUP, base + 'score', 'Last result, %s score' % word, 'their final score'),
            _e(LAST_GROUP, base + 'penalties', 'Last result, %s penalties' % word, 'their penalty score'),
            _e(LAST_GROUP, base + 'tag', 'Last result, %s short name' % word, 'their short tag'),
            _e(LAST_GROUP, base + 'logo', 'Last result, %s picture' % word,
               'their picture or logo, on an img', 'picture'),
        ]
    out.append(_e(LAST_GROUP, 'last.round_label', 'Last result round', 'which round the last result was in'))
    return out


def _tournament_names():
    """Every single value a tournament overlay can carry."""
    t = TOURNAMENT_GROUP
    out = [
        _e(t, 'tournament.title', 'Tournament name', 'the tournament title'),
        _e(t, 'tournament.game', 'Game', 'which game it is'),
        _e(t, 'tournament.logo', 'Tournament logo', 'the tournament logo, on an img', 'picture'),
        _e(t, 'tournament.banner', 'Tournament banner', 'the tournament banner, on an img', 'picture'),
        _e(t, 'tournament.prize_pool', 'Prize pool', 'the prize pool as announced'),
        _e(t, 'tournament.venue', 'Venue', 'where it is played'),
        _e(t, 'tournament.starts_time', 'Start time', 'the time it starts, like 19:30'),
        _e(t, 'tournament.starts_date', 'Start date', 'the day it starts, like Thu 24 Dec'),
    ]
    out += _match_names()
    out += [
        _e(CLOCK_GROUP, 'clock.text', 'Clock (minutes:seconds)',
           'the clock the operator runs, minutes and seconds, ticking'),
        _e(CLOCK_GROUP, 'clock.label', 'Clock label', 'what the clock is counting'),
    ]
    g = TEAM_GROUP
    out += [
        _e(g, 'team.tag', 'Team short name', 'the short tag of the team this overlay is pointed at'),
        _e(g, 'team.name', 'Team name', 'that team'),
        _e(g, 'team.logo', 'Team logo', 'that team logo, on an img', 'picture'),
        _e(g, 'team.place', 'Team place', 'where they are in the table'),
        _e(g, 'team.played', 'Team matches played', 'matches they have played'),
        _e(g, 'team.won', 'Team matches won', 'matches won'),
        _e(g, 'team.lost', 'Team matches lost', 'matches lost'),
        _e(g, 'team.points_for', 'Team points scored', 'points scored'),
        _e(g, 'team.points_against', 'Team points conceded', 'points conceded'),
        _e(g, 'player.ign', 'First player name', 'the first player in that team'),
        _e(g, 'player.id', 'First player id', 'their in-game id'),
        _e(g, 'player.img', 'First player picture', 'their picture, on an img', 'picture'),
        _e(g, 'player.represents', 'First player club',
           'the club that player actually plays for, when the side is a squad '
           'assembled for this tournament rather than a club'),
    ]
    c = CHAMPION_GROUP
    out += [
        _e(c, 'knockout.champion.name', 'Champion name', 'who won'),
        _e(c, 'knockout.champion.logo', 'Champion picture', 'their picture, on an img', 'picture'),
        _e(c, 'knockout.champion.tag', 'Champion short name', 'their short tag'),
        _e(c, 'knockout.mvp.name', 'MVP name', 'the player the organiser named'),
        _e(c, 'knockout.mvp.logo', 'MVP picture', 'their picture, on an img', 'picture'),
        _e(c, 'knockout.mvp.note', 'MVP, why', 'why they were named'),
    ]
    p = PLACES_GROUP
    out += [
        _e(p, 'knockout.places.<n>.name', 'Place name', 'who finished in that place, counted from 0'),
        _e(p, 'knockout.places.<n>.logo', 'Place picture', 'their picture, on an img', 'picture'),
        _e(p, 'knockout.places.<n>.prize', 'Place prize', 'the prize amount'),
        _e(p, 'knockout.places.<n>.prize_label', 'Place prize with currency', 'the prize as announced'),
    ]
    out.append(_e(MEDIA_GROUP, 'asset.<name>', 'Studio picture or clip',
                  'a picture or clip uploaded to the studio, on an img or a video. '
                  'The organiser types the name when they upload it, so write '
                  'asset.hero and whatever they call hero appears there'))
    return out


def _fields(*rows):
    return [{'key': k, 'label': label, 'kind': kind} for k, label, kind in rows]


def _text(*pairs):
    return _fields(*[(k, label, 'text') for k, label in pairs])


_TABLE_ROW = _fields(
    ('place', 'Place', 'text'), ('tag', 'Short name', 'text'), ('name', 'Name', 'text'),
    ('logo', 'Logo', 'picture'), ('played', 'Played', 'text'), ('won', 'Won', 'text'),
    ('lost', 'Lost', 'text'), ('points_for', 'Points scored', 'text'),
    ('points_against', 'Points conceded', 'text'))

_PEOPLE_ROW = _fields(
    ('ign', 'Player name', 'text'), ('id', 'In-game id', 'text'), ('img', 'Picture', 'picture'),
    ('pictures', 'All their pictures', 'text'), ('represents', 'Club', 'text'),
    ('represents_logo', 'Club logo', 'picture'), ('is_captain', 'Captain', 'text'),
    ('record', 'Record', 'text'))

_ASSET_ROW = _text(('id', 'Id'), ('name', 'Name'), ('kind', 'Kind'), ('url', 'File'),
                   ('slot', 'Studio name'), ('team_tag', 'Team'), ('player', 'Player'))


def _side_fields(*keys):
    words = {'name': 'name', 'logo': 'picture', 'score': 'score', 'penalties': 'penalties'}
    return [('%s.%s' % (side, k), '%s %s' % (side.capitalize(), words[k]),
             'picture' if k == 'logo' else 'text')
            for side in ('home', 'away') for k in keys]


def _list(key, label, detail, fields):
    return {'group': LISTS_GROUP, 'key': key, 'label': label, 'detail': detail,
            'kind': 'list', 'fields': fields}


#: How a match of the knockout block ended, and what each side reads as.
_OUTCOME = (('winner', 'Who won, home or away', 'text'),
            ('note', 'Bye, walkover or nobody turned up', 'text'),
            ('home.shown', 'Home name, or where they come from', 'text'),
            ('away.shown', 'Away name, or where they come from', 'text'))

TOURNAMENT_LISTS = [
    # `standings` stays first: the prompt draws its row example from it.
    _list('standings', 'The table, best record first, one row each',
          'the table, best record first', _TABLE_ROW),
    _list('teams', 'Everybody entered, one row each',
          'everybody in the tournament, same fields as standings', _TABLE_ROW),
    _list('players', 'The roster of the team, one player each',
          'the roster of the team this overlay is pointed at', _PEOPLE_ROW),
    _list('live', 'Matches playing and next, one row each', 'matches in progress right now',
          _text(('round', 'Round'), ('round_label', 'Round name'), ('group_name', 'Group'),
                ('match', 'Match number'), ('status', 'Status'),
                ('home', 'Home name'), ('away', 'Away name'), ('score', 'Score'),
                ('score_now', 'Score once it starts'), ('penalties', 'Penalties'),
                ('winner', 'Who won, home or away'), ('note', 'Walkover or nobody turned up'),
                ('state', 'Live, Next or Full time'),
                ('home_shown', 'Home name, or where they come from'),
                ('away_shown', 'Away name, or where they come from'))),
    _list('sponsors', 'Sponsors, one each', 'the people who paid for the banners',
          _fields(('name', 'Name', 'text'), ('logo', 'Logo', 'picture'), ('website', 'Website', 'text'))),
    _list('assets', 'Studio pictures and clips, one each',
          'everything uploaded to this studio, newest first', _ASSET_ROW),
    _list('lineups', 'Picked squads, one player each',
          'the EAFC squads players picked, one row per player',
          _text(('player', 'Player'), ('formation', 'Formation'), ('complete', 'Complete'))),
    _list('slots', 'Squad cards, one each',
          'inside a lineup: the cards, the eleven first then the bench',
          _fields(('slot_index', 'Slot', 'text'), ('position', 'Position', 'text'),
                  ('name', 'Name', 'text'), ('rating', 'Rating', 'text'), ('club', 'Club', 'text'),
                  ('nation', 'Nation', 'text'), ('item_type', 'Card type', 'text'),
                  ('image_url', 'Picture', 'picture'), ('frame_url', 'Card frame', 'picture'))),
    _list('groups', 'The groups, one block each',
          'every group; inside it, a repeat over rows draws its table',
          _text(('name', 'Group name'), ('group_number', 'Group number'))
          + _fields(('finished', 'Whether every match is in', 'text'), ('rows', 'Its table', 'list'))),
    _list('groups.<n>.rows', 'Group table, one row each', 'one group table, counted from 0',
          _fields(('place', 'Place', 'text'), ('name', 'Name', 'text'), ('tag', 'Short name', 'text'),
                  ('logo', 'Logo', 'picture'), ('played', 'Played', 'text'), ('won', 'Won', 'text'),
                  ('drawn', 'Drawn', 'text'), ('lost', 'Lost', 'text'),
                  ('goals_for', 'Goals scored', 'text'), ('goals_against', 'Goals conceded', 'text'),
                  ('goal_difference', 'Goal difference', 'text'), ('points', 'Points', 'text'),
                  ('qualifying', 'In a qualifying place now', 'text'),
                  ('qualified', 'Gone through', 'text'))),
    _list('battle_royale.rows', 'Battle royale table, one row each',
          'the battle royale points table, best first',
          _fields(('rank', 'Place', 'text'), ('name', 'Name', 'text'), ('logo', 'Picture', 'picture'),
                  ('lobby', 'Lobby', 'text'), ('maps_played', 'Matches played', 'text'),
                  ('booyahs', 'Matches won', 'text'), ('kills', 'Kills', 'text'),
                  ('placement_points', 'Points for placing', 'text'),
                  ('kill_points', 'Points for kills', 'text'),
                  ('other_points', 'Bonus, penalty and carried points', 'text'),
                  ('points', 'Points', 'text'), ('score', 'What the table ranks by', 'text'))),
    _list('knockout.rounds', 'The knockout rounds, one block each',
          'the knockout by round; inside it, a repeat over matches draws them',
          _text(('label', 'Round name'), ('round', 'Round number'))
          + _fields(('matches', 'Its matches', 'list'))),
    _list('knockout.rounds.<n>.matches', 'Knockout round, one match each',
          'the matches of one knockout round, counted from 0',
          _fields(*_side_fields('name', 'logo', 'score', 'penalties'),
                  ('round_label', 'Round', 'text'), ('is_third_place', 'Third place match', 'text'),
                  ('status', 'Status', 'text'), ('station', 'Station', 'text'), *_OUTCOME)),
    _list('knockout.lower_rounds', 'The losers bracket rounds, one block each',
          'the losers bracket of a double elimination by round; inside it, a repeat over matches',
          _text(('label', 'Round name'), ('round', 'Round number'))
          + _fields(('matches', 'Its matches', 'list'))),
    _list('knockout.lower_rounds.<n>.matches', 'Losers bracket round, one match each',
          'the matches of one losers bracket round, counted from 0',
          _fields(*_side_fields('name', 'logo', 'score', 'penalties'),
                  ('round_label', 'Round', 'text'),
                  ('status', 'Status', 'text'), ('station', 'Station', 'text'), *_OUTCOME)),
    _list('knockout.places', 'The places, one row each', 'the final places with their prizes',
          _fields(('place', 'Place', 'text'), ('name', 'Name', 'text'), ('logo', 'Picture', 'picture'),
                  ('prize_label', 'Prize with currency', 'text'), ('prize', 'Prize', 'text'),
                  ('prize_shared', 'Prize shared with others on this place', 'text'),
                  ('tag', 'Short name', 'text'), ('qualified', 'Goes through', 'text'))),
    _list('knockout.results_today', "Today's results, one row each", "today's results, newest first",
          _fields(*_side_fields('name', 'logo', 'score', 'penalties'),
                  ('round', 'Round number', 'text'), ('round_label', 'Round', 'text'),
                  ('group_name', 'Group', 'text'),
                  ('station', 'Station', 'text'), *_OUTCOME)),
    _list('knockout.results', 'Every result, one row each', 'every result of the tournament, newest first',
          _fields(*_side_fields('name', 'logo', 'score', 'penalties'),
                  ('round', 'Round number', 'text'), ('round_label', 'Round', 'text'),
                  ('group_name', 'Group', 'text'),
                  ('station', 'Station', 'text'), *_OUTCOME)),
    _list('knockout.stations', 'The stations, one row each', 'each station, what is on and what is next',
          _text(('name', 'Station'), ('now.home.name', 'Playing now, home'),
                ('now.away.name', 'Playing now, away'), ('now.home.score', 'Playing now, home score'),
                ('now.away.score', 'Playing now, away score'), ('next.home.name', 'Next, home'),
                ('next.away.name', 'Next, away'),
                ('now.home.shown', 'Playing now, home, or where they come from'),
                ('now.away.shown', 'Playing now, away, or where they come from'),
                ('next.home.shown', 'Next, home, or where they come from'),
                ('next.away.shown', 'Next, away, or where they come from'))),
]

#: Row fields that were offered once and no feed sends; dropped from a saved wiring.
RETIRED_ROW_FIELDS = {'standings': ('points',), 'teams': ('points',)}


def _event_names():
    g = EVENT_GROUP
    out = [_e(g, key, label, detail) for key, label, detail in (
        ('event.name', 'Event name', 'the event title'),
        ('event.venue', 'Venue', 'where it is'),
        ('event.starts_time', 'Start time', 'the time it starts, like 19:30'),
        ('event.starts_date', 'Start date', 'the day it starts, like Thu 24 Dec'),
        ('event.now_on', 'On now', 'what is happening now, read from the programme'),
        ('event.room', 'Room', 'which room that is in'),
        ('event.next_on', 'On next', 'what is on next'),
        ('event.next_room', 'Next room', 'which room that is in'),
        ('event.attending', 'Through the door', 'how many people are through the door'),
        ('event.tickets_sold', 'Tickets sold', 'how many tickets have gone'),
        ('event.capacity', 'Capacity', 'how many the room holds'))]
    out.append(_tournament_names()[-1])
    return out


EVENT_LISTS = [
    _list('programme', 'The running order, one item each', 'the running order for the day',
          _text(('title', 'Title'), ('room', 'Room'), ('starts_time', 'Starts'), ('starts_date', 'Date'),
                ('ends_time', 'Ends'), ('speaker', 'Speaker'))),
    _list('sponsors', 'Sponsors, one each', 'the people who paid for the banners',
          _fields(('name', 'Name', 'text'), ('logo', 'Logo', 'picture'))),
    _list('assets', 'Studio pictures and clips, one each',
          'everything uploaded to this studio, newest first', _ASSET_ROW),
]


def entries(kind):
    return _tournament_names() if kind == TOURNAMENT else _event_names()


def lists(kind):
    """Every list with the bare field names of one row."""
    source = TOURNAMENT_LISTS if kind == TOURNAMENT else EVENT_LISTS
    return [dict(row, fields=[f['key'] for f in row['fields']]) for row in source]


def names(kind):
    """The canonical single names."""
    return [e['key'] for e in entries(kind)]


def prompt_names(kind):
    """`(name, detail)` pairs for the prompt a designer copies."""
    return [(e['key'], e['detail']) for e in entries(kind)]


def prompt_repeats(kind):
    """`(list, detail, row fields)` for the prompt."""
    return [(r['key'], r['detail'], r['fields']) for r in lists(kind)]


def help_names(kind):
    """The "What it can show" list."""
    return [{'name': e['key'], 'label': e['label'], 'detail': e['detail'], 'group': e['group']}
            for e in entries(kind)]


def help_repeats(kind):
    return [{'name': r['key'], 'label': r['label'], 'detail': r['detail'], 'fields': r['fields'],
             'group': LISTS_GROUP} for r in lists(kind)]


def canonical(key):
    """A legacy name's canonical one; anything else unchanged."""
    key = str(key or '')
    for old, new in (('on_air.match.', 'match.'), ('on_air.next.', 'next.')):
        if key.startswith(old):
            return new + key[len(old):]
    return 'match.station' if key == 'on_air.station' else key


def shape_of_key(key):
    """A name with its numbers put back to `<n>`: `groups.1.rows` is `groups.<n>.rows`."""
    return re.sub(r'\.\d+(?=\.|$)', '.<n>', str(key))


def accepted(kind):
    """Every name the runtime can fill, for the upload audit: canonical, legacy,
    bare row fields, and the paths the feed sends that the picker does not offer."""
    out = set(names(kind))
    for row in lists(kind):
        out.add(row['key'])
        out.update(row['fields'])
        out.update('%s.<n>.%s' % (row['key'], f) for f in row['fields'])
        raw = RAW_ROW_FIELDS.get(row['key'], ())
        out.update(raw)
        out.update('%s.<n>.%s' % (row['key'], f) for f in raw)
    out.update(RAW_NAMES[kind])
    if kind == TOURNAMENT:
        # `match`, `next` and `last` are one shape: what one carries, the others do.
        inside = {n.split('.', 1)[1] for n in names(kind) if n.startswith(('match.', 'next.', 'last.'))}
        inside.update(('match_id', 'winner'))
        for root in ('match.', 'next.', 'last.', 'on_air.match.', 'on_air.next.'):
            out.update(root + name for name in inside)
        # `format` and `stage_formats` are catalogue keys, read by the format explainer.
        out.update(('battle_royale.stage', 'battle_royale.score_by', 'battle_royale.lobbies',
                    'battle_royale.maps_played', 'battle_royale.next_match',
                    'battle_royale.rows.<n>.lobby_number',
                    'match.best_of', 'next.best_of', 'battle_royale.rows.<n>.champion'))
        out.update(('tournament.slug', 'on_air.station', 'tournament.format', 'tournament.stage_formats'))
        for side in ('home', 'away'):
            for field in ('name', 'tag', 'logo', 'score', 'penalties', 'shown'):
                for which in ('final', 'third_place'):
                    out.add('knockout.%s.%s.%s' % (which, side, field))
                for which in ('rounds', 'lower_rounds'):
                    out.add('knockout.%s.<n>.matches.<n>.%s.%s' % (which, side, field))
        for which in ('final', 'third_place'):
            out.update('knockout.%s.%s' % (which, f) for f in ('status', 'winner', 'note', 'station'))
        out.update(('knockout.results_today_count', 'knockout.results_count', 'knockout.lower_rounds.<n>.label','knockout.final.round_label', 'knockout.third_place.round_label',
                    'knockout.rounds.<n>.label', 'groups.<n>.name'))
    return sorted(out)


def _round_words(index, rounds):
    from .knockout_feed import _round_label
    return _round_label(index + 1, rounds)


def catalogue(places=8, groups=0, rounds=0):
    """What the studio's wiring picker offers: `[{key, label, kind, group}]`, with
    this tournament's own number of places, groups and knockout rounds."""
    out = []

    def add(entry, key=None, label=None):
        out.append({'key': key or entry['key'], 'label': label or entry['label'],
                    'kind': entry['kind'], 'group': entry['group']})

    singles = [e for e in _tournament_names() if '<' not in e['key']]
    numbered = [e for e in _tournament_names() if '<n>' in e['key']]
    for group in GROUPS:
        for entry in singles:
            if entry['group'] == group:
                add(entry)
        if group == PLACES_GROUP:
            for i in range(min(places, MOST_PLACES)):
                for entry in numbered:
                    add(entry, entry['key'].replace('<n>', str(i)),
                        entry['label'].replace('Place', 'Place %d' % (i + 1), 1))
    for row in TOURNAMENT_LISTS:
        key = row['key']
        if key in ('teams', 'slots'):
            continue  # `teams` is the table again; `slots` only sits inside a lineup
        if key == 'groups.<n>.rows':
            from .views_overlay_feed import _group_name
            for i in range(min(groups, MOST_GROUPS)):
                add(row, 'groups.%d.rows' % i, '%s table, one row each' % _group_name(i + 1))
        elif key == 'knockout.rounds.<n>.matches':
            total = min(rounds, MOST_ROUNDS)
            for i in range(total):
                add(row, 'knockout.rounds.%d.matches' % i,
                    '%s, one match each' % _round_words(i, total))
        else:
            add(row)
    return out


def event_catalogue():
    """The same picker for an event: its own names and lists, nothing that only
    a tournament has."""
    return [{'key': e['key'], 'label': e['label'], 'kind': e['kind'], 'group': e['group']}
            for e in _event_names() + EVENT_LISTS if '<' not in e['key']]


def _row_list(key, kind=TOURNAMENT):
    wanted = shape_of_key(key)
    source = TOURNAMENT_LISTS if kind == TOURNAMENT else EVENT_LISTS
    return next((r for r in source if r['key'] == wanted), None)


def _wired_fields(key, kind=TOURNAMENT):
    """The row fields a cell can be wired to. A list inside a row is left out:
    one cell cannot draw it, and would read [object Object]."""
    row = _row_list(key, kind)
    return [f for f in row['fields'] if f['kind'] != 'list'] if row else []


def raw_row_fields(key):
    return RAW_ROW_FIELDS.get(key, ())


def row_field_kinds(key, kind=TOURNAMENT):
    """`{field: kind}` for one row of a list, `{}` for what is no list."""
    return {f['key']: f['kind'] for f in _wired_fields(key, kind)}


def row_fields(key, kind=TOURNAMENT):
    """The row fields of one list, in order."""
    return [f['key'] for f in _wired_fields(key, kind)]


def row_field_labels(key, kind=TOURNAMENT):
    return {f['key']: f['label'] for f in _wired_fields(key, kind)}


def wiring_entry(key, kind=TOURNAMENT):
    """The catalogue entry a saved wiring may use, or None. Counted generously,
    so a wiring saved before the draw is still valid after it."""
    if key == OWN_WORDS:
        return OWN_WORDS_ENTRY
    if key in RAW_NAMES[kind]:
        return {'key': key, 'kind': 'text'}
    if kind == EVENT:
        big = event_catalogue()
    else:
        big = catalogue(places=MOST_PLACES, groups=MOST_GROUPS, rounds=MOST_ROUNDS)
    found = next((f for f in big if f['key'] == key), None)
    if found is None and key == 'teams' and kind == TOURNAMENT:
        found = {'key': key, 'kind': 'list'}
    return found


def canonical_bindings(bindings):
    """A saved wiring under its canonical names, so the picker shows it chosen."""
    out = []
    for b in bindings or []:
        row = dict(b, field=canonical(b.get('field')))
        if row.get('kind') == 'repeat':
            gone = RETIRED_ROW_FIELDS.get(row['field'], ())
            row['row_fields'] = [dict(f, field=canonical(f.get('field')))
                                 for f in row.get('row_fields') or [] if f.get('field') not in gone]
        out.append(row)
    return out
