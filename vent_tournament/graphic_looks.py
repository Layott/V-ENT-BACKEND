"""The looks of V-ENT's own graphics (inbox 725 to 728).

A designed graphic keeps its settings in `payload['design']` on its
`BroadcastElement`. `design['looks']` is the same object an uploaded overlay
keeps in `TournamentOverlay.looks`, read and judged by `overlay_looks` and by
nothing else. A piece is named `#<id>`, the id the drawing gives it; an added
piece as everywhere else. A setting may also name a kit entry, `kit:<key>`.
"""
import re

from . import overlay_looks, production_kit
from .models import BroadcastElement

#: The settings of a design that hold a picture: a studio file's id, a kit
#: picture or 'none'. The same six the frontend's library calls `picture`
#: (`src/lib/overlays/looks.test.mjs` holds the two together).
PICTURE_SETTINGS = ('logo', 'partner_logo', 'left_logo', 'right_logo', 'champion_logo', 'photo')

#: A kit entry's name. Anything else after `kit:` is words somebody typed.
KIT_NAME = re.compile(r'^kit:[a-z0-9_]+$')


def _kit_name(value):
    return isinstance(value, str) and bool(KIT_NAME.match(value)) and value not in overlay_looks.KIT_PICTURES


def pictures(design):
    """`[(setting, asset id)]` for every picture a design's settings name."""
    return [(key, int(design[key])) for key in PICTURE_SETTINGS if str(design.get(key) or '').isdecimal()]


def without_asset(design, asset_id):
    """The design with a deleted file out of its settings and its looks."""
    gone = {key for key, asset in pictures(design) if asset == asset_id}
    out = {key: value for key, value in design.items() if key not in gone}
    if out.get('looks'):
        out['looks'] = overlay_looks.without_asset(out['looks'], asset_id)
    return out


def shown(design):
    """The design as a screen or a page gets it."""
    if not isinstance(design, dict) or not isinstance(design.get('looks'), dict):
        return design
    out = dict(design)
    looks = overlay_looks.shown(out.pop('looks'))
    if looks:
        out['looks'] = looks
    return out


def version(design):
    """What a save of a design says it was made from."""
    return production_kit.digest(shown(design) or {})


def has_looks(design):
    return bool((shown(design) or {}).get('looks')) if isinstance(design, dict) else False


def clean(design, owner, previous):
    """The design as it is stored, its looks and kit names checked, or a
    LooksError. `previous` is what the graphic holds now."""
    kit = production_kit.of(owner)
    before = (previous or {}).get('looks') or {}
    out = {}
    named = production_kit.keys(kit, 'colours') | production_kit.keys(kit, 'fonts')
    for key, value in design.items():
        if key == 'looks':
            continue
        if _kit_name(value) and value[4:] not in named:
            raise overlay_looks.LooksError('LOOKS_UNKNOWN_KIT_KEY', 'The kit has nothing called "%s".'
                                           % value[4:][:40])
        out[key] = value
    raw = design.get('looks')
    # Sent empty or not at all, the highest added id is still kept.
    looks = overlay_looks.clean({} if raw is None else raw, owner, kit, previous=before)
    if looks:
        out['looks'] = looks
    return out


def rows(owner):
    """Every designed graphic of this owner that holds settings, old broadcasts
    included: the next one copies them."""
    field = 'event' if type(owner).__name__ == 'Event' else 'tournament'
    found = BroadcastElement.objects.filter(kind__in=BroadcastElement.DESIGNED_KINDS,
                                            **{'session__%s' % field: owner}).order_by('pk')
    return [row for row in found if isinstance((row.payload or {}).get('design'), dict)]


def _write(row, design):
    if design != row.payload['design']:
        row.payload = dict(row.payload, design=design)
        row.save()   # `updated_at` moves, so an open browser source redraws


def change(owner, fn):
    """`fn(looks)` applied to every graphic that has looks."""
    for row in rows(owner):
        design = row.payload['design']
        looks = design.get('looks')
        if looks:
            _write(row, dict(design, looks=fn(looks)))


def forget(owner, asset_id):
    """A studio file deleted: out of every graphic that shows it."""
    for row in rows(owner):
        _write(row, without_asset(row.payload['design'], asset_id))


def prune(owner, kit):
    """Nothing keeps naming an entry that left the kit."""
    named = production_kit.keys(kit, 'colours') | production_kit.keys(kit, 'fonts')
    for row in rows(owner):
        design = {key: value for key, value in row.payload['design'].items()
                  if not (_kit_name(value) and value[4:] not in named)}
        if design.get('looks'):
            design['looks'] = overlay_looks.prune(design['looks'], kit)
        _write(row, design)
