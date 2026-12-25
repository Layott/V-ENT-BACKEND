"""The one list of ready overlays an organiser can start from.

A row is one overlay. Either `overlay_templates` builds it (`built`), or it is
the file `formats/<key>.html`. A new format is one file plus one row in its
pack's own list, `packs/<pack>.py` (`FORMATS = [row(...), ...]`); a file without
a row, or a row without a file, fails `problems()` in the tests. The words for
games and moments live here and the server sends them.
"""
import os
from importlib import import_module

from .. import overlay_templates

FORMATS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'formats')

GAMES = [{'key': k, 'label': v} for k, v in (
    ('any', 'Any game'), ('football', 'Football'), ('fighting', 'Fighting games'),
    ('battle_royale', 'Battle royale'), ('shooter', 'Shooters'), ('one_v_one', 'One against one'),
    ('score_attack', 'Score attack'), ('board_card', 'Board and card games'), ('event', 'Events'))]

MOMENTS = [{'key': k, 'label': v} for k, v in (
    ('before', 'Before the show'), ('match', 'During a match'), ('players', 'Players and teams'),
    ('tables', 'Tables and brackets'), ('between', 'Between matches'), ('finish', 'The finish'),
    ('sponsors', 'Sponsors'), ('extras', 'Extras'))]

SIZE = [1920, 1080]
BOTH = ('tournament', 'event')


def row(key, name, says, moments, games=('any',), for_=('tournament',), needs=(), rows=None,
        full_screen=False, built=False, font_licence=''):
    """One overlay on the list. `font_licence` names every font inside the file
    and the open licence it comes under: a default is given to everybody."""
    return {'key': key, 'name': name, 'says': says, 'moments': list(moments),
            'games': list(games), 'for': list(for_), 'size': list(SIZE),
            'full_screen': full_screen, 'rows': rows, 'needs': list(needs), 'built': built,
            'font_licence': font_licence}


def _built(key, name, says, moments, **kw):
    return row(key, name, says, moments, built=True, **kw)


ROWS = [
    # Tournaments, in the order the upload screen offers them.
    _built('scorebar', 'Score bar',
           'Two names and the score, along the top. The one that is on screen for most of a '
           'broadcast.', ['match'], needs=['team', 'tournament']),
    _built('standings', 'Standings', 'The table, for the break between matches.',
           ['tables', 'between'], needs=['standings'], rows=[0, 32]),
    _built('lower_third', 'Lower third', 'A name and a line under it, for introducing somebody.',
           ['players'], needs=['player', 'team']),
    _built('player_card', 'Player card', 'One competitor and their record.', ['players'],
           needs=['player', 'team']),
    _built('bracket', 'Bracket', 'Where everybody is in the draw.', ['tables'], needs=['teams'],
           rows=[0, 32]),
    _built('sponsors', 'Sponsor wall', 'The people who paid for the banners, along the bottom.',
           ['sponsors'], games=['any', 'event'], for_=BOTH, needs=['sponsors'], rows=[0, 12]),
    _built('ticker', 'Ticker', 'A line along the bottom for results and announcements.',
           ['between', 'extras'], needs=['standings'], rows=[0, 32]),
    _built('intro', 'Starting soon', 'What is on screen before anybody speaks.', ['before'],
           needs=['tournament']),
    _built('outro', 'Thanks for watching', 'The card at the end, with the sponsors.', ['finish'],
           needs=['standings'], rows=[0, 16]),
    # Events.
    _built('programme', 'Programme', 'The whole running order, for the wall or a break.',
           ['between'], games=['event'], for_=['event'], needs=['programme'], rows=[0, 12]),
    _built('now_next', 'Now and next', 'What is happening in this room, and what follows it.',
           ['between'], games=['event'], for_=['event'], needs=['event']),
    _built('lower_third', 'Lower third', 'A name and a line under it, for whoever is speaking.',
           ['players', 'extras'], games=['event'], for_=['event'], needs=['event']),
    _built('ticker', 'Ticker', 'Announcements along the bottom.', ['extras'], games=['event'],
           for_=['event'], needs=['programme'], rows=[0, 16]),
    _built('intro', 'Doors open', 'The holding card before the room fills.', ['before'],
           games=['event'], for_=['event'], needs=['event']),
]

#: The ready designs, one short list per pack, in the order the shelf shows them.
PACKS = ('screens', 'versus', 'tables', 'people', 'games', 'more')
for _pack in PACKS:
    ROWS += import_module('%s.packs.%s' % (__package__, _pack)).FORMATS

#: Where a design is open for a game, a camera or a clip, as x, y, width and
#: height on its 1920 by 1080 page: what the organiser sizes their video to in
#: OBS. Read off the drawn page's transparency, so measure again if one moves.
WINDOWS = {
    'casters_desk': [[96, 210, 820, 460], [1004, 210, 820, 460]],
    'drop_spots': [[40, 140, 720, 712]],
    'hold_break_video': [[728, 72, 1128, 634]],
    'l_shape': [[32, 32, 1376, 774]],
    'map_gameplay': [[115, 378, 891, 502], [1076, 151, 761, 724]],
    'player_cams': [[40, 674, 480, 270], [1400, 674, 480, 270]],
    'results_rail': [[160, 76, 1600, 900]],
    'split_screen': [[77, 205, 850, 477], [993, 205, 850, 477]],
}

#: What a row says to the screens (`built` is the server's own business).
PUBLIC = ('key', 'slug', 'name', 'says', 'moments', 'games', 'for', 'size', 'full_screen', 'rows', 'needs',
          'windows')


def slug(entry):
    """Its page name. An event design whose key a tournament design also has
    says so, since both have a page of their own."""
    plain = entry['key'].replace('_', '-')
    twin = entry['for'] == ['event'] and find(entry['key'], 'tournament')
    return 'event-%s' % plain if twin else plain


def find(key, kind=None):
    return next((r for r in ROWS if r['key'] == key and (kind is None or kind in r['for'])), None)


def rows_for(kind=None):
    return [r for r in ROWS if kind is None or kind in r['for']]


def listing(kind=None):
    """`{formats, games, moments}` as the screens read it."""
    return {'formats': [dict({k: r[k] for k in PUBLIC if k not in ('slug', 'windows')},
                             slug=slug(r), windows=WINDOWS.get(r['key'], [])) for r in rows_for(kind)],
            'games': [dict(g) for g in GAMES], 'moments': [dict(m) for m in MOMENTS]}


def markup(key, kind=None):
    """The complete file for one row, or None if there is no such row."""
    entry = find(key, kind)
    if entry is None:
        return None
    if entry['built']:
        return overlay_templates.render(kind or entry['for'][0], key)
    with open(os.path.join(FORMATS_DIR, '%s.html' % key), encoding='utf-8') as handle:
        return handle.read()


def problems(folder=None, rows=None):
    """Files without a row and rows without a file."""
    folder = folder or FORMATS_DIR
    rows = ROWS if rows is None else rows
    files = {n[:-5] for n in os.listdir(folder) if n.endswith('.html')} \
        if os.path.isdir(folder) else set()
    wanted = {r['key'] for r in rows if not r['built']}
    return (['file without a row: %s' % k for k in sorted(files - wanted)]
            + ['row without a file: %s' % k for k in sorted(wanted - files)])
