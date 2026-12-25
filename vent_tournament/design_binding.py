"""Binding an uploaded design to the tournament, element by element (build list B9).

Layo, 3 December 2026 (inbox 608-10): "we should be able to connect data from the
site to elements in the design, so that if we upload a leaderboard animation, we
can decide where first goes, where mvp goes, where the image of the player goes,
control the animation etc."

A designer's file is not marked up for V-ENT. So after upload the studio reads
the file and lists what in it could carry data: the texts, the pictures, and
the blocks that repeat (a leaderboard's rows). The organiser points each at a
field from the feed ("first place's name", "the MVP's picture", "the score on
air") or a list ("the places") and the runtime fills them and repaints on every
change. Nothing is written into the file: the bindings are stored beside it, so
a designer can send a new version and the organiser keeps their wiring as long
as the elements are still there.

Selectors are CSS paths the runtime hands to querySelector inside the design's
own page. The wiring screen normally lists what the DRAWN page holds (inbox
719), because a script fills much of a real design; this static read of the
file is the fallback. The two name an element by one rule
(`tools/fixtures/overlay-selectors.*` holds both to it): `#id` when the id is
unique and usable, else `>` steps from the nearest ancestor with one. A saved
selector must be in the file or be well formed (`well_formed`).
"""
import re
from html.parser import HTMLParser

from . import overlay_vocabulary

MAX_ELEMENTS = 400
MAX_BINDINGS = 200
KINDS = ('text', 'src', 'show', 'repeat')
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source',
        'track', 'wbr'}
SKIP = {'script', 'style', 'head', 'title', 'noscript', 'template', 'svg'}


class _Node:
    __slots__ = ('tag', 'attrs', 'children', 'parent', 'text', 'anchor')

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children, self.text, self.anchor = [], '', ''


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node('#root', [], None)
        self.at = self.root

    def handle_starttag(self, tag, attrs):
        # As a browser does: a row straight inside a table gets its tbody.
        if tag == 'tr' and self.at.tag == 'table':
            self.handle_starttag('tbody', [])
        node = _Node(tag, attrs, self.at)
        self.at.children.append(node)
        if tag not in VOID:
            self.at = node

    def handle_startendtag(self, tag, attrs):
        self.at.children.append(_Node(tag, attrs, self.at))

    def handle_endtag(self, tag):
        if tag == 'table' and self.at.tag == 'tbody':
            self.at = self.at.parent
        walk = self.at
        while walk is not None and walk.tag != tag:
            walk = walk.parent
        if walk is not None and walk.parent is not None:
            self.at = walk.parent

    def handle_data(self, data):
        if data.strip():
            self.at.text += data.strip() + ' '


def _parse(markup):
    tree = _Tree()
    tree.feed(markup or '')
    tree.close()
    _anchor(tree.root)
    return tree.root


#: An id a selector can be written with as it stands.
_ID = re.compile(r'-?[A-Za-z_][A-Za-z0-9_-]*\Z')


def _anchor(root):
    """Mark the nodes a path may start from: a usable id nothing else has."""
    nodes, stack = [], [root]
    while stack:
        node = stack.pop()
        nodes.append(node)
        stack.extend(node.children)
    seen = {}
    for node in nodes:
        key = node.attrs.get('id') or ''
        seen[key] = seen.get(key, 0) + 1
    for node in nodes:
        key = node.attrs.get('id') or ''
        if seen[key] == 1 and _ID.match(key):
            node.anchor = key


def _body(root):
    stack = [root]
    while stack:
        node = stack.pop(0)
        if node.tag == 'body':
            return node
        stack.extend(node.children)
    return root


def _step(node):
    if node.anchor:
        return '#%s' % node.anchor
    same = [c for c in node.parent.children if c.tag == node.tag]
    if len(same) == 1:
        return node.tag
    return '%s:nth-of-type(%d)' % (node.tag, same.index(node) + 1)


def path_of(node, stop):
    """A CSS path from `stop` (exclusive) to `node`, shortest from an id."""
    steps = []
    walk = node
    while walk is not None and walk is not stop and walk.tag != '#root':
        step = _step(walk)
        steps.append(step)
        if step.startswith('#'):
            break
        walk = walk.parent
    return ' > '.join(reversed(steps))


def _signature(node):
    return '%s.%s' % (node.tag, ' '.join(sorted((node.attrs.get('class') or '').split())))


def _picture(node):
    """An img or a video, or a box with a background picture and no words."""
    if node.tag in ('img', 'video'):
        return True
    return not node.text.strip() and 'background-image' in (node.attrs.get('style') or '')


def _sample(node):
    return node.text.strip()[:60]


def _rows_of(node):
    """Children that repeat: two or more sharing tag and class, all but at most
    one. When the odd one comes first (a header row), three or more after it.
    Line breaks are no rows, and a block with words of its own is a text,
    whatever is inside it."""
    if node.text.strip():
        return None
    kids = [c for c in node.children if c.tag not in SKIP and c.tag not in ('br', 'wbr')]
    for start in (0, 1):
        if len(kids) < start + 2:
            return None
        sig = _signature(kids[start])
        same = [k for k in kids if _signature(k) == sig]
        if len(same) >= (3 if start else 2) and len(same) >= len(kids) - 1:
            return same
    return None


def _open_rows(rows):
    """Two of something, or a list of bare items: each is also worth wiring
    alone (a scorebug's two sides are not a table)."""
    return len(rows) < 3 or all(not r.children for r in rows)


def _fields_in(row, out, depth=0):
    """Texts and pictures inside one row, addressed from the row."""
    for child in row.children:
        if child.tag in SKIP:
            continue
        if _picture(child):
            out.append({'selector': path_of(child, row), 'kind': 'src', 'tag': child.tag, 'sample': ''})
        elif child.text.strip() and not [c for c in child.children if c.text.strip()]:
            out.append({'selector': path_of(child, row), 'kind': 'text', 'tag': child.tag, 'sample': _sample(child)})
        if depth < 6:
            _fields_in(child, out, depth + 1)
    return out


def elements(markup):
    """What in a file can carry data. Each entry: selector, kind (text, src,
    repeat), tag, a sample of what it says now, and for a repeat the fields
    inside its first row."""
    body = _body(_parse(markup))
    out, seen = [], set()

    def visit(node, inside_repeat):
        if len(out) >= MAX_ELEMENTS or node.tag in SKIP:
            return
        rows = None if inside_repeat or node is body else _rows_of(node)
        if rows is not None:
            selector = path_of(node, None)
            if selector not in seen:
                seen.add(selector)
                out.append({'selector': selector, 'kind': 'repeat', 'tag': node.tag,
                            'sample': '%d rows' % len(rows), 'rows': len(rows),
                            'row_fields': _fields_in(rows[0], [])})
        hidden = rows if rows is not None and not _open_rows(rows) else ()
        for child in node.children:
            if child.tag in SKIP:
                continue
            skip = inside_repeat or child in hidden
            # One entry per path: a block that repeats is listed as the list
            # (by `visit` below), not also as its own words or background.
            if not skip and _rows_of(child) is None:
                selector = path_of(child, None)
                if _picture(child) and selector not in seen:
                    seen.add(selector)
                    out.append({'selector': selector, 'kind': 'src', 'tag': child.tag, 'sample': ''})
                elif child.text.strip() and selector not in seen:
                    seen.add(selector)
                    out.append({'selector': selector, 'kind': 'text', 'tag': child.tag,
                                'sample': _sample(child)})
            visit(child, skip)

    visit(body, False)
    return out


# ---------------------------------------------------------------------------
# The fields a design can point at live in `overlay_vocabulary`, the one list;
# this module only says how many places, groups and rounds a tournament has.
# ---------------------------------------------------------------------------

FITS = ('cover', 'contain')
POSITIONS = ('center', 'top')

field_catalogue = overlay_vocabulary.catalogue
GROUPS = overlay_vocabulary.GROUPS


def shape_of(tournament):
    """(places, groups, knockout rounds) to offer for one tournament. Read from
    the draw, else from the stages' own settings, so a design can be wired
    before the draw."""
    from . import knockout_feed
    from .stage_settings import is_table

    prizes = tournament.prize_distributions.order_by('-position').values_list('position', flat=True).first()
    stages = list(tournament.stages.order_by('order', 'id'))
    groups = max([s.groups or 0 for s in stages if is_table(s.format)] or [0])
    matches = knockout_feed._main_matches(tournament)
    rounds = len({m.round_number for m in matches})
    if not rounds and (not stages or not is_table(stages[-1].format)):
        entrants = 0
        if len(stages) > 1 and stages[-2].advances:
            entrants = stages[-2].advances * (stages[-2].groups or 1)
        entrants = entrants or tournament.max_number_of_teams or \
            tournament.registrations.filter(status__in=('confirmed', 'pending')).count()
        rounds = max(0, int(entrants) - 1).bit_length()
    return max(8, prizes or 0), groups, rounds


def catalogue_for(owner):
    """The fields offered for one tournament or one event."""
    from .production_access import kind_of

    if kind_of(owner) == overlay_vocabulary.EVENT:
        return overlay_vocabulary.event_catalogue()
    places, groups, rounds = shape_of(owner)
    return overlay_vocabulary.catalogue(places=places, groups=groups, rounds=rounds)


SELECTOR_MAX = 300
_SIMPLE = (r'(?:#-?[A-Za-z_][A-Za-z0-9_-]*|\.-?[A-Za-z_][A-Za-z0-9_-]*'
           r'|:nth-(?:of-type|child)\([1-9][0-9]{0,3}\))')
_COMPOUND = r'(?:[A-Za-z][A-Za-z0-9-]*%s*|%s+)' % (_SIMPLE, _SIMPLE)
_SELECTOR = re.compile(r'%s(?: > %s)*' % (_COMPOUND, _COMPOUND))


def well_formed(selector):
    """A path the drawn page could have named: `#id`, tags, classes,
    `:nth-of-type(n)` or `:nth-child(n)`, joined by ` > `. Nothing else."""
    return len(selector) <= SELECTOR_MAX and _SELECTOR.fullmatch(selector) is not None


_ADDED = re.compile(r'\[data-vent-added="(a[0-9]{1,6})"\]')


def added_selector(piece):
    """How a piece added to a design (inbox 729) is named."""
    return '[data-vent-added="%s"]' % piece


def added_id(selector):
    """The added piece a selector names, or None."""
    found = _ADDED.fullmatch(selector) if isinstance(selector, str) else None
    return found.group(1) if found else None


def _added_fits(piece_kind, kind, entry):
    """A picture takes only picture names, words only words; any added piece
    may be shown or hidden by a name."""
    if kind == 'show':
        return True
    wanted = {'picture': ('src', 'picture'), 'words': ('text', 'text')}.get(piece_kind)
    return wanted == (kind, entry['kind'])


class BindingError(ValueError):
    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code, self.detail = code, detail


def _words_of(item):
    """The organiser's own words: plain text, stored as typed, drawn as text."""
    words = item.get('words', '')
    if not isinstance(words, str):
        raise BindingError('BAD_WORDS')
    if len(words) > overlay_vocabulary.OWN_WORDS_MAX:
        raise BindingError('WORDS_TOO_LONG')
    try:
        words.encode('utf-8')
    except UnicodeEncodeError:  # half of a surrogate pair
        raise BindingError('BAD_WORDS')
    return words


def clean_bindings(markup, raw, kind_of_owner=overlay_vocabulary.TOURNAMENT,
                   added=None, asset_names=()):
    """The bindings to store, or BindingError. Every selector must exist in the
    file or be well formed (the drawn page holds more than the file), and every
    field must be one the feed carries. `added` is `{id: kind}` of the pieces
    added to this design; `asset_names` the owner's studio picture names, which
    an added picture may be wired to as `asset.<name>`."""
    added = added or {}
    if not isinstance(raw, list):
        raise BindingError('BINDINGS_NOT_A_LIST')
    if len(raw) > MAX_BINDINGS:
        raise BindingError('TOO_MANY_BINDINGS')
    found = {e['selector']: e for e in elements(markup)}
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise BindingError('BINDING_NOT_AN_OBJECT')
        selector = str(item.get('selector') or '').strip()
        kind = str(item.get('kind') or '').strip()
        field = overlay_vocabulary.canonical(str(item.get('field') or '').strip())
        entry = overlay_vocabulary.wiring_entry(field, kind_of_owner)
        piece = added_id(selector)
        if (piece not in added if piece
                else selector not in found and not well_formed(selector)):
            raise BindingError('UNKNOWN_ELEMENT', selector[:SELECTOR_MAX])
        if piece and added[piece] == 'picture' and field.startswith('asset.'):
            if field[len('asset.'):] not in asset_names:
                raise BindingError('UNKNOWN_ASSET', field)
            entry = {'kind': 'picture'}
        if kind not in KINDS:
            raise BindingError('UNKNOWN_KIND', kind)
        if entry is None:
            raise BindingError('UNKNOWN_FIELD', field)
        if field == overlay_vocabulary.OWN_WORDS and kind != 'text':
            raise BindingError('OWN_WORDS_NEED_TEXT', kind)
        if kind == 'repeat' and entry['kind'] != 'list':
            raise BindingError('NOT_A_LIST', field)
        if kind != 'repeat' and entry['kind'] == 'list':
            raise BindingError('LIST_NEEDS_A_REPEAT', field)
        if piece and not _added_fits(added[piece], kind, entry):
            raise BindingError('ADDED_WRONG_KIND', field)
        row = {'selector': selector, 'kind': kind, 'field': field}
        try:
            row['delay_ms'] = max(0, min(10000, int(item.get('delay_ms') or 0)))
        except (TypeError, ValueError):
            raise BindingError('BAD_DELAY')
        if field == overlay_vocabulary.OWN_WORDS:
            row['words'] = _words_of(item)
        if kind == 'src':
            fit = str(item.get('fit') or '').strip()
            where = str(item.get('position') or '').strip()
            if fit and fit not in FITS:
                raise BindingError('BAD_FIT', fit)
            if where and where not in POSITIONS:
                raise BindingError('BAD_POSITION', where)
            if fit:
                row['fit'] = fit
            if where:
                row['position'] = where
        if kind == 'repeat':
            allowed = set(overlay_vocabulary.row_fields(field, kind_of_owner))
            allowed.update(overlay_vocabulary.raw_row_fields(field))
            retired = overlay_vocabulary.RETIRED_ROW_FIELDS.get(field, ())
            drawn = found.get(selector, {})
            inside = {r['selector'] for r in drawn.get('row_fields', [])}
            rows = []
            for sub in item.get('row_fields') or []:
                s_sel = str((sub or {}).get('selector') or '').strip()
                s_field = str((sub or {}).get('field') or '').strip()
                s_kind = str((sub or {}).get('kind') or 'text').strip()
                if s_field in retired:
                    continue
                if s_sel not in inside and not well_formed(s_sel):
                    raise BindingError('UNKNOWN_ELEMENT', s_sel)
                if s_field not in allowed:
                    raise BindingError('UNKNOWN_FIELD', s_field)
                if s_kind not in ('text', 'src', 'show'):
                    raise BindingError('UNKNOWN_KIND', s_kind)
                sub_row = {'selector': s_sel, 'kind': s_kind, 'field': s_field}
                if s_kind == 'src':
                    s_fit = str((sub or {}).get('fit') or '').strip()
                    s_pos = str((sub or {}).get('position') or '').strip()
                    if s_fit and s_fit not in FITS:
                        raise BindingError('BAD_FIT', s_fit)
                    if s_pos and s_pos not in POSITIONS:
                        raise BindingError('BAD_POSITION', s_pos)
                    if s_fit:
                        sub_row['fit'] = s_fit
                    if s_pos:
                        sub_row['position'] = s_pos
                rows.append(sub_row)
            row['row_fields'] = rows
            # As many rows as the designer drew, unless the organiser says how
            # many: a leaderboard made for eight does not grow to sixteen. A
            # list only the drawn page knows takes every row.
            try:
                limit = int(item.get('limit') or drawn.get('rows') or 64)
            except (TypeError, ValueError):
                raise BindingError('BAD_LIMIT')
            row['limit'] = max(1, min(64, limit))
        out.append(row)
    return out


ANIMATION_DEFAULT = {'play': 0, 'hidden': False, 'hold': False, 'replay_on_change': True}


def animation_of(overlay):
    return dict(ANIMATION_DEFAULT, **(overlay.animation or {}))
