"""The production studio: elements V-ENT ships, bound to the bracket or the programme.

CEO, 1 September 2026: "the site's tournament bracket systems will handle the
calculations and seeding and feed it into the production studio based off what
is being requested for each element, and each element can be copied and pasted
into your streaming software as browser sources and it updates in realtime...
it'll be like a production studio for any organizer who can pay for it."

And on 2 September, after the audit found the studio was tournament-only:
"i want the production studio built with a very strong background."

## How it is put together

Three surfaces, and keeping them apart is most of the design:

| Surface | Who opens it | Auth |
|---|---|---|
| Operator console | the organiser, signed in | Bearer token |
| Element page | OBS, vMix, anything with a browser source | studio key in the URL |
| Element feed | the element page, a few times a second | studio key in the URL |

The studio key belongs to the tournament or event and never changes on its own
(`StudioKey`), so a link pasted into OBS once works for every broadcast. A
broadcast's own token, which older links carry, is still answered.

**The element page holds no state.** It asks the feed what it should be showing.
That is what makes a broadcast survivable: OBS can be restarted mid-show, the
machine can be swapped, a second operator can open the same URL on another
laptop, and every graphic comes back exactly as it was.

**The feed is one request.** An overlay running six hours on a venue hotspot
should ask one question, not one per element, and should be able to answer "has
anything changed" without diffing a payload. Hence `version`.

**One studio for both things V-ENT runs.** A broadcast is of a tournament or of
an event; the console, the routes, the feed and the tokens are the same code,
and only the kinds of graphic and the data behind them differ. Which kinds a
broadcast may use is `BroadcastElement.kinds_for()`, and who may run it is
`production_access.may_run_production()`, shared with the overlays.

## Why this exists next to TournamentOverlay

`TournamentOverlay` serves a designer's uploaded HTML. This serves elements the
platform ships. Both stay: an organiser with a designer uses the first, an
organiser who wants a scoreboard in ten minutes uses this. They share the same
idea about tokens, for the same reason.
"""
import hashlib
import json

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import design_binding
from . import graphic_looks
from . import overlay_looks
from . import presentation
from vent_auth import premium
from . import overlay_names
from . import overlay_style
from . import production_kit
from . import text_layers
from .models import (
    BracketMatch, BroadcastElement, BroadcastSession, BroadcastSlot, StudioKey,
    TournamentOverlay)
from .production_access import (
    REFUSAL_CODE, find_owner, kind_of, may_run_production, viewer as _viewer)
from .views_assets import library_for, resolve_asset, serialize as serialize_asset
from .views_overlays import _Moved, _conflict, _error, overlay_path
from vent_auth import inputs

#: The largest one graphic's fields may be, as JSON.
MOST_PAYLOAD = 20000

# Kept under its old name: the tests and the handovers call it this, and it
# is the one line the plan check will sit on when plans exist.
may_use_studio = may_run_production


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message},
                    status=status.HTTP_200_OK)


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, field=None):
    body = {'status': 'error', 'data': {}, 'message': message, 'code': code}
    if field:
        body['field'] = field
    return Response(body, status=http)


def _refuse(kind):
    noun = 'event' if kind == 'event' else 'tournament'
    return _err('Only the organiser can run a broadcast for this %s.' % noun,
                REFUSAL_CODE[kind], status.HTTP_403_FORBIDDEN)


def _kinds(session):
    return [k for k, _ in BroadcastElement.kinds_for(session.kind)]


def _kind_list(owner_kind):
    """What the console draws its tiles from: each graphic, and whether a link
    to it can be pinned to one match or station (only a tournament has them)."""
    return [{'kind': k, 'label': label,
             'follows_match': owner_kind == 'tournament' and k in BroadcastElement.MATCH_KINDS}
            for k, label in BroadcastElement.kinds_for(owner_kind)]


def _element_state(session):
    # The layers come with the elements in one query. An element page is a
    # browser source with one request, and a second round trip per graphic is a
    # second chance to fail with a caption half on screen.
    rows = {e.kind: e for e in session.elements.prefetch_related('text_layers')}
    out = {}
    for kind in _kinds(session):
        row = rows.get(kind)
        payload = (row.payload if row else {}) or {}
        out[kind] = {
            'kind': kind,
            'active': bool(row and row.is_active),
            'payload': dict(payload, design=graphic_looks.shown(payload['design']))
            if 'design' in payload else payload,
            # What a save of its design is made from.
            'design_version': graphic_looks.version(payload.get('design')),
            # How this graphic arrives and leaves, already merged with the
            # broadcast's house style, so the page never has to know which
            # level a value came from. See presentation.py.
            'presentation': presentation.resolve(session.defaults,
                                                 payload.get('options')),
            # The words an operator put on top of this graphic. Active only,
            # and in paint order, so the page draws the list it is given rather
            # than deciding anything. Filtered in Python off the prefetch,
            # because a filtered query per element is a query per element.
            'layers': text_layers.serialize_many(
                text_layers.active_of(list(row.text_layers.all()))
            ) if row else [],
            'updated_at': row.updated_at.isoformat() if row else None,
        }
    return out


def _slot_state(session):
    """The four layers, always all four, whether or not a row exists yet.

    Always all four because the console draws four controls and OBS holds four
    browser sources: a role with no row is an EMPTY layer, not a missing one,
    and making the reader distinguish those two would put a hole in the panel
    on the first broadcast of every session.
    """
    rows = {row.role: row for row in session.slots.select_related('overlay')}
    out = {}
    for role, label in BroadcastSlot.ROLES:
        row = rows.get(role)
        out[role] = {
            'role': role,
            'label': label,
            'holds': row.holds if row else '',
            'item_kind': row.item_kind if row else '',
            'overlay_id': row.overlay_id if row else None,
            'overlay_name': (overlay_names.shown(row.overlay.name) if row and row.overlay_id else ''),
            # The token the slot page loads the uploaded file by. The page
            # builds `<API>/overlay/<token>/` from it, the same address the
            # organiser would paste into OBS directly, so a file in a slot and
            # a file on its own URL are byte for byte the same thing.
            'overlay_token': (row.overlay.token if row and row.overlay_id else ''),
            'active': bool(row.active) if row else False,
        }
    return out


def _kit_values(owner):
    """Every colour and font the kit holds, added ones included, for a
    graphic that names one (`kit:<key>`)."""
    return {k: v for k, v in production_kit.values(production_kit.of(owner)).items() if v}


def _version(session, elements):
    """Something an element can compare without reading the whole payload.

    Counts and timestamps rather than a hash of everything, because the point is
    to be cheap on a bad connection.
    """
    stamp = max(
        [e['updated_at'] or '' for e in elements.values()] or [''])
    # The look is in here on purpose. An element page skips its redraw when the
    # version has not moved, so a broadcast switched from the house look to the
    # Rivalry pack would keep drawing the old one until something else changed.
    #
    # The text layers are in here for exactly the same reason, and they need
    # their own stamp rather than riding on `updated_at`: `updated_at` belongs
    # to the ELEMENT, and adding, editing, reordering or removing a layer does
    # not touch it. A layer edited under a stale version is a change nobody on
    # air ever sees, which has already happened twice here.
    # The slots are in here for the same reason the look and the text layers
    # are: a slot page skips its redraw when the version has not moved, so an
    # operator cueing a different graphic into `full` would change nothing on
    # air until something else happened to move the stamp.
    slots = session.slots.all()
    slot_stamp = '.'.join(
        '%s:%s:%s:%s' % (row.role, row.item_kind or row.overlay_id or '',
                         int(row.active),
                         row.updated_at.isoformat() if row.updated_at else '')
        for row in sorted(slots, key=lambda r: r.role))

    # The overlay style too (inbox 393): every designed overlay reads it, and a
    # style changed under a stale version would change nothing on air.
    # The portrait switch too (B14): a vertical page waits on it.
    return '%s-%s-%s-%s-%s-%s-%s-%s' % (
        session.id,
        session.theme,
        int(bool(session.portrait)),
        overlay_style.stamp(dict(production_kit.style_of(session.owner),
                                 **_kit_values(session.owner))),
        sum(1 for e in elements.values() if e['active']),
        stamp,
        text_layers.stamp(elements),
        slot_stamp)


def _on_air_rows(request, owner, session):
    """Everything on air, back to front, as `(entry, name, where)` (PP).

    THE one answer to "what is on air": the Program page draws the entries in
    this order and sorts nothing, and the console reads the names.

    1. the four layers that are up, as their own pages draw them;
    2. every V-ENT graphic on air that no layer is already showing, ranked by
       what it is (`BroadcastElement.PROGRAM_GROUPS`), newest on top;
    3. the uploaded files put on Program, newest on top.

    `session` is the live broadcast, or None: uploads need none. Three queries
    at most, however many files there are.
    """
    layers, graphics, files = [], [], []
    taken_kinds, taken_files = set(), set()

    def upload(overlay, where='', role=None):
        entry = {'type': 'overlay', 'id': overlay.id,
                 'url': request.build_absolute_uri(overlay_path(overlay))}
        if role:
            entry['slot'] = role
        return entry, overlay_names.shown(overlay.name), where

    def showing(overlay):
        # Hidden from its panel, it draws nothing wherever it is.
        return not design_binding.animation_of(overlay).get('hidden')

    if session is not None and session.is_live:
        labels = dict(BroadcastElement.kinds_for(session.kind))
        on = {e.kind: e for e in session.elements.all()
              if e.is_active and e.kind in labels}
        slots = {s.role: s for s in session.slots.select_related(
            'overlay__tournament', 'overlay__event')}
        for role, where in BroadcastSlot.ROLES:
            slot = slots.get(role)
            if slot is None or not slot.active:
                continue
            if slot.holds == 'overlay':
                if showing(slot.overlay):
                    layers.append(upload(slot.overlay, where, role))
                    taken_files.add(slot.overlay_id)
            elif slot.item_kind in on:
                layers.append(({'type': 'element', 'kind': slot.item_kind, 'slot': role},
                               labels[slot.item_kind], where))
                taken_kinds.add(slot.item_kind)
        for element in sorted(on.values(), key=lambda e: (
                BroadcastElement.program_rank(e.kind), e.on_air_at or e.updated_at, e.id)):
            if element.kind not in taken_kinds:
                graphics.append(({'type': 'element', 'kind': element.kind},
                                 labels[element.kind], ''))

    for overlay in (owner.overlays.filter(on_program=True)
                    .select_related('tournament', 'event')
                    .order_by('on_program_at', 'id')):
        if overlay.id not in taken_files and showing(overlay):
            files.append(upload(overlay))
    return layers + graphics + files


def _program(rows):
    """The feed's `program` list."""
    return [entry for entry, _name, _where in rows]


def _program_stamp(program):
    return hashlib.sha1(json.dumps(program, sort_keys=True).encode('utf-8')).hexdigest()[:12]


def _on_air_now(rows):
    """The same list in what a person reads, for the console."""
    out = []
    for entry, name, where in rows:
        which = 'kind' if entry['type'] == 'element' else 'id'
        out.append({'type': entry['type'], which: entry[which], 'name': name, 'where': where})
    return out


def _owner_summary(session):
    owner = session.owner
    if session.kind == 'event':
        return {'name': owner.name, 'slug': owner.slug}
    return {'title': owner.tournament_title, 'slug': owner.slug}


def _links(owner, kinds, token):
    """The browser source addresses, carrying whichever credential they are given.

    The one builder for a broadcast's own links and for the permanent ones, so
    the two can never differ in anything but the credential.

    The element pages are FRONTEND routes and the feed is an API route, so
    they do not share a host and cannot share a base.

    `request.build_absolute_uri` builds against the host that made the
    request, which is always the API, because it is the frontend calling it.
    So every URL an organiser copied once read

        https://api.v-ent.co/studio/<token>/scorebar/

    which 404s. There is no such Django route; `/studio/<token>/feed/` is the
    only thing under that prefix on the API. Pasted into OBS it gives a blank
    browser source. Nothing reported it: the endpoint answered 200 with a
    perfectly well-formed URL to a page that does not exist.

    The address carries the name of the thing being broadcast and the name of
    the graphic, because an operator pastes eight of these into OBS and then
    reads them back in a list of browser sources. `/studio/<token>/scorebar`
    told them nothing about which broadcast it belonged to. The token stays in
    it: it is still the credential, and the slug is a label. CEO, 3 September
    2026.
    """
    named_base = _named_base(owner)
    return {
        'urls': {kind: '%s/%s/%s' % (named_base, kind, token) for kind in kinds},
        'slot_urls': {role: '%s/slot-%s/%s' % (named_base, role, token)
                      for role, _label in BroadcastSlot.ROLES},
        # The vertical output (B14): the same four layers at 1080 x 1920.
        'portrait_slot_urls': {role: '%s/slot-%s/%s?shape=portrait' % (named_base, role, token)
                               for role, _label in BroadcastSlot.ROLES},
    }


def _frontend():
    from django.conf import settings

    return str(getattr(settings, 'FRONTEND_URL', '') or '').rstrip('/')


def _named_base(owner):
    return '%s/studio/%s' % (_frontend(), getattr(owner, 'slug', None) or owner.pk)


def _permanent_links(owner, kinds, key=None):
    """The links that never change: the owner's studio key in every one.

    Plus `program_url`, the one address that stacks all four layers.
    `key` is for a caller that has already read it, so a list of broadcasts
    reads it once.
    """
    key = key or StudioKey.for_owner(owner).key
    made = _links(owner, kinds, key)
    out = {'permanent_%s' % name: urls for name, urls in made.items()}
    out['program_url'] = '%s/program/%s' % (_named_base(owner), key)
    return out


def _session_payload(session, request, key=None, idle=None):
    """`idle` is what is on air with no broadcast, for a caller listing many
    ended ones: the answer is the same for every one of them."""
    page_base = '%s/studio/%s' % (_frontend(), session.token)
    feed_base = request.build_absolute_uri('/studio/%s' % session.token)
    owner = session.owner
    elements = _element_state(session)
    kinds = _kinds(session)
    if idle is not None and not session.is_live:
        on_air_now = idle
    else:
        on_air_now = _on_air_now(_on_air_rows(request, owner, session))
    payload = {
        'id': session.id,
        'name': session.name,
        'status': session.status,
        'is_live': session.is_live,
        'kind': session.kind,
        # Published rather than left to be parsed out of a URL. Every reader
        # was pulling it from `urls.scorebar` by position, so moving the token
        # to the end of a named address broke all of them at once. It goes
        # only to somebody who may run production, and it is already inside
        # every URL in this payload.
        'token': session.token,
        'started_at': session.started_at.isoformat(),
        'ended_at': session.ended_at.isoformat() if session.ended_at else None,
        # The whole reason the feature exists: URLs somebody can paste. These
        # carry this broadcast's token; `permanent_*` below carry the owner's
        # studio key, and the console gives those out.
        **_links(owner, kinds, session.token),
        **_permanent_links(owner, kinds, key),
        # What the URLs were before this, so a source already pasted into a
        # machine at a venue keeps working for ever.
        'legacy_urls': {kind: '%s/%s' % (page_base, kind) for kind in kinds},
        'feed': '%s/feed/' % feed_base,
        'elements': elements,
        # What is on air right now, in the order Program stacks it (PP).
        'on_air_now': on_air_now,
        'clock': clock_state(session),
        # THE FOUR LAYERS, and the four addresses an operator pastes once.
        #
        # This is what makes the studio usable in a gallery. Before it, going
        # on air with twenty graphics meant twenty browser sources added and
        # removed by hand during a show, which nobody does. Now: four sources,
        # stacked once bottom to top, and everything after that is a press in
        # the console. Modelled on the RIVALRY control room the CEO sent.
        'slots': _slot_state(session),
        # The files THIS organiser uploaded, so the layer picker can offer
        # them beside V-ENT's own graphics. To an operator they are the same
        # decision - what goes in this layer - so they belong in one control.
        'overlays': [
            {'id': o.id, 'name': o.name, 'token': o.token}
            for o in (session.tournament.overlays.all() if session.tournament_id
                      else session.event.overlays.all())
        ],
        'legacy_slot_urls': {role: '%s/slot-%s' % (page_base, role)
                             for role, _label in BroadcastSlot.ROLES},
        # The vertical output (B14) switch.
        'portrait': session.portrait,
        # The house style, and what a console may offer for it.
        'defaults': presentation.resolve(session.defaults, None),
        'presentation_options': presentation.catalogue(),
        # Which look the graphics are drawn in, and the looks that exist. A
        # list rather than a hardcoded pair in the console, so a look added
        # here appears there without a second change.
        'theme': session.theme,
        # What is on air (B7): the station it follows or the match it holds.
        'on_air_setting': {
            'station': session.on_air_station.slug if session.on_air_station_id else None,
            'match_id': session.on_air_match_id,
        },
        # The overlay style every designed overlay follows (inbox 393): the
        # show's production kit, in the shape the console has always read.
        'style': production_kit.style_of(owner),
        'kit': _kit_values(owner),
        # Whether the downloads are this owner's (inbox 397). The pictures and
        # videos are made in the organiser's browser from what the browser
        # source already draws, so this decides what the console offers; it
        # cannot stop a screen recording, and nothing here pretends it can.
        'may_download_overlays': premium.has_premium(session.owner),
        'themes': [{'value': v, 'label': label}
                   for v, label in BroadcastSession.THEMES],
        'version': _version(session, elements),
    }
    # Named by what it is of, and `tournament` kept as the key the console
    # has always read.
    payload[session.kind] = _owner_summary(session)
    return payload


# ---------------------------------------------------------------------------
# The operator's side, once, for both kinds
# ---------------------------------------------------------------------------

def _sessions(request, owner, kind):
    if owner is None:
        return _err('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse(kind)

    if request.method == 'GET':
        key = StudioKey.for_owner(owner).key
        rows = list(owner.broadcast_sessions.all()[:20])
        idle = None
        if any(not s.is_live for s in rows):
            idle = _on_air_now(_on_air_rows(request, owner, None))
        return _ok({
            'sessions': [_session_payload(s, request, key, idle) for s in rows],
            'kinds': _kind_list(kind),
        }, 'Broadcast sessions')

    # Ending the previous one rather than refusing. An operator starting a new
    # broadcast has already decided the old one is over, and making them go and
    # end it first is a step that exists only to be annoying.
    owner.broadcast_sessions.filter(status='live').update(
        status='ended', ended_at=timezone.now())

    previous = owner.broadcast_sessions.order_by('-started_at', '-id').first()
    session = BroadcastSession.objects.create(
        tournament=owner if kind == 'tournament' else None,
        event=owner if kind == 'event' else None,
        name=inputs.read_text(request.data, 'name', max_length=inputs.LONGEST_TEXT)[:120],
        started_by=user,
        # A brand is set once, not every broadcast day (inbox 393): the style
        # is the owner's production kit, and each designed overlay's own
        # settings come across. Nothing comes across on air.
    )
    if previous is not None:
        for row in previous.elements.filter(kind__in=BroadcastElement.DESIGNED_KINDS):
            design = (row.payload or {}).get('design')
            if design:
                BroadcastElement.objects.create(session=session, kind=row.kind,
                                                payload={'design': design})
    return _ok({'session': _session_payload(session, request)},
               'Broadcast started.')


def _session_detail(request, owner, kind, session_id):
    if owner is None:
        return _err('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse(kind)

    session = owner.broadcast_sessions.filter(pk=session_id).first()
    if session is None:
        return _err('No such broadcast.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    if request.method == 'POST' and 'defaults' in request.data:
        # The house style for the whole broadcast. Set once, and any single
        # graphic may still differ.
        try:
            session.defaults = presentation.clean(request.data.get('defaults'))
        except presentation.PresentationError as err:
            return _err(str(err), 'INVALID_PRESENTATION', field=err.field)
        session.save(update_fields=['defaults'])

    if request.method == 'POST' and 'style' in request.data:
        # The overlay style (inbox 393). Refused whole when any part is not a
        # colour, a face or a picture, so a half-saved style never goes on air.
        try:
            style = overlay_style.clean(request.data.get('style'))
        except overlay_style.StyleError as err:
            return _err('That overlay style could not be read.', 'INVALID_STYLE', field=err.field)
        production_kit.write_style(owner, style)

    if request.method == 'POST' and 'portrait' in request.data:
        # The vertical output, on or off for the whole broadcast (B14).
        session.portrait = inputs.read_bool(request.data, 'portrait')
        session.save(update_fields=['portrait'])

    if request.method == 'POST' and 'theme' in request.data:
        # Which look this broadcast is drawn in. Refused rather than ignored
        # when it is not one that exists: an operator who set a look and saw
        # nothing change would set it again rather than read a name back.
        wanted = inputs.read_text(request.data, 'theme', max_length=40)
        if wanted not in dict(BroadcastSession.THEMES):
            return _err('There is no broadcast look called %s.' % wanted,
                        'INVALID_THEME', field='theme')
        session.theme = wanted
        session.save(update_fields=['theme'])

    if request.method == 'POST' and inputs.read_bool(request.data, 'end'):
        # Ending clears every element, because the alternative is a graphic
        # left on screen after the show with nobody watching the console.
        session.elements.update(is_active=False)
        session.status = 'ended'
        session.ended_at = timezone.now()
        session.save(update_fields=['status', 'ended_at'])

    return _ok({'session': _session_payload(session, request)}, 'Broadcast')


def _element(request, owner, kind, session_id, element_kind):
    if owner is None:
        return _err('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse(kind)

    session = owner.broadcast_sessions.filter(pk=session_id).first()
    if session is None:
        return _err('No such broadcast.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if element_kind not in _kinds(session):
        # A bracket on an event, a programme on a tournament: named so the
        # console can say which, rather than a generic 404.
        return _err('There is no %s graphic for %s.' % (
            element_kind.replace('_', ' '), 'an event' if kind == 'event' else 'a tournament'),
            'UNKNOWN_ELEMENT', status.HTTP_404_NOT_FOUND, field='kind')
    if not session.is_live:
        return _err('This broadcast has ended. Start a new one.',
                    'BROADCAST_ENDED', status.HTTP_409_CONFLICT)

    BroadcastElement.objects.get_or_create(
        session=session, kind=element_kind, defaults={'payload': {}})
    # Locked as a looks save is: of two saves from one version, one wins.
    with transaction.atomic():
        production_kit.lock(owner)
        row = BroadcastElement.objects.select_for_update().get(session=session,
                                                               kind=element_kind)
        refused = _change_element(request, row)
        if refused:
            return refused
    return _ok({'session': _session_payload(session, request)},
               'Element updated.')


def _change_element(request, row):
    """What a POST changes on one graphic, or the refusal."""
    owner = row.session.owner

    # The payload is merged rather than replaced, so an operator can nudge one
    # field mid-show without resending everything and without a race against
    # their own last request.
    payload = request.data.get('payload')
    if isinstance(payload, dict):
        merged = dict(row.payload or {})
        merged.update(payload)
        designed = row.kind in BroadcastElement.DESIGNED_KINDS
        if designed and 'design' in payload and not isinstance(payload['design'], dict):
            return _error('Send the design as its settings.', 'BAD_DESIGN')
        if designed and isinstance(payload.get('design'), dict):
            refused = _design(request, owner, row, payload['design'], merged)
            if refused:
                return refused
        if 'options' in payload:
            # Validated here rather than at read time, so a typo is refused at
            # the press that made it and not discovered on air.
            try:
                merged['options'] = presentation.clean(payload.get('options'))
            except presentation.PresentationError as err:
                return _err(str(err), 'INVALID_PRESENTATION', field=err.field)
        # Every field a graphic carries is text, a colour, a number or a
        # picture reference; the whole of one is a few kilobytes. Merged in
        # unbounded, one press could store megabytes that every overlay poll
        # then sends back out.
        # The looks of a designed graphic have their own limits (overlay_looks),
        # judged above; on any other graphic nobody judged them, so they count.
        design = merged.get('design')
        own = dict(merged, design={k: v for k, v in design.items() if k != 'looks'}) \
            if designed and isinstance(design, dict) else merged
        inputs.bounded_json(own, 'payload', max_chars=MOST_PAYLOAD)
        row.payload = merged

    if 'active' in request.data:
        row.is_active = inputs.read_bool(request.data, 'active')

    row.save()
    return None


def _design(request, owner, row, sent, merged):
    """A design saved: its looks judged as an uploaded overlay's are, and a
    save made from an older one refused. Writes into `merged`."""
    stored = (row.payload or {}).get('design')
    if not isinstance(stored, dict):
        stored = {}
    if graphic_looks.has_looks(stored) or sent.get('looks'):
        made_from = request.data.get('version')
        if not made_from:
            return _error('Send the version you are changing.', 'VERSION_REQUIRED')
        if made_from != graphic_looks.version(stored):
            return _conflict(_Moved({'version': graphic_looks.version(stored),
                                    'design': graphic_looks.shown(stored)}))
    try:
        merged['design'] = graphic_looks.clean(sent, owner, stored)
    except overlay_looks.LooksError as err:
        return _error(err.message, err.code, extra=err.data)
    return None


def _slot(request, owner, kind, session_id, role):
    """Putting a graphic, or an uploaded file, into one of the four layers.

    CEO, 7 September 2026, on the online control room: "BUILD IT PROPERLY."

    An operator pastes four browser sources into OBS once - bg, full, lower,
    bug - and from then on this is the only thing they touch. What occupies a
    slot and whether that slot is on air are separate presses, because that is
    how a gallery actually works: load the next graphic while the layer is
    dark, take it up on the cue.
    """
    if owner is None:
        return _err('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse(kind)

    session = owner.broadcast_sessions.filter(pk=session_id).first()
    if session is None:
        return _err('No such broadcast.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    roles = [r for r, _label in BroadcastSlot.ROLES]
    if role not in roles:
        return _err('There is no %s layer.' % role, 'UNKNOWN_SLOT',
                    status.HTTP_404_NOT_FOUND, field='role')
    if not session.is_live:
        return _err('This broadcast has ended. Start a new one.',
                    'BROADCAST_ENDED', status.HTTP_409_CONFLICT)

    row, _made = BroadcastSlot.objects.get_or_create(session=session, role=role)

    # What goes in it. Exactly one of the two, and sending either clears the
    # other, because a slot showing two things is not a thing anybody wants and
    # letting it happen is how a stale graphic ends up under a new one.
    if 'item_kind' in request.data:
        wanted = inputs.read_text(request.data, 'item_kind', max_length=40)
        if wanted and wanted not in _kinds(session):
            return _err('There is no %s graphic for %s.' % (
                wanted.replace('_', ' '),
                'an event' if kind == 'event' else 'a tournament'),
                'UNKNOWN_ELEMENT', status.HTTP_404_NOT_FOUND, field='item_kind')
        row.item_kind = wanted
        if wanted:
            row.overlay = None

    if 'overlay_id' in request.data:
        raw = inputs.read_int(request.data, 'overlay_id', minimum=0)
        if not raw:
            row.overlay = None
        else:
            # Only an overlay belonging to THIS broadcast's own tournament or
            # event. Without this check a token for one broadcast could put
            # somebody else's uploaded file on air.
            overlay = TournamentOverlay.objects.filter(
                pk=raw, tournament=session.tournament_id and session.tournament,
            ).first() if session.tournament_id else TournamentOverlay.objects.filter(
                pk=raw, event=session.event).first()
            if overlay is None:
                return _err('That overlay does not belong to this broadcast.',
                            'UNKNOWN_OVERLAY', status.HTTP_404_NOT_FOUND,
                            field='overlay_id')
            row.overlay = overlay
            row.item_kind = ''

    if 'active' in request.data:
        row.active = inputs.read_bool(request.data, 'active')

    row.save()
    return _ok({'session': _session_payload(session, request)}, 'Slot updated.')


# The routes. Tournament-scoped and event-scoped, the same three each.

@api_view(['GET', 'POST'])
def sessions(request, tournament_id):
    """GET/POST /tournament/<ref>/studio/sessions/"""
    return _sessions(request, find_owner('tournament', tournament_id), 'tournament')


@api_view(['GET', 'POST'])
def session_detail(request, tournament_id, session_id):
    """GET the operator state. POST `{"end": true}` to finish the broadcast."""
    return _session_detail(request, find_owner('tournament', tournament_id),
                           'tournament', session_id)


def _links_payload(request, owner, kind):
    rows = BroadcastElement.kinds_for(kind)
    out = _permanent_links(owner, [k for k, _label in rows])
    out['kinds'] = _kind_list(kind)
    out['slots'] = [{'role': role, 'label': label}
                    for role, label in BroadcastSlot.ROLES]
    live = owner.broadcast_sessions.filter(status='live').order_by('-id').first()
    out['on_air_now'] = _on_air_now(_on_air_rows(request, owner, live))
    return out


def _studio_links(request, owner, kind, rotate=False):
    if owner is None:
        return _err('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may_run_production(_viewer(request), owner):
        return _refuse(kind)
    if rotate:
        StudioKey.for_owner(owner).rotate()
        return _ok(_links_payload(request, owner, kind), 'New links made.')
    return _ok(_links_payload(request, owner, kind), 'Studio links')


@api_view(['GET'])
def links(request, tournament_id):
    """GET /tournament/<ref>/studio/links/ - the permanent addresses.

    Needs no broadcast, so OBS can be set up before the first one.
    """
    return _studio_links(request, find_owner('tournament', tournament_id), 'tournament')


@api_view(['POST'])
def rotate_links(request, tournament_id):
    """POST /tournament/<ref>/studio/links/rotate/ - new links; the old ones stop."""
    return _studio_links(request, find_owner('tournament', tournament_id),
                         'tournament', rotate=True)


@api_view(['GET'])
def event_links(request, event_id):
    """GET /event/<ref>/studio/links/"""
    return _studio_links(request, find_owner('event', event_id), 'event')


@api_view(['POST'])
def event_rotate_links(request, event_id):
    """POST /event/<ref>/studio/links/rotate/"""
    return _studio_links(request, find_owner('event', event_id), 'event', rotate=True)


def clock_state(session):
    """The clock as every browser source reads it: what it says now on the
    server, whether it runs, and which way. A page adds the seconds since it
    fetched, so it ticks between polls without drifting apart."""
    c = dict(session.clock or {})
    elapsed = float(c.get('elapsed_s') or 0)
    if c.get('running') and c.get('started_at'):
        from django.utils.dateparse import parse_datetime
        started = parse_datetime(c['started_at'])
        if started is not None:
            elapsed += max(0.0, (timezone.now() - started).total_seconds())
    mode = c.get('mode') or 'up'
    duration = int(c.get('duration_s') or 0)
    shown = max(0.0, duration - elapsed) if mode == 'down' else elapsed
    return {
        'label': c.get('label') or '',
        'mode': mode,
        'duration_s': duration,
        'running': bool(c.get('running')),
        'seconds': int(shown),
        'server_now': timezone.now().isoformat(),
    }


@api_view(['POST'])
def clock(request, tournament_id, session_id):
    """POST /tournament/<ref>/studio/sessions/<id>/clock/ (B8)

    Body: {"action": "start" | "stop" | "reset", "label": text, "mode": "up" |
    "down", "duration_s": n}. Start and stop keep what had run; reset clears it.
    """
    owner = find_owner('tournament', tournament_id)
    if owner is None:
        return _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse('tournament')
    session = owner.broadcast_sessions.filter(pk=session_id).first()
    if session is None:
        return _err('No such broadcast.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    c = dict(session.clock or {})
    if 'label' in request.data:
        c['label'] = inputs.read_text(request.data, 'label', max_length=60)
    if 'mode' in request.data:
        mode = inputs.read_text(request.data, 'mode', max_length=8)
        if mode not in ('up', 'down'):
            return _err('The clock counts up or down.', 'VALIDATION_ERROR')
        c['mode'] = mode
    if 'duration_s' in request.data:
        c['duration_s'] = inputs.read_int(request.data, 'duration_s', minimum=0, maximum=24 * 3600)
    action = inputs.read_text(request.data, 'action', max_length=8)
    now = timezone.now()
    if action == 'start' and not c.get('running'):
        c['running'], c['started_at'] = True, now.isoformat()
    elif action == 'stop' and c.get('running'):
        c['elapsed_s'] = clock_state(session)['seconds'] if (c.get('mode') or 'up') == 'up' else (
            int(c.get('duration_s') or 0) - clock_state(session)['seconds'])
        c['running'], c['started_at'] = False, None
    elif action == 'reset':
        c['running'], c['started_at'], c['elapsed_s'] = False, None, 0
    elif action not in ('', 'start', 'stop'):
        return _err('Start, stop or reset.', 'VALIDATION_ERROR')
    session.clock = c
    session.save(update_fields=['clock'])
    return _ok({'clock': clock_state(session)}, 'Clock set.')


@api_view(['POST'])
def mvp(request, tournament_id):
    """POST /tournament/<ref>/mvp/ (B8): {"registration_id": n, "note": text} or {"clear": true}."""
    from .models import TournamentRegistration
    owner = find_owner('tournament', tournament_id)
    if owner is None:
        return _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse('tournament')
    if inputs.read_bool(request.data, 'clear'):
        owner.mvp_registration, owner.mvp_note = None, ''
    else:
        rid = inputs.read_int(request.data, 'registration_id', required=True, minimum=1)
        reg = TournamentRegistration.objects.filter(pk=rid, tournament=owner).first()
        if reg is None:
            return _err('That player is not in this tournament.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        owner.mvp_registration = reg
        owner.mvp_note = inputs.read_text(request.data, 'note', max_length=140)
    owner.save(update_fields=['mvp_registration', 'mvp_note'])
    from . import knockout_feed
    return _ok({'mvp': knockout_feed.mvp(owner, request)}, 'MVP saved.')


#: Where a match stands for somebody choosing one: decided here once, so no
#: screen keeps its own list of statuses. A status not named (a bye, a
#: cancelled match) is nothing anybody can put on air and is not offered.
_PHASES = {
    'scheduled': 'to_come',
    'in_progress': 'playing', 'pending_opponent_confirm': 'playing', 'disputed': 'playing',
    'completed': 'played', 'walkover_p1': 'played', 'walkover_p2': 'played',
}
_SIDE_ORDER = {'winners': 0, 'losers': 1, 'grand_final': 2, 'placement': 3}


@api_view(['GET'])
def matches(request, tournament_id):
    """GET /tournament/<ref>/studio/matches/ (inbox 715)

    Every match of every drawn stage, by stage and round (a group stage by
    group, then round), the stations, and what the live broadcast has on air.
    Each match is the same shape the overlay feeds call `match`, with `phase`.
    """
    from . import on_air as on_air_rules
    from .knockout_feed import Labels
    from .models import TournamentStation
    from .stations import station_row

    owner = find_owner('tournament', tournament_id)
    if owner is None:
        return _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may_run_production(_viewer(request), owner):
        return _refuse('tournament')

    labels = Labels(owner.pk)
    rows = list(on_air_rules._rows(owner).filter(status__in=_PHASES))
    rows.sort(key=lambda m: (
        (m.stage.order, m.stage_id) if m.stage_id else (-1, 0),
        m.group_number or 0, _SIDE_ORDER.get(m.bracket_side, 9),
        m.round_number, m.match_number))
    # Both sides' pictures in one read, never one per match.
    on_air_rules._preload_pictures(
        request, *[side for m in rows for side in (m.participant_1, m.participant_2)])

    stages, stage_by_id, round_by_key = [], {}, {}
    for m in rows:
        # No group records: the chooser does not show them.
        shape = on_air_rules.match_shape(m, request, labels, {})
        shape['phase'] = _PHASES[m.status]
        stage = stage_by_id.get(m.stage_id)
        if stage is None:
            stage = stage_by_id[m.stage_id] = {
                'stage_id': m.stage_id,
                'label': m.stage.label if m.stage_id else '',
                'format': m.stage.format if m.stage_id else owner.bracket_type,
                'rounds': [],
            }
            stages.append(stage)
        key = (m.stage_id, m.group_number, m.bracket_side, m.round_number, shape['round_label'])
        rnd = round_by_key.get(key)
        if rnd is None:
            rnd = round_by_key[key] = {'label': shape['round_label'],
                                       'group_name': shape['group_name'], 'matches': []}
            stage['rounds'].append(rnd)
        rnd['matches'].append(shape)

    stations = [station_row(s) for s in TournamentStation.objects.filter(tournament=owner)
                .select_related('house_station__branch__organization')
                .order_by('position', 'id').prefetch_related('moderators')]

    live = (owner.broadcast_sessions.filter(status='live')
            .select_related('on_air_station', 'on_air_match').order_by('-id').first())
    showing = on_air_rules.block(live, request, {}, labels) if live else None
    on_air_now = {
        'session_id': live.id if live else None,
        'setting': {
            'station': live.on_air_station.slug if live and live.on_air_station_id else None,
            'match_id': live.on_air_match_id if live else None,
        },
        'station': showing['station'] if showing else '',
        'match': showing['match'] if showing else None,
        'next': showing['next'] if showing else None,
    }
    return _ok({'stages': stages, 'stations': stations, 'on_air': on_air_now}, 'Matches')


@api_view(['POST'])
def on_air(request, tournament_id, session_id):
    """POST /tournament/<ref>/studio/sessions/<id>/on-air/ (build list B7)

    Body: {"station": "<slug>"} to follow a station, {"match_id": n} to hold one
    match, or {"clear": true}. One of the three; the last one sent wins.
    """
    from . import stations as station_lookup
    owner = find_owner('tournament', tournament_id)
    if owner is None:
        return _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if not may_run_production(user, owner):
        return _refuse('tournament')
    session = owner.broadcast_sessions.filter(pk=session_id).first()
    if session is None:
        return _err('No such broadcast.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    if inputs.read_bool(request.data, 'clear'):
        session.on_air_station, session.on_air_match = None, None
    elif 'station' in request.data:
        found, _moved = station_lookup.resolve(owner, inputs.read_text(request.data, 'station', max_length=60))
        if found is None:
            return _err('That is not one of this tournament\'s stations.', 'UNKNOWN_STATION')
        session.on_air_station, session.on_air_match = found, None
    elif 'match_id' in request.data:
        match_id = inputs.read_int(request.data, 'match_id', minimum=1)
        match = BracketMatch.objects.filter(pk=match_id, tournament=owner).first()
        if match is None:
            return _err('That match is not in this tournament.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
        session.on_air_station, session.on_air_match = None, match
    else:
        return _err('Say what is on air: a station, a match, or clear.', 'VALIDATION_ERROR')
    session.save(update_fields=['on_air_station', 'on_air_match'])
    from . import on_air as on_air_rules
    return _ok({'on_air': on_air_rules.block(session, request)}, 'On air.')


@api_view(['POST'])
def slot(request, tournament_id, session_id, role):
    """POST /tournament/<ref>/studio/sessions/<sid>/slot/<role>/"""
    return _slot(request, find_owner('tournament', tournament_id),
                 'tournament', session_id, role)


@api_view(['POST'])
def event_slot(request, event_id, session_id, role):
    """POST /event/<ref>/studio/sessions/<sid>/slot/<role>/"""
    return _slot(request, find_owner('event', event_id),
                 'event', session_id, role)


@api_view(['POST'])
def element(request, tournament_id, session_id, kind):
    """POST /tournament/<ref>/studio/sessions/<sid>/element/<kind>/"""
    return _element(request, find_owner('tournament', tournament_id),
                    'tournament', session_id, kind)


@api_view(['GET', 'POST'])
def event_sessions(request, event_id):
    """GET/POST /event/<ref>/studio/sessions/"""
    return _sessions(request, find_owner('event', event_id), 'event')


@api_view(['GET', 'POST'])
def event_session_detail(request, event_id, session_id):
    return _session_detail(request, find_owner('event', event_id), 'event', session_id)


@api_view(['POST'])
def event_element(request, event_id, session_id, kind):
    return _element(request, find_owner('event', event_id), 'event', session_id, kind)


# ---------------------------------------------------------------------------
# What the browser source reads
# ---------------------------------------------------------------------------

def _retired(session):
    """A retired link answers, once, with nothing on it.

    The console promises that the URLs "stop working when you end it". This is
    deliberately not a 404: the runtime keeps its last good frame on anything
    that is not a success, precisely so a dropped connection does not blank a
    graphic mid-match. Refusing here would freeze whatever was on screen when
    the operator pressed End, at the exact moment they wanted it gone.
    Answering with `retired` clears the screen and tells the page to stop
    asking, which is what "stops working" has to mean for a browser source.
    """
    from .views_overlay_feed import BLANK_RIVALRY, BLANK_RUN_OF_SHOW

    return _ok({
        'session': {
            'id': session.id,
            'name': session.name,
            'is_live': False,
            'retired': True,
        },
        'kind': session.kind,
        'retired': True,
        'elements': {kind: {'kind': kind, 'active': False, 'payload': {},
                            'presentation': presentation.resolve(None, None),
                            # Present and empty for the same reason as the
                            # blocks below: a page reading a name that is not
                            # there throws on the way to drawing nothing.
                            'layers': [],
                            'asset': None, 'updated_at': None}
                     for kind in _kinds(session)},
        'assets': [],
        'tournament': {},
        'event': {},
        'teams': [],
        'live': [],
        'sponsors': [],
        'programme': [],
        # Present and empty rather than absent, exactly as above: a retired
        # link clears the screen, and an element reading a name that is not
        # there would throw on the way to drawing nothing.
        'rivalry': dict(BLANK_RIVALRY),
        'run_of_show': dict(BLANK_RUN_OF_SHOW),
        'match': None,
        'next': None,
        'match_source': '',
        'match_note': '',
        'program': [],
        'version': 'retired-%s' % session.id,
    }, 'This broadcast has ended.')


@api_view(['GET'])
@permission_classes([AllowAny])
def catalogue(request):
    """GET /studio/kinds/ - which graphics V-ENT draws, for the /production
    page. Public: it is the same list whoever asks, and it carries no records."""
    return _ok({'tournament': _kind_list('tournament'), 'event': _kind_list('event')},
               'Graphics')


@api_view(['GET'])
@permission_classes([AllowAny])
def feed(request, token):
    """GET /studio/<token>/feed/ - everything on screen, plus the live data.

    `<token>` is an owner's studio key (the links that never change) or one
    broadcast's own token (what links carried before; they still open).

    Public by token, because a browser source cannot sign in. Nothing here is
    secret: it is the same standings or programme the public page shows,
    pointed at a camera. The token exists so element URLs cannot be enumerated.

    One request for every element, deliberately. Six elements polling
    separately on a venue connection is six times the chance of one of them
    being the request that fails while it is on screen.
    """
    session = (BroadcastSession.objects
               .select_related('tournament__production_kit', 'event__production_kit')
               .filter(token=str(token)).first())
    if session is None:
        return _feed_by_key(request, str(token))
    if session.status != 'live':
        return _retired(session)
    return _live_feed(request, session)


def _feed_by_key(request, key):
    """What the newest live broadcast of this key's owner shows, else waiting."""
    row = (StudioKey.objects.select_related('tournament', 'event')
           .filter(key=key).first())
    if row is None:
        return _err('This broadcast link is not valid any more.', 'NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)
    session = row.owner.broadcast_sessions.filter(status='live').order_by('-id').first()
    if session is None:
        return _waiting(request, row)
    answer = _live_feed(request, session)
    answer.data['data']['via_key'] = True
    return answer


def _waiting(request, row):
    """Nothing is live. Answered as a success, never a 404: a browser source
    that 404s puts an error page on air, and this one has to draw nothing and
    ask again."""
    # Uploaded overlays need no broadcast, so Program draws them now.
    program = _program(_on_air_rows(request, row.owner, None))
    return _ok({
        'waiting': True,
        'via_key': True,
        'kind': row.kind,
        'session': None,
        'elements': {},
        'slots': {},
        'program': program,
        'version': 'waiting-%s-%s' % (row.pk, _program_stamp(program)),
    }, 'No broadcast is running.')


def _live_feed(request, session):
    elements = _element_state(session)
    raw = request._request if hasattr(request, '_request') else request

    # The media library, and the one asset a `media` graphic is pointed at,
    # already resolved. An element page must not have to look anything up: it
    # is a browser source with one request, and a second round trip to turn a
    # tag into a URL is a second chance to fail with a clip half on screen.
    owner, owner_kind = session.owner, session.kind
    program = _program(_on_air_rows(request, owner, session))
    assets = [serialize_asset(a, request) for a in library_for(owner, owner_kind)]
    by_id = {a['id']: a for a in assets}
    for kind in BroadcastElement.MEDIA_KINDS:
        state = elements.get(kind)
        if not state:
            continue
        payload = state['payload'] or {}
        chosen = None
        if payload.get('asset_id'):
            try:
                chosen = by_id.get(int(payload['asset_id']))
            except (TypeError, ValueError):
                chosen = None
        if chosen is None and payload.get('tag'):
            found = resolve_asset(owner, owner_kind, word=payload['tag'])
            chosen = by_id.get(found.id) if found else None
        state['asset'] = chosen

    # The squad depth graphic: one player's EAFC lineup, already resolved.
    #
    # CEO, 3 September 2026: "what they picked and formation they selected was
    # shown inside the player squad depth overlay design, updated automatically
    # for each player." Automatic is the whole ask, so the feed carries the
    # lineup rather than the page fetching it: the page already polls this, and
    # a lineup saved at 8pm is on screen within one poll with nobody pressing
    # anything.
    squad = elements.get('squad_depth')
    if squad is not None:
        squad['lineup'] = None
        squad['formation_slots'] = []
        wanted = str((squad['payload'] or {}).get('player') or '').strip()
        if wanted and session.kind == 'tournament':
            try:
                from vent_cards import formations as _formations
                from vent_cards.models import Lineup
                from vent_cards.views import serialize_lineup
                row = (Lineup.objects
                       .filter(tournament=session.tournament,
                               user__username__iexact=wanted)
                       .prefetch_related('slots__card').first())
                if row is not None:
                    squad['lineup'] = serialize_lineup(row)
                    squad['formation_slots'] = _formations.get(row.formation) or []
            except Exception:                               # noqa: BLE001
                # A graphic must never be taken down by a lookup. An empty
                # lineup draws the empty state, which is a designed thing.
                pass

    # The numbers come from where they are already computed. The studio does
    # no arithmetic: standings, scores, what is on now, how many are through
    # the door are the tournament's or the event's answers, and a second
    # implementation here would eventually disagree with the page the players
    # or the attendees are reading.
    if session.kind == 'event':
        from . import place_clock
        from .views_overlay_feed import (cue_rows, event_overlay_feed,
                                         run_of_show_for_event)
        inner = event_overlay_feed(raw, session.event.slug or session.event.event_id)
        data = (getattr(inner, 'data', {}) or {}).get('data') or {}

        # The run of show, asked for again with the organiser's own access,
        # exactly as the tournament branch below does it. The public feed
        # withholds a sheet that is not published, and a private sheet is the
        # one an organiser runs their show from. Without this an event's now
        # and next graphic drew nothing while the sheet sat there with 161 cues
        # in it, which is what a walk on 8 September found.
        run_of_show, run_stamp = run_of_show_for_event(session.event,
                                                       include_private=True)
        event_block = dict(data.get('event', {}) or {})
        programme = data.get('programme', []) or []
        if run_of_show.get('items'):
            if not programme:
                programme = cue_rows(run_of_show['items'],
                                     place_clock.zone_of(session.event))
            # A published session still wins for what is ON, because that is
            # the schedule the audience is holding.
            if not event_block.get('now_on'):
                event_block['now_on'] = (run_of_show.get('now') or {}).get('activity') or ''
                event_block['room'] = (run_of_show.get('now') or {}).get('owner') or ''
            if not event_block.get('next_on'):
                event_block['next_on'] = (run_of_show.get('next') or {}).get('activity') or ''
                event_block['next_room'] = (run_of_show.get('next') or {}).get('owner') or ''

        # Everything the public event feed sends, then what the studio adds
        # or answers differently. A hand-picked list here dropped `asset` and
        # `fonts`, and the tournament branch dropped five keys the same way
        # (walk, 17 October 2026).
        return _ok(dict(data, **{
            'session': {'id': session.id, 'name': session.name,
                        'is_live': True, 'theme': session.theme,
                        'style': production_kit.style_of(owner), 'portrait': session.portrait,
                        'kit': _kit_values(owner)},
            'kind': 'event',
            'elements': elements,
            # What each of the four layers is holding right now. A slot page
            # reads its own role out of this and renders whatever it names.
            'slots': _slot_state(session),
            # What the Program link stacks, in order.
            'program': program,
            'event': event_block,
            'programme': programme,
            'run_of_show': run_of_show,
            'sponsors': data.get('sponsors', []),
            'assets': assets,
            # The run stamp joins the version for the same reason it does on a
            # tournament: the cue on screen changes when the clock passes 14:00
            # and no row in any table moves when it does.
            'version': '%s|%s|%s|%s|%s' % (_version(session, elements),
                                           data.get('version', ''), len(assets),
                                           run_stamp, _program_stamp(program)),
        }), 'Studio feed')

    from .views_overlay_feed import (BLANK_BATTLE_ROYALE, BLANK_RIVALRY,
                                     group_records, overlay_feed, run_of_show_for)
    from .knockout_feed import Labels
    from . import on_air as on_air_rules
    raw._vent_no_link = True
    inner = overlay_feed(raw, session.tournament.slug or session.tournament.tournament_id)
    data = (getattr(inner, 'data', {}) or {}).get('data') or {}
    # The match on air (B7): the scorebar and the versus card read it.
    records = group_records(data.get('groups') or [])
    labels = Labels(session.tournament.pk)
    on_air_data = on_air_rules.block(session, request, records, labels)
    # The match this link shows: its own `?m=` or `?station=`, else what this
    # broadcast has on air.
    link = on_air_rules.for_link(session.tournament, request, session, records, labels)
    # A pinned graphic draws the pin, or nothing when the pin cannot be shown:
    # never the match the broadcast happens to have on air.
    if on_air_rules.query_option(request, 'm') or on_air_rules.query_option(request, 'station'):
        on_air_data = {'station': '', 'pinned': True,
                       'match': link['match'], 'next': link['next']}

    # The run of show, asked for again with the organiser's own access. The
    # public feed above withholds a sheet that is not published, and a private
    # sheet is exactly the one an organiser runs their show from: this surface
    # is reached only through a session token they hold, so it sees the whole
    # thing. Its stamp joins the version, because the cue on screen changes
    # when the clock passes 14:00 and no row in any table moves when it does.
    run_of_show, run_stamp = run_of_show_for(session.tournament,
                                             include_private=True)
    # Everything the public tournament feed sends (the bracket drawn from its
    # seats and the list of what happened included, P1e), then what the
    # studio adds or answers differently. It forwarded a hand-picked list, so
    # `bracket`, `happenings`, `lineups`, `asset` and `fonts` never reached a
    # studio element (walk, 17 October 2026).
    return _ok(dict(data, **{
        'session': {'id': session.id, 'name': session.name,
                    'is_live': True, 'theme': session.theme,
                    'style': production_kit.style_of(owner), 'portrait': session.portrait,
                    'kit': _kit_values(owner)},
        'kind': 'tournament',
        'elements': elements,
        # What each of the four layers is holding right now.
        'slots': _slot_state(session),
        # What the Program link stacks, in order.
        'program': program,
        'tournament': data.get('tournament', {}),
        'teams': data.get('teams', []),
        'live': data.get('live', []),
        'sponsors': data.get('sponsors', []),
        # The aggregate league, forwarded whole. The fixture card, the result
        # cards, the head to head and both standings tables draw from this one
        # block, and it is empty with `enabled` false for a tournament that is
        # not an aggregate one.
        'rivalry': data.get('rivalry') or dict(BLANK_RIVALRY),
        # The battle royale points table (inbox 396), drawn by `standings`
        # when the tournament has no league table.
        'battle_royale': data.get('battle_royale') or dict(BLANK_BATTLE_ROYALE),
        'run_of_show': run_of_show,
        'assets': assets,
        # The match the broadcast has on air (B7). The scorebar and the versus
        # card draw from this, so the score on air is the match's own.
        'on_air': on_air_data,
        **link,
        # The clock the operator runs (B8).
        'clock': clock_state(session),
        'version': '%s|%s|%s|%s|%s|%s|%s|%s' % (_version(session, elements),
                                          data.get('version', ''), len(assets),
                                          run_stamp, on_air_rules.stamp(on_air_data),
                                          '%s%s' % (bool((session.clock or {}).get('running')),
                                                    (session.clock or {}).get('started_at') or
                                                    (session.clock or {}).get('elapsed_s')),
                                          on_air_rules.link_stamp(link),
                                          _program_stamp(program)),
    }), 'Studio feed')
