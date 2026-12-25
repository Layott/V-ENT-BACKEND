"""The production kit: the colours, fonts and logos one show wears.

One kit per tournament or event (model `ProductionKit`). This module is the
only writer. The studio's overlay style, the uploaded overlays and the looks
all ask it. What a value may be (hex, font, picture) is `overlay_style`'s rule,
called here and never copied.

    kit = {"colours": [{key, name, value}], "fonts": [{key, name, value}],
           "logos": {"logo": "default" | "none" | "<asset id>", "logo_secondary": ...}}

An empty value means the design's own.
"""
import hashlib
import json
import re

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from . import overlay_style
from .models import BroadcastElement, ProductionKit, StudioAsset, TournamentOverlay

#: The entries every kit has, in order. Organisers add more; these never go.
FIXED = {
    'colours': (('primary', 'Main colour'), ('secondary', 'Second colour'),
                ('text', 'Text colour')),
    'fonts': (('font_primary', 'Headlines'), ('font_secondary', 'Body text')),
}
MOST = {'colours': 12, 'fonts': 8}
#: What an added entry's key looks like, and the first number it may carry.
ADDED = {'colours': (re.compile(r'colour_(\d{1,3})\Z'), 4),
         'fonts': (re.compile(r'font_(\d{1,3})\Z'), 3)}
NAME_MAX = 40
#: The role whose value rule `overlay_style` applies to each group.
RULE_ROLE = {'colours': 'primary', 'fonts': 'font_primary'}

#: The faces that ship with V-ENT, the ones the frontend's designed overlays
#: draw (src/lib/overlays/engine.js FONTS). `file` is under
#: `static/overlay-fonts/`, so an overlay served from this host can load it.
BUILTIN_FONTS = (
    {'key': 'clash', 'label': 'Clash Grotesk', 'file': 'ClashGrotesk-Bold.woff2'},
    {'key': 'pixel', 'label': 'Pixel', 'file': 'silkscreen-700.woff2'},
    {'key': 'astronum', 'label': 'Astronum', 'file': 'Astronum-Black.otf'},
    {'key': 'monument', 'label': 'Monument Extended', 'file': 'monumentextended-regular.otf'},
    {'key': 'barlow', 'label': 'Barlow Condensed', 'file': 'BarlowCondensed-ExtraBold.ttf'},
)
BUILTIN_KEYS = tuple(f['key'] for f in BUILTIN_FONTS)
#: V-ENT's own logo, what "default" means. The frontend serves it.
VENT_LOGO = '/overlays/v-ent-logo-white.png'


class KitError(ValueError):
    """`data` is what a screen builds its own sentence from: `kit_key`, `max`."""

    def __init__(self, code, message, **data):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def builtin_fonts(request):
    """`[{key, label, family, url}]`. The family is our own, so a face a file
    carries under its real name is never replaced by ours."""
    return [{'key': f['key'], 'label': f['label'], 'family': 'VentFace%s' % f['key'].title(),
             'url': request.build_absolute_uri('/static/overlay-fonts/%s' % f['file'])}
            for f in BUILTIN_FONTS]


def empty():
    return {
        'colours': [{'key': k, 'name': n, 'value': ''} for k, n in FIXED['colours']],
        'fonts': [{'key': k, 'name': n, 'value': ''} for k, n in FIXED['fonts']],
        'logos': {key: '' for key in overlay_style.PICTURES},
    }


def row_of(owner):
    """The owner's ProductionKit row, or None. Cached on the owner instance."""
    try:
        return owner.production_kit
    except ObjectDoesNotExist:
        return None


def of(owner):
    """The whole kit, the five fixed entries included."""
    row = row_of(owner) if owner is not None else None
    if row is None or not row.data:
        return empty()
    return row.data


def is_empty(kit):
    return (not any(e['value'] for group in ('colours', 'fonts') for e in kit[group])
            and not any(kit['logos'].values()))


def values(kit):
    """`{key: value}` for every colour and font entry, empty ones included."""
    return {e['key']: e['value'] for group in ('colours', 'fonts') for e in kit[group]}


def keys(kit, group):
    return {e['key'] for e in kit[group]}


def style_of(owner):
    """The studio's overlay style shape, `{role: value}`, set values only."""
    kit = of(owner)
    found = dict(values(kit), **kit['logos'])
    return {role: found[role] for role in overlay_style.ROLES if found.get(role)}


def digest(value):
    """A short text that changes when `value` does."""
    raw = json.dumps(value, sort_keys=True)
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]


def version(kit):
    """What a save of the kit says it was made from."""
    return digest(kit)


def _field(owner):
    return 'event' if type(owner).__name__ == 'Event' else 'tournament'


def lock(owner):
    """Every writer of the kit, and of a studio file the kit or the looks name,
    waits here, first thing inside its transaction. Returns the owner's overlays,
    locked. The kit is read again afterwards."""
    # The owner's row, because there may be no kit row yet.
    type(owner).objects.select_for_update().filter(pk=owner.pk).values_list('pk').first()
    overlays = list(TournamentOverlay.objects.select_for_update()
                    .filter(**{_field(owner): owner}).order_by('pk'))
    owner._state.fields_cache.pop('production_kit', None)
    return overlays


def uses(owner):
    """`{asset id: [places]}` for every studio file an overlay or the kit names.
    One read of the overlays, the kit and the named files, however many there are.
    A place a file is only wired to (`asset.<name>`) is kind wiring: deleting the
    file takes it off the page, and the wiring stays for a new one."""
    from . import design_binding, graphic_looks, overlay_looks

    found = {}

    def add(asset, place):
        places = found.setdefault(asset, [])
        if place not in places:
            places.append(place)

    slots = {}
    for pk, slot in (StudioAsset.objects.filter(**{_field(owner): owner}).exclude(slot='')
                     .values_list('pk', 'slot')):
        slots.setdefault('asset.%s' % slot, []).append(pk)
    for overlay in (TournamentOverlay.objects.filter(**{_field(owner): owner})
                    .only('name', 'looks', 'bindings').order_by('pk')):
        for kind, place, asset in overlay_looks.references(overlay.looks or {}):
            add(asset, {'overlay': overlay.pk, 'name': overlay.name, 'kind': kind,
                        'place': place})
        names = {row['id']: row.get('name') or row['id']
                 for row in (overlay.looks or {}).get('added') or []}
        for row in overlay.bindings or []:
            selector = row.get('selector')
            place = names.get(design_binding.added_id(selector), selector)
            for asset in slots.get(str(row.get('field')), []):
                if not any(p.get('overlay') == overlay.pk and p['place'] == place
                           for p in found.get(asset, [])):
                    add(asset, {'overlay': overlay.pk, 'name': overlay.name, 'kind': 'wiring',
                                'place': place})
    for row in graphic_looks.rows(owner):
        name = dict(BroadcastElement.KINDS).get(row.kind, row.kind)
        for kind, place, asset in overlay_looks.references(row.payload['design'].get('looks') or {}):
            add(asset, {'graphic': row.kind, 'name': name, 'kind': kind, 'place': place})
        for key, asset in graphic_looks.pictures(row.payload['design']):
            add(asset, {'graphic': row.kind, 'name': name, 'kind': 'setting', 'place': key})
    kit = of(owner)
    for entry in kit['fonts']:
        if entry['value'].startswith('asset:'):
            add(int(entry['value'][6:]), {'kit': entry['key'], 'place': entry['name']})
    for key, value in kit['logos'].items():
        if value.isdecimal():
            add(int(value), {'kit': key, 'place': key})
    return found


def forget_asset(owner, asset_id):
    """Takes a studio file out of every look and the kit, and answers where it
    was. Call inside the transaction that deletes the file."""
    from . import graphic_looks, overlay_looks

    overlays = lock(owner)
    cleared = uses(owner).get(asset_id, [])
    for overlay in overlays:
        looks = overlay_looks.without_asset(overlay.looks or {}, asset_id)
        if looks != (overlay.looks or {}):
            overlay.looks = looks
            overlay.save(update_fields=['looks'])
    graphic_looks.forget(owner, asset_id)
    if any('kit' in place for place in cleared):
        kit = of(owner)
        out = {group: [dict(e, value='' if e['value'] == 'asset:%d' % asset_id else e['value'])
                       for e in kit[group]] for group in FIXED}
        out['logos'] = {k: '' if v == str(asset_id) else v for k, v in kit['logos'].items()}
        save(owner, out)
    return cleared


def save(owner, data):
    """The one write. An entry that left the kit leaves every overlay of this
    owner in the same transaction."""
    from . import graphic_looks, overlay_looks

    field = _field(owner)
    with transaction.atomic():
        # Locked first: a looks save waits and is then judged by this kit.
        overlays = lock(owner)
        row, _ = ProductionKit.objects.update_or_create(defaults={'data': data}, **{field: owner})
        for overlay in overlays:
            looks = overlay_looks.prune(overlay.looks or {}, data)
            if looks != (overlay.looks or {}):
                overlay.looks = looks
                overlay.save(update_fields=['looks'])
        graphic_looks.prune(owner, data)
    # So a later read in the same request sees it.
    owner.production_kit = row
    return data


def served(owner, kit, request):
    """The kit as an overlay page gets it: each logo an address, or '' for no
    picture (nothing chosen, "none", or a file that is gone)."""
    ids = {int(v) for v in kit['logos'].values() if v.isdecimal()}
    urls = {}
    if ids:
        field = 'event' if type(owner).__name__ == 'Event' else 'tournament'
        urls = {str(row.pk): request.build_absolute_uri(row.file.url)
                for row in StudioAsset.objects.filter(pk__in=ids, kind='image', **{field: owner})
                if row.file}
    urls['default'] = settings.FRONTEND_URL.rstrip('/') + VENT_LOGO
    return dict(kit, logos={key: urls.get(value, '') for key, value in kit['logos'].items()})


def write_style(owner, style):
    """A studio style, already cleaned, written over the fixed entries. The
    entries an organiser added stay."""
    with transaction.atomic():
        lock(owner)
        kit = of(owner)
        fixed = {key for group in FIXED.values() for key, _ in group}
        out = {group: [dict(e, value=style.get(e['key'], '') if e['key'] in fixed else e['value'])
                       for e in kit[group]] for group in FIXED}
        out['logos'] = {key: style.get(key, '') for key in overlay_style.PICTURES}
        return save(owner, out)


def _rule(role, value, what, key):
    text = str(value if value is not None else '').strip()
    if not text:
        return ''
    try:
        return overlay_style.clean({role: text})[role]
    except overlay_style.StyleError:
        raise KitError('KIT_BAD_VALUE', '%s cannot be set to "%s".' % (what, text[:40]), kit_key=key)


def asset_ids(owner, ids, kind):
    """Which of these studio asset ids are this owner's assets of `kind`."""
    field = 'event' if type(owner).__name__ == 'Event' else 'tournament'
    if not ids:
        return set()
    return set(StudioAsset.objects.filter(pk__in=ids, kind=kind, **{field: owner})
               .values_list('pk', flat=True))


def _entries(raw, group):
    if not isinstance(raw, list):
        raise KitError('KIT_BAD_SHAPE', 'The %s of the kit must be a list.' % group)
    if len(raw) > MOST[group]:
        raise KitError('KIT_TOO_MANY', 'A kit holds at most %d %s.' % (MOST[group], group),
                       max=MOST[group])
    fixed = dict(FIXED[group])
    pattern, first = ADDED[group]
    found = {}
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) - {'key', 'name', 'value'}:
            raise KitError('KIT_BAD_SHAPE', 'Each entry of the %s has a key, a name and a value.'
                           % group)
        key = str(entry.get('key') or '')
        if key in found:
            raise KitError('KIT_DUPLICATE_KEY', 'The entry "%s" is in the kit twice.' % key[:40],
                           kit_key=key[:40])
        if key in fixed:
            name = fixed[key]
        else:
            match = pattern.match(key)
            if not match or int(match.group(1)) < first:
                raise KitError('KIT_BAD_KEY', '"%s" is not a name an added entry can have.'
                               % key[:40], kit_key=key[:40])
            name = str(entry.get('name') or '').strip()
            if not 1 <= len(name) <= NAME_MAX:
                raise KitError('KIT_BAD_NAME', 'Give the entry "%s" a name of 1 to %d characters.'
                               % (key, NAME_MAX), kit_key=key, min=1, max=NAME_MAX)
        value = _rule(RULE_ROLE[group], entry.get('value'), name, key)
        if group == 'fonts' and value and not value.startswith('asset:') \
                and value not in BUILTIN_KEYS:
            raise KitError('KIT_BAD_VALUE', 'There is no built in font called "%s".' % value,
                           kit_key=key)
        found[key] = {'key': key, 'name': name, 'value': value}
    for key, name in FIXED[group]:
        if key not in found:
            raise KitError('KIT_FIXED_ENTRY', '"%s" cannot be removed from the kit.' % name,
                           kit_key=key)
    order = [key for key, _ in FIXED[group]]
    return [found[k] for k in order] + [e for k, e in found.items() if k not in fixed]


def clean(raw, owner):
    """A whole kit as it is stored, or a KitError."""
    if not isinstance(raw, dict) or set(raw) - {'colours', 'fonts', 'logos'}:
        raise KitError('KIT_BAD_SHAPE', 'A kit has colours, fonts and logos.')
    out = {group: _entries(raw.get(group), group) for group in FIXED}
    logos = raw.get('logos') or {}
    if not isinstance(logos, dict) or set(logos) - set(overlay_style.PICTURES):
        raise KitError('KIT_BAD_SHAPE', 'The logos of a kit are a logo and a second logo.')
    out['logos'] = {key: _rule(key, logos.get(key), 'That logo', key) for key in overlay_style.PICTURES}
    _check_assets(out, owner)
    return out


def _check_assets(out, owner):
    """A file the kit points at must be in this studio. The sentence names the
    entry, so a font deleted from the library can be found and cleared."""
    fonts = {int(e['value'][6:]): (e['name'], e['key']) for e in out['fonts']
             if e['value'].startswith('asset:')}
    logos = {'logo': 'The logo', 'logo_secondary': 'The second logo'}
    pictures = {int(v): (logos[k], k) for k, v in out['logos'].items() if v.isdecimal()}
    for wanted, kind, what in ((fonts, 'font', 'font'), (pictures, 'image', 'picture')):
        missing = set(wanted) - asset_ids(owner, set(wanted), kind)
        if missing:
            name, key = wanted[min(missing)]
            raise KitError('UNKNOWN_ASSET', '%s: that %s is not in this studio.'
                           % (name, what), kit_key=key)


def blank_assets(data):
    """The kit without anything that points at a studio file, for a copy that
    does not take the files."""
    out = {group: [dict(e, value='' if e['value'].startswith('asset:') else e['value'])
                   for e in data[group]] for group in FIXED}
    out['logos'] = {k: '' if v.isdecimal() else v for k, v in data['logos'].items()}
    return out


def remap_assets(data, ids):
    """The kit with each asset id swapped for `ids[old]`, for a copy that takes
    its own assets."""
    def value(v):
        if v.startswith('asset:'):
            new = ids.get(int(v[6:]))
            return 'asset:%d' % new if new else ''
        return v

    out = {group: [dict(e, value=value(e['value'])) for e in data[group]] for group in FIXED}
    out['logos'] = {k: (str(ids.get(int(v), '')) if v.isdecimal() else v)
                    for k, v in data['logos'].items()}
    return out
