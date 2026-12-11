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
own page. They are checked against the parsed file, so a binding always points
at something that exists.
"""
from html.parser import HTMLParser

MAX_ELEMENTS = 400
MAX_BINDINGS = 200
KINDS = ('text', 'src', 'show', 'repeat')
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source',
        'track', 'wbr'}
SKIP = {'script', 'style', 'head', 'title', 'noscript', 'template', 'svg'}


class _Node:
    __slots__ = ('tag', 'attrs', 'children', 'parent', 'text')

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children, self.text = [], ''


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node('#root', [], None)
        self.at = self.root

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, self.at)
        self.at.children.append(node)
        if tag not in VOID:
            self.at = node

    def handle_startendtag(self, tag, attrs):
        self.at.children.append(_Node(tag, attrs, self.at))

    def handle_endtag(self, tag):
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
    return tree.root


def _body(root):
    stack = [root]
    while stack:
        node = stack.pop(0)
        if node.tag == 'body':
            return node
        stack.extend(node.children)
    return root


def _step(node):
    if node.attrs.get('id'):
        return '#%s' % node.attrs['id']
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


def _is_picture(node):
    return node.tag == 'img' or 'background-image' in (node.attrs.get('style') or '')


def _sample(node):
    return node.text.strip()[:60]


def _rows_of(node):
    """Children that repeat: two or more element children sharing tag and class."""
    kids = [c for c in node.children if c.tag not in SKIP]
    if len(kids) < 2:
        return None
    sig = _signature(kids[0])
    same = [k for k in kids if _signature(k) == sig]
    return same if len(same) >= 2 and len(same) >= len(kids) - 1 else None


def _fields_in(row, out, depth=0):
    """Texts and pictures inside one row, addressed from the row."""
    for child in row.children:
        if child.tag in SKIP:
            continue
        if _is_picture(child):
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
        rows = None if inside_repeat else _rows_of(node)
        if rows is not None and node is not body:
            selector = path_of(node, None)
            if selector not in seen:
                seen.add(selector)
                out.append({'selector': selector, 'kind': 'repeat', 'tag': node.tag,
                            'sample': '%d rows' % len(rows), 'rows': len(rows),
                            'row_fields': _fields_in(rows[0], [])})
        for child in node.children:
            if child.tag in SKIP:
                continue
            if not inside_repeat and rows is None:
                selector = path_of(child, None)
                if _is_picture(child) and selector not in seen:
                    seen.add(selector)
                    out.append({'selector': selector, 'kind': 'src', 'tag': child.tag, 'sample': ''})
                elif child.text.strip() and selector not in seen:
                    seen.add(selector)
                    out.append({'selector': selector, 'kind': 'text', 'tag': child.tag,
                                'sample': _sample(child)})
            visit(child, inside_repeat or rows is not None)

    visit(body, False)
    return out


# ---------------------------------------------------------------------------
# The fields a design can point at. One list, read by the studio's picker and
# by the check below, so a field offered is always a field the feed carries.
# ---------------------------------------------------------------------------

GROUPS = ('Match on air', 'Up next', 'Tournament', 'Clock', 'Champion and MVP',
          'Final places', 'Lists and tables')

FITS = ('cover', 'contain')
POSITIONS = ('center', 'top')


def field_catalogue(places=8):
    """Every field a design can point at, in plain words, grouped the way an
    organiser thinks of the broadcast. `group` is one of GROUPS."""
    f = []

    def add(group, key, label, kind='text'):
        f.append({'key': key, 'label': label, 'kind': kind, 'group': group})

    g = 'Match on air'
    for side, word in (('home', 'Home'), ('away', 'Away')):
        add(g, 'on_air.match.%s.name' % side, '%s player or team name' % word)
        add(g, 'on_air.match.%s.score' % side, '%s score' % word)
        add(g, 'on_air.match.%s.logo' % side,
            '%s picture (player photo, or team logo in team games)' % word, 'picture')
        add(g, 'on_air.match.%s.tag' % side, '%s short name' % word)
        add(g, 'on_air.match.%s.penalties' % side, '%s penalties' % word)
    add(g, 'on_air.match.round_label', 'Round (Final, Semi-finals, ...)')
    add(g, 'on_air.match.round_number', 'Round number')
    add(g, 'on_air.match.match_number', 'Match number')
    add(g, 'on_air.station', 'Station')

    g = 'Up next'
    for side, word in (('home', 'Home'), ('away', 'Away')):
        add(g, 'on_air.next.%s.name' % side, 'Next match, %s player or team name' % word.lower())
        add(g, 'on_air.next.%s.logo' % side, 'Next match, %s picture' % word.lower(), 'picture')
    add(g, 'on_air.next.round_label', 'Next match round')

    g = 'Tournament'
    add(g, 'tournament.title', 'Tournament name')
    add(g, 'tournament.logo', 'Tournament logo', 'picture')
    add(g, 'tournament.banner', 'Tournament banner', 'picture')
    add(g, 'tournament.prize_pool', 'Prize pool')
    add(g, 'tournament.venue', 'Venue')

    g = 'Clock'
    add(g, 'clock.text', 'Clock (minutes:seconds)')
    add(g, 'clock.label', 'Clock label')

    g = 'Champion and MVP'
    add(g, 'knockout.champion.name', 'Champion name')
    add(g, 'knockout.champion.logo', 'Champion picture', 'picture')
    add(g, 'knockout.mvp.name', 'MVP name')
    add(g, 'knockout.mvp.logo', 'MVP picture', 'picture')
    add(g, 'knockout.mvp.note', 'MVP, why')

    g = 'Final places'
    for i in range(places):
        n = i + 1
        add(g, 'knockout.places.%d.name' % i, 'Place %d name' % n)
        add(g, 'knockout.places.%d.logo' % i, 'Place %d picture' % n, 'picture')
        add(g, 'knockout.places.%d.prize' % i, 'Place %d prize' % n)

    g = 'Lists and tables'
    for key, label in (('knockout.places', 'The places, one row each'),
                       ('knockout.results_today', "Today's results, one row each"),
                       ('knockout.stations', 'The stations, one row each'),
                       ('standings', 'Group tables, one row each')):
        add(g, key, label, 'list')
    return f


ROW_FIELDS = {
    'knockout.places': ['place', 'name', 'logo', 'prize_label', 'prize', 'tag', 'qualified'],
    'knockout.results_today': ['home.name', 'home.logo', 'home.score', 'home.penalties',
                               'away.name', 'away.logo', 'away.score', 'away.penalties',
                               'round', 'station'],
    'knockout.stations': ['name', 'now.home.name', 'now.away.name', 'now.home.score',
                          'now.away.score', 'next.home.name', 'next.away.name'],
    'standings': ['place', 'name', 'logo', 'tag', 'played', 'won', 'lost', 'points'],
}


class BindingError(ValueError):
    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code, self.detail = code, detail


def clean_bindings(markup, raw):
    """The bindings to store, or BindingError. Every selector must exist in the
    file, every field must be one the feed carries."""
    if not isinstance(raw, list):
        raise BindingError('BINDINGS_NOT_A_LIST')
    if len(raw) > MAX_BINDINGS:
        raise BindingError('TOO_MANY_BINDINGS')
    found = {e['selector']: e for e in elements(markup)}
    fields = {f['key']: f for f in field_catalogue()}
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise BindingError('BINDING_NOT_AN_OBJECT')
        selector = str(item.get('selector') or '').strip()
        kind = str(item.get('kind') or '').strip()
        field = str(item.get('field') or '').strip()
        if selector not in found:
            raise BindingError('UNKNOWN_ELEMENT', selector)
        if kind not in KINDS:
            raise BindingError('UNKNOWN_KIND', kind)
        if field not in fields:
            raise BindingError('UNKNOWN_FIELD', field)
        if kind == 'repeat' and fields[field]['kind'] != 'list':
            raise BindingError('NOT_A_LIST', field)
        if kind != 'repeat' and fields[field]['kind'] == 'list':
            raise BindingError('LIST_NEEDS_A_REPEAT', field)
        row = {'selector': selector, 'kind': kind, 'field': field}
        try:
            row['delay_ms'] = max(0, min(10000, int(item.get('delay_ms') or 0)))
        except (TypeError, ValueError):
            raise BindingError('BAD_DELAY')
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
            allowed = set(ROW_FIELDS.get(field, []))
            inside = {r['selector'] for r in found[selector].get('row_fields', [])}
            rows = []
            for sub in item.get('row_fields') or []:
                s_sel = str((sub or {}).get('selector') or '').strip()
                s_field = str((sub or {}).get('field') or '').strip()
                s_kind = str((sub or {}).get('kind') or 'text').strip()
                if s_sel not in inside:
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
            # many: a leaderboard made for eight does not grow to sixteen.
            try:
                limit = int(item.get('limit') or found[selector].get('rows') or 0)
            except (TypeError, ValueError):
                raise BindingError('BAD_LIMIT')
            row['limit'] = max(1, min(64, limit or 1))
        out.append(row)
    return out


ANIMATION_DEFAULT = {'play': 0, 'hidden': False, 'hold': False, 'replay_on_change': True}


def animation_of(overlay):
    return dict(ANIMATION_DEFAULT, **(overlay.animation or {}))
