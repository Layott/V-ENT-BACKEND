import json
import logging
from datetime import timedelta

from django.conf import settings
from django.core.paginator import Paginator, EmptyPage
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from vent_auth import org_link
from vent_auth.models import Games, Users
from .models import Event, TicketTier, Sponsor, SponsorLink, SocialLink, VendorInvite
from .serializers import serialize_event_card, serialize_event_detail
from vent_auth import uploads
from vent_auth import inputs
from vent_auth import fuzzy
from vent_reviews import service as reviews


def _event_by_ref(ref, **extra):
    """An event by slug, by id, or by a slug it used to have.

    One resolver for the whole app, in `refs.py`: sixteen copies of this
    each missed the slug history (18 September 2026).
    """
    from .refs import event_by_ref

    return event_by_ref(ref, **extra)



logger = logging.getLogger(__name__)

SESSION_TIMEOUT_MINUTES = 120
PAGE_SIZE = 12
VALID_EVENT_TYPES = {'physical', 'virtual', 'hybrid'}
VALID_EVENT_CATEGORIES = {'esports', 'anime', 'concert', 'convention', 'other'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _error(message, code, http_status=status.HTTP_400_BAD_REQUEST, field_errors=None):
    """Build the canonical error envelope: {status, data, message, code}."""
    data = {}
    if field_errors:
        data['field_errors'] = field_errors
    return Response(
        {'status': 'error', 'data': data, 'message': message, 'code': code},
        status=http_status,
    )


def _authenticate(request):
    """Resolve the Bearer session token to a live user.

    Returns (user, None) on success or (None, error_response) on failure.
    """
    header = request.headers.get('Authorization')
    if not header or not header.startswith('Bearer '):
        return None, _error(
            'Authorization header with a Bearer token is required.',
            'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED,
        )

    token = header.split(' ', 1)[1].strip()
    if not token:
        return None, _error('Bearer token is empty.', 'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED)

    try:
        user = Users.objects.get(login_session_token=token)
    except Users.DoesNotExist:
        return None, _error('Invalid session token.', 'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED)

    if user.login_session_created_at is None or \
            timezone.now() - user.login_session_created_at > timedelta(minutes=SESSION_TIMEOUT_MINUTES):
        return None, _error('Session token has expired.', 'SESSION_EXPIRED', status.HTTP_401_UNAUTHORIZED)

    return user, None


def _parse_datetime(value):
    """Parse an ISO / datetime-local string into an aware datetime, or None."""
    if not value:
        return None
    dt = parse_datetime(value)
    if dt is None:
        return None
    if settings.USE_TZ and timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _as_list(value):
    """Accept a native list (JSON body) or a JSON-encoded string (multipart)."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except (ValueError, TypeError):
            return []
    return []


def _as_dict(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

def _min_age_from(raw):
    """The youngest age an event is for: 0 (everyone) or 18 (the 18+ switch).

    Same meaning as a tournament's `min_age`. Anything else sent is read as
    everyone rather than guessed at (inbox 305, 29 September 2026).
    """
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 1 if str(raw).lower() in ('true', 'yes', 'on') else 0
    return 18 if value >= 18 or value == 1 else 0


@api_view(['GET'])
def price_currencies(request):
    """GET /event/price-currencies/ - the currencies an event's ticket prices
    may be set in, naira first, each with its step and the least a card can be
    charged in it (inbox 642). Only what the live Flutterwave account has
    proven, so the create and edit pickers cannot offer one nobody can pay in.
    Public: the list is the same for everybody and says nothing private."""
    from . import money as _money
    return Response({'status': 'success', 'message': 'Currencies',
                     'data': {'currencies': _money.chargeable()}})


@api_view(['POST'])
def create_event(request):
    """POST /event/create-event/ - create an event.

    Canonical contract (see events-map.md). Accepts JSON or multipart. Banner may
    be provided as an uploaded file (`banner`) or an external URL (`banner_url`).
    """
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    data = request.data
    field_errors = {}

    name = (data.get('name') or '').strip()
    if not name:
        field_errors['name'] = ['Event name is required.']
    elif len(name) < 4:
        field_errors['name'] = ['Event name must be at least 4 characters.']
    elif len(name) > 40:
        field_errors['name'] = ['Event name must be at most 40 characters.']

    event_type = (data.get('event_type') or '').strip().lower()
    if not event_type:
        field_errors['event_type'] = ['Event type is required.']
    elif event_type not in VALID_EVENT_TYPES:
        field_errors['event_type'] = ['Event type must be one of: physical, virtual, hybrid.']

    description = data.get('description')
    if description is None:
        description = data.get('desc')  # tolerate the legacy field name
    description = (description or '').strip()
    if not description:
        field_errors['description'] = ['Description is required.']

    start_date = _parse_datetime(data.get('start_date'))
    if data.get('start_date') and start_date is None:
        field_errors['start_date'] = ['Invalid start date format. Use ISO 8601.']
    elif not data.get('start_date'):
        field_errors['start_date'] = ['Start date is required.']

    end_date = _parse_datetime(data.get('end_date'))
    if data.get('end_date') and end_date is None:
        field_errors['end_date'] = ['Invalid end date format. Use ISO 8601.']
    elif not data.get('end_date'):
        field_errors['end_date'] = ['End date is required.']

    if start_date and end_date and end_date < start_date:
        field_errors['end_date'] = ['End date must be on or after the start date.']
    # A new event starts in the future. The wizard's picker offered every
    # day of the month and this accepted 10 September on the 17th, which
    # published an event that had already ended (walk, 17 September 2026).
    # Only on create: an event that has started is edited elsewhere, and
    # its dates are its own business.
    if start_date and 'start_date' not in field_errors \
            and start_date < timezone.now() - timezone.timedelta(minutes=5):
        field_errors['start_date'] = ['The start has to be in the future.']

    location = (data.get('location') or '').strip() or None
    virtual_link = (data.get('virtual_link') or data.get('event_link') or '').strip() or None

    if event_type in ('physical', 'hybrid') and not location:
        field_errors['location'] = ['Location is required for physical and hybrid events.']
    if event_type in ('virtual', 'hybrid') and not virtual_link:
        field_errors['virtual_link'] = ['Virtual link is required for virtual and hybrid events.']

    if field_errors:
        return _error('Validation failed.', 'VALIDATION_FAILED',
                      status.HTTP_400_BAD_REQUEST, field_errors=field_errors)

    # Optional fields
    category = (data.get('category') or '').strip() or None

    entry_fee = data.get('entry_fee', 0)
    try:
        entry_fee = entry_fee if entry_fee not in ('', None) else 0
        entry_fee = float(entry_fee)
    except (ValueError, TypeError):
        entry_fee = 0

    # What that capacity counts is the organiser's decision, not ours. The CEO:
    # "IF I SET 5000, AND I AM SETTING TICKETS FRO DIFFERENT DAYS, I SHOULD BE
    # ABLE TO PICK IF THAT DAY MEANS STARTING AFRESH OR IT KEEPS CPUNTING". It
    # was settable in the console and not at creation, so every new event
    # started on the default and the organiser had to go and find it.
    # Whose name this runs in. `Event.organization` existed from the beginning
    # and nothing could set it, so following an organisation showed an empty
    # feed for everybody.
    organization, org_error = org_link.resolve(data.get('organization'), user)
    if org_error == 'ORG_NOT_FOUND':
        return _error('That organization does not exist.', 'ORG_NOT_FOUND')
    if org_error == 'ORG_NOT_YOURS':
        return _error("You cannot run an event in that organization's name.",
                      'ORG_NOT_YOURS', status.HTTP_403_FORBIDDEN)

    # Helpers named in the wizard (build list B5), checked before anything
    # is written so a mistyped name is refused on the wizard's own step.
    from . import manager_add
    try:
        helpers = manager_add.check_wizard_list(data.get('staff'), organiser_id=user.user_id)
    except manager_add.ManagerError as err:
        return _error(err.message, err.code, field_errors={'staff': err.who})

    capacity_mode = (data.get('capacity_mode') or '').strip() or 'per_day'
    if capacity_mode not in ('per_day', 'total'):
        capacity_mode = 'per_day'

    capacity = data.get('capacity')
    try:
        capacity = int(capacity) if capacity not in ('', None) else None
        if capacity is not None and capacity < 1:
            capacity = None
    except (ValueError, TypeError):
        capacity = None

    banner_url = (data.get('banner_url') or '').strip() or None

    # Optional game lookup (events do not require a game).
    game = None
    game_title = data.get('game_title') or data.get('game')
    game_id = data.get('game_id')
    if game_id:
        game = Games.objects.filter(game_id=game_id).first()
    elif game_title and str(game_title).strip():
        game = Games.objects.filter(game_title__iexact=str(game_title).strip()).first()

    # Which edition of that game, for an annual title. Ignored when it does not
    # belong to the game that was chosen, because an edition of a different
    # game is somebody's stale form rather than an instruction.
    series = None
    series_id = data.get('series_id')
    if series_id and game is not None:
        from vent_auth.models import GameSeries

        series = GameSeries.objects.filter(series_id=series_id, game=game).first()

    refused = uploads.files_refusal(request, None)
    if refused:
        return refused
    # The currency the ticket prices are in and charged in (inbox 642). One
    # the account cannot charge would make an event nobody can pay for.
    from . import money as _money
    price_currency = _money.code_of(data.get('currency'))
    refused = _money.refuse_currency(price_currency)
    if refused:
        return refused
    try:
        with transaction.atomic():
            event = Event.objects.create(
                name=name,
                creator=user,
                game=game,
                series=series,
                currency=price_currency,
                event_type=event_type,
                category=category,
                desc=description,
                entry_fee=entry_fee,
                start_date=start_date,
                end_date=end_date,
                # Derive legacy split fields so admin / older readers stay consistent.
                event_date=start_date.date() if start_date else None,
                start_time=start_date.time() if start_date else None,
                end_time=end_date.time() if end_date else None,
                reg_start_date=timezone.now(),
                reg_end_date=start_date,
                # Only what this kind of event uses (inbox 588): a venue typed
                # before switching to Virtual is not stored as the place to go,
                # and a physical event does not keep a stray stream link.
                location=location if event_type != 'virtual' else None,
                event_link=virtual_link if event_type != 'physical' else None,
                capacity=capacity,
                capacity_mode=capacity_mode,
                min_age=_min_age_from(data.get('min_age', 0)),
                organization=organization,
                banner=request.FILES.get('banner'),
                banner_url=banner_url,
                logo=request.FILES.get('logo'),
            )

            for tier in _as_list(data.get('ticket_types')):
                if not isinstance(tier, dict):
                    continue
                tier_name = (tier.get('name') or '').strip()
                if not tier_name:
                    continue
                price = tier.get('price') or 0
                # The rule for the event's currency: whole coins in naira (a
                # 1,500 naira type charged one coin from a wallet until 12
                # September 2026), the currency's own step and the gateway's
                # minimum in anything else. See vent_event/money.py.
                refused = _money.refuse_price(price_currency, price, field='ticket_types',
                                              prefix=tier_name)
                if refused is not None:
                    transaction.set_rollback(True)
                    return refused
                try:
                    quantity = int(tier.get('quantity') or 0)
                except (ValueError, TypeError):
                    quantity = 0
                # A tier may be for one day of a multi-day event. Anything
                # outside the event's own dates is dropped rather than stored,
                # because a ticket for a day the event does not run is a door
                # nobody can walk through.
                day = parse_date((tier.get('day') or '').strip()) if tier.get('day') else None
                if day and event.start_date and event.end_date:
                    if not (event.start_date.date() <= day <= event.end_date.date()):
                        day = None

                TicketTier.objects.create(
                    event=event, name=tier_name, price=_money.local(price, price_currency),
                    quantity=max(quantity, 0), perks=(tier.get('perks') or '').strip(),
                    day=day, day_label=(tier.get('day_label') or '').strip(),
                )

            # Sponsors and partners are the same list with a different `kind`,
            # so one loop handles both and neither can drift from the other.
            supporters = list(_as_list(data.get('sponsors')))
            supporters += [
                dict(row, kind='partner') if isinstance(row, dict) else row
                for row in _as_list(data.get('partners'))
            ]

            for index, sponsor in enumerate(supporters):
                if not isinstance(sponsor, dict):
                    continue
                sponsor_name = (sponsor.get('name') or '').strip()
                if not sponsor_name:
                    continue

                kind = sponsor.get('kind')
                kind = kind if kind in ('sponsor', 'partner') else 'sponsor'

                # The wizard uploads a file per supporter, keyed by its position
                # in the combined list, because a row has no id until this loop
                # runs. logo_url stays accepted for anything still sending one.
                created = Sponsor.objects.create(
                    event=event, name=sponsor_name, kind=kind,
                    logo=request.FILES.get('sponsor_logo_%s' % index),
                    logo_url=(sponsor.get('logo_url') or '').strip() or None,
                    website=(sponsor.get('website') or '').strip() or None,
                    sort_order=index,
                )

                for platform, url in _as_dict(sponsor.get('links')).items():
                    url = (url or '').strip()
                    if url:
                        SponsorLink.objects.create(
                            sponsor=created, platform=platform, url=url)

            for vendor in _as_list(data.get('vendor_invites')):
                if not isinstance(vendor, dict):
                    continue
                vendor_name = (vendor.get('name') or '').strip()
                if not vendor_name:
                    continue
                VendorInvite.objects.create(
                    event=event, name=vendor_name,
                    email=(vendor.get('email') or '').strip() or None,
                    booth=(vendor.get('booth') or '').strip(),
                )

            for platform, url in _as_dict(data.get('social_links')).items():
                if url and str(url).strip():
                    SocialLink.objects.create(event=event, platform=platform, url=str(url).strip())

            for person, email, role in helpers:
                manager_add.add(event, user, person, email, role)

        return Response({
            'status': 'success',
            'data': {
                'event_id': event.event_id,
                'slug': event.slug,
                'event': serialize_event_detail(request, event),
            },
            'message': 'Event created successfully.',
        }, status=status.HTTP_201_CREATED)

    except Exception:
        logger.exception('create_event failed for user %s', getattr(user, 'username', None))
        return _error('Could not create the event. Please try again.',
                      'INTERNAL_ERROR', status.HTTP_500_INTERNAL_SERVER_ERROR)


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------

@api_view(['GET'])
def get_all_events(request):
    """GET /event/get-all-events/ - public listing with filters + pagination.

    Query params: type, category, q (search), from, to (YYYY-MM-DD), page.
    Returns the filtered page under `events` plus discovery sections
    (`featured`, `upcoming`, `by_game`) computed from the full active set.
    """
    # `has_public_run_sheet` is annotated rather than asked per row: the
    # listing serialises up to forty events and a per-row existence check
    # would be forty queries for one boolean.
    from django.db.models import Exists, OuterRef
    from vent_tournament.models import RunSheet

    base = (
        Event.objects.filter(is_active=True, is_listed=True)
        .select_related('game', 'series', 'creator')
        .prefetch_related('ticket_tiers')
        .annotate(has_public_run_sheet=Exists(
            RunSheet.objects.filter(event_id=OuterRef('pk'),
                                    visibility=RunSheet.PUBLIC)))
    )

    filtered = base
    event_type = request.GET.get('type')
    if event_type:
        filtered = filtered.filter(event_type__iexact=event_type)

    category = request.GET.get('category')
    if category:
        filtered = filtered.filter(category__iexact=category)

    search = request.GET.get('q') or request.GET.get('search')

    date_from = parse_date(request.GET.get('from') or '')
    if date_from:
        filtered = filtered.filter(start_date__date__gte=date_from)

    date_to = parse_date(request.GET.get('to') or '')
    if date_to:
        filtered = filtered.filter(start_date__date__lte=date_to)

    filtered = filtered.order_by(F('start_date').desc(nulls_last=True))
    if search:
        # Forgiving: close and partial names match too (vent_auth/fuzzy.py, inbox 383).
        filtered = fuzzy.search(filtered, search, ['name', 'location', 'venue_name', 'desc'])

    paginator = Paginator(filtered, PAGE_SIZE)
    try:
        page_number = inputs.read_int(request.GET, 'page', default=1)
    except (ValueError, TypeError):
        page_number = 1
    try:
        page = paginator.page(page_number)
    except EmptyPage:
        page = paginator.page(paginator.num_pages) if paginator.num_pages else None

    events = list(page.object_list) if page else []

    # Discovery sections (independent of the active filters).
    now = timezone.now()
    featured = list(base.order_by('-interaction_count')[:5])
    upcoming = list(base.filter(start_date__gte=now).order_by('start_date')[:5])

    # One ratings query for every card on the page, whichever list it is in.
    everything = list(base)
    reviews.attach('event', everything + events + featured + upcoming)

    by_game = {}
    for event in everything:
        game_name = event.game.game_title if event.game else 'Other'
        by_game.setdefault(game_name, []).append(serialize_event_card(request, event))

    return Response({
        'status': 'success',
        'data': {
            'events': [serialize_event_card(request, e) for e in events],
            'featured': [serialize_event_card(request, e) for e in featured],
            'upcoming': [serialize_event_card(request, e) for e in upcoming],
            'by_game': by_game,
            'page': page.number if page else 1,
            'total_pages': paginator.num_pages,
            'total_count': paginator.count,
        },
        'message': 'Events fetched successfully.',
    }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------

@api_view(['GET'])
def view_event(request, event_id):
    """GET /event/view-event/<id or slug>/ - full event detail (public)."""
    from vent_auth.slugs import resolve_or_redirect

    event, moved_to = resolve_or_redirect(
        event_id, entity_type='event', id_field='event_id', model=Event,
        queryset=(
            Event.objects
            .select_related('game', 'series', 'creator')
            .prefetch_related('ticket_tiers', 'sponsors', 'sponsors__links', 'social_links', 'vendor_invites')
            # A cancelled event (is_active off) keeps answering: people
            # hold tickets to it and the page is where they find out. A
            # deleted one is gone, and the manager already holds that.
        ),
    )
    if moved_to:
        # Renamed. A ticket emailed under the old name still has to open.
        return Response({
            'status': 'moved',
            'code': 'SLUG_CHANGED',
            'message': 'This event has been renamed.',
            'data': {'slug': moved_to, 'url': f'/events/{moved_to}'},
        }, status=status.HTTP_200_OK)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    Event.objects.filter(pk=event.pk).update(interaction_count=F('interaction_count') + 1)
    event.interaction_count += 1

    return Response({
        'status': 'success',
        'data': {'event': serialize_event_detail(request, event)},
        'message': 'Event fetched successfully.',
    }, status=status.HTTP_200_OK)


@api_view(['GET'])
def event_vendors(request, event_id):
    """GET /event/<id>/vendors/ - vendor list for an event.

    Returns invited vendors gracefully (empty list, never an error) until the
    Phase 2 vendor-shop system is built.
    """
    try:
        event = Event.objects.prefetch_related('vendor_invites').get(event_id=event_id, is_active=True)
    except Event.DoesNotExist:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    vendors = [
        {
            'id': v.id,
            'name': v.name,
            'booth': v.booth or None,
            'category': None,   # populated when the vendor-shop system lands
            'logo': None,
        }
        for v in event.vendor_invites.all()
    ]

    return Response({
        'status': 'success',
        'data': {'vendors': vendors},
        'message': 'Vendors fetched successfully.',
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
def buy_ticket(request, event_id):
    """POST /event/<id>/buy-ticket/ - PHASE 2 PLACEHOLDER.

    Real ticket purchasing (wallet deduction, QR issuance) is part of the Events
    phase and lives outside this app's M1 scope. This endpoint exists only so the
    FE receives a clean JSON envelope instead of an HTML 404 when the buy flow is
    triggered. It never touches the wallet.
    """
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    if not Event.objects.filter(event_id=event_id, is_active=True).exists():
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    return _error(
        'Ticket purchasing launches with the Events phase. This feature is not available yet.',
        'FEATURE_NOT_AVAILABLE', status.HTTP_503_SERVICE_UNAVAILABLE,
    )

@api_view(['PUT'])
def edit_event(request, event_id):
    """PUT /event/edit-event/{id}/ - correct an event.

    The organiser edits their own; an admin holding `manage_events` may correct
    somebody else's, which is written to the audit log. Partial: a field that is
    not sent is not touched, so a screen showing five fields cannot blank the
    other twenty by omission.
    """
    from vent_auth.actors import actor_from_request, may_override

    user, auth_error = actor_from_request(request)
    if auth_error is not None:
        return auth_error

    event = _event_by_ref(event_id)
    if event is None:
        from django.http import Http404

        raise Http404('No event matches %s' % event_id)

    # Whoever runs the event edits it: the creator, a named manager, the
    # organisation's events people (permissions.py). An admin who runs it
    # through the override alone is acting as an admin, and the organiser
    # is told; a manager is the organiser's own team and is not.
    from .permissions import runs_event_itself
    is_owner = runs_event_itself(user, event)
    acting_as_admin = (not is_owner) and may_override(user, 'manage_events')
    if not is_owner and not acting_as_admin:
        return _error('Only the event organizer can edit this event.',
                      'ONLY_EVENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)

    data = request.data
    updated = []

    text_fields = [
        'name', 'desc', 'event_type', 'category', 'location', 'event_link',
        'banner_url',
        # Getting there. `location` alone is enough to print on a ticket and not
        # enough to travel to.
        'venue_name', 'map_link', 'directions',
    ]
    # The organisation, a foreign key and so not a text field. An empty string
    # means "take it off again", which an organiser has to be able to do.
    if 'organization' in data:
        organization, org_error = org_link.resolve(data.get('organization'), user)
        if org_error == 'ORG_NOT_FOUND':
            return _error('That organization does not exist.', 'ORG_NOT_FOUND')
        if org_error == 'ORG_NOT_YOURS':
            return _error("You cannot run an event in that organization's name.",
                          'ORG_NOT_YOURS', status.HTTP_403_FORBIDDEN)
        event.organization = organization
        updated.append('organization')

    # The pin. Editable by hand for a venue whose map link carries no
    # coordinate, and validated rather than trusted: a bad number here puts the
    # venue in the sea, which nobody notices until somebody drives there.
    for field in ('latitude', 'longitude'):
        if field in data:
            raw = data.get(field)
            if raw in (None, ''):
                setattr(event, field, None)
                updated.append(field)
                continue
            try:
                from .geo import check_point
                # Validated as a pair, because a latitude alone is not a place.
                lat = data.get('latitude', event.latitude)
                lng = data.get('longitude', event.longitude)
                check_point(lat, lng)
            except Exception:
                return _error('That is not a valid coordinate.',
                              'BAD_COORDINATE', status.HTTP_400_BAD_REQUEST)
            setattr(event, field, raw)
            updated.append(field)
    # The kind of event and its category are a fixed list, the same one the
    # creation wizard offers. Free text here let an edit store a type the
    # rest of the site cannot read (inbox 588).
    if data.get('event_type') is not None:
        kind = str(data.get('event_type')).strip().lower()
        if kind not in VALID_EVENT_TYPES:
            return _error('Event type must be one of: physical, virtual, hybrid.',
                          'INVALID_EVENT_TYPE', status.HTTP_400_BAD_REQUEST)
        data = data.copy() if hasattr(data, 'copy') else dict(data)
        data['event_type'] = kind
    if data.get('category') not in (None, ''):
        cat = str(data.get('category')).strip().lower()
        # An older event may hold a category typed before this was a list;
        # sending it back unchanged is not a new value and is not refused.
        if cat not in VALID_EVENT_CATEGORIES and data.get('category') != event.category:
            return _error('That is not one of the event categories.',
                          'INVALID_CATEGORY', status.HTTP_400_BAD_REQUEST)
    for field in text_fields:
        value = data.get(field)
        if value is not None:
            setattr(event, field, value)
            updated.append(field)

    # The game, which was settable in the creation wizard and then frozen, so
    # an organiser who picked the wrong one had to build the event again. Same
    # gap the tournament edit had.
    if 'game' in data:
        from vent_auth.models import Games
        raw = data.get('game')
        if raw in (None, '', 'null'):
            event.game = None
        else:
            game = (Games.objects.filter(game_id=raw).first()
                    if str(raw).isdecimal()
                    else Games.objects.filter(game_title__iexact=str(raw).strip()).first())
            if game is None:
                return _error('That game is not one we know.', 'GAME_NOT_FOUND',
                              status.HTTP_400_BAD_REQUEST)
            event.game = game
        updated.append('game')

    # The edition of that game, for an annual title. Settable in the wizard and
    # then frozen until 12 November 2026 (inbox 588). An edition of another
    # game is refused, and changing the game drops an edition that no longer
    # belongs to it rather than keeping a pair that cannot both be true.
    from vent_auth.models import GameSeries
    if 'series' in data or 'series_id' in data:
        raw = data.get('series', data.get('series_id'))
        if raw in (None, '', 'null'):
            event.series = None
        else:
            series = (GameSeries.objects.filter(series_id=raw, game=event.game).first()
                      if str(raw).isdecimal() and event.game is not None else None)
            if series is None:
                return _error('That edition is not one of this game.',
                              'SERIES_NOT_OF_GAME', status.HTTP_400_BAD_REQUEST)
            event.series = series
        updated.append('series')
    elif 'game' in data and event.series_id and event.series.game_id != event.game_id:
        event.series = None
        updated.append('series')

    # The event's own links (X, Instagram, YouTube ...), set in the wizard and
    # never again until now (inbox 588). Present means set; an empty address
    # takes that one off. Checked here, written after the save below.
    social_links = None
    if 'social_links' in data:
        social_links = {}
        for platform, url in _as_dict(data.get('social_links')).items():
            platform = str(platform).strip().lower()[:50]
            url = str(url or '').strip()
            if not platform:
                continue
            if url and not url.lower().startswith(('https://', 'http://')):
                return _error('A link has to start with https://.',
                              'INVALID_LINK', status.HTTP_400_BAD_REQUEST)
            social_links[platform] = url

    # The registration window. Present-means-set, empty-means-clear, because
    # taking a closing date off again is a real thing an organiser does and is
    # a different request from not touching it.
    for field in ('reg_start_date', 'reg_end_date'):
        if field not in data:
            continue
        raw = data.get(field)
        if raw in (None, ''):
            setattr(event, field, None)
        else:
            parsed = parse_datetime(raw) if isinstance(raw, str) else raw
            if parsed is None:
                return _error('%s is not a date we can read.' % field,
                              'INVALID_DATE', status.HTTP_400_BAD_REQUEST)
            setattr(event, field, parsed)
        updated.append(field)

    # Editable after creation (CEO, 12 November 2026, inbox 591). An empty
    # value is naira, never a blank code: the walk of 12 November sent "" from
    # a picker and the server stored it, so the event had no currency at all.
    #
    # The currency is what the prices are IN (inbox 642), so changing it
    # moves every tier price to the new currency at today's rate rather than
    # leaving 5,000 naira to read as 5,000 pounds. Tickets already sold keep
    # the price they were sold at.
    converted_tiers = []
    if 'currency' in data:
        raw = (data.get('currency') or '').strip().upper() or 'NGN'
        if len(raw) != 3 or not raw.isalpha():
            return _error('A currency is three letters.', 'INVALID_CURRENCY',
                          status.HTTP_400_BAD_REQUEST)
        from . import money as _money
        refused = _money.refuse_currency(raw)
        if refused:
            return refused
        before = _money.currency_of(event)
        if raw != before:
            from vent_auth import flutterwave_currency as _fx
            try:
                per_from, per_to = _money.rate(before), _money.rate(raw)
            except _fx.CurrencyError as exc:
                return _error(exc.message, exc.code, status.HTTP_503_SERVICE_UNAVAILABLE)
            for tier in event.ticket_tiers.all():
                for name in ('price', 'early_bird_price', 'group_price'):
                    setattr(tier, name, _money.convert_price(
                        getattr(tier, name), before, raw, per_from, per_to))
                converted_tiers.append(tier)
        event.currency = raw
        updated.append('currency')

    # Whether an attendee may admit themselves, and how long before the doors.
    # A boolean cannot go through the loop above: `False` is a value the
    # organiser is expressing, and `if value is not None` would keep it while
    # the truthiness tests elsewhere would drop it.
    if 'self_check_in' in data:
        raw = data.get('self_check_in')
        event.self_check_in = raw in (True, 'true', 'True', 1, '1', 'yes')
        updated.append('self_check_in')

    # Whether polls keep taking answers after the event ends: the owners' and
    # editors' call (inbox 590). A boolean for the same reason as above.
    if 'polls_after_end' in data:
        raw = data.get('polls_after_end')
        event.polls_after_end = raw in (True, 'true', 'True', 1, '1', 'yes')
        updated.append('polls_after_end')

    if 'self_check_in_opens_minutes' in data:
        raw = data.get('self_check_in_opens_minutes')
        try:
            minutes = int(raw)
        except (TypeError, ValueError):
            return _error('The check-in window must be a number of minutes.',
                          'INVALID_NUMBER', status.HTTP_400_BAD_REQUEST)
        if minutes < 0 or minutes > 60 * 24 * 7:
            return _error('The check-in window has to be between nothing and a '
                          'week.', 'INVALID_NUMBER', status.HTTP_400_BAD_REQUEST)
        event.self_check_in_opens_minutes = minutes
        updated.append('self_check_in_opens_minutes')

    # Capacity, where absent and empty mean different things.
    #
    # "No limit" is a real setting an organiser has to be able to choose, and
    # it is not the same as not touching the field. Treating both as
    # "unchanged" meant the venue ceiling could be raised but never removed,
    # so an event capped at 400 by accident stayed capped for ever. The key
    # being PRESENT is the signal, exactly as it is for the per-email limit
    # documented below.
    if 'capacity' in data:
        raw = data.get('capacity')
        if raw in (None, ''):
            event.capacity = None
        else:
            try:
                event.capacity = int(inputs.finite_float(raw, 'capacity'))
            except (TypeError, ValueError):
                return _error('capacity must be a number.', 'INVALID_NUMBER',
                              status.HTTP_400_BAD_REQUEST)
            if event.capacity < 0:
                return _error('capacity cannot be negative.', 'INVALID_NUMBER',
                              status.HTTP_400_BAD_REQUEST)
        updated.append('capacity')

    # What the capacity counts. Refused rather than defaulted if it is not one
    # of the two, because quietly substituting a counting rule the organiser
    # did not choose is how a venue gets oversold.
    if 'capacity_mode' in data:
        mode = str(data.get('capacity_mode') or '').strip()
        allowed = [c[0] for c in Event._meta.get_field('capacity_mode').choices]
        if mode not in allowed:
            return _error('That is not a way of counting capacity.',
                          'INVALID_CAPACITY_MODE', status.HTTP_400_BAD_REQUEST)
        event.capacity_mode = mode
        updated.append('capacity_mode')

    value = data.get('entry_fee')
    if value not in (None, ''):
        event.entry_fee = value
        updated.append('entry_fee')

    # How many tickets one email address may hold. Nullable on purpose, and an
    # empty string means "no limit" rather than "unchanged", because turning
    # the limit OFF is a thing the organiser has to be able to express. The
    # loop above skips empty values, which is why this one is separate.
    if 'max_tickets_per_email' in data:
        raw = data.get('max_tickets_per_email')
        if raw in (None, '', 0, '0'):
            event.max_tickets_per_email = None
        else:
            try:
                limit = int(raw)
            except (TypeError, ValueError):
                return _error('The limit per email must be a number.',
                              'INVALID_NUMBER', status.HTTP_400_BAD_REQUEST)
            if limit < 1:
                return _error('A limit of less than one ticket would sell '
                              'nothing at all.', 'INVALID_NUMBER',
                              status.HTTP_400_BAD_REQUEST)
            event.max_tickets_per_email = limit
        updated.append('max_tickets_per_email')

    for field in ('start_date', 'end_date'):
        value = data.get(field)
        if value in (None, ''):
            continue
        parsed = parse_datetime(value) if isinstance(value, str) else value
        if parsed is None:
            return _error('%s must be a date and time.' % field, 'INVALID_DATETIME',
                          status.HTTP_400_BAD_REQUEST)
        # A browser's datetime-local field sends "2026-07-26T23:30" with no zone,
        # and the stored dates are timezone aware. Comparing the two raises, so
        # the naive one is read as local time before it goes anywhere near a
        # comparison or the column.
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        setattr(event, field, parsed)
        updated.append(field)

    # An event that ends before it starts is the one ordering mistake worth
    # catching here, because nothing downstream can make sense of it.
    if event.start_date and event.end_date and event.end_date < event.start_date:
        return _error('The event cannot end before it starts.',
                      'END_BEFORE_START', status.HTTP_400_BAD_REQUEST)

    # Where it happens, by the same rule Publish holds: a venue for anything
    # people turn up to, a link for anything they watch. Asked only when this
    # edit touches one of the three, so an older event that already breaks
    # the rule can still be renamed (inbox 588).
    if {'event_type', 'location', 'event_link'} & set(updated):
        kind = (event.event_type or '').lower()
        if kind in ('physical', 'hybrid') and not (event.location or '').strip():
            return _error('Location is required for physical and hybrid events.',
                          'LOCATION_REQUIRED', status.HTTP_400_BAD_REQUEST)
        if kind in ('virtual', 'hybrid') and not (event.event_link or '').strip():
            return _error('Virtual link is required for virtual and hybrid events.',
                          'LINK_REQUIRED', status.HTTP_400_BAD_REQUEST)

    if 'is_active' in data:
        event.is_active = str(data.get('is_active')).lower() in ('1', 'true', 'yes')
        updated.append('is_active')
    if 'min_age' in data:
        event.min_age = _min_age_from(data.get('min_age'))
        updated.append('min_age')

    if 'is_listed' in data:
        event.is_listed = str(data.get('is_listed')).lower() in ('1', 'true', 'yes')
        updated.append('is_listed')

    refused = uploads.files_refusal(request, None)
    if refused:
        return refused
    if request.FILES.get('logo'):
        event.logo = request.FILES['logo']
        updated.append('logo')
    if request.FILES.get('banner'):
        event.banner = request.FILES['banner']
        updated.append('banner')

    # Helpers from the wizard when a draft is saved again (B5). Only the
    # organiser hands out management, as at the console's own door.
    helpers = None
    if 'staff' in data:
        from vent_auth.actors import may_override
        from . import manager_add
        if event.creator_id != user.user_id and not may_override(user, 'manage_events'):
            return _error('Only the event organizer can add managers.',
                          'ONLY_EVENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)
        try:
            helpers = manager_add.check_wizard_list(data.get('staff'), organiser_id=event.creator_id)
        except manager_add.ManagerError as err:
            return _error(err.message, err.code, field_errors={'staff': err.who})

    if not updated and social_links is None and helpers is None:
        return _error('Nothing to change.', 'NO_FIELDS_TO_UPDATE',
                      status.HTTP_400_BAD_REQUEST)

    # save() adds `slug` itself when the name changed, so a rename keeps every
    # link ever shared instead of silently dropping the new slug.
    event.save(update_fields=updated + ['last_updated'])
    if 'is_listed' in updated:
        # A venue's permission to show an unlisted one ends here (inbox 651).
        from vent_partners import shows
        shows.end_if_public(shows.EVENT, event, user)
    # The tier prices moved to the new currency, saved with it (inbox 642).
    for tier in converted_tiers:
        tier.save(update_fields=['price', 'early_bird_price', 'group_price'])
    if social_links is not None:
        for platform, url in social_links.items():
            SocialLink.objects.filter(event=event, platform=platform).delete()
            if url:
                SocialLink.objects.create(event=event, platform=platform, url=url)
        updated.append('social_links')
    for person, email, role in helpers or []:
        manager_add.add(event, user, person, email, role)

    if acting_as_admin:
        # An organiser who finds their venue changed deserves to be able to find
        # out who changed it.
        from vent_auth.models import AdminAction

        AdminAction.objects.create(
            admin=user,
            action_type='edit_event',
            target_model='Event',
            target_id=str(event.event_id),
            metadata={'updated_fields': updated, 'owner_id': event.creator_id},
        )
        # The console's Edit control promises "the organiser is told it
        # changed", and until 18 September only the audit log was. The
        # owner's inbox names what moved and who moved it.
        from vent_auth.views_notifications import create_notification
        create_notification(
            event.creator_id, 'event',
            'An admin changed %s' % event.name,
            '%s changed: %s. Open the event to see it.'
            % (user.username, ', '.join(updated)),
            link='/events/%s' % event.slug,
            metadata={'event_id': event.event_id, 'updated_fields': updated,
                      'by': user.username},
        )

    return Response({
        'status': 'success',
        'message': 'Event updated.',
        'data': {
            'event': serialize_event_detail(request, event),
            'updated_fields': updated,
            'edited_as_admin': acting_as_admin,
        },
    }, status=status.HTTP_200_OK)
