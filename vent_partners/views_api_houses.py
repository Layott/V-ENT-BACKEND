"""The partner API of a game house's own system (inbox 757).

    GET              /api/v1/houses/
    GET PUT          /api/v1/houses/<house>/structure/
    GET              /api/v1/houses/<house>/tournaments/
    GET              /api/v1/houses/<house>/tournaments/<tournament>/
    POST             .../<tournament>/accept/   and   /decline/
    POST             .../<tournament>/matches/<match_id>/station/
    POST             .../<tournament>/matches/<match_id>/start/   and   /start/undo/
    GET PUT DELETE   /api/v1/houses/webhook/
    POST             /api/v1/houses/webhook/ping/

All need `houses:manage`. A house that is not connected to this partner, and a
tournament that is not at that house, answer as a missing one does.
"""
import logging

from django.db import transaction
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny

from vent_auth import inputs
from vent_auth.models import Organization
from vent_auth.slugs import find_by_ref
from vent_tournament import house_stations, houses, lookup, match_start, stations
from vent_tournament.models import BracketMatch

from . import house_links, house_read, studio_delivery, studio_urls
from .auth import requires_scope
from .models import StudioDelivery
from .views_api import _ok, _refuse
from .views_studios import MESSAGES, delivery_row

logger = logging.getLogger(__name__)

SCOPE = house_links.SCOPE


def _missing(message, code):
    return _refuse(message, code, status.HTTP_404_NOT_FOUND)


def _table_refusal(exc):
    table = (house_links.REFUSALS if isinstance(exc, house_links.LinkRefused)
             else house_stations.REFUSALS)
    message, http = table[exc.code]
    problems = getattr(exc, 'problems', None)
    return _refuse(message, exc.code, http, {'problems': problems} if problems else None)


def _link(request, slug):
    """(link, error): this partner's live connection to the house at `slug`."""
    mine = house_links.live(partner=request.partner)
    org = find_by_ref(slug, entity_type='organization', id_field='org_id', model=Organization,
                      queryset=Organization.objects.filter(pk__in=mine.values('organization_id')))
    if org is None:
        return None, _missing('No such game house is connected to you.', 'HOUSE_NOT_CONNECTED')
    return mine.filter(organization=org).first(), None


def _hosting(request, slug, tournament_ref):
    """(link, hosting row, error)."""
    link, error = _link(request, slug)
    if error is not None:
        return None, None, error
    tournament = lookup.find(tournament_ref)
    row = None if tournament is None else (
        houses.live(organization=link.organization, tournament=tournament)
        .select_related('tournament').first())
    if row is None:
        return link, None, _missing('No such tournament.', 'TOURNAMENT_NOT_FOUND')
    return link, row, None


def _house(link):
    org = link.organization
    return {'slug': org.slug, 'name': org.org_name, 'location': org.location or None,
            'connected_at': link.connected_at, 'structure_sent_at': link.last_sent_at}


@api_view(['GET'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def house_list(request):
    return _ok({'houses': [_house(link) for link in house_links.live(partner=request.partner)]},
               'Game houses')


@api_view(['GET', 'PUT'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def structure(request, slug):
    link, error = _link(request, slug)
    if error is not None:
        return error
    if request.method == 'PUT':
        try:
            house_links.send_structure(link, request.data)
        except (house_stations.HouseRefused, house_links.LinkRefused) as exc:
            return _table_refusal(exc)
    return _ok(house_stations.structure(link.organization), 'Structure')


@api_view(['GET'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def tournament_list(request, slug):
    link, error = _link(request, slug)
    if error is not None:
        return error
    rows = (houses.live(organization=link.organization, tournament__deleted_at__isnull=True)
            .select_related('tournament__tournament_game', 'tournament__tournament_organization',
                            'tournament__tournament_creator')
            .order_by('tournament__start_date_and_time', 'id'))
    return _ok({'tournaments': [
        {'state': 'asked' if row.accepted_at is None else 'accepted',
         'tournament': house_read.summary(row.tournament)} for row in rows]}, 'Tournaments')


@api_view(['GET'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def tournament_read(request, slug, tournament_ref):
    link, row, error = _hosting(request, slug, tournament_ref)
    if error is not None:
        return error
    if row.accepted_at is None:
        return _table_refusal(house_stations.HouseRefused('HOUSE_NOT_ACCEPTED'))
    return _ok(house_read.view(link, row.tournament), 'Tournament')


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def tournament_accept(request, slug, tournament_ref):
    link, row, error = _hosting(request, slug, tournament_ref)
    if error is not None:
        return error
    if houses.accept(link.organization, row.ref) is None:
        return _missing('No such tournament.', 'TOURNAMENT_NOT_FOUND')
    return _ok({'state': 'accepted', 'tournament': house_read.summary(row.tournament)}, 'Accepted.')


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def tournament_decline(request, slug, tournament_ref):
    link, row, error = _hosting(request, slug, tournament_ref)
    if error is not None:
        return error
    if houses.leave(link.organization, row.ref) is None:
        return _missing('No such tournament.', 'TOURNAMENT_NOT_FOUND')
    return _ok({'state': 'ended', 'tournament': {'slug': row.tournament.slug,
                                                'title': row.tournament.tournament_title}},
               'Declined.')


def _hosted_match(request, slug, tournament_ref, match_id):
    """(link, tournament, match, error): a match the house may act on."""
    link, row, error = _hosting(request, slug, tournament_ref)
    if error is not None:
        return None, None, None, error
    if row.accepted_at is None:
        return link, None, None, _table_refusal(house_stations.HouseRefused('HOUSE_NOT_ACCEPTED'))
    match = (BracketMatch.objects.select_related('tournament')
             .filter(pk=match_id, tournament=row.tournament).first())
    if match is None:
        return link, row.tournament, None, _missing('No such match.', 'MATCH_NOT_FOUND')
    return link, row.tournament, match, None


def _set_result(match):
    return {'match_id': match.id, 'station': match.station, 'scheduled_at': match.scheduled_at,
            'started_at': match.started_at, 'status': match.status}


def _press_start(request, slug, tournament_ref, match_id, taking_back):
    _row, tournament, match, error = _hosted_match(request, slug, tournament_ref, match_id)
    if error is not None:
        return error
    refused, said = match_start.press(match, request.data, taking_back)
    if refused:
        code, message, http, data = refused
        return _refuse(message, code, http, data)
    logger.info('game house system %s: %s match %s (tournament %s)', request.partner.slug,
                'took back the start of' if taking_back else 'started', match.id, tournament.pk)
    return _ok({'match': _set_result(match)}, said)


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def match_start_press(request, slug, tournament_ref, match_id):
    """It is being played (inbox 758). {"allow_clash": true} starts it although
    another match is being played on its station."""
    return _press_start(request, slug, tournament_ref, match_id, False)


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def match_start_undo(request, slug, tournament_ref, match_id):
    """A wrong press, taken back while there is no score."""
    return _press_start(request, slug, tournament_ref, match_id, True)


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def match_station(request, slug, tournament_ref, match_id):
    """{"station": your id for it, or its name or slug ('' clears), "allow_clash": bool}."""
    link, tournament, match, error = _hosted_match(request, slug, tournament_ref, match_id)
    if error is not None:
        return error
    body = request.data
    if not hasattr(body, 'keys') or body.get('station') is None:
        return _refuse('Send `station`: your id, a name or slug, or "" to clear it.', 'STATION_REQUIRED')
    key = inputs.read_text(body, 'station', max_length=80)

    def named(given):
        name = house_stations.name_for_external_id(tournament, link.organization, given)
        # An id of the house's own never falls back to a name or slug.
        if name is None and house_stations.is_house_id(link.organization, given):
            raise stations.PlaceRefused('UNKNOWN_STATION')
        return name or given

    try:
        found = stations.place_by_key(match, key, allow_clash=inputs.read_bool(body, 'allow_clash'),
                                      named=named)
    except stations.PlaceRefused as exc:
        message, http = stations.REFUSALS[exc.code]
        data = ({'clashes': _clashes(request.partner, tournament, exc.clashes)}
                if exc.code == 'MATCH_CLASH' else None)
        return _refuse(message, exc.code, http, data)
    logger.info('game house system %s set the station of match %s (tournament %s) to %r',
                request.partner.slug, match.id, tournament.pk, match.station)
    return _ok({'match': _set_result(match),
                'clashes': _clashes(request.partner, tournament, found)}, 'Station set.')


def _clashes(partner, tournament, found):
    """This tournament is read here, so its own clashes are shown whole."""
    from .views_api import _clashes_for
    return [row if row['tournament']['slug'] == tournament.slug else shown
            for row, shown in zip(found, _clashes_for(partner, found))]


# -- where the system is told -------------------------------------------------

def _hook(system):
    return {'url': system.webhook_url or None, 'secret_hint': system.secret_hint or None,
            'previous_valid_until': system.previous_secret_expires_at}


@api_view(['GET', 'PUT', 'DELETE'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def webhook(request):
    system = house_links.system_of(request.partner)
    if request.method == 'GET':
        return _ok(_hook(system), 'Webhook')
    if request.method == 'DELETE':
        with transaction.atomic():
            system.webhook_url = system.secret_hint = ''
            system.signing_secret_encrypted = system.previous_secret_encrypted = ''
            system.previous_secret_expires_at = None
            system.save()
            StudioDelivery.objects.filter(system=system, status='pending').update(
                status='cancelled', next_attempt_at=None)
        return _ok(_hook(system), 'Removed.')

    url = inputs.read_text(request.data, 'url', max_length=400) or system.webhook_url
    rotate = inputs.read_bool(request.data, 'rotate')
    if not url:
        return _refuse('Send `url`, the address to tell.', 'STUDIO_NO_ADDRESS')
    problem = studio_urls.webhook_url_problem(url)
    if problem:
        return _refuse(MESSAGES[problem], problem)
    secret = None
    with transaction.atomic():
        system.webhook_url = url
        if not system.signing_secret_encrypted:
            secret = system.set_secret()
        system.save()
        if rotate and secret is None:
            secret = system.rotate_secret()
    data = _hook(system)
    if secret:
        data['signing_secret'] = secret
    return _ok(data, 'Copy the signing secret now. It is not shown again.' if secret else 'Saved.')


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(SCOPE)
def webhook_ping(request):
    delivery = studio_delivery.queue(house_links.system_of(request.partner), 'event',
                                     {'test': True}, event='ping')
    if delivery is None:
        return _refuse('Set the webhook address first.', 'STUDIO_NO_ADDRESS')
    studio_delivery.attempt_ref(delivery.ref)
    delivery.refresh_from_db()
    return _ok({'delivery': delivery_row(delivery)}, 'Test event sent.')
