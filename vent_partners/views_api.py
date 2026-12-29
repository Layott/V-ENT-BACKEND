"""The partner API: read-only, scoped, and paginated.

Everything here answers the same envelope the rest of the platform uses, and
every endpoint names the single scope it needs. Two things write, each behind
its own reviewed scope: registrations sent in (B4), and which station a match
is played on (inbox 744). Every other scope only reads, so a leaked key without
those two can do no more than read what we publish.
"""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
import logging
import os

from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from vent_auth.models import Teams, TeamMembers, Users
from vent_event.models import Event
from vent_tournament.models import (
    BracketMatch,
    Tournament,
    TournamentRegistration,
)

from . import shows
from .auth import requires_scope
from .models import SCOPES
from vent_auth import inputs

logger = logging.getLogger(__name__)

MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25


def _page(request, queryset, serialize):
    try:
        page = max(1, inputs.read_int(request.GET, 'page', default=1))
    except (TypeError, ValueError):
        page = 1
    try:
        size = inputs.read_int(request.GET, 'page_size', default=DEFAULT_PAGE_SIZE)
    except (TypeError, ValueError):
        size = DEFAULT_PAGE_SIZE
    size = max(1, min(MAX_PAGE_SIZE, size))

    total = queryset.count()
    start = (page - 1) * size
    rows = [serialize(obj) for obj in queryset[start:start + size]]
    return {
        'results': rows,
        'page': page,
        'page_size': size,
        'total': total,
        'has_more': start + size < total,
    }


def _ok(data, message='OK'):
    return Response({'status': 'success', 'data': data, 'message': message})


def _shown(data, message, show_on):
    """`_ok`, and for a private record read through a grant it also says where
    it may be shown. `show_on` is None for everything public, which answers
    exactly as it always has."""
    if show_on is None:
        return _ok(data, message)
    response = _ok(dict(data, show_on=show_on), message)
    # Taking a grant back has to stop the very next read.
    response['Cache-Control'] = 'no-store'
    return response


def _listed(data, message, holds_private):
    """A list. When the partner holds a grant it may carry a private record,
    so it is not to be kept past a take back either."""
    response = _ok(data, message)
    if holds_private:
        response['Cache-Control'] = 'no-store'
    return response


def _marked(row, show_on):
    """A list row, with `show_on` when it is there through a grant."""
    return row if show_on is None else dict(row, show_on=show_on)


def _absolute(request, field):
    try:
        return request.build_absolute_uri(field.url) if field else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

@api_view(['GET'])
@permission_classes([AllowAny])
def api_index(request):
    """What this API offers, and what each scope opens. No key needed."""
    site = os.environ.get('FRONTEND_PUBLIC_URL', 'https://v-ent.co').rstrip('/')
    return _ok({
        'version': 'v1',
        'documentation': 'https://v-ent.co/partners/docs',
        # A partner showing V-ENT data on their own site has to render it as
        # coming from somewhere. Without this they either go and take a logo off
        # the website at whatever size they find it, or they show nothing and the
        # data reads as theirs. Neither is what anybody wants, so the marks and
        # the one line of guidance ship with the API rather than being asked for.
        'brand': {
            'name': 'V-ENT',
            'legal_name': 'Vermillion Encore',
            'url': site,
            'logo': f'{site}/images/logo_mark_red.png',
            'logo_svg': f'{site}/images/logo_mark_red.svg',
            'colour': '#ED1C24',
            'attribution': 'Data from V-ENT',
            'attribution_url': site,
            'usage': (
                'Use the mark to say where the data came from, at its own '
                'proportions and no smaller than 24px tall. Do not recolour it, '
                'stretch it, or use it in a way that suggests V-ENT endorses '
                'your product.'
            ),
        },
        'scopes': SCOPES,
        'private_shows': (
            'An organiser can allow your venue to show a private tournament or '
            'unlisted event. The reads then answer for it, to your keys only, '
            'and carry `show_on`: `screens` for the screens at your venue only, '
            '`site` for those screens and your website.'
        ),
        'endpoints': {
            'events': '/api/v1/events/',
            'event': '/api/v1/events/<id>/',
            'tournaments': '/api/v1/tournaments/',
            'tournament': '/api/v1/tournaments/<id>/',
            'participants': '/api/v1/tournaments/<id>/participants/',
            'bracket': '/api/v1/tournaments/<id>/bracket/',
            'stats': '/api/v1/tournaments/<id>/stats/',
            'structure': '/api/v1/tournaments/<slug or id>/structure/',
            'standings': '/api/v1/tournaments/<slug or id>/standings/',
            # The two that write. Registrations (B4): POST, any list shape, through a
            # column mapping. A match's station (inbox 744): POST.
            'stations': '/api/v1/tournaments/<slug or id>/stations/',
            'match station (POST)': '/api/v1/tournaments/<slug or id>/matches/<match_id>/station/',
            'registrations (POST)': '/api/v1/tournaments/<slug or id>/registrations/',
            'registration (DELETE)': '/api/v1/tournaments/<slug or id>/registrations/<outside_id or username>/',
            # A game house's own system (inbox 757).
            'houses': '/api/v1/houses/',
            'house structure (GET, PUT)': '/api/v1/houses/<house>/structure/',
            'house tournaments': '/api/v1/houses/<house>/tournaments/',
            'house tournament': '/api/v1/houses/<house>/tournaments/<slug>/',
            'house webhook (GET, PUT, DELETE)': '/api/v1/houses/webhook/',
            'studio': '/api/v1/studio/',
            'teams': '/api/v1/teams/',
            'team': '/api/v1/teams/<id>/',
            'player': '/api/v1/players/<username>/',
            'rankings': '/api/v1/rankings/',
            'whoami': '/api/v1/whoami/',
        },
    }, 'V-ENT partner API')


@api_view(['GET'])
def whoami(request):
    """Which partner this key belongs to and what it may read."""
    from .auth import resolve_key

    key, error = resolve_key(request)
    if error is not None:
        return error
    return _ok({
        'partner': key.partner.name,
        'partner_slug': key.partner.slug,
        'key_name': key.name,
        'scopes': key.scopes,
        'rate_limit_per_minute': key.rate_limit_per_minute,
        'status': key.partner.status,
    }, 'Key is valid.')


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def _event_row(request, e):
    return {
        'id': e.event_id,
        # The address, so a partner can link to the page rather than guess it.
        'slug': e.slug,
        'name': e.name,
        'game': e.game.game_title if e.game_id else None,
        'type': e.event_type,
        'description': e.desc,
        'date': e.event_date,
        'start_time': e.start_time,
        'end_time': e.end_time,
        'registration_opens': e.reg_start_date,
        'registration_closes': e.reg_end_date,
        'location': e.location,
        'link': e.event_link,
        'entry_fee': str(e.entry_fee),
        'logo': _absolute(request, e.logo),
        'banner': _absolute(request, e.banner),
    }


def _readable_events(partner):
    """(events this partner may read, {id: show_on} of the unlisted ones among
    them). Unlisted is an event's private: only a live grant opens it."""
    granted = shows.granted(partner, shows.EVENT)
    qs = (Event.objects
          .filter(Q(is_listed=True) | Q(pk__in=list(granted)), is_active=True)
          .select_related('game'))
    return qs, granted


def _event_show_on(e, granted):
    return None if e.is_listed else granted.get(e.pk)


@api_view(['GET'])
@requires_scope('events:read')
def events_list(request):
    qs, granted = _readable_events(request.partner)
    qs = qs.order_by('-event_date')
    game = request.GET.get('game')
    if game:
        qs = qs.filter(game__game_title__iexact=game)
    return _listed(_page(request, qs, lambda e: _marked(_event_row(request, e),
                                                      _event_show_on(e, granted))),
                   'Events', granted)


@api_view(['GET'])
@requires_scope('events:read')
def event_detail(request, event_id):
    qs, granted = _readable_events(request.partner)
    e = qs.filter(pk=event_id).first()
    if e is None:
        return Response({'status': 'error', 'code': 'EVENT_NOT_FOUND', 'message': 'No such event.',
                         'data': None}, status=status.HTTP_404_NOT_FOUND)
    return _shown(_event_row(request, e), 'Event', _event_show_on(e, granted))


# ---------------------------------------------------------------------------
# Tournaments
# ---------------------------------------------------------------------------

def _tournament_row(request, t):
    from vent_tournament.views import bracket_label

    return {
        'id': t.tournament_id,
        'title': t.tournament_title,
        'game': t.tournament_game.game_title if t.tournament_game_id else None,
        'format': t.bracket_type,
        'format_label': bracket_label(t.bracket_type),
        'visibility': t.tournament_visibility,
        'type': t.tournament_type,
        'starts_at': t.start_date_and_time,
        'ends_at': t.end_date_and_time,
        'entry': t.entry_fee,
        'entry_fee_vc': str(t.entry_fee_price),
        'max_participants': t.max_number_of_teams or t.player_size,
        'min_participants': t.min_number_of_teams,
        'team_size': t.team_size,
        'prize_type': t.prize_type,
        'logo': _absolute(request, t.tournament_logo),
        'banner': _absolute(request, t.tournament_banner),
    }


def _readable_tournaments(partner):
    """(tournaments this partner may read, {id: show_on} of the private ones
    among them). Drafts are nobody else's business, and a private one only the
    partner's whose grant is live."""
    granted = shows.granted(partner, shows.TOURNAMENT)
    qs = (
        Tournament.objects
        .filter(~Q(tournament_visibility='private') | Q(pk__in=list(granted)), is_draft=False)
        .select_related('tournament_game')
    )
    return qs, granted


def _show_on(t, granted):
    return granted.get(t.pk) if t.tournament_visibility == 'private' else None


@api_view(['GET'])
@requires_scope('tournaments:read')
def tournaments_list(request):
    qs, granted = _readable_tournaments(request.partner)
    qs = qs.order_by('-start_date_and_time')
    game = request.GET.get('game')
    if game:
        qs = qs.filter(tournament_game__game_title__iexact=game)
    fmt = request.GET.get('format')
    if fmt:
        from vent_tournament.views import normalize_bracket_type
        qs = qs.filter(bracket_type=normalize_bracket_type(fmt))
    return _listed(_page(request, qs, lambda t: _marked(_tournament_row(request, t),
                                                      _show_on(t, granted))),
                   'Tournaments', granted)


@api_view(['GET'])
@requires_scope('tournaments:read')
def tournament_detail(request, tournament_id):
    qs, granted = _readable_tournaments(request.partner)
    t = qs.filter(pk=tournament_id).first()
    if t is None:
        return _not_found_tournament()
    row = _tournament_row(request, t)
    row['description'] = t.tournament_description
    row['rules'] = t.tournament_rules
    row['prizes'] = [
        {'position': p.position, 'prize_vc': str(p.prize), 'extras': p.extras}
        for p in t.prize_distributions.all().order_by('position')
    ]
    return _shown(row, 'Tournament', _show_on(t, granted))


@api_view(['GET'])
@requires_scope('tournaments:participants:read')
def tournament_participants(request, tournament_id):
    qs, granted = _readable_tournaments(request.partner)
    t = qs.filter(pk=tournament_id).first()
    if t is None:
        return _not_found_tournament()

    qs = (
        TournamentRegistration.objects
        .filter(tournament=t, status='confirmed')
        .select_related('user', 'team')
        .order_by('registered_at')
    )

    def row(r):
        if r.team_id:
            return {'kind': 'team', 'id': r.team_id, 'name': r.team.team_name,
                    'registered_at': r.registered_at}
        return {'kind': 'player', 'id': r.user_id,
                'username': r.user.username if r.user_id else None,
                'country': r.user.country if r.user_id else None,
                'registered_at': r.registered_at}

    return _shown(_page(request, qs, row), 'Participants', _show_on(t, granted))


@api_view(['GET'])
@requires_scope('tournaments:brackets:read')
def tournament_bracket(request, tournament_id):
    qs, granted = _readable_tournaments(request.partner)
    t = qs.filter(pk=tournament_id).first()
    if t is None:
        return _not_found_tournament()

    def name_of(reg):
        if reg is None:
            return None
        if reg.team_id:
            return reg.team.team_name
        return reg.user.username if reg.user_id else None

    matches = (
        BracketMatch.objects
        .filter(tournament=t)
        .select_related('participant_1__team', 'participant_1__user',
                        'participant_2__team', 'participant_2__user',
                        'winner__team', 'winner__user')
        .order_by('round_number', 'match_number')
    )

    rounds = {}
    for m in matches:
        rounds.setdefault(m.round_number, []).append({
            'match_number': m.match_number,
            'participant_1': name_of(m.participant_1),
            'participant_2': name_of(m.participant_2),
            'score_1': m.score_p1,
            'score_2': m.score_p2,
            # [{game, p1, p2}], p1 being participant_1.
            'half_time': m.half_time or [],
            'winner': name_of(m.winner),
            'status': m.status,
            'scheduled_at': m.scheduled_at,
            'started_at': m.started_at,
            'completed_at': m.completed_at,
            # Where it is played; '' while nobody has said.
            'station': m.station,
        })

    return _shown({
        'tournament': t.tournament_id,
        'format': t.bracket_type,
        'rounds': [{'round': r, 'matches': rounds[r]} for r in sorted(rounds)],
    }, 'Bracket', _show_on(t, granted))


@api_view(['GET'])
@requires_scope('tournaments:brackets:read')
def tournament_stats(request, tournament_id):
    """Leaders, each entrant's record and the tournament's records, derived
    from the results the bracket scope already opens (inbox 306)."""
    from vent_tournament import stats

    qs, granted = _readable_tournaments(request.partner)
    t = qs.filter(pk=tournament_id).first()
    if t is None:
        return _not_found_tournament()
    return _shown(dict(stats.compute(t), tournament=t.tournament_id), 'Stats',
                  _show_on(t, granted))


def _readable_tournament(partner, ref):
    """(a tournament this partner may read by slug or id, or None, and the
    grants)."""
    from vent_tournament import lookup

    found = lookup.find(ref)
    if found is None:
        return None, {}
    qs, granted = _readable_tournaments(partner)
    return qs.filter(pk=found.pk).first(), granted


def _not_found_tournament():
    return Response({'status': 'error', 'code': 'TOURNAMENT_NOT_FOUND', 'message': 'No such tournament.',
                     'data': None}, status=status.HTTP_404_NOT_FOUND)


@api_view(['GET'])
@requires_scope('tournaments:structure:read')
def tournament_structure(request, tournament_ref):
    """The stages of a tournament in order (design section 14, item 6)."""
    t, granted = _readable_tournament(request.partner, tournament_ref)
    if t is None:
        return _not_found_tournament()
    stages = []
    for stage in t.stages.order_by('order', 'id'):
        matches = stage.matches.all()
        stages.append({
            'label': stage.label,
            'order': stage.order,
            'format': stage.format,
            'status': stage.status,
            'groups': stage.groups,
            'advances': stage.advances,
            'starts_at': stage.starts_at,
            'ends_at': stage.ends_at,
            'matches_total': matches.count(),
            'matches_done': matches.filter(status__in=('completed', 'walkover_p1', 'walkover_p2')).count(),
        })
    return _shown({'tournament': {'id': t.tournament_id, 'slug': t.slug,
                                  'title': t.tournament_title},
                   'stages': stages}, 'Structure', _show_on(t, granted))


@api_view(['GET'])
@requires_scope('tournaments:structure:read')
def tournament_standings(request, tournament_ref):
    """Each stage's table, ranked by the one ranking function and never
    re-sorted here, so a studio's client shows what the site shows."""
    from vent_tournament import stage_engine

    t, granted = _readable_tournament(request.partner, tournament_ref)
    if t is None:
        return _not_found_tournament()
    return _shown({
        'tournament': {'id': t.tournament_id, 'slug': t.slug, 'title': t.tournament_title},
        'stages': [{'label': s.label, 'format': s.format, 'rows': stage_engine.standings(s)}
                   for s in t.stages.order_by('order', 'id')],
    }, 'Standings', _show_on(t, granted))


# ---------------------------------------------------------------------------
# Stations (inbox 744)
# ---------------------------------------------------------------------------

def _refuse(message, code, http_status=status.HTTP_400_BAD_REQUEST, data=None):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': data},
                    status=http_status)


@api_view(['GET'])
@requires_scope('tournaments:brackets:read')
def tournament_stations(request, tournament_ref):
    """The stations of a tournament and its open matches, with where each is."""
    from vent_tournament import stations

    t, granted = _readable_tournament(request.partner, tournament_ref)
    if t is None:
        return _not_found_tournament()

    return _shown(stations.floor(t), 'Stations', _show_on(t, granted))


def _clashes_for(partner, found):
    """The clash list as this partner may see it. A clash can name a match in a
    tournament joined by a feed; one the partner cannot read says only that
    there is a clash, when, and on which station."""
    from vent_tournament import stations

    qs, _granted = _readable_tournaments(partner)
    readable = set(qs.filter(slug__in=[row['tournament']['slug'] for row in found])
                   .values_list('slug', flat=True))
    return stations.clashes_shown(found, readable)


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope(shows.STATIONS_SCOPE)
def match_station_write(request, tournament_ref, match_id):
    """POST /api/v1/tournaments/<slug or id>/matches/<match_id>/station/

    {"station": name or slug ('' clears), "allow_clash": bool}. Who may is
    `shows.may_set_stations`. Only a station the tournament has set up is taken.
    """
    from vent_tournament import stations

    t, _granted = _readable_tournament(request.partner, tournament_ref)
    if t is None:
        return _not_found_tournament()
    if not shows.may_set_stations(request.partner, t):
        return _refuse('You may not set stations in this tournament.', 'STATIONS_NOT_ALLOWED',
                       status.HTTP_403_FORBIDDEN)
    # Looked up inside this tournament, so another one's match is just missing.
    match = (BracketMatch.objects.select_related('tournament')
             .filter(pk=match_id, tournament=t).first())
    if match is None:
        return _refuse('No such match.', 'MATCH_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    body = request.data
    if not hasattr(body, 'keys') or body.get('station') is None:
        return _refuse('Send `station`: a name or slug, or "" to clear it.', 'STATION_REQUIRED')
    station = inputs.read_text(body, 'station', max_length=60)
    try:
        found = stations.place_by_key(match, station,
                                      allow_clash=inputs.read_bool(body, 'allow_clash'))
    except stations.PlaceRefused as exc:
        message, http_status = stations.REFUSALS[exc.code]
        data = ({'clashes': _clashes_for(request.partner, exc.clashes)}
                if exc.code == 'MATCH_CLASH' else None)
        return _refuse(message, exc.code, http_status, data)
    logger.info('partner %s set the station of match %s (tournament %s) to %r',
                request.partner.slug, match.id, t.pk, match.station)
    return _ok({'match': {'match_id': match.id, 'station': match.station,
                          'scheduled_at': match.scheduled_at, 'status': match.status},
                'clashes': _clashes_for(request.partner, found)}, 'Station set.')


# ---------------------------------------------------------------------------
# Teams and players
# ---------------------------------------------------------------------------

def _team_row(request, team, member_count=None):
    return {
        'id': team.team_id,
        'name': team.team_name,
        'game': team.game.game_title if team.game_id else None,
        'description': team.description,
        'open_to_join': team.allow_membership_requests,
        'member_count': member_count if member_count is not None else team.number_of_members,
        'max_members': getattr(team, 'max_members', None),
        'created': team.creation_date,
        'logo': _absolute(request, team.team_logo),
        'banner': _absolute(request, team.team_banner),
    }


@api_view(['GET'])
@requires_scope('teams:read')
def teams_list(request):
    qs = Teams.objects.select_related('game').order_by('team_name')
    game = request.GET.get('game')
    if game:
        qs = qs.filter(game__game_title__iexact=game)
    return _ok(_page(request, qs, lambda t: _team_row(request, t)), 'Teams')


@api_view(['GET'])
@requires_scope('teams:read')
def team_detail(request, team_id):
    team = Teams.objects.select_related('game').filter(pk=team_id).first()
    if team is None:
        return Response({'status': 'error', 'code': 'TEAM_NOT_FOUND', 'message': 'No such team.',
                         'data': None}, status=status.HTTP_404_NOT_FOUND)

    members = (
        TeamMembers.objects
        .filter(team=team)
        .select_related('user')
        .order_by('join_date')
    )
    row = _team_row(request, team, member_count=members.count())
    row['roster'] = [
        {
            'username': m.user.username,
            'is_captain': m.is_captain,
            'joined': m.join_date,
        }
        for m in members
    ]
    return _ok(row, 'Team')


@api_view(['GET'])
@requires_scope('players:read')
def player_detail(request, username):
    user = Users.objects.filter(username__iexact=username, is_active=True).first()
    if user is None:
        return Response({'status': 'error', 'code': 'PLAYER_NOT_FOUND', 'message': 'No such player.',
                         'data': None}, status=status.HTTP_404_NOT_FOUND)

    profile = getattr(user, 'userprofile', None)
    row = {
        'username': user.username,
        'full_name': user.full_name,
        'country': user.country,
        'city': user.state,
        'joined': user.date_joined,
        'is_founding_member': user.is_founding_member,
        'profile_picture': _absolute(request, profile.profile_picture) if profile else None,
        'description': profile.description if profile else None,
    }

    # Stats are their own scope: a partner may be allowed to see who somebody is
    # without being allowed to see how they have performed.
    if request.partner_key.allows('players:stats:read'):
        played = TournamentRegistration.objects.filter(user=user, status='confirmed').count()
        won = BracketMatch.objects.filter(winner__user=user).count()
        lost = (
            BracketMatch.objects
            .filter(status='completed')
            .filter(**{'participant_1__user': user})
            .exclude(winner__user=user)
            .count()
            + BracketMatch.objects
            .filter(status='completed')
            .filter(**{'participant_2__user': user})
            .exclude(winner__user=user)
            .count()
        )
        row['stats'] = {'tournaments_played': played, 'matches_won': won, 'matches_lost': lost}

    return _ok(row, 'Player')


@api_view(['GET'])
@requires_scope('rankings:read')
def rankings(request):
    """Players ordered by matches won. The same numbers the platform shows."""
    from django.db.models import Count

    rows = (
        BracketMatch.objects
        .filter(status='completed', winner__user__isnull=False)
        .values('winner__user__username', 'winner__user__country')
        .annotate(wins=Count('id'))
        .order_by('-wins')[:100]
    )
    return _ok({
        'generated_at': timezone.now(),
        'results': [
            {'rank': i + 1, 'username': r['winner__user__username'],
             'country': r['winner__user__country'], 'wins': r['wins']}
            for i, r in enumerate(rows)
        ],
    }, 'Rankings')


# ---------------------------------------------------------------------------
# Registrations in (build list B4, inbox 608-8)
# ---------------------------------------------------------------------------

_INTAKE_SAY = {
    'NO_ROWS': 'There are no rows in that list.',
    'TOO_MANY_ROWS': 'That list has too many rows.',
    'TOO_MANY_COLUMNS': 'That list has too many columns.',
    'LIST_NOT_FOUND': 'No list of players was found in that JSON. Send `path` to say where it is.',
    'MAPPING_NOT_AN_OBJECT': '`columns` must be an object of heading to field.',
    'UNKNOWN_FIELD': 'One column points at a field that does not exist.',
    'FIELD_TWICE': 'Two columns point at the same field.',
    'NO_NAME_COLUMN': 'Point at least one column at gamer_tag, username, full_name or email.',
}


def _placing_tournament(request, tournament_ref):
    """(tournament, None) when the key's owner may place entrants in it, else
    (None, the refusal). Both registration doors ask here."""
    from vent_tournament.access import may
    from vent_tournament.lookup import find

    tournament = find(tournament_ref)
    if tournament is None:
        return None, _refuse('No such tournament.', 'TOURNAMENT_NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not may(request.partner.owner, tournament, 'place'):
        return None, _refuse('The owner of this key does not run that tournament.', 'FORBIDDEN',
                             status.HTTP_403_FORBIDDEN)
    return tournament, None


@api_view(['DELETE'])
@permission_classes([AllowAny])
@requires_scope('tournaments:registrations:write')
def tournament_registration_remove(request, tournament_ref, reference):
    """DELETE /api/v1/tournaments/<slug or id>/registrations/<reference>/

    Takes out one this partner's intake added, by its `outside_id` or by
    username. Never somebody who signed up on V-ENT, and nothing once the
    tournament has started or is drawn. A repeat answers `already_gone`.
    """
    from vent_tournament import partner_entries
    from vent_tournament.models import Tournament

    tournament, refusal = _placing_tournament(request, tournament_ref)
    if refusal is not None:
        return refusal
    try:
        with transaction.atomic():
            tournament = Tournament.objects.select_for_update().get(pk=tournament.pk)
            said = partner_entries.take_out(tournament, request.partner, reference)
    except partner_entries.TakeOutRefused as exc:
        return _refuse(exc.message, exc.code, exc.http_status)
    return _ok(said, 'They were already out.' if said['already_gone'] else 'Taken out.')


@api_view(['POST'])
@permission_classes([AllowAny])
@requires_scope('tournaments:registrations:write')
def tournament_registrations_write(request, tournament_ref):
    """POST /api/v1/tournaments/<slug or id>/registrations/ - entrants from any list.

    CEO, 3 December 2026: registrations from "all types of APIs ... arranged in
    any manner". The body is whatever the other app has: the list of players
    anywhere inside it (`path`, dots, says where when there are several), any
    headings. `columns` says which heading is which field
    ({"PSN ID": "gamer_tag", "Mobile": "phone"}); `mapping` names a mapping the
    key's owner saved on the import screen; with neither, the import screen's
    own first guess is used. `preview: true` answers what each row would
    become and writes nothing. The same code as the import screen
    (`vent_tournament.intake`), so a row reads the same whichever door it came
    through, and somebody already in is never added twice.

    The key's owner must be able to place entrants in that tournament.

    A record may carry `outside_id`, the sender's own id for that player, and
    in a team tournament those naming one `team` are put in one team
    (`vent_tournament.partner_entries`).
    """
    from vent_tournament import intake, intake_sources, partner_entries
    from vent_tournament.lookup import find
    from vent_tournament.models import RegistrationIntakeMapping, Tournament

    tournament, refusal = _placing_tournament(request, tournament_ref)
    if refusal is not None:
        return refusal
    owner = request.partner.owner

    body = request.data
    options = body if isinstance(body, dict) else {}
    records = options.get('records', body)
    try:
        table = intake.read_json(records, str(options.get('path') or '')[:200])
        columns = options.get('columns')
        if columns is not None and (not isinstance(columns, dict) or not columns):
            raise intake.IntakeError('MAPPING_NOT_AN_OBJECT')
        if columns is None and options.get('mapping'):
            # rls: a saved mapping is read only through owner=the key's owner.
            name = str(options['mapping'])[:80]
            saved = RegistrationIntakeMapping.objects.filter(owner=owner, name=name).first()
            columns = saved.columns if saved is not None else None
        outside = partner_entries.column(columns, table['headings'])
        chosen = intake_sources.columns_for(columns or {}, table['headings'])
        if outside:
            chosen[outside] = 'ignore'   # read by the book, not kept as a column
        commit = not inputs.read_bool(options, 'preview', default=False)
        with transaction.atomic():
            if commit:
                # Two calls at once would each find the last place in a team free.
                Tournament.objects.select_for_update().get(pk=tournament.pk)
            result = intake.apply(tournament, table['rows'], chosen, commit=commit,
                                  actor=owner, partner=request.partner, outside_column=outside)
    except intake.IntakeError as exc:
        return Response({'status': 'error', 'code': exc.code,
                         'message': _INTAKE_SAY.get(exc.code, 'That list could not be used.'),
                         'data': None}, status=status.HTTP_400_BAD_REQUEST)
    return _ok(result, 'Preview only. Nothing was saved.' if not result.get('committed')
               else 'Registrations received.')
