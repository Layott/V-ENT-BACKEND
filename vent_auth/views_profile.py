from django.http import Http404
import datetime
import logging
import random
from datetime import timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import login_2fa
from .models import (
    Users, UserProfile, UserInterests, UserCommunity, UserWallet,
    Games, GameAccount, FavoriteGames, Teams, TeamProfile, SocialLink,
    Follow, OrgFollower, follower_count, is_following,
)
from . import emails
from .views_helpers import (normalize_username, session_timeout_minutes,
                           username_problem, username_refusal)
from .throttle import limited
from vent_auth.errors import server_error
from . import uploads

logger = logging.getLogger(__name__)


def _user_from_bearer(request):
    """Return (user, error_response) from a `Authorization: Bearer <token>` header.

    Standard session-token auth used by the newer profile endpoints. 120-min
    timeout, consistent with the rest of vent_auth.
    """
    session_token = request.headers.get('Authorization')
    if not session_token:
        return None, Response(
            { 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if not session_token.startswith('Bearer '):
        return None, Response(
            { 'code': 'INVALID_TOKEN_FORMAT','status': 'error', 'message': 'Invalid token format'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    token = session_token.split(' ', 1)[1]
    try:
        user = Users.objects.get(login_session_token=token)
    except Users.DoesNotExist:
        return None, Response(
            { 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if (
        user.login_session_created_at is None
        or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes())
    ):
        return None, Response(
            { 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    return user, None


@api_view(['POST'])
def change_fullname(request):
    user_id = request.data.get('user_id')
    new_fullname = request.data.get('new_fullname')

    if not user_id or not new_fullname:
        return Response({'error': 'User ID and new full name are required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        with transaction.atomic():
            user = Users.objects.select_for_update().get(user_id=user_id)
            user.full_name = new_fullname
            user.save()
        return Response({ 'code': 'FULL_NAME_CHANGED_SUCCESSFULLY','message': 'Full name changed successfully'}, status=status.HTTP_200_OK)
    except Users.DoesNotExist:
        return Response({'error': 'User not found'}, status=status.HTTP_404_NOT_FOUND)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['POST'])
def change_email(request):
    # The account is whoever is holding the token, never a user_id posted in the
    # body. As written, this endpoint would mail a change code for any account
    # to any address, and verify_new_email would then move that account's email
    # to the attacker's - which is a password reset away from the account.
    user, err = _user_from_bearer(request)
    if err:
        return err

    new_email = (request.data.get('new_email') or '').strip().lower()
    user_id = user.user_id

    if not new_email:
        return Response({ 'code': 'NEW_EMAIL_ADDRESS_REQUIRED',"status": "error", "message": "A new email address is required"},
                        status=status.HTTP_400_BAD_REQUEST)

    if new_email == (user.email or '').strip().lower():
        return Response({ 'code': 'ALREADY_EMAIL_ADDRESS',"status": "error", "message": "That is already your email address."},
                        status=status.HTTP_400_BAD_REQUEST)

    if Users.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return Response({ 'code': 'EMAIL_ALREADY_USE',"status": "error", "message": "That email is already in use."},
                        status=status.HTTP_400_BAD_REQUEST)

    from .models import VerificationToken

    token = ''.join(random.choices('0123456789', k=6))

    VerificationToken.objects.update_or_create(
        user_email=new_email,
        defaults={'token': token, 'created_at': timezone.now()}
    )

    # Greet the person by name and tell them which address the account moves
    # from, so a code arriving out of the blue is recognisable as theirs.
    owner = Users.objects.filter(user_id=user_id).first()
    emails.send_verify_new_email(
        new_email,
        name=(owner.full_name or owner.username) if owner else 'there',
        code=token,
        old_email=owner.email if owner else '',
    )

    return Response({ 'code': 'VERIFICATION_TOKEN_SENT_EMAIL',"message": "Verification token sent to email"}, status=status.HTTP_200_OK)


@api_view(['POST'])
@limited('verify-new-email', 10)
def verify_new_email(request):
    from .models import VerificationToken

    # Same rule as change_email: the token identifies the account.
    user, err = _user_from_bearer(request)
    if err:
        return err

    user_id = user.user_id
    new_email = (request.data.get('new_email') or '').strip().lower()
    token = request.data.get('token')

    if not new_email or not token:
        return Response({ 'code': 'NEW_EMAIL_CODE_REQUIRED',"status": "error", "message": "The new email and the code are required"},
                        status=status.HTTP_400_BAD_REQUEST)

    if Users.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return Response({ 'code': 'EMAIL_ALREADY_USE',"status": "error", "message": "That email is already in use."},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        verification_token = VerificationToken.objects.get(user_email=new_email)

        from .models import VerificationToken as _VT

        if verification_token.token == token and verification_token.is_valid(_VT.RESET_CODE_MINUTES):
            with transaction.atomic():
                user = Users.objects.select_for_update().get(user_id=user_id)
                user.email = new_email
                user.save(update_fields=['email'])
                verification_token.delete()

            return Response({ 'code': 'EMAIL_CHANGED_SUCCESSFULLY',"message": "Email changed successfully"}, status=status.HTTP_200_OK)
        else:
            return Response({"error": "Invalid or expired token"}, status=status.HTTP_400_BAD_REQUEST)
    except VerificationToken.DoesNotExist:
        return Response({"error": "Token does not exist"}, status=status.HTTP_400_BAD_REQUEST)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['POST'])
def add_game_account(request):
    # Session-token version (supersedes the legacy user_id version)
    session_token = request.data.get('session_token')
    game_id = request.data.get('game_id')
    game_username = request.data.get('game_username')

    if not session_token or not game_id or not game_username:
        return Response(
            { 'code': 'SESSION_TOKEN_GAME_ID','status': 'error', 'message': 'session_token, game_id, and game_username are required'},
            status=status.HTTP_400_BAD_REQUEST
        )

    user = Users.objects.filter(login_session_token=session_token).first()
    if user is None:
        return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
    if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
        return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=401)

    game = get_object_or_404(Games, game_id=game_id)

    if GameAccount.objects.filter(user=user, game=game).exists():
        return Response(
            { 'code': 'GAME_ACCOUNT_ALREADY_EXISTS','status': 'error', 'message': 'Game account already exists for this user'},
            status=status.HTTP_400_BAD_REQUEST
        )

    try:
        GameAccount.objects.create(user=user, game=game, game_username=game_username)
        return Response(
            {'status': 'success', 'message': 'Game account added successfully'},
            status=status.HTTP_201_CREATED
        )
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['POST'])
def edit_game_account_username(request):
    user_id = request.data.get('user_id')
    game_id = request.data.get('game_id')
    new_game_username = request.data.get('new_game_username')

    if not user_id or not game_id or not new_game_username:
        return Response({"error": "User ID, game ID, and new game username are required"}, status=status.HTTP_400_BAD_REQUEST)

    try:
        with transaction.atomic():
            game_account = GameAccount.objects.select_for_update().get(user_id=user_id, game_id=game_id)
            game_account.game_username = new_game_username
            game_account.save()

        return Response({ 'code': 'GAME_ACCOUNT_USERNAME_CHANGED',"message": "Game account username changed successfully"}, status=status.HTTP_200_OK)

    except GameAccount.DoesNotExist:
        return Response({"error": "Game account does not exist"}, status=status.HTTP_404_NOT_FOUND)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['POST'])
def create_team(request):
    user_id = request.data.get('user_id')
    team_name = request.data.get('team_name')
    creation_date = request.data.get('creation_date', timezone.now().date())
    team_privacy = request.data.get('team_privacy', 'public')
    game_id = request.data.get('game_id')

    if Teams.objects.filter(team_name=team_name).exists():
        return Response({"error": "Team name already exists"}, status=status.HTTP_400_BAD_REQUEST)

    try:
        user = Users.objects.get(user_id=user_id)
        game = Games.objects.get(game_id=game_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    except Games.DoesNotExist:
        return Response({"error": "Game not found"}, status=status.HTTP_404_NOT_FOUND)

    team = Teams.objects.create(
        team_name=team_name,
        creation_date=creation_date,
        team_creator=user,
        team_owner=user,
        game=game,
        team_privacy=team_privacy
    )

    TeamProfile.objects.create(team=team)

    return Response({"success": "Team created successfully"}, status=status.HTTP_201_CREATED)


@api_view(['POST'])
def choose_community(request):
    user_id = request.data.get('user_id')
    is_gamer = request.data.get('is_gamer')
    is_anime_enth = request.data.get('is_anime_enth')

    if is_gamer and is_anime_enth:
        UserCommunity.objects.create(user_id=user_id, is_gamer=is_gamer, is_anime_enth=is_anime_enth)
    elif is_gamer:
        UserCommunity.objects.create(user_id=user_id, is_gamer=is_gamer)
    elif is_anime_enth:
        UserCommunity.objects.create(user_id=user_id, is_anime_enth=is_anime_enth)
    else:
        return Response({ 'code': 'NO_COMMUNITIES_PROVIDED',"message": "No communities provided"}, status=status.HTTP_400_BAD_REQUEST)

    return Response({ 'code': 'COMMUNITIES_PROCESSED_SUCCESSFULLY',"message": "Communities processed successfully"}, status=status.HTTP_200_OK)


@api_view(['GET'])
def get_user_informations(request):
    try:
        session_token = request.headers.get('Authorization')

        if not session_token:
            return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

        if not session_token.startswith("Bearer "):
            return Response({ 'code': 'INVALID_TOKEN_FORMAT','status': 'error', 'message': 'Invalid token format'}, status=status.HTTP_400_BAD_REQUEST)

        session_token = session_token.split(" ")[1]

        user = Users.objects.filter(login_session_token=session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=401)

        try:
            profile = UserProfile.objects.get(user=user)
        except UserProfile.DoesNotExist:
            profile = None

        interests = list(UserInterests.objects.filter(user=user).values_list('interests', flat=True))
        wallet = UserWallet.objects.filter(user=user).first()
        user_games = FavoriteGames.objects.filter(user=user).values_list('game__game_title', flat=True)
        achievements = user.achievements.values('name', 'description', 'logo')
        social_links = SocialLink.objects.filter(user=user).values('title', 'url')

        data = {
            'full_name': user.full_name,
            'username': user.username,
            'email': user.email,
            # Whether this account can reach the console, and whether this
            # session is allowed to. Two different questions: the first is what
            # the account is, the second is whether the sign-in behind this
            # session carried the authenticator code. The frontend needs both -
            # one to decide where to send somebody after they sign in, the
            # other to know whether the console will actually open.
            'is_staff': bool(user.is_staff or user.is_superuser),
            'is_admin': login_2fa.is_admin(user),
            'session_passed_2fa': user.login_session_2fa_at is not None,
            # A founder looking at their own profile saw no badge, because this
            # payload never carried the flag - only the public profile view did.
            # So the mark appeared to everybody except the person who earned it,
            # which is how it was reported. Same expression as the public view
            # and the community payloads; keep the three in step.
            'founder_badge': bool(getattr(user, 'is_founder', False)
                                  and user.show_founder_badge),
            # How many people follow this account, and how many it follows.
            # People had no follower table at all until 7 September 2026, so a
            # player could not see anybody following them - the CEO asked for
            # the same thing teams and organisations have.
            'follower_count': follower_count('user', user.user_id),
            'following_count': Follow.objects.filter(follower=user).count()
                               + OrgFollower.objects.filter(user=user).count(),
            'country': user.country,
            # The city, so a profile can read "Lagos, Nigeria". The city is only
            # ever what the person typed: an IP places somebody in a country
            # reliably and in a city barely at all, and a Nigerian carrier
            # gateway resolved a Lagos sign-in to Ilorin.
            'state': user.state,
            # True when the country was worked out from a sign-in address
            # rather than chosen. The screen says so and offers a correction,
            # instead of presenting a guess as a fact.
            'country_is_guess': user.country_is_guess,
            'profile_picture': request.build_absolute_uri(profile.profile_picture.url) if profile and profile.profile_picture else None,
            'banner': request.build_absolute_uri(profile.banner.url) if profile and profile.banner else None,
            'description': profile.description if profile else None,
            'penalty_point': profile.penalty_point if profile else 0,
            'social_links': list(social_links),
            'wallet_balance': wallet.wallet_balance if wallet else 0,
            'interests': interests,
            'favorite_games': _favorite_games_payload(user, request),
            'gaming_accounts': _gaming_accounts_payload(user),
            'achievements': list(achievements),
            # The same list the public profile carries, each with the part this
            # person had (player, organiser or both). Without it the owner's
            # page counted the tournaments they RUN as "Tournaments played"
            # (design review, inbox 629: 0 played beside 1 loss).
            'tournaments': _public_tournaments(user),
        }

        return Response(
            {'status': 'success', 'message': 'User information retrieved successfully', 'data': data},
            status=status.HTTP_200_OK
        )

    except Users.DoesNotExist:
        return Response({ 'code': 'USER_NOT_FOUND','status': 'error', 'message': 'User not found'}, status=status.HTTP_404_NOT_FOUND)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return Response({ 'code': 'UNEXPECTED_ERROR_OCCURRED_PLEASE','status': 'error', 'message': 'An unexpected error occurred. Please try again later.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
def get_user_status(request):
    email = request.query_params.get('email')

    if not email:
        return Response({ 'code': 'EMAIL_REQUIRED','status': 'error', 'message': 'Email is required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        user = Users.objects.get(email=email)
        return Response({
            'status': 'success',
            'is_active': user.is_active,
            'message': 'User status retrieved successfully'
        }, status=status.HTTP_200_OK)

    except Users.DoesNotExist:
        return Response({ 'code': 'USER_NOT_FOUND','status': 'error', 'message': 'User not found'}, status=status.HTTP_404_NOT_FOUND)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(["POST"])
def update_web_and_social_links(request):
    session_token = request.headers.get('Authorization')

    if not session_token:
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

    if not session_token.startswith("Bearer "):
        return Response({ 'code': 'INVALID_TOKEN_FORMAT','status': 'error', 'message': 'Invalid token format'}, status=status.HTTP_400_BAD_REQUEST)

    login_session_token = session_token.split(" ")[1]

    try:
        user = Users.objects.get(login_session_token=login_session_token)

        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=401)

        links = request.data.get("links")
        if not isinstance(links, dict):
            return Response({ 'code': 'LINKS_SHOULD_DICTIONARY','status': 'error', 'message': 'Links should be a dictionary'}, status=status.HTTP_400_BAD_REQUEST)

        existing_titles = set(user.social_links.values_list('title', flat=True))

        for title, url in links.items():
            if not title or not url:
                continue
            SocialLink.objects.update_or_create(
                user=user,
                title=title,
                defaults={'url': url}
            )
            existing_titles.add(title)

        return Response({'status': 'success', 'message': 'Social links updated successfully'}, status=status.HTTP_200_OK)

    except Users.DoesNotExist:
        return Response({ 'code': 'INVALID_SESSION_TOKEN','status': 'error', 'message': 'Invalid session token'}, status=status.HTTP_404_NOT_FOUND)


@api_view(['POST'])
def edit_favorite_games(request):
    try:
        login_session_token = request.data.get('login_session_token')
        game_ids = request.data.get('game_ids')

        if not login_session_token:
            return Response(
                { 'code': 'LOGIN_SESSION_TOKEN_REQUIRED','status': 'error', 'message': 'login_session_token is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not isinstance(game_ids, list):
            return Response(
                { 'code': 'GAME_IDS_MUST_LIST','status': 'error', 'message': 'game_ids must be a list of game IDs'},
                status=status.HTTP_400_BAD_REQUEST
            )

        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        FavoriteGames.objects.filter(user=user).delete()

        for game_id in game_ids:
            game = get_object_or_404(Games, game_id=game_id)
            FavoriteGames.objects.create(user=user, game=game)

        return Response({'status': 'success', 'message': 'Favorite games updated successfully'}, status=status.HTTP_200_OK)

    except Users.DoesNotExist:
        return Response({ 'code': 'USER_NOT_FOUND','status': 'error', 'message': 'User not found'}, status=status.HTTP_404_NOT_FOUND)
    except Games.DoesNotExist:
        return Response({ 'code': 'ONE_MORE_GAMES_NOT','status': 'error', 'message': 'One or more games not found'}, status=status.HTTP_404_NOT_FOUND)
    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return server_error(e)


@api_view(['POST'])
def edit_profile_info(request):
    try:
        session_token = request.headers.get('Authorization')

        if not session_token:
            return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'}, status=status.HTTP_401_UNAUTHORIZED)

        if not session_token.startswith("Bearer "):
            return Response({ 'code': 'INVALID_TOKEN_FORMAT','status': 'error', 'message': 'Invalid token format'}, status=status.HTTP_400_BAD_REQUEST)

        login_session_token = session_token.split(" ")[1]
        refused = uploads.files_refusal(request, ('profile_pic', 'banner'))
        if refused:
            return refused
        profile_pic = request.FILES.get("profile_pic")
        banner = request.FILES.get("banner")
        username = request.data.get('username')
        fullname = request.data.get('fullname')
        description = request.data.get('description')
        country = request.data.get('country')
        # The city. It was never accepted here, so the only way it could ever be
        # set was the daily IP guess - and that guess put a Lagos player in
        # Ilorin with no way to correct it.
        state = request.data.get('state')
        interests = request.data.get('interests')

        user = Users.objects.filter(login_session_token=login_session_token).first()
        if user is None:
            return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'}, status=status.HTTP_401_UNAUTHORIZED)
        if user.login_session_created_at is None or timezone.now() - user.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
            return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'}, status=401)

        try:
            profile = UserProfile.objects.get(user=user)
        except UserProfile.DoesNotExist:
            return Response({ 'code': 'USER_PROFILE_DOES_NOT','status': 'error', 'message': 'User profile does not exist'}, status=status.HTTP_404_NOT_FOUND)

        # The same rules as the settings rename door (views_settings): stored
        # stripped and lowercased, 3 to 30 letters, numbers or underscores.
        # This door saved whatever was typed, and on 12 October a username
        # ending in a space made that player's profile unreachable: /u/<name>
        # strips the space, finds nobody, and serves a missing page with
        # noindex (check-search, 16 October, inbox 461).
        if username is not None:
            username = normalize_username(username)
        if username and username != normalize_username(user.username):
            problem = username_problem(username)
            if problem:
                return Response({'code': 'USERNAME_INVALID', 'status': 'error',
                                 'message': problem, 'field': 'username'},
                                status=status.HTTP_400_BAD_REQUEST)
            refusal = username_refusal(username, email=user.email, exclude_user=user)
            if refusal:
                code, message, data = refusal
                return Response({'code': code, 'status': 'error',
                                 'message': message, 'data': data,
                                 'field': 'username'},
                                status=status.HTTP_409_CONFLICT)
            user.username = username
        if fullname:
            user.full_name = fullname
        if description:
            profile.description = description
        if country:
            user.country = country
            # Saying it settles it. It stops being a guess the moment somebody
            # chooses, so the screen stops offering to correct it.
            user.country_is_guess = False
        if state is not None:
            user.state = str(state).strip()
        if profile_pic:
            if not profile_pic.content_type.startswith("image/"):
                return Response({ 'code': 'INVALID_PROFILE_PICTURE_FORMAT','status': 'error', 'message': 'Invalid profile picture format'}, status=status.HTTP_400_BAD_REQUEST)
            profile.profile_picture = profile_pic
        if banner:
            if not banner.content_type.startswith("image/"):
                return Response({ 'code': 'INVALID_BANNER_FORMAT','status': 'error', 'message': 'Invalid banner format'}, status=status.HTTP_400_BAD_REQUEST)
            profile.banner = banner

        user.save()
        profile.save()

        if interests and isinstance(interests, list):
            UserInterests.objects.filter(user=user).delete()
            interests_objects = [UserInterests(user=user, interests=interest) for interest in interests]
            UserInterests.objects.bulk_create(interests_objects)

        return Response(
            {
                'status': 'success',
                'message': 'Profile updated successfully',
                'data': {
                    'username': user.username,
                    'fullname': user.full_name,
                    'profile_pic': profile.profile_picture.url if profile.profile_picture else None,
                    'banner': profile.banner.url if profile.banner else None,
                    'description': profile.description,
                    'country': user.country,
                    'interests': interests,
                },
            },
            status=status.HTTP_200_OK,
        )

    except Http404:
        return Response({ 'code': 'NOT_FOUND','status': 'error', 'message': 'Not found'}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return Response({ 'code': 'UNEXPECTED_ERROR_OCCURRED_PLEASE','status': 'error', 'message': 'An unexpected error occurred. Please try again later.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
def upload_avatar(request):
    """POST /auth/upload-avatar/ - multipart avatar upload → media/profile_pictures/.

    Returns the absolute URL. Storage is Django's configured backend, so the
    M2 S3 cutover needs no change here.
    """
    user, err = _user_from_bearer(request)
    if err:
        return err

    refused = uploads.files_refusal(request, ('profile_picture', 'profile_pic', 'avatar'))
    if refused:
        return refused
    avatar = request.FILES.get('profile_picture') or request.FILES.get('profile_pic') or request.FILES.get('avatar')
    if not avatar:
        return Response(
            { 'code': 'PROFILE_PICTURE_FILE_REQUIRED','status': 'error', 'message': 'profile_picture file is required'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (avatar.content_type or '').startswith('image/'):
        return Response(
            { 'code': 'INVALID_IMAGE_FORMAT','status': 'error', 'message': 'Invalid image format'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.profile_picture = avatar
    profile.save()

    return Response({
        'status': 'success',
        'message': 'Avatar updated successfully',
        'data': {'profile_picture': request.build_absolute_uri(profile.profile_picture.url)},
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
def upload_banner(request):
    """POST /auth/upload-banner/ - multipart banner upload → media/banners/."""
    user, err = _user_from_bearer(request)
    if err:
        return err

    refused = uploads.files_refusal(request, 'banner')
    if refused:
        return refused
    banner = request.FILES.get('banner')
    if not banner:
        return Response(
            { 'code': 'BANNER_FILE_REQUIRED','status': 'error', 'message': 'banner file is required'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not (banner.content_type or '').startswith('image/'):
        return Response(
            { 'code': 'INVALID_IMAGE_FORMAT','status': 'error', 'message': 'Invalid image format'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.banner = banner
    profile.save()

    return Response({
        'status': 'success',
        'message': 'Banner updated successfully',
        'data': {'banner': request.build_absolute_uri(profile.banner.url)},
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
def update_favorite_games(request):
    """POST /auth/update-favorite-games/ - Bearer + {game_ids:[int]}.

    Header-auth replacement for edit_favorite_games (which took the token in the
    body). Replaces the user's favorite games with the given set.
    """
    user, err = _user_from_bearer(request)
    if err:
        return err

    # Two shapes. `games` carries the gamertag and which title is the main game,
    # which is what the editor has always collected and what this endpoint used
    # to throw away. `game_ids` is the old shape and still works.
    games = request.data.get('games')
    game_ids = request.data.get('game_ids')

    if isinstance(games, list):
        entries = []
        for item in games:
            if not isinstance(item, dict):
                continue
            gid = item.get('game_id') or item.get('id')
            if not gid:
                continue
            entries.append({
                'game_id': gid,
                'gamertag': (item.get('gamertag') or '').strip()[:64],
                'is_main': bool(item.get('is_main') or item.get('isMain')),
            })
    elif isinstance(game_ids, list):
        entries = [{'game_id': gid, 'gamertag': '', 'is_main': False} for gid in game_ids]
    else:
        return Response(
            { 'code': 'SEND_GAMES_GAME_ID','status': 'error', 'message': 'Send games: [{game_id, gamertag, is_main}] or game_ids: [int]'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Exactly one main game, and only when there is anything at all. The profile
    # displays a single one, so two would be a rendering bug in waiting.
    if entries and not any(e['is_main'] for e in entries):
        entries[0]['is_main'] = True
    seen_main = False
    for entry in entries:
        if entry['is_main'] and seen_main:
            entry['is_main'] = False
        seen_main = seen_main or entry['is_main']

    try:
        with transaction.atomic():
            FavoriteGames.objects.filter(user=user).delete()
            for entry in entries:
                game = get_object_or_404(Games, game_id=entry['game_id'])
                FavoriteGames.objects.create(
                    user=user, game=game,
                    gamertag=entry['gamertag'], is_main=entry['is_main'],
                )
    except Games.DoesNotExist:
        return Response(
            { 'code': 'ONE_MORE_GAMES_NOT','status': 'error', 'message': 'One or more games not found'},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response({
        'status': 'success',
        'message': 'Favorite games updated successfully',
        'data': {'favorite_games': _favorite_games_payload(user, request)},
    }, status=status.HTTP_200_OK)


def _favorite_games_payload(user, request):
    """Favourite games as objects, main game first.

    This used to be a list of bare titles, so the editor could not show a
    gamertag or a star even once they were stored.
    """
    rows = (
        FavoriteGames.objects.filter(user=user)
        .select_related('game')
        .order_by('-is_main', 'game__game_title')
    )
    return [
        {
            'id': row.game.game_id,
            'game_id': row.game.game_id,
            'name': row.game.game_title,
            'game_title': row.game.game_title,
            'logo': request.build_absolute_uri(row.game.logo.url) if row.game.logo else None,
            'gamertag': row.gamertag,
            'is_main': row.is_main,
        }
        for row in rows
    ]


PLATFORM_LABELS = {'discord': 'Discord', 'steam': 'Steam'}


def _gaming_accounts_payload(user):
    """The accounts this person has PROVEN are theirs, as a list for the profile.

    Only rows Discord or Steam confirmed at sign-in (verified and connected).
    A handle typed into the old Gaming Accounts boxes is not shown anywhere:
    it was never proven, and showing it beside proven ones made the two look
    the same (CEO, 8 October 2026, inbox 417: "You shouldn't as a user have to
    input your usernames or id for discord or steams, it should show once you
    connect"). The rows stay in the table, unshown.

    A list because the profile draws a list; the old dict keyed by platform
    reached a page that only reads arrays, so no account ever showed.
    """
    from .models import PlatformAccount

    out = []
    for row in (PlatformAccount.objects
                .filter(user=user, verified=True, connected=True)
                .order_by('platform')):
        out.append({
            'platform': row.platform,
            'label': PLATFORM_LABELS.get(row.platform, row.platform.title()),
            'handle': row.display_name or row.gamertag,
            'username': row.gamertag,
            'avatar': row.avatar_url,
            # Steam's own page for the account, which is public. Discord has
            # no public profile page to point at.
            'url': ('https://steamcommunity.com/profiles/%s' % row.gamertag
                    if row.platform == 'steam' and row.gamertag.isdecimal() else ''),
        })
    return out


@api_view(['GET'])
def lookup_user(request):
    """Resolve a username (or email) to a public profile card.

    The wallet's send flow needs to show who it is about to pay. It used to
    synthesize that card in the frontend - a made-up display name, a stock
    portrait and a coin-flip "verified" tick - which meant the confirmation
    screen could show a person who does not exist. This returns the real row or
    a 404.

    Deliberately thin: username, display name, avatar. No email, no wallet, no
    counts, so it cannot be used to enumerate account details.
    """
    session_token = request.headers.get('Authorization')
    if not session_token or not session_token.startswith('Bearer '):
        return Response({ 'code': 'AUTHORIZATION_HEADER_REQUIRED','status': 'error', 'message': 'Authorization header is required'},
                        status=status.HTTP_401_UNAUTHORIZED)

    viewer = Users.objects.filter(login_session_token=session_token.split(' ', 1)[1]).first()
    if viewer is None:
        return Response({ 'code': 'INVALID_EXPIRED_SESSION_TOKEN','status': 'error', 'message': 'Invalid or expired session token'},
                        status=status.HTTP_401_UNAUTHORIZED)
    if viewer.login_session_created_at is None or \
            timezone.now() - viewer.login_session_created_at > timedelta(minutes=session_timeout_minutes()):
        return Response({ 'code': 'SESSION_TOKEN_EXPIRED','status': 'error', 'message': 'Session token has expired'},
                        status=status.HTTP_401_UNAUTHORIZED)

    query = (request.GET.get('q') or request.GET.get('username') or '').strip().lstrip('@')
    if len(query) < 3:
        return Response({'status': 'error', 'code': 'QUERY_TOO_SHORT',
                         'message': 'Enter at least 3 characters.'},
                        status=status.HTTP_400_BAD_REQUEST)

    if query.lower() == (viewer.username or '').lower():
        return Response({'status': 'error', 'code': 'SELF_TRANSFER',
                         'message': 'You cannot send VENT COINS to yourself.'},
                        status=status.HTTP_400_BAD_REQUEST)

    user = (Users.objects.filter(username__iexact=query).first()
            or Users.objects.filter(email__iexact=query).first())
    if user is None or not user.is_active:
        return Response({'status': 'error', 'code': 'ACCOUNT_NOT_FOUND',
                         'message': 'No V-ENT account with that username.'},
                        status=status.HTTP_404_NOT_FOUND)

    profile = UserProfile.objects.filter(user=user).first()
    avatar = (request.build_absolute_uri(profile.profile_picture.url)
              if profile and profile.profile_picture else None)

    return Response({
        'status': 'success',
        'message': 'User found',
        'data': {'user': {
            'user_id': user.user_id,
            'username': user.username,
            'full_name': user.full_name,
            'avatar': avatar,
            'profile_picture': avatar,
            # The founder mark travels with the name. Without it this lookup
            # described somebody more completely than the badge allowed, and
            # whichever screen reads it drew a founder without their mark.
            'founder_badge': bool(getattr(user, 'is_founder', False)
                                  and user.show_founder_badge),
        }},
    }, status=status.HTTP_200_OK)


def _may_message(viewer, owner):
    """Deferred import: views_usersearch imports from this module."""
    from .views_usersearch import may_message
    return may_message(viewer, owner)


def _message_policy(owner):
    from .views_usersearch import message_policy
    return message_policy(owner)


#: A sitemap file holds at most 50,000 addresses; this leaves room for the rest.
INDEXABLE_PROFILES_CAP = 40000


@api_view(['GET'])
@permission_classes([AllowAny])
def indexable_profiles(request):
    """GET /users/indexable/ - every profile a search engine may list.

    For the sitemap (inbox 460, 16 October 2026): /u/<username> is the most
    linkable page the platform has and the sitemap named none of the 175. The
    same tests public_profile applies before it shows a profile, plus the
    owner's own "show in search" setting (inbox 399): an active account that is
    not deactivated, a profile anybody may view, indexing left on. Usernames
    only, the public half of a profile.
    """
    from .models import UserSetting

    users = list(Users.objects.filter(is_active=True, is_deactivated=False)
                 .only('user_id', 'username', 'last_login', 'date_joined')
                 .order_by('user_id')[:INDEXABLE_PROFILES_CAP])
    settings_by_user = {s.user_id: s for s in UserSetting.objects.filter(
        user_id__in=[u.pk for u in users])}
    rows = []
    for user in users:
        privacy = privacy_of(user, settings_by_user)
        # can_view_profile's answer for a visitor with no account, read from
        # the setting already fetched rather than one query per person.
        if privacy.get('profile_visibility', 'public') in ('private', 'followers'):
            continue
        if not privacy.get('indexable', True):
            continue
        rows.append({'username': user.username,
                     'updated_at': user.last_login or user.date_joined})
    return Response({'status': 'success', 'message': 'Indexable profiles',
                     'data': {'profiles': rows, 'count': len(rows)}})


@api_view(['GET'])
@permission_classes([AllowAny])
def public_profile(request, user_id):
    """GET /user/<username or id>/profile/ - somebody else's profile.

    The frontend has called this since profiles could be opened by id, and it
    answered 404, so every link to another player - and every link the Share
    button was meant to produce - led nowhere.

    Public means public: no email, no wallet, no penalty points, no session
    state. Anything here can be read by anyone with the link, which is the point
    of a share button.
    """
    from .models import SocialLink, UserInterests

    # By username first, because that is the address people see and share.
    # /u/3 is against the slug rule and lets anybody walk the user table by
    # counting; the numeric form stays only so old links keep working.
    who = str(user_id).strip()
    user = Users.objects.filter(username__iexact=who, is_active=True).first()
    if user is None and who.isdecimal():
        user = Users.objects.filter(user_id=int(who), is_active=True).first()
    if user is None or getattr(user, 'is_deactivated', False):
        return Response(
            { 'code': 'NO_SUCH_PROFILE','status': 'error', 'message': 'No such profile'},
            status=status.HTTP_404_NOT_FOUND,
        )

    # A private profile is private. A followers-only profile is private to
    # anybody who is not following. Both were stored and neither was read.
    viewer, _ignored = _user_from_bearer(request)
    if not can_view_profile(viewer if not _ignored else None, user):
        return Response({
            'status': 'error',
            'code': 'PRIVATE_PROFILE',
            'message': f'{user.username} keeps their profile private.',
            'data': {'username': user.username, 'profile_visibility': 'restricted'},
        }, status=status.HTTP_403_FORBIDDEN)

    privacy = privacy_of(user)

    profile = UserProfile.objects.filter(user=user).first()
    interests = list(UserInterests.objects.filter(user=user).values_list('interests', flat=True))
    social_links = list(SocialLink.objects.filter(user=user).values('title', 'url'))
    achievements = list(user.achievements.values('name', 'description', 'logo'))

    return Response({
        'status': 'success',
        'message': 'Profile retrieved',
        'data': {
            'user_id': user.user_id,
            'username': user.username,
            'full_name': user.full_name,
            # "Indexable in search" (inbox 399): the profile page reads this
            # and asks search engines to leave it out.
            'indexable': bool(privacy.get('indexable', True)),
            'country': user.country if privacy.get('show_location', True) else None,
            'state': user.state if privacy.get('show_location', True) else None,
            'email': user.email if privacy.get('show_email') else None,
            'description': profile.description if profile else None,
            'profile_picture': request.build_absolute_uri(profile.profile_picture.url) if profile and profile.profile_picture else None,
            'banner': request.build_absolute_uri(profile.banner.url) if profile and profile.banner else None,
            'interests': interests,
            'social_links': social_links,
            'favorite_games': _favorite_games_payload(user, request),
            'gaming_accounts': _gaming_accounts_payload(user),
            'achievements': achievements,
            'is_founding_member': user.is_founding_member,
            # The badge is only reported when the person is wearing it, so a
            # profile that switched it off does not show one anywhere.
            'founder_badge': bool(getattr(user, 'is_founder', False) and user.show_founder_badge),
            'follower_count': follower_count('user', user.user_id),
            'following_count': Follow.objects.filter(follower=user).count()
                               + OrgFollower.objects.filter(user=user).count(),
            # Whether the person READING this follows them, so the button says
            # Following rather than Follow. Never None for a signed-out
            # visitor: that is a third state nothing on the frontend handles.
            'is_following': is_following(viewer, 'user', user.user_id),
            'date_joined': user.date_joined,
            # Whether the person reading this may start a conversation. The
            # profile had no way to message anybody at all, and the setting
            # that governs it was written and never read, so it is reported
            # here and enforced in dm_send.
            'can_message': _may_message(viewer if not _ignored else None, user),
            # What they SAY they accept, so a viewer with no button knows why.
            # Never derived from the viewer: a block also makes can_message
            # false, and reporting that here would tell somebody they had been
            # blocked. Blocked and simply-not-allowed look identical.
            'message_policy': _message_policy(user),
            # What this person actually has. Without these the profile page
            # had nothing of theirs to draw and filled its panels from the
            # reader's own endpoints, which is how somebody else's profile
            # ended up showing your teams and your tournaments.
            'teams': _public_teams(user),
            'tournaments': _public_tournaments(user),
            'gallery': _public_gallery_rows(request, user),
            'esports_images': _public_gallery_rows(request, user, esports=True),
        },
    }, status=status.HTTP_200_OK)


def _public_teams(user):
    """The teams this person is in OR owns.

    Owning one and being a row in TeamMembers are separate facts here, and a
    team's owner is very often not in its member table - reading only the
    member table reported "no teams" for somebody running five of them.
    """
    from .models import TeamMembers, Teams

    rows = {}

    def add(team, is_captain=False, is_owner=False):
        if team is None:
            return
        row = rows.setdefault(team.team_id, {
            'id': team.team_id,
            'team_id': team.team_id,
            'slug': team.slug,
            'name': team.team_name,
            'game': team.game.game_title if team.game else None,
            'member_count': team.number_of_members,
            'is_captain': False,
            'is_owner': False,
        })
        row['is_captain'] = row['is_captain'] or is_captain
        row['is_owner'] = row['is_owner'] or is_owner

    for m in TeamMembers.objects.filter(user=user).select_related('team', 'team__game'):
        add(m.team, is_captain=m.is_captain)
    for team in Teams.objects.filter(team_owner=user).select_related('game'):
        add(team, is_owner=True)
    return list(rows.values())


def _public_tournaments(user):
    """Tournaments this person has played in or run, newest first.

    Both, because a profile is asked "what have they done", and running one is
    as much an answer as entering one. Drafts are excluded: an unpublished
    tournament is not a thing that happened.
    """
    from vent_tournament.models import Tournament, TournamentRegistration

    rows = {}
    entered = (TournamentRegistration.objects
               .filter(user=user, tournament__is_draft=False)
               .select_related('tournament', 'tournament__tournament_game'))
    for reg in entered:
        t = reg.tournament
        rows[t.tournament_id] = {
            'id': t.tournament_id,
            'tournament_id': t.tournament_id,
            'slug': t.slug,
            'name': t.tournament_title,
            'title': t.tournament_title,
            'game': t.tournament_game.game_title if t.tournament_game else None,
            'start_date': t.start_date_and_time,
            'role': 'player',
            'status': reg.status,
        }
    for t in Tournament.objects.filter(tournament_creator=user, is_draft=False) \
            .select_related('tournament_game'):
        row = rows.get(t.tournament_id)
        if row:
            row['role'] = 'organizer and player'
            continue
        rows[t.tournament_id] = {
            'id': t.tournament_id,
            'tournament_id': t.tournament_id,
            'slug': t.slug,
            'name': t.tournament_title,
            'title': t.tournament_title,
            'game': t.tournament_game.game_title if t.tournament_game else None,
            'start_date': t.start_date_and_time,
            'role': 'organizer',
            'status': None,
        }
    return sorted(rows.values(), key=lambda r: (r['start_date'] is None, r['start_date']),
                  reverse=True)


def _public_gallery_rows(request, user, esports=False):
    """Their pictures. Released esports ones are public by definition; personal
    ones ride on whether the profile itself may be read, which the caller has
    already decided by the time it reaches here."""
    from .models import UserGallery
    from .views_gallery_release import serialize_image

    if esports:
        items = UserGallery.objects.filter(
            user=user, kind=UserGallery.KIND_ESPORTS, released_at__isnull=False)
    else:
        items = UserGallery.objects.filter(user=user, kind=UserGallery.KIND_PERSONAL)
    return [serialize_image(request, i) for i in items]


def privacy_of(user, settings_by_user=None):
    """This account's privacy preferences, with the defaults filled in.

    Stored preferences were being written and never read, so "Private" was a
    radio button that changed nothing. Everything that serves a profile asks
    here first.
    """
    from .models import UserSetting

    defaults = {
        'profile_visibility': 'public',
        'show_email': False,
        'show_location': True,
        'show_birthday': False,
        'allow_direct_messages': 'anyone',
        'indexable': True,
    }
    # `settings_by_user` ({user_id: UserSetting}) lets a caller reading many
    # accounts at once fetch every setting in one query (indexable_profiles).
    if settings_by_user is not None:
        setting = settings_by_user.get(user.pk)
    else:
        setting = UserSetting.objects.filter(user=user).first()
    if setting is None:
        return defaults
    stored = dict((setting.data or {}).get('privacy') or {})
    # Saved by the Privacy panel under names nothing read, until 30 September
    # 2026 (views_settings.LEGACY_NAMES). The new name wins where both exist.
    for old, new in (('allow_dm_from', 'allow_direct_messages'),
                     ('search_indexable', 'indexable')):
        if old in stored and new not in stored:
            stored[new] = stored[old]
    return {**defaults, **{k: v for k, v in stored.items() if k in defaults}}


def can_view_profile(viewer, owner):
    """Whether `viewer` may see `owner`'s full profile."""
    if viewer is not None and viewer.pk == owner.pk:
        return True

    visibility = privacy_of(owner).get('profile_visibility', 'public')
    if visibility == 'public':
        return True
    if visibility == 'private':
        return False
    if visibility == 'followers':
        if viewer is None:
            return False
        # There is no follow table on this platform yet, so followers-only
        # resolves to private for everybody but the owner. Closed is the right
        # way to be wrong here: falling open would publish a profile the person
        # asked to restrict.
        return False
    return True
