import json
from vent_auth.views_helpers import session_timeout_minutes
from vent_auth import fuzzy
from decimal import Decimal, InvalidOperation

from django.http import Http404
from datetime import timedelta
from django.shortcuts import render
from imports import api_view,get_object_or_404, Response, status, transaction
from .models import (
    Tournament, Users, Games, Teams,
    TournamentPrizeDistribution, TournamentRegistration, BracketMatch,
    Sponsors, Match, RegisteredTeams, LeagueRules, RunSheet,
)
from django.db.models import F, Q
from django.db import transaction

from rest_framework.decorators import permission_classes
from rest_framework.permissions import AllowAny

from django.db import transaction as db_transaction
from .money import CURRENCIES, from_coins, rates, to_coins
from . import options as tournament_options
from . import ladder, match_shape, stage_settings
from . import next_actions
from .access import may_own, orgs_run_by, runs_it
from . import welcome
from . import tournament_input as tin
from . import tournament_choices as choices
from django.contrib.contenttypes.models import ContentType
from vent_auth import org_link
from vent_auth.models import Organization, OrgMember
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status
from django.db import transaction
from django.db.models import Prefetch



# One resolver for whatever spelling a format arrives in.
#
# This file used to keep its OWN alias map here, beside the one in
# `formats.py`. The two drifted: the wizard grew `gsl`, `aggregate_2v2` and
# `ladder`, `formats.ALIASES` learned them, this map did not, and anything it
# did not know became `single_elimination`. So an aggregate league was created,
# saved, scored and displayed as a knockout, its points and tiebreakers were
# dropped on the way in, and the rules panel told the organiser "one loss and
# you are out". Nothing raised. `tests_format_normaliser.py` pins every wizard
# value through this function against the catalogue; there is no second map to
# forget.
from . import formats as _formats

# Used by the Discord announce hook below, which must never let a logging
# call be the thing that raises inside its own except block.
import logging
from vent_auth import uploads
from vent_auth import inputs
from vent_reviews import service as reviews
logger = logging.getLogger(__name__)


def normalize_bracket_type(value, default='single_elimination'):
    """The catalogue key for `value`, or `default` when it names no format."""
    definition = _formats.get(value)
    return definition.key if definition else default


def bracket_label(value):
    """What the format is called when a person reads it."""
    definition = _formats.get(value) or _formats.get('single_elimination')
    return definition.label


def _card_lookups(tournaments):
    """Bulk-compute the per-tournament numbers the listing cards need.

    Done in two queries for the whole page instead of two per tournament -
    the old per-tournament serializer was already N+1 and the cards are the
    hottest read on the platform.
    """
    ids = [t.tournament_id for t in tournaments]
    if not ids:
        return {}, {}

    from django.db.models import Count, Sum

    # Ratings ride on each tournament, as the typed prize does below.
    reviews.attach('tournament', tournaments)

    counts = {
        row['tournament']: row['n']
        for row in TournamentRegistration.objects
        .filter(tournament_id__in=ids, status='confirmed')
        .values('tournament').annotate(n=Count('id'))
    }
    prizes = {
        row['tournament']: int(row['total'] or 0)
        for row in TournamentPrizeDistribution.objects
        .filter(tournament_id__in=ids)
        .values('tournament').annotate(total=Sum('prize'))
    }
    # What the organiser typed, per tournament and currency (inbox 444). Put on
    # each tournament as `_prize_shown` rather than returned, so the six callers
    # of this function keep their two values and the card serializer below
    # finds it without each of them passing it on.
    typed = {
        (row['tournament'], (row['currency'] or 'VC').upper()): row['total']
        for row in TournamentPrizeDistribution.objects
        .filter(tournament_id__in=ids, amount_original__isnull=False)
        .values('tournament', 'currency').annotate(total=Sum('amount_original'))
    }
    from .money import prize_shown
    for t in tournaments:
        code = (t.prize_currency or 'VC').upper()
        t._prize_shown = prize_shown(code, prizes.get(t.tournament_id, 0),
                                     typed.get((t.tournament_id, code)))
    return counts, prizes


def _prize_for(t, coins, rows=None):
    """`money.prize_shown` for one tournament, from its prize rows."""
    from .money import prize_shown
    code = (t.prize_currency or 'VC').upper()
    if rows is None:
        rows = list(t.prize_distributions.all()) if t.pk else []
    typed = [r.amount_original for r in rows
             if r.amount_original is not None and (r.currency or 'VC').upper() == code]
    return prize_shown(code, coins, sum(typed) if typed else None)


def serialize_tournament_card(t, confirmed_count=0, prize_pool=0):
    """The canonical card contract the frontend listing/search/home cards read.

    The FE card reads `id / name / game / status / format / prize_pool /
    start_date / end_date / current_participants / max_participants /
    participant_type / banner`. The legacy `tournament_*` keys are kept
    alongside so older consumers (and the detail page fallbacks) keep working.
    """
    game_title = t.tournament_game.game_title if t.tournament_game else None
    access = (t.tournament_access or '').lower()
    return {
        # --- card contract ---
        "id": t.tournament_id,
        "name": t.tournament_title,
        "title": t.tournament_title,
        "game": game_title,
        "game_mode": t.game_mode,
        "status": t.status,
        "is_draft": t.is_draft,
        "format": t.bracket_type,
        "format_label": bracket_label(t.bracket_type),
        "prize_type": t.prize_type,
        "prize_pool": prize_pool,
        # The prize as typed and in coins (inbox 444); prize_pool stays the
        # coins for anything still reading it.
        "prize": getattr(t, '_prize_shown', None) or _prize_for(t, prize_pool),
        "current_participants": confirmed_count,
        "max_participants": t.max_number_of_teams or t.player_size,
        "participant_type": "team" if access.startswith("team") else "individual",
        "start_date": t.start_date_and_time,
        "end_date": t.end_date_and_time,
        "banner": t.tournament_banner.url if t.tournament_banner else None,
        "logo": t.tournament_logo.url if t.tournament_logo else None,
        "location": t.tournament_location,
        "entry_fee_vc": int(t.entry_fee_price or 0),
        # --- legacy keys ---
        "tournament_id": t.tournament_id,
        "slug": t.slug,
        "tournament_title": t.tournament_title,
        "tournament_logo": t.tournament_logo.url if t.tournament_logo else None,
        "tournament_banner": t.tournament_banner.url if t.tournament_banner else None,
        "tournament_description": t.tournament_description,
        "bracket_type": t.bracket_type,
        "format_label": bracket_label(t.bracket_type),
        "start_date_and_time": t.start_date_and_time,
        "end_date_and_time": t.end_date_and_time,
        # When entries open and close. Returned under the names the create
        # wizard sends as well as the model's own, so re-opening a draft
        # refills the two fields the organiser typed rather than asking again.
        "registration_opens_at": t.registration_opens_at,
        "registration_closes_at": t.registration_closes_at,
        "reg_start_date_and_time": t.registration_opens_at,
        "reg_end_date_and_time": t.registration_closes_at,
        # The edition, so re-opening a draft does not silently drop it.
        "series_id": t.tournament_series_id,
        "series_name": t.tournament_series.name if t.tournament_series_id else None,
        "tournament_visibility": t.tournament_visibility,
        "tournament_type": t.tournament_type,
        "tournament_location": t.tournament_location,
        "player_size": t.player_size,
        "max_number_of_teams": t.max_number_of_teams,
        "min_number_of_teams": t.min_number_of_teams,
        "tournament_access": t.tournament_access,
        "entry_fee": t.entry_fee,
        "entry_fee_price": str(t.entry_fee_price),
        # The organiser settings, on the card as well as the detail page.
        #
        # One model per thing means one shape per thing: a field that decides
        # whether somebody can enter, or whether they will be forfeited for not
        # checking in, belongs everywhere a tournament is shown. Putting it only
        # on the detail payload is how a card ends up quietly describing a
        # different tournament from the page it links to.
        "options": tournament_options.clean(t.options),
        "check_in": _check_in_summary(t),
        # Whether there is a published run of show to link to. On the card as
        # well as the detail for the same reason as everything above it: the
        # sitemap reads the listing, and a page nothing points at is a page
        # nobody finds. Reads an annotation when the queryset supplied one.
        "has_run_of_show": _has_public_run_sheet(t),
        "rating": reviews.rating_of('tournament', t),
    }


def _has_public_run_sheet(tournament):
    """Only `public` counts. A link only sheet is unlisted by definition."""
    annotated = getattr(tournament, 'has_public_run_sheet', None)
    if annotated is not None:
        return bool(annotated)
    return RunSheet.objects.filter(tournament=tournament,
                                   visibility=RunSheet.PUBLIC).exists()


def _sponsor_row(sponsor):
    """A sponsor as the page shows it and the wizard reads it back."""
    linked, kind, username = sponsor.sponsor, 'individual', ''
    for model, word, field in ((Users, 'user', 'username'), (Teams, 'team', 'team_name'),
                               (Organization, 'org', 'org_name')):
        if isinstance(linked, model):
            kind, username = word, getattr(linked, field)
    return {'id': sponsor.sponsor_id, 'name': sponsor.name,
            'logo': sponsor.logo.url if sponsor.logo else None,
            'website': sponsor.website, 'type': kind, 'username': username}


def _winner_figure(tournament, rows):
    """The winner-takes-all prize as it was typed, in its own currency."""
    if tournament.prize_type != 'winner_takes_all':
        return None
    first = next((row for row in rows if row.position == 1), None)
    if first is None:
        return None
    typed = first.amount_original if first.amount_original is not None else first.prize
    return '%.2f' % typed


def _logos_by_sponsor(request):
    """{sponsor's index: uploaded logo}. A multipart parser drops a file part
    with no filename, so a blank slot cannot hold a sponsor's place in
    `sponsor_logos`; the screen names the sponsor's index for every file it
    really sends. Without that list the files are matched by position."""
    logos = request.FILES.getlist('sponsor_logos')
    named = _parse_sponsor_list(request.data, 'sponsor_logo_index')
    if not named:
        return dict(enumerate(logos))
    out = {}
    for position, where in enumerate(named):
        try:
            if position < len(logos):
                out[int(where)] = logos[position]
        except (TypeError, ValueError):
            continue
    return out


def _parse_sponsor_list(data, key):
    """Read a sponsor list field from create-tournament payloads.

    The create wizard sends sponsor_names / sponsor_types / sponsor_usernames as
    JSON-stringified arrays inside multipart FormData. Be tolerant of: a plain
    list (JSON body), a JSON string, repeated multipart fields, or a bare scalar.
    """
    raw = data.get(key)
    if isinstance(raw, (list, tuple)):
        return list(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            # Not JSON - could be repeated multipart fields under the same key.
            if hasattr(data, 'getlist'):
                values = data.getlist(key)
                return list(values) if len(values) > 1 else [text]
            return [text]
        if isinstance(parsed, list):
            return parsed
        return [parsed]
    # Missing/None - still allow repeated multipart fields.
    if hasattr(data, 'getlist'):
        values = data.getlist(key)
        if len(values) > 1:
            return list(values)
    return []


# Create your views here.

# @api_view(['POST'])
# def create_tournament(request):
#     try:
#         # Get data from request
#         tournament_name = request.data.get('tournament_name')
#         tournament_desc = request.data.get('tournament_desc')
#         creator_id = request.data.get('creator_id')  # You may want to use login session token here
#         tournament_game_id = request.data.get('tournament_game_id')
#         reg_start_date = request.data.get('reg_start_date')
#         reg_end_date = request.data.get('reg_end_date')
#         tournament_start_date = request.data.get('tournament_start_date')
#         tournament_end_date = request.data.get('tournament_end_date')
#         tournament_format = request.data.get('tournament_format')
#         tournament_status = request.data.get('tournament_status', 'upcoming')
#         tournament_location = request.data.get('tournament_location')
#         tournament_entry_fee = request.data.get('tournament_entry_fee')
#         tournament_prize = request.data.get('tournament_prize')

#         # Validate required fields
#         if not all([tournament_name, tournament_desc, creator_id, tournament_game_id, reg_start_date, reg_end_date, tournament_start_date, tournament_end_date]):
#             return Response({'status': 'error', 'message': 'Missing required fields'}, status=status.HTTP_400_BAD_REQUEST)

#         # Fetch the creator (user) and game object
#         creator = get_object_or_404(Users, user_id=creator_id)
#         tournament_game = get_object_or_404(Games, id=tournament_game_id)

#         # Create the Tournament instance
#         tournament = Tournament.objects.create(
#             tournament_name=tournament_name,
#             tournament_desc=tournament_desc,
#             tournament_creator=creator,
#             tournament_game=tournament_game,
#             tournament_registration_date=reg_start_date,
#             tournament_registration_end_date=reg_end_date,
#             tournament_start_date=tournament_start_date,
#             tournament_end_date=tournament_end_date,
#             tournament_format=tournament_format,
#             tournament_status=tournament_status,
#             tournament_location=tournament_location,
#             tournament_entry_fee=tournament_entry_fee,
#             tournament_prize=tournament_prize
#         )

#         return Response({'status': 'success', 'message': 'Tournament created successfully', 'tournament_id': tournament.tournament_id}, status=status.HTTP_201_CREATED)
    
#     except Exception as e:
#         return Response({'status': 'error', 'message': f'Error creating tournament: {str(e)}'}, status=status.HTTP_400_BAD_REQUEST)
    

def _overlapping_registration(user, tournament):
    """A tournament this player is already in that runs at the same time.

    Overlap is the plain reading: one starts before the other ends, and ends
    after the other starts. A tournament with no end time is treated as ending
    when it starts, so a single-slot fixture does not swallow the whole day.
    """
    if not tournament.start_date_and_time:
        return None

    starts = tournament.start_date_and_time
    ends = tournament.end_date_and_time or starts

    existing = (
        TournamentRegistration.objects
        .filter(user=user, status__in=('pending', 'confirmed'))
        .exclude(tournament=tournament)
        .select_related('tournament')
    )
    for registration in existing:
        other = registration.tournament
        if other.status in ('completed', 'cancelled'):
            continue
        other_starts = other.start_date_and_time
        if not other_starts:
            continue
        other_ends = other.end_date_and_time or other_starts
        if starts <= other_ends and ends >= other_starts:
            return other
    return None
def _usable_invite(tournament, given):
    """The invite this code names, if it exists and has a use left.

    None for a blank, an unknown or a spent code - all of which mean the same
    thing to the person at the door: not this way.
    """
    from .models import TournamentInvite

    given = str(given or '').strip()
    if not given:
        return None
    for invite in TournamentInvite.objects.filter(tournament=tournament):
        if invite.matches(given) and not invite.spent:
            return invite
    return None


def _entry_status(tournament):
    """`pending` when the organiser looks at each entrant, `confirmed` otherwise.

    Manual approval means the registration WAITS. It does not mean the entrant
    is refused, and the difference matters because they have often already paid
    by the time this is decided.
    """
    return 'pending' if tournament.approve_registrations else 'confirmed'




# Statuses that take no more entries.
ENTRIES_SHUT = ('live', 'completed', 'cancelled', 'registration_closed')


@api_view(['POST'])
def join_tournament(request):
    """Register a user or team for a tournament."""
    session_token = request.headers.get('Authorization')
    if not session_token or not session_token.startswith('Bearer '):
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

    login_session_token = session_token.split(' ', 1)[1]

    try:
        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=status.HTTP_401_UNAUTHORIZED)

        tournament_id = inputs.read_text(request.data, 'tournament_id', max_length=200)
        team_id = inputs.read_int(request.data, 'team_id', minimum=1)  # optional - required for team-access tournaments

        if not tournament_id:
            return Response({ 'code': 'TOURNAMENT_ID_REQUIRED','status': 'error', 'message': 'tournament_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        tournament = lookup.find(tournament_id)
        if tournament is None or tournament.is_draft:
            raise Http404('No such tournament.')

        # Enforce access type
        # Stored in the model's words only (tournament_choices.py).
        _access = (tournament.tournament_access or '').lower()
        if _access == 'team' and not team_id:
            return Response({ 'code': 'TEAM_ID_REQUIRED_TEAM','status': 'error', 'message': 'team_id is required for team-based tournaments'}, status=status.HTTP_400_BAD_REQUEST)

        if _access == 'individual' and team_id:
            return Response({ 'code': 'TOURNAMENT_ONLY_ACCEPTS_INDIVIDUAL','status': 'error', 'message': 'This tournament only accepts individual registrations'}, status=status.HTTP_400_BAD_REQUEST)

        # Don't accept registrations once the bracket is live / tournament is over.
        if tournament.status in ENTRIES_SHUT:
            return Response({'status': 'error', 'code': 'STATE_CONFLICT',
                             'message': 'Registration is closed for this tournament'},
                            status=status.HTTP_409_CONFLICT)

        # The close date was on every screen and enforced by nothing: "closes
        # Friday" took entries on Saturday. next_actions reads the same rule,
        # so the button and this door cannot disagree.
        # A person holding an invitation may still enter until it starts.
        if next_actions.registration_closed_for(
                tournament, user, team_id=team_id) == 'REGISTRATION_CLOSED':
            return Response({'status': 'error', 'code': 'REGISTRATION_CLOSED',
                             'message': 'Registration has closed for this tournament',
                             'data': {'closes_at': tournament.registration_closes_at}},
                            status=status.HTTP_409_CONFLICT)

        # A cap that nothing enforces is a number on a page. Count what is
        # already in before letting anybody else through the door.
        capacity = tournament.max_number_of_teams or tournament.player_size or 0
        if capacity:
            taken = tournament.registrations.filter(
                status__in=('pending', 'confirmed'),
            ).count()
            if taken >= capacity:
                return Response({
                    'status': 'error',
                    'code': 'TOURNAMENT_FULL',
                    'message': f'This tournament is full. All {capacity} places have been taken.',
                    'data': {'capacity': capacity, 'registered': taken},
                }, status=status.HTTP_409_CONFLICT)

        # The entry restrictions the organiser set: verified email, age, country,
        # identity. Refusing here rather than at the bracket means nobody pays an
        # entry fee for a tournament they were never eligible for.
        refusal = tournament_options.entry_refusal(tournament, user)
        if refusal:
            return Response({
                'status': 'error',
                'code': 'NOT_ELIGIBLE',
                'message': refusal,
            }, status=status.HTTP_403_FORBIDDEN)

        # And whatever else the organiser composed: a connected game account, an
        # in-game name, a team logo, a social follow they had to send in.
        #
        # The answer names WHICH one and what to do about it. "You are not
        # eligible" sends somebody to support; "Connect your Free Fire account on
        # your profile first" they can fix in a minute. A tournament with no
        # requirements produces an empty list and nobody is stopped.
        from . import requirements as entry_requirements
        from .models import EntrySubmission

        composed = [
            {'kind': r.kind, 'config': r.config, 'required': r.required}
            for r in tournament.entry_requirements.all()
        ]
        if composed:
            submitted = {
                s.requirement.kind: {'status': s.status, 'note': s.note}
                for s in EntrySubmission.objects.filter(
                    requirement__tournament=tournament, user=user
                ).select_related('requirement')
            }
            # The team is loaded here rather than further down, where the
            # registration is written: a per-person requirement has to be
            # checked against every member, and the gate runs before that point.
            entering_team = (
                Teams.objects.filter(team_id=team_id).first() if team_id else None
            )
            results = entry_requirements.evaluate(
                composed, user, tournament=tournament, team=entering_team,
                submissions=submitted)
            outstanding = entry_requirements.blocking(results)
            if outstanding:
                return Response({
                    'status': 'error',
                    'code': 'REQUIREMENTS_NOT_MET',
                    'message': outstanding[0]['reason'],
                    'data': {'outstanding': outstanding},
                }, status=status.HTTP_403_FORBIDDEN)

        # A protected tournament is visible to everybody and open to nobody
        # without an invite. The visibility setting has always listed it that
        # way and never enforced it, so choosing "protected" did exactly
        # nothing: anybody who found the page could still register.
        #
        # An invite code is what opens it. The same code opens a private one,
        # which is the "unique URLs or codes shared with specific groups" the
        # PRD asks for.
        invite = None
        if tournament.tournament_visibility in ('protected', 'private'):
            given = (inputs.read_text(request.data, 'invite_code', max_length=64)
                     or inputs.read_text(request.data, 'code', max_length=64))
            invite = _usable_invite(tournament, given)
            if invite is None:
                return Response({
                    'status': 'error',
                    'code': 'INVITE_REQUIRED',
                    'message': ('This tournament is invitation only. Enter the code the '
                                'organizer sent you.'),
                    'data': {'visibility': tournament.tournament_visibility},
                }, status=status.HTTP_403_FORBIDDEN)

        # Registration that has not opened yet. `registration_opens_at` was on
        # the model, was sent to every screen, and was enforced by nothing: an
        # organiser who set a date found anybody who opened the page could
        # register regardless. Enforced only where a date was actually SET, so
        # the tournaments that carry no window - almost all of them - are
        # unaffected.
        #
        # This is also the only thing early access can be early TO, which is
        # why the membership benefit is asked here rather than sold as a
        # promise nothing keeps.
        from vent_billing import entitlements as _entitlements
        _window_code, _opens_at = _entitlements.registration_window_error(
            user, tournament)
        if _window_code:
            return Response({
                'status': 'error',
                'code': _window_code,
                'message': 'Registration for this tournament has not opened yet.',
                'data': {
                    'opens_at': _opens_at,
                    # So the page can offer the membership that would let them
                    # in now, rather than only telling them to come back.
                    'early_access_benefit': 'priority_registration',
                },
            }, status=status.HTTP_409_CONFLICT)

        # Two tournaments at the same time is two matches somebody cannot play.
        # The PRD asks for a warning rather than a refusal, so this answers with
        # the clash and what it collides with, and goes ahead when the caller
        # sends acknowledge_overlap - which is what a "yes, I know" button does.
        clash = _overlapping_registration(user, tournament)
        if clash is not None and not inputs.read_bool(request.data, 'acknowledge_overlap'):
            return Response({
                'status': 'error',
                'code': 'SCHEDULE_CONFLICT',
                'message': (
                    f'This runs at the same time as {clash.tournament_title}, which you are '
                    'already registered for. Register anyway?'
                ),
                'data': {
                    'conflict': {
                        'tournament_id': clash.tournament_id,
                        'title': clash.tournament_title,
                        'slug': clash.slug,
                        'starts_at': clash.start_date_and_time,
                        'ends_at': clash.end_date_and_time,
                    },
                    'acknowledge_with': 'acknowledge_overlap',
                },
            }, status=status.HTTP_409_CONFLICT)

        is_paid = tournament.entry_fee == 'Paid' and int(tournament.entry_fee_price) > 0

        # Shared ticketing: when this tournament runs inside an event and the
        # organizer switched shared ticketing on, a valid ticket for that event
        # pays the entry fee, so there is nothing to debit and no PIN to ask for.
        from vent_event.views_linking import (entry_is_covered,
                                                entry_requires_ticket,
                                                holds_entry_ticket)

        # When the organiser said the event ticket IS the entry, somebody
        # without one cannot enter at all. Refused here rather than at the door,
        # where the answer costs them a journey.
        _needs_ticket, _link = entry_requires_ticket(tournament)
        if _needs_ticket and not holds_entry_ticket(user, _link):
            wanted = _link.entry_tier.name if _link.entry_tier_id else None
            return Response({
                'code': 'EVENT_TICKET_REQUIRED',
                'status': 'error',
                'message': ('Entry to this tournament is a %s ticket for %s.'
                            % (wanted, _link.event.name)) if wanted else
                           ('Entry to this tournament is a ticket for %s.'
                            % _link.event.name),
                'data': {
                    'event_id': _link.event_id,
                    'event_slug': getattr(_link.event, 'slug', None),
                    'event_name': _link.event.name,
                    'tier_name': wanted,
                    'tier_id': _link.entry_tier_id,
                },
            }, status=status.HTTP_402_PAYMENT_REQUIRED)

        _covered, _event_link = entry_is_covered(user, tournament)
        covered_by_ticket = bool(is_paid and _covered)
        if covered_by_ticket:
            is_paid = False

        # A membership of this organiser that grants free entry. Asked BEFORE
        # the wallet is debited, and read on this request rather than off a
        # flag, so somebody whose membership lapsed an hour ago pays now.
        # Gate C1: the benefit is enforced here, not merely hidden on a page.
        from vent_billing import entitlements as _entitlements
        waived_by_membership = bool(
            is_paid and _entitlements.waives_entry_fee(user, tournament))
        if waived_by_membership:
            is_paid = False

        entry_fee_coins = int(tournament.entry_fee_price) if is_paid else 0
        # What the entry costs and who is owed what, from the one function the
        # quote endpoint and the ledger read. With the fee on the player the
        # whole coins of it are added on top; the rest comes off the organiser.
        from vent_event import ledger as money_ledger
        priced = money_ledger.quote_entry(tournament) if is_paid else None
        charge_coins = entry_fee_coins + (priced['buyer_fee_vc'] if priced else 0)
        # KYC gate applies to any tournament that charges entry OR awards a prize
        # (locked CEO decision 2026-05-26).
        needs_kyc = tournament.is_paid_entry
        pin = inputs.read_text(request.data, 'pin', max_length=12, strip=False) or None

        from vent_auth.models import UserWallet
        from vent_auth import wallets

        user_wallet = None
        if is_paid or needs_kyc:
            user_wallet = UserWallet.objects.filter(user=user).first()
            if user_wallet is None:
                return Response({'status': 'error', 'code': 'WALLET_NOT_FOUND', 'message': 'Wallet not found'},
                                status=status.HTTP_404_NOT_FOUND)

        # KYC required at registration for paid / prize tournaments.
        if needs_kyc and not user_wallet.kyc_verified:
            return Response({'status': 'error', 'code': 'KYC_REQUIRED',
                             'message': 'KYC verification is required to join a paid tournament'},
                            status=status.HTTP_403_FORBIDDEN)

        # PIN check for the coin deduction (does not need the row lock).
        if is_paid:
            if not pin:
                return Response({'status': 'error', 'code': 'PIN_REQUIRED',
                                 'message': 'pin is required for paid tournament registration'},
                                status=status.HTTP_400_BAD_REQUEST)
            try:
                wallets.check_pin(user_wallet, pin)
            except wallets.WalletError as exc:
                # Was WRONG_PIN on this one door and INVALID_PIN on every
                # other; one code now, the one the wallet itself uses.
                return Response(exc.body(), status=status.HTTP_403_FORBIDDEN)

        with db_transaction.atomic():
            # Asked again on the locked row: a cancel refunds the entries it
            # finds, so one that slipped in after it was charged for nothing.
            held = Tournament.objects.select_for_update().get(pk=tournament.pk)
            if held.status in ENTRIES_SHUT:
                return Response({'status': 'error', 'code': 'STATE_CONFLICT',
                                 'message': 'Registration is closed for this tournament'},
                                status=status.HTTP_409_CONFLICT)
            # The invite is spent inside the same transaction that creates the
            # registration. Spending it first would burn a code on a
            # registration that then failed; spending it after would let two
            # people through one single-use code.
            if invite is not None:
                from .models import TournamentInvite
                TournamentInvite.objects.filter(pk=invite.pk).update(
                    used_count=F('used_count') + 1)

            if team_id:
                team = get_object_or_404(Teams, team_id=team_id)
                if TournamentRegistration.objects.filter(tournament=tournament, team=team).exists():
                    return Response({'status': 'error', 'code': 'TEAM_ALREADY_REGISTERED',
                                     'message': 'This team is already registered'},
                                    status=status.HTTP_409_CONFLICT)
                registration = TournamentRegistration.objects.create(
                    tournament=tournament, team=team,
                    status=_entry_status(tournament), entry_fee_paid=not is_paid,
                )
            else:
                if TournamentRegistration.objects.filter(tournament=tournament, user=user).exists():
                    return Response({'status': 'error', 'code': 'ALREADY_REGISTERED',
                                     'message': 'You are already registered for this tournament'},
                                    status=status.HTTP_409_CONFLICT)
                registration = TournamentRegistration.objects.create(
                    tournament=tournament, user=user,
                    status=_entry_status(tournament), entry_fee_paid=not is_paid,
                )

            # Record what paid for the entry when an event ticket did.
            if covered_by_ticket and _event_link:
                registration.payment_reference = f'event-ticket:{_event_link.event_id}'
                registration.save(update_fields=['payment_reference'])

            # Deduct fee for paid tournaments - lock the wallet row so the balance
            # check and debit are race-safe against concurrent registrations/sends.
            if is_paid:
                from vent_auth.models import Transaction
                locked_wallet = UserWallet.objects.select_for_update().get(pk=user_wallet.pk)
                if locked_wallet.wallet_balance < charge_coins:
                    # A refusal inside the atomic block still COMMITS on
                    # return, and the registration row above was already
                    # written: somebody with no coins was registered, unpaid,
                    # holding a slot. Roll it back.
                    db_transaction.set_rollback(True)
                    return Response({'status': 'error', 'code': 'INSUFFICIENT_BALANCE',
                                     'message': 'Insufficient VENT COINS balance',
                                     'needed_vc': charge_coins,
                                     'balance_vc': vent_coins.as_json(locked_wallet.wallet_balance)},
                                    status=status.HTTP_422_UNPROCESSABLE_ENTITY)
                locked_wallet.wallet_balance -= charge_coins
                locked_wallet.save(update_fields=['wallet_balance'])
                Transaction.objects.create(
                    wallet=locked_wallet,
                    type='deduction',
                    amount=-charge_coins,
                    description=(f'Registration fee - {tournament.tournament_title}'
                                 + (' (incl. %d VC service fee)' % priced['buyer_fee_vc']
                                    if priced['buyer_fee_vc'] else '')),
                    status='completed',
                    tournament=tournament,
                )
                registration.entry_fee_paid = True
                registration.save(update_fields=['entry_fee_paid'])
                # The organiser's take and the platform's fee, on the ledger,
                # in the same transaction as the coins leaving.
                money_ledger.record_entry(registration, priced)

        # Notify the registrant (team owner for team entries) - fire-and-forget.
        try:
            from vent_auth.views_notifications import create_notification
            recipient = registration.team.team_owner if registration.team_id else user
            create_notification(
                recipient, 'tournament',
                f"You're registered for {tournament.tournament_title}",
                link=f'/tournaments/{tournament.slug or tournament.tournament_id}',
                metadata={'tournament_id': tournament.tournament_id},
                email=False,
            )
            # Confirmation of the slot, with the start time and what was paid.
            # Sent to whoever holds the entry: the team owner, or the player.
            from vent_auth import emails
            emails.send_tournament_registered(
                recipient, tournament,
                entry_paid_vc=entry_fee_coins if is_paid else 0,
            )
        except Http404:
            return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
        except Exception:
            pass

        # The welcome (inbox 663): only when the place is confirmed, so an entrant
        # waiting on organiser approval is welcomed at approval, not now.
        welcome.welcome_registration(registration)

        # The registration saved as it went (inbox 436) has done its job.
        from .views_registration_draft import clear_after_registering
        clear_after_registering(user, tournament)

        return Response({
            'status': 'success',
            'message': 'Successfully registered for the tournament',
            'data': {
                'registration_id': registration.id,
                'status': registration.status,
                'entry_fee_paid': registration.entry_fee_paid,
                'coins_deducted': charge_coins if is_paid else 0,
                'entry_vc': entry_fee_coins if is_paid else 0,
                'fee_vc': priced['buyer_fee_vc'] if priced else 0,
                'covered_by_event_ticket': covered_by_ticket,
                # What paid for the entry when it was not the wallet. Reported
                # rather than left to be inferred from a zero: "you were not
                # charged" and "your membership covered it" are different
                # sentences and only one of them is worth reading.
                'entry_waived_by_membership': waived_by_membership,
            }
        }, status=status.HTTP_201_CREATED)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)
    

@api_view(['GET'])
def search_tournament(request):
    try:
        # The tournaments page sends q / game / format / entry / status / from / to.
        # `name`, `game_id`, `location`, `access` are the older param names - both work.
        name = (inputs.read_text(request.GET, 'name', max_length=100)
                or inputs.read_text(request.GET, 'q', max_length=100))
        game_id = inputs.read_text(request.GET, 'game_id', max_length=12)
        game_title = inputs.read_text(request.GET, 'game', max_length=40)
        location = inputs.read_text(request.GET, 'location', max_length=100)
        access = inputs.read_text(request.GET, 'access', max_length=30)  # team / individual / team_and_individual
        fmt = inputs.read_text(request.GET, 'format', max_length=50)
        entry = inputs.read_text(request.GET, 'entry', max_length=10).lower()
        wanted_status = inputs.read_text(request.GET, 'status', max_length=20)
        # A public search: a date that is not one narrows nothing rather than
        # failing the whole page, the way the formats catalogue treats rubbish.
        date_from = _lenient_when(request.GET, 'from')
        date_to = _lenient_when(request.GET, 'to')

        query = Q(is_draft=False, tournament_visibility__in=['public', 'protected'])

        if game_id and str(game_id).isdecimal():
            query &= Q(tournament_game__game_id=game_id)
        if game_title and not str(game_title).isdecimal() and game_title != 'All Games':
            query &= Q(tournament_game__game_title__iexact=game_title)
        if location:
            query &= Q(tournament_location__icontains=location)
        if access:
            # An old link may still say `teams`.
            query &= Q(tournament_access=choices.spelled('tournament_access', access))
        if fmt and fmt != 'All Formats':
            query &= Q(bracket_type__iexact=normalize_bracket_type(fmt))
        if wanted_status:
            query &= Q(status__iexact=wanted_status)
        if entry == 'free':
            query &= Q(entry_fee_price__lte=0)
        elif entry == 'paid':
            query &= Q(entry_fee_price__gt=0)
        if date_from:
            query &= Q(start_date_and_time__gte=date_from)
        if date_to:
            query &= Q(start_date_and_time__lte=date_to)

        tournaments = list(
            Tournament.objects.filter(query).select_related('tournament_game').order_by('-start_date_and_time')
        )
        if name:
            # Forgiving: close and partial names match too (vent_auth/fuzzy.py, inbox 383).
            tournaments = fuzzy.search(tournaments, name, ['tournament_title', 'tournament_game__game_title'])

        if not tournaments:
            return Response({'status': 'success', 'data': [], 'message': 'No tournaments found'}, status=status.HTTP_200_OK)

        confirmed_counts, prize_pools = _card_lookups(tournaments)
        tournament_list = [
            serialize_tournament_card(
                t,
                confirmed_count=confirmed_counts.get(t.tournament_id, 0),
                prize_pool=prize_pools.get(t.tournament_id, 0),
            )
            for t in tournaments
        ]
        return Response({'status': 'success', 'data': tournament_list}, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


def _wants_league(bracket_type):
    """Whether this format is decided by a table rather than by a bracket.

    Read from the format's own definition rather than from a list kept here,
    because a list kept here is the fault this function used to sit under: the
    format was already lost to `single_elimination` by the time it was asked.
    """
    definition = _formats.get(bracket_type)
    return bool(definition and definition.advancement == 'table')


#: More placings than any bracket pays.
MOST_PLACES = 1024

#: The prize column holds ten digits, two after the point.
MOST_COINS = Decimal('100000000')


def prize_row(prize):
    """One place of the prize table, as every screen reads it (inbox 403).

    `prize` is the coins that pay out. `amount` and `currency` are what the
    organiser typed: reopening a draft drew the coin figure beside the naira
    the organiser had chosen, and saving it again converted it a second time.
    """
    return {
        "id": prize.id,
        "position": prize.position,
        "prize": str(prize.prize),
        "amount": str(prize.amount_original) if prize.amount_original is not None else None,
        "currency": prize.currency or "VC",
        "extras": prize.extras,
        "extras_amount": str(prize.extras_amount) if prize.extras_amount is not None else None,
    }


def _prize_error(code, field, message):
    return Response({'status': 'error', 'code': code, 'field': field,
                     'message': message, 'data': {}},
                    status=status.HTTP_400_BAD_REQUEST)


def _prize_rows(raw, currency):
    """The prize table the wizard sends, as the column values of each row.

    Returns `(rows, None)` or `(None, error Response)`. Create and edit both
    read it here (inbox 398). Until 30 September 2026 edit kept its own copy,
    which took the typed figure as coins whatever the currency, so a naira
    prize corrected while continuing a draft was stored a thousand times too
    large, and it let NaN reach the column.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except (json.JSONDecodeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return [], None
    rows = []
    for entry in raw[:MOST_PLACES]:
        if not isinstance(entry, dict):
            continue
        try:
            position = inputs.read_int(entry, 'position', minimum=0, maximum=MOST_PLACES)
        except inputs.BadInput:
            position = None
        if not position:
            continue
        # The organiser may type in naira, dollars or coins. The conversion
        # happens here rather than in the browser, because a figure worked
        # out client-side is a figure somebody can edit before it is sent.
        entry_currency = (inputs.read_text(entry, 'currency', max_length=3)
                          or currency or 'VC').upper()
        typed, ok = _typed_amount(entry.get('amount', entry.get('prize')))
        extras_typed, extras_ok = _typed_amount(entry.get('extras_amount'))
        if not (ok and extras_ok):
            return None, _prize_error('PRIZE_NOT_A_NUMBER', 'prize_data',
                                      'The prize has to be a number.')
        coins = to_coins(typed, entry_currency)
        extras_coins = to_coins(extras_typed, entry_currency) if extras_typed else None
        if coins >= MOST_COINS or (extras_coins or 0) >= MOST_COINS:
            return None, _prize_error('PRIZE_TOO_LARGE', 'prize_data',
                                      'That prize is larger than a prize can be.')
        rows.append({
            'position': position, 'prize': coins, 'amount_original': typed,
            'currency': entry_currency,
            'extras': inputs.read_text(entry, 'extras', max_length=inputs.LONGEST_TEXT)[:120],
            'extras_amount': extras_typed, 'extras_prize': extras_coins,
        })
    return rows, None


def _winner_prize(raw, currency):
    """`(amount, coins, None)` for the single winner-takes-all prize, or an error."""
    amount, ok = _typed_amount(raw)
    if not ok:
        return None, None, _prize_error('PRIZE_NOT_A_NUMBER', 'winner_prize',
                                        'The prize has to be a number.')
    coins = to_coins(amount, currency)
    if coins >= MOST_COINS:
        return None, None, _prize_error('PRIZE_TOO_LARGE', 'winner_prize',
                                        'That prize is larger than a prize can be.')
    return amount, coins, None


def _lenient_id(src, key):
    """An id the wizard may send as a number, blank or the text null; a stale
    or wrong one falls through to the next way of finding the record."""
    try:
        return inputs.read_int(src, key, minimum=1)
    except inputs.BadInput:
        return None


def _lenient_when(src, key):
    """A date filter on a public search; one that is not a date is ignored."""
    try:
        return tin.read_when(src, key)
    except inputs.BadInput:
        return None


def _typed_amount(raw):
    """A prize figure as the organiser typed it, or None when it is not a number.

    `to_coins` returns 0 for anything unparseable, which is right for a blank
    box but hides a typo: the converted figure becomes 0 and the ORIGINAL is
    stored beside it on a decimal column, so "lots" reached the database and
    came back as a 500 with no field named. Blank is None; a real value that
    is not a number is refused by name.
    """
    if raw in (None, '', 'null'):
        return None, True
    if isinstance(raw, bool):
        return None, False
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return None, False
    # NaN and infinity parse as Decimals and then fail on the column; so does
    # anything past its twelve digits.
    if not value.is_finite() or abs(value) >= MOST_TYPED:
        return None, False
    return value, True


#: Larger than any prize typed in any currency; the columns hold 12 digits.
MOST_TYPED = Decimal('1000000000')


def _league_payload(tournament):
    """The league scoring as stored, or None for a format without a table."""
    if not _wants_league(tournament.bracket_type):
        return None
    row = LeagueRules.objects.filter(tournament=tournament).first()
    if row is None:
        return None
    return {
        'points_win': row.points_win, 'points_draw': row.points_draw,
        'points_loss': row.points_loss, 'players_per_team': row.players_per_team,
        'tiebreakers': list(row.tiebreakers or []),
    }


LEAGUE_KEYS = ('points_win', 'points_draw', 'points_loss', 'players_per_team', 'tiebreakers')


def _save_league_settings(tournament, data):
    """An edit to the league points, into LeagueRules and the ruleset alike.

    Only what the request sent changes: a key it left out keeps its stored
    value rather than falling back to three for a win. The ruleset, when there
    is one, is given the same numbers, because the rules editor copies the
    ruleset over LeagueRules on its next save and the two must not disagree.
    """
    row, _ = LeagueRules.objects.get_or_create(tournament=tournament)
    current = {
        'points_win': row.points_win, 'points_draw': row.points_draw,
        'points_loss': row.points_loss,
        'players_per_team': row.players_per_team or tournament.team_size or 1,
        'tiebreakers': list(row.tiebreakers or []),
    }
    sent = {k: data.get(k) for k in LEAGUE_KEYS if k in data}
    settings = _league_settings({**current, **sent}, tournament.team_size or 1)
    for key, value in settings.items():
        setattr(row, key, value)
    row.save()

    ruleset = getattr(tournament, 'ruleset', None) if hasattr(tournament, 'ruleset') else None
    if ruleset is not None:
        body = dict(ruleset.data or {})
        body['points'] = {'win': row.points_win, 'draw': row.points_draw, 'loss': row.points_loss}
        body['tiebreakers'] = list(row.tiebreakers)
        ruleset.data = body
        ruleset.save(update_fields=['data', 'updated_at'])


def _league_settings(data, team_size):
    """Points, seats and the tiebreak order, from whatever the wizard sent.

    Every value is optional and falls back to the ordinary football answer:
    three for a win, one for a draw. `players_per_team` follows the team size
    the organiser already chose, so a 2v2 league does not have to be told twice
    that it is 2v2.
    """
    def whole(key, fallback):
        try:
            value = inputs.read_int(data, key, minimum=-1000, maximum=1000)
        except (TypeError, ValueError):
            return fallback
        return fallback if value is None else value

    seats = whole('players_per_team', team_size or 1)
    tiebreakers = data.get('tiebreakers')
    if isinstance(tiebreakers, str):
        # A multipart form cannot send a list, so it arrives as JSON text.
        try:
            tiebreakers = json.loads(tiebreakers)
        except ValueError:
            tiebreakers = None
    if not isinstance(tiebreakers, list):
        tiebreakers = []

    return {
        'points_win': whole('points_win', 3),
        'points_draw': whole('points_draw', 1),
        'points_loss': whole('points_loss', 0),
        'players_per_team': max(1, seats),
        'tiebreakers': [inputs.read_text({'tiebreakers': x}, 'tiebreakers', max_length=40)
                        for x in tiebreakers[:20]],
    }


# Choices a tournament cannot be published without. A draft may be saved
# before they are made; it stores them blank, because the columns are NOT
# NULL and a None there crashed every early Save Draft with a 500 (found
# walking build list B5, 4 December 2026).
_CHOICES_TO_PUBLISH = (
    ('tournament_type', 'where it is played (online, physical or hybrid)'),
    ('tournament_access', 'who can enter (teams, players or both)'),
)


def _unmade_choices(read):
    return [(name, words) for name, words in _CHOICES_TO_PUBLISH if not read(name)]


def _choices_refusal(missing):
    # A code per case, because the sentence names the choices and a translated
    # page cannot be handed the English words for them (FIELD_REQUIRED reads
    # {label}, which this refusal never had; translation pass, 4 December).
    names = [name for name, _w in missing]
    code = ('PUBLISH_CHOICES_REQUIRED' if len(names) > 1
            else 'PLAY_TYPE_REQUIRED' if names[0] == 'tournament_type'
            else 'ENTRY_TYPE_REQUIRED')
    return Response({'code': code, 'status': 'error', 'field': missing[0][0],
                     'data': {'fields': [name for name, _w in missing]},
                     'message': 'Choose %s before publishing.' % ' and '.join(w for _n, w in missing)},
                    status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
def create_tournament(request):
    try:
        with transaction.atomic():
            session_token = request.headers.get('Authorization')

            if not session_token:
                return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

            # Ensure the token is in the correct format (e.g., 'Bearer <token>')
            if not session_token.startswith("Bearer "):
                return Response({ 'code': 'INVALID_TOKEN_FORMAT','status': 'error', 'message': 'Invalid token format'}, status=status.HTTP_400_BAD_REQUEST)

            # Extract the actual token
            login_session_token = session_token.split(" ")[1]
            # Get data from the request
            tournament_title = tin.read_column(request.data, 'tournament_title')
            if not tournament_title:
                raise choices.Refused('TITLE_REQUIRED', 'Give the tournament a name.',
                                      field='tournament_title')
            game = inputs.read_text(request.data, 'game', max_length=40) or None
            game_mode = tin.read_column(request.data, 'game_mode')
            tournament_description = tin.read_column(request.data, 'tournament_description')
            tournament_type = choices.read_choice(request.data, 'tournament_type')
            start_date_and_time = tin.read_column(request.data, 'start_date_and_time')
            end_date_and_time = tin.read_column(request.data, 'end_date_and_time')
            # When entries open and close. The wizard has sent these under
            # these names since it was written and there was nowhere to put
            # them, so they were read and thrown away on every save.
            registration_opens_at = tin.read_column(request.data, 'reg_start_date_and_time',
                                                    column='registration_opens_at')
            registration_closes_at = tin.read_column(request.data, 'reg_end_date_and_time',
                                                     column='registration_closes_at')
            tournament_location = tin.read_column(request.data, 'tournament_location')
            virtual_link = tin.read_column(request.data, 'virtual_link')
            # Multipart sends "false" as text, which bool() and a bare `if` both
            # read as true, hiding the venue of every tournament made that way.
            hide_location = inputs.read_bool(request.data, 'hide_location')
            tournament_visibility = tin.read_column(request.data, 'tournament_visibility')
            entry_type = inputs.read_text(request.data, 'entry_type', max_length=5)
            entry_fee_price = (Decimal('0') if entry_type == 'Free'
                               else tin.read_number(request.data, 'entry_fee_price', default=Decimal('0')))
            tournament_logo = request.FILES.get('tournament_logo')
            tournament_banner = request.FILES.get('tournament_banner')
            rules_document = request.FILES.get('rules_document')
            refused = uploads.files_refusal(request, ('tournament_logo', 'tournament_banner', 'sponsor_logos'))
            if refused:
                return refused
            refused = uploads.files_refusal(request, 'rules_document', kinds=('pdf', 'document'), max_bytes=12 * 1024 * 1024)
            if refused:
                return refused
            tournament_access = choices.read_choice(request.data, 'tournament_access')
            min_number_of_participants = choices.read_places(request.data, 'min_number_of_participants')
            max_number_of_participants = choices.read_places(request.data, 'max_number_of_participants')
            bracket_type = normalize_bracket_type(inputs.read_text(request.data, 'bracket_type', max_length=50) or None)
            tournament_rules = tin.read_column(request.data, 'tournament_rules')
            # Wizard sends 'winner-takes-all' (hyphen); model choice is
            # 'winner_takes_all' - normalize so the prize branch + stored value match.
            prize_type = inputs.read_text(request.data, 'prize_type', max_length=30,
                                          default='no_prize').replace('-', '_')

            # Which currency the organiser is thinking in, and the pool they
            # announced in it. Both are kept; the coins are what pay out.
            prize_currency = inputs.read_text(request.data, 'prize_currency', max_length=3,
                                              default='VC').upper()
            if prize_currency not in CURRENCIES:
                prize_currency = 'VC'
            announced_total, ok = _typed_amount(request.data.get('prize_pool_total'))
            if not ok:
                return _prize_error('PRIZE_NOT_A_NUMBER', 'prize_pool_total',
                                    'The prize has to be a number.')
            # Read before anything is created: a refusal returned inside the
            # atomic block below commits, and would leave a tournament behind
            # with no prizes.
            prize_rows, winner_amount, winner_coins = [], None, None
            if prize_type == 'distributed':
                prize_rows, prize_error = _prize_rows(request.data.get('prize_data'), prize_currency)
                if prize_error is not None:
                    return prize_error
            elif prize_type == 'winner_takes_all':
                winner_amount, winner_coins, prize_error = _winner_prize(
                    request.data.get('winner_prize', request.data.get('total_prize', 0)),
                    prize_currency)
                if prize_error is not None:
                    return prize_error
            # Locked CEO decision 2026-05-26: organizer picks how scores get confirmed.
            score_confirmation_mode = inputs.read_text(request.data, 'score_confirmation_mode',
                                                       max_length=30, default='both_players_confirm')
            valid_modes = {'organizer_only', 'both_players_confirm', 'screenshot_required'}
            if score_confirmation_mode not in valid_modes:
                score_confirmation_mode = 'both_players_confirm'
            is_draft_bool = inputs.read_bool(request.data, 'is_draft', default=True)
            chosen = {'tournament_type': tournament_type, 'tournament_access': tournament_access}
            unmade = _unmade_choices(chosen.get)
            if unmade and not is_draft_bool:
                return _choices_refusal(unmade)
            if 'entry_type' in request.data and not entry_type and not is_draft_bool:
                raise choices.Refused('ENTRY_FEE_CHOICE_REQUIRED',
                                      'Choose whether entry is free or paid.', field='entry_type')
            entry_type = entry_type or ''
            team_size = (1 if tournament_access == 'individual' else choices.read_team_size(
                request.data, publishing=not is_draft_bool and choices.takes_teams(tournament_access)))
            answers = choices.read_answers(request.data) or {}

            # The organiser settings that decide who may enter, how the draw is
            # made and whether there is a check-in window. The wizard sends them
            # as one JSON object, and clean() is what makes it safe to store:
            # unknown keys dropped, numbers clamped, every key present.
            raw_options = request.data.get('options')
            if isinstance(raw_options, str):
                inputs.read_text(request.data, 'options', max_length=inputs.LONGEST_TEXT)
                try:
                    raw_options = json.loads(raw_options) if raw_options.strip() else {}
                except (json.JSONDecodeError, ValueError):
                    raw_options = {}
            cleaned_options = tournament_options.clean(raw_options)


            # Sponsor data - the create wizard sends these as JSON-stringified
            # arrays in multipart FormData; sponsor logos are not uploaded yet.
            sponsor_names = _parse_sponsor_list(request.data, 'sponsor_names')
            sponsor_types = _parse_sponsor_list(request.data, 'sponsor_types')
            sponsor_usernames = _parse_sponsor_list(request.data, 'sponsor_usernames')
            logo_for = _logos_by_sponsor(request)

            # Social Links
            social_links = {
                key: tin.read_column(request.data, key)
                for key in ('facebook_link', 'twitter_link', 'instagram_link', 'youtube_link',
                            'twitch_link', 'kick_link', 'tiktok_link', 'bigolive_link')
            }

            # The wizard knows the game's id as well as its title, and sends
            # both. Only the title was read, so the id travelled on every
            # create and was thrown away - and matching on a typed name is the
            # weaker of the two, because a game renamed in the catalogue
            # between the organiser opening the wizard and pressing Create
            # then fails on a name that was correct when they chose it.
            #
            # The id wins when it names a real game. A stale or wrong id falls
            # through to the title rather than refusing, because the title is
            # what the organiser actually saw and chose.
            game_id = _lenient_id(request.data, 'game_id')
            if game_id:
                by_id = Games.objects.filter(game_id=game_id).first()
                if by_id is not None:
                    game = by_id

            # A missing game was a 500 reading "'NoneType' object has no
            # attribute 'title'", which tells the organiser nothing and tells
            # whoever reads the log almost as little.
            # A draft needs a name and nothing else (inbox 720, K150).
            if not game and not is_draft_bool:
                return Response(
                    {'code': 'GAME_REQUIRED', 'status': 'error',
                     'message': 'Choose the game this tournament is played on.'},
                    status=status.HTTP_400_BAD_REQUEST)
            try:
                # Matched as written, ignoring case. `.title()` used to be
                # applied first, which turns "EA FC 25" into "Ea Fc 25" and
                # "PUBG Mobile" into "Pubg Mobile" - so a tournament could not
                # be created on most of the games in the catalogue, and the
                # error blamed the organiser for naming a game that was there
                # all along.
                if game and not isinstance(game, Games):
                    game = Games.objects.get(game_title__iexact=str(game).strip())
            except Games.DoesNotExist:
                return Response(
                    {'code': 'GAME_NOT_FOUND', 'status': 'error',
                     'message': 'There is no game called %s.' % game},
                    status=status.HTTP_400_BAD_REQUEST)

            # A published tournament needs both dates; a draft may have neither.
            if not is_draft_bool and not (start_date_and_time and end_date_and_time):
                return Response(
                    {'code': 'DATES_REQUIRED', 'status': 'error', 'data': {},
                     'field': 'start_date_and_time' if not start_date_and_time else 'end_date_and_time',
                     'message': 'Set when the tournament starts and ends before publishing.'},
                    status=status.HTTP_400_BAD_REQUEST)
            if start_date_and_time and end_date_and_time and start_date_and_time >= end_date_and_time:
                raise ValueError("Start date and time must be before end date and time.")


            creator = Users.objects.filter(login_session_token=login_session_token).first()
            if creator is None:
                return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
            if creator.login_session_created_at is None or timezone.now() - creator.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
                return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=401)


            # Which edition of that game the bracket is played on. Ignored when
            # it belongs to a different game, because that pairing is somebody's
            # stale form rather than an instruction.
            series = None
            series_id = _lenient_id(request.data, 'series_id')
            if series_id and game is not None:
                from vent_auth.models import GameSeries

                series = GameSeries.objects.filter(series_id=series_id, game=game).first()

            # Whose name this runs in. `tournament_organization` existed from
            # the beginning and nothing could ever set it, so following an
            # organisation showed an empty feed for everybody: 0 of 10
            # tournaments and 0 of 5 events carried one.
            organization, org_error = org_link.resolve(
                inputs.read_text(request.data, 'organization', max_length=200)
                or inputs.read_text(request.data, 'tournament_organization', max_length=200),
                creator, area=OrgMember.SCOPE_TOURNAMENTS)
            if org_error == 'ORG_NOT_FOUND':
                return Response({'status': 'error', 'code': 'ORG_NOT_FOUND',
                                 'message': 'That organization does not exist.',
                                 'data': {}}, status=status.HTTP_400_BAD_REQUEST)
            if org_error == 'ORG_NOT_YOURS':
                return Response({'status': 'error', 'code': 'ORG_NOT_YOURS',
                                 'message': "You cannot run a tournament in "
                                            "that organization's name.",
                                 'data': {}}, status=status.HTTP_403_FORBIDDEN)

            # Game settings and helpers from the wizard (B5), checked before
            # anything is written.
            from . import wizard_extras
            try:
                extras = wizard_extras.read(request.data, organiser_id=creator.user_id)
            except wizard_extras.ExtrasError as err:
                return err.response()

            # Create Tournament
            tournament = Tournament.objects.create(
                tournament_title=tournament_title,
                tournament_creator=creator,
                tournament_organization=organization,
                tournament_game=game,
                tournament_series=series,
                game_mode=game_mode,
                tournament_logo=tournament_logo,
                tournament_banner=tournament_banner,
                tournament_description=tournament_description,
                tournament_rules=tournament_rules,
                rules_document=rules_document,
                start_date_and_time=start_date_and_time,
                end_date_and_time=end_date_and_time,
                registration_opens_at=registration_opens_at,
                registration_closes_at=registration_closes_at,
                tournament_visibility=(tournament_visibility or
                                       Tournament._meta.get_field('tournament_visibility').get_default() or ''),
                tournament_type=tournament_type,
                tournament_location=None if hide_location else tournament_location,
                virtual_link=virtual_link,
                team_size=team_size,
                player_size=max_number_of_participants,
                min_number_of_teams=(min_number_of_participants
                                     or choices.format_minimum(bracket_type)[0]),
                max_number_of_teams=max_number_of_participants,
                wizard_answers=answers,
                bracket_type=bracket_type,
                tournament_access=tournament_access,
                entry_fee=entry_type,
                entry_fee_price=entry_fee_price,
                is_draft=is_draft_bool,
                score_confirmation_mode=score_confirmation_mode,
                status='draft' if is_draft_bool else 'published',
                prize_type=prize_type,
                prize_currency=prize_currency,
                prize_pool_total=announced_total or None,
                prize_pool_total_vc=to_coins(announced_total, prize_currency) or None,
                options=cleaned_options,
                **social_links
            )
            if not is_draft_bool:
                choices.check_capacity(tournament)
                choices.link_chosen_event(tournament, creator)

            # How the table is scored, when this is a league.
            #
            # Set here rather than left to a second call, because a tournament
            # created without a LeagueRules row generates a plain round robin:
            # the seat count lives on that row, so a wizard that creates the
            # tournament and then fails to save the rules leaves a league with
            # no matches inside its fixtures, and no sign of why.
            if _wants_league(bracket_type):
                LeagueRules.objects.update_or_create(
                    tournament=tournament,
                    defaults=_league_settings(request.data, team_size),
                )

            # Create prize distributions if applicable
            if prize_type == 'distributed':
                for row in prize_rows:
                    TournamentPrizeDistribution.objects.create(tournament=tournament, **row)
            elif prize_type == 'winner_takes_all':
                TournamentPrizeDistribution.objects.create(
                    tournament=tournament,
                    position=1,
                    prize=winner_coins,
                    amount_original=winner_amount,
                    currency=prize_currency,
                    extras='Winner Takes All',
                )

            # Add sponsors. The wizard collects a name (required) plus an optional
            # username; type defaults to 'individual' (name-only). Only resolve a
            # linked entity when the type names one and the lookup succeeds - a
            # missing entity must not abort tournament creation.
            #
            # Logos arrive positionally, one entry per sponsor, and an empty slot
            # is sent as a zero-length blob so the indexes still line up with the
            # names. Storing one of those would give a sponsor a broken image, so
            # anything empty is treated as no logo at all.
            for index, raw_name in enumerate(sponsor_names):
                name = raw_name.strip() if isinstance(raw_name, str) else raw_name
                if not name:
                    continue
                s_type = sponsor_types[index] if index < len(sponsor_types) else ''
                s_type = (s_type or '').strip().lower() if isinstance(s_type, str) else ''
                username = sponsor_usernames[index] if index < len(sponsor_usernames) else ''
                username = username.strip() if isinstance(username, str) else ''
                logo = logo_for.get(index)
                if logo is not None and not getattr(logo, 'size', 0):
                    logo = None

                sponsor_instance = None
                if username and s_type in ('user', 'team', 'org'):
                    try:
                        if s_type == 'user':
                            sponsor_instance = Users.objects.get(username=username)
                        elif s_type == 'team':
                            sponsor_instance = Teams.objects.get(team_name=username)
                        else:
                            sponsor_instance = Organization.objects.get(org_name=username)
                    except (Users.DoesNotExist, Teams.DoesNotExist, Organization.DoesNotExist):
                        sponsor_instance = None  # keep as a name-only sponsor

                sponsor = Sponsors.objects.create(
                    name=name,
                    sponsor=sponsor_instance,
                    logo=logo,
                )
                tournament.sponsors.add(sponsor)

            wizard_extras.apply(tournament, creator, extras)

            return Response({"status": "success", "message": "Tournament created successfully",
                             "data": {"tournament_id": tournament.tournament_id,
                                      "slug": tournament.slug, "is_draft": is_draft_bool}},
                            status=status.HTTP_201_CREATED)

    except choices.Refused as e:
        return e.response()
    except ValueError as e:
        return bad_input(e)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)



# @api_view(["GET"])
# def get_all_tournaments(request):
#     # Featured Tournaments (most interacted)
#     featured_tournaments = Tournament.objects.order_by('-interaction_count')[:5]
#     # New Tournaments (recent ones)
#     new_tournaments = Tournament.objects.order_by('-start_date_and_time')[:5]
#     # All Tournaments grouped by game
#     all_tournaments = Tournament.objects.all()
#     tournaments_by_game = {}
#     for tournament in all_tournaments:
#         game = tournament.game if hasattr(tournament, 'game') else "Unknown Game"
#         if game not in tournaments_by_game:
#             tournaments_by_game[game] = []
#         tournaments_by_game[game].append(tournament)

#     # Sponsors Serializer
#     def get_sponsors_list(tournament):
#         return [
#             {
#                 "id": sponsor.id,
#                 "name": sponsor.name,
#                 "logo": sponsor.logo.url if sponsor.logo else None,
#                 "website": sponsor.website
#             }
#             for sponsor in tournament.sponsors.all()
#         ]

#     # Prize Distributions Serializer
#     def get_prize_list(tournament):
#         prize_distributions = TournamentPrizeDistribution.objects.filter(tournament=tournament)
#         return [
#             {
#                 "id": prize.id,
#                 "position": prize.position,
#                 "prize": str(prize.prize),
#                 "extras": prize.extras
#             }
#             for prize in prize_distributions
#         ]

#     # Matches Serializer
#     def get_match_list(tournament):
#         matches = Match.objects.filter(tournament=tournament)
#         return [
#             {
#                 "match_id": match.match_id,
#                 "match_check_in_time": str(match.match_check_in_time),
#                 "match_check_in_date": str(match.match_check_in_date),
#                 "match_check_in_started": match.match_check_in_started,
#                 "match_check_in_ended": match.match_check_in_ended
#             }
#             for match in matches
#         ]

#     # Registered Teams Serializer
#     def get_registered_teams_list(tournament):
#         registered_teams = RegisteredTeams.objects.filter(tournament_id=tournament)
#         return [
#             {
#                 "team_id": team.team_id.team_id
#             }
#             for team in registered_teams
#         ]

#     # Serialize Tournaments
#     def serialize_tournaments(tournament):
#         return {
#             "tournament_id": tournament.tournament_id,
#             "tournament_title": tournament.tournament_title,
#             "tournament_logo": tournament.tournament_logo.url if tournament.tournament_logo else None,
#             "tournament_banner": tournament.tournament_banner.url if tournament.tournament_banner else None,
#             "tournament_description": tournament.tournament_description,
#             "tournament_rules": tournament.tournament_rules,
#             "bracket_type": tournament.bracket_type,
#             "start_date_and_time": tournament.start_date_and_time,
#             "end_date_and_time": tournament.end_date_and_time,
#             "tournament_visibility": tournament.tournament_visibility,
#             "tournament_type": tournament.tournament_type,
#             "tournament_location": tournament.tournament_location,
#             "player_size": tournament.player_size,
#             "max_number_of_teams": tournament.max_number_of_teams,
#             "min_number_of_teams": tournament.min_number_of_teams,
#             "tournament_access": tournament.tournament_access,
#             "entry_fee": tournament.entry_fee,
#             "entry_fee_price": str(tournament.entry_fee_price),
#             "facebook_link": tournament.facebook_link,
#             "twitter_link": tournament.twitter_link,
#             "instagram_link": tournament.instagram_link,
#             "youtube_link": tournament.youtube_link,
#             "twitch_link": tournament.twitch_link,
#             "kick_link": tournament.kick_link,
#             "sponsors": get_sponsors_list(tournament),
#             "prize_distributions": get_prize_list(tournament),
#             "matches": get_match_list(tournament),
#             "registered_teams": get_registered_teams_list(tournament),
#         }

#     # Serialize Featured Tournaments
#     featured = [serialize_tournaments(tournament) for tournament in featured_tournaments]
#     # Serialize New Tournaments
#     new = [serialize_tournaments(tournament) for tournament in new_tournaments]
#     # Serialize Tournaments by Game
#     games = {
#         game: [serialize_tournaments(tournament) for tournament in tournaments]
#         for game, tournaments in tournaments_by_game.items()
#     }

#     return Response({
#         "status": "success",
#         "data": {
#             "featured": featured,
#             "new": new,
#             "by_game": games
#         }
#     }, status=status.HTTP_200_OK)


# A tournament set to `private` is, in the organizer's own words on the creation
# wizard, "hidden from the public and available to only users with a link". The
# listing endpoints filtered on is_draft alone, so every private tournament was
# published on the front page. Direct links still resolve - that is the point of
# the setting - but nothing here puts one in front of somebody who was not sent
# it. `protected` stays listed on purpose: it restricts registration, not
# discovery.
PUBLICLY_LISTED = {'is_draft': False, 'tournament_visibility__in': ['public', 'protected']}


def _check_in_summary(tournament):
    """The check-in window as the detail page needs it, or None when unused."""
    window = tournament_options.check_in_state(tournament, timezone.now())
    if window is None:
        return None
    return {
        'required': True,
        'opens_at': window['opens_at'],
        'closes_at': window['closes_at'],
        'open_now': window['open_now'],
        'closed': window['closed'],
        'closed_by_organiser': window['closed_by_organiser'],
        'forfeit_without_check_in': window['forfeit_without_check_in'],
        'refund_no_shows': window['refund_no_shows'],
        # On, and somebody has paid on the promise of it: the wizard shows the
        # switch held on rather than letting it look movable (the save would
        # keep it on anyway, see options.keep_refund_promise).
        'refund_no_shows_locked': bool(
            window['refund_no_shows']
            and tournament.registrations.filter(entry_fee_paid=True).exists()),
        'checked_in_count': tournament.registrations.filter(
            status__in=('pending', 'confirmed'), checked_in_at__isnull=False,
        ).count(),
    }


def _may_read_draft(request, tournament):
    """Who may read a tournament that is still a draft: whoever is on its
    staff (`access.is_staff`: its creator, a helper, an admin who may run it).
    A helper is told to open the console the day they are added, draft or not.
    Everybody else is told it does not exist. One rule
    for every read: the participants and bracket answers kept a flat
    `is_draft` check of their own and refused the creator too, so the console's
    bracket tools read "could not be loaded" on every draft (live walk,
    24 October 2026)."""
    from . import access
    viewer = _actor_from_request(request)[0]
    return access.is_staff(viewer, tournament) or _may_override(viewer)


@api_view(["GET"])
def get_all_tournaments(request):
    # Featured Tournaments (most interacted)
    featured_tournaments = Tournament.objects.filter(**PUBLICLY_LISTED).order_by('-interaction_count')[:5]
    
    # New Tournaments (recent ones)
    new_tournaments = Tournament.objects.filter(**PUBLICLY_LISTED).order_by('-start_date_and_time')[:5]
    
    # All Tournaments grouped by game
    all_tournaments = Tournament.objects.filter(**PUBLICLY_LISTED).select_related('tournament_game')
    tournaments_by_game = {}

    for tournament in all_tournaments:
        game_name = tournament.tournament_game.game_title if tournament.tournament_game else "Unknown Game"
        if game_name not in tournaments_by_game:
            tournaments_by_game[game_name] = []
        tournaments_by_game[game_name].append(tournament)

    # Sponsors Serializer
    def get_sponsors_list(tournament):
        return [
            {
                "id": sponsor.sponsor_id,
                "name": sponsor.name,
                "logo": sponsor.logo.url if sponsor.logo else None,
                "website": sponsor.website
            }
            for sponsor in tournament.sponsors.all()
        ]

    # Prize Distributions Serializer
    def get_prize_list(tournament):
        prize_distributions = TournamentPrizeDistribution.objects.filter(tournament=tournament)
        return [prize_row(prize) for prize in prize_distributions]

    # Matches Serializer
    def get_match_list(tournament):
        matches = Match.objects.filter(tournament=tournament)
        return [
            {
                "match_id": match.match_id,
                "match_check_in_time": str(match.match_check_in_time),
                "match_check_in_date": str(match.match_check_in_date),
                "match_check_in_started": match.match_check_in_started,
                "match_check_in_ended": match.match_check_in_ended
            }
            for match in matches
        ]

    # Registered Teams Serializer
    def get_registered_teams_list(tournament):
        registered_teams = RegisteredTeams.objects.filter(tournament_id=tournament)
        return [
            {
                "team_id": team.team_id.team_id
            }
            for team in registered_teams
        ]

    # Counts + prize pools for every tournament on this page, in bulk.
    every = list(featured_tournaments) + list(new_tournaments) + list(all_tournaments)
    confirmed_counts, prize_pools = _card_lookups(every)

    # Serialize Tournament - card contract first (what the listing renders),
    # then the legacy detail-ish extras this endpoint has always returned.
    def serialize_tournaments(tournament):
        card = serialize_tournament_card(
            tournament,
            confirmed_count=confirmed_counts.get(tournament.tournament_id, 0),
            prize_pool=prize_pools.get(tournament.tournament_id, 0),
        )
        card.update({
            "tournament_rules": tournament.tournament_rules,
            "rules_document": tournament.rules_document.url if tournament.rules_document else None,
            "facebook_link": tournament.facebook_link,
            "twitter_link": tournament.twitter_link,
            "instagram_link": tournament.instagram_link,
            "youtube_link": tournament.youtube_link,
            "twitch_link": tournament.twitch_link,
            "kick_link": tournament.kick_link,
            "sponsors": get_sponsors_list(tournament),
            "prize_distributions": get_prize_list(tournament),
            "matches": get_match_list(tournament),
            "registered_teams": get_registered_teams_list(tournament),
        })
        return card

    # Serialize Featured Tournaments
    featured = [serialize_tournaments(tournament) for tournament in featured_tournaments]

    # Serialize New Tournaments
    new = [serialize_tournaments(tournament) for tournament in new_tournaments]

    # Serialize Tournaments by Game
    games = {
        game: [serialize_tournaments(tournament) for tournament in tournaments]
        for game, tournaments in tournaments_by_game.items()
    }

    return Response({
        "status": "success",
        "data": {
            "featured": featured,
            "new": new,
            "by_game": games
        }
    }, status=status.HTTP_200_OK)


@api_view(["GET"])
def view_tournament(request, tournament_id):
    try:
        # The address may be an id or a slug, so a link carrying the name and a
        # link somebody bookmarked last month both resolve.
        from vent_auth.slugs import resolve_or_redirect

        tournament, moved_to = resolve_or_redirect(
            tournament_id, entity_type='tournament',
            id_field='tournament_id', model=Tournament,
        )
        if moved_to:
            # This tournament was renamed. Say where it lives now rather than
            # 404ing a link somebody shared before the rename.
            return Response({
                'status': 'moved',
                'code': 'SLUG_CHANGED',
                'message': 'This tournament has been renamed.',
                'data': {'slug': moved_to, 'url': f'/tournaments/{moved_to}'},
            }, status=status.HTTP_200_OK)
        if tournament is None:
            raise Tournament.DoesNotExist

        # A draft is an unpublished plan: half-written rules, a prize pool the
        # organizer is still arguing about, a date that will move. It was
        # readable by anybody who tried the id. Only its creator sees it until
        # it is published.
        # An admin who may edit a tournament has to be able to read it first,
        # or the console's Edit control opens a blank form over a real draft.
        if tournament.is_draft and not _may_read_draft(request, tournament):
            return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'},
                            status=status.HTTP_404_NOT_FOUND)

        # Increase interaction count
        tournament.interaction_count += 1
        tournament.save(update_fields=['interaction_count'])

        # Sponsors
        sponsors = tournament.sponsors.all()
        sponsors_list = [_sponsor_row(sponsor) for sponsor in sponsors]

        # Prize Distributions
        prize_distributions = TournamentPrizeDistribution.objects.filter(tournament=tournament)
        prize_list = [prize_row(prize) for prize in prize_distributions]

        # Matches
        matches = Match.objects.filter(tournament=tournament)
        match_list = [
            {
                "match_id": match.match_id,
                "match_check_in_time": str(match.match_check_in_time),
                "match_check_in_date": str(match.match_check_in_date),
                "match_check_in_started": match.match_check_in_started,
                "match_check_in_ended": match.match_check_in_ended
            }
            for match in matches
        ]

        # Registered Teams
        registered_teams = RegisteredTeams.objects.filter(tournament_id=tournament)
        teams_list = [
            {
                "team_id": team.team_id.team_id
            }
            for team in registered_teams
        ]

        # Fields the detail UI reads (status / organizer / prize pool / slots / format).
        prize_pool_total = sum(int(p.prize) for p in prize_distributions) if prize_distributions else 0
        confirmed_count = TournamentRegistration.objects.filter(tournament=tournament, status='confirmed').count()
        creator = tournament.tournament_creator
        # The SAME person shape every other surface uses, rather than a
        # hand-built dict with three of its keys.
        #
        # This one carried user_id, username and full_name and nothing else,
        # so the organiser panel had no picture to draw and fell back to an
        # initial in a circle, and the founder badge could not appear because
        # nothing said whether to show it. Both are the same fault: a second
        # description of a person that quietly lacks half the fields.
        #
        # `_person` is where that shape lives, and its own comment records the
        # last time this happened - the badge showed on a profile and nowhere
        # else for exactly this reason.
        from vent_auth.views_community import _person
        creator_obj = _person(request, creator) if creator else None

        # Whose name this tournament runs in.
        #
        # `tournament_organization` has been on the model and accepted by both
        # the create and the edit endpoint the whole time, and no payload ever
        # said what it was set to, so no screen could show it and the edit
        # screen had nothing to fill a picker from. Same gap the event side had
        # until 4 September. CEO: "how to add events or tournaments to an
        # organization? i dont see that path".
        org = tournament.tournament_organization
        organization = {
            'id': org.org_id,
            'name': org.org_name,
            'slug': getattr(org, 'slug', '') or '',
        } if org else None

        # Build the response
        data = {
            # Card-contract aliases so every surface (detail, manage, organizer
            # tools) reads the same key names as the listing cards.
            "id": tournament.tournament_id,
            "name": tournament.tournament_title,
            "title": tournament.tournament_title,
            "organization": organization,
            "start_date": tournament.start_date_and_time,
            "end_date": tournament.end_date_and_time,
            "banner": tournament.tournament_banner.url if tournament.tournament_banner else None,
            "logo": tournament.tournament_logo.url if tournament.tournament_logo else None,
            "participant_type": "team" if (tournament.tournament_access or '').lower().startswith("team") else "individual",
            "tournament_id": tournament.tournament_id,
            "tournament_title": tournament.tournament_title,
            "rating": reviews.rating_of('tournament', tournament),
            "game": tournament.tournament_game.game_title if tournament.tournament_game else None,
            "game_mode": tournament.game_mode,
            "status": tournament.status,
            "is_draft": tournament.is_draft,
            "format": tournament.bracket_type,
            "slug": tournament.slug,
            # A drawn bracket holds the format; the edit screen says so.
            "bracket_drawn": tournament.is_drawn,
            "score_confirmation_mode": tournament.score_confirmation_mode,
            "approve_registrations": tournament.approve_registrations,
            "prize_type": tournament.prize_type,
            "prize_currency": tournament.prize_currency or 'VC',
            "prize_pool_total": str(tournament.prize_pool_total) if tournament.prize_pool_total else None,
            "prize_pool_total_vc": str(tournament.prize_pool_total_vc) if tournament.prize_pool_total_vc else None,
            "prize_pool": prize_pool_total,
            "prize": _prize_for(tournament, prize_pool_total, list(prize_distributions)),
            "max_participants": tournament.max_number_of_teams or tournament.player_size,
            "current_participants": confirmed_count,
            # What the organiser configured, so the page can show the rules it
            # will be held to rather than discovering them at registration.
            "options": tournament_options.clean(tournament.options),
            "check_in": _check_in_summary(tournament),
            # How the table is scored, from LeagueRules, the row the table
            # reads. The draft wizard fell back to 3 / 1 / 0 without it, and
            # saving a draft wrote those back over the organiser's own points.
            "league": _league_payload(tournament),
            "tournament_creator": creator_obj,
            "prize_distribution": prize_list,
            "tournament_logo": tournament.tournament_logo.url if tournament.tournament_logo else None,
            "tournament_banner": tournament.tournament_banner.url if tournament.tournament_banner else None,
            "tournament_description": tournament.tournament_description,
            "tournament_rules": tournament.tournament_rules,
            "welcome_message": tournament.welcome_message or "",
            "rules_document": tournament.rules_document.url if tournament.rules_document else None,
            "bracket_type": tournament.bracket_type,
            "format_label": bracket_label(tournament.bracket_type),
            # A tournament that runs in stages is not its bracket_type: the
            # overview said "Round robin" for groups into a playoff. The plan
            # travels with the record, so every screen can name it.
            "stages": [
                {"label": st.label, "format": st.format,
                 "format_label": bracket_label(st.format), "status": st.status,
                 # Which shape a custom bracket was drawn from (P3 W2):
                 # "Compass draw" rather than "Custom bracket".
                 "preset": (st.settings or {}).get('preset') or None,
                 # What the explainer needs: scored by time, a tie rule, McMahon.
                 "settings": stage_settings.public_rules(st.settings)}
                for st in tournament.stages.all()
            ],
            "start_date_and_time": tournament.start_date_and_time,
            "end_date_and_time": tournament.end_date_and_time,
            # When entries open and close, and which edition it is played on.
            # Returned under the names the create wizard sends as well, so
            # re-opening a draft refills what the organiser typed instead of
            # asking for it again.
            "registration_opens_at": tournament.registration_opens_at,
            "registration_closes_at": tournament.registration_closes_at,
            "reg_start_date_and_time": tournament.registration_opens_at,
            "reg_end_date_and_time": tournament.registration_closes_at,
            "series_id": tournament.tournament_series_id,
            "series_name": (tournament.tournament_series.name
                            if tournament.tournament_series_id else None),
            "tournament_visibility": tournament.tournament_visibility,
            "tournament_type": tournament.tournament_type,
            "tournament_location": tournament.tournament_location,
            "player_size": tournament.player_size,
            "max_number_of_teams": tournament.max_number_of_teams,
            "min_number_of_teams": tournament.min_number_of_teams,
            "tournament_access": tournament.tournament_access,
            "entry_fee": tournament.entry_fee,
            "entry_fee_price": str(tournament.entry_fee_price),
            "facebook_link": tournament.facebook_link,
            "twitter_link": tournament.twitter_link,
            "instagram_link": tournament.instagram_link,
            "youtube_link": tournament.youtube_link,
            "twitch_link": tournament.twitch_link,
            "kick_link": tournament.kick_link,
            "sponsors": sponsors_list,
            "prize_distributions": prize_list,
            "team_size": tournament.team_size,
            "virtual_link": tournament.virtual_link,
            "tiktok_link": tournament.tiktok_link,
            "bigolive_link": tournament.bigolive_link,
            "winner_prize": _winner_figure(tournament, prize_distributions),
            "matches": match_list,
            "registered_teams": teams_list,
            "interaction_count": tournament.interaction_count,  # Include updated interaction count
            # Whether there is a run of show anybody may open from this page.
            # The event payload carries the same field, decided the same way,
            # so the two pages cannot disagree about whether one exists.
            "has_run_of_show": _has_public_run_sheet(tournament),
        }

        # Tournaments can run inside an event. When they do, the page carries the
        # event's branding back, and with shared ticketing the viewer's ticket
        # pays their entry fee.
        from vent_event.ledger import quote_entry
        from vent_event.views_linking import (entry_is_covered, entry_requires_ticket,
                                              event_brand, _viewer)
        viewer = _viewer(request)

        # The organiser's game settings (B5): what players see, or every one
        # for whoever sets the structure (the draft wizard reads them back).
        from . import game_settings as game_settings_rules
        from .access import may as may_do
        data["game_settings"] = game_settings_rules.for_tournament(
            tournament, everyone=not (viewer and may_do(viewer, tournament, 'structure')))
        # How long a half is, read from those settings, and whether the game is
        # football: the settings screen offers the auto-confirm counted in
        # halves and says how many minutes that is (inbox 652).
        from vent_auth.game_modes import is_football, kind_of_game
        data["half_minutes"] = game_settings_rules.half_minutes_of(tournament)
        data["football"] = is_football(getattr(tournament.tournament_game, 'game_title', ''))
        data["game_kind"] = kind_of_game(getattr(tournament.tournament_game, 'game_title', ''))

        # Whether this viewer already holds a place, so the page can stop
        # offering a Register button the API would refuse.
        if viewer:
            # A club or squad member is in too, not the captain alone (K49).
            from .access import place_ended, places_of
            from .services.wallet import coins_back
            data["is_registered"] = places_of(viewer, tournament).exclude(
                status__in=('withdrawn', 'declined')).exists()
            data["place_ended"] = place_ended(viewer, tournament)
            # What came back to them, so the page that says no also says that.
            data["place_refund_vc"] = (
                coins_back(viewer, tournament) if data["place_ended"] == 'not_accepted' else 0)
        else:
            data["is_registered"] = False
            data["place_ended"] = None
            data["place_refund_vc"] = 0

        # The "You're in" panel (inbox 663): the welcome, for somebody whose
        # place is CONFIRMED. A waiting entrant is registered but not in yet.
        data["my_welcome"] = None
        if viewer:
            confirmed = TournamentRegistration.objects.filter(
                Q(tournament=tournament, status='confirmed')
                & (Q(user=viewer) | Q(team__team_owner=viewer))
            ).exists()
            if confirmed:
                # The organiser's own words only: the page's top box
                # already says "You are in" and when it starts.
                data["my_welcome"] = (tournament.welcome_message or '').strip() or None

        # Whether the EAFC lineups are in use here ('off', 'open', 'closed',
        # 'not_yet'), so the page can send a registered player to build theirs.
        # Nothing linked a player to the picker until 16 October 2026.
        try:
            from vent_cards import windows as lineup_windows
            data["lineups"] = lineup_windows.window_for(tournament).state
        except Exception:                                         # noqa: BLE001
            data["lineups"] = 'off'

        # What the wizard asked, for the people who can edit it and nobody else.
        if runs_it(_actor_from_request(request)[0], tournament) or _may_override(_actor_from_request(request)[0]):
            data["wizard_answers"] = tournament.wizard_answers or {}

        covered, link = entry_is_covered(viewer, tournament)
        if link:
            data["event"] = event_brand(request, link.event)
            data["shared_ticketing"] = link.shared_ticketing
        else:
            data["event"] = None
            data["shared_ticketing"] = False
        data["entry_covered_by_ticket"] = covered
        # A ticket is the only way in, and what a player pays on top when the
        # organiser put the service fee on them: both said before Register.
        data["entry_needs_ticket"] = entry_requires_ticket(tournament)[0]
        data["entry_service_fee_vc"] = quote_entry(tournament)["buyer_fee_vc"]

        return Response({"status": "success", "data": data}, status=status.HTTP_200_OK)

    except Tournament.DoesNotExist:
        return Response({ 'code': 'TOURNAMENT_NOT_FOUND',"status": "error", "message": "Tournament not found"}, status=status.HTTP_404_NOT_FOUND)


@api_view(["GET"])
def view_user_drafted_tournaments(request):
    try:
        with transaction.atomic():
            # Step 1: Get Authorization token
            session_header = request.headers.get("Authorization")
            if not session_header:
                return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED',"status": "error", "message": "Authorization header is required"}, status=status.HTTP_401_UNAUTHORIZED)
            
            if not session_header.startswith("Bearer "):
                return Response({ 'code': 'INVALID_TOKEN_FORMAT',"status": "error", "message": "Invalid token format"}, status=status.HTTP_400_BAD_REQUEST)

            login_session_token = session_header.split(" ", 1)[1]

            # Step 2: Find the user by login_session_token
            try:
                user = Users.objects.get(login_session_token=login_session_token)
            except Users.DoesNotExist:
                return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN',"status": "error", "message": "Invalid or expired session token"}, status=status.HTTP_401_UNAUTHORIZED)

            # Step 3: Fetch user's draft tournaments
            tournaments = (
                Tournament.objects
                .filter(tournament_creator=user, is_draft=True)
                .select_related("tournament_game", "tournament_organization")
                .prefetch_related("sponsors", "prize_distributions")
                .order_by("-start_date_and_time")
            )

            # Step 4: Serializers for nested objects
            def serialize_sponsors(t):
                return [
                    {
                        "id": s.sponsor_id,
                        "name": s.name,
                        "logo": s.logo.url if s.logo else None,
                        "website": s.website
                    }
                    for s in t.sponsors.all()
                ]

            def serialize_prizes(t):
                return [
                    {
                        "id": p.id,
                        "position": p.position,
                        "prize": str(p.prize),
                        "extras": p.extras
                    }
                    for p in t.prize_distributions.all()
                ]

            # Step 5: Main Tournament Serializer
            def serialize_tournament(t):
                return {
                    # Card contract first (drafts render in the same cards as
                    # published tournaments), then the draft-specific extras.
                    **serialize_tournament_card(t),
                    "tournament_id": t.tournament_id,
                    "tournament_title": t.tournament_title,
                    # A draft can be saved before its game is chosen.
                    "tournament_game": t.tournament_game.game_title if t.tournament_game else None,
                    "game_mode": t.game_mode,
                    "tournament_logo": t.tournament_logo.url if t.tournament_logo else None,
                    "tournament_banner": t.tournament_banner.url if t.tournament_banner else None,
                    "tournament_description": t.tournament_description,
                    "tournament_rules": t.tournament_rules,
                    "rules_document": t.rules_document.url if t.rules_document else None,
                    "bracket_type": t.bracket_type,
                    "format_label": bracket_label(t.bracket_type),
                    "tournament_creator_id": t.tournament_creator.user_id,
                    "tournament_organization": t.tournament_organization.org_name if t.tournament_organization else None,
                    "start_date_and_time": t.start_date_and_time,
                    "end_date_and_time": t.end_date_and_time,
                    "tournament_visibility": t.tournament_visibility,
                    "tournament_type": t.tournament_type,
                    "tournament_location": t.tournament_location,
                    "virtual_link": t.virtual_link,
                    "team_size": t.team_size,
                    "player_size": t.player_size,
                    "min_number_of_teams": t.min_number_of_teams,
                    "max_number_of_teams": t.max_number_of_teams,
                    "prize_type": t.prize_type,
                    "tournament_access": t.tournament_access,
                    "entry_fee": t.entry_fee,
                    "entry_fee_price": str(t.entry_fee_price),
                    "facebook_link": t.facebook_link,
                    "twitter_link": t.twitter_link,
                    "instagram_link": t.instagram_link,
                    "youtube_link": t.youtube_link,
                    "twitch_link": t.twitch_link,
                    "kick_link": t.kick_link,
                    "tiktok_link": t.tiktok_link,
                    "bigolive_link": t.bigolive_link,
                    "interaction_count": t.interaction_count,
                    "is_draft": t.is_draft,
                    "missing": choices.missing_to_publish(t),
                    "sponsors": serialize_sponsors(t),
                    "prize_distributions": serialize_prizes(t),
                }

            serialized_data = [serialize_tournament(t)
                               for t in reviews.attach('tournament', tournaments)]

            return Response({"status": "success", "data": serialized_data}, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['GET'])
def get_tournament_participants(request, tournament_id):
    """GET /tournament/get-tournament-participants/{id}/ - registered participants tab."""
    try:
        tournament = lookup.find(tournament_id)
        if tournament is None or (tournament.is_draft and not _may_read_draft(request, tournament)):
            raise Http404('No such tournament.')

        registrations = (
            tournament.registrations
            .select_related('team', 'team__team_owner', 'user', 'squad')
            .order_by('seed', 'registered_at')
        )

        # Played / won counts for this tournament, so the participants table can
        # show a real record instead of a column that is 0% for everybody.
        played, won, drawn = {}, {}, {}
        finished = tournament.bracket_matches.filter(status='completed')
        for match in finished:
            if not (match.participant_1_id and match.participant_2_id):
                continue
            for reg_id in (match.participant_1_id, match.participant_2_id):
                played[reg_id] = played.get(reg_id, 0) + 1
                if match.winner_id is None:
                    # A group-stage draw. Counting it as a loss (played minus
                    # won) is how a drawn match turned into a defeat here.
                    drawn[reg_id] = drawn.get(reg_id, 0) + 1
            if match.winner_id:
                won[match.winner_id] = won.get(match.winner_id, 0) + 1

        def entrant(r):
            if r.squad_id:
                # A squad has neither a team nor a user, and this branch did
                # not exist, so one squad entry 500ed the whole tab.
                return {
                    'id': r.entrant_id,
                    # The name every screen shows, never the bare username.
                    'name': match_shape.names(r)[0],
                    'logo': None,
                    'captain': None,
                    'country': None,
                }
            if r.team:
                owner = r.team.team_owner
                return {
                    'id': r.team.team_id,
                    'name': r.team.team_name,
                    'logo': r.team.team_logo.url if r.team.team_logo else None,
                    'captain': owner.username if owner else None,
                    'country': None,
                }
            return {
                'id': r.user.user_id,
                'name': r.user.full_name or r.user.username,
                'username': r.user.username,
                'logo': None,
                'captain': r.user.username,
                'country': r.user.country or None,
            }

        data = []
        for index, r in enumerate(registrations, start=1):
            matches = played.get(r.id, 0)
            wins = won.get(r.id, 0)
            draws = drawn.get(r.id, 0)
            data.append({
                'registration_id': r.id,
                'type': 'squad' if r.squad_id else 'team' if r.team else 'individual',
                'seed': r.seed or index,
                'participant': entrant(r),
                'matches_played': matches,
                'wins': wins,
                'draws': draws,
                'losses': matches - wins - draws,
                'win_rate': round(wins * 100 / matches) if matches else None,
                'final_position': r.final_position,
                'status': r.status,
                'status_said': r.status_said,
                'entry_fee_paid': r.entry_fee_paid,
                'registered_at': r.registered_at,
            })

        return Response({
            'status': 'success',
            'data': {
                'tournament_id': tournament.tournament_id,
                'total': len(data),
                'participants': data,
            }
        }, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


def _side_name(reg):
    """What to call one side of a match in an announcement.

    A registration is a team OR a person, and an announcement that says
    "None 2 - 1 None" is worse than none at all.
    """
    if reg is None:
        return 'TBC'
    if getattr(reg, 'team_id', None):
        return reg.team.team_name
    if getattr(reg, 'user_id', None):
        return reg.user.full_name or reg.user.username
    return 'TBC'


@api_view(['POST'])
def update_bracket(request, tournament_id):
    """POST /tournament/update-bracket/{id}/ - organizer updates match score / advances bracket."""
    session_token = request.headers.get('Authorization')
    if not session_token or not session_token.startswith('Bearer '):
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

    login_session_token = session_token.split(' ', 1)[1]

    try:
        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=status.HTTP_401_UNAUTHORIZED)

        tournament = lookup.find(tournament_id)
        if tournament is None or tournament.is_draft:
            raise Http404('No such tournament.')

        # The organiser, a scorekeeper they named, or an admin overriding.
        # One question, asked in access.py, so the league fixture path and
        # this one cannot drift apart on who may enter a result.
        from .access import may_record_results
        if not may_record_results(user, tournament):
            return Response({ 'code': 'ONLY_ORGANIZER_CAN_UPDATE_BRACKETS','status': 'error', 'message': 'Only the tournament organizer or a scorekeeper can record a result'}, status=status.HTTP_403_FORBIDDEN)

        match_id = inputs.read_int(request.data, 'match_id', minimum=1)
        score_p1 = request.data.get('score_p1')
        score_p2 = request.data.get('score_p2')
        winner_registration_id = inputs.read_int(request.data, 'winner_registration_id', minimum=1)

        if not match_id or score_p1 is None or score_p2 is None:
            return Response(
                { 'code': 'MATCH_ID_SCORE_P','status': 'error', 'message': 'match_id, score_p1 and score_p2 are required'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        match = get_object_or_404(BracketMatch, id=match_id, tournament=tournament)

        # One rule for a result, the same at every door (results.py). The
        # winner used to be required here, so a group-stage draw could not be
        # recorded by the organiser either; it is now worked out from the score
        # and only needed where nothing on the scoreboard settles it.
        from . import results
        if (results.gating_disputes(match.disputes).exists()
                and results.only_reads(match, user)):
            return Response(
                {'code': 'OWN_DISPUTE', 'status': 'error', 'data': {},
                 'message': 'You play in this match, so somebody else has to settle it.'},
                status=status.HTTP_403_FORBIDDEN)
        try:
            with transaction.atomic():
                locked = BracketMatch.objects.select_for_update().get(pk=match.pk)
                # The half time recorded beside the result is written first, so
                # the one rule compares the two; a refusal undoes both.
                before = locked.half_time
                raw_half = request.data.get('half_time')
                half_given = raw_half not in (None, '')
                if half_given:
                    # Held, not written: nothing is saved or announced until
                    # the whole result is accepted.
                    locked.half_time = results.clean_half_times(locked, raw_half) or None
                decision = results.decide(
                    locked, score_p1, score_p2,
                    penalties_p1=request.data.get('penalties_p1'),
                    penalties_p2=request.data.get('penalties_p2'),
                    games=request.data.get('games'),
                    winner_id=winner_registration_id)
                standing = results.standing_against(
                    locked, decision, before)
                if standing and not inputs.read_bool(request.data, 'replace'):
                    # Two people entering the same match: the second one is
                    # told what is there, and changes it only on purpose.
                    return Response(
                        {'code': 'ALREADY_HAS_RESULT', 'status': 'error', 'data': standing,
                         'message': 'This match already has a result: %s. Say so if you mean to '
                                    'replace it.' % standing['result']},
                        status=status.HTTP_409_CONFLICT)
                if half_given:
                    locked.half_time = before
                    results.set_half_times(locked, raw_half, user, beside_result=True)
                match = results.apply(locked, decision, recorded_by=user)
        except results.ResultError as exc:
            return Response(
                {'code': exc.code, 'status': 'error',
                 'message': exc.message or 'That result cannot stand for this match.',
                 'data': {'field': exc.field}},
                status=status.HTTP_400_BAD_REQUEST)

        # Tell any Discord channel watching this tournament. One of the three
        # the CEO named on 7 September. Off-thread and swallowed, so Discord
        # being down cannot fail a score the organiser just recorded.
        try:
            from vent_auth.views_discord_webhooks import announce
            announce(
                tournament, 'bracket',
                'Result recorded',
                '%s %s - %s %s' % (
                    _side_name(match.participant_1), match.score_p1,
                    match.score_p2, _side_name(match.participant_2)),
                path='/tournaments/%s' % (tournament.slug or tournament.tournament_id),
                fields=[('Round', match.round_number, True),
                        ('Match', match.match_number, True)],
            )
        except Exception:                                       # noqa: BLE001
            logger.exception('discord bracket announce failed')

        return Response({'status': 'success', 'message': 'Match updated'}, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


def organizer_rows(tournaments, now=None, user=None):
    """The rows of a list of tournaments somebody runs, drafts included.

    One shape for every list of that kind: My tournaments, and an
    organisation's console (inbox 643, 10 December 2026). It is the public card
    plus what only the people running it need: how many have entered, open
    disputes, where it is in its life, and who made it, because an organisation
    with several managers asks "whose is this" before anything else.
    """
    from vent_auth.game_modes import kind_of_game

    from .production_access import may_run_production

    now = now or timezone.now()
    tournaments = list(tournaments)
    confirmed_counts, prize_pools = _card_lookups(tournaments)
    data = []
    for t in tournaments:
        # Same card contract as the public listing so /tournaments/my-tournaments
        # renders real names/games/prizes instead of "Untitled Tournament".
        row = serialize_tournament_card(
            t,
            confirmed_count=confirmed_counts.get(t.tournament_id, 0),
            prize_pool=prize_pools.get(t.tournament_id, 0),
        )
        row.update({
            # Whose name it runs in, a name as My events sends it.
            'organization': (t.tournament_organization.org_name
                             if t.tournament_organization_id else None),
            'registrations': t.registrations.count() if not t.is_draft else 0,
            'open_disputes': t.disputes.filter(status='open').count() if not t.is_draft else 0,
            'computed_status': (
                'draft' if t.is_draft else
                'upcoming' if not t.start_date_and_time or t.start_date_and_time > now else
                'live' if not t.end_date_and_time or t.end_date_and_time >= now else
                'ended'
            ),
            'created_by': t.tournament_creator.username if t.tournament_creator_id else None,
            # Which ready overlays fit it (inbox 725).
            'game_kind': kind_of_game(getattr(t.tournament_game, 'game_title', '')),
        })
        # Said here so no screen repeats the rule (production_access).
        if user is not None:
            row['may_run_production'] = may_run_production(user, t)
        data.append(row)
    return data


@api_view(['GET'])
def get_organizer_tournaments(request):
    """GET /tournament/get-organizer-tournaments/ - what this person runs, drafts included.

    Theirs, and every tournament of an organisation whose tournaments they run
    (inbox 645), as My events does. `role` says which: 'owner' or 'org'.
    """
    session_token = request.headers.get('Authorization')
    if not session_token or not session_token.startswith('Bearer '):
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

    login_session_token = session_token.split(' ', 1)[1]

    try:
        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=status.HTTP_401_UNAUTHORIZED)

        tournaments = list(
            Tournament.objects
            .filter(Q(tournament_creator=user)
                    | Q(tournament_organization_id__in=orgs_run_by(user)))
            .select_related('tournament_game', 'tournament_creator', 'tournament_organization')
            .order_by('-start_date_and_time')
        )
        data = organizer_rows(tournaments, user=user)
        for row, t in zip(data, tournaments):
            row['role'] = 'owner' if t.tournament_creator_id == user.user_id else 'org'

        return Response({'status': 'success', 'data': data}, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['GET'])
def get_helping_tournaments(request):
    """GET /tournament/get-helping-tournaments/ - tournaments this person helps run.

    Inbox 684 and 685 (11 December 2026): My tournaments listed only what the
    viewer created, so a helper with a TournamentStaff row had no way in but a
    pasted link. The rows are the organiser's own shape (`organizer_rows`) plus
    `role` ('staff') and the `permissions` the person holds there. Identity is
    the session token and nothing else; a tournament appears only through the
    viewer's own staff row, never one they made themselves (that list is
    `get_organizer_tournaments`, unchanged). A draft is listed too: they were
    told to open its console the day they were added.
    """
    session_token = request.headers.get('Authorization')
    if not session_token or not session_token.startswith('Bearer '):
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

    login_session_token = session_token.split(' ', 1)[1]

    try:
        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=status.HTTP_401_UNAUTHORIZED)

        from .models import TournamentStaff
        held = {
            row.tournament_id: row.permissions
            for row in TournamentStaff.objects.filter(user=user)
        }
        tournaments = (
            Tournament.objects
            .filter(tournament_id__in=list(held))
            # Theirs and their organisation's are on the other list.
            .exclude(tournament_creator=user)
            .exclude(tournament_organization_id__in=orgs_run_by(user))
            .select_related('tournament_game', 'tournament_creator', 'tournament_organization')
            .order_by('-start_date_and_time')
        )
        data = organizer_rows(tournaments, user=user)
        for row in data:
            row['role'] = 'staff'
            row['permissions'] = list(held.get(row.get('tournament_id') or row.get('id')) or [])

        return Response({'status': 'success', 'data': data}, status=status.HTTP_200_OK)

    except Exception as e:
        return server_error(e)


@api_view(['DELETE'])
def delete_draft(request, tournament_id):
    """DELETE /tournament/delete-draft/{id}/ - delete a draft tournament."""
    session_token = request.headers.get('Authorization')
    if not session_token or not session_token.startswith('Bearer '):
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

    login_session_token = session_token.split(' ', 1)[1]

    try:
        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=status.HTTP_401_UNAUTHORIZED)

        tournament = lookup.find(tournament_id)
        if tournament is None or tournament.tournament_creator_id != user.user_id:
            raise Http404('No such tournament.')

        if not tournament.is_draft:
            return Response(
                { 'code': 'ONLY_DRAFT_TOURNAMENTS_CAN','status': 'error', 'message': 'Only draft tournaments can be deleted this way. Use admin cancel for published tournaments.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Soft, like every other delete on the platform since 8 September.
        # This used to destroy the row, so a draft somebody had spent an hour
        # on was gone with no way back and no admin could look at what had
        # been removed.
        from vent_auth import softdelete
        softdelete.mark_deleted(tournament, by=user, reason='draft deleted by owner')
        return Response({'status': 'success', 'message': 'Draft deleted'}, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


# Both helpers now live in vent_auth.actors, because events need the same two
# answers and a second copy of authentication logic is how two endpoints start
# disagreeing about who is signed in. The local names are kept so the call sites
# below read the same as before.
from vent_auth.actors import actor_from_request as _actor_from_request

from . import lookup
from vent_auth.errors import bad_input, server_error
from vent_auth import coins as vent_coins


def _may_override(user):
    """Whether this account may edit somebody else's tournament.

    The same roles that may already cancel one: an admin who can call off a
    tournament outright can certainly correct its start time.
    """
    from vent_auth.actors import may_override

    return may_override(user, 'cancel_tournament')


def _money_terms(tournament):
    """Everything about a tournament that decides where money goes."""
    rows = tournament.prize_distributions.order_by('position', 'pk')
    return (
        tournament.entry_fee, Decimal(tournament.entry_fee_price or 0), tournament.fee_bearer,
        tournament.prize_type, tournament.prize_currency,
        tournament.prize_pool_total, tournament.prize_pool_total_vc,
        bool(tournament_options.clean(tournament.options).get('refund_no_shows')),
        [(r.position, r.prize, r.amount_original, r.currency, r.extras, r.extras_amount, r.extras_prize)
         for r in rows],
    )


@api_view(['PUT'])
def edit_tournament(request, tournament_id):
    """PUT /tournament/edit-tournament/{id}/ - edit a published or draft tournament.

    All or nothing (CEO, 1 October 2026, inbox 406). The edit writes as it
    reads (the prize table, the winner prize, the league settings, then the
    columns), so a refusal late in the request used to leave the early writes
    in place. Any answer that is not a success rolls the whole request back.
    """
    with transaction.atomic():
        response = _edit_tournament(request, tournament_id)
        if response.status_code >= 400:
            transaction.set_rollback(True)
    return response


def _edit_tournament(request, tournament_id):
    try:
        # Either session proves who you are here: the organiser arrives with a
        # website session, an admin correcting somebody else's tournament
        # arrives from the console with its own. The two tokens stay separate
        # values with separate expiry - only the question "who is this" has one
        # answer instead of two.
        user, auth_error = _actor_from_request(request)
        if auth_error is not None:
            return auth_error

        tournament = lookup.find(tournament_id)
        if tournament is None:
            return Response({'code': 'NOT_FOUND', 'status': 'error',
                             'message': 'Tournament not found'},
                            status=status.HTTP_404_NOT_FOUND)

        # The organiser, or an admin overruling them. Same path, same fields,
        # same validation: an admin edit that went through a separate endpoint
        # would drift from the organiser's until the two screens disagreed about
        # what a tournament even has.
        # Its organiser, or its organisation's tournaments people (inbox 645).
        is_owner = runs_it(user, tournament)
        acting_as_admin = (not is_owner) and _may_override(user)

        if not is_owner and not acting_as_admin:
            return Response({ 'code': 'ONLY_TOURNAMENT_ORGANIZER_CAN','status': 'error', 'message': 'Only the tournament organizer can edit this tournament'}, status=status.HTTP_403_FORBIDDEN)

        # As it arrived, for the rules that depend on what this request changes.
        terms = choices.entry_terms(tournament)

        # An area holder runs it and may not move money or hand it over. What
        # the money was, compared once everything has been read, so every name
        # a request can send it under is covered; a refusal rolls it all back.
        kept = None
        if not (may_own(user, tournament) or acting_as_admin):
            kept = (_money_terms(tournament), tournament.tournament_organization_id)

        # Publishing a draft needs the choices a draft may leave blank.
        # Checked before anything is written: a refusal returned later in
        # this atomic block would keep the writes made before it.
        if request.data.get('is_draft') is not None and not inputs.read_bool(request.data, 'is_draft'):
            unmade = _unmade_choices(lambda name: request.data.get(name) if name in request.data
                                     else getattr(tournament, name))
            if unmade:
                return _choices_refusal(unmade)

        refused = uploads.files_refusal(request, ('tournament_logo', 'tournament_banner', 'sponsor_logos'))
        if refused:
            return refused
        refused = uploads.files_refusal(request, 'rules_document', kinds=('pdf', 'document'), max_bytes=12 * 1024 * 1024)
        if refused:
            return refused
        # Editable fields (partial update - only update what's provided)
        editable_text = [
            'tournament_title', 'tournament_description', 'tournament_rules',
            'welcome_message',
            'tournament_location', 'virtual_link', 'tournament_visibility',
            'tournament_type', 'bracket_type', 'tournament_access',
            'entry_fee', 'entry_fee_price', 'team_size', 'player_size',
            'min_number_of_teams', 'max_number_of_teams', 'prize_type',
            'game_mode', 'start_date_and_time', 'end_date_and_time',
            'facebook_link', 'twitter_link', 'instagram_link', 'youtube_link',
            'twitch_link', 'kick_link', 'tiktok_link', 'bigolive_link',
            # Announced prize money. Set at creation and then frozen for ever,
            # so an organiser who won a sponsor after publishing could not say
            # so, and one who typed the wrong figure was stuck with it.
            'prize_currency', 'prize_pool_total', 'prize_pool_total_vc',
            # Who bears the platform fee on an entry: 'organiser' or 'player'.
            # Applies to entries from now on; each entry already paid keeps
            # the split it was paid under.
            'fee_bearer',
        ]
        if 'fee_bearer' in request.data and inputs.read_text(request.data, 'fee_bearer', max_length=16) not in (
                Tournament.FEE_ORGANISER, Tournament.FEE_PLAYER):
            return Response({'status': 'error', 'code': 'VALIDATION_ERROR',
                             'message': 'Say whether the organiser or the player pays the fee.'},
                            status=status.HTTP_400_BAD_REQUEST)

        # These reach integer and decimal columns. The loop below used to
        # setattr whatever arrived, so a caps field sent as "fifty" raised at
        # save time and the organiser got a 500 with no idea which field. It
        # matters more now the console offers all of them rather than seven.
        numeric = {
            'entry_fee_price': 'decimal',
            'prize_pool_total': 'decimal',
            'prize_pool_total_vc': 'decimal',
            'team_size': 'int',
            'player_size': 'int',
            'min_number_of_teams': 'int',
            'max_number_of_teams': 'int',
        }

        # The organisation, which is a foreign key and so cannot ride in
        # `editable_text`. An empty string means "take it off again".
        if 'organization' in request.data or 'tournament_organization' in request.data:
            raw = (inputs.read_text(request.data, 'organization', max_length=200)
                   if 'organization' in request.data
                   else inputs.read_text(request.data, 'tournament_organization', max_length=200))
            organization, org_error = org_link.resolve(raw, user)
            # Attaching it hands its running to that organisation's tournaments
            # people, so it takes the area. One already there saves as it was.
            if (organization is not None
                    and organization.pk != tournament.tournament_organization_id
                    and not org_link.holds(organization, user, OrgMember.SCOPE_TOURNAMENTS)):
                organization, org_error = None, 'ORG_NOT_YOURS'
            if org_error == 'ORG_NOT_FOUND':
                return Response({'status': 'error', 'code': 'ORG_NOT_FOUND',
                                 'message': 'That organization does not exist.',
                                 'data': {}}, status=status.HTTP_400_BAD_REQUEST)
            if org_error == 'ORG_NOT_YOURS':
                return Response({'status': 'error', 'code': 'ORG_NOT_YOURS',
                                 'message': "You cannot run a tournament in "
                                            "that organization's name.",
                                 'data': {}}, status=status.HTTP_403_FORBIDDEN)
            tournament.tournament_organization = organization
            updated_fields = ['tournament_organization']
        else:
            updated_fields = []

        # Game settings and helpers from the wizard (B5), checked before the
        # save; a draft saved again sends them again.
        from . import wizard_extras
        try:
            extras = wizard_extras.read(request.data, organiser_id=tournament.tournament_creator_id)
        except wizard_extras.ExtrasError as err:
            return err.response()
        if kept is not None and extras.get('staff'):
            return Response({'status': 'error', 'code': 'CREATOR_ONLY_HELPERS', 'data': {},
                             'message': 'Only the organiser can decide who helps run this tournament.'},
                            status=status.HTTP_403_FORBIDDEN)

        # The registration window and the edition, under the names the create
        # wizard sends. Kept out of `editable_text` because they map onto
        # differently named columns, and because an empty string here means
        # "clear it" rather than "unchanged" - an organiser has to be able to
        # take a closing date off again.
        #
        # Every column touched here is appended to `updated_fields`, because the
        # save at the end passes `update_fields`. Without that a value is set on
        # the instance, never written, and the organiser is told it saved.
        for sent, column in (('reg_start_date_and_time', 'registration_opens_at'),
                             ('reg_end_date_and_time', 'registration_closes_at')):
            if sent in request.data:
                setattr(tournament, column, tin.read_column(request.data, sent, column=column))
                updated_fields.append(column)

        # Hiding the venue, and the headline prize. Both were read on create
        # and by nothing here, so an organiser who continued a draft and
        # switched "hide the location" on, or corrected the prize, was told it
        # saved and it was not - the same shape as the eight fields that made a
        # tournament set to 5 teams report 0 of 32.
        #
        # `hide_location` is not a column: it means "store no location", so it
        # is applied to the location rather than saved beside it. Only when the
        # location is not itself being edited in the same request, because then
        # that value is the organiser's newer answer.
        if 'hide_location' in request.data:
            hidden = inputs.read_bool(request.data, 'hide_location')
            if hidden:
                tournament.tournament_location = None
                if 'tournament_location' not in updated_fields:
                    updated_fields.append('tournament_location')
            elif 'tournament_location' in request.data:
                tournament.tournament_location = tin.read_column(request.data, 'tournament_location')
                if 'tournament_location' not in updated_fields:
                    updated_fields.append('tournament_location')

        # The single prize on a winner-takes-all tournament. The wizard calls
        # it `winner_prize` and the older name is `total_prize`; create accepts
        # either and edit accepted neither, so correcting the prize while
        # continuing a draft did nothing and said it saved.
        #
        # It is not a column: create writes it as the position-1 row of the
        # prize distribution, so this rewrites that one row rather than adding
        # a second. Nothing is appended to `updated_fields` because nothing on
        # the tournament itself changed.
        if 'winner_prize' in request.data or 'total_prize' in request.data:
            typed = request.data.get('winner_prize', request.data.get('total_prize'))
            currency = (inputs.read_text(request.data, 'prize_currency', max_length=3)
                        or tournament.prize_distributions.filter(position=1)
                        .values_list('currency', flat=True).first()
                        or 'VC').upper()
            amount, coins, prize_error = _winner_prize(typed, currency)
            if prize_error is not None:
                return prize_error
            tournament.prize_distributions.update_or_create(
                position=1,
                defaults={
                    'prize': coins,
                    'amount_original': amount,
                    'currency': currency,
                    'extras': 'Winner Takes All',
                },
            )
            # Winner takes all is one row. A split left from before would still
            # be shown and paid.
            tournament.prize_distributions.exclude(position=1).delete()

        # The game itself. Missing until now, so an organiser who picked the
        # wrong one in the wizard had no way to correct it and had to make the
        # tournament again.
        #
        # It is handled BEFORE the series below, because a series belongs to a
        # game: changing the game while keeping a series from the old one would
        # leave a pairing that means nothing.
        if 'tournament_game' in request.data:
            raw = inputs.read_text(request.data, 'tournament_game', max_length=40)
            game = None
            if raw not in (None, '', 'null'):
                game = (Games.objects.filter(game_id=raw).first()
                        if str(raw).isdecimal()
                        else Games.objects.filter(game_title__iexact=str(raw).strip()).first())
                if game is None:
                    return Response({
                        'status': 'error',
                        'code': 'GAME_NOT_FOUND',
                        'field': 'tournament_game',
                        'message': 'That game is not one we know.',
                    }, status=status.HTTP_400_BAD_REQUEST)
            if game is not None and game.pk != tournament.tournament_game_id:
                # Changing the game invalidates a series chosen under the old
                # one, and every game-specific entry requirement. Clearing the
                # series here is the honest half; the requirements are the
                # organiser's to review, and the response says so.
                tournament.tournament_series = None
                updated_fields.append('tournament_series')
            tournament.tournament_game = game
            updated_fields.append('tournament_game')

        if 'series_id' in request.data:
            from vent_auth.models import GameSeries
            raw = _lenient_id(request.data, 'series_id')
            tournament.tournament_series = (
                GameSeries.objects.filter(series_id=raw,
                                          game=tournament.tournament_game).first()
                if raw else None)
            updated_fields.append('tournament_series')

        # The welcome an entrant is sent on joining (inbox 663), capped so one
        # email and one notification can carry it.
        if len(str(request.data.get('welcome_message') or '')) > welcome.MESSAGE_MAX:
            return Response({
                'status': 'error',
                'code': 'WELCOME_MESSAGE_TOO_LONG',
                'field': 'welcome_message',
                'message': 'The welcome message can be at most %d characters.' % welcome.MESSAGE_MAX,
            }, status=status.HTTP_400_BAD_REQUEST)

        # What this request may make undrawable, checked before the save.
        was_draft = tournament.is_draft
        before = (tournament.max_number_of_teams, tournament.min_number_of_teams,
                  tournament.bracket_type)
        has_places, places = choices.capacity_sent(request.data, tournament)
        if has_places:
            updated_fields += choices.set_capacity(tournament, places)

        for field in editable_text:
            val = request.data.get(field)
            if val is None or field in ('player_size', 'max_number_of_teams'):
                continue
            if field == 'team_size' and val == '' and tournament.is_draft:
                tournament.team_size = 0
                updated_fields.append(field)
                continue
            if field in ('tournament_type', 'tournament_access'):
                setattr(tournament, field, choices.read_choice(request.data, field))
                updated_fields.append(field)
                continue
            if field in numeric:
                if val == '':
                    # Not sent rather than sent empty: clearing a cap is a
                    # different request from not touching it, and this endpoint
                    # has no way to say "clear".
                    continue
                try:
                    # Bounded by the column and refusing NaN, which passed
                    # Decimal() and then raised at `val < 0` below as a 500.
                    val = tin.read_number(request.data, field, minimum=None)
                except (InvalidOperation, TypeError, ValueError):
                    return Response({
                        'status': 'error',
                        'code': 'INVALID_NUMBER',
                        'field': field,
                        'message': '%s has to be a number.' % field,
                    }, status=status.HTTP_400_BAD_REQUEST)
                if val < 0:
                    return Response({
                        'status': 'error',
                        'code': 'INVALID_NUMBER',
                        'field': field,
                        'message': '%s cannot be negative.' % field,
                    }, status=status.HTTP_400_BAD_REQUEST)
            if field not in numeric:
                val = (inputs.read_text(request.data, field, max_length=50) if field == 'bracket_type'
                       else tin.read_column(request.data, field, default=tin.blank_for(field)))
            if field == 'bracket_type':
                val = normalize_bracket_type(val, tournament.bracket_type)
                # Once a bracket is drawn, its format is what its matches are.
                # Writing another name here relabelled the tournament and redrew
                # nothing (found 13 October 2026, inbox 450). The format of a
                # drawn bracket changes on the Brackets tab, which redraws it.
                if (val != normalize_bracket_type(tournament.bracket_type, tournament.bracket_type)
                        and tournament.is_drawn):
                    return Response({
                        'status': 'error',
                        'code': 'BRACKET_FORMAT_LOCKED',
                        'field': field,
                        'message': 'The bracket is drawn; change its format on the Brackets tab.',
                    }, status=status.HTTP_409_CONFLICT)
            if field == 'prize_type':
                val = val.replace('-', '_')
            setattr(tournament, field, val)
            updated_fields.append(field)

        # The announced pool in coins follows the pool as typed, as on create.
        if 'prize_pool_total' in request.data or 'prize_currency' in request.data:
            tournament.prize_pool_total_vc = (
                to_coins(tournament.prize_pool_total, (tournament.prize_currency or 'VC').upper())
                or None) if tournament.prize_pool_total else None
            updated_fields.append('prize_pool_total_vc')

        # Switching to winner takes all in this request, with no prize table
        # sent, leaves only the first place: the same one-row shape.
        if (tournament.prize_type == 'winner_takes_all' and 'prize_type' in request.data
                and 'prize_data' not in request.data):
            tournament.prize_distributions.exclude(position=1).delete()

        # A tournament that ends before it starts is the one ordering mistake
        # worth catching here, because nothing downstream can make sense of it.
        if (tournament.start_date_and_time and tournament.end_date_and_time
                and tournament.end_date_and_time < tournament.start_date_and_time):
            return Response({
                'status': 'error',
                'code': 'END_BEFORE_START',
                'message': 'The tournament cannot end before it starts.',
            }, status=status.HTTP_400_BAD_REQUEST)

        # A boolean cannot go through the loop above: "false" arriving as a
        # string is truthy, so switching approvals OFF would silently turn it
        # on. The absent-means-unchanged rule still holds.
        if 'approve_registrations' in request.data:
            tournament.approve_registrations = inputs.read_bool(request.data, 'approve_registrations')
            updated_fields.append('approve_registrations')

        # How a result becomes final. A value outside the set would leave
        # scoring with no rule at all, so it is refused rather than defaulted:
        # silently substituting a different mode from the one an organiser
        # picked is worse than telling them.
        if 'score_confirmation_mode' in request.data:
            mode = inputs.read_text(request.data, 'score_confirmation_mode', max_length=30)
            allowed = [c[0] for c in
                       Tournament._meta.get_field('score_confirmation_mode').choices]
            if mode not in allowed:
                return Response({
                    'status': 'error',
                    'code': 'INVALID_SCORE_MODE',
                    'field': 'score_confirmation_mode',
                    'message': 'That is not one of the ways a score can be confirmed.',
                }, status=status.HTTP_400_BAD_REQUEST)
            tournament.score_confirmation_mode = mode
            updated_fields.append('score_confirmation_mode')

        # ------------------------------------------------------------------
        # What the CREATE WIZARD sends, which this endpoint used to ignore.
        #
        # Continuing a draft PUTs to here, and the wizard speaks a different
        # vocabulary from the columns: it sends min/max_number_of_participants
        # where the model has min/max_number_of_teams, and it sends sponsors,
        # prizes, options and the league points as JSON blobs. `create` maps
        # all of that; this endpoint mapped none of it.
        #
        # The result, reported by the CEO: "i set this event to 5 teams and 2
        # players per team and it still shows 0/32 slots ... the settings are
        # completely different from what was set, even sponsors i removed all
        # and it still shows the same." Everything the organiser changed after
        # the first save was silently dropped. Eight fields in total.
        # ------------------------------------------------------------------

        # The wizard's word for the slot count. Sent as *_participants; the
        # columns are *_teams, and player_size is the same number again.
        # The wizard's word for Free or Paid. A continued draft sent it here
        # and nothing read it, so changing it saved nothing.
        if 'entry_type' in request.data:
            kind = inputs.read_text(request.data, 'entry_type', max_length=5)
            if kind in ('Free', 'Paid') or (not kind and tournament.is_draft):
                tournament.entry_fee = kind
                updated_fields.append('entry_fee')
            if kind == 'Free':
                tournament.entry_fee_price = Decimal('0')
                updated_fields.append('entry_fee_price')

        # (The places are set above.) Sent blank, the fewest goes back to the
        # least the format needs.
        if 'min_number_of_participants' in request.data:
            tournament.min_number_of_teams = (
                choices.read_places(request.data, 'min_number_of_participants')
                or choices.format_minimum(tournament.bracket_type)[0])
            updated_fields.append('min_number_of_teams')

        # The 22 organiser settings. clean() drops unknown keys and clamps the
        # numbers, so what is stored is always a whole valid object.
        if 'options' in request.data:
            raw_options = request.data.get('options')
            if isinstance(raw_options, str):
                inputs.read_text(request.data, 'options', max_length=inputs.LONGEST_TEXT)
                try:
                    raw_options = json.loads(raw_options) if raw_options.strip() else {}
                except (json.JSONDecodeError, ValueError):
                    raw_options = {}
            if isinstance(raw_options, dict):
                # Merged onto what is stored, never replacing it. The wizard
                # sends the whole object so either would do there, but a caller
                # changing one setting must not wipe the twenty-one it did not
                # mention. clean() runs over the merged result, so what is
                # stored is still a whole valid object.
                tournament.options = tournament_options.merge(tournament, raw_options)
                updated_fields.append('options')

        # The league points and seat count, for the formats that have them,
        # into LeagueRules, which is the row the table is computed from. They
        # used to be merged into `options`, which nothing reads, so continuing
        # a draft and changing the points did nothing (29 September 2026).
        if _wants_league(tournament.bracket_type) and any(
                key in request.data for key in LEAGUE_KEYS):
            _save_league_settings(tournament, request.data)

        # Sponsors, replaced wholesale rather than added to.
        #
        # The wizard sends the complete list every time, so the list it sends
        # IS the answer: anything absent has been removed. Adding to the set
        # instead is why "i removed all and it still shows the same" - the
        # organiser deleted MTN, the wizard sent an empty list, and nothing
        # read it, so MTN stayed for ever with no way to shift it.
        #
        # Guarded by the key being present: a caller editing only the title
        # must not wipe the sponsors by not mentioning them.
        if 'sponsor_names' in request.data:
            names = _parse_sponsor_list(request.data, 'sponsor_names')
            types = _parse_sponsor_list(request.data, 'sponsor_types')
            usernames = _parse_sponsor_list(request.data, 'sponsor_usernames')
            logo_for = _logos_by_sponsor(request)

            # A sponsor the organiser kept arrives with its id and no new logo;
            # it keeps the logo it has. Only ids of THIS tournament's sponsors
            # count, so an id of somebody else's sponsor cannot borrow a logo.
            kept_ids = _parse_sponsor_list(request.data, 'sponsor_ids')
            existing = {str(s.sponsor_id): s for s in tournament.sponsors.all()}
            tournament.sponsors.clear()
            for index, raw_name in enumerate(names):
                name = raw_name.strip() if isinstance(raw_name, str) else raw_name
                if not name:
                    continue
                s_type = types[index] if index < len(types) else ''
                s_type = (s_type or '').strip().lower() if isinstance(s_type, str) else ''
                username = usernames[index] if index < len(usernames) else ''
                username = username.strip() if isinstance(username, str) else ''
                logo = logo_for.get(index)
                if logo is not None and not getattr(logo, 'size', 0):
                    logo = None

                kept = existing.get(str(kept_ids[index])) if index < len(kept_ids) else None
                if kept is not None and logo is None:
                    sponsor = kept
                    sponsor.name = name
                    sponsor.save(update_fields=['name'])
                else:
                    sponsor = Sponsors.objects.create(name=name, logo=logo)
                if username and s_type in ('user', 'team', 'org'):
                    model = {'user': Users, 'team': Teams, 'org': Organization}[s_type]
                    field = {'user': 'username', 'team': 'team_name',
                             'org': 'org_name'}[s_type]
                    linked = model.objects.filter(**{field: username}).first()
                    if linked is not None:
                        sponsor.sponsor_type = ContentType.objects.get_for_model(model)
                        sponsor.sponsor_id_object = linked.pk
                        sponsor.save(update_fields=['sponsor_type', 'sponsor_id_object'])
                tournament.sponsors.add(sponsor)

        # Prize distribution, also a replacement: the wizard sends every row.
        if 'prize_data' in request.data:
            prize_data = request.data.get('prize_data') or []
            if isinstance(prize_data, str):
                try:
                    prize_data = json.loads(prize_data) if prize_data.strip() else []
                except (json.JSONDecodeError, ValueError):
                    prize_data = []
            # An empty table beside a winner figure is not "delete the prize".
            if isinstance(prize_data, list) and not (
                    not prize_data and tournament.prize_type == 'winner_takes_all'):
                currency = (inputs.read_text(request.data, 'prize_currency', max_length=3)
                            or tournament.prize_currency or 'VC').upper()
                rows, prize_error = _prize_rows(prize_data, currency)
                if prize_error is not None:
                    return prize_error
                tournament.prize_distributions.all().delete()
                for row in rows:
                    TournamentPrizeDistribution.objects.create(tournament=tournament, **row)

        if tournament.prize_type == 'no_prize' and 'prize_type' in request.data:
            tournament.prize_distributions.all().delete()

        # File fields
        if request.FILES.get('rules_document'):
            tournament.rules_document = request.FILES['rules_document']
            updated_fields.append('rules_document')
        if request.FILES.get('tournament_logo'):
            tournament.tournament_logo = request.FILES['tournament_logo']
            updated_fields.append('tournament_logo')
        if request.FILES.get('tournament_banner'):
            tournament.tournament_banner = request.FILES['tournament_banner']
            updated_fields.append('tournament_banner')
        # Taking a picture or the rules file off again. A file field cannot be
        # cleared by sending nothing (absent means unchanged), so the wizard's
        # "remove" is an explicit flag. A new upload in the same request wins.
        for flag, column in (('clear_rules_document', 'rules_document'),
                             ('clear_tournament_logo', 'tournament_logo'),
                             ('clear_tournament_banner', 'tournament_banner')):
            if inputs.read_bool(request.data, flag) and not request.FILES.get(column):
                setattr(tournament, column, None)
                if column not in updated_fields:
                    updated_fields.append(column)
        # A new rules document replaces the old one. Rulesets get amended
        # mid-season, and an entrant arguing a call needs the version that was
        # published, so the file is replaced rather than versioned here and the
        # old one is left on disk.
        if request.FILES.get('rules_document'):
            tournament.rules_document = request.FILES['rules_document']
            updated_fields.append('rules_document')

        # Publish/draft toggle - keep `status` in sync with `is_draft`.
        if request.data.get('is_draft') is not None:
            tournament.is_draft = inputs.read_bool(request.data, 'is_draft')
            updated_fields.append('is_draft')
            # Only touch status for pre-live tournaments (never rewind a live/completed one).
            if tournament.status in ('draft', 'published', 'registration_open'):
                tournament.status = 'draft' if tournament.is_draft else 'registration_open'
                updated_fields.append('status')

        # Organiser settings: written once, above, by tournament_options.merge.
        # A second copy of that write lived here and ran clean() over the
        # result, which undid the first and dropped the league settings.

        # Validate game if provided
        game_title = inputs.read_text(request.data, 'game', max_length=40)
        if game_title:
            # By name, whatever its case. `.title()` turned "EA FC 25" into
            # "Ea Fc 25", so continuing any draft of a game with capitals inside
            # its name failed with an English sentence (walk of inbox 398).
            game = Games.objects.filter(game_title__iexact=game_title).first()
            if game is None:
                return Response({'status': 'error', 'code': 'GAME_NOT_FOUND', 'field': 'game',
                                 'message': 'That game is not one we know.', 'data': {}},
                                status=status.HTTP_400_BAD_REQUEST)
            if game.pk != tournament.tournament_game_id:
                tournament.tournament_game = game
                updated_fields.append('tournament_game')

        answers = choices.read_answers(request.data)
        if answers is not None:
            # The event chosen for publishing changes who enters free, so it is
            # the organiser's. Answers sent back without it keep it.
            if kept is not None:
                stored = (tournament.wizard_answers or {}).get('linked_event') or ''
                sent = choices.sent_answers(request.data)
                if stored and 'linked_event' not in sent:
                    answers['linked_event'] = stored
                if (answers.get('linked_event') or '') != stored:
                    return Response({'status': 'error', 'code': 'CREATOR_ONLY_EVENT_LINK', 'data': {},
                                     'message': 'Only the organiser can choose the event this tournament is part of.'},
                                    status=status.HTTP_403_FORBIDDEN)
            tournament.wizard_answers = answers
            updated_fields.append('wizard_answers')
        # A venue typed without the wizard's tick (the Edit screen) is not a
        # hidden one. Left ticked, the next wizard save would wipe it.
        if ('hide_location' not in request.data
                and str(request.data.get('tournament_location') or '').strip()
                and (tournament.wizard_answers or {}).get('hide_location')):
            tournament.wizard_answers = {key: value for key, value in tournament.wizard_answers.items()
                                         if key != 'hide_location'}
            updated_fields.append('wizard_answers')

        # The wizard has no fewest box once only teams enter, so a figure left
        # from single players that no longer fits could not be corrected there.
        if (tournament.tournament_access == 'team' and terms[0] != 'team'
                and 'min_number_of_participants' not in request.data
                and 'min_number_of_teams' not in request.data
                and tournament.max_number_of_teams
                and (tournament.min_number_of_teams or 0) > tournament.max_number_of_teams):
            tournament.min_number_of_teams = choices.format_minimum(tournament.bracket_type)[0]
            updated_fields.append('min_number_of_teams')

        choices.check_still_open(tournament, terms)

        # What a public tournament cannot be without.
        publishing = was_draft and not tournament.is_draft
        if not tournament.tournament_title:
            raise choices.Refused('TITLE_REQUIRED', 'Give the tournament a name.',
                                  field='tournament_title')
        if not tournament.is_draft and (publishing or 'start_date_and_time' in request.data
                                        or 'end_date_and_time' in request.data):
            if not (tournament.start_date_and_time and tournament.end_date_and_time):
                raise choices.Refused('DATES_REQUIRED',
                                      'Set when the tournament starts and ends before publishing.',
                                      field='start_date_and_time')
        if publishing:
            choices.check_can_publish(tournament)
        if tournament.tournament_access == 'individual' and tournament.team_size != 1:
            tournament.team_size = 1
            updated_fields.append('team_size')
        if not tournament.is_draft and (publishing or before != (
                tournament.max_number_of_teams, tournament.min_number_of_teams,
                tournament.bracket_type)):
            choices.check_capacity(tournament)

        if updated_fields:
            tournament.save(update_fields=updated_fields)
        if kept is not None:
            stored = Tournament.objects.get(pk=tournament.pk)
            if stored.tournament_organization_id != kept[1]:
                return Response({'status': 'error', 'code': 'CREATOR_ONLY_ORGANISATION', 'data': {},
                                 'message': 'Only the organiser can change which organisation this tournament is run by.'},
                                status=status.HTTP_403_FORBIDDEN)
            if _money_terms(stored) != kept[0]:
                return Response({'status': 'error', 'code': 'CREATOR_ONLY_MONEY', 'data': {},
                                 'message': 'Only the organiser can change the entry fee and the prizes.'},
                                status=status.HTTP_403_FORBIDDEN)
        if 'tournament_visibility' in updated_fields:
            # A venue's permission to show a private one ends here (inbox 651).
            from vent_partners import shows
            shows.end_if_public(shows.TOURNAMENT, tournament, user)
        if publishing:
            # The organiser's link, also when an admin publishes for them.
            choices.link_chosen_event(tournament, tournament.tournament_creator or user)
        wizard_extras.apply(tournament, user, extras)
        if updated_fields:

            # An organiser who finds their start time changed deserves to be
            # able to find out who changed it. Only recorded when somebody other
            # than the owner did it - an organiser editing their own tournament
            # is not an admin action.
            if acting_as_admin:
                from vent_auth.models import AdminAction
                AdminAction.objects.create(
                    admin=user,
                    action_type='edit_tournament',
                    target_model='Tournament',
                    target_id=str(tournament.tournament_id),
                    reason=inputs.read_text(request.data, 'reason', max_length=inputs.LONGEST_TEXT, strip=False)[:500],
                    metadata={
                        'updated_fields': updated_fields,
                        'owner_id': tournament.tournament_creator_id,
                    },
                )
                # The console's Edit control promises "the organiser is told
                # it changed"; the owner's inbox names what moved and who.
                from vent_auth.views_notifications import create_notification
                create_notification(
                    tournament.tournament_creator_id, 'tournament',
                    'An admin changed %s' % tournament.tournament_title,
                    '%s changed: %s. Open the tournament to see it.'
                    % (user.username, ', '.join(updated_fields)),
                    link='/tournaments/%s' % tournament.slug,
                    metadata={'tournament_id': tournament.tournament_id,
                              'updated_fields': updated_fields,
                              'by': user.username},
                )

        return Response({
            'status': 'success',
            'message': 'Tournament updated',
            'data': {
                'tournament_id': tournament.tournament_id,
                # A rename moves the address, and the screen follows it.
                'slug': tournament.slug,
                'updated_fields': updated_fields,
                # So the screen can say "you edited this as an admin" rather
                # than letting somebody believe they own it.
                'edited_as_admin': acting_as_admin,
            }
        }, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except choices.Refused as e:
        return e.response()
    except inputs.BadInput as e:
        # A value that cannot be read (a date sent as something other than
        # text) is the sender's mistake: a coded 400, never a 500. The
        # Challengers Cup registration close went in as an object and the
        # organiser saw the save fail with no reason (inbox 675).
        return bad_input(e)
    except Exception as e:
        return server_error(e)


@api_view(['GET'])
def get_tournament_brackets(request, tournament_id):
    """Return the bracket structure for a tournament, grouped by round."""
    try:
        tournament = lookup.find(tournament_id)
        if tournament is None or (tournament.is_draft and not _may_read_draft(request, tournament)):
            raise Http404('No such tournament.')

        # One description of a match for every screen (match_shape.py). The
        # hand-built one here knew teams and lone players only, so a squad came
        # back as nothing, and it dropped `bracket_side`, so a double
        # elimination's losers bracket was drawn as more of the winners.
        from . import match_shape, stage_engine

        stages_here = list(tournament.stages.all())
        chosen = None
        if stages_here:
            wanted = inputs.read_text(request.GET, 'stage', max_length=20)
            if wanted:
                chosen = next((s for s in stages_here if str(s.id) == str(wanted)), None)
            if chosen is None:
                # The stage being played, else the last one drawn, else the first.
                drawn = [s for s in stages_here if s.drawn_at]
                running = [s for s in drawn if s.status == 'running']
                chosen = (running[-1] if running else drawn[-1] if drawn
                          else stages_here[0])
            qs = chosen.matches.all()
        else:
            qs = tournament.bracket_matches.all()

        stage_engine.sweep_no_shows(tournament)
        stage_engine.sweep_auto_confirms(tournament)
        from vent_auth.actors import actor_from_request
        from .access import may_record_results
        viewer = None
        if (request.headers.get('Authorization') or '').startswith('Bearer '):
            viewer, _ignored = actor_from_request(request)
        staff = bool(viewer and may_record_results(viewer, tournament))

        def private_for(m):
            return staff or (viewer is not None and m.side_of(viewer) is not None)

        matches = list(match_shape.select_related(qs).order_by('round_number', 'match_number'))
        return Response({
            'status': 'success',
            'data': {
                'tournament_id': tournament.tournament_id,
                'tournament_title': tournament.tournament_title,
                'bracket_type': chosen.format if chosen else tournament.bracket_type,
                'format_label': bracket_label(chosen.format if chosen else tournament.bracket_type),
                'stage_id': chosen.id if chosen else None,
                'stages': [{'id': s.id, 'order': s.order, 'label': s.label,
                            'format': s.format, 'status': s.status,
                            'drawn': s.drawn_at is not None,
                            'settings': stage_settings.public_rules(s.settings)}
                           for s in stages_here],
                'rounds': match_shape.rounds_of(matches, private_for=private_for),
                'standings': (stage_engine.standings(chosen) if chosen
                              else stage_engine.tournament_standings(tournament)),
                # A challenge ladder (P3 W3d): who the viewer may challenge.
                'ladder': (ladder.view(chosen, viewer)
                           if chosen and chosen.format == 'challenge_ladder' else None),
                # What the viewer may do here, so the page draws one set of
                # controls for everybody: the entries they play for (their
                # own matches open the match room), and whether they record
                # results. Empty and false for a stranger.
                'you': {
                    # Every entry the viewer plays for, a club member's
                    # included, so their own match is marked as theirs.
                    'registration_ids': [
                        r.id for r in tournament.registrations
                        .select_related('user', 'team__team_owner', 'squad')
                        if r.plays_for(viewer)
                    ] if viewer is not None else [],
                    'can_record': staff,
                },
            }
        }, status=status.HTTP_200_OK)

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)

@api_view(['GET'])
@permission_classes([AllowAny])
def prize_rates(request):
    """GET /tournament/prize-rates/ - the conversion the create screen shows.

    Public because the create screen needs it before anything is saved, and it
    is the same rate printed on the wallet page.
    """
    return Response({'status': 'success', 'data': rates(), 'message': 'Prize conversion rates'})
