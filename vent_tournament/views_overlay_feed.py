"""A tournament in the shape a stream overlay consumes.

CEO, 29 August 2026: could an uploaded HTML overlay have its player images, team
logos and standings filled from a live tournament here.

The answer turned on reading a real one. `champion-berserk-generation.html` from
the KON10DR pack is already built the right way and does not know it:

    window.KON = { teams: [ { tag, name, logo, players: [ {ign, id, img} ] } ] }
    window.build = function () { ...renders from KONteam(?t=TAG)... }
    <img src="konasset:/teams/AX.png">   resolved through window.ASSET_MAP

Three things, and every one of them is the thing an overlay needs to be
driveable: a data object, a render function that can be called again, and
assets addressed by name rather than by URL. The only reason that file is not
live is that the data is a literal and the assets are base64 in the same file.

So this endpoint answers in that shape. An overlay written against V-ENT reads
`window.VENT`, and one written against something else needs an adapter of about
fifteen lines. Both are demonstrated in
`V-ENT-FRONTEND/scripts/overlay-probe.mjs`.

Deliberately public and deliberately cheap: an overlay is loaded by OBS on a
machine at a venue, often over a phone hotspot, and polled every few seconds for
hours. It carries nothing that is not already on the public tournament page.
"""

import json

from django.db.models import Count, F, Q
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import place_clock
from .models import (
    BracketMatch, TieFixture, Tournament, TournamentRegistration,
)


def _error(message, code, http=status.HTTP_400_BAD_REQUEST):
    return Response({'status': 'error', 'code': code, 'message': message,
                     'data': {}}, status=http)


def _tournament(key):
    from .lookup import find

    # One resolver, in lookup.py, which reads the slug history; this copy
    # did not (18 September 2026).
    return find(key)


def _format_key(value):
    """The catalogue key for however a format was stored, or ''."""
    from . import formats as format_catalogue
    found = format_catalogue.get(value)
    return found.key if found else ''


def _url(request, image):
    """An absolute URL, because the overlay is loaded by OBS, not by the site.

    A relative path resolves against whatever the overlay was served from, which
    for a file dragged into OBS is the filesystem.
    """
    if not image:
        return ''
    try:
        return request.build_absolute_uri(image.url)
    except Exception:                                       # noqa: BLE001
        return ''


def studio_assets_for(owner, kind, request):
    """What an overlay can pull out of the studio's media library.

    CEO, 3 September 2026: "should still be able to upload images and media
    that they want to be used and assign them to names or text or areas inside
    the overlays so those medias are pulled and shown inside the overlay when
    the overlays are triggered."

    Three shapes, because a designer reaches for different ones:

      `asset.<slot>`  a URL, so `data-vent-src="asset.hero"` fills a picture
                      the designer has already positioned in their own HTML.
      `assets`        a repeat, for a strip of everything uploaded.
      `pictures`      inside a player row; see `_players_of`.

    A slot is one word, typed into an attribute by hand, and the newest asset
    assigned to it wins so an organiser can replace the hero shot at 8pm by
    uploading a new one rather than by editing anything.
    """
    from .models import StudioAsset

    field = 'event' if kind == 'event' else 'tournament'
    rows = StudioAsset.objects.filter(**{field: owner}).select_related('player')

    by_slot = {}
    listed = []
    for row in rows:
        url = _url(request, row.file)
        listed.append({
            'id': row.id,
            'name': row.name,
            'kind': row.kind,
            'url': url,
            'slot': row.slot or '',
            'team_tag': row.team_tag or '',
            'player': row.player.username if row.player_id else '',
        })
        # `rows` is newest first, so the first one to claim a slot is the
        # newest and keeps it.
        if row.slot and row.slot not in by_slot:
            by_slot[row.slot] = url
    return by_slot, listed


def studio_fonts(owner, kind, request):
    """Every font uploaded to this studio, named by its slot.

    CEO, 3 September 2026, asking whether fonts should be uploaded to the
    studio or carried inside the HTML: both, and this is the studio half.

    A font gets a slot exactly as a picture does, and the runtime turns each
    one into a `@font-face` whose family IS the slot. A designer then writes

        font-family: 'hero';

    with no URL to paste and nothing to base64. The organiser decides later
    what hero is, and can change it without the designer re-exporting a file.

    The other half needs no code: a font inlined into the HTML as a data URI
    is just part of the file, always works, and is what the standalone-HTML
    rule already asks for.
    """
    from .models import StudioAsset

    field = 'event' if kind == 'event' else 'tournament'
    rows = (StudioAsset.objects
            .filter(**{field: owner}, kind='font')
            .order_by('-created_at'))

    seen = set()
    out = []
    for row in rows:
        # A slot is what a designer writes, so a font with none cannot be
        # named and is not offered. The newest wins a slot, as with pictures.
        if not row.slot or row.slot in seen:
            continue
        seen.add(row.slot)
        name = (row.file.name or '').lower()
        out.append({
            'slot': row.slot,
            'name': row.name,
            'url': _url(request, row.file),
            # The browser needs to be told the format or it will not use it.
            'format': ('woff2' if name.endswith('.woff2')
                       else 'woff' if name.endswith('.woff')
                       else 'opentype' if name.endswith('.otf')
                       else 'truetype'),
        })
    return out


def player_pictures(owner, kind, request):
    """Extra shots per player, beyond the one on their profile.

    CEO, same message: "should be able to upload more pictures for players
    apart from the ones in their profiles also." An organiser has a proper
    photograph of somebody that the player never uploaded, and a broadcast
    should use it.
    """
    from .models import StudioAsset

    field = 'event' if kind == 'event' else 'tournament'
    out = {}
    rows = (StudioAsset.objects
            .filter(**{field: owner}, kind='image')
            .exclude(player__isnull=True)
            .select_related('player')
            .order_by('-created_at', '-id'))
    for row in rows:
        out.setdefault(row.player.username.lower(), []).append(_url(request, row.file))
    return out


def load_picture_book(user_ids, request):
    """Every picture source for these people, read in two queries.

    `gallery`: {user pk: [url, ...]} the player's RELEASED esports pictures,
    newest first. A row counts only through `UserGallery.is_released` (kind
    esports AND a released_at): an esports row with no released_at was never
    released and is never used. `profile`: {user pk: url} their profile picture.
    """
    from vent_auth.models import UserGallery, UserProfile

    ids = {i for i in user_ids if i}
    gallery, profile = {}, {}
    if not ids:
        return {'gallery': gallery, 'profile': profile, 'ids': ids}
    rows = (UserGallery.objects
            .filter(user_id__in=ids, kind=UserGallery.KIND_ESPORTS, released_at__isnull=False)
            .exclude(image='').order_by('-date_added', '-id'))
    for row in rows:
        if row.is_released:
            url = _url(request, row.image)
            if url:
                gallery.setdefault(row.user_id, []).append(url)
    for row in UserProfile.objects.filter(user_id__in=ids).only('user_id', 'profile_picture'):
        url = _url(request, row.profile_picture)
        if url:
            profile[row.user_id] = url
    book = {'gallery': gallery, 'profile': profile, 'ids': ids}
    if request is not None:
        # One book per request: every later caller (side_identity in the
        # knockout feed, the group tables) finds it here instead of asking the
        # database again for each person. A later, smaller load is MERGED in:
        # replacing the shared book with a one-person book made every caller
        # after it miss and query again (11 December 2026).
        try:
            shared = getattr(request, '_vent_picture_book', None)
            if shared is not None and shared is not book:
                shared['gallery'].update(gallery)
                shared['profile'].update(profile)
                shared['ids'] |= ids
            else:
                request._vent_picture_book = book
        except Exception:
            pass
    return book


def player_picture_urls(user, studio_shots, request, book=None):
    """The ordered pictures of one player: the one place the order is decided.

    1. the studio's own pictures of them for this tournament, newest first (an
       explicit choice by whoever runs it);
    2. their released esports gallery pictures, newest first (the player's own
       picture for organisers to use, CEO inbox 662);
    3. their profile picture.
    Absolute URLs. `studio_shots` is the list `player_pictures` holds for them.
    """
    if book is None:
        shared = getattr(request, '_vent_picture_book', None)
        book = (shared if shared is not None and user.pk in shared['ids']
                else load_picture_book([user.pk], request))
    out = list(studio_shots or [])
    out += [u for u in book['gallery'].get(user.pk, []) if u not in out]
    profile = book['profile'].get(user.pk)
    if profile and profile not in out:
        out.append(profile)
    return out


def picture_user_ids(registrations):
    """The pk of every person these registrations put on the field."""
    from vent_auth.models import TeamMembers
    from .models import SquadMember
    ids, team_ids, squad_ids = set(), set(), set()
    for reg in registrations:
        if reg.squad_id:
            squad_ids.add(reg.squad_id)
        elif reg.team_id:
            team_ids.add(reg.team_id)
        elif reg.user_id:
            ids.add(reg.user_id)
    if team_ids:
        ids.update(TeamMembers.objects.filter(team_id__in=team_ids).values_list('user_id', flat=True))
    if squad_ids:
        ids.update(SquadMember.objects.filter(squad_id__in=squad_ids).values_list('user_id', flat=True))
    return ids


def lineups_for(tournament):
    """Every EAFC lineup submitted for this tournament, by player.

    A list rather than a map so an overlay can repeat over it, and each row
    carries the player it belongs to. Empty and cheap for the tournaments not
    using lineups, which is nearly all of them.
    """
    try:
        from vent_cards.models import Lineup
        from vent_cards.views import serialize_lineup
    except Exception:                                       # noqa: BLE001
        return []
    rows = (Lineup.objects.filter(tournament=tournament)
            .select_related('user').prefetch_related('slots__card'))
    return [serialize_lineup(row) for row in rows]

def player_records(tournament):
    """Each player's OWN record, by username.

    CEO's rule for the Rivalry Series: "a player can win their match while
    their country loses the fixture, and both must record it." The player card
    used to draw the player's name above their SIDE's record, so on production
    it read "Layott 0W 1L" on the day Layott won their match 2-0 and Nigeria
    lost the tie 2-3. That is the one thing the two tables exist to keep apart.

    Empty for a tournament that is not a league, where a player has no record
    of their own and the side's is the only one there is.
    """
    try:
        from .services import league
        rows = league.player_table(tournament)
    except Exception:                                       # noqa: BLE001
        # A graphic must never be taken down by a table that will not compute.
        return {}
    out = {}
    for row in rows:
        name = str(row.get('name') or '')
        if not name:
            continue
        out[name.lower()] = {
            'played': row.get('played', 0),
            'won': row.get('won', 0),
            'drawn': row.get('drawn', 0),
            'lost': row.get('lost', 0),
            'goals_for': row.get('goals_for', 0),
            'goals_against': row.get('goals_against', 0),
        }
    return out


def _players_of(registration, request, extra=None, records=None, book=None):
    """The people a registration puts on the field.

    `extra` is the studio's own pictures of them, keyed by username, so a
    broadcast can use a photograph the organiser took rather than only the
    avatar the player uploaded.
    """
    extra = extra or {}
    records = records or {}
    if registration.squad_id:
        # A side assembled for this tournament. Each player carries the club
        # they actually play for, which is the entire reason a squad exists:
        # a broadcast puts "Nigeria" on the scorebar and the player's own badge
        # on the player card.
        out = []
        members = (registration.squad.members
                   .select_related('user', 'represents_team'))
        for member in members:
            user = member.user
            if user is None:
                continue
            shots = player_picture_urls(user, extra.get((user.username or '').lower(), []),
                                        request, book)
            out.append({
                'ign': user.username,
                'id': str(user.user_id),
                'img': shots[0] if shots else None,
                'pictures': shots,
                'record': records.get((user.username or '').lower())
                          or {'played': 0, 'won': 0, 'drawn': 0, 'lost': 0, 'goals_for': 0, 'goals_against': 0},
                'represents': member.represents_name or (
                    member.represents_team.team_name
                    if member.represents_team_id else ''),
                'represents_logo': (
                    _url(request, member.represents_team.team_logo)
                    if member.represents_team_id else None),
                'is_captain': member.is_captain,
            })
        return out

    if registration.team_id:
        from vent_auth.models import TeamMembers

        rows = (TeamMembers.objects
                .filter(team=registration.team)
                .select_related('user')
                .order_by('pk'))
        out = []
        for row in rows:
            user = row.user
            if user is None:
                continue
            shots = player_picture_urls(user, extra.get((user.username or '').lower(), []),
                                        request, book)
            out.append({
                'ign': user.username,
                'id': str(user.user_id),
                # The profile picture, or the studio's own if the player
                # never uploaded one.
                'img': shots[0] if shots else None,
                'pictures': shots,
                # A club's player represents that club. Carried on every player
                # row and not only on a squad's, because a name that is present
                # on some rows and absent on others fills with '' silently in a
                # repeat, which is the fault this vocabulary exists to prevent.
                'record': records.get((user.username or '').lower())
                          or {'played': 0, 'won': 0, 'drawn': 0, 'lost': 0, 'goals_for': 0, 'goals_against': 0},
                'represents': registration.team.team_name,
                'represents_logo': _url(request, registration.team.team_logo),
                'is_captain': bool(getattr(row, 'is_captain', False)),
            })
        return out

    if registration.user_id:
        user = registration.user
        pics = player_picture_urls(user, extra.get((user.username or '').lower(), []),
                                   request, book)
        return [{
            'ign': user.username,
            'id': str(user.user_id),
            'img': (pics[0] if pics else ''),
            'pictures': pics,
            # Entering alone, so they represent nobody but themselves.
            'record': records.get((user.username or '').lower())
                      or {'played': 0, 'won': 0, 'drawn': 0, 'lost': 0, 'goals_for': 0, 'goals_against': 0},
            'represents': '',
            'represents_logo': None,
            'is_captain': False,
        }]
    return []


def side_identity(registration, request):
    """What a side is called, whichever of the three kinds it is.

    One definition, because a fixture card, the standings and the scorebar all
    name the same nation and two of them reading it from different branches is
    how "Nigeria" becomes "NIGERI" on one graphic and "Team Nigeria" on the
    next. Returns None for a registration that is none of the three, which the
    callers treat as a bye.
    """
    if registration is None:
        return None
    if registration.squad_id:
        squad = registration.squad
        return {
            'tag': (squad.tag or squad.name or '')[:6].upper().replace(' ', ''),
            'name': squad.name,
            'logo': _url(request, squad.logo),
        }
    if registration.team_id:
        name = registration.team.team_name or ''
        return {
            'tag': name[:6].upper().replace(' ', ''),
            'name': name,
            'logo': _url(request, registration.team.team_logo),
        }
    if registration.user_id:
        user = registration.user
        # A player's own photo (B7): a one-on-one knockout's versus card and
        # scorebar show the two people playing. The profile picture the person
        # set, never a guessed address; none set reads as no picture.
        # Through the one picture helper: a released esports picture, then
        # the profile picture (CEO inbox 662).
        pics = player_picture_urls(user, [], request)
        return {
            'tag': (user.username or '')[:6].upper(),
            'name': user.full_name or user.username,
            'logo': pics[0] if pics else '',
        }
    return None


def _standings(tournament):
    """Wins and losses per registration, from the bracket.

    Counted from the matches rather than stored, because a stored table and the
    bracket disagreeing is a scoreboard that is wrong on stream and right in the
    database, which is the worst way round.
    """
    table = {}
    matches = BracketMatch.objects.filter(
        tournament=tournament, status='completed')
    for match in matches:
        for side in (match.participant_1_id, match.participant_2_id):
            if side is None:
                continue
            row = table.setdefault(side, {'played': 0, 'won': 0, 'lost': 0,
                                          'points_for': 0, 'points_against': 0})
            row['played'] += 1
        if match.winner_id:
            table.setdefault(match.winner_id, {
                'played': 0, 'won': 0, 'lost': 0,
                'points_for': 0, 'points_against': 0})['won'] += 1
            loser = (match.participant_2_id if match.winner_id == match.participant_1_id
                     else match.participant_1_id)
            if loser:
                table.setdefault(loser, {
                    'played': 0, 'won': 0, 'lost': 0,
                    'points_for': 0, 'points_against': 0})['lost'] += 1
        if match.participant_1_id:
            row = table[match.participant_1_id]
            row['points_for'] += match.score_p1 or 0
            row['points_against'] += match.score_p2 or 0
        if match.participant_2_id:
            row = table[match.participant_2_id]
            row['points_for'] += match.score_p2 or 0
            row['points_against'] += match.score_p1 or 0
    return table


# ---------------------------------------------------------------------------
# The Rivalry Series: a fixture is two matches and one result
# ---------------------------------------------------------------------------
#
# CEO, 4 September 2026, sending the STREAM ELEMENTS tab of the event flow:
# "make sure they are intrgrate with the tournament model and show information
# based of proper stats from the tournament."
#
# Everything below reads what the platform already computes. `services.league`
# owns the aggregate and both tables, `services.bracket` owns how many seats a
# side fields and who sits in them, and `LeagueRules` owns what a win is worth.
# Nothing here adds a number of its own, because the studio disagreeing with
# the page the players are reading is the failure this whole feed exists to
# prevent, and it would first be noticed on air.

#: The block a tournament that is not an aggregate league carries. Every key
#: present and empty rather than the key absent, so an element draws its own
#: designed empty state instead of falling over a missing name.
BLANK_RIVALRY = {
    'enabled': False,
    'seats': 0,
    'fixtures': [],
    'days': [],
    'table_nations': [],
    'table_players': [],
    'now': None,
}


def _digest(raw):
    """A short, stable fingerprint of a string.

    The version is compared by an element page a few times a second on a venue
    connection, so it stays short. Counts alone will not do here: 3-0 and 2-1
    are the same total and a scorebar that did not redraw between them is
    wrong on screen with nothing to show for it.
    """
    import hashlib

    return hashlib.blake2s(raw.encode('utf-8'), digest_size=8).hexdigest()


def _fixture_points(tie, home_goals, away_goals, rules, stats):
    """What this fixture paid each side, or (0, 0) while it is still open.

    The organiser's own numbers, from the same `LeagueRules` row the table adds
    up, so the points on a result card and the points in the standings cannot
    disagree. A walkover pays what the organiser set for one, which is not
    necessarily what beating somebody is worth.
    """
    if tie.status == 'walkover_p1':
        return stats['walkover_points_winner'], stats['walkover_points_loser']
    if tie.status == 'walkover_p2':
        return stats['walkover_points_loser'], stats['walkover_points_winner']
    if tie.status != 'completed':
        return 0, 0
    if home_goals > away_goals:
        return rules.points_win, rules.points_loss
    if away_goals > home_goals:
        return rules.points_loss, rules.points_win
    return rules.points_draw, rules.points_draw


def _player_name(user):
    """The name a person is drawn under, everywhere.

    The same rule `services.league.player_table` uses, so a name on a fixture
    card is the name in the player table. Two rules would put "tolu" on one
    graphic and "Tolu Adebayo" on the next, in the same minute, on the same
    stream.
    """
    if user is None:
        return ''
    return (getattr(user, 'full_name', None)
            or getattr(user, 'username', None)
            or 'Player %s' % user.pk)


def rivalry_for(tournament, request):
    """The aggregate league, in the shape the Rivalry Series graphics draw.

    Returns `(block, stamp)`. The stamp goes into the feed's version, because
    an element page skips its redraw when the version has not moved and a
    scoreline is exactly the thing that must never be one poll stale.
    """
    from .services import bracket as bracket_service
    from .services import league

    # What makes a tournament an aggregate one: a format decided by a table,
    # whose ties are actually made of more than one match.
    #
    # The second half is read off the DRAWN TIES, not off `_seats_for`.
    # `_seats_for` reads LeagueRules and answers 1 when there is no row, which
    # is right where it is used - a format nobody configured must not silently
    # become an aggregate league, and bracket generation depends on that. But it
    # is wrong here: an organiser who set the format to aggregate and never
    # opened the league settings has ties with two seats in them and would have
    # got a blank score bar, a blank fixture card and two empty tables, on air,
    # with nothing anywhere saying why. That is the state the Rivalry Series
    # tournament was in when this was found.
    #
    # Counting the seats that exist cannot turn a plain round robin into a
    # rivalry, because a plain round robin's ties carry one fixture each or
    # none. `_seats_for` is still the answer before a draw exists, so a
    # tournament configured but not yet drawn reports itself correctly too.
    if not bracket_service.decided_by_table(tournament.bracket_type):
        return dict(BLANK_RIVALRY), ''

    drawn = (TieFixture.objects
             .filter(tie__tournament=tournament)
             .values('tie_id')
             .annotate(seats=Count('id'))
             .order_by('-seats')
             .values_list('seats', flat=True)
             .first())
    seats = drawn if drawn else bracket_service._seats_for(tournament)
    if seats < 2:
        return dict(BLANK_RIVALRY), ''

    rules = league.rules_for(tournament)
    stats = league.stat_settings(tournament)

    ties = list(
        BracketMatch.objects
        .filter(tournament=tournament)
        .select_related('participant_1__team', 'participant_1__user',
                        'participant_1__squad', 'participant_2__team',
                        'participant_2__user', 'participant_2__squad')
        .prefetch_related('fixtures__player_1', 'fixtures__player_2')
        # The organiser's running order first, which is given rather than
        # generated, then the draw. Same ordering as the running order screen,
        # so the fixture list on air is the one the desk is reading.
        .order_by(*BracketMatch.SCHEDULE_ORDER))

    # Which side each player sat for, and in which seat, read off the fixtures
    # actually drawn rather than off the roster. A player who sat seat 2 for
    # Nigeria is in seat 2 of the player table whatever order the squad was
    # built in.
    seat_of = {}
    nation_of = {}

    fixtures = []
    fingerprint = []
    now = None

    for tie in ties:
        home = side_identity(tie.participant_1, request)
        away = side_identity(tie.participant_2, request)
        if home is None or away is None:
            continue                    # a bye has one side and is not a tie

        legs_rows = sorted(tie.fixtures.all(), key=lambda f: f.slot)

        # The running aggregate while a tie is open, and the settled score once
        # it is closed. `league.aggregate` counts only completed seats, which is
        # exactly what a live scorebar should add up; `settle` writes the same
        # total onto the tie, so a walkover's notional scoreline survives here
        # rather than being recomputed as nothing.
        if tie.status == 'completed':
            home_goals, away_goals = tie.score_p1, tie.score_p2
        else:
            home_goals, away_goals = league.aggregate(tie)

        legs = []
        for leg in legs_rows:
            for user, side_name in ((leg.player_1, home['name']),
                                    (leg.player_2, away['name'])):
                if user is not None:
                    seat_of[user.pk] = leg.slot
                    nation_of[user.pk] = side_name
            legs.append({
                'seat': leg.slot,
                'home_player': _player_name(leg.player_1),
                'away_player': _player_name(leg.player_2),
                # The username as well as the name drawn, because the operator
                # types a username into a head to head payload and the player
                # rows under `teams` are keyed by it. A card matching one
                # against the other fills with nothing and looks like a design
                # that did not load.
                'home_player_username': getattr(leg.player_1, 'username', '') or '',
                'away_player_username': getattr(leg.player_2, 'username', '') or '',
                'home_score': leg.goals_1,
                'away_score': leg.goals_2,
                'status': leg.status,
            })
            fingerprint.append('%s:%s:%s-%s:%s' % (
                tie.pk, leg.slot, leg.goals_1, leg.goals_2, leg.status))

        home_points, away_points = _fixture_points(
            tie, home_goals, away_goals, rules, stats)
        decided = tie.status in ('completed', 'walkover_p1', 'walkover_p2')

        fixtures.append({
            'id': tie.pk,
            'status': tie.status,
            'home': dict(home, aggregate=home_goals),
            'away': dict(away, aggregate=away_goals),
            'legs': legs,
            'points': {'home': home_points, 'away': away_points},
            'decided': decided,
            # Which day of the series this is on, and where in that day.
            # The organiser sets both on the running order screen, and the
            # matchday card draws a day of the draw off them. Blank means
            # unscheduled, which is where every fixture starts: a card must
            # then draw its empty state rather than guess a day, because a
            # Saturday draw shown on Friday is worse on air than no card.
            'day': tie.day.isoformat() if tie.day else '',
            'running_order': tie.running_order,
        })
        fingerprint.append('%s:%s:%s-%s:%s:%s' % (
            tie.pk, tie.status, tie.score_p1, tie.score_p2,
            # A fixture moved to another day changes no score and no status, so
            # without these two the matchday card would keep drawing yesterday's
            # order until something else on the feed happened to move.
            tie.day.isoformat() if tie.day else '', tie.running_order))

        if now is None:
            live_leg = next((l for l in legs if l['status'] == 'in_progress'), None)
            if tie.status == 'in_progress' or live_leg is not None:
                # The seat being played, or the next one still to be played, so
                # a graphic left blank in the gap between two matches of the
                # same tie still knows which tie it is on.
                pending = next((l for l in legs
                                if l['status'] != 'completed'), None)
                chosen = live_leg or pending
                now = {'fixture_id': tie.pk,
                       'seat': chosen['seat'] if chosen else None}

    # The two tables, both from `services.league`, which is where every other
    # screen reads them. The nations table is joined back to the sides only for
    # the tag and the badge, which a table row has no way to know.
    identities = {}
    for reg in (tournament.registrations
                .filter(status='confirmed')
                .select_related('team', 'user', 'squad')):
        found = side_identity(reg, request)
        if found is not None:
            identities[reg.id] = found

    table_nations = []
    for row in league.team_table(tournament):
        badge = identities.get(row.get('registration_id')) or {}
        table_nations.append({
            'place': row['position'],
            'name': row['name'],
            'tag': badge.get('tag', ''),
            'logo': badge.get('logo', ''),
            'played': row['played'],
            'won': row['won'],
            'drawn': row['drawn'],
            'lost': row['lost'],
            'goals_for': row['goals_for'],
            'goals_against': row['goals_against'],
            'goal_difference': row['goal_difference'],
            'points': row['points'],
        })

    # The badge of the side a player sat for, keyed by the side's own name,
    # which is the only thing the player table carries about them. Without this
    # a player row can say which nation somebody played for and has no way to
    # show it, and the approved board draws that badge on every row.
    badge_of_side = {}
    for badge in identities.values():
        if badge.get('name') and badge.get('logo'):
            badge_of_side.setdefault(badge['name'], badge['logo'])

    table_players = []
    for row in league.player_table(tournament):
        side = nation_of.get(row.get('user_id'), '')
        table_players.append({
            'place': row['position'],
            'name': row['name'],
            'nation': side,
            'logo': badge_of_side.get(side, ''),
            'seat': seat_of.get(row.get('user_id'), 0),
            'played': row['played'],
            'won': row['won'],
            'drawn': row['drawn'],
            'lost': row['lost'],
            'goals_for': row['goals_for'],
            'goals_against': row['goals_against'],
            'goal_difference': row['goal_difference'],
            'points': row['points'],
        })

    # The days the draw is spread over, in order, numbered the way the venue
    # numbers them. Worked out here rather than in the page: a graphic that
    # counted days itself would disagree with the running order screen the
    # moment a fixture moved, and they are read side by side on the desk.
    days = []
    for stamp in sorted({f['day'] for f in fixtures if f['day']}):
        days.append({
            'date': stamp,
            'number': len(days) + 1,
            'fixtures': [f['id'] for f in fixtures if f['day'] == stamp],
        })

    block = {
        'enabled': True,
        'seats': seats,
        'fixtures': fixtures,
        'days': days,
        'table_nations': table_nations,
        'table_players': table_players,
        'now': now,
    }
    stamp = 'r%s-%s' % (len(fixtures), _digest('|'.join(fingerprint)))
    return block, stamp


# ---------------------------------------------------------------------------
# The run of show, as two cues
# ---------------------------------------------------------------------------

#: What a tournament with no run of show carries, or one whose sheet its
#: organiser has not published. Same reason as BLANK_RIVALRY: an element draws
#: its empty state rather than falling over a name that is not there.
BLANK_RUN_OF_SHOW = {
    'day_label': '',
    'time_zone': '',
    'now': None,
    'next': None,
    # Today's cues in order. Present and empty rather than absent, for the same
    # reason as every other block here: an element reading a name that is not
    # there throws on the way to drawing nothing.
    'items': [],
}


def _starts(value, zone):
    """`starts_time` and `starts_date` beside a raw start."""
    time, date = place_clock.parts(value, zone)
    return {'starts_time': time, 'starts_date': date}


def cue_rows(cues, zone):
    """A run sheet's cues as programme rows, for the public and studio feeds.

    Their times are already the venue's wall clock, and the cues are today's."""
    from django.utils import timezone

    today = place_clock.date_words(timezone.now().astimezone(zone))
    return [
        {
            'title': cue.get('activity') or '',
            'room': cue.get('owner') or '',
            'speaker': cue.get('match') or '',
            'starts_at': cue.get('starts_at'),
            'ends_at': cue.get('ends_at'),
            'starts_time': cue.get('starts_at') or '',
            'starts_date': today,
            'ends_time': cue.get('ends_at') or '',
        }
        for cue in cues
    ]


def _sheet_for_tournament(tournament):
    """This tournament's run of show, or the one belonging to its event.

    A tournament inside an event is usually a segment of that event's day, and
    the organiser writes ONE run of show for the day. Reading the event's sheet
    when the tournament has none of its own is what makes the now and next
    graphic work on a stream from inside a convention without anybody having to
    type the running order twice.
    """
    from .models import RunSheet

    sheet = RunSheet.objects.filter(tournament=tournament).first()
    if sheet is not None:
        return sheet
    link = getattr(tournament, 'event_link', None)
    if link is None or link.event_id is None:
        return None
    return RunSheet.objects.filter(event_id=link.event_id).first()


def _cue(item):
    """One row of the run of show, in the shape the graphic draws.

    `HH:MM` and not an instant, exactly as `views_runsheet` serialises it. A run
    sheet's 13:39 is the clock on the wall of the venue, and converting it to
    the reader's own zone tells a caster in London the wrong time to be on air.
    """
    from .views_runsheet import _hhmm

    return {
        'starts_at': _hhmm(item.starts_at),
        'ends_at': _hhmm(item.ends_at),
        'activity': item.activity,
        'owner': item.owner,
        'match': item.match,
    }


def _sheet_for_event(event):
    """This event's own run of show.

    The event is where a convention's running order is written, and
    `_sheet_for_tournament` already reaches into it for a tournament running
    inside one. This is the same sheet, asked for from the side that owns it.
    """
    from .models import RunSheet

    return RunSheet.objects.filter(event=event).first()


def run_of_show_for_event(event, include_private=False):
    """What is on and what follows, for an EVENT, against the venue clock.

    Same access question and same answer as the tournament version: the studio
    passes True because it is reached only through a session token the
    organiser holds, and the public overlay feed passes False, because a run of
    show carries staff names and when the money is counted.
    """
    return _run_of_show_from_sheet(_sheet_for_event(event), include_private)


def run_of_show_for(tournament, include_private=False):
    """What is on and what follows, from the run sheet, against the venue clock.

    Returns `(block, stamp)`.

    `include_private` is the whole of the access question and it has exactly two
    callers. The studio passes True: it is the organiser's own surface, reached
    only through a session token they hold, and a private sheet is the one they
    are most likely to be running the show from. The public overlay feed passes
    False, because that address is public and a run of show carries staff names
    and when the money is counted. A `link` sheet is private here too: "anybody
    holding the address" is not the same as "anybody who can find the
    tournament".
    """
    from datetime import timezone as _clock

    from django.utils import timezone as _tz

    from .models import RunSheet

    return _run_of_show_from_sheet(_sheet_for_tournament(tournament),
                                   include_private)


def _run_of_show_from_sheet(sheet, include_private=False):
    """The block, from whichever sheet the caller found.

    One implementation, because a tournament's now and next and an event's are
    the same question asked of the same model. Two copies is how one of them
    ends up a day behind the other.
    """
    from datetime import timezone as _clock

    from django.utils import timezone as _tz

    from .models import RunSheet

    if sheet is None:
        return dict(BLANK_RUN_OF_SHOW), ''
    if not include_private and sheet.visibility != RunSheet.PUBLIC:
        return dict(BLANK_RUN_OF_SHOW), ''

    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(sheet.time_zone or 'Africa/Lagos')
    except Exception:                                       # noqa: BLE001
        # A graphic must never be taken down by a zone name. UTC is wrong by
        # an hour rather than blank, and the zone is published beside it so the
        # page can say which clock it is reading.
        zone = _clock.utc

    local = _tz.now().astimezone(zone)
    block = dict(BLANK_RUN_OF_SHOW, time_zone=sheet.time_zone)

    # The day whose date is today, in the venue's zone. A day with no date is a
    # running order and not a set of moments, so it cannot answer "what is on
    # now" and is not guessed at.
    days = list(sheet.days.all())
    day = next((d for d in days if d.date == local.date()), None)
    if day is None:
        return block, _digest('%s|%s|no-day' % (sheet.id, local.date()))

    block['day_label'] = day.label

    clock = local.time()
    all_items = list(day.items.all())
    items = [i for i in all_items if i.starts_at]
    items.sort(key=lambda i: (i.starts_at, i.position, i.id))

    now_item = None
    next_item = None
    for item in items:
        if item.starts_at <= clock:
            now_item = item
        else:
            next_item = item
            break

    # A cue that has ended and has nothing after it yet is a gap, and a gap is a
    # real state on a run sheet. Saying so beats leaving the last thing that
    # happened on screen as though it were still happening.
    if now_item is not None and now_item.ends_at and clock > now_item.ends_at:
        now_item = None

    if now_item is not None:
        block['now'] = _cue(now_item)
    if next_item is not None:
        block['next'] = _cue(next_item)
    # The whole day, so a programme graphic can draw the running order rather
    # than only the two cues either side of now.
    block['items'] = [_cue(i) for i in items]

    # The ids of what is on and what is next are in the stamp deliberately: the
    # sheet does not change when the clock rolls past 14:00, but the graphic
    # has to. Everything else on the day is fingerprinted too, so correcting a
    # cue mid-show reaches the screen on the next poll.
    raw = '%s|%s|%s|%s|' % (sheet.id, day.id,
                            getattr(now_item, 'id', ''),
                            getattr(next_item, 'id', ''))
    raw += '|'.join('%s:%s:%s:%s:%s:%s' % (
        i.id, i.starts_at, i.ends_at, i.activity, i.owner, i.match)
        for i in all_items)
    return block, _digest(raw)


#: The block a tournament with no battle royale stage carries, every key
#: present, so the standings graphic falls through to its other tables.
BLANK_BATTLE_ROYALE = {'enabled': False, 'stage': '', 'rows': [], 'score_by': 'points',
                       'lobbies': 0, 'maps_played': 0, 'next_match': 0}


def _clock(ms):
    """A finishing time as 1:23.456, empty when there is none."""
    if not ms:
        return ''
    minutes, rest = divmod(int(ms), 60000)
    return '%d:%06.3f' % (minutes, rest / 1000)


def battle_royale_for(tournament, logos):
    """The battle royale points table, for the standings graphic (inbox 396).

    The asset library PDF asks for the PUBG and Free Fire tables on air:
    overall standings with placement points, kill points and the total. The
    numbers are `br_engine.standings`, the same rows the public page ranks, so
    the graphic cannot disagree with it. The stage shown is the one running,
    else the last finished, else the first. Returns the block and a stamp.
    """
    from . import br_engine

    stages = [s for s in tournament.stages.order_by('order', 'id') if br_engine.is_br(s)]
    if not stages:
        return dict(BLANK_BATTLE_ROYALE), ''
    # A stage whose lobbies are drawn is the one being played, results or not.
    stage = (next((s for s in stages if s.status == 'running'), None)
             or next((s for s in stages if s.drawn_at and s.status != 'complete'), None)
             or next((s for s in reversed(stages) if s.status == 'complete'), None)
             or stages[0])
    try:
        ranked = br_engine.standings(stage)
    except Exception:                                       # noqa: BLE001
        # A graphic is never taken down by a lookup; the empty block draws the
        # other tables or the designed empty state.
        return dict(BLANK_BATTLE_ROYALE), ''
    rows = [{
        'rank': r['rank'],
        'name': r['name'],
        'logo': logos.get(r['registration_id'], ''),
        # A lobby nobody named is called by its number, as on the site.
        'lobby': r['lobby_name'] or 'Lobby %s' % r['lobby'],
        'lobby_number': r['lobby'],
        'maps_played': r['maps_played'],
        'booyahs': r['booyahs'],
        'kills': r['kills'],
        'placement_points': r['placement_points'],
        'kill_points': r['kill_points'],
        # What the total holds besides placing and kills: placing, kills and
        # this add up to `points`.
        'other_points': round(r['bonus'] - r['penalty'] + r['carried'], 2),
        'bonus': r['bonus'], 'penalty': r['penalty'], 'carried': r['carried'],
        'points': r['points'],
        # The figure this stage is ranked by, ready to print.
        'score': _clock(r['time_ms']) if r['score_by'] == 'time' else r['points'],
        'champion': bool(r['champion']),
    } for r in ranked]
    # The next one to play, and 0 once every match of the stage is in: a graphic
    # saying "Match 4" after the last of three announces one nobody will play.
    won = {r['lobby'] for r in ranked if r['champion']}
    waiting = [m.number for lobby in stage.br_lobbies.prefetch_related('maps')
               if stage.status != 'complete' and not br_engine.lobby_finished(lobby, won)
               for m in lobby.maps.all() if m.status != 'entered']
    next_match = min(waiting, default=0) if stage.drawn_at else 1
    stamp = '%s:%s:%s:%s:%s:%s' % (stage.id, next_match, len(rows), sum(r['points'] for r in rows),
                                sum(r['kills'] for r in rows), sum(r['time_ms'] for r in ranked))
    return {'enabled': True, 'stage': stage.label, 'rows': rows,
            'score_by': ranked[0]['score_by'] if ranked else 'points',
            'lobbies': len({r['lobby'] for r in ranked}),
            'maps_played': max((r['maps_played'] for r in ranked), default=0),
            'next_match': next_match}, stamp


def bracket_for(tournament, request=None, shots=None, book=None, labels=None):
    """Every drawn stage's matches, as the public bracket describes them (P1e).

    CEO, 16 October 2026: "i aprove the design". Section 14b: "Brackets on
    stream draw from slots, placeholders included". The same rows the bracket
    page reads (`match_shape.rounds_of`), each seat saying where it comes from,
    so a graphic can name "Winner of Round 2, match 1" or "Groups: group A,
    place 1" before anybody has played, and can never disagree with the page.
    Public fields only: no room codes.
    """
    from . import match_shape

    def rounds(qs):
        matches = list(match_shape.select_related(qs).order_by('round_number', 'match_number'))
        return match_shape.rounds_of(matches) if matches else []

    stages = [s for s in tournament.stages.all() if s.drawn_at]
    if not stages:
        found = rounds(tournament.bracket_matches.all())
        return [{'stage_id': None, 'label': '', 'format': tournament.bracket_type,
                 'status': tournament.status, 'rounds': found}] if found else []
    out = []
    for s in stages:
        found = rounds(s.matches.all())
        if found:
            out.append({'stage_id': s.id, 'label': s.label, 'format': s.format,
                        'status': s.status, 'rounds': found})
    _attach_pictures(tournament, out, request, shots, book)
    # The match for third carries no marker of its own in the bracket rows, so
    # the one rule in `knockout_feed.Labels` marks it.
    from .knockout_feed import Labels
    labels = labels or Labels(tournament.pk)
    for stage in out:
        for rnd in stage['rounds']:
            for m in rnd['matches']:
                m['is_third_place'] = m['match_id'] in labels.third_ids
    return out


def _attach_pictures(tournament, bracket, request, shots=None, book=None):
    """A `picture` on every bracket entrant, from the same `side_identity`
    the teams list uses, so a name never shows without its image. Absolute
    URL, or None when the side has none. Needs the request for absolute URLs;
    without one (a caller with no request) pictures are None."""
    entrants = [m[k] for stage in bracket for rnd in stage['rounds']
                for m in rnd['matches'] for k in ('participant_1', 'participant_2', 'winner')
                if m.get(k)]
    regs = {r.id: r for r in TournamentRegistration.objects
            .filter(id__in={e['registration_id'] for e in entrants})
            .select_related('team', 'user', 'squad')}
    for e in entrants:
        e['picture'] = (side_picture(regs.get(e['registration_id']), request, shots, book)
                        if request else None)


def _bracket_stamp(bracket):
    """Moves when a seat fills, a score changes or a stage is drawn: the
    version alone counted wins, so a playoff drawn early, or a seat filled
    from a group, left every bracket graphic on its first frame."""
    parts = []
    for stage in bracket:
        for rnd in stage['rounds']:
            for m in rnd['matches']:
                parts.append('%s:%s:%s:%s:%s:%s' % (
                    m['match_id'], m['status'], (m['participant_1'] or {}).get('registration_id'),
                    (m['participant_2'] or {}).get('registration_id'), m['score_p1'], m['score_p2']))
    return _digest('|'.join(parts)) if parts else ''


def side_picture(registration, request, shots=None, book=None):
    """The one picture a graphic draws beside a name, or None.

    A person entering alone: the first of `player_picture_urls` (studio, then
    released esports, then profile). A team or squad: its logo. Absolute URL, built by the same
    helpers as the rest of the feed.
    """
    if registration is None:
        return None
    if registration.user_id and not registration.team_id and not registration.squad_id:
        pics = player_picture_urls(
            registration.user, (shots or {}).get((registration.user.username or '').lower(), []),
            request, book)
        return pics[0] if pics else None
    identity = side_identity(registration, request)
    return (identity or {}).get('logo') or None


def _group_name(number):
    """"Group A" for group 1, as the bracket page and the console name it."""
    return 'Group %s' % (chr(64 + number) if 1 <= number <= 26 else number)


def groups_for(tournament, request, shots=None, book=None):
    """Every drawn group stage's tables, for the group table graphic.

    The rows come from `stage_engine.standings`, the one ranking function the
    partner API and the site read, and are never re-sorted here, so a graphic
    cannot show a different order from the page. A stage counts as a group
    stage when its rows carry a group number (a plain league has none).
    `qualifying` is the top `advances` places of each group, the stage's own
    "through per group" setting, so the graphic can mark who is going through
    without knowing the rule. Always a list, empty when there is no group stage.
    """
    from . import stage_engine
    from .stage_settings import is_table

    out = []
    for stage in tournament.stages.order_by('order', 'id'):
        if stage.drawn_at is None:
            continue
        only = ''
        rows = [r for r in stage_engine.standings(stage) if r.get('group')]
        if not rows and is_table(stage.format):
            # A league, or groups of one, is one table and reads as one.
            rows = [dict(r, group=1) for r in stage_engine.standings(stage) if 'points' in r]
            only = stage.label or 'Table'
        if not rows:
            continue
        open_groups = set(stage.matches.exclude(status__in=stage_engine.TERMINAL)
                          .values_list('group_number', flat=True))
        regs = {r.id: r for r in TournamentRegistration.objects
                .filter(id__in=[r['registration_id'] for r in rows])
                .select_related('team', 'user', 'squad')}
        through = stage.advances or 0
        by_group = {}
        for row in rows:
            by_group.setdefault(row['group'], []).append(row)
        tables = []
        for number in sorted(by_group):
            table = []
            # Nobody holds a qualifying place before a ball is kicked, and
            # nobody has qualified until the group is over.
            started = any(r['played'] for r in by_group[number])
            over = started and not open_groups & {number, None}
            for position, row in enumerate(by_group[number], start=1):
                identity = side_identity(regs.get(row['registration_id']), request) or {}
                table.append({
                    'place': position,
                    'won': row['wins'],
                    'drawn': row['draws'],
                    'lost': row['losses'],
                    'qualified': over and position <= through,
                    'position': position,
                    'registration_id': row['registration_id'],
                    'tag': identity.get('tag', ''),
                    'name': row['name'],
                    'handle': row['handle'],
                    'logo': identity.get('logo', ''),
                    'picture': side_picture(regs.get(row['registration_id']), request, shots, book),
                    'seed': row['seed'],
                    'played': row['played'],
                    'wins': row['wins'],
                    'draws': row['draws'],
                    'losses': row['losses'],
                    'goals_for': row['goals_for'],
                    'goals_against': row['goals_against'],
                    'goal_difference': row['goal_difference'],
                    'points': row['points'],
                    'qualifying': started and position <= through,
                })
            tables.append({'group_number': number, 'name': only or _group_name(number),
                           'finished': over, 'rows': table})
        out.append({'stage_id': stage.id, 'label': stage.label, 'format': stage.format,
                    'status': stage.status, 'through_per_group': through, 'groups': tables})
    return out


def flat_groups(group_stages):
    """`groups` in the feed: one object per group, across every group stage,
    `{group_number, name, stage_id, rows}` (what the group table overlays read).
    The per-stage blocks stay available as `group_stages`."""
    return [{'group_number': g['group_number'], 'name': g['name'],
             'stage_id': block['stage_id'], 'finished': g['finished'], 'rows': g['rows']}
            for block in group_stages for g in block['groups']]


def group_records(flat):
    """Each entrant's group stage standing, from the rows of `flat_groups`:
    `{registration_id: row + group, group_name, place, record}`. The one source
    of the numbers for head to head and for the sides of `match` and `next`, so
    the two can never differ."""
    out = {}
    for g in flat:
        for r in g['rows']:
            record = {k: r[k] for k in (
                'played', 'wins', 'draws', 'losses', 'goals_for', 'goals_against',
                'goal_difference', 'points', 'qualifying', 'qualified')}
            record.update({'won': r['wins'], 'drawn': r['draws'], 'lost': r['losses'],
                           'group': g['group_number'], 'group_number': g['group_number'],
                           'place': r['position']})
            out[r['registration_id']] = dict(
                r, group=g['group_number'], group_name=g['name'], place=r['position'],
                record=record)
    return out


def head_to_head_for(tournament, groups):
    """For each knockout match with both sides known, each side's group stage
    record and the result where the two already met in a group.

    The records are the rows `groups_for` built (passed in, never recomputed),
    so a head to head graphic and a group table cannot disagree. Only a
    stage outside the group stages counts as a knockout; a match with an empty
    seat is left out until both sides exist. Empty before the knockout is drawn.
    """
    from .models import BracketMatch

    record = group_records(flat_groups(groups))
    group_stage_ids = {block['stage_id'] for block in groups}
    if not record:
        return []

    met = {}
    for m in BracketMatch.objects.filter(
            stage_id__in=group_stage_ids, group_number__isnull=False,
            status__in=('completed', 'walkover_p1', 'walkover_p2'),
            participant_1__isnull=False, participant_2__isnull=False):
        met[frozenset((m.participant_1_id, m.participant_2_id))] = m

    def side(registration_id):
        r = record.get(registration_id)
        if r is None:
            return {'registration_id': registration_id, 'group': None, 'group_name': None,
                    'place': None, 'record': None, 'logo': '', 'picture': None, 'name': '', 'tag': ''}
        # The GROUP STAGE record, never a league or player record. `won`,
        # `drawn`, `lost` are the same numbers as `wins`, `draws`, `losses`,
        # under the names the overlays read. `group_record` is the same dict.
        rec = r['record']
        return {
            'registration_id': registration_id, 'name': r['name'], 'tag': r['tag'],
            'handle': r['handle'], 'logo': r['logo'], 'picture': r['picture'],
            'group': r['group'], 'group_number': r['group'],
            'group_name': r['group_name'], 'place': r['place'],
            'record': rec, 'group_record': rec,
        }

    out = []
    knockouts = [s for s in tournament.stages.order_by('order', 'id')
                 if s.drawn_at and s.id not in group_stage_ids]
    for stage in knockouts:
        for m in stage.matches.filter(participant_1__isnull=False,
                                      participant_2__isnull=False
                                      ).order_by('round_number', 'match_number'):
            earlier = met.get(frozenset((m.participant_1_id, m.participant_2_id)))
            sides = [side(m.participant_1_id), side(m.participant_2_id)]
            met_row = None
            if earlier is not None:
                score = {earlier.participant_1_id: earlier.score_p1,
                         earlier.participant_2_id: earlier.score_p2}
                met_row = {'stage': _group_name(earlier.group_number).upper(),
                           'home': {'name': sides[0]['name'], 'score': score[m.participant_1_id]},
                           'away': {'name': sides[1]['name'], 'score': score[m.participant_2_id]}}
            out.append({
                'home': sides[0], 'away': sides[1], 'met': met_row,
                'match_id': m.id,
                'match': {'match_id': m.id, 'stage_id': stage.id, 'stage': stage.label,
                          'round_number': m.round_number, 'match_number': m.match_number,
                          'bracket_side': m.bracket_side, 'status': m.status},
                'sides': sides,
                'met_in_group': None if earlier is None else {
                    'group': earlier.group_number, 'group_name': _group_name(earlier.group_number),
                    'participant_1_registration_id': earlier.participant_1_id,
                    'participant_2_registration_id': earlier.participant_2_id,
                    'score_p1': earlier.score_p1, 'score_p2': earlier.score_p2,
                    'winner_registration_id': earlier.winner_id,
                },
            })
    return out


def _groups_stamp(groups):
    """Moves when any table cell, order or qualifying flag moves."""
    parts = []
    for stage in groups:
        for g in stage['groups']:
            for r in g['rows']:
                parts.append('%s:%s:%s:%s:%s:%s:%s' % (
                    g['group_number'], r['position'], r['registration_id'], r['played'],
                    r['points'], r['goal_difference'], r['goals_for']))
    return _digest('|'.join(parts)) if parts else ''


#: How many matches the feed's `live` list carries.
LIVE_ROWS = 8


def live_matches_for(tournament, limit=LIVE_ROWS):
    """The matches a graphic means by "live": playing now, then up next, then
    just played.

    Every match in progress comes first, so one being played is never pushed
    off the list. Then what is next, in the order it will be played
    (`BracketMatch.SCHEDULE_ORDER`): matches whose two sides are known before
    matches still waiting for a winner, because a semi-final with no names is
    not "up next" while round one is still being played, and a running order
    set for round one only leaves the later rounds at 0, which sorts first.
    Then the latest results, newest first. A
    graphic showing ONLY matches in progress is blank for most of a matchday:
    on a Rivalry Series day an operator puts the fixture list up between ties
    and used to get nothing at all.

    It used to be one query ordered by the status WORD and cut at eight.
    'completed' sorts before 'in_progress', so once eight results were in,
    every row was a finished match and the match being played was gone from
    the list (measured 3 December 2026 for the Challengers Cup, 64 players,
    up to five stations at once).
    """
    rows = (BracketMatch.objects.filter(tournament=tournament)
            .select_related('participant_1__team', 'participant_1__user',
                            'participant_1__squad', 'participant_2__team',
                            'participant_2__user', 'participant_2__squad'))
    out = list(rows.filter(status='in_progress').order_by(*BracketMatch.SCHEDULE_ORDER)[:limit])
    scheduled = rows.filter(status='scheduled')
    both_known = Q(participant_1__isnull=False, participant_2__isnull=False)
    for part in (scheduled.filter(both_known), scheduled.exclude(both_known)):
        if len(out) < limit:
            out += list(part.order_by(*BracketMatch.SCHEDULE_ORDER)[:limit - len(out)])
    if len(out) < limit:
        # A walkover, and a match neither side came to, ended too. A free pass
        # (one side only) is no result.
        ended = Q(status='completed') | (Q(status__in=('walkover_p1', 'walkover_p2', 'bye')) & both_known)
        out += list(rows.filter(ended)
                    .order_by(F('completed_at').desc(nulls_last=True),
                              '-round_number', '-match_number')[:limit - len(out)])
    return out


def _prize_pool_label(tournament):
    """The prize pool as a graphic prints it, or ''."""
    from .money import amount_label
    rows = list(tournament.prize_distributions.all()) if tournament.pk else []
    code = (tournament.prize_currency or 'VC').upper()
    typed = [r.amount_original for r in rows
             if r.amount_original is not None and (r.currency or 'VC').upper() == code]
    if typed and code != 'VC':
        return amount_label(sum(typed), code)
    coins = sum((r.prize or 0) for r in rows)
    return amount_label(coins, 'VC') if coins else ''


@api_view(['GET'])
def overlay_feed(request, tournament_id):
    from . import match_shape
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    # The studio's own pictures of these players, and whatever the organiser
    # assigned to a name an overlay can address.
    extra_shots = player_pictures(tournament, 'tournament', request)
    records = player_records(tournament)
    lineups = lineups_for(tournament)
    asset_slots, asset_list = studio_assets_for(tournament, 'tournament', request)
    fonts = studio_fonts(tournament, 'tournament', request)

    # The aggregate league, and the running order. Both carry a stamp of their
    # own so the version below moves when a scoreline or a cue does.
    rivalry, rivalry_stamp = rivalry_for(tournament, request)
    # False on purpose: this endpoint is public. See `run_of_show_for`, which
    # is called again by the studio with the organiser's own token behind it.
    run_of_show, run_stamp = run_of_show_for(tournament, include_private=False)

    registrations = (TournamentRegistration.objects
                     .filter(tournament=tournament)
                     # Somebody still waiting to be let in is not on air.
                     .filter(status='confirmed')
                     .select_related('team', 'user', 'squad')
                     # A fixed order: the feed's version is a digest of the rows.
                     .order_by('id'))

    book = load_picture_book(picture_user_ids(registrations), request)
    table = _standings(tournament)

    teams = []
    logos = {}
    for registration in registrations:
        identity = side_identity(registration, request)
        if identity is None:
            continue

        stats = table.get(registration.id, {})
        logos[registration.id] = identity['logo']
        teams.append({
            # `tag` is what an overlay is pointed at with `?t=`, so it has to be
            # short, stable and unique inside one tournament.
            'tag': identity['tag'],
            'registration_id': registration.id,
            'name': identity['name'],
            'logo': identity['logo'],
            'players': _players_of(registration, request, extra_shots, records, book),
            'played': stats.get('played', 0),
            'won': stats.get('won', 0),
            'lost': stats.get('lost', 0),
            'points_for': stats.get('points_for', 0),
            'points_against': stats.get('points_against', 0),
        })

    # Best record first, which is the order a standings overlay wants without
    # having to sort it itself.
    teams.sort(key=lambda t: (-t['won'], t['lost'], -t['points_for']))
    for place, team in enumerate(teams, start=1):
        team['place'] = place

    # Who is playing, not only what the score is. This used to carry the round,
    # the match number, the status and the score and nothing else, so the
    # bracket graphic went on air reading "R2  0 - 0" and named nobody. A
    # scoreline with no names tells an audience less than no graphic at all.
    def _side(registration):
        if registration is None:
            return ''
        # The name the bracket and the tree on stream show (a person's full
        # name), never the username (17 October 2026).
        from .match_shape import names
        return names(registration)[0] or ''

    def _slot(m, side):
        return next((row for row in match_shape.slot_rows(m) if row['slot'] == side), None)

    from . import knockout_feed
    # What each match is called, asked once and handed to every block below.
    labels = knockout_feed.Labels(tournament.pk)
    live_matches = live_matches_for(tournament)
    match_shape.attach_slots(live_matches)
    live = [
        {
            'round': m.round_number,
            'round_label': labels.label(m),
            'group_name': _group_name(m.group_number) if m.group_number else '',
            'match': m.match_number,
            'status': m.status,
            'home': _side(m.participant_1),
            'away': _side(m.participant_2),
            # Where an empty side comes from, for the placeholder (P1e).
            'home_slot': _slot(m, 1),
            'away_slot': _slot(m, 2),
            'home_shown': match_shape.side_shown(m, 1),
            'away_shown': match_shape.side_shown(m, 2),
            'score': [m.score_p1 or 0, m.score_p2 or 0],
            # The same score with nothing in it until the match starts, and a
            # word for where the match is: a list drew "0 : 0" beside every
            # match nobody had played (overlay packs, 24 December 2026).
            'score_now': ([m.score_p1 or 0, m.score_p2 or 0]
                          if match_shape.has_score(m) else []),
            'penalties': ([m.penalties_p1 or 0, m.penalties_p2 or 0]
                          if m.penalties_p1 or m.penalties_p2 else []),
            'winner': ('' if not m.winner_id else 'home' if m.winner_id == m.participant_1_id
                       else 'away' if m.winner_id == m.participant_2_id else ''),
            'note': match_shape.outcome_note(m),
            'state': match_shape.state_word(m),
        }
        for m in live_matches
    ]

    # The people who paid for the banners. The event feed carried them from
    # the day it was written and the tournament feed did not, so a sponsor
    # wall existed for one kind of thing V-ENT runs and not the other.
    sponsors = [
        {'name': s.name, 'logo': _url(request, s.logo), 'website': s.website or ''}
        for s in tournament.sponsors.all()
    ]

    battle_royale, br_stamp = battle_royale_for(tournament, logos)

    from . import on_air as on_air_rules
    knockout = knockout_feed.block(tournament, request, labels)
    # Whether a broadcast of this tournament is live, and nothing else about it:
    # a page following the broadcast (opened with no `?s=`) reloads when this
    # turns on, and the server then hands it that broadcast's own feed. The
    # broadcast's token is its feed's credential and is never in this public
    # one (inbox 695).
    from .models import BroadcastSession
    broadcast_live = BroadcastSession.objects.filter(tournament=tournament,
                                                     status='live').exists()

    # The bracket drawn from its seats, and the one list of what happened
    # (P1e). Both are public facts; the list never says who recorded a result.
    from . import happenings
    bracket = bracket_for(tournament, request, extra_shots, book, labels)
    happened = happenings.rows(tournament)
    groups = groups_for(tournament, request, extra_shots, book)
    head_to_head = head_to_head_for(tournament, groups)
    records = group_records(flat_groups(groups))
    on_air_data = on_air_rules.for_tournament(tournament, request, records, labels)

    response = Response({'status': 'success', 'data': {
        'tournament': {
            'title': tournament.tournament_title,
            'slug': tournament.slug,
            'game': getattr(tournament.tournament_game, 'game_title', ''),
            'logo': _url(request, tournament.tournament_logo),
            'banner': _url(request, tournament.tournament_banner),
            # The prize as the organiser announced it ("₦500,000"), for a
            # design wired to the prize pool.
            'prize_pool': _prize_pool_label(tournament),
            'starts_at': tournament.start_date_and_time,
            # The same, as a design prints it, on the clock of the place.
            **_starts(tournament.start_date_and_time, place_clock.zone_of(tournament)),
            # Where it is being played. Under the same name the event feed
            # already answers to, so a graphic that draws a venue does not have
            # to know which of the two it is looking at. The play area frame
            # names the room, and had nothing to name it with.
            'venue': tournament.tournament_location or '',
            # What it is played as, so the studio's explainer plays this
            # tournament's own format (inbox 476): the catalogue key, and the
            # format of each stage in order when it runs in stages. Groups
            # into a playoff is one explainer, and only the stages say so.
            'format': _format_key(tournament.bracket_type),
            'stage_formats': [_format_key(s.format) or s.format
                              for s in tournament.stages.order_by('order', 'id')],
        },
        'teams': teams,
        # Every lineup submitted for this tournament, keyed by the player who
        # picked it, so an uploaded overlay can draw a team sheet without a
        # second request. Empty for a tournament not using lineups, which is
        # almost all of them.
        'lineups': lineups,
        'live': live,
        'sponsors': sponsors,
        # The aggregate league: fixtures with both legs, the two tables, and
        # which seat is being played. `enabled` is false and everything else is
        # empty for a tournament that is not one, so a graphic pointed at the
        # wrong tournament draws its empty state instead of nothing at all.
        'rivalry': rivalry,
        # The battle royale points table, for a tournament with a battle
        # royale stage; `enabled` false and empty otherwise (inbox 396).
        'battle_royale': battle_royale,
        # Every drawn stage, as the bracket page draws it, with each seat's
        # source for the placeholder (P1e).
        'bracket': bracket,
        # Every group, one object each, in table order with who goes through;
        # `[]` when there is no group stage. `group_stages` is the same by stage.
        'groups': flat_groups(groups),
        'group_stages': groups,
        # Each knockout match's two sides with their group record and the
        # group result between them; `[]` until the knockout is drawn.
        'head_to_head': head_to_head,
        # A knockout's own block (B8): stations now and next, the rounds with
        # halves, today's results, places with prizes and who goes through,
        # the champion and the MVP. See knockout_feed.py.
        'knockout': knockout,
        # The match on air, and the one behind it, for a design wired to the
        # score and the players (inbox 670). A broadcast's own feed replaces it.
        'on_air': on_air_data,
        'broadcast_live': broadcast_live,
        # What happened, newest first: results (and whether each still
        # stands), stages started and finished, places sent, the winner.
        'happenings': happened,
        # What is on and what follows, from the run of show. Empty here unless
        # the organiser published the sheet; the studio gets it either way.
        'run_of_show': run_of_show,
        # What an uploaded overlay can pull: `asset.<slot>` for a picture the
        # designer positioned themselves, and `assets` for a strip of them.
        'asset': asset_slots,
        'assets': asset_list,
        # Fonts the organiser uploaded, each named by its slot. The
        # runtime turns these into @font-face rules.
        'fonts': fonts,
        # What a polling overlay compares to know whether to redraw. Cheaper
        # than diffing the whole payload, and it is the only thing an overlay
        # running for six hours on a hotspot should have to think about.
        # A lineup lives in another table entirely, so nothing above moves when
        # a player changes their squad. Without this the version never changed,
        # the element page's `if version === last: return` skipped every
        # redraw, and the squad depth graphic froze on the first lineup it ever
        # saw. Found on production by changing a lineup and watching the
        # overlay not follow, which is the CEO's whole ask for that graphic:
        # "updated automatically for each player".
        #
        # The count alone is not enough: swapping one card for another leaves
        # it identical. The latest `updated_at` is what actually moves.
        #
        # The last two are the Rivalry Series blocks, and they are here for the
        # same reason the lineup stamp is. Nothing above moves when a seat's
        # goals change: `teams` counts bracket wins, not tie goals, so a 3-0
        # becoming 3-1 left the version identical and every fixture card,
        # result card and standings table on air would have kept its first
        # frame for the rest of the day. A run sheet is worse again, because
        # its cue changes with the clock and not with any row at all.
        'version': '%s-%s-%s-%s-%s-%s-%s' % (
            len(teams),
            sum(t['played'] + t['points_for'] for t in teams),
            len(asset_list),
            len(lineups),
            max([str(l.get('updated_at') or '') for l in lineups] or ['']),
            rivalry_stamp,
            run_stamp) + ('-' + br_stamp if br_stamp else '')
        + '-%s-%s' % (_bracket_stamp(bracket), happenings.stamp(tournament))
        + '-' + _groups_stamp(groups)
        # Every name, logo and picture the rows carry: a rename alone left the
        # version standing, so nothing on air redrew.
        + '-' + _digest(json.dumps(teams, sort_keys=True, default=str))
        + '-' + _digest('|'.join('%s:%s:%s' % (h['match']['match_id'], h['sides'][0]['registration_id'], h['sides'][1]['registration_id']) for h in head_to_head))
        + '-' + knockout_feed.stamp(knockout)
        + '-' + on_air_rules.stamp(on_air_data)
        + ('-L' if broadcast_live else ''),
    }, 'message': ''})

    # The match THIS link shows, attached after the shared document so a pin
    # changes nothing anybody else reads. The studio feed asks for its own.
    if not getattr(request._request, '_vent_no_link', False):
        live = BroadcastSession.objects.filter(tournament=tournament, status='live').order_by('-id').first()
        link = on_air_rules.for_link(tournament, request, live, records, labels)
        data = response.data['data']
        data.update(link)
        data['version'] += '-' + on_air_rules.link_stamp(link)
    return response


# ---------------------------------------------------------------------------
# The same feed, for an event
# ---------------------------------------------------------------------------
#
# An event overlay is pointed at this by `serve_overlay`. Without it the
# runtime would fetch a 404 every four seconds and the overlay would sit on
# screen showing whatever placeholder text the designer drew - which looks
# like a working overlay with stale data rather than a broken one, and is
# therefore the worse failure.
#
# An event has no bracket. What it has is a programme, a door count, ticket
# sales and the people who paid for the banners, so those are the names.

@api_view(['GET'])
def event_overlay_feed(request, event_id):
    """GET /event/<id>/overlay-feed/ - what an event overlay fills itself from.

    Public for the same reason the overlay itself is: a browser source in OBS
    has no session and cannot sign in. Nothing here is private - it is the
    same programme and sponsor list the public event page shows.
    """
    from django.utils import timezone as _tz
    from vent_event.models import Event, EventSession, Sponsor, Ticket

    from vent_event.refs import event_by_ref

    event = event_by_ref(event_id)
    if event is None:
        return _error('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    now = _tz.now()

    # Whatever the organiser assigned to a name an overlay can address.
    asset_slots, asset_list = studio_assets_for(event, 'event', request)
    fonts = studio_fonts(event, 'event', request)

    # What is on, and what follows it. Read from the programme rather than
    # typed by an operator, so a screen behind a stage cannot disagree with the
    # schedule the audience is holding.
    #
    # `stage` is the model's name for the room. An earlier draft of this read
    # `.room`, which does not exist, so every overlay would have shown an empty
    # room for ever and looked like a design problem rather than a typo.
    sessions = list(EventSession.objects.filter(
        event=event, is_published=True).order_by('starts_at'))
    now_on = next((s for s in sessions
                   if s.starts_at and s.ends_at
                   and s.starts_at <= now <= s.ends_at), None)
    next_on = next((s for s in sessions if s.starts_at and s.starts_at > now), None)

    sold = Ticket.objects.filter(event=event).exclude(
        status__in=('cancelled', 'refunded')).count()
    attending = Ticket.objects.filter(
        event=event, checked_in_at__isnull=False).count()

    sponsors = [
        {'name': s.name, 'logo': _url(request, s.logo)}
        for s in Sponsor.objects.filter(event=event)
    ]
    zone = place_clock.zone_of(event)
    programme = [
        {
            'title': s.title,
            'room': s.stage or '',
            'speaker': s.description or '',
            'starts_at': s.starts_at,
            'ends_at': s.ends_at,
            **_starts(s.starts_at, zone),
            'ends_time': place_clock.parts(s.ends_at, zone)[0],
        }
        for s in sessions
    ]

    # The run of show, which is where an event's running order actually lives.
    # False on purpose: this endpoint is public and a run sheet carries staff
    # names. The studio asks again with the organiser's own token behind it,
    # exactly as it does for a tournament.
    run_of_show, run_stamp = run_of_show_for_event(event, include_private=False)

    # An event with no published sessions but a written run of show is the
    # ordinary case for a convention: the audience schedule is one document and
    # the minute by minute is another, and smaller events only ever write the
    # second. Reading the sheet when there are no sessions is what makes the
    # programme and the now and next bar work at all on those.
    if not programme and run_of_show.get('items'):
        programme = cue_rows(run_of_show['items'], zone)

    feed = {
        # Nested under `event` for the same reason a tournament feed nests
        # under `tournament`: the runtime resolves a dotted path against a
        # named root, and a flat key at the top level resolves to nothing.
        'event': {
            'name': event.name,
            'venue': event.venue_name or event.location or '',
            'starts_at': event.start_date,
            **_starts(event.start_date, zone),
            # A published session wins when there is one, because that is
            # the schedule the audience is holding. The run of show answers
            # when there is not, which on a smaller event is always.
            'now_on': (getattr(now_on, 'title', '') or ''
                       or (run_of_show.get('now') or {}).get('activity') or ''),
            'room': (getattr(now_on, 'stage', '') or ''
                     or (run_of_show.get('now') or {}).get('owner') or ''),
            'next_on': (getattr(next_on, 'title', '') or ''
                        or (run_of_show.get('next') or {}).get('activity') or ''),
            'next_room': (getattr(next_on, 'stage', '') or ''
                          or (run_of_show.get('next') or {}).get('owner') or ''),
            'attending': attending,
            'tickets_sold': sold,
            'capacity': getattr(event, 'capacity', 0) or 0,
        },
        'programme': programme,
        # The whole block, under the same name the tournament feed uses, so an
        # element written for one draws on the other.
        'run_of_show': run_of_show,
        'sponsors': sponsors,
        'asset': asset_slots,
        'assets': asset_list,
        # Fonts the organiser uploaded, each named by its slot. The
        # runtime turns these into @font-face rules.
        'fonts': fonts,
    }
    # What a polling overlay compares to know whether to redraw. Without it the
    # overlay freezes at its first frame for the rest of the broadcast. A
    # digest of everything sent, not counts: what is on now changes when the
    # clock passes a session, and a renamed event changes no count.
    # The run stamp is in here too: the sheet does not change when the clock
    # rolls past 14:00, but the graphic has to.
    feed['version'] = _digest(json.dumps([feed, run_stamp], sort_keys=True, default=str))
    return Response({'status': 'success', 'data': feed, 'message': 'Overlay feed'})
