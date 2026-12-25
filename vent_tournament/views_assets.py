"""The studio's media library: clips and pictures, uploaded once, called on later.

CEO, 3 September 2026: "i want to be able use player brolls on the site if
possible maybe the videos are uploaded to a place in the studio and then can be
called on whenever."

Uploaded to a tournament's or an event's studio by whoever may run production
there. Listed to the console with everything it needs to show a library: a
name, what it is about, how big it is, how long it runs. Played by putting the
`media` graphic on air with the asset's id, or with a word: a tag, a team tag,
or a player's username, which resolves to the newest asset that answers to it.

Deliberately not in the overlay uploader: an overlay is a page a designer
wrote, and this is footage. They are stored apart, they are listed apart, and
the only thing they share is the studio they belong to.
"""
import os
import re

from django.db import transaction
from rest_framework import status
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from vent_auth.models import Users

from . import production_kit
from .models import StudioAsset
from .production_access import find_owner, may_run_production, viewer as _viewer
from vent_auth import uploads
from vent_auth import inputs

# What a browser source can actually play, and what a phone can actually
# upload over a Nigerian connection. Both halves matter.
VIDEO_TYPES = {'.mp4': 'video', '.webm': 'video', '.mov': 'video', '.m4v': 'video'}
IMAGE_TYPES = {'.png': 'image', '.jpg': 'image', '.jpeg': 'image',
               '.webp': 'image', '.gif': 'image'}

# Fonts, so an overlay can be set in a typeface the organiser owns.
#
# CEO, 3 September 2026: "what of fonts when html files are uploaded, should
# organizers be able to upload fonts in the studio also or should the fonts come
# with the html file being uploaded also or both should be available."
#
# Both, and they answer different problems.
#
# A file that carries its own font as a base64 data URI always works, needs
# nothing from this server, and is what the standalone-HTML rule already
# requires. That path needs no code at all and is the safe default.
#
# Uploading a font here is for the other half: a 400KB font inlined into eight
# overlays is eight copies a browser source downloads separately, and an
# organiser who wants to restyle should not have to go back to the designer to
# re-export a file. Uploaded once, it is one file the browser caches across
# every overlay in the broadcast.
#
# woff2 first because it is half the size of ttf and every browser that can run
# a browser source supports it. The others are accepted because a client sends
# what they have.
FONT_TYPES = {'.woff2': 'font', '.woff': 'font', '.ttf': 'font', '.otf': 'font'}

ACCEPTED = dict(VIDEO_TYPES, **IMAGE_TYPES)
ACCEPTED.update(FONT_TYPES)

# What the bytes of each accepted kind may be (vent_auth.uploads). The
# extension says which kind was claimed; the sniff decides whether it is true.
ASSET_KINDS = {'video': ('video',), 'image': ('image', 'gif'), 'font': ('font',)}

MAX_FILE_BYTES = 200 * 1024 * 1024      # one clip
MAX_LIBRARY_BYTES = 2 * 1024 * 1024 * 1024   # everything one studio holds


def _ok(data, message=''):
    return Response({'status': 'success', 'data': data, 'message': message},
                    status=status.HTTP_200_OK)


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, field=None):
    body = {'status': 'error', 'data': {}, 'message': message, 'code': code}
    if field:
        body['field'] = field
    return Response(body, status=http)


def serialize(asset, request):
    url = asset.file.url if asset.file else None
    if url and request is not None:
        url = request.build_absolute_uri(url)
    return {
        'id': asset.id,
        'kind': asset.kind,
        'name': asset.name,
        'url': url,
        'size_bytes': asset.size_bytes,
        'duration_ms': asset.duration_ms,
        'slot': asset.slot or '',
        'tags': asset.tags or [],
        'team_tag': asset.team_tag or '',
        'player': asset.player.username if asset.player_id else '',
        'created_at': asset.created_at.isoformat(),
    }


def _rows(rows, owner, request):
    """The library's file rows, each with `used_by`: the places an overlay or the
    kit names the file, to be said before it is deleted."""
    used = production_kit.uses(owner)
    return [dict(serialize(a, request), used_by=used.get(a.id, [])) for a in rows]


def library_for(owner, kind):
    field = 'event' if kind == 'event' else 'tournament'
    return StudioAsset.objects.filter(**{field: owner}).select_related('player')


def resolve_asset(owner, kind, *, asset_id=None, word=None):
    """The asset a `media` graphic means: by id, else the newest by name."""
    rows = library_for(owner, kind)
    if asset_id:
        try:
            return rows.filter(pk=int(asset_id)).first()
        except (TypeError, ValueError):
            return None
    if word:
        for asset in rows:
            if asset.matches(word):
                return asset
    return None


def _assets(request, owner, kind):
    if owner is None:
        return _err('%s not found.' % ('Event' if kind == 'event' else 'Tournament'),
                    'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if user is None:
        return _err('Sign in first.', 'AUTH_REQUIRED', status.HTTP_401_UNAUTHORIZED)
    if not may_run_production(user, owner):
        noun = 'event' if kind == 'event' else 'tournament'
        return _err('Only the organiser can manage the media for this %s.' % noun,
                    'NOT_ORGANIZER' if kind == 'event' else 'NOT_TOURNAMENT_ORGANIZER',
                    status.HTTP_403_FORBIDDEN)

    rows = library_for(owner, kind)

    if request.method == 'GET':
        used = sum(a.size_bytes for a in rows)
        return _ok({
            'assets': _rows(rows, owner, request),
            'used_bytes': used,
            'limit_bytes': MAX_LIBRARY_BYTES,
            'max_file_bytes': MAX_FILE_BYTES,
            'accepts': sorted(ACCEPTED),
        }, 'Media')

    return _create_asset(request, owner, kind, user, rows)


def _create_asset(request, owner, kind, user, rows, accepted=None, full=True):
    """Store one uploaded file in a studio. The one upload path: the library
    and the staff camera (`player_picture`) both come through here, so the
    sniffing, the size caps and the opaque name are decided once."""
    accepted = ACCEPTED if accepted is None else accepted
    upload = request.FILES.get('file')
    if upload is None:
        return _err('Choose a file first.', 'FILE_REQUIRED', field='file')

    extension = os.path.splitext(upload.name or '')[1].lower()
    if extension not in accepted:
        return _err(
            'That kind of file cannot go on a stream. Videos: mp4, webm, mov. '
            'Pictures: png, jpg, webp, gif.', 'UNSUPPORTED_FILE', field='file')

    if upload.size > MAX_FILE_BYTES:
        return _err('One file can be up to %d MB.' % (MAX_FILE_BYTES // (1024 * 1024)),
                    'FILE_TOO_LARGE', field='file')

    refused = uploads.files_refusal(request, 'file', kinds=ASSET_KINDS[accepted[extension]], max_bytes=MAX_FILE_BYTES)
    if refused:
        return refused
    used = sum(a.size_bytes for a in rows)
    if used + upload.size > MAX_LIBRARY_BYTES:
        return _err(
            'This studio holds up to %d GB. Delete something first.'
            % (MAX_LIBRARY_BYTES // (1024 ** 3)), 'LIBRARY_FULL', field='file')

    tags = request.data.get('tags') or ''
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.replace(',', ' ').split() if t.strip()]

    player = None
    username = str(request.data.get('player') or '').strip().lstrip('@')
    if username:
        player = Users.objects.filter(username__iexact=username).first()
        if player is None:
            # 404 and this code, the same as naming a scorekeeper, so one
            # translation covers "we looked and there is no such person".
            return _err('There is no account with that username.', 'USER_NOT_FOUND',
                        status.HTTP_404_NOT_FOUND, field='player')

    try:
        duration = inputs.read_int(request.data, 'duration_ms', default=0)
    except (TypeError, ValueError):
        duration = 0

    # The name this fills inside an uploaded overlay. One word, because a
    # designer types it into an attribute by hand: `data-vent-src="asset.hero"`.
    slot = str(request.data.get('slot') or '').strip().lower()
    if slot and not re.fullmatch(r'[a-z0-9_]{1,40}', slot):
        return _err('A name for an overlay is one word: letters, numbers and '
                    'underscores.', 'INVALID_SLOT', field='slot')

    asset = StudioAsset.objects.create(
        tournament=owner if kind == 'tournament' else None,
        event=owner if kind == 'event' else None,
        kind=accepted[extension],
        name=str(request.data.get('name') or upload.name or 'Untitled')[:140],
        file=upload,
        size_bytes=upload.size,
        duration_ms=max(0, duration),
        tags=tags,
        slot=slot,
        team_tag=str(request.data.get('team_tag') or '')[:40],
        player=player,
        uploaded_by=user,
    )
    if not full:
        # A staff member with a camera is not the studio's operator: they get
        # back the picture they added, not the whole library.
        return _ok({'added': serialize(asset, request)}, 'Added.')
    rows = library_for(owner, kind)
    return _ok({'assets': _rows(rows, owner, request),
                'added': serialize(asset, request),
                'used_bytes': sum(a.size_bytes for a in rows),
                'limit_bytes': MAX_LIBRARY_BYTES,
                'max_file_bytes': MAX_FILE_BYTES,
                'accepts': sorted(ACCEPTED)}, 'Added.')


def _asset_delete(request, owner, kind, asset_id):
    if owner is None:
        return _err('Not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if user is None:
        return _err('Sign in first.', 'AUTH_REQUIRED', status.HTTP_401_UNAUTHORIZED)
    if not may_run_production(user, owner):
        noun = 'event' if kind == 'event' else 'tournament'
        return _err('Only the organiser can manage the media for this %s.' % noun,
                    'NOT_ORGANIZER' if kind == 'event' else 'NOT_TOURNAMENT_ORGANIZER',
                    status.HTTP_403_FORBIDDEN)
    cleared = []
    with transaction.atomic():
        found = library_for(owner, kind).filter(pk=asset_id)
        if found.exists():
            cleared = production_kit.forget_asset(owner, int(asset_id))
            found.delete()
    rows = library_for(owner, kind)
    return _ok({'assets': _rows(rows, owner, request),
                'cleared': cleared,
                'used_bytes': sum(a.size_bytes for a in rows),
                'limit_bytes': MAX_LIBRARY_BYTES,
                'max_file_bytes': MAX_FILE_BYTES,
                'accepts': sorted(ACCEPTED)}, 'Removed.')


@api_view(['GET', 'POST'])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def assets(request, tournament_id):
    return _assets(request, find_owner('tournament', tournament_id), 'tournament')


# What the staff camera door takes: pictures a phone makes, never a gif.
CAMERA_TYPES = {'.png': 'image', '.jpg': 'image', '.jpeg': 'image', '.webp': 'image'}


def _in_tournament(person, tournament):
    """Whether this person plays in, or is staff of, this tournament: entered
    alone, a member of an entered team, or a member of an entered squad."""
    from .access import is_staff
    from .models import TournamentRegistration, RegisteredTeams
    from vent_auth.models import TeamMembers
    from .models import SquadMember
    if is_staff(person, tournament):
        return True
    live = TournamentRegistration.objects.filter(tournament=tournament).exclude(
        status__in=('withdrawn', 'declined'))
    if live.filter(user=person).exists():
        return True
    team_ids = set(live.exclude(team__isnull=True).values_list('team_id', flat=True))
    team_ids |= set(RegisteredTeams.objects.filter(tournament_id=tournament)
                    .values_list('team_id_id', flat=True))
    if team_ids and TeamMembers.objects.filter(team_id__in=team_ids, user=person).exists():
        return True
    squad_ids = live.exclude(squad__isnull=True).values_list('squad_id', flat=True)
    return SquadMember.objects.filter(squad_id__in=list(squad_ids), user=person).exists()


@api_view(['POST'])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def player_picture(request, tournament_id):
    """A player's picture for this tournament, from anyone on its staff.

    CEO, 10 December 2026 (inbox 660): any staff added to the tournament can
    snap and upload. Pictures only, and always about a named player, so this
    door cannot be used to fill the studio with clips or fonts. The organiser,
    an admin, or a helper holding any permission: `access.is_staff`.
    """
    owner = find_owner('tournament', tournament_id)
    if owner is None:
        return _err('Tournament not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if user is None:
        return _err('Sign in first.', 'AUTH_REQUIRED', status.HTTP_401_UNAUTHORIZED)
    from .access import is_staff
    if not is_staff(user, owner):
        return _err('Only the organiser or the tournament staff can add player pictures.',
                    'NOT_TOURNAMENT_STAFF', status.HTTP_403_FORBIDDEN)
    if not str(request.data.get('player') or '').strip():
        return _err('Say which player this is.', 'PLAYER_REQUIRED', field='player')
    username = str(request.data.get('player') or '').strip().lstrip('@')
    person = Users.objects.filter(username__iexact=username).first()
    if person is None:
        return _err('There is no account with that username.', 'USER_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND, field='player')
    if not _in_tournament(person, owner):
        return _err('That player is not in this tournament.', 'PLAYER_NOT_IN_TOURNAMENT',
                    status.HTTP_404_NOT_FOUND, field='player')
    return _create_asset(request, owner, 'tournament', user,
                         library_for(owner, 'tournament'),
                         accepted=CAMERA_TYPES, full=False)


@api_view(['DELETE'])
def asset_detail(request, tournament_id, asset_id):
    return _asset_delete(request, find_owner('tournament', tournament_id),
                         'tournament', asset_id)


@api_view(['GET', 'POST'])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def event_assets(request, event_id):
    return _assets(request, find_owner('event', event_id), 'event')


@api_view(['DELETE'])
def event_asset_detail(request, event_id, asset_id):
    return _asset_delete(request, find_owner('event', event_id), 'event', asset_id)
