"""Uploading an overlay, and the URL that goes into OBS.

    GET    /tournament/<t>/overlays/            the organiser's list
    POST   /tournament/<t>/overlays/            upload one
    DELETE /tournament/<t>/overlays/<id>/       remove it
    POST   /tournament/<t>/overlays/plan/       which of these names replace one
    POST   /tournament/<t>/overlays/<id>/file/  new file, same address
    POST   /tournament/<t>/overlays/<id>/file/undo/   put the old file back
    GET    /overlay/<token>/                    what OBS opens

The last one is the point. A browser source in OBS or vMix is a URL and nothing
else: no session, no cookie, no header, no way to sign in. So the token in the
URL is the credential, the page is public, and it renders without anybody
touching it.

What the served page is: the uploader's own file, with one script injected ahead
of it. That script fetches the tournament, fills anything marked `data-vent`,
calls `window.build()` if the file defines one, and polls for changes. The
uploader's markup is otherwise untouched, because the file they debug against
has to be the file that is served.
"""

import hashlib
import json
import re

from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.clickjacking import xframe_options_exempt
from rest_framework import status
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from django.core.files.base import ContentFile

from vent_auth.models import Users

from . import on_air as on_air_rules
from . import (
    design_binding, overlay_binding, overlay_looks, overlay_names, overlay_vocabulary,
    presentation, production_kit, text_layers)
from .overlay_library import catalogue as overlay_catalogue
from .models import StudioAsset, Tournament, TournamentOverlay
from vent_auth import inputs
from vent_auth import uploads

#: An overlay is markup. A 5MB one is already unusual; the KON10DR pack reaches
#: 3.3MB only because it inlines every image as base64.
MAX_BYTES = 8 * 1024 * 1024

#: The endings an overlay file may have. The upload checks it and the plan
#: answer says it, so the page never keeps its own copy.
ACCEPTED = ('.html', '.htm')

#: One plan answers for a whole stream pack; more names than this is not one.
MAX_PLAN_NAMES = 500


def _error(message, code, http=status.HTTP_400_BAD_REQUEST, extra=None):
    return Response({'status': 'error', 'code': code, 'message': message,
                     'data': extra or {}}, status=http)


class _Moved(Exception):
    """What is saved changed after the sender read it."""

    def __init__(self, detail):
        super().__init__()
        self.detail = detail


def _sent(body, key, missing):
    """The error for a save that lacks `key` or the version, or None."""
    if body is None or key not in body:
        return _error(missing, 'VALIDATION_ERROR')
    if not (isinstance(body.get('version'), str) and body['version']):
        return _error('Send the version you are changing.', 'VERSION_REQUIRED')
    return None


def _conflict(err):
    return _error('Somebody else changed this since you opened it.', 'CHANGED_SINCE_YOU_OPENED',
                  status.HTTP_409_CONFLICT, extra={'detail': err.detail})


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message})


def _viewer(request):
    header = request.headers.get('Authorization') or ''
    if not header.startswith('Bearer '):
        return None
    token = header.split(' ', 1)[1].strip()
    return Users.objects.filter(login_session_token=token).first() if token else None


def _tournament(key):
    from .lookup import find

    # One resolver, in lookup.py, which reads the slug history; this copy
    # did not (18 September 2026).
    return find(key)


def _may_manage(user, tournament):
    # One answer for the studio and the overlays; see production_access.
    from .production_access import may_run_production
    return may_run_production(user, tournament)


def overlay_label(overlay):
    """The overlay's own name, as one word for a URL.

    `Score bar.html` becomes `score-bar`. The extension goes, because it is an
    artefact of how the file arrived and means nothing to the person reading
    the address.
    """
    from .overlay_names import label_for
    return label_for(overlay.name)


def overlay_path(overlay):
    """The address an organiser reads, or the bare one when it has no owner.

    CEO, 3 September 2026: "can the urls for the overlays posses the names of
    the overlays, depending on the project or event or tournament the studio is
    working with, so slugs for the urls also."

    The studio's own graphics were given named addresses and the files people
    upload were not, which is the wrong half to miss: an organiser has one
    folder of HTML and eight tabs of identical-looking token URLs, and the
    whole problem is telling them apart.

    The token is still the entire credential. The two names in front of it are
    a label, so a stale one still opens the right overlay, exactly as a renamed
    tournament's old address does.
    """
    owner = overlay.owner
    owner_slug = getattr(owner, 'slug', '') or ''
    if not owner_slug or not overlay.short_name:
        return '/overlay/%s/' % overlay.token
    # The short, permanent address (inbox 679). The token form still works.
    return '/overlay/%s/%s/' % (owner_slug, overlay.short_name)


def file_notes(overlay):
    """The audit of one stored file, as `{code, level, text}` rows.

    Reading a file of up to 8 MB and running the audit over it for every card on
    every listing is real cost, so the answer is cached on what identifies the
    bytes: the stored name (opaque, new for every upload), its size and its
    modified time. A changed file has a different key, so it gets fresh notes.
    """
    from django.core.cache import cache
    from . import overlay_audit
    key = None
    try:
        storage = overlay.file.storage
        name = overlay.file.name
        key = 'overlay-notes:v2:%s:%s:%s:%s:%s' % (
            name, storage.size(name), storage.get_modified_time(name).timestamp(),
            int(bool(overlay.event_id)), int(bool(overlay.bindings)))
        hit = cache.get(key)
        if hit is not None:
            return hit
    except Exception:                                       # noqa: BLE001
        key = None
    try:
        markup = _markup(overlay)
    except Exception:                                       # noqa: BLE001
        return []
    known = BINDINGS_FOR_EVENT if overlay.event_id else BINDINGS_FOR_TOURNAMENT
    found = overlay_audit.review(markup, known)
    if overlay.bindings:
        # Wired in the studio: it follows the tournament whatever the file says.
        found = [n for n in found if n['code'] != 'not_driven']
    if key:
        cache.set(key, found, 24 * 3600)
    return found


def serialize(overlay, request):
    from . import design_binding

    # The whole reason the feature exists: a URL somebody can paste.
    url = request.build_absolute_uri(overlay_path(overlay))
    # What it is bound to, said in words rather than left to be inferred from
    # which screen it happens to be listed on. An organiser running four
    # tournaments and two events has one folder of HTML files and no way to
    # tell from a filename which URL is pointed at which thing.
    owner = overlay.owner
    return {
        'id': overlay.id,
        'name': overlay_names.shown(overlay.name),
        'url': url,
        # A file wired in the studio (B9) follows the tournament as much as one
        # its designer marked, whatever the upload found in it.
        'binding': ('marked' if overlay.bindings and overlay.binding == 'none' else overlay.binding),
        'bound_fields': overlay.bound_fields,
        # Off air is the saved animation state the sources already follow.
        'on_air': not design_binding.animation_of(overlay).get('hidden'),
        # Stacked into the owner's Program link as well as its own (PP).
        'on_program': overlay.on_program,
        'can_undo': bool(overlay.previous_file),
        # What is worth knowing about THIS file, worked out from the file, so a
        # replaced file's notes replace the old ones and each card shows its own.
        'notes': file_notes(overlay),
        'bound_to_kind': 'event' if overlay.event_id else 'tournament',
        'bound_to': (
            getattr(owner, 'name', None)
            or getattr(owner, 'tournament_title', '')) if owner else '',
        'bound_to_slug': getattr(owner, 'slug', '') or '',
        # Where it sits, already merged with the defaults so the console never
        # has to know which values were actually stored.
        'presentation': presentation.resolve(None, overlay.options or {}),
        'presentation_options': presentation.catalogue(),
        'created_at': overlay.created_at,
        'updated_at': overlay.updated_at,
    }


@api_view(['GET', 'POST'])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def overlays(request, tournament_id):
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)
    if not _may_manage(user, tournament):
        return _error('Only the organiser can manage overlays.',
                      'NOT_TOURNAMENT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    if request.method == 'GET':
        rows = TournamentOverlay.objects.filter(tournament=tournament)
        prompts = prompts_with_studio(tournament, 'tournament')
        return _ok({'overlays': [serialize(o, request) for o in rows],
                    'count': rows.count(),
                    # What the runtime can fill, the prompt a designer is
                    # given, and what they can start from instead of drawing.
                    # Sent with the list so the page never keeps its own copy
                    # of names the server is the authority on.
                    'fields': BINDINGS_FOR_TOURNAMENT,
                    'field_help': FIELD_HELP_TOURNAMENT,
                    'repeat_help': REPEAT_HELP_TOURNAMENT,
                    'prompt': prompts['design'],
                    'prompts': prompts,
                    'templates': TEMPLATES_FOR_TOURNAMENT})

    # One implementation for both owners. The validation, the inspection of
    # what the file binds to and the warning about names the runtime cannot
    # fill are the same job whichever kind of thing it is for.
    return _create_overlay(request, tournament=tournament, user=user)


@api_view(['DELETE', 'POST'])
def overlay_detail(request, tournament_id, overlay_id):
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)
    if not _may_manage(_viewer(request), tournament):
        return _error('Only the organiser can change an overlay.',
                      'NOT_TOURNAMENT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    overlay = TournamentOverlay.objects.filter(
        tournament=tournament, pk=overlay_id).first()
    if overlay is None:
        return _error('Overlay not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    # Where it sits on the frame. The same nine places and the same nudge a
    # V-ENT graphic uses, validated by the same module, so the two cannot end
    # up with different ideas of what `bottom_centre` means.
    #
    # CEO, 4 September 2026: "should be able to change position even for the
    # overlays you upload".
    if request.method == 'POST':
        try:
            overlay.options = presentation.clean(request.data.get('options'))
        except presentation.PresentationError as err:
            return _error(str(err), 'INVALID_PRESENTATION',
                          status.HTTP_400_BAD_REQUEST,
                          extra={'field': err.field})
        overlay.save(update_fields=['options'])
        return _ok({'overlay': serialize(overlay, request)}, 'Saved.')

    overlay.delete()
    return _ok({'removed': overlay_id}, 'Overlay removed.')


# ---------------------------------------------------------------------------
# What OBS actually opens.
# ---------------------------------------------------------------------------

_HEAD = re.compile(r'<head[^>]*>', re.I)
_HTML = re.compile(r'<html[^>]*>', re.I)


_RUNTIME_VERSION = []


def _runtime_version():
    """A short fingerprint of the runtime, put on its own URL.

    Found on 3 September 2026, on production, by watching an overlay draw the
    right number of empty images. The page is `no-store`, so the markup was
    fresh every time, and the runtime it pulled in was a copy the browser had
    cached weeks earlier. Three fixes had shipped into a file nobody was
    loading.

    A browser source at a venue is the worst place for this: it is opened once
    and left running for a day, on a machine whose cache nobody will clear, and
    the failure is silent because a stale runtime still fills most of the page.

    Content-addressed rather than a version number, so it changes when the file
    changes and never when it does not, which is what makes the cache useful
    the rest of the time.
    """
    if not _RUNTIME_VERSION:
        import hashlib
        import os
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), 'static', 'overlay-runtime.js')
        try:
            with open(path, 'rb') as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()[:12]
        except OSError:
            # Never fail an on-air page over a cache hint. Falling back to a
            # constant means the overlay still loads, just without the bust.
            digest = 'x'
        _RUNTIME_VERSION.append(digest)
    return _RUNTIME_VERSION[0]


def _overlay_stamp(overlay):
    """Moves when what an open page was served with is out of date: the file on
    disk (a file swapped by shell counts, so its size and modified time are
    read), the runtime, the wiring, the text layers or the position. Play, hide
    and hold are `animation` and reach the page without a reload."""
    try:
        storage = overlay.file.storage
        name = overlay.file.name
        file_part = '%s:%s:%s' % (name, storage.size(name), storage.get_modified_time(name).timestamp())
    except Exception:                                       # noqa: BLE001
        file_part = 'gone'
    raw = json.dumps([file_part, _runtime_version(), overlay.bindings or [], overlay.options or {},
                      text_layers.serialize_many(text_layers.for_overlay(overlay))],
                     sort_keys=True, default=str)
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


def _inject(markup, runtime_tag):
    """Put the runtime in front of the uploader's own scripts.

    Ahead of them, because a file like the KON10DR pack reads `window.VENT` the
    moment it runs, and a runtime that arrives afterwards is a runtime that
    arrives too late.
    """
    match = _HEAD.search(markup)
    if match:
        at = match.end()
        return markup[:at] + runtime_tag + markup[at:]
    match = _HTML.search(markup)
    if match:
        at = match.end()
        return markup[:at] + runtime_tag + markup[at:]
    return runtime_tag + markup


@xframe_options_exempt
def overlay_state(request, token):
    """GET /overlay/<token>/state/ - what the panel is doing with this design
    (B9). Public by token, like the overlay itself: a browser source cannot
    sign in, and it says nothing but play, hold and hide."""
    from . import design_binding
    # The kit comes with the overlay in the one query (this is asked every 2s).
    overlay = (TournamentOverlay.objects
               .select_related('tournament__production_kit', 'event__production_kit')
               .filter(token=str(token)).first())
    if overlay is None:
        return HttpResponse('{"status":"error","code":"NOT_FOUND"}', status=404,
                            content_type='application/json')
    kit = production_kit.of(overlay.owner)
    looks = overlay_looks.shown(overlay.looks)
    stamp = overlay_looks.stamp(looks, kit)
    data = {
        'animation': design_binding.animation_of(overlay),
        'bindings_version': overlay.updated_at.isoformat() if overlay.updated_at else '',
        'stamp': _overlay_stamp(overlay),
        'looks_stamp': stamp,
    }
    # Looks and kit only to a page that does not have these yet (`?looks=`).
    if request.GET.get('looks', '') != stamp:
        data.update(looks=looks, kit=production_kit.served(overlay.owner, kit, request),
                    fonts=overlay_looks.fonts_for(overlay.owner, looks, kit, request))
    body = {'status': 'success', 'data': data}
    response = HttpResponse(json.dumps(body), content_type='application/json')
    response['Cache-Control'] = 'no-store'
    response['Access-Control-Allow-Origin'] = '*'
    return response


def _bindable(request, tournament_id, overlay_id):
    """(overlay, error): an uploaded design production may wire and run."""
    from .production_access import may_run_production
    tournament = _tournament(tournament_id)
    if tournament is None:
        return None, _error('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may_run_production(_viewer(request), tournament):
        return None, _error('Only the people running this broadcast can change a design.',
                            'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    overlay = TournamentOverlay.objects.filter(tournament=tournament, pk=overlay_id).first()
    if overlay is None:
        return None, _error('Overlay not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return overlay, None


def _markup(overlay):
    try:
        overlay.file.open('rb')
        return overlay.file.read().decode('utf-8', 'replace')
    finally:
        try:
            overlay.file.close()
        except Exception:                                   # noqa: BLE001
            pass


def _kind_of(overlay):
    return overlay_vocabulary.EVENT if overlay.event_id else overlay_vocabulary.TOURNAMENT


def _wiring_of(overlay):
    """What in the file can carry data, the fields it can point at and what is
    wired now. One answer for a tournament's overlay and an event's."""
    from . import design_binding
    kind = _kind_of(overlay)
    fields = design_binding.catalogue_for(overlay.owner)
    lists = [f for f in fields if f['kind'] == 'list']
    return _ok({
        'elements': design_binding.elements(_markup(overlay)),
        'fields': fields,
        'row_fields': {f['key']: overlay_vocabulary.row_fields(f['key'], kind) for f in lists},
        'row_field_labels': {f['key']: overlay_vocabulary.row_field_labels(f['key'], kind)
                             for f in lists},
        'bindings': overlay_vocabulary.canonical_bindings(overlay.bindings),
        # Not a feed name, so not among `fields`: a text element's own words.
        'own_words': dict(overlay_vocabulary.OWN_WORDS_ENTRY, max=overlay_vocabulary.OWN_WORDS_MAX),
        'animation': design_binding.animation_of(overlay),
        # Sent back with the save: what this wiring was read from.
        'version': overlay_looks.version(overlay),
    })


@api_view(['GET'])
def design_elements(request, tournament_id, overlay_id):
    """GET /tournament/<ref>/overlays/<id>/elements/ (B9)."""
    overlay, error = _bindable(request, tournament_id, overlay_id)
    return error or _wiring_of(overlay)


def _save_wiring(request, overlay):
    """The whole wiring, from somebody who had read what it replaces: one version
    covers the looks and the wiring, so neither save can write over the other."""
    body = request.data if isinstance(request.data, dict) else {}
    error = _sent(body, 'bindings', 'Send the wiring to save.')
    if error:
        return error
    try:
        with transaction.atomic():
            overlay = TournamentOverlay.objects.select_for_update().get(pk=overlay.pk)
            now = overlay_looks.version(overlay)
            if body['version'] != now:
                raise _Moved({'version': now, 'bindings':
                              overlay_vocabulary.canonical_bindings(overlay.bindings)})
            return _wire(overlay, body['bindings'])
    except _Moved as err:
        return _conflict(err)


def _wire(overlay, bindings):
    from . import design_binding
    added = {row['id']: row['kind'] for row in (overlay.looks or {}).get('added') or []}
    names = set()
    if added:
        names = set(StudioAsset.objects.filter(kind='image', **{_kind_of(overlay): overlay.owner})
                    .exclude(slot='').values_list('slot', flat=True))
    # A picture already wired stays savable after its file is deleted: the added
    # piece keeps its place and wiring until a new file is chosen.
    names |= {str(b.get('field'))[len('asset.'):] for b in overlay.bindings or []
              if str(b.get('field')).startswith('asset.')}
    try:
        cleaned = design_binding.clean_bindings(
            _markup(overlay), bindings, _kind_of(overlay), added=added, asset_names=names)
    except design_binding.BindingError as err:
        return _error('That wiring does not fit this file: %s %s' % (err.code, err.detail),
                      err.code, status.HTTP_400_BAD_REQUEST, extra={'detail': err.detail})
    overlay.bindings = cleaned
    overlay.save(update_fields=['bindings', 'updated_at'])
    return _ok({'bindings': cleaned, 'version': overlay_looks.version(overlay)},
               'Saved. The design fills from the %s now.' % _kind_of(overlay))


@api_view(['POST'])
def design_bindings(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/bindings/ {"bindings": [...]} (B9)."""
    overlay, error = _bindable(request, tournament_id, overlay_id)
    return error or _save_wiring(request, overlay)


def _suggest(request, overlay):
    """The wiring screen's list from the drawn page, answered with what each
    element might show (inbox 719). Nothing is saved."""
    from . import design_binding, overlay_suggest
    elements = request.data.get('elements') if isinstance(request.data, dict) else None
    if not isinstance(elements, list):
        return _error('Send the elements as a list.', 'VALIDATION_ERROR')
    elements = elements[:design_binding.MAX_ELEMENTS]
    answer = {'suggestions': overlay_suggest.suggest(elements, _kind_of(overlay))}
    if 'lists' in request.data:  # a wired list: what each of its parts may show
        answer['parts'] = overlay_suggest.suggest_lists(elements, request.data['lists'],
                                                        _kind_of(overlay))
    return _ok(answer)


@api_view(['POST'])
def design_suggest(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/suggest/ {"elements": [...]}"""
    overlay, error = _bindable(request, tournament_id, overlay_id)
    return error or _suggest(request, overlay)


@api_view(['GET'])
def event_design_elements(request, event_id, overlay_id):
    """GET /event/<ref>/overlays/<id>/elements/"""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _wiring_of(overlay)


@api_view(['POST'])
def event_design_bindings(request, event_id, overlay_id):
    """POST /event/<ref>/overlays/<id>/bindings/ {"bindings": [...]}"""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _save_wiring(request, overlay)


@api_view(['POST'])
def event_design_suggest(request, event_id, overlay_id):
    """POST /event/<ref>/overlays/<id>/suggest/ {"elements": [...]}"""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _suggest(request, overlay)


@api_view(['POST'])
def design_animation(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/animation/ (B9)

    {"action": "play" | "hide" | "show" | "hold" | "release"} and/or
    {"replay_on_change": bool}. Play plays the design's animation again from the
    start; hold keeps it as it is when the data changes; hide takes it off."""
    overlay, error = _bindable(request, tournament_id, overlay_id)
    if error is not None:
        return error
    return _animate(request, overlay)


def _animate(request, overlay):
    """Play, hold and hide, the same for a tournament's overlay and an
    event's."""
    from . import design_binding
    if not isinstance(request.data, dict):
        return _error('Say what to do with the animation.', 'VALIDATION_ERROR')
    state = design_binding.animation_of(overlay)
    action = str(request.data.get('action') or '').strip()
    if action == 'play':
        state['play'] = int(state.get('play') or 0) + 1
        state['hidden'] = False
    elif action == 'hide':
        state['hidden'] = True
    elif action == 'show':
        state['hidden'] = False
    elif action == 'hold':
        state['hold'] = True
    elif action == 'release':
        state['hold'] = False
    elif action:
        return _error('Play, hide, show, hold or release.', 'VALIDATION_ERROR')
    if 'replay_on_change' in request.data:
        state['replay_on_change'] = bool(request.data.get('replay_on_change'))
    overlay.animation = state
    overlay.save(update_fields=['animation', 'updated_at'])
    return _ok({'animation': state}, 'Done.')


def _put_on_air(request, overlay):
    """One press, both places (PP): on puts the file on Program and shows its
    own link; off takes it from Program and hides its own link."""
    from . import design_binding
    if not isinstance(request.data, dict) or 'on' not in request.data:
        return _error('Say whether it goes on air.', 'VALIDATION_ERROR')
    on = inputs.read_bool(request.data, 'on')
    state = design_binding.animation_of(overlay)
    if not on:
        overlay.on_program_at = None
    elif not overlay.on_program or state.get('hidden'):
        # Its place in the stack. Pressed again while on, it keeps it.
        overlay.on_program_at = timezone.now()
    overlay.on_program = on
    state['hidden'] = not on
    overlay.animation = state
    overlay.save(update_fields=['on_program', 'on_program_at', 'animation', 'updated_at'])
    return _ok({'overlay': serialize(overlay, request)}, 'On air.' if on else 'Off air.')


@api_view(['POST'])
def overlay_on_air(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/on-air/ {"on": true | false}"""
    overlay, error = _owned_overlay(request, tournament_id, overlay_id)
    return error or _put_on_air(request, overlay)


@api_view(['POST'])
def event_overlay_on_air(request, event_id, overlay_id):
    """POST /event/<ref>/overlays/<id>/on-air/ {"on": true | false}"""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _put_on_air(request, overlay)


def serve_overlay(request, token, owner=None, label=None):
    """The URL pasted into OBS, vMix, or anything else with a browser source.

    Public by token, because a browser source cannot sign in. Deliberately not
    a DRF view: it answers HTML, and a DRF `Response` would content-negotiate
    its way into JSON.

    `owner` and `label` are the readable half of the address and are ignored on
    purpose. They exist so an organiser can tell eight tabs apart; the token is
    the credential. A renamed tournament must not break a URL already sitting
    in somebody's scene collection, which is the same rule SlugHistory keeps
    for an ordinary page.
    """
    overlay = (TournamentOverlay.objects
               .select_related('tournament')
               .filter(token=str(token)).first())
    return render_overlay(request, overlay)


def serve_overlay_named(request, owner, name):
    """The short permanent address: /overlay/<owner slug>/<name>/ (inbox 679).

    Same page, same headers and same access rule as the token address, which
    is public because a browser source cannot sign in. The owner is a
    tournament or an event, found through the slug history so a renamed one
    still answers at its old address. The name is the overlay's `short_name`,
    fixed when it was created; failing that, the first of that owner's overlays
    whose file name slugifies to it.
    """
    from .lookup import find
    from vent_event.refs import event_by_ref

    rows = None
    tournament = find(owner)
    if tournament is not None:
        rows = TournamentOverlay.objects.filter(tournament=tournament)
    else:
        event = event_by_ref(owner)
        if event is not None:
            rows = TournamentOverlay.objects.filter(event=event)
    overlay = None
    if rows is not None:
        rows = rows.select_related('tournament', 'event').order_by('id')
        overlay = rows.filter(short_name=str(name)).first()
        if overlay is None:
            overlay = next((o for o in rows if overlay_label(o) == str(name)), None)
    return render_overlay(request, overlay)


def render_overlay(request, overlay):
    """One page for both addresses, so they cannot drift apart."""
    if overlay is None:
        return HttpResponse(
            '<!doctype html><meta charset="utf-8"><title>Not found</title>'
            '<body style="margin:0;background:#131316;color:#8a8a8f;'
            'font:14px system-ui;display:flex;align-items:center;'
            'justify-content:center;height:100vh">'
            'This overlay link is not valid any more.</body>',
            content_type='text/html; charset=utf-8', status=404)

    try:
        overlay.file.open('rb')
        markup = overlay.file.read().decode('utf-8', 'replace')
    finally:
        try:
            overlay.file.close()
        except Exception:                                   # noqa: BLE001
            pass

    # Whichever kind of thing this overlay belongs to. Reading `.tournament`
    # unconditionally is what happens the moment a field that was always set
    # can be null, and it threw a NoneType on every event overlay.
    follow_attr = ''
    if overlay.event_id:
        owner = overlay.event
        feed = request.build_absolute_uri(
            '/event/%s/overlay-feed/' % (owner.slug or owner.event_id))
    else:
        owner = overlay.tournament
        feed = request.build_absolute_uri(
            '/tournament/%s/overlay-feed/' % (owner.slug or owner.tournament_id))
        # Inside a broadcast (B9): `?s=<broadcast token>` reads that broadcast's
        # feed, which also carries the match on air, the clock and the rest, so
        # a design can bind them. Only a live broadcast of the same tournament.
        studio_token = on_air_rules.query_option(request, 's')
        from .models import BroadcastSession
        live = None
        if studio_token and studio_token.lower() != 'off':
            live = BroadcastSession.objects.filter(token=studio_token, status='live',
                                                   tournament=owner).first()
        elif not studio_token:
            # With no `?s=` the page follows the tournament's live broadcast
            # (inbox 695): the newest live one, the same one the public feed's
            # `on_air` already reads. The runtime is told it is following, so
            # it asks again (a reload) when a broadcast starts or the one it
            # follows ends; the broadcast's token is never put in the public
            # feed, because it is the credential for the studio feed.
            # `?s=off` keeps a page on the public feed for good.
            live = (BroadcastSession.objects.filter(tournament=owner, status='live')
                    .order_by('-id').first())
            follow_attr = ' data-follow="1"'
        if live is not None:
            feed = request.build_absolute_uri('/studio/%s/feed/' % live.token)
    runtime = request.build_absolute_uri(
        '/static/overlay-runtime.js?v=%s' % _runtime_version())

    # Text the operator put on top of this file, handed over with the page.
    #
    # **A file with no layers is served exactly as it was.** No attribute, no
    # container, no stylesheet, no class: the tag below is byte for byte what
    # it has always been. That is not a nicety. This is somebody else's design,
    # opened once at a venue and left running for six hours, and the only safe
    # default when there is nothing to add is to add nothing. The same rule the
    # Sits control shipped with.
    #
    # Carried in the page rather than fetched, because the feed is per
    # tournament and per event while layers are per overlay, and a second
    # request would be a second thing that can fail while a caption is on
    # screen. The cost is that a layer changed mid show needs the browser
    # source refreshed; the studio graphics take theirs from the feed and do
    # not.
    layers = text_layers.for_overlay(overlay)
    layers_attr = ''
    if layers:
        layers_attr = ' data-layers="%s"' % escape(json.dumps(
            text_layers.serialize_many(layers), separators=(',', ':')))

    # Where the operator moved it to, if they moved it at all.
    #
    # Same rule as the layers above and it matters more here: `as_designed` is
    # the default, and an overlay nobody has moved carries NO attribute, so the
    # runtime never touches its geometry. An overlay already pasted into a
    # machine at a venue must not shift because this feature shipped.
    #
    # CEO, 4 September 2026: "should be able to change position even for the
    # overlays you upload".
    look = presentation.resolve(None, overlay.options or {})
    sits_attr = ''
    if look.get('position') and look['position'] != 'as_designed':
        sits_attr = ' data-sits="%s"' % escape(json.dumps({
            'position': look['position'],
            'offset_x': look.get('offset_x', 0),
            'offset_y': look.get('offset_y', 0),
        }, separators=(',', ':')))

    # The runtime is configured through a data attribute rather than a query
    # string on the OVERLAY, so an overlay's own `?t=AX` reaches it untouched.
    # The `?v=` above is on the RUNTIME's own URL and is a different thing.
    # The wiring and the panel's control of the animation (B9).
    binds_attr = ''
    if overlay.bindings:
        binds_attr = ' data-bindings="%s"' % escape(json.dumps(overlay.bindings, separators=(',', ':')))
    state_attr = ' data-state="%s"' % escape(request.build_absolute_uri('/overlay/%s/state/' % overlay.token))

    # What the page was served with, so it reloads itself when that goes out of
    # date.
    stamp_attr = ' data-stamp="%s"' % _overlay_stamp(overlay)

    # The show's kit and this overlay's own changes, only when there are any,
    # so an untouched file is served exactly as before.
    looks_attr = ''
    kit = production_kit.of(owner)
    looks = overlay_looks.shown(overlay.looks)
    for name, value in (('kit', None if production_kit.is_empty(kit)
                         else production_kit.served(owner, kit, request)),
                        ('looks', looks or None),
                        ('fonts', overlay_looks.fonts_for(owner, looks, kit, request) or None)):
        if value is not None:
            looks_attr += ' data-%s="%s"' % (
                name, escape(json.dumps(value, separators=(',', ':'))))

    tag = (
        '<script id="vent-overlay-runtime" '
        'data-feed="%s" data-every="4000"%s%s%s%s%s%s%s src="%s"></script>'
        % (feed, follow_attr, layers_attr, sits_attr, binds_attr, state_attr,
           stamp_attr, looks_attr, runtime))

    response = HttpResponse(_inject(markup, tag),
                            content_type='text/html; charset=utf-8')
    # A browser source that caches is a scoreboard that is wrong.
    response['Cache-Control'] = 'no-store, must-revalidate'
    # A designer's page: inline scripts, pictures and fonts from anywhere, and
    # framed by OBS and by the studio preview, so those stay open. What an
    # overlay never needs is a form, a plugin or a changed base address, and
    # those are closed (R77; vent_auth.middleware_security leaves this be).
    response['Content-Security-Policy'] = (
        "default-src 'self' https: data: blob:; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' https:; "
        "style-src 'self' 'unsafe-inline' https:; img-src * data: blob:; "
        "media-src * data: blob:; font-src * data:; connect-src 'self' https: wss:; "
        "object-src 'none'; base-uri 'self'; form-action 'none'; frame-ancestors *")
    return response


# ---------------------------------------------------------------------------
# What a designer needs to know, and what they can start from
# ---------------------------------------------------------------------------
#
# CEO: "they upload designs as html using the prompt they copy from the site
# and their own designs to convert their designs to usable html files for the
# website ... pick from existing stream element templates for tournaments and
# events."
#
# So three things had to exist beside the upload: the PROMPT an organiser
# copies into whatever tool drew their design, the LIST of names the runtime
# can fill, and a set of TEMPLATES to start from instead of uploading.
#
# The prompt names the fields explicitly. A designer given "make me an
# overlay" produces something beautiful that binds to nothing, and the fault
# only appears on air.

# The vocabulary is the feed's, not a second one
# ---------------------------------------------------------------------------
#
# The first version of this listed names like `tournament_name` and
# `home_score`. Nothing sends those. The feed sends `tournament.title` and a
# `teams` array, and `static/overlay-runtime.js` resolves a dotted path against
# exactly those roots, so every name in that first list would have resolved to
# an empty string. A designer would have followed the prompt precisely and got
# an overlay that filled with nothing, on air, with no error anywhere.
#
# That is the one-model rule with the serial numbers filed off: the prompt, the
# runtime and the feed are three views of ONE vocabulary, and the moment they
# are written out separately one of them is wrong and silent. So the lists
# below are the feed's own keys, `tests_overlay_vocabulary.py` asserts they
# stay that way, and the frontend reads them from here instead of keeping a
# fourth copy.

#: The names live in `overlay_vocabulary`; these are its answers in the shape
#: the prompt takes, under the names the tests import.
TOURNAMENT_NAMES = overlay_vocabulary.prompt_names(overlay_vocabulary.TOURNAMENT)
TOURNAMENT_REPEATS = overlay_vocabulary.prompt_repeats(overlay_vocabulary.TOURNAMENT)
EVENT_NAMES = overlay_vocabulary.prompt_names(overlay_vocabulary.EVENT)
EVENT_REPEATS = overlay_vocabulary.prompt_repeats(overlay_vocabulary.EVENT)


def prompt_with_studio(prompt, owner, kind):
    """The prompt, plus the names this particular studio already holds.

    CEO, 3 September 2026: "how will the site know what fonts to use and where
    inside the html files uploaded?"

    It does not, and that is the design: the uploaded file carries its own
    look, and V-ENT only fills the values that are marked. Nothing here
    restyles anybody's overlay.

    What the site CAN do is tell the designer what is already available, so a
    tool converting a design knows that `font-family: 'hero'` will resolve and
    that `asset.crowd` is a picture it may use. Without that the prompt
    describes a general capability and the designer has to guess the names.
    """
    from .models import StudioAsset

    field = 'event' if kind == 'event' else 'tournament'
    rows = StudioAsset.objects.filter(**{field: owner}).exclude(slot='')

    fonts = sorted({r.slot for r in rows if r.kind == 'font'})
    pictures = sorted({r.slot for r in rows if r.kind == 'image'})

    if not fonts and not pictures:
        return prompt + (
            '\n\nTHIS STUDIO HAS NO UPLOADED FONTS OR PICTURES YET\n\n'
            'So put every font and every design picture inside the file, as '
            'described above.')

    lines = ['\n\nWHAT THIS STUDIO ALREADY HOLDS\n']
    if fonts:
        lines.append('Fonts, usable directly as a font-family with no '
                     '@font-face of your own:')
        lines.extend("  font-family: '%s';" % slot for slot in fonts)
    if pictures:
        lines.append('\nPictures, usable on an img with data-vent-src:')
        lines.extend('  <img data-vent-src="asset.%s">' % slot
                     for slot in pictures)
    return prompt + '\n'.join(lines)

#: Where a name sits in the object a script gets, where that differs from the
#: name itself. The runtime hands the team the link points at to `build()` as
#: `data.__team`, and `standings` is its other name for `teams`.
_DATA_PATHS = {'standings': 'teams', 'players': '__team.players',
               'slots': 'lineups.<n>.slots'}
_TEAM_ROOTS = (('team.', '__team.'), ('player.', '__team.players.<n>.'))


def _data_path(name):
    for old, new in _TEAM_ROOTS:
        if name.startswith(old):
            return new + name[len(old):]
    return _DATA_PATHS.get(name, name)


def _place(tree, path):
    """One dotted path into the tree; `<n>` after a key makes it a list."""
    parts = path.split('.')
    node = tree
    for position, part in enumerate(parts):
        if part == '<n>':
            continue
        if position == len(parts) - 1:
            node.setdefault(part, None)
            return
        is_list = parts[position + 1] == '<n>'
        child = node.get(part)
        if child is None:
            child = node[part] = [{}] if is_list else {}
        node = child[0] if isinstance(child, list) else child


def prompt_data_tree(kind):
    """The shape of the object a script gets, built from the vocabulary.

    `{key: None}` is a value, a dict is an object, a one item list is a list of
    rows. The clock's text is left out: the runtime works it out itself for a
    marked element, and the object a script reads does not carry it.
    """
    tree = {}
    for name in overlay_vocabulary.names(kind):
        if name != 'clock.text':
            _place(tree, _data_path(name))
    for row in overlay_vocabulary.lists(kind):
        for field in row['fields']:
            _place(tree, '%s.<n>.%s' % (_data_path(row['key']), field))
    return tree


def _shape(node, indent=0):
    """A node of the tree as one readable block."""
    if isinstance(node, list):
        return '[ %s ]' % _shape(node[0], indent)
    items = []
    for key, child in node.items():
        if child is None:
            items.append(key)
        elif key == 'away' and child == node.get('home'):
            items.append('away: the same keys as home')
        else:
            items.append('%s: %s' % (key, _shape(child, indent + 2)))
    flat = '{ %s }' % ', '.join(items)
    if len(flat) <= 80 and '\n' not in flat:
        return flat
    pad = ' ' * (indent + 2)
    lines, current = [], ''
    for item in items:
        nested = ':' in item
        if current and (nested or len(current) + len(item) > 76):
            lines.append(current)
            current = ''
        if nested:
            lines.append(item + ',')
        else:
            current += (' ' if current else '') + item + ','
    if current:
        lines.append(current)
    return '{\n%s\n%s}' % ('\n'.join(pad + line for line in lines), ' ' * indent)


def _data_shape(kind):
    about = {}
    for entry in overlay_vocabulary.entries(kind):
        root = _data_path(entry['key']).split('.')[0]
        groups = about.setdefault(root, [])
        if entry['group'] not in groups:
            groups.append(entry['group'])
    for row in overlay_vocabulary.lists(kind):
        about.setdefault(_data_path(row['key']).split('.')[0], [row['detail']])
    blocks = []
    for root, node in prompt_data_tree(kind).items():
        blocks.append('// %s\ndata.%s = %s' % (
            ', '.join(about.get(root, [])), root, _shape(node)))
    return '\n\n'.join(blocks)


_DESIGN_START = """I am giving you a design (a picture, a PSD export, a Figma frame, a screenshot).
Rebuild it as one HTML file: a stream overlay for V-ENT, which fills it from a
live %(kind)s and keeps it updating while the stream runs.

REBUILDING THE DESIGN

- Match it: the same layout, colours, fonts and pictures, with absolute
  positions on a 1920 by 1080 stage.
- Leave realistic sample text in, so the file looks right opened on its own.
- Long names must not break the layout. Give every piece of text a fixed box.
  Shrink a name that is too wide, to about 60%% of its size, then cut it with an
  ellipsis. Try a name of 20 characters and a 2 digit score.
- A font or a picture you were not given cannot be read out of a flat image. Ask
  for the font files, the background and the logos before you build. If they
  cannot be had, use the closest free font, put it inside the file, draw the
  background simply, and say so at the end.
- Words that are part of the design, like HEAD TO HEAD, stay as they are. Words
  that change, like a name, a round or a score, get a name from section 2.

WHERE IT SITS ON THE FRAME

The stage is the whole frame, so put each graphic where the design has it, and
anchor it to a corner or an edge:

    .lowerthird { position: absolute; left: 96px; bottom: 54px; }
    .centred    { position: absolute; left: 50%%; top: 50%%;
                  transform: translate(-50%%, -50%%); }

- Where the design puts something wins. Where it leaves you the choice, keep 96px
  clear across and 54px down from every edge, the broadcast safe area.
- A lower third belongs at the bottom left or bottom centre, a score bar at the
  top centre, a sponsor wall at the bottom centre.
- Anchor to one horizontal and one vertical edge, never all four: left and
  right together stretch the graphic when a name is longer than the sample.
- A design that fills the whole screen keeps its background, on an element of
  its own, never on html or body."""

_HTML_START = """I am giving you an HTML file that already exists. It is going to be a stream
overlay for V-ENT, which fills it from a live %(kind)s and keeps it updating
while the stream runs.

Do not redesign it. Change nothing but what is needed for data and for the
rules below. Keep every style, animation, keyframe, font, picture and piece of
layout as it is. Do not reformat, do not tidy, do not rename a class, and do
not remove anything you think is unused."""

_STARTS = {'design': _DESIGN_START, 'html': _HTML_START}

_FILE_RULES = """WHAT HAS TO TRAVEL INSIDE THE FILE

- The size is 1920 by 1080 pixels (1920x1080), which is a browser source.
- The background is see-through (transparent): no background colour on html or
  body, because the graphic is laid over video. A design that covers the whole
  screen carries its background on an element.
- ONE file with everything inside it: CSS, script, fonts and pictures. Nothing
  is loaded from outside. A venue's internet drops, and a missing font on air
  is a broken graphic. There is no folder beside an uploaded file, so a
  relative path is simply not there, and the browser substitutes SILENTLY.
- Fonts go in as base64:
    @font-face { font-family: 'Head';
                 src: url(data:font/woff2;base64,d09GMgAB...) format('woff2'); }
  Fonts the organiser uploaded to their V-ENT studio are already available by
  name. They are listed at the bottom.
- PICTURES that are part of the DESIGN go in as data URIs. Pictures the %(kind)s
  fills are marked for data (below).
- No iframe, no document.cookie, no localStorage."""


def _mark_section(kind):
    """How data gets in, with examples taken from the vocabulary."""
    entries = overlay_vocabulary.entries(kind)
    keys = [e['key'] for e in entries if '<' not in e['key']]
    # An event has no picture of its own, only the studio's, which says it
    # goes on an img.
    picture = next((e['key'] for e in entries if e['kind'] == 'picture' and '<' not in e['key']),
                   next(e['key'] for e in entries if 'img' in e['detail']))
    # A real slot name, so nobody copies the placeholder into a file.
    picture = picture.replace('<name>', 'hero')
    hideable = next((k for k in keys if '.is_' in k), keys[1])
    named = next(k for k in keys if k.endswith('.name'))
    first_list = overlay_vocabulary.lists(kind)[0]
    cells = ''.join('<td data-vent="%s">Sample</td>' % f for f in first_list['fields'][:3])
    return """1. HOW DATA GETS IN, simplest first

(a) Mark it.
- One value: add data-vent and keep the sample text. V-ENT replaces everything
  inside that element, so put no other tag in it. With no value it goes empty.
    <div data-vent="%(first)s">Sample text</div>
- A fixed word beside a value: mark only the value.
    <div>TODAY <span data-vent="%(first)s">Sample text</span></div>
- A picture: add data-vent-src to an img. The src you leave in the file is what
  shows when there is no picture, so make it a plain silhouette or badge, never
  a real person or club.
    <img src="data:image/png;base64,..." data-vent-src="%(picture)s" alt="">
- A list: add data-vent-repeat to the container. Its first child is the pattern
  for a row. You may leave more sample rows after it: V-ENT replaces them all.
  Nothing else goes in that container, so a heading sits outside it. Inside the
  row use the row's own field names alone.
    <tbody data-vent-repeat="%(list)s">
      <tr>%(cells)s</tr>
    </tbody>
- Hide something when there is no value:
    <div data-vent-show="%(show)s">Only drawn when there is one</div>

(b) Or mark nothing and give the parts clear ids, for example id="%(ident)s".
On V-ENT the organiser presses any text or picture and chooses what it shows.

(c) A script, for what marks cannot say (a bracket, words made from a value like
1ST IN GROUP A, a table with its own row logic). One file may use marks and a
script together. Define this function:
    <script>
    window.build = function (data) {
      // draw from data here
    };
    </script>
- V-ENT fills the marks first, then calls it, every time something changes. So
  it is also the place to shrink a long name to its box.
  window.VENT is the same object.
- When a value is empty write nothing in its place. Never leave the sample on
  screen: a wrong name on air is worse than none.
- Get all data from it: never fetch anything yourself (no fetch,
  XMLHttpRequest or WebSocket).
- It is not called when the file is opened on its own, so the sample text stays.
- Check a value is there before reading inside it, and change only what moved,
  so animations do not restart.""" % {
        'first': keys[0], 'picture': picture, 'list': first_list['key'], 'cells': cells,
        'show': hideable, 'ident': '-'.join(named.split('.')[-2:])}


def _names_section(kind):
    lines = ['2. THE NAMES', '',
             'These are the only names there are. Use them exactly. A part of the design',
             'with no name here stays ordinary text or artwork. <n> is a number counted',
             'from 0, and <name> is the name the organiser gave something in the studio.']
    group = None
    for entry in overlay_vocabulary.entries(kind):
        if entry['group'] != group:
            group = entry['group']
            lines += ['', group + ':']
        lines.append('  %-34s  %s' % (entry['key'], entry['detail']))
    return '\n'.join(lines)


def _lists_section(kind):
    lines = ['3. THE LISTS', '',
             'data-vent-repeat takes one of these. Inside a row, use the field names alone.', '']
    for row in overlay_vocabulary.lists(kind):
        lines.append('  %-34s  %s' % (row['key'], row['detail']))
        lines.append('      inside a row: %s' % ', '.join(row['fields']))
    return '\n'.join(lines)


_RAW_INSTANTS = {
    overlay_vocabulary.TOURNAMENT: 'data.tournament.starts_at is',
    overlay_vocabulary.EVENT: ('data.event.starts_at, and starts_at and ends_at on a programme row, '
                               'are'),
}


def _data_section(kind):
    text = ('4. THE DATA A SCRIPT GETS\n\n'
            'The names above, as objects. [ ] is a list of rows. Anything can be empty,\n'
            'null or missing before it is known (no match drawn or no clock running yet,\n'
            'say), so check first.\n\n'
            + _data_shape(kind)
            + _FORMATS[kind]
            + '\n\nA script can also read the raw instant: %s as the system holds it\n'
              '(like 2026-12-24T18:30:00Z). Print the starts_time and starts_date names instead.'
              % _RAW_INSTANTS[kind])
    if 'clock.text' in overlay_vocabulary.names(kind):
        text += ('\n\nFor a clock that ticks, mark an element data-vent="clock.text". V-ENT ticks\n'
                 'it every second, so a script does not have to.')
    return text


#: What the values look like, for a script that prints them (B8: a designer's
#: helper had to guess whether group_name already says "Group").
_FORMATS = {
    overlay_vocabulary.TOURNAMENT: """

What the values look like:
- group_name is the whole name, like Group A. It is empty for a knockout match.
- round_label is words, like Round 2, Quarter-finals or Final. stage_label is the
  stage it belongs to, like Group stage or Knockout.
- match_number counts the matches of one round, from 1.
- goal_difference is a number with no plus sign. Add the plus yourself.
- place is a number: 1, not 1st.
- penalties is null unless there was a shoot-out. Show it only then, if the
  design has room for it.
- logo is the player's own photo when a side is one person, and the team's badge
  when it is a team.
- qualified is true for whoever goes through. Colour a table by it, not by place,
  because how many go through is the organiser's choice.
- A tournament can have from 1 to 16 groups or more, of 3 to 8 rows. Say at the
  end how many your design holds.""",
    overlay_vocabulary.EVENT: '',
}

_SHOWS = {
    overlay_vocabulary.TOURNAMENT: """5. WHAT THE LINK SHOWS

The link chooses the match, never the file. The file just reads the match and
next names above.
- With nothing added to the link: the match the broadcast has on air. With
  nothing on air: the match being played, else the next to be played, else the
  last one played.
- ?m=<number> shows that match. ?m=final is the final. ?m=third is the third
  place match.
- ?station=<name> shows what is being played at that station now, else the next
  one there.
- ?t=TAG points the link at a team.
- Link options are not case sensitive.
- Never write a particular match, station or team into the file, and add no
  selection logic of your own.""",
    overlay_vocabulary.EVENT: """5. WHAT THE LINK SHOWS

An event overlay always shows the whole event: what is on now, what is next,
the door count and the sponsors. There is nothing to point it at, so add no
selection logic.""",
}

_CLOSING = """6. MOTION: ANIMATED OR STILL, BOTH ARE FINE

- Keep the motion the design or the file has. A single still frame may stay
  still.
- An entrance plays when the page loads, and V-ENT plays it again when the
  graphic is put on air. Give it animation-fill-mode: both so it can.
- Things that stay on air may loop for ever, like a ticker.
- NEVER use prefers-reduced-motion. Venue PCs often have animations switched
  off, and the graphic would freeze on air.
- Animate with CSS animation or the Web Animations API.

7. CHECK BEFORE YOU HAND IT BACK

- It opens from disk with no console error.
- It is exactly 1920 by 1080.
- The background is see-through.
- Zero requests leave the file.
- Only names from the lists above are used.
- There is no prefers-reduced-motion anywhere.
- The sample text is there, and a 20 character name and a 2 digit score fit.

8. SEND BACK

Send back the complete file. Under it, in a few short lines, say which fonts or
pictures you did not have, which parts of the design had no name to use, and
which of the checks above you could not run. Add nothing else."""


def _prompt_for(kind, start):
    """The text somebody copies into whatever tool turns their design into a file.

    Two starts (a design, or an HTML file) and one body. Every name in it comes
    from `overlay_vocabulary`, so it cannot describe a name the feed does not
    send.
    """
    return '\n\n'.join((
        _STARTS[start] % {'kind': kind},
        _FILE_RULES % {'kind': kind},
        _mark_section(kind),
        _names_section(kind),
        _lists_section(kind),
        _data_section(kind),
        _SHOWS[kind],
        _CLOSING))


DESIGNER_PROMPTS = {
    kind: {start: _prompt_for(kind, start) for start in _STARTS}
    for kind in (overlay_vocabulary.TOURNAMENT, overlay_vocabulary.EVENT)}
DESIGNER_PROMPT_TOURNAMENT = DESIGNER_PROMPTS[overlay_vocabulary.TOURNAMENT]['design']
DESIGNER_PROMPT_EVENT = DESIGNER_PROMPTS[overlay_vocabulary.EVENT]['design']


def prompts_with_studio(owner, kind):
    """`{design, html}`, each with what this studio already holds."""
    return {start: prompt_with_studio(text, owner, kind)
            for start, text in DESIGNER_PROMPTS[kind].items()}


#: Every name the runtime can fill, for the upload audit.
BINDINGS_FOR_TOURNAMENT = overlay_vocabulary.accepted(overlay_vocabulary.TOURNAMENT)
BINDINGS_FOR_EVENT = overlay_vocabulary.accepted(overlay_vocabulary.EVENT)

#: What the frontend shows as "What it can show".
FIELD_HELP_TOURNAMENT = overlay_vocabulary.help_names(overlay_vocabulary.TOURNAMENT)
FIELD_HELP_EVENT = overlay_vocabulary.help_names(overlay_vocabulary.EVENT)
REPEAT_HELP_TOURNAMENT = overlay_vocabulary.help_repeats(overlay_vocabulary.TOURNAMENT)
REPEAT_HELP_EVENT = overlay_vocabulary.help_repeats(overlay_vocabulary.EVENT)

# Something to start from. Named for the moment they are used rather than for
# their shape, because an organiser is choosing a job and not a rectangle.
def _starting_points(kind):
    """The generated designs of one kind, as the upload screen offers them."""
    return [{'key': r['key'], 'name': r['name'], 'detail': r['says']}
            for r in overlay_catalogue.rows_for(kind) if r['built']]


TEMPLATES_FOR_TOURNAMENT = _starting_points('tournament')
TEMPLATES_FOR_EVENT = _starting_points('event')


def _upload_refusal(request, upload):
    """Why this file cannot be an overlay, as a response, or None. A first
    upload and a replacement are refused for exactly the same reasons."""
    if upload is None:
        return _error('Choose an HTML file.', 'VALIDATION_ERROR')
    if not str(upload.name).lower().endswith(ACCEPTED):
        return _error('An overlay is an HTML file.', 'NOT_HTML')
    if upload.size > MAX_BYTES:
        return _error('That file is larger than %dMB.'
                      % (MAX_BYTES // 1024 // 1024), 'TOO_LARGE',
                      extra={'max_mb': MAX_BYTES // 1024 // 1024})
    return uploads.files_refusal(request, 'file', kinds=('html',), max_bytes=MAX_BYTES)


def _warnings(markup, for_event):
    """Told at upload rather than discovered on air, which is the only moment
    it is cheap to fix. One review covers everything a file can get wrong that
    nothing errors on (see overlay_audit); the same rows are sent again with
    every listing, per file, so they stay on the card they belong to."""
    from . import overlay_audit
    known = BINDINGS_FOR_EVENT if for_event else BINDINGS_FOR_TOURNAMENT
    return [n['text'] for n in overlay_audit.review(markup, known)
            if n['level'] == overlay_audit.WARNING]


def _free_name(tournament, event, name):
    """The same design added twice is "Versus card", then "Versus card 2"
    (inbox 725): one list cannot hold two things called the same."""
    owned = TournamentOverlay.objects.filter(tournament=tournament, event=event)
    taken = {overlay_names.shown(n).casefold() for n in owned.values_list('name', flat=True)}
    free, number = name, 1
    while free.casefold() in taken:
        number += 1
        tail = ' %d' % number
        free = name[:120 - len(tail)] + tail
    return free


def _create_overlay(request, tournament=None, event=None, user=None):
    """Upload one HTML file and turn it into an address OBS can open.

    Shared by both owners deliberately. The validation, the inspection of what
    the file binds to, and the warning about names the runtime cannot fill are
    the same job whichever kind of thing the overlay is for, and a second copy
    would drift.
    """
    # Start from one of ours instead of uploading. The organiser owns the file
    # from that moment: it lands in exactly the same place an upload does, and
    # is editable, rotatable and removable the same way. A template that could
    # only be used as-is would be a fourth thing to maintain rather than a
    # starting point.
    template_key = str(request.data.get('template') or '').strip()
    if template_key:
        kind = 'event' if event is not None else 'tournament'
        row = overlay_catalogue.find(template_key, kind)
        if row is None:
            return _error('There is no overlay by that name. Reload the page and choose again.',
                          'UNKNOWN_TEMPLATE')
        markup = overlay_catalogue.markup(template_key, kind)
        upload = ContentFile(markup.encode('utf-8'),
                             name='%s-%s.html' % (kind, template_key))
        default_name = (template_key.replace('_', ' ').capitalize() if row['built']
                        else row['name'])
    else:
        upload = request.FILES.get('file')
        default_name = None
    refused = _upload_refusal(request, upload)
    if refused:
        return refused

    markup = upload.read().decode('utf-8', 'replace')
    upload.seek(0)

    binding, fields, _ = overlay_binding.inspect(markup)
    warnings = _warnings(markup, event is not None)

    name = overlay_names.shown(request.data.get('name') or default_name or upload.name)[:120]
    if template_key:
        name = _free_name(tournament, event, name)

    overlay = TournamentOverlay.objects.create(
        tournament=tournament, event=event,
        name=name,
        file=upload, binding=binding, bound_fields=fields,
        created_by=user or _viewer(request))

    return Response({'status': 'success', 'data': {
        'overlay': serialize(overlay, request),
        'warnings': warnings,
    }, 'message': 'Overlay uploaded.'}, status=status.HTTP_201_CREATED)


# ---------------------------------------------------------------------------
# The same thing, owned by an event
# ---------------------------------------------------------------------------
#
# An event has a programme, a door count, ticket sales and sponsors, all of
# which somebody wants on a screen behind a stage. It was tournament-only, so
# an organiser running an event had nowhere to upload a design and no URL to
# paste into OBS - the same shape of gap as short links, and the reason
# `tools/check-parity.py` has a row for this pair.

def _event(key):
    # The event app's own resolver, which reads the slug history.
    from vent_event.refs import event_by_ref
    return event_by_ref(key)


def _may_manage_event(user, event):
    from .production_access import may_run_production
    return may_run_production(user, event)


@api_view(['GET', 'POST'])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def event_overlays(request, event_id):
    """GET/POST /event/<id>/overlays/"""
    event = _event(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)
    if not _may_manage_event(user, event):
        return _error('Only the organiser can manage overlays.',
                      'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    if request.method == 'GET':
        rows = TournamentOverlay.objects.filter(event=event)
        prompts = prompts_with_studio(event, 'event')
        return _ok({'overlays': [serialize(o, request) for o in rows],
                    'count': rows.count(),
                    'fields': BINDINGS_FOR_EVENT,
                    'field_help': FIELD_HELP_EVENT,
                    'repeat_help': REPEAT_HELP_EVENT,
                    'prompt': prompts['design'],
                    'prompts': prompts,
                    'templates': TEMPLATES_FOR_EVENT}, 'Overlays')

    return _create_overlay(request, event=event, user=user)


@api_view(['DELETE', 'POST'])
def event_overlay_detail(request, event_id, overlay_id):
    event = _event(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not _may_manage_event(_viewer(request), event):
        return _error('Only the organiser can change an overlay.',
                      'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    overlay = TournamentOverlay.objects.filter(event=event, pk=overlay_id).first()
    if overlay is None:
        return _error('Overlay not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    # Where it sits, exactly as on the tournament side. An event broadcast has
    # a lower third that has to clear a bug in the corner as much as a
    # tournament does, and building this for one of the two is the fault
    # `tools/check-parity.py` exists for.
    if request.method == 'POST':
        try:
            overlay.options = presentation.clean(request.data.get('options'))
        except presentation.PresentationError as err:
            return _error(str(err), 'INVALID_PRESENTATION',
                          status.HTTP_400_BAD_REQUEST,
                          extra={'field': err.field})
        overlay.save(update_fields=['options'])
        return _ok({'overlay': serialize(overlay, request)}, 'Saved.')

    overlay.delete()
    return _ok({'removed': overlay_id}, 'Overlay removed.')


# ---------------------------------------------------------------------------
# A whole pack at once, and a new revision behind the same address
# ---------------------------------------------------------------------------
#
# Challengers Cup, December 2026: the pack was 41 files, the upload took one at
# a time and there was no "replace this file", so both new revisions were
# swapped by shell to keep the links in OBS working (inbox 679: "the urls never
# change no matter what").


def _owned_overlay(request, tournament_id, overlay_id):
    """(overlay, error), guarded as `overlay_detail` is."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return None, _error('Tournament not found.', 'NOT_FOUND',
                            status.HTTP_404_NOT_FOUND)
    if not _may_manage(_viewer(request), tournament):
        return None, _error('Only the organiser can change an overlay.',
                            'NOT_TOURNAMENT_ORGANIZER', status.HTTP_403_FORBIDDEN)
    overlay = TournamentOverlay.objects.filter(
        tournament=tournament, pk=overlay_id).first()
    if overlay is None:
        return None, _error('Overlay not found.', 'NOT_FOUND',
                            status.HTTP_404_NOT_FOUND)
    return overlay, None


def _owned_event_overlay(request, event_id, overlay_id):
    """(overlay, error), guarded as `event_overlay_detail` is."""
    event = _event(event_id)
    if event is None:
        return None, _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not _may_manage_event(_viewer(request), event):
        return None, _error('Only the organiser can change an overlay.',
                            'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)
    overlay = TournamentOverlay.objects.filter(event=event, pk=overlay_id).first()
    if overlay is None:
        return None, _error('Overlay not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return overlay, None


def _bytes_of(field):
    try:
        with field.storage.open(field.name, 'rb') as handle:
            return handle.read()
    except OSError:
        return None


def _replace_file(request, overlay):
    """A new file behind the same address. The token, the short name, the
    wiring, the text layers and the position all stay."""
    upload = request.FILES.get('file')
    refused = _upload_refusal(request, upload)
    if refused:
        return refused
    content = upload.read()
    upload.seek(0)
    markup = content.decode('utf-8', 'replace')

    old = _bytes_of(overlay.file)
    # Changed pieces the new file no longer holds are named, like lost wiring.
    # The looks themselves stay, so putting the old file back brings them back.
    lost = overlay_looks.lost((old or b'').decode('utf-8', 'replace'), markup, overlay.looks)
    added = {design_binding.added_selector(row['id']): row.get('name') or row['id']
             for row in (overlay.looks or {}).get('added') or []}

    # The same bytes again (the whole pack dropped in for the three files that
    # changed) must not push the older file out of the one step of undo.
    if content != old:
        overlay.previous_file = overlay.file.name
        overlay.file = upload
        overlay.binding, overlay.bound_fields, _ = overlay_binding.inspect(markup)
        overlay.save(update_fields=['file', 'previous_file', 'binding',
                                    'bound_fields', 'updated_at'])

    warnings = _warnings(markup, bool(overlay.event_id))
    pieces = [s for s in lost if s not in added]
    if pieces:
        warnings.append('Your changes to these pieces have nowhere to go in the new file: %s'
                        % ', '.join(pieces))
    hidden = [added[s] for s in lost if s in added]
    if hidden:
        warnings.append('These added pieces followed something the new file does not have, so '
                        'they are hidden: %s' % ', '.join(hidden))
    return _ok({'overlay': serialize(overlay, request), 'warnings': warnings,
                'lost_looks': lost},
               'File replaced. The link stays.')


def _restore_file(request, overlay):
    """The file before this one, and this one kept in its place, so a wrong press
    is undone by the same press."""
    content = _bytes_of(overlay.previous_file) if overlay.previous_file else None
    if content is None:
        return _error('There is no previous file to put back.', 'NOTHING_TO_UNDO')
    overlay.file, overlay.previous_file = overlay.previous_file.name, overlay.file.name
    overlay.binding, overlay.bound_fields, _ = overlay_binding.inspect(
        content.decode('utf-8', 'replace'))
    overlay.save(update_fields=['file', 'previous_file', 'binding',
                                'bound_fields', 'updated_at'])
    return _ok({'overlay': serialize(overlay, request)}, 'The previous file is back.')


def _plan(request, rows):
    """For each file name, the overlay of this owner a new upload of it would
    replace: the one holding the short name a first upload of it would take."""
    data = request.data
    names = data.get('names') if isinstance(data, dict) else None
    if (not isinstance(names, list) or not names or len(names) > MAX_PLAN_NAMES
            or not all(isinstance(n, str) and 0 < len(n) <= 255 for n in names)):
        return _error('Send the file names you want to upload.', 'VALIDATION_ERROR')

    held = {o.short_name: o for o in rows}
    files = []
    for name in names:
        overlay = held.get(overlay_names.pick(name, ()))
        files.append({'name': name, 'replaces': None if overlay is None else {
            'id': overlay.id, 'name': overlay_names.shown(overlay.name),
            'url': request.build_absolute_uri(overlay_path(overlay))}})
    return _ok({'files': files, 'max_bytes': MAX_BYTES, 'accepted': list(ACCEPTED)})


@api_view(['POST'])
def overlay_plan(request, tournament_id):
    """POST /tournament/<ref>/overlays/plan/ {"names": [...]}"""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)
    if not _may_manage(user, tournament):
        return _error('Only the organiser can manage overlays.',
                      'NOT_TOURNAMENT_ORGANIZER', status.HTTP_403_FORBIDDEN)
    return _plan(request, TournamentOverlay.objects.filter(
        tournament=tournament).select_related('tournament'))


@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def overlay_file(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/file/"""
    overlay, error = _owned_overlay(request, tournament_id, overlay_id)
    return error or _replace_file(request, overlay)


@api_view(['POST'])
def overlay_file_undo(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/file/undo/"""
    overlay, error = _owned_overlay(request, tournament_id, overlay_id)
    return error or _restore_file(request, overlay)


@api_view(['POST'])
def event_overlay_plan(request, event_id):
    """POST /event/<ref>/overlays/plan/ {"names": [...]}"""
    event = _event(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)
    if not _may_manage_event(user, event):
        return _error('Only the organiser can manage overlays.',
                      'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)
    return _plan(request, TournamentOverlay.objects.filter(
        event=event).select_related('event'))


@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser])
def event_overlay_file(request, event_id, overlay_id):
    """POST /event/<ref>/overlays/<id>/file/"""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _replace_file(request, overlay)


@api_view(['POST'])
def event_overlay_file_undo(request, event_id, overlay_id):
    """POST /event/<ref>/overlays/<id>/file/undo/"""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _restore_file(request, overlay)


@api_view(['POST'])
def event_overlay_animation(request, event_id, overlay_id):
    """POST /event/<ref>/overlays/<id>/animation/ {"action": "hide" | "show"},
    so an event's overlay is taken off air from its card as a tournament's is."""
    overlay, error = _owned_event_overlay(request, event_id, overlay_id)
    return error or _animate(request, overlay)
