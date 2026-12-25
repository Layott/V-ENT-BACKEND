"""What an organiser changed on one overlay (`TournamentOverlay.looks`).

Nothing is written into the file: it is served as uploaded, and these travel
beside it for the runtime to apply (the rule `design_binding` keeps for wiring).
This module is the only reader and checker of the shape:

    {"pieces": {selector: {colour, fill, stroke, font, size, weight, align, dx, dy,
                           scale, hidden, picture, fit, parts, swap}},
     "swap": {"colours": {"#rrggbb": COLOUR}, "fonts": {family: FONT}},
     "kit": {kit key: value},
     "added": [{id, kind, name, box, over, order, words | picture | shape, group}],
     "added_n": the highest added id ever given, never sent to a page}

`colour`, `fill` and `stroke` of a piece, and `colour` of a part, take a PAINT:
one COLOUR or {"kind": "linear", "angle", "stops": [[COLOUR, 0..100], ...]}.
"""
import hashlib
import json
import math
import re
from contextlib import contextmanager

from . import design_binding, overlay_style, overlay_vocabulary, production_kit
from .models import StudioAsset

MAX_PIECES = 200
MAX_SWAPS = 40
MAX_BYTES = 32 * 1024
MAX_PARTS = 24
MAX_ADDED = 40
MAX_STOPS = 6
MAX_NAME = 60

#: The lowest and highest number each box of a piece takes.
RANGES = {'size': (8, 600), 'weight': (100, 900), 'dx': (-4000, 4000), 'dy': (-4000, 4000),
          'scale': (0.1, 5)}
#: The same for a part of a sentence.
PART_RANGES = {'size': (8, 600), 'weight': (100, 900), 'dy': (-400, 400)}

PIECE_KEYS = ('colour', 'fill', 'stroke', 'font', 'size', 'weight', 'align', 'dx', 'dy', 'scale',
              'hidden', 'picture', 'fit', 'parts', 'swap')
PART_KEYS = ('at', 'colour', 'font', 'size', 'weight', 'italic', 'fill', 'dy')
ADDED_KEYS = ('id', 'kind', 'name', 'box', 'over', 'order', 'words', 'picture', 'shape', 'group')
ADDED_KINDS = ('picture', 'words', 'shape')
SHAPES = ('box', 'round', 'circle')
#: Where the highest added id is kept, so none is given twice.
COUNTER = 'added_n'
ALIGNMENTS = ('left', 'center', 'right')
#: A picture that is one of the kit's logos rather than a studio file.
KIT_PICTURES = tuple('kit:%s' % key for key in overlay_style.PICTURES)
FITS = ('contain', 'cover')

_HEX = re.compile(r'#[0-9A-Fa-f]{6}\Z')
_FAMILY = re.compile(r'[^"\'{};<>\\\n\r]{1,100}\Z')


class LooksError(ValueError):
    """`data` is what a screen builds its own sentence from: `piece` (the path),
    `added` (the id sent), `kit_key`, `min`, `max`, `size`."""

    def __init__(self, code, message, **data):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def limits():
    """Every number a screen needs before a save, so none is written into it."""
    def ranges(of):
        return {key: {'min': low, 'max': high} for key, (low, high) in of.items()}
    return {'piece': ranges(RANGES), 'part': ranges(PART_RANGES), 'pieces': MAX_PIECES,
            'swaps': MAX_SWAPS, 'parts': MAX_PARTS, 'added': MAX_ADDED, 'stops': MAX_STOPS,
            'name': MAX_NAME, 'words': overlay_vocabulary.OWN_WORDS_MAX, 'bytes': MAX_BYTES}


def _unknown(found, allowed, where):
    extra = sorted(set(found) - set(allowed))
    if extra:
        raise LooksError('LOOKS_UNKNOWN_KEY', '%s has no setting called "%s".'
                         % (where, str(extra[0])[:40]))


def _dict(value, where):
    if not isinstance(value, dict):
        raise LooksError('LOOKS_BAD_SHAPE', '%s must be a list of settings.' % where)
    return value


def _within(value, low, high):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and low <= value <= high


def _words(value, most):
    """Plain text of at most `most` characters that can be stored."""
    if not isinstance(value, str) or len(value) > most:
        return False
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:   # half of a surrogate pair
        return False
    return True


def _number(value, key, code, where, what):
    low, high = RANGES[key]
    if not _within(value, low, high):
        raise LooksError(code, '%s: the %s must be a number from %s to %s.'
                         % (where, what, low, high), min=low, max=high)
    return value


class _Check:
    """The owner and kit a set of looks is judged against, and the assets it
    names, checked in one query each at the end."""

    def __init__(self, owner, kit):
        self.owner = owner
        self.colour_keys = production_kit.keys(kit, 'colours')
        self.font_keys = production_kit.keys(kit, 'fonts')
        self.fonts, self.pictures = {}, {}
        #: What is being read now, for a refusal to name.
        self.at = {}

    def colour(self, value, where):
        if isinstance(value, str) and _HEX.match(value):
            return value.upper()
        if isinstance(value, str) and value.startswith('kit:'):
            if value[4:] in self.colour_keys:
                return value
            raise LooksError('LOOKS_UNKNOWN_KIT_KEY',
                             '%s: the kit has no colour called "%s".' % (where, value[4:][:40]))
        raise LooksError('LOOKS_BAD_COLOUR', '%s: a colour is written #RRGGBB.' % where)

    def paint(self, value, where):
        """One colour, or a gradient of 2 to 6 stops."""
        if not isinstance(value, dict):
            return self.colour(value, where)
        bad = LooksError('PAINT_NOT_VALID', '%s: a gradient has an angle from 0 to 360 and 2 to 6 '
                         'colours, each placed from 0 to 100.' % where)
        stops = value.get('stops')
        if (set(value) != {'kind', 'angle', 'stops'} or value['kind'] != 'linear'
                or not _within(value['angle'], 0, 360) or not isinstance(stops, list)
                or not 2 <= len(stops) <= MAX_STOPS):
            raise bad
        out = []
        for stop in stops:
            if not (isinstance(stop, list) and len(stop) == 2 and _within(stop[1], 0, 100)):
                raise bad
            try:
                out.append([self.colour(stop[0], where), stop[1]])
            except LooksError as err:
                raise bad if err.code == 'LOOKS_BAD_COLOUR' else err
        return {'kind': 'linear', 'angle': value['angle'], 'stops': out}

    def font(self, value, where, kit_allowed=True):
        if isinstance(value, str):
            if value in production_kit.BUILTIN_KEYS:
                return value
            match = re.match(r'asset:(\d{1,9})\Z', value)
            if match:
                self.fonts[int(match.group(1))] = (where, self.at)
                return value
            if value.startswith('kit:') and kit_allowed:
                if value[4:] in self.font_keys:
                    return value
                raise LooksError('LOOKS_UNKNOWN_KIT_KEY',
                                 '%s: the kit has no font called "%s".' % (where, value[4:][:40]))
        raise LooksError('LOOKS_BAD_FONT', '%s: choose a built in font or one you uploaded.' % where)

    def picture(self, value, where):
        """A studio picture's id, or one of the kit's logos."""
        text = str(value)
        if text in KIT_PICTURES:
            return text
        if isinstance(value, bool) or not re.match(r'\d{1,9}\Z', text):
            raise LooksError('LOOKS_BAD_PICTURE', '%s: choose a picture from the studio.' % where)
        self.pictures[int(text)] = (where, self.at)
        return text

    def assets(self):
        for wanted, kind in ((self.fonts, 'font'), (self.pictures, 'image')):
            missing = set(wanted) - production_kit.asset_ids(self.owner, set(wanted), kind)
            if missing:
                where, at = wanted[min(missing)]
                raise LooksError('LOOKS_UNKNOWN_ASSET', '%s: that %s is not in this studio.'
                                 % (where, 'font' if kind == 'font' else 'picture'), **at)


def _piece(check, selector, raw):
    where = 'The piece %s' % selector[:80]
    _unknown(_dict(raw, where), PIECE_KEYS, where)
    out = {}
    for key, value in raw.items():
        if value is None or value == '':
            continue
        if key in ('colour', 'fill', 'stroke'):
            out[key] = check.paint(value, where)
        elif key == 'parts':
            parts = _parts(check, value, where)
            if parts:
                out[key] = parts
        elif key == 'swap':
            swap = _swap(check, value, where)
            if swap:
                out[key] = swap
        elif key == 'font':
            out[key] = check.font(value, where)
        elif key == 'size':
            out[key] = _number(value, key, 'LOOKS_BAD_SIZE', where, 'size')
        elif key == 'weight':
            out[key] = _number(value, key, 'LOOKS_BAD_WEIGHT', where, 'weight')
        elif key == 'align':
            if value not in ALIGNMENTS:
                raise LooksError('LOOKS_BAD_ALIGN', '%s: align left, center or right.' % where)
            out[key] = value
        elif key in ('dx', 'dy'):
            out[key] = _number(value, key, 'LOOKS_BAD_OFFSET', where, 'movement')
        elif key == 'scale':
            out[key] = _number(value, key, 'LOOKS_BAD_SCALE', where, 'scale')
        elif key == 'hidden':
            if not isinstance(value, bool):
                raise LooksError('LOOKS_BAD_HIDDEN', '%s: hidden is yes or no.' % where)
            if value:
                out[key] = True
        elif key == 'picture':
            out[key] = check.picture(value, where)
        elif key == 'fit':
            if value not in FITS:
                raise LooksError('LOOKS_BAD_FIT', '%s: fit is contain or cover.' % where)
            out[key] = value
    # The page draws the picture only, so the gradient would be dropped unseen.
    if 'picture' in out and isinstance(out.get('fill'), dict):
        raise LooksError('PAINT_WITH_PICTURE',
                         '%s: choose a gradient or a picture for the fill, not both.' % where)
    return out


def _at(at):
    """Which words of the sentence a part is about, or None."""
    if not isinstance(at, dict):
        return None
    if at.get('by') == 'text':
        words = at.get('is')
        return at if set(at) == {'by', 'is'} and _words(words, 200) and words.strip() else None
    if at.get('by') not in ('words', 'letters') or set(at) != {'by', 'from', 'to'}:
        return None
    whole = all(type(at[end]) is int and -1000 <= at[end] <= 1000 for end in ('from', 'to'))
    return at if whole else None


def _part(check, raw, where):
    """One part as stored, or None when it changes nothing."""
    bad = LooksError('PART_OUT_OF_SHAPE', '%s: that part is not one the page can draw.' % where)
    if not isinstance(raw, dict) or set(raw) - set(PART_KEYS) or _at(raw.get('at')) is None:
        raise bad
    out = {'at': _at(raw['at'])}
    for key, value in raw.items():
        if key == 'at' or value is None or value == '':
            continue
        if key == 'colour':
            out[key] = check.paint(value, where)
        elif key == 'fill':
            out[key] = check.colour(value, where)
        elif key == 'font':
            out[key] = check.font(value, where)
        elif key == 'italic':
            if not isinstance(value, bool):
                raise bad
            if value:
                out[key] = True
        elif _within(value, *PART_RANGES[key]):
            out[key] = value
        else:
            raise bad
    return out if len(out) > 1 else None


def _parts(check, raw, where):
    if not isinstance(raw, list):
        raise LooksError('PART_OUT_OF_SHAPE', '%s: the parts must be a list.' % where)
    if len(raw) > MAX_PARTS:
        raise LooksError('TOO_MANY_PARTS', '%s: at most %d parts.' % (where, MAX_PARTS),
                         max=MAX_PARTS)
    return [part for part in (_part(check, item, where) for item in raw) if part]


def _swap(check, raw, where=''):
    """The page's swap, or with `where` one piece's own."""
    of = '%s: ' % where if where else ''
    _unknown(_dict(raw, of + 'The swap'), ('colours', 'fonts'), of + 'The swap')
    out = {}
    colours = _dict(raw.get('colours') or {}, of + 'The colour swap')
    fonts = _dict(raw.get('fonts') or {}, of + 'The font swap')
    if len(colours) + len(fonts) > MAX_SWAPS:
        raise LooksError('LOOKS_TOO_MANY_SWAPS', '%sAt most %d colours and fonts can be swapped.'
                         % (of, MAX_SWAPS), max=MAX_SWAPS)
    for old, new in colours.items():
        if not (isinstance(old, str) and _HEX.match(old)):
            raise LooksError('LOOKS_BAD_SWAP', of + 'A swapped colour is named #RRGGBB.')
        out.setdefault('colours', {})[old.lower()] = check.colour(new, '%sThe colour %s' % (of, old))
    for old, new in fonts.items():
        if not (isinstance(old, str) and _FAMILY.match(old.strip())):
            raise LooksError('LOOKS_BAD_SWAP', of + 'A swapped font is named as the file writes it.')
        name = old.strip().lower()
        out.setdefault('fonts', {})[name] = check.font(new, '%sThe font %s' % (of, name))
    return out


# --------------------------------------------------------------------------
# Added pieces
# --------------------------------------------------------------------------

@contextmanager
def _about(check, **at):
    """Whatever is refused inside names what it was about."""
    check.at = at
    try:
        yield
    except LooksError as err:
        err.data = dict(at, **err.data)
        raise
    finally:
        check.at = {}


def _bad_added(where, why, problem, **data):
    """`problem` says which of the many reasons, for the screen's own sentence."""
    return LooksError('ADDED_OUT_OF_SHAPE', '%s: %s' % (where, why), problem=problem, **data)


def _added_row(check, raw):
    """(the id the screen gave, the row without it, the group it named)."""
    where = 'The added piece'
    if not isinstance(raw, dict) or set(raw) - set(ADDED_KEYS):
        raise _bad_added(where, 'it has settings the page cannot draw.', 'settings')
    name = raw.get('name') or ''
    if not _words(name, MAX_NAME):
        raise _bad_added(where, 'its name is at most %d characters.' % MAX_NAME, 'name',
                         max=MAX_NAME)
    if name:
        where = 'The added piece %s' % name
    kind = raw.get('kind')
    if kind not in ADDED_KINDS:
        raise _bad_added(where, 'it is a picture, words or a shape.', 'kind')
    given = raw.get('id') or ''
    if given and not (isinstance(given, str) and design_binding.added_id(
            design_binding.added_selector(given))):
        raise _bad_added(where, 'that is not an id.', 'id')
    box = raw.get('box')
    if not (isinstance(box, list) and len(box) == 4
            and all(_within(n, -8000 if i < 2 else 1, 8000) for i, n in enumerate(box))):
        raise _bad_added(where, 'its box is a left, a top, a width and a height.', 'box')
    over = raw.get('over')
    order = raw.get('order') or 0
    if not (over is None or isinstance(over, bool)) or type(order) is not int \
            or not -1000 <= order <= 1000:
        raise _bad_added(where, 'over is yes or no and order is a whole number.', 'order')
    row = {'kind': kind, 'name': name, 'box': box, 'over': over is not False, 'order': order}
    for key in ('words', 'picture', 'shape'):
        value = raw.get(key)
        if value is None or value == '':
            continue
        # The page rounds the corners of any kind; words and pictures are their own kind's.
        if key != 'shape' and key != kind:
            raise _bad_added(where, 'a %s has no %s.' % (kind, key), 'kind')
        if key == 'picture':
            row[key] = check.picture(value, where)
        elif key == 'words':
            if not _words(value, overlay_vocabulary.OWN_WORDS_MAX):
                raise _bad_added(where, 'its words are at most %d characters.'
                                 % overlay_vocabulary.OWN_WORDS_MAX, 'words',
                                 max=overlay_vocabulary.OWN_WORDS_MAX)
            row[key] = value
        else:
            if value not in SHAPES:
                raise _bad_added(where, 'a shape is a box, a rounded box or a circle.', 'shape')
            row[key] = value
    group = raw.get('group') or ''
    if not isinstance(group, str):
        raise _bad_added(where, 'it cannot follow that.', 'group')
    return given, row, group


def _was(piece, previous):
    """Whether this overlay once had an added piece of this id."""
    return int(piece[1:]) <= previous.get(COUNTER, 0)


def _added(check, raw, previous):
    """(rows, {id the screen used: id it has}, the highest id given so far).

    A row keeps the id it was saved under. Any other id, or none, is new and
    takes the next number."""
    if not isinstance(raw, list):
        raise _bad_added('The added pieces', 'they must be a list.', 'settings')
    if len(raw) > MAX_ADDED:
        raise LooksError('TOO_MANY_ADDED', 'At most %d pieces can be added.' % MAX_ADDED, max=MAX_ADDED)
    before = {row['id']: row for row in previous.get('added') or []}
    counter = previous.get(COUNTER, 0)
    rows, given, groups = [], {}, []
    for item in raw:
        named = item.get('id') if isinstance(item, dict) else None
        with _about(check, added=str(named or '')[:20]):
            asked, row, group = _added_row(check, item)
        if asked and asked in given:
            raise _bad_added('The added pieces', 'two of them have the same id.', 'id')
        if asked in before:
            if before[asked]['kind'] != row['kind']:
                raise _bad_added('The added piece %s' % asked, 'it cannot become another kind.', 'kind', added=asked)
            made = asked
        else:
            counter += 1
            made = 'a%d' % counter
        if asked:
            given[asked] = made
        rows.append(dict({'id': made}, **row))
        groups.append(group)

    sent = {made: asked for asked, made in given.items()}   # a refusal names what was sent
    for row, group in zip(rows, groups):
        piece = design_binding.added_id(group)
        if piece:
            if piece in given and given[piece] != row['id']:
                row['group'] = design_binding.added_selector(given[piece])
            elif piece in given or not _was(piece, previous):
                raise _bad_added('The added piece %s' % row['id'], 'it cannot follow that.', 'group',
                                 added=sent.get(row['id'], row['id']))
        elif group:
            if not design_binding.well_formed(group):
                raise _bad_added('The added piece %s' % row['id'], 'it cannot follow that.', 'group',
                                 added=sent.get(row['id'], row['id']))
            row['group'] = group
    _no_circles(rows, sent)
    return rows, given, counter


def _no_circles(rows, sent):
    """An added piece cannot follow one that follows it back."""
    follows = {row['id']: design_binding.added_id(row.get('group') or '') for row in rows}
    for row in rows:
        seen, at = set(), row['id']
        while at:
            if at in seen:
                raise _bad_added('The added piece %s' % (row['name'] or row['id']),
                                 'the pieces it follows go round in a circle.', 'circle',
                                 added=sent.get(row['id'], row['id']))
            seen.add(at)
            at = follows.get(at)


def shown(looks):
    """The looks as a screen or a page gets them."""
    return {key: value for key, value in (looks or {}).items() if key != COUNTER}


def _kit(check, raw):
    out = {}
    for key, value in _dict(raw, 'The kit values').items():
        where = 'The kit value %s' % str(key)[:40]
        if value is None or value == '':
            continue
        with _about(check, kit_key=str(key)[:40]):
            if key in check.colour_keys:
                if str(value).startswith('kit:'):
                    raise LooksError('LOOKS_BAD_COLOUR', '%s: give a colour, not a kit name.' % where)
                out[key] = check.colour(value, where)
            elif key in check.font_keys:
                out[key] = check.font(value, where, kit_allowed=False)
            else:
                raise LooksError('LOOKS_UNKNOWN_KIT_KEY', 'The kit has nothing called "%s".'
                                 % str(key)[:40])
    return out


def check_size(looks):
    """The caps on a whole set, also used when a kit apply adds to one."""
    swap = looks.get('swap') or {}
    if len(looks.get('pieces') or {}) > MAX_PIECES:
        raise LooksError('LOOKS_TOO_MANY_PIECES', 'At most %d pieces can be changed.' % MAX_PIECES,
                         max=MAX_PIECES)
    if len(swap.get('colours') or {}) + len(swap.get('fonts') or {}) > MAX_SWAPS:
        raise LooksError('LOOKS_TOO_MANY_SWAPS', 'At most %d colours and fonts can be swapped.'
                         % MAX_SWAPS, max=MAX_SWAPS)
    size = len(json.dumps(looks, separators=(',', ':')).encode('utf-8'))
    if size > MAX_BYTES:
        raise LooksError('LOOKS_TOO_LARGE', 'These changes come to %d KB and at most %d KB can be '
                         'saved.' % (math.ceil(size / 1024), MAX_BYTES // 1024),
                         size=math.ceil(size / 1024), max=MAX_BYTES // 1024)


def clean(raw, owner, kit=None, previous=None):
    """Looks as they are stored (empty parts left out), or a LooksError.
    `previous` is what the overlay holds now: the added ids come from it."""
    _unknown(_dict(raw, 'The looks'), ('pieces', 'swap', 'kit', 'added'), 'The looks')
    check = _Check(owner, kit if kit is not None else production_kit.of(owner))
    previous = previous or {}
    added, given, counter = _added(
        check, [] if raw.get('added') is None else raw['added'], previous)
    out = {}
    pieces = _dict(raw.get('pieces') or {}, 'The pieces')
    if len(pieces) > MAX_PIECES:
        raise LooksError('LOOKS_TOO_MANY_PIECES', 'At most %d pieces can be changed.' % MAX_PIECES,
                         max=MAX_PIECES)
    for selector, settings in pieces.items():
        sent = selector
        own = design_binding.added_id(selector)
        if own in given:
            selector = design_binding.added_selector(given[own])
        elif own and _was(own, previous):
            continue   # its added piece was taken away
        elif own or not design_binding.well_formed(selector):
            raise LooksError('LOOKS_BAD_SELECTOR', 'The piece "%s" is not one the page can name.'
                             % str(selector)[:80])
        with _about(check, piece=sent):
            piece = _piece(check, selector, settings)
        if piece:
            out.setdefault('pieces', {})[selector] = piece
    swap = _swap(check, raw.get('swap') or {})
    if swap:
        out['swap'] = swap
    own = _kit(check, raw.get('kit') or {})
    if own:
        out['kit'] = own
    if added:
        out['added'] = added
    if counter:
        out[COUNTER] = counter
    check.assets()
    check_size(out)
    return out


# --------------------------------------------------------------------------
# What the page is served with
# --------------------------------------------------------------------------

def stamp(looks, kit):
    """Moves when what a page applies moves; '' when there is nothing to apply."""
    looks = shown(looks)
    kit = None if production_kit.is_empty(kit) else kit
    if not looks and kit is None:
        return ''
    return production_kit.digest([looks or {}, kit])


def version(overlay):
    """What a save of the looks or the wiring says it was made from. It moves with
    anything either could write over: the looks, the wiring, the file."""
    return production_kit.digest([overlay.looks or {}, overlay.bindings or [], overlay.file.name])


def fonts_for(owner, looks, kit, request):
    """`[{key, family, url}]` for every font the looks or the kit name, built in
    ones included: the overlay page has no other copy of them."""
    named = set(production_kit.values(kit).values())

    def note(kind, value):
        if kind == 'font':
            named.add(value)
        return value

    _walk(looks, note)   # pieces, their parts and swaps, the page's swap, the kit
    faces = [{k: face[k] for k in ('key', 'family', 'url')}
             for face in production_kit.builtin_fonts(request) if face['key'] in named]
    ids = {int(v[6:]) for v in named if v.startswith('asset:')}
    if not ids:
        return faces
    field = 'event' if type(owner).__name__ == 'Event' else 'tournament'
    rows = StudioAsset.objects.filter(pk__in=ids, kind='font', **{field: owner}).order_by('pk')
    return faces + [{'key': 'asset:%d' % row.pk, 'family': 'VentAsset%d' % row.pk,
             'url': request.build_absolute_uri(row.file.url)} for row in rows if row.file]


# --------------------------------------------------------------------------
# Every value in a set of looks that points at something else
# --------------------------------------------------------------------------

def _walk(looks, change):
    """The looks with every reference passed through `change(kind, value)`,
    `kind` being colour (a paint too), font or picture. None drops that one
    property, and whatever it leaves empty goes with it."""

    def props(found):
        """One piece, or one part of a piece."""
        out = {}
        for key, value in found.items():
            if key in ('colour', 'fill', 'stroke'):
                value = change('colour', value)
            elif key in ('font', 'picture'):
                value = change(key, value)
            elif key == 'parts':
                value = [p for p in (props(part) for part in value) if set(p) - {'at'}] or None
            elif key == 'swap':
                value = swap(value) or None
            if value is not None:
                out[key] = value
        return out

    def swap(found):
        out = {}
        for part, changes in found.items():
            kind = 'font' if part == 'fonts' else 'colour'
            kept = {name: change(kind, value) for name, value in changes.items()}
            kept = {name: value for name, value in kept.items() if value is not None}
            if kept:
                out[part] = kept
        return out

    out = {k: v for k, v in looks.items() if k not in ('pieces', 'swap', 'kit', 'added')}
    pieces = {s: props(p) for s, p in (looks.get('pieces') or {}).items()}
    pieces = {s: p for s, p in pieces.items() if p}
    if pieces:
        out['pieces'] = pieces
    whole = swap(looks.get('swap') or {})
    if whole:
        out['swap'] = whole
    own = {key: change('colour' if str(value).startswith('#') else 'font', value)
           for key, value in (looks.get('kit') or {}).items()}
    own = {k: v for k, v in own.items() if v is not None}
    if own:
        out['kit'] = own
    added = []
    for row in looks.get('added') or []:
        row = dict(row)
        if 'picture' in row:
            row['picture'] = change('picture', row['picture'])
            if row['picture'] is None:
                del row['picture']
        added.append(row)
    if added:
        out['added'] = added
    return out


def remap_assets(looks, ids):
    """Looks with each asset id swapped for `ids[old]`, for a copy that takes
    its own assets. A reference to a file that was not copied is dropped."""
    def change(kind, value):
        if kind == 'font' and value.startswith('asset:'):
            new = ids.get(int(value[6:]))
            return 'asset:%d' % new if new else None
        if kind == 'picture' and value.isdecimal():
            new = ids.get(int(value))
            return str(new) if new else None
        return value

    return _walk(looks, change)


def _asset_of(kind, value):
    """The studio file a value names, or None."""
    if kind == 'font' and value.startswith('asset:'):
        return int(value[6:])
    if kind == 'picture' and value.isdecimal():
        return int(value)
    return None


def references(looks):
    """`[(kind, place, asset id)]` for every studio file the looks name. `kind`
    is piece (place: its selector), added (its name), swap (the name as the file
    writes it) or kit (the kit key)."""
    found = []

    def read(part, kind, place):
        def note(what, value):
            asset = _asset_of(what, value)
            if asset is not None:
                found.append((kind, place, asset))
            return value

        _walk(part, note)

    added = {row['id']: row.get('name') or row['id'] for row in looks.get('added') or []}
    for selector, settings in (looks.get('pieces') or {}).items():
        own = design_binding.added_id(selector)
        read({'pieces': {selector: settings}}, 'added' if own in added else 'piece',
             added.get(own, selector))
    for row in looks.get('added') or []:
        read({'added': [row]}, 'added', added[row['id']])
    for part, changes in (looks.get('swap') or {}).items():
        for name, value in changes.items():
            read({'swap': {part: {name: value}}}, 'swap', name)
    for key, value in (looks.get('kit') or {}).items():
        read({'kit': {key: value}}, 'kit', key)
    return found


def without_asset(looks, asset_id):
    """Looks with nothing naming this studio file. An added picture that used it
    stays, empty."""
    return _walk(looks, lambda kind, value:
                 None if _asset_of(kind, value) == asset_id else value)


def prune(looks, kit):
    """Looks without anything that names an entry `kit` does not hold."""
    colours = production_kit.keys(kit, 'colours')
    fonts = production_kit.keys(kit, 'fonts')

    def gone(value):
        if isinstance(value, str) and value.startswith('kit:') and value not in KIT_PICTURES:
            return value[4:] not in colours and value[4:] not in fonts
        return False

    def change(kind, value):
        if isinstance(value, dict):
            return None if any(gone(stop[0]) for stop in value.get('stops') or []) else value
        return None if gone(value) else value

    own = {k: v for k, v in (looks.get('kit') or {}).items() if k in colours or k in fonts}
    return _walk(dict(looks, kit=own), change)


# --------------------------------------------------------------------------
# What the file is drawn with
# --------------------------------------------------------------------------

_DATA_URI = re.compile(r'url\(\s*["\']?data:[^)]*\)', re.I)
_BLOCKS = re.compile(r'<style[^>]*>(.*?)</style>', re.I | re.S)
_INNER = re.compile(r'\{([^{}]*)\}')
_STYLE_ATTR = re.compile(r'\sstyle\s*=\s*("([^"]*)"|\'([^\']*)\')', re.I)
_PAINT_ATTR = re.compile(r'\s(?:fill|stroke)\s*=\s*["\']([^"\']+)["\']', re.I)
_DECL = re.compile(r'([-\w]+)\s*:\s*([^;]+)')
_KIT_VAR = re.compile(r'var\(\s*--kit-([a-z0-9-]+)\s*(?:,(?:[^()]|\([^()]*\))*)?\)', re.I)
_COLOUR = re.compile(r'#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![0-9a-z_-])'
                     r'|rgba?\(([^()]*)\)', re.I)
_GENERIC = {'serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui', 'inherit',
            'initial', 'unset', '-apple-system', 'ui-sans-serif', 'ui-monospace'}
MOST_COLOURS, MOST_FONTS = 24, 12


def _as_hex(match):
    """One written colour as #RRGGBB, or None when it is fully transparent."""
    text = match.group(0)
    if text.startswith('#'):
        digits = text[1:]
        if len(digits) in (3, 4):
            digits = ''.join(c * 2 for c in digits)
        if len(digits) == 8 and digits[6:] == '00':
            return None
        return '#' + digits[:6].upper()
    parts = [p for p in re.split(r'[\s,/]+', match.group(1).strip()) if p]
    try:
        channels = [float(p.rstrip('%')) * (2.55 if p.endswith('%') else 1) for p in parts[:3]]
        if len(channels) != 3 or (len(parts) > 3 and float(parts[3].rstrip('%')) == 0):
            return None
        return '#%02X%02X%02X' % tuple(max(0, min(255, round(c))) for c in channels)
    except (ValueError, OverflowError):   # round() of nan or inf
        return None


def palette(markup):
    """`{colours: [{value, count}], fonts: [{name, count}]}`, most used first.
    A kit variable is named `kit:<key>`, whatever it falls back to."""
    text = _DATA_URI.sub('url()', markup)
    declarations = []
    for block in _BLOCKS.findall(text):
        for inner in _INNER.findall(re.sub(r'/\*.*?\*/', ' ', block, flags=re.S)):
            declarations += _DECL.findall(inner)
    for match in _STYLE_ATTR.finditer(text):
        declarations += _DECL.findall(match.group(2) or match.group(3) or '')
    declarations += [('fill', value) for value in _PAINT_ATTR.findall(text)]

    colours, fonts, spelt = {}, {}, {}

    def count(table, key):
        table[key] = table.get(key, 0) + 1

    for prop, value in declarations:
        if prop.lower() == 'font-family':
            first = value.replace('!important', '').strip()
            kit = _KIT_VAR.match(first)
            if kit:
                name = 'kit:' + kit.group(1).replace('-', '_')
            else:
                name = first.split(',')[0].strip().strip('"\'')
                if not name or name.lower() in _GENERIC or name.startswith('var('):
                    continue
            spelt.setdefault(name.lower(), name)
            count(fonts, name.lower())
            continue

        def kit_colour(found):
            key = found.group(1).replace('-', '_')
            if not key.startswith('font_'):
                count(colours, 'kit:' + key)
            return ' '

        rest = _KIT_VAR.sub(kit_colour, value)
        for match in _COLOUR.finditer(rest):
            hex_value = _as_hex(match)
            if hex_value:
                count(colours, hex_value)

    def ranked(table, most):
        return sorted(table.items(), key=lambda item: -item[1])[:most]

    return {'colours': [{'value': v, 'count': n} for v, n in ranked(colours, MOST_COLOURS)],
            'fonts': [{'name': spelt[k], 'count': n} for k, n in ranked(fonts, MOST_FONTS)]}


# --------------------------------------------------------------------------
# A replaced file
# --------------------------------------------------------------------------

_STEP = re.compile(r'([A-Za-z][A-Za-z0-9-]*)?((?:[#.][-\w]+|:nth-(?:of-type|child)\(\d+\))*)\Z')
_PART = re.compile(r'([#.])([-\w]+)|:nth-(of-type|child)\((\d+)\)')


def _is(node, step):
    tag, rest = _STEP.match(step).groups()
    if tag and node.tag != tag.lower():
        return False
    for mark, name, which, number in _PART.findall(rest):
        if mark == '#':
            if node.attrs.get('id') != name:
                return False
        elif mark == '.':
            if name not in (node.attrs.get('class') or '').split():
                return False
        else:
            if node.parent is None:
                return False
            row = [c for c in node.parent.children if which == 'child' or c.tag == node.tag]
            if row.index(node) + 1 != int(number):
                return False
    return True


def _matches(node, steps):
    for step in reversed(steps):
        if node is None or node.tag == '#root' or not _is(node, step):
            return False
        node = node.parent
    return True


def _present(markup, selectors):
    """Which of these selectors name something written in the file."""
    nodes, stack = [], [design_binding._parse(markup)]
    while stack:
        node = stack.pop()
        nodes.extend(node.children)
        stack.extend(node.children)
    return {s for s in selectors if any(_matches(n, s.split(' > ')) for n in nodes)}


def lost(old_markup, new_markup, looks):
    """The changed pieces that the old file held and the new one does not, then
    the added pieces that followed one of those (the page hides them). A piece a
    script draws is in neither file, so it is never reported."""
    looks = looks or {}
    # An added piece is the overlay's own, never the file's.
    selectors = [s for s in looks.get('pieces') or {} if not design_binding.added_id(s)]
    rows = looks.get('added') or []
    groups = [row['group'] for row in rows
              if row.get('group') and not design_binding.added_id(row['group'])]
    if not (selectors or groups):
        return []
    named = set(selectors) | set(groups)
    gone = _present(old_markup, named) - _present(new_markup, named)
    hidden = set()
    while True:   # a piece may follow an added piece that is itself hidden
        more = {design_binding.added_selector(row['id']) for row in rows
                if row.get('group') in gone | hidden} - hidden
        if not more:
            break
        hidden |= more
    return sorted(gone & set(selectors)) + sorted(hidden)
