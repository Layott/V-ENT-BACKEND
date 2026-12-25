"""What a drawn element might show: suggestions, never applied (inbox 719).

The wiring screen sends the list the page itself reported. Each element is read
for clues in its id, its classes and what it says now ("home", "score", "12:34",
"Grand Final"), and each field of `overlay_vocabulary` names the clues it needs.
The field asking for the most of them wins; when two ask equally, nothing is
suggested, because a wrong guess costs more than no guess. The organiser
presses to accept one.
"""
import re

from . import design_binding, overlay_vocabulary

#: Word, or two words run together, to the clue it gives.
WORDS = {
    'home': 'home', 'p1': 'home', 'player1': 'home', 'playerone': 'home', 'team1': 'home',
    'teamone': 'home', 'left': 'home',
    'away': 'away', 'p2': 'away', 'player2': 'away', 'playertwo': 'away', 'team2': 'away',
    'teamtwo': 'away', 'right': 'away',
    'name': 'name', 'names': 'name', 'nm': 'name',
    'score': 'score', 'scores': 'score', 'goals': 'score',
    'logo': 'picture', 'photo': 'picture', 'avatar': 'picture', 'pic': 'picture',
    'picture': 'picture', 'img': 'picture', 'image': 'picture', 'face': 'picture',
    'crest': 'picture',
    'clock': 'clock', 'timer': 'clock',
    'round': 'round', 'stage': 'stage', 'title': 'title', 'tournament': 'tournament',
    'champion': 'champion', 'champ': 'champion', 'winner': 'champion', 'mvp': 'mvp',
    'group': 'group', 'station': 'station', 'next': 'next',
    # An event's own words.
    'event': 'event', 'venue': 'venue', 'now': 'now', 'room': 'room', 'hall': 'room',
    'door': 'door', 'attending': 'door', 'attendance': 'door', 'tickets': 'tickets',
    'sold': 'tickets', 'capacity': 'capacity', 'start': 'starts', 'starts': 'starts',
}

#: The short ids scorebugs use. Read from an id only: `as` and `an` are words.
SHORT_IDS = {
    'hn': ('home', 'name'), 'an': ('away', 'name'), 'hs': ('home', 'score'),
    'as': ('away', 'score'), 'hp': ('home', 'picture'), 'ap': ('away', 'picture'),
}

#: A field and the clues it needs.
HINTS = {
    'match.home.name': ('home', 'name'),
    'match.away.name': ('away', 'name'),
    'match.home.score': ('home', 'score'),
    'match.away.score': ('away', 'score'),
    'match.home.logo': ('home', 'picture'),
    'match.away.logo': ('away', 'picture'),
    'match.round_label': ('round',),
    'match.stage_label': ('stage',),
    'match.group_name': ('group',),
    'match.station': ('station',),
    'clock.text': ('clock',),
    'tournament.title': ('tournament', 'title'),
    'tournament.logo': ('tournament', 'picture'),
    'knockout.champion.name': ('champion',),
    'knockout.champion.logo': ('champion', 'picture'),
    'knockout.mvp.name': ('mvp',),
    'knockout.mvp.logo': ('mvp', 'picture'),
    'next.home.name': ('next', 'home', 'name'),
    'next.away.name': ('next', 'away', 'name'),
    'next.home.logo': ('next', 'home', 'picture'),
    'next.away.logo': ('next', 'away', 'picture'),
    'next.round_label': ('next', 'round'),
    'next.station': ('next', 'station'),
}

#: The same for an event. Pairs, because two words can lead to one name.
EVENT_HINTS = (
    ('event.name', ('event', 'name')),
    ('event.venue', ('venue',)),
    ('event.starts_time', ('starts',)),
    ('event.now_on', ('now',)),
    ('event.next_on', ('next',)),
    ('event.room', ('room',)),
    ('event.next_room', ('next', 'room')),
    ('event.attending', ('door',)),
    ('event.tickets_sold', ('tickets',)),
    ('event.capacity', ('capacity',)),
)

#: Clues that change whose thing it is: an element with one takes only a field
#: that asks for it. "Next home score" is not this match's home score.
BINDING_CLUES = ('home', 'away', 'next', 'champion', 'mvp')

_CLOCK = re.compile(r'\d{1,3}:\d{2}\Z')
_ROUND = re.compile(r'\b(finals?|semi|semis|semi-?finals?|quarter|quarters|quarter-?finals?)\b', re.I)
#: "THIRD PLACE" is which match it is, never the name of the stage.
_THIRD = re.compile(r'\bthird[ -]?place\b', re.I)
_PLACEHOLDER = (
    (re.compile(r'(player|team) ?(1|one|a)\Z', re.I), ('home', 'name')),
    (re.compile(r'(player|team) ?(2|two|b)\Z', re.I), ('away', 'name')),
)


def _words(value):
    """`homeScore`, `home-score` and `home_score` are `home`, `score`."""
    spaced = re.sub(r'([a-z])([A-Z])', r'\1 \2', str(value or ''))
    parts = [p for p in re.split(r'[^a-z0-9]+', spaced.lower()) if p]
    return parts + [a + b for a, b in zip(parts, parts[1:])]


def _clues(element):
    ident = str(element.get('id') or '')
    classes = element.get('classes') or []
    if not isinstance(classes, list):
        classes = [classes]
    found = {WORDS[w] for value in [ident] + classes[:40] for w in _words(value) if w in WORDS}
    found.update(SHORT_IDS.get(ident.lower(), ()))
    if element.get('kind') == 'src':
        found.add('picture')  # a picture is one, whatever it is called
    sample = str(element.get('sample') or '').strip()[:60]
    if element.get('kind') == 'text' and sample:
        if _CLOCK.match(sample):
            found.add('clock')
        if len(sample.split()) <= 4 and _ROUND.search(sample):
            found.add('round')
        if len(sample.split()) <= 4 and _THIRD.search(sample):
            found.add('round')
            found.discard('stage')
        for pattern, clues in _PLACEHOLDER:
            if pattern.match(sample):
                found.update(clues)
    return found


def _fits(element, clues, kind):
    """A picture takes only picture fields, words only words. An empty box is
    whichever its own name says it is."""
    picture = kind == 'picture'
    if element.get('kind') == 'src':
        return picture
    if element.get('empty'):
        return picture == ('picture' in clues)
    return not picture


def suggest(elements, owner_kind=overlay_vocabulary.TOURNAMENT):
    """`[{selector, field, why}]` for the elements a field clearly fits."""
    kinds = {e['key']: e['kind'] for e in overlay_vocabulary.entries(owner_kind)}
    hints = EVENT_HINTS if owner_kind == overlay_vocabulary.EVENT else tuple(HINTS.items())
    out = []
    for element in elements or []:
        if not isinstance(element, dict) or element.get('kind') not in ('text', 'src'):
            continue
        selector = element.get('selector')
        if not isinstance(selector, str) or not (design_binding.added_id(selector)
                                                 or design_binding.well_formed(selector)):
            continue
        clues = _clues(element)
        wanted = {c for c in clues if c in BINDING_CLUES}
        fitting = [(len(need), key, need) for key, need in hints
                   if clues.issuperset(need) and wanted.issubset(need)
                   and _fits(element, clues, kinds[key])]
        if not fitting:
            continue
        most = max(size for size, _, _ in fitting)
        best = {key: need for size, key, need in fitting if size == most}
        if len(best) == 1:
            key, need = next(iter(best.items()))
            out.append({'selector': selector, 'field': key, 'why': ', '.join(need)})
    return out


# ---------------------------------------------------------------------------
# The parts of one row of a wired list: which column each is
# ---------------------------------------------------------------------------

#: What a column head says, to the row fields that answer it, best first. A list
#: is offered only a field it has.
COLUMNS = {
    ('p', 'pl', 'gp', 'mp', 'played'): ('played',),
    ('w', 'won', 'wins'): ('won',),
    ('d', 'drawn', 'draws'): ('drawn',),
    ('l', 'lost', 'losses'): ('lost',),
    ('gf',): ('goals_for', 'points_for'),
    ('ga',): ('goals_against', 'points_against'),
    ('gd', '+/-', '+-'): ('goal_difference',),
    ('pts', 'points'): ('points',),
    ('#', 'pos', 'position', 'rank', 'place'): ('place',),
    ('player', 'team', 'name', 'names', 'nm'): ('name', 'ign'),
    ('qualified', 'qualification', 'qualify', 'through', 'eliminated'): ('qualified',),
    ('tag',): ('tag',),
    ('score',): ('score',),
    ('logo', 'photo', 'avatar', 'pic', 'picture', 'img', 'image', 'face', 'crest'):
        ('logo', 'img', 'image_url'),
    ('round',): ('round_label', 'round'),
    ('station',): ('station',),
    ('room',): ('room',),
    ('title', 'activity'): ('title',),
    ('speaker',): ('speaker',),
    ('time', 'start', 'starts'): ('starts_time',),
    ('end', 'ends'): ('ends_time',),
    ('date',): ('starts_date',),
}
_COLUMN = {word: fields for words, fields in COLUMNS.items() for word in words}
_PICTURE_FIELDS = ('logo', 'img', 'image_url')
_SMALL_NUMBER = re.compile(r'\d{1,2}\Z')
_QUALIFIED = re.compile(r'(qualified|through|eliminated)\Z', re.I)
_LETTERS = re.compile(r'[^\W\d_]{2}')
_HEADING, _NAMED, _SAID = 3, 2, 1
MAX_PARTS = 100


def _classes(part):
    classes = part.get('classes') or []
    return classes[:40] if isinstance(classes, list) else [classes]


def _column(word, kinds, picture):
    """The first field answering `word` that this list has and this part takes."""
    return next((f for f in _COLUMN.get(word, ())
                 if f in kinds and (kinds[f] == 'picture') == picture), None)


def _claim(part, kinds, first_number):
    """(how sure, field) for one part, or None. A part whose clue names a column
    is never read by a weaker one, even when the list has no such column."""
    picture = part.get('kind') == 'src'
    heading = str(part.get('heading') or '').strip().lower().rstrip('.:')[:40]
    # A picture under a word head (TEAM over crest and name) is not named by it.
    if heading in _COLUMN and (not picture or _column(heading, kinds, picture)):
        field = _column(heading, kinds, picture)
        return (_HEADING, field) if field else None
    words = [w for value in [part.get('id') or ''] + _classes(part) for w in _words(value)
             if len(w) > 1 and w in _COLUMN]
    if words:
        fields = {_column(w, kinds, picture) for w in words} - {None}
        if len(fields) > 1:
            return None
        if fields:
            return _NAMED, fields.pop()
    if picture:
        field = next((f for f in _PICTURE_FIELDS if kinds.get(f) == 'picture'), None)
        return (_SAID, field) if field else None
    sample = str(part.get('sample') or '').strip()[:60]
    field = None
    if _QUALIFIED.match(sample):
        field = _column('qualified', kinds, False)
    elif part is first_number:
        field = _column('place', kinds, False)
    elif _LETTERS.search(sample) and sample.lower() not in _COLUMN:
        field = _column('name', kinds, False)
    return (_SAID, field) if field else None


def suggest_parts(element, list_field, owner_kind=overlay_vocabulary.TOURNAMENT):
    """`{part selector: row field}` for a wired list: what heads each part, then
    its id and classes, then what it says and where it sits. One field at most
    once; two parts equally sure of the same one get nothing."""
    rows = element.get('row_fields') if isinstance(element, dict) else None
    kinds = overlay_vocabulary.row_field_kinds(overlay_vocabulary.canonical(list_field), owner_kind)
    if not isinstance(rows, list) or not kinds:
        return {}
    parts = [p for p in rows[:MAX_PARTS]
             if isinstance(p, dict) and p.get('kind') in ('text', 'src')
             and isinstance(p.get('selector'), str) and design_binding.well_formed(p['selector'])]
    first_number = next((p for p in parts if p['kind'] == 'text'
                         and _SMALL_NUMBER.match(str(p.get('sample') or '').strip())), None)
    claims = {}
    for part in parts:
        claim = _claim(part, kinds, first_number)
        if claim:
            claims.setdefault(claim[1], []).append((claim[0], part['selector']))
    out = {}
    for field, found in claims.items():
        most = max(sure for sure, _ in found)
        best = [selector for sure, selector in found if sure == most]
        if len(best) == 1:
            out[best[0]] = field
    return out


def suggest_lists(elements, lists, owner_kind=overlay_vocabulary.TOURNAMENT):
    """`{list selector: {part selector: field}}` for `{list selector: field}`."""
    if not isinstance(lists, dict):
        return {}
    drawn = {e['selector']: e for e in elements
             if isinstance(e, dict) and e.get('kind') == 'repeat' and isinstance(e.get('selector'), str)}
    out = {}
    for selector, field in list(lists.items())[:design_binding.MAX_BINDINGS]:
        if selector in drawn and isinstance(field, str):
            out[selector] = suggest_parts(drawn[selector], field, owner_kind)
    return out
