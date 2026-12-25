"""The library list, one overlay's looks and the production kit (inbox 725 to
727). Tournament and event twins share every handler.

The library is public (names and descriptions of ready designs, no private
data). Looks and kit are for whoever may run production, like the overlays.
"""
import json

from django.db import transaction
from django.http import HttpResponse, HttpResponseNotAllowed
from django.views.decorators.clickjacking import xframe_options_exempt
from rest_framework import status
from rest_framework.decorators import api_view

from vent_auth import inputs

from . import design_binding, graphic_looks, overlay_looks, production_kit
from .models import TournamentOverlay
from .overlay_library import catalogue, sample_feed
from .production_access import may_run_production
from .views_overlays import (
    _conflict, _error, _event, _markup, _Moved, _ok, _sent, _tournament, _viewer,
)


def _owner(request, kind, ref, signed_in=True):
    """(owner, error). 404 for an owner that is not there, 401 signed out, 403
    for somebody who may not run its broadcast."""
    owner = _event(ref) if kind == 'event' else _tournament(ref)
    if owner is None:
        return None, _error('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                            'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not signed_in:
        return owner, None
    user = _viewer(request)
    if user is None:
        return None, _error('Sign in first.', 'AUTH_REQUIRED', status.HTTP_401_UNAUTHORIZED)
    if not may_run_production(user, owner):
        return None, _error('Only the people running this broadcast can change its look.',
                            'NOT_ORGANIZER' if kind == 'event' else 'NOT_TOURNAMENT_ORGANIZER',
                            status.HTTP_403_FORBIDDEN)
    return owner, None


def _overlays_of(kind, owner):
    return TournamentOverlay.objects.filter(**{kind: owner})


#: A ceiling on a whole body before anything reads it. The looks have their own,
#: smaller, cap with its own sentence (`overlay_looks.MAX_BYTES`).
MAX_BODY = 200_000


def _body(request):
    """(the body as a dict or None, error). Too large is INVALID_INPUT; half of a
    surrogate pair cannot be stored or answered, so it is refused here."""
    if not isinstance(request.data, dict):
        return None, None
    body = inputs.bounded_json(dict(request.data), 'body', max_chars=MAX_BODY)
    try:
        json.dumps(body, ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        return None, _error('Some of that text holds a character that cannot be saved. '
                            'Type it again.', 'TEXT_NOT_VALID')
    return body, None


# -- the library -------------------------------------------------------------

@api_view(['GET'])
def library(request):
    """GET /tournament/overlay-library/ - every ready overlay."""
    return _ok(catalogue.listing())


@api_view(['GET'])
def library_sample(request, kind):
    """GET /tournament/overlay-library/<kind>/sample-feed/ - made up names and
    scores for the editor to draw with while the show has none."""
    if kind not in ('tournament', 'event'):
        return _error('No such overlay.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    response = _ok(sample_feed(kind))
    response['Cache-Control'] = 'public, max-age=3600'
    return response


@xframe_options_exempt
def library_preview(request, kind, key):
    """GET /tournament/overlay-library/<kind>/<key>/ - the design itself, playing
    with its own sample words, for the shelf. Public, and always our own file:
    the address is looked up in the list, never opened as a path."""
    if request.method not in ('GET', 'HEAD'):
        return HttpResponseNotAllowed(['GET', 'HEAD'])
    markup = catalogue.markup(key, kind)
    if markup is None:
        return HttpResponse('No such overlay.', status=404, content_type='text/plain; charset=utf-8')
    response = HttpResponse(markup, content_type='text/html; charset=utf-8')
    response['Cache-Control'] = 'public, max-age=3600'
    # Standalone by rule, so nothing outside the file may load, and it runs in
    # a sandbox of its own: a preview has no business with a session.
    response['Content-Security-Policy'] = (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data: blob:; font-src data:; media-src data: blob:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors *; sandbox allow-scripts")
    return response


@api_view(['GET'])
def tournament_library(request, tournament_id):
    _, error = _owner(request, 'tournament', tournament_id, signed_in=False)
    return error or _ok(catalogue.listing('tournament'))


@api_view(['GET'])
def event_library(request, event_id):
    _, error = _owner(request, 'event', event_id, signed_in=False)
    return error or _ok(catalogue.listing('event'))


# -- looks -------------------------------------------------------------------

def _looks(request, kind, ref, overlay_id):
    owner, error = _owner(request, kind, ref)
    if error:
        return error
    overlay = _overlays_of(kind, owner).filter(pk=overlay_id).first()
    if overlay is None:
        return _error('Overlay not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    if request.method == 'PUT':
        body, error = _body(request)
        error = error or _sent(body, 'looks', 'Send the looks to save.')
        if error:
            return error
        try:
            overlay = _save_looks(owner, overlay.pk, body['looks'], body['version'])
        except _Moved as err:
            return _conflict(err)
        except overlay_looks.LooksError as err:
            return _error(err.message, err.code, extra=err.data)

    return _ok({'looks': overlay_looks.shown(overlay.looks),
                'version': overlay_looks.version(overlay),
                'limits': overlay_looks.limits(),
                'palette': overlay_looks.palette(_markup(overlay))},
               'Saved.' if request.method == 'PUT' else '')


def _save_looks(owner, overlay_id, raw, version):
    """The overlay with its new looks saved. A removed added piece takes its
    wiring with it, in the same transaction."""
    with transaction.atomic():
        overlay = TournamentOverlay.objects.select_for_update().get(pk=overlay_id)
        # Compared under the row lock: of two saves from one version, one wins.
        if version != overlay_looks.version(overlay):
            raise _Moved({'version': overlay_looks.version(overlay),
                          'looks': overlay_looks.shown(overlay.looks)})
        owner._state.fields_cache.pop('production_kit', None)
        overlay.looks = overlay_looks.clean(raw, owner, previous=overlay.looks or {})
        fields = ['looks']
        kept = {row['id'] for row in overlay.looks.get('added') or []}
        wired = [b for b in overlay.bindings or []
                 if design_binding.added_id(b.get('selector')) in kept | {None}]
        if wired != (overlay.bindings or []):
            overlay.bindings = wired
            fields += ['bindings', 'updated_at']
        # Otherwise only this column: `updated_at` tells an open page its wiring moved.
        overlay.save(update_fields=fields)
    return overlay


@api_view(['GET', 'PUT'])
def tournament_looks(request, tournament_id, overlay_id):
    return _looks(request, 'tournament', tournament_id, overlay_id)


@api_view(['GET', 'PUT'])
def event_looks(request, event_id, overlay_id):
    return _looks(request, 'event', event_id, overlay_id)


# -- the kit -----------------------------------------------------------------

def _kit_answer(request, owner, message=''):
    kit = production_kit.of(owner)
    # `logos`: the address of each, for a preview. `kit.logos` stays what is stored.
    return _ok({'kit': kit, 'version': production_kit.version(kit), 'logos': production_kit.served(owner, kit, request)['logos'],
                'limits': dict(production_kit.MOST, name=production_kit.NAME_MAX),
                'builtin_fonts': production_kit.builtin_fonts(request)}, message)


def _kit(request, kind, ref):
    owner, error = _owner(request, kind, ref)
    if error:
        return error
    if request.method == 'GET':
        return _kit_answer(request, owner)
    body, error = _body(request)
    error = error or _sent(body, 'kit', 'Send the kit to save.')
    if error:
        return error
    try:
        with transaction.atomic():
            production_kit.lock(owner)
            kit = production_kit.of(owner)
            if body['version'] != production_kit.version(kit):
                raise _Moved({'version': production_kit.version(kit), 'kit': kit})
            production_kit.save(owner, production_kit.clean(body['kit'], owner))
    except _Moved as err:
        return _conflict(err)
    except production_kit.KitError as err:
        return _error(err.message, err.code, extra=err.data)
    return _kit_answer(request, owner, 'Saved.')


@api_view(['GET', 'PUT'])
def tournament_kit(request, tournament_id):
    return _kit(request, 'tournament', tournament_id)


@api_view(['GET', 'PUT'])
def event_kit(request, event_id):
    return _kit(request, 'event', event_id)


def _apply(request, kind, ref):
    """POST {"keys": [...], "to": "all" | [ids], "swap": {...}}.

    To all: each overlay's own value for those kit entries is cleared, so it
    follows the kit. To some: the kit's value is written as that overlay's own.
    A swap is written into each chosen overlay. All or nothing."""
    owner, error = _owner(request, kind, ref)
    if error:
        return error
    body, error = _body(request)
    if error:
        return error
    body = body or {}
    keys, to, swap = body.get('keys') or [], body.get('to'), body.get('swap') or {}
    if to != 'all':
        to = inputs.read_ids(body, 'to') if isinstance(to, list) else []
    if (not isinstance(keys, list) or len(keys) > 20 or not all(isinstance(k, str) for k in keys)
            or not (keys or swap) or not to):
        return _error('Choose what to apply and which overlays get it.', 'VALIDATION_ERROR')

    try:
        with transaction.atomic():
            # The kit is read after the lock: what is written from it is what it
            # holds now, not what it held before another save.
            overlays = production_kit.lock(owner)
            kit = production_kit.of(owner)
            values = production_kit.values(kit)
            unknown = [k for k in keys if k not in values]
            if unknown:
                return _error('The kit has nothing called "%s".' % unknown[0][:40],
                              'LOOKS_UNKNOWN_KIT_KEY')
            swap = overlay_looks.clean({'swap': swap}, owner, kit).get('swap') or {}
            if to != 'all':
                # What is about to be written as an overlay's own value is judged
                # as looks, or its next save would be refused.
                overlay_looks.clean({'kit': {k: values[k] for k in keys}}, owner, kit)
            rows = overlays
            if to != 'all':
                rows = [o for o in overlays if o.pk in to]
                if len(rows) != len(set(to)):
                    return _error('Overlay not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
            changed = []
            for overlay in rows:
                looks = _applied(overlay.looks or {}, keys, values, swap, to == 'all')
                if looks == (overlay.looks or {}):
                    continue
                overlay_looks.check_size(looks)
                overlay.looks = looks
                overlay.save(update_fields=['looks'])
                changed.append({'id': overlay.id, 'name': overlay.name})
            if to == 'all' and keys:
                # V-ENT's own graphics follow the kit again too.
                graphic_looks.change(owner, lambda looks: _applied(looks, keys, values, {}, True))
    except overlay_looks.LooksError as err:
        return _error(err.message, err.code, extra=err.data)
    return _ok({'changed': changed, 'keys': keys, 'swapped': bool(swap)}, 'Applied.')


def _applied(looks, keys, values, swap, follow):
    out = dict(looks)
    own = dict(out.get('kit') or {})
    for key in keys:
        if follow or not values[key]:
            own.pop(key, None)
        else:
            own[key] = values[key]
    out.pop('kit', None)
    if own:
        out['kit'] = own
    if swap:
        merged = dict(out.get('swap') or {})
        for part, changes in swap.items():
            merged[part] = dict(merged.get(part) or {}, **changes)
        out['swap'] = merged
    return out


@api_view(['POST'])
def tournament_kit_apply(request, tournament_id):
    return _apply(request, 'tournament', tournament_id)


@api_view(['POST'])
def event_kit_apply(request, event_id):
    return _apply(request, 'event', event_id)
