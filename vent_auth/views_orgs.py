"""Organizations - profiles, membership, join requests, followers, verification.

Mounted at the root (`/organization/...`) because that is what the frontend
calls. Permission model:
  owner            - everything, including promote/kick/verification
  admin, manager   - approve or reject join requests, kick members
  member           - belongs to the org
  anyone signed in - apply to join, follow
"""
from datetime import timedelta

from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from .models import (
    Users, Organization, OrgMember, OrgJoinRequest, OrgFollower, Teams, AdminAction,
)
from . import uploads
from vent_auth import fuzzy
from . import inputs, kyc

SESSION_TIMEOUT_MINUTES = 120
MANAGE_ROLES = {'owner', 'admin', 'manager'}


def _error(message, code, http_status, extra=None):
    return Response(
        {'status': 'error', 'data': extra or {}, 'message': message, 'code': code},
        status=http_status,
    )


def _ok(data, message):
    return Response({'status': 'success', 'data': data, 'message': message}, status=status.HTTP_200_OK)


def _authenticate(request):
    header = request.headers.get('Authorization') or ''
    if not header.startswith('Bearer '):
        return None, _error('Authorization header with a Bearer token is required.',
                            'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED)
    token = header.split(' ', 1)[1].strip()
    user = Users.objects.filter(login_session_token=token).first() if token else None
    if user is None:
        return None, _error('Invalid session token.', 'UNAUTHORIZED', status.HTTP_401_UNAUTHORIZED)
    if user.login_session_created_at is None or \
            timezone.now() - user.login_session_created_at > timedelta(minutes=SESSION_TIMEOUT_MINUTES):
        return None, _error('Session token has expired.', 'SESSION_EXPIRED', status.HTTP_401_UNAUTHORIZED)
    return user, None


def _optional_user(request):
    user, err = _authenticate(request)
    return None if err else user


def _abs(request, filefield):
    if not filefield:
        return None
    try:
        return request.build_absolute_uri(filefield.url)
    except ValueError:
        return None


def _role_of(org, user):
    if user is None:
        return None
    if org.org_owner_id == user.user_id:
        return 'owner'
    membership = OrgMember.objects.filter(org=org, user=user).first()
    return membership.role if membership else None


def _tournament_stats(org):
    """Real numbers from the tournaments this org has run."""
    from vent_tournament.models import Tournament, TournamentPrizeDistribution

    tournaments = Tournament.objects.filter(tournament_organization=org, is_draft=False)
    prize_total = 0
    for t in tournaments:
        prize_total += sum(
            int(p.prize) for p in TournamentPrizeDistribution.objects.filter(tournament=t)
        )
    return tournaments, prize_total


def serialize_org(request, org, viewer=None, detail=False):
    tournaments, prize_total = _tournament_stats(org)
    member_count = OrgMember.objects.filter(org=org).count()
    data = {
        'id': org.org_id,
        'org_id': org.org_id,
        'slug': org.slug,
        'name': org.org_name,
        'tag': org.tag or None,
        'bio': org.bio,
        'focus': org.focus or None,
        'location': org.location or None,
        'region': org.region or None,
        'logo': _abs(request, org.logo),
        'banner': _abs(request, org.banner),
        'verified': kyc.org_verified(org),
        'member_count': member_count,
        'team_count': org.teams.count(),
        'tournaments_hosted': tournaments.count(),
        'total_tournaments_hosted': tournaments.count(),
        'prize_pool_awarded_vc': prize_total,
        'total_prize_pool': prize_total,
        'events_hosted': org.events.filter(is_active=True).count(),
        # The owner as a PERSON, not a username. Two reasons, and the second
        # is the one that bit.
        #
        # A bare string cannot carry a face or a founder mark, which is how the
        # founders panel ended up drawing a letter in a circle. And a bare
        # string is what made `org.owner.username` read `undefined` on every
        # card for a signed-out visitor, so every organisation offered them a
        # Manage button. `usernameOf()` on the front end accepts either shape,
        # so this is safe to widen; `owner_username` stays for anything that
        # wants the plain string without unwrapping.
        'owner': _person_row(request, org.org_owner) if org.org_owner else None,
        'owner_username': org.org_owner.username if org.org_owner else None,
        'follower_count': org.followers.count(),
        # What KIND of organisation this is, and what that means it does.
        # A club that only fields a squad should not be asked about ticketing.
        # `capabilities` is computed on the model so the console and the
        # frontend read one table rather than each keeping a copy.
        'org_type': org.org_type,
        'capabilities': org.capabilities(),
        # The listing cards need these too: without them a member sees "Join".
        'my_role': _role_of(org, viewer),
        'has_pending_request': bool(
            viewer and OrgJoinRequest.objects.filter(org=org, user=viewer, status='pending').exists()
        ),
    }
    if detail:
        data.update({
            'mission': org.mission,
            'contact_email': org.contact_email or None,
            'founded': org.founded,
            'social_links': org.social_links or {},
            'verification_requested': org.verification_requested,
            # Founders are PEOPLE. This was a list of usernames, so the panel
            # had a name and nothing else and drew initials in a grey circle
            # with no badge beside them. The CEO reported it against their own
            # organisation: "under an irganization oge my profilr pic and badge
            # dudnt show".
            #
            # Same cause as the team owner card and the org member table before
            # it, which is why there is one builder and nothing describes a
            # person by hand any more.
            #
            # The creator first, then the owner when ownership has moved, so a
            # transferred organisation still credits who started it.
            'founders': _founders(request, org),
            'is_following': bool(viewer and OrgFollower.objects.filter(org=org, user=viewer).exists()),
            'pending_request_count': OrgJoinRequest.objects.filter(org=org, status='pending').count(),
        })
    return data


def serialize_member(request, m):
    profile = getattr(m.user, 'userprofile_set', None)
    avatar = None
    try:
        pic = m.user.userprofile_set.first()
        avatar = _abs(request, pic.profile_picture) if pic else None
    except Exception:
        avatar = None
    return {
        'id': m.id,
        'user_id': m.user_id,
        'username': m.user.username,
        'full_name': m.user.full_name,
        'role': m.role,
        # Which parts of the organisation this person runs. A manager limited
        # to tournaments and a manager limited to events have the same role and
        # are not the same person, so the screen has to be told which is which.
        'scopes': m.scopes or [],
        'areas': m.areas,
        'joined_at': m.joined_at,
        # The org UI renders member.user.{id,username,full_name}
        # Built by the one person builder rather than by hand. A hand-made
        # dict here is why the founder mark was missing from the member table
        # while it showed everywhere else: the badge is a property of the
        # person, so it has to come from wherever a person is described.
        'user': _person_row(request, m.user, avatar),
    }


def _person_row(request, user, avatar=None):
    """A person, in the shape the front end's UserChip reads."""
    from .views_community import _person
    row = _person(request, user)
    if avatar is not None:
        row['avatar'] = avatar
    return row


def _founders(request, org):
    """Who started this organisation, as people.

    The creator always. The owner as well when ownership has moved on, because
    an organisation that changed hands still has the person who started it and
    the person who runs it, and dropping either is a fact lost off the page.
    """
    people = []
    seen = set()
    for user in (org.org_creator, org.org_owner):
        if user and user.pk not in seen:
            seen.add(user.pk)
            people.append(_person_row(request, user))
    return people


# ---------------------------------------------------------------------------
# GET /organization/list/
# ---------------------------------------------------------------------------

@api_view(['GET'])
def org_list(request):
    viewer = _optional_user(request)
    qs = Organization.objects.all().prefetch_related('teams', 'followers')

    search = (inputs.read_text(request.GET, 'search', max_length=100)
              or inputs.read_text(request.GET, 'q', max_length=100))
    region = inputs.read_text(request.GET, 'region', max_length=60)
    if region and region.lower() != 'all':
        qs = qs.filter(region__iexact=region)
    if kyc.is_on() and inputs.read_bool(request.GET, 'verified'):
        qs = qs.filter(verified=True)

    if search:
        # Forgiving: close and partial names match too (vent_auth/fuzzy.py, inbox 383).
        qs = fuzzy.search(qs, search, ['org_name', 'tag', 'bio'])
    orgs = [serialize_org(request, o, viewer) for o in qs]
    return _ok({'organizations': orgs, 'count': len(orgs)}, 'Organizations retrieved.')


# ---------------------------------------------------------------------------
# POST /organization/create/
# ---------------------------------------------------------------------------

def _parse_links(raw):
    """Social links, however the form sent them.

    Multipart flattens everything to a string, so an array arrives as its JSON
    text. Stored raw it becomes a string where the page expects a list, and the
    links panel renders one character per row.
    """
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return inputs.bounded_json(raw, 'social_links') if isinstance(raw, (list, dict)) else {}


@api_view(['GET'])
def org_types(request):
    """The kinds of organisation there are, for every form that asks."""
    return _ok({'types': [{'value': value, 'label': label} for value, label in Organization.TYPE_CHOICES]},
               'Types retrieved.')


@api_view(['POST'])
def org_create(request):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    name = (inputs.read_text(request.data, 'name', max_length=148)
            or inputs.read_text(request.data, 'org_name', max_length=148))
    if not name:
        return _error('An organization name is required.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    if Organization.objects.filter(org_name__iexact=name).exists():
        return _error('An organization with that name already exists.',
                      'DUPLICATE', status.HTTP_409_CONFLICT)

    org_type = inputs.read_text(request.data, 'org_type', max_length=20) or 'mixed'
    if org_type not in dict(Organization.TYPE_CHOICES):
        return _error('That is not an organisation type.', 'UNKNOWN_ORG_TYPE', status.HTTP_400_BAD_REQUEST)

    refused = uploads.files_refusal(request, ('logo', 'banner'))
    if refused:
        return refused
    org = Organization.objects.create(
        org_name=name[:148],
        org_type=org_type,
        org_creator=user,
        org_owner=user,
        tag=inputs.read_text(request.data, 'tag', max_length=inputs.LONGEST_TEXT)[:12],
        bio=inputs.read_text(request.data, 'bio', max_length=inputs.LONGEST_TEXT)[:280],
        mission=inputs.read_text(request.data, 'mission', max_length=inputs.LONGEST_TEXT),
        focus=inputs.read_text(request.data, 'focus', max_length=inputs.LONGEST_TEXT)[:120],
        location=inputs.read_text(request.data, 'location', max_length=inputs.LONGEST_TEXT)[:120],
        region=inputs.read_text(request.data, 'region', max_length=inputs.LONGEST_TEXT)[:60],
        contact_email=inputs.read_text(request.data, 'contact_email', max_length=254),
        social_links=_parse_links(request.data.get('social_links')),
    )

    # The pictures. These were never read: the form uploaded a logo and a
    # banner, the endpoint built the row without them, and the organisation
    # came out blank with nothing reported as wrong. An upload that is silently
    # discarded is worse than one that is refused, because the person believes
    # it worked and only finds out by looking at the page later.
    for field in ('logo', 'banner'):
        uploaded = request.FILES.get(field)
        if uploaded is not None:
            setattr(org, field, uploaded)
    if request.FILES:
        org.save(update_fields=[f for f in ('logo', 'banner') if f in request.FILES])

    OrgMember.objects.create(org=org, user=user, role='owner')

    return Response(
        {'status': 'success', 'data': {'organization': serialize_org(request, org, user, detail=True)},
         'message': f'{org.org_name} created.'},
        status=status.HTTP_201_CREATED,
    )


# ---------------------------------------------------------------------------
# GET /organization/<id>/
# ---------------------------------------------------------------------------

@api_view(['GET'])
def org_detail(request, org_id):
    from vent_auth.slugs import resolve_or_redirect

    org, moved_to = resolve_or_redirect(
        org_id, entity_type='organization', id_field='org_id', model=Organization,
    )
    if moved_to:
        return Response({
            'status': 'moved', 'code': 'SLUG_CHANGED',
            'message': 'This organization has been renamed.',
            'data': {'slug': moved_to, 'url': f'/organizations/{moved_to}'},
        }, status=status.HTTP_200_OK)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    viewer = _optional_user(request)
    return _ok({'organization': serialize_org(request, org, viewer, detail=True)},
               'Organization retrieved.')


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

def _org_by_ref(org_id):
    """An organisation by its slug, or by its id for an older link.

    Every sub-resource looked up `org_id=org_id` against a URL that only
    accepted an integer. When organisations learned slugs the detail route was
    changed and these were not, so the page loaded its header and then 404'd
    every panel on it.
    """
    ref = str(org_id).strip()
    if ref.isdecimal():
        return Organization.objects.filter(org_id=int(ref)).first()
    return Organization.objects.filter(slug=ref).first()


@api_view(['GET'])
def org_members(request, org_id):
    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    members = OrgMember.objects.filter(org=org).select_related('user')
    return _ok(
        {'members': [serialize_member(request, m) for m in members], 'count': members.count()},
        'Members retrieved.',
    )


@api_view(['POST'])
def org_promote(request, org_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    from .views_orgs_manage import _clean_scopes, _membership

    me = _membership(org, user)
    if me is None or me.rank < OrgMember.RANK[OrgMember.ROLE_ADMIN]:
        return _error('Your role in this organization does not allow that.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    role = inputs.read_text(request.data, 'role', max_length=20)
    if role not in {'admin', 'manager', 'member'}:
        return _error('Role must be admin, manager or member.', 'VALIDATION_ERROR', status.HTTP_400_BAD_REQUEST)
    if role == OrgMember.ROLE_ADMIN and me.role != OrgMember.ROLE_OWNER:
        return _error('Only the owner can make somebody an admin.', 'FORBIDDEN',
                      status.HTTP_403_FORBIDDEN)

    member = OrgMember.objects.filter(
        org=org, user_id=inputs.read_int(request.data, 'user_id', minimum=1, required=True)
    ).select_related('user').first()
    if member is None:
        return _error('That person is not a member.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if member.pk == getattr(me, 'pk', None):
        return _error('You cannot change your own role.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    # Equal rank is not enough. Two admins that can demote each other leaves an
    # organisation with no management, decided by whoever pressed first.
    if not me.outranks(member):
        return _error('You cannot change the role of somebody at your own level or above.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    member.role = role
    member.scopes = _clean_scopes(request.data.get('scopes')) \
        if role == OrgMember.ROLE_MANAGER else []
    member.save(update_fields=['role', 'scopes'])
    return _ok({'member': serialize_member(request, member)}, f'@{member.user.username} is now {role}.')


@api_view(['POST'])
def org_kick(request, org_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    from .views_orgs_manage import _membership

    me = _membership(org, user)
    if me is None or me.rank < OrgMember.RANK[OrgMember.ROLE_ADMIN]:
        return _error('You do not manage this organization.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    member = OrgMember.objects.filter(org=org, user_id=inputs.read_int(request.data, 'user_id', minimum=1, required=True)).select_related('user').first()
    if member is None:
        return _error('That person is not a member.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if not me.outranks(member):
        return _error('You cannot remove somebody at your own level or above.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    username = member.user.username
    member.delete()
    return _ok({'removed': username}, f'@{username} removed from {org.org_name}.')


# ---------------------------------------------------------------------------
# Join requests
# ---------------------------------------------------------------------------

@api_view(['POST'])
def org_apply(request, org_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if _role_of(org, user):
        return _error('You are already part of this organization.', 'ALREADY_MEMBER', status.HTTP_400_BAD_REQUEST)
    if OrgJoinRequest.objects.filter(org=org, user=user, status='pending').exists():
        return _error('Your application is already pending.', 'ALREADY_APPLIED', status.HTTP_409_CONFLICT)

    req = OrgJoinRequest.objects.create(
        org=org, user=user, message=inputs.read_text(request.data, 'message', max_length=inputs.LONGEST_TEXT)[:280],
    )
    try:
        from .views_notifications import create_notification
        create_notification(
            user=org.org_owner, category='system',
            title=f'@{user.username} applied to {org.org_name}',
            body=req.message, link=f'/organizations/{org.slug or org.org_id}/manage',
            metadata={'org_id': org.org_id, 'request_id': req.id},
        )
    except Exception:
        pass

    return Response(
        {'status': 'success', 'data': {'request_id': req.id}, 'message': 'Application sent.'},
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET'])
def org_requests(request, org_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if _role_of(org, user) not in MANAGE_ROLES:
        return _error('You do not manage this organization.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    reqs = OrgJoinRequest.objects.filter(org=org, status='pending').select_related('user')
    rows = [
        {
            'id': r.id,
            'user_id': r.user_id,
            'username': r.user.username,
            'full_name': r.user.full_name,
            # The page renders `r.user`, so it needs a person there too.
            'user': _person_row(request, r.user),
            'message': r.message,
            'created_at': r.created_at,
        }
        for r in reqs
    ]
    return _ok({'requests': rows, 'count': len(rows)}, 'Requests retrieved.')


def _resolve_request(request, org_id, accept):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if _role_of(org, user) not in MANAGE_ROLES:
        return _error('You do not manage this organization.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    req = OrgJoinRequest.objects.filter(
        id=inputs.read_int(request.data, 'request_id', minimum=1, required=True), org=org, status='pending'
    ).select_related('user').first()
    if req is None:
        return _error('That request is no longer pending.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    req.status = 'accepted' if accept else 'rejected'
    req.resolved_at = timezone.now()
    req.save(update_fields=['status', 'resolved_at'])

    if accept:
        OrgMember.objects.get_or_create(org=org, user=req.user, defaults={'role': 'member'})

    try:
        from .views_notifications import create_notification
        create_notification(
            user=req.user, category='system',
            title=f"{org.org_name} {'accepted' if accept else 'declined'} your application",
            body='', link=f'/organizations/{org.slug or org.org_id}',
            metadata={'org_id': org.org_id},
        )
    except Exception:
        pass

    return _ok(
        {'request_id': req.id, 'status': req.status},
        f"@{req.user.username} {'joined' if accept else 'was declined'}.",
    )


@api_view(['POST'])
def org_approve_request(request, org_id):
    return _resolve_request(request, org_id, True)


@api_view(['POST'])
def org_reject_request(request, org_id):
    return _resolve_request(request, org_id, False)


# ---------------------------------------------------------------------------
# Follow / verification / related lists
# ---------------------------------------------------------------------------

@api_view(['POST'])
def org_follow(request, org_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    existing = OrgFollower.objects.filter(org=org, user=user).first()
    if existing:
        existing.delete()
        following = False
    else:
        OrgFollower.objects.create(org=org, user=user)
        following = True

    return _ok(
        {'is_following': following, 'follower_count': org.followers.count()},
        f"{'Following' if following else 'Unfollowed'} {org.org_name}.",
    )


@api_view(['POST'])
def org_request_verification(request, org_id):
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if _role_of(org, user) != 'owner':
        return _error('Only the owner can request verification.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    if not kyc.is_on():
        return Response(kyc.OFF, status=status.HTTP_409_CONFLICT)
    if org.verified:
        return _error('This organization is already verified.', 'ALREADY_VERIFIED', status.HTTP_409_CONFLICT)
    if org.verification_requested:
        return _error('Verification is already under review.', 'ALREADY_REQUESTED', status.HTTP_409_CONFLICT)

    org.verification_requested = True
    org.verification_note = inputs.read_text(request.data, 'note', max_length=4000)
    org.save(update_fields=['verification_requested', 'verification_note'])
    return _ok({'verification_requested': True}, 'Verification requested. An admin will review it.')


@api_view(['GET'])
def org_teams(request, org_id):
    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    rows = [
        {
            'id': t.team_id,
            'team_id': t.team_id,
            'name': t.team_name,
            'game': t.game.game_title if t.game else None,
            'logo': _abs(request, t.team_logo),
            'members': t.number_of_members,
        }
        for t in org.teams.select_related('game')
    ]
    return _ok({'teams': rows, 'count': len(rows)}, 'Teams retrieved.')


@api_view(['POST'])
def org_link_team(request, org_id):
    """Attach a team to this org. Owner-only, and only teams you own."""
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if _role_of(org, user) != 'owner':
        return _error('Only the organization owner can link teams.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    team = Teams.objects.filter(team_id=inputs.read_int(request.data, 'team_id', minimum=1, required=True)).first()
    if team is None:
        return _error('Team not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if team.team_owner_id != user.user_id:
        return _error('You can only link a team you own.', 'FORBIDDEN', status.HTTP_403_FORBIDDEN)
    if team.organization_id and team.organization_id != org.org_id:
        return _error(f'{team.team_name} already belongs to another organization.',
                      'STATE_CONFLICT', status.HTTP_409_CONFLICT)

    team.organization = org
    team.save(update_fields=['organization'])
    return _ok({'team_id': team.team_id, 'linked': True}, f'{team.team_name} linked.')


@api_view(['POST'])
def org_unlink_team(request, org_id):
    """Detach a team from this org. Owner-only."""
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    if _role_of(org, user) != 'owner':
        return _error('Only the organization owner can unlink teams.',
                      'FORBIDDEN', status.HTTP_403_FORBIDDEN)

    team = Teams.objects.filter(team_id=inputs.read_int(request.data, 'team_id', minimum=1, required=True), organization=org).first()
    if team is None:
        return _error('That team is not linked to this organization.',
                      'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    team.organization = None
    team.save(update_fields=['organization'])
    return _ok({'team_id': team.team_id, 'linked': False}, f'{team.team_name} unlinked.')


@api_view(['GET'])
def org_linkable_teams(request):
    """Teams the caller owns that are not attached to any organization yet."""
    user, auth_error = _authenticate(request)
    if auth_error:
        return auth_error

    rows = [
        {
            'id': t.team_id,
            'team_id': t.team_id,
            'name': t.team_name,
            'game': t.game.game_title if t.game else None,
            'logo': _abs(request, t.team_logo),
            'members': t.number_of_members,
        }
        for t in Teams.objects.filter(team_owner=user, organization__isnull=True).select_related('game')
    ]
    return _ok({'teams': rows, 'count': len(rows)}, 'Linkable teams retrieved.')


def _console_view(request):
    """Whether the organisation's console is asking (`?view=manage`) rather
    than its public profile."""
    return (request.query_params.get('view') or '').strip().lower() == 'manage'


@api_view(['GET'])
def org_tournaments(request, org_id):
    """The tournaments this organisation runs.

    Two readers, one list. The public profile gets what is published. The
    console (`?view=manage`) gets everything, drafts included, and only for
    somebody who runs the organisation's tournaments: its owner, an admin, or a
    manager given the tournaments area. CEO, 10 December 2026, inbox 643, on
    the console: "there should be a way to view tournaments and/or events we
    create". It listed members, teams and money, and not one thing the
    organisation runs.
    """
    from vent_tournament.models import Tournament

    if _console_view(request):
        from .views_orgs_manage import _require
        org, _me, err = _require(request, org_id, area=OrgMember.SCOPE_TOURNAMENTS)
        if err:
            return err
        from vent_tournament.access import may_manage
        from vent_tournament.views import organizer_rows

        tournaments = list(
            Tournament.objects.filter(tournament_organization=org)
            .select_related('tournament_game', 'tournament_creator')
            .order_by('-start_date_and_time', '-tournament_id'))
        user = _optional_user(request)
        rows = organizer_rows(tournaments)
        for row, t in zip(rows, tournaments):
            # Whether the console's Manage button opens for this person, asked
            # of the rule every tournament door asks, so the list never offers
            # a console that then refuses them.
            row['can_manage'] = may_manage(user, t)
        return _ok({'tournaments': rows, 'count': len(rows)}, 'Tournaments retrieved.')

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    from vent_tournament.views import serialize_tournament_card, _card_lookups

    tournaments = list(
        Tournament.objects.filter(tournament_organization=org, is_draft=False)
        .select_related('tournament_game')
        .order_by('-start_date_and_time', '-tournament_id'))
    counts, prizes = _card_lookups(tournaments)
    rows = [
        serialize_tournament_card(t, counts.get(t.tournament_id, 0), prizes.get(t.tournament_id, 0))
        for t in tournaments
    ]
    return _ok({'tournaments': rows, 'count': len(rows)}, 'Tournaments retrieved.')


@api_view(['GET'])
def org_events(request, org_id):
    """The events this organisation runs.

    This answered an empty list with a comment saying events were not org-owned.
    The foreign key had been there since the series work; only the endpoint was
    still written as though it had not.

    The public profile is a listing, so an unlisted event stays off it, as it
    does off /events, the sitemap and the follow feed (it showed here until 10
    December 2026). The console (`?view=manage`, inbox 643) gets every event the
    organisation holds, retired and unlisted ones included, for somebody who
    runs its events.
    """
    if _console_view(request):
        from .views_orgs_manage import _require
        org, _me, err = _require(request, org_id, area=OrgMember.SCOPE_EVENTS)
        if err:
            return err
        from django.db.models import Q
        from vent_event.permissions import may_run_event
        from vent_event.views_promos import run_queryset, run_rows

        user = _optional_user(request)
        events = list(run_queryset(Q(organization=org)))
        rows = run_rows(events, user)
        for row, e in zip(rows, events):
            row['can_manage'] = may_run_event(user, e)
        return _ok({'events': rows, 'count': len(rows)}, 'Events retrieved.')

    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    from vent_event.serializers import serialize_event_card

    rows = (org.events.filter(is_active=True, is_listed=True)
            .select_related('game')
            .prefetch_related('ticket_tiers')
            .order_by('-start_date'))
    from vent_reviews import service as reviews

    rows = reviews.attach('event', rows)
    return _ok({'events': [serialize_event_card(request, e) for e in rows],
                'count': len(rows)}, 'Events retrieved.')


@api_view(['GET'])
def org_activity(request, org_id):
    org = _org_by_ref(org_id)
    if org is None:
        return _error('Organization not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)

    # Three things were wrong with these rows and the panel looked fine:
    #
    #   no `id`      every row keyed on `undefined`, so React warned on every
    #                render of this page
    #   `text`       the page reads `a.title`, so the sentence rendered as
    #                nothing at all and the panel was a column of timestamps
    #   an English   built in Python with an f-string, so it could never be
    #   sentence     French or Portuguese
    #
    # So each row now carries a stable id, both key names, and a code plus its
    # parameters, which is the only shape a server-side sentence can take here.
    items = []
    for m in OrgMember.objects.filter(org=org).select_related('user').order_by('-joined_at')[:10]:
        sentence = f'@{m.user.username} joined as {m.role}'
        items.append({
            'id': f'member-{m.id}',
            'type': 'member_joined',
            'code': 'org.activity.memberJoined',
            'params': {'username': m.user.username, 'role': m.role},
            'title': sentence,
            'text': sentence,
            'at': m.joined_at,
        })
    from vent_tournament.models import Tournament
    for t in Tournament.objects.filter(tournament_organization=org, is_draft=False)[:10]:
        sentence = f'Hosted {t.tournament_title}'
        items.append({
            'id': f'tournament-{t.tournament_id}',
            'type': 'tournament',
            'code': 'org.activity.hosted',
            'params': {'title': t.tournament_title},
            'title': sentence,
            'text': sentence,
            'at': t.start_date_and_time,
        })
    items.sort(key=lambda i: i['at'] or timezone.now(), reverse=True)
    return _ok({'activity': items[:20], 'count': len(items[:20])}, 'Activity retrieved.')
