"""Uploading an overlay, and the URL that goes into OBS.

    GET    /tournament/<t>/overlays/            the organiser's list
    POST   /tournament/<t>/overlays/            upload one
    DELETE /tournament/<t>/overlays/<id>/       remove it
    POST   /tournament/<t>/overlays/<id>/rotate/   change its URL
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

import json
import re

from django.http import HttpResponse
from django.utils.html import escape
from django.views.decorators.clickjacking import xframe_options_exempt
from rest_framework import status
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from django.core.files.base import ContentFile

from vent_auth.models import Users

from . import overlay_binding, overlay_templates, presentation, text_layers
from .models import Tournament, TournamentOverlay
from vent_auth import uploads

#: An overlay is markup. A 5MB one is already unusual; the KON10DR pack reaches
#: 3.3MB only because it inlines every image as base64.
MAX_BYTES = 8 * 1024 * 1024


def _error(message, code, http=status.HTTP_400_BAD_REQUEST, extra=None):
    return Response({'status': 'error', 'code': code, 'message': message,
                     'data': extra or {}}, status=http)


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
        key = 'overlay-notes:v1:%s:%s:%s:%s:%s' % (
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
    # The whole reason the feature exists: a URL somebody can paste.
    url = request.build_absolute_uri(overlay_path(overlay))
    # What it is bound to, said in words rather than left to be inferred from
    # which screen it happens to be listed on. An organiser running four
    # tournaments and two events has one folder of HTML files and no way to
    # tell from a filename which URL is pointed at which thing.
    owner = overlay.owner
    return {
        'id': overlay.id,
        'name': overlay.name,
        'url': url,
        # A file wired in the studio (B9) follows the tournament as much as one
        # its designer marked, whatever the upload found in it.
        'binding': ('marked' if overlay.bindings and overlay.binding == 'none' else overlay.binding),
        'bound_fields': overlay.bound_fields,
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
        return _ok({'overlays': [serialize(o, request) for o in rows],
                    'count': rows.count(),
                    # What the runtime can fill, the prompt a designer is
                    # given, and what they can start from instead of drawing.
                    # Sent with the list so the page never keeps its own copy
                    # of names the server is the authority on.
                    'fields': BINDINGS_FOR_TOURNAMENT,
                    'field_help': FIELD_HELP_TOURNAMENT,
                    'repeat_help': REPEAT_HELP_TOURNAMENT,
                    'prompt': prompt_with_studio(
                        DESIGNER_PROMPT_TOURNAMENT, tournament, 'tournament'),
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


@api_view(['POST'])
def rotate(request, tournament_id, overlay_id):
    """A new URL for the same file.

    The old one stops working immediately, which is the point: a URL pasted into
    a machine at a venue eighteen months ago is a URL somebody else may have.
    """
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)
    if not _may_manage(_viewer(request), tournament):
        return _error('Only the organiser can rotate a URL.',
                      'NOT_TOURNAMENT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    overlay = TournamentOverlay.objects.filter(
        tournament=tournament, pk=overlay_id).first()
    if overlay is None:
        return _error('Overlay not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    import secrets
    overlay.token = secrets.token_urlsafe(24)[:48]
    overlay.save(update_fields=['token'])
    return _ok({'overlay': serialize(overlay, request)}, 'The URL has changed.')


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
    overlay = TournamentOverlay.objects.filter(token=str(token)).first()
    if overlay is None:
        return HttpResponse('{"status":"error","code":"NOT_FOUND"}', status=404,
                            content_type='application/json')
    body = {'status': 'success', 'data': {
        'animation': design_binding.animation_of(overlay),
        'bindings_version': overlay.updated_at.isoformat() if overlay.updated_at else '',
    }}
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


@api_view(['GET'])
def design_elements(request, tournament_id, overlay_id):
    """GET /tournament/<ref>/overlays/<id>/elements/ (B9): what in the file can
    carry data, the fields it can point at, and what is wired now."""
    from . import design_binding
    overlay, error = _bindable(request, tournament_id, overlay_id)
    if error is not None:
        return error
    return _ok({
        'elements': design_binding.elements(_markup(overlay)),
        'fields': design_binding.field_catalogue(),
        'row_fields': design_binding.ROW_FIELDS,
        'bindings': overlay.bindings or [],
        'animation': design_binding.animation_of(overlay),
    })


@api_view(['POST'])
def design_bindings(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/bindings/ {"bindings": [...]} (B9)."""
    from . import design_binding
    overlay, error = _bindable(request, tournament_id, overlay_id)
    if error is not None:
        return error
    try:
        cleaned = design_binding.clean_bindings(_markup(overlay), request.data.get('bindings'))
    except design_binding.BindingError as err:
        return _error('That wiring does not fit this file: %s %s' % (err.code, err.detail),
                      err.code, status.HTTP_400_BAD_REQUEST, extra={'detail': err.detail})
    overlay.bindings = cleaned
    overlay.save(update_fields=['bindings', 'updated_at'])
    return _ok({'bindings': cleaned}, 'Saved. The design fills from the tournament now.')


@api_view(['POST'])
def design_animation(request, tournament_id, overlay_id):
    """POST /tournament/<ref>/overlays/<id>/animation/ (B9)

    {"action": "play" | "hide" | "show" | "hold" | "release"} and/or
    {"replay_on_change": bool}. Play plays the design's animation again from the
    start; hold keeps it as it is when the data changes; hide takes it off."""
    from . import design_binding
    overlay, error = _bindable(request, tournament_id, overlay_id)
    if error is not None:
        return error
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
        studio_token = str(request.GET.get('s') or '').strip()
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

    tag = (
        '<script id="vent-overlay-runtime" '
        'data-feed="%s" data-every="4000"%s%s%s%s%s src="%s"></script>'
        % (feed, follow_attr, layers_attr, sits_attr, binds_attr, state_attr, runtime))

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

#: Dotted names a tournament overlay can carry, and what each one is.
TOURNAMENT_NAMES = [
    ('tournament.title', 'the tournament title'),
    ('tournament.game', 'which game it is'),
    ('tournament.logo', 'the tournament logo, on an img'),
    ('tournament.starts_at', 'when it starts'),
    ('team.tag', 'the short tag of the team this overlay is pointed at'),
    ('team.name', 'that team'),
    ('team.logo', 'that team logo, on an img'),
    ('team.place', 'where they are in the table'),
    ('team.played', 'matches they have played'),
    ('team.won', 'matches won'),
    ('team.lost', 'matches lost'),
    ('team.points_for', 'points scored'),
    ('team.points_against', 'points conceded'),
    ('player.ign', 'the first player in that team'),
    ('player.id', 'their in-game id'),
    ('player.img', 'their picture, on an img'),
    ('player.represents',
     'the club that player actually plays for, when the side is a squad '
     'assembled for this tournament rather than a club'),
    ('asset.<name>',
     'a picture or clip uploaded to the studio, on an img or a video. '
     'The organiser types the name when they upload it, so write '
     'asset.hero and whatever they call hero appears there'),
]

#: What `data-vent-repeat` may be on a tournament overlay, and the bare field
#: names addressable inside one.
TOURNAMENT_REPEATS = [
    ('standings', 'the table, best record first',
     ['place', 'tag', 'name', 'logo', 'played', 'won', 'lost',
      'points_for', 'points_against']),
    ('teams', 'everybody in the tournament, same fields as standings',
     ['place', 'tag', 'name', 'logo', 'played', 'won', 'lost',
      'points_for', 'points_against']),
    ('players', 'the roster of the team this overlay is pointed at',
     ['ign', 'id', 'img', 'pictures', 'represents', 'represents_logo',
      'is_captain', 'record']),
    ('live', 'matches in progress right now',
     ['round', 'match', 'status', 'home', 'away', 'score']),
    ('sponsors', 'the people who paid for the banners',
     ['name', 'logo', 'website']),
    ('assets', 'everything uploaded to this studio, newest first',
     ['id', 'name', 'kind', 'url', 'slot', 'team_tag', 'player']),
    ('lineups', 'the EAFC squads players picked, one row per player',
     ['player', 'formation', 'complete']),
    ('slots', "inside a lineup: the cards, the eleven first then the bench",
     ['slot_index', 'position', 'name', 'rating', 'club', 'nation',
      'item_type', 'image_url', 'frame_url']),
]

#: And on an event. An event has no bracket; it has a programme, a door count,
#: ticket sales and the people who paid for the banners.
EVENT_NAMES = [
    ('event.name', 'the event title'),
    ('event.venue', 'where it is'),
    ('event.starts_at', 'when it starts'),
    ('event.now_on', 'what is happening now, read from the programme'),
    ('event.room', 'which room that is in'),
    ('event.next_on', 'what is on next'),
    ('event.next_room', 'which room that is in'),
    ('event.attending', 'how many people are through the door'),
    ('event.tickets_sold', 'how many tickets have gone'),
    ('event.capacity', 'how many the room holds'),
    ('asset.<name>',
     'a picture or clip uploaded to the studio, on an img or a video. '
     'The organiser types the name when they upload it, so write '
     'asset.hero and whatever they call hero appears there'),
]

EVENT_REPEATS = [
    ('programme', 'the running order for the day',
     ['title', 'room', 'starts_at', 'ends_at', 'speaker']),
    ('sponsors', 'the people who paid for the banners',
     ['name', 'logo']),
    ('assets', 'everything uploaded to this studio, newest first',
     ['id', 'name', 'kind', 'url', 'slot', 'team_tag', 'player']),
]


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

def _prompt_for(kind, names, repeats, pointing):
    """The text an organiser copies into whatever tool drew their design.

    Written out in full rather than summarised. Somebody pasting this along
    with their file should get back something that works here and looks exactly
    as it did, without coming back to read anything else. It is built from the
    lists above so it cannot describe a name the feed does not send.
    """
    first = names[0][0]
    second = names[1][0]
    an_image = next((k for k, why in names if 'img' in why or 'logo' in k), None)
    a_repeat = repeats[0]
    row_example = ''.join(
        '<td data-vent="%s">%s</td>' % (f, f) for f in a_repeat[2][:3])

    lines = ['  %s  %s' % (key.ljust(24), why) for key, why in names]
    repeat_lines = [
        '  %s  %s\n      inside it: %s'
        % (key.ljust(12), why, ', '.join(fields))
        for key, why, fields in repeats]

    return """I have an HTML file for a livestream overlay. I want to upload it to V-ENT so
it fills itself from a live %(kind)s and keeps updating while the stream runs.

Please edit my file so the parts that should follow the %(kind)s are marked,
and change NOTHING else. Keep every style, animation, keyframe, font, gradient,
image and piece of layout exactly as it is. Do not reformat, do not tidy, do not
rename a class, and do not remove anything you think is unused. I need to open
the file afterwards and recognise it.

HOW TO MARK IT

- A single value: add data-vent="..." to the element and LEAVE ITS CURRENT TEXT
  in place as the placeholder, so the file still looks right opened on its own.
    <div class="headline" data-vent="%(first)s">Whatever it says now</div>

- An image: add data-vent-src="..." and leave the existing src alone.
    <img class="crest" src="logos/ax.png" data-vent-src="%(image)s" alt="">

- A repeating list: put data-vent-repeat="..." on the container and keep
  EXACTLY ONE child inside it as the template. Delete the other repeated
  children. Inside the template, address the row's own fields with no prefix.
    <tbody data-vent-repeat="%(repeat)s">
      <tr>%(row)s</tr>
    </tbody>

- Something that should disappear when there is no value:
    <div data-vent-show="%(second)s">Only drawn when there is one</div>

THE ONLY NAMES THAT EXIST

%(names)s

  data-vent-repeat may be one of:

%(repeats)s

Use only those names. If part of my design has no matching name, LEAVE IT
EXACTLY AS IT IS and list at the end which parts you left alone and why.

WHAT HAS TO TRAVEL INSIDE THE FILE

Once uploaded, my file is served on its own. There is no folder beside it, so
anything it loads by a relative path is simply not there, and the browser
substitutes SILENTLY: the overlay goes on air in the wrong typeface, or with a
missing picture, and nothing says so.

- FONTS. Put every font INSIDE the file as a base64 data URI:
    @font-face { font-family: 'Head';
                 src: url(data:font/woff2;base64,d09GMgAB...) format('woff2'); }
  A font on a public host (Google Fonts, a CDN) also works. A relative path
  like url(fonts/Head.woff2) does NOT.
  If the organiser has uploaded fonts to their V-ENT studio, they are already
  available by name and need no @font-face at all: just use the name they gave
  it, for example font-family: 'hero'. The list of names they have is at the
  bottom of this prompt.

- PICTURES that are part of the DESIGN rather than the data: same rule. A data
  URI, or an absolute URL. Anything a relative path points at is gone.

- Pictures the tournament fills are different and need none of this: mark them
  with data-vent-src and the runtime supplies the address.

ANIMATED OR STILL, BOTH ARE FINE

Some designs are motion and some are a single frame. Keep whichever mine is.

- If it animates in, leave the animation exactly as it is. It plays when the
  browser source loads, which is when the operator brings it up.
- Do not add an animation to a still design to make it feel livelier.
- Avoid `infinite` unless my design genuinely never stops, like a ticker. A
  broadcast runs for six hours and a graphic that breathes for all of it is
  both distracting and real work for the machine.
- Respect prefers-reduced-motion if you are adding anything at all.

WHAT NOT TO DO

- Do not add a <script>. V-ENT injects its own runtime ahead of the file.
- Do not fetch, XMLHttpRequest or WebSocket anything. The runtime does that.
- Do not add an <iframe>.
- Do not touch document.cookie or localStorage.
- Do not add a background colour to <body> unless my design already had one:
  an overlay is composited over video and its background must stay transparent.
- Do not change the pixel dimensions of the stage. It is designed for a
  1920x1080 browser source.

WHERE IT SITS ON THE FRAME

The stage is the whole 1920x1080 frame and my graphic is placed inside it, so
where it sits is decided by my file and I can move it by changing one rule.
Anchor it to a corner or an edge rather than by trial and error:

    .lowerthird { position: absolute; left: 96px; bottom: 54px; }
    .centred    { position: absolute; left: 50%%; top: 50%%;
                  transform: translate(-50%%, -50%%); }

- Keep 96px clear across and 54px down from every edge. That is the 5 per cent
  safe area; broadcasters cut into the edges and a lower third flush to the
  bottom loses its descenders.
- A lower third belongs at the bottom left or the bottom centre. A score bar
  belongs at the top centre. A sponsor wall belongs at the bottom centre.
- Anchor to ONE horizontal and ONE vertical edge, never all four. Setting left
  and right together stretches the graphic across the frame the moment a name
  is longer than the placeholder.

(V-ENT's own graphics carry a Sits setting in the studio, with a nine point
grid and a pixel nudge. An uploaded file does not need one: it is my design and
this rule is mine to change.)

%(pointing)s

Give me back the complete file.""" % {
        'kind': kind,
        'first': first,
        'second': second,
        'image': an_image or first,
        'repeat': a_repeat[0],
        'row': row_example,
        'names': '\n'.join(lines),
        'repeats': '\n'.join(repeat_lines),
        'pointing': pointing,
    }


DESIGNER_PROMPT_TOURNAMENT = _prompt_for(
    'tournament', TOURNAMENT_NAMES, TOURNAMENT_REPEATS,
    """WHICH TEAM IT SHOWS

The overlay is pointed at a team with ?t=TAG on its URL. Do not add any
selection logic for that: the runtime reads it and picks the team.""")

DESIGNER_PROMPT_EVENT = _prompt_for(
    'event', EVENT_NAMES, EVENT_REPEATS,
    """WHAT IT SHOWS

An event overlay always shows the whole event: what is on now, what is next,
the door count and the sponsors. There is nothing to point it at, so do not
add any selection logic.""")


def _accepted(names, repeats):
    """Every name the runtime can resolve on this kind of overlay.

    Both the dotted paths and the bare row fields, because a file legitimately
    writes `data-vent="name"` inside a repeat, and a warning that fires on
    correct markup is a warning people learn to ignore.
    """
    out = [key for key, _why in names]
    for key, _why, fields in repeats:
        out.append(key)
        out.extend(fields)
    return sorted(set(out))


BINDINGS_FOR_TOURNAMENT = _accepted(TOURNAMENT_NAMES, TOURNAMENT_REPEATS)
BINDINGS_FOR_EVENT = _accepted(EVENT_NAMES, EVENT_REPEATS)

#: What the frontend shows as a picker. The dotted names alone, with their
#: descriptions, because a bare row field is meaningless out of its repeat.
FIELD_HELP_TOURNAMENT = [{'name': k, 'detail': w} for k, w in TOURNAMENT_NAMES]
FIELD_HELP_EVENT = [{'name': k, 'detail': w} for k, w in EVENT_NAMES]
REPEAT_HELP_TOURNAMENT = [
    {'name': k, 'detail': w, 'fields': f} for k, w, f in TOURNAMENT_REPEATS]
REPEAT_HELP_EVENT = [
    {'name': k, 'detail': w, 'fields': f} for k, w, f in EVENT_REPEATS]

# Something to start from. Named for the moment they are used rather than for
# their shape, because an organiser is choosing a job and not a rectangle.
TEMPLATES_FOR_TOURNAMENT = [
    {'key': 'scorebar', 'name': 'Score bar',
     'detail': 'Two names and the score, along the top. The one that is on '
               'screen for most of a broadcast.'},
    {'key': 'standings', 'name': 'Standings',
     'detail': 'The table, for the break between matches.'},
    {'key': 'lower_third', 'name': 'Lower third',
     'detail': 'A name and a line under it, for introducing somebody.'},
    {'key': 'player_card', 'name': 'Player card',
     'detail': 'One competitor and their record.'},
    {'key': 'bracket', 'name': 'Bracket',
     'detail': 'Where everybody is in the draw.'},
    {'key': 'sponsors', 'name': 'Sponsor wall',
     'detail': 'The people who paid for the banners, along the bottom.'},
    {'key': 'ticker', 'name': 'Ticker',
     'detail': 'A line along the bottom for results and announcements.'},
    {'key': 'intro', 'name': 'Starting soon',
     'detail': 'What is on screen before anybody speaks.'},
    {'key': 'outro', 'name': 'Thanks for watching',
     'detail': 'The card at the end, with the sponsors.'},
]

TEMPLATES_FOR_EVENT = [
    {'key': 'programme', 'name': 'Programme',
     'detail': 'The whole running order, for the wall or a break.'},
    {'key': 'now_next', 'name': 'Now and next',
     'detail': 'What is happening in this room, and what follows it.'},
    {'key': 'lower_third', 'name': 'Lower third',
     'detail': 'A name and a line under it, for whoever is speaking.'},
    {'key': 'sponsors', 'name': 'Sponsor wall',
     'detail': 'The people who paid for the banners, in rotation.'},
    {'key': 'ticker', 'name': 'Ticker',
     'detail': 'Announcements along the bottom.'},
    {'key': 'intro', 'name': 'Doors open',
     'detail': 'The holding card before the room fills.'},
]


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
        markup = overlay_templates.render(kind, template_key)
        if markup is None:
            return _error('There is no template by that name.',
                          'UNKNOWN_TEMPLATE')
        upload = ContentFile(markup.encode('utf-8'),
                             name='%s-%s.html' % (kind, template_key))
        default_name = template_key.replace('_', ' ').capitalize()
    else:
        upload = request.FILES.get('file')
        default_name = None
    if upload is None:
        return _error('Choose an HTML file.', 'VALIDATION_ERROR')
    if not str(upload.name).lower().endswith(('.html', '.htm')):
        return _error('An overlay is an HTML file.', 'NOT_HTML')
    if upload.size > MAX_BYTES:
        return _error('That file is larger than %dMB.'
                      % (MAX_BYTES // 1024 // 1024), 'TOO_LARGE',
                      extra={'max_mb': MAX_BYTES // 1024 // 1024})
    refused = uploads.files_refusal(request, 'file', kinds=('html',), max_bytes=MAX_BYTES)
    if refused:
        return refused

    markup = upload.read().decode('utf-8', 'replace')
    upload.seek(0)

    binding, fields, _ = overlay_binding.inspect(markup)
    known = BINDINGS_FOR_EVENT if event is not None else BINDINGS_FOR_TOURNAMENT
    # Told at upload rather than discovered on air, which is the only moment it
    # is cheap to fix. One review covers everything a file can get wrong that
    # nothing errors on (see overlay_audit); the same rows are sent again with
    # every listing, per file, so they stay on the card they belong to.
    from . import overlay_audit
    warnings = [n['text'] for n in overlay_audit.review(markup, known)
                if n['level'] == overlay_audit.WARNING]

    overlay = TournamentOverlay.objects.create(
        tournament=tournament, event=event,
        name=str(request.data.get('name') or default_name or upload.name)[:120],
        file=upload, binding=binding, bound_fields=fields,
        created_by=user or _viewer(request))

    return Response({'status': 'success', 'data': {
        'overlay': serialize(overlay, request),
        'warnings': warnings,
    }, 'message': 'Overlay uploaded.'}, status=status.HTTP_201_CREATED)


def new_overlay_token():
    import secrets
    return secrets.token_urlsafe(24)[:48]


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
        return _ok({'overlays': [serialize(o, request) for o in rows],
                    'count': rows.count(),
                    'fields': BINDINGS_FOR_EVENT,
                    'field_help': FIELD_HELP_EVENT,
                    'repeat_help': REPEAT_HELP_EVENT,
                    'prompt': prompt_with_studio(
                        DESIGNER_PROMPT_EVENT, event, 'event'),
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


@api_view(['POST'])
def event_overlay_rotate(request, event_id, overlay_id):
    """A new address for the same file.

    The URL is the credential: OBS opens a browser source with no session and
    no header, so if the address leaks the only remedy is a new one.
    """
    event = _event(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not _may_manage_event(_viewer(request), event):
        return _error('Only the organiser can rotate an overlay.',
                      'NOT_ORGANIZER', status.HTTP_403_FORBIDDEN)

    overlay = TournamentOverlay.objects.filter(event=event, pk=overlay_id).first()
    if overlay is None:
        return _error('Overlay not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    overlay.token = new_overlay_token()
    overlay.save(update_fields=['token'])
    return _ok({'overlay': serialize(overlay, request)}, 'New address issued.')
