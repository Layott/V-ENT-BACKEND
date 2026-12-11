"""Asking a named player or a named team to enter a tournament.

CEO, 29 August 2026: "tournament organizers, should be able to invite people or
teams to their events."

There were already invite codes, which are a different thing: an organiser makes
sixty-four of them and hands them out, and whoever holds one can spend it. That
works for "the Lagos lot" and not at all for "I want these four teams in this
bracket", where the organiser ends up keeping a spreadsheet of which code went
to whom and chasing the ones that never got used.

An invitation is addressed. It names who it is for, it tells them, and they
accept or decline. The organiser's list is then the answer to "who have I asked
and what did they say", which is the question they actually have.

    GET    /tournament/<t>/invitations/        the organiser's list
    POST   /tournament/<t>/invitations/        ask somebody
    DELETE /tournament/<t>/invitations/<id>/   withdraw it
    POST   /tournament/<t>/invitations/<id>/respond/   accept or decline

Accepting does not register anybody. It says yes, and the organiser or the
player completes registration through the ordinary path, which is the one that
checks entry requirements and takes the entry fee. An invitation that quietly
registered somebody would be an invitation that quietly charged them.
"""

import datetime

from django.db import models
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from vent_auth.models import Teams, Users
from vent_auth.refs import team_by_ref

from .access import PLACE_REFUSAL, may_place
from .models import Tournament, TournamentInvitation, TournamentRegistration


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


def _may_place(user, tournament):
    # The organiser, an admin running it, or a helper holding `place`: the one
    # question every door that decides who is in asks (access.py). This asked
    # for the creator alone, so an admin who runs the tournament saw the tab and
    # was refused its list, and a helper given "place entrants" had no way in
    # (inbox 633, 4 December 2026).
    return may_place(user, tournament)


def _place_refusal():
    code, sentence = PLACE_REFUSAL
    return _error(sentence, code, status.HTTP_403_FORBIDDEN)


def _may_answer(user, invitation):
    """Who gets to say yes.

    A player answers their own invitation. A team's is answered by whoever owns
    the team, because entering a tournament commits the roster.
    """
    if user is None:
        return False
    if invitation.user_id:
        return invitation.user_id == user.user_id
    if invitation.team_id:
        return invitation.team.team_owner_id == user.user_id
    return False


def serialize(invitation):
    return {
        'id': invitation.id,
        'status': invitation.status,
        'message': invitation.message,
        'created_at': invitation.created_at,
        'answered_at': invitation.answered_at,
        'player': ({'username': invitation.user.username,
                    'full_name': invitation.user.full_name}
                   if invitation.user_id else None),
        'team': ({'name': invitation.team.team_name,
                  'slug': getattr(invitation.team, 'slug', None)}
                 if invitation.team_id else None),
        'email': invitation.email or None,
    }


def _email_them(invitation, tournament):
    """Ask somebody who has no account here yet.

    They cannot be notified in an app they have never opened, so this is the
    one invitation that has to be an email. It carries the tournament's public
    address: a signed-out visitor can read the whole page and decide, which is
    the point of the public-by-default rule, and the sign-up only comes when
    they want to enter.
    """
    from django.conf import settings
    from vent_auth.views_helpers import send_email

    base = (getattr(settings, 'FRONTEND_URL', '') or 'https://v-ent.co').rstrip('/')
    link = '%s/tournaments/%s' % (base, tournament.slug or tournament.tournament_id)
    organiser = getattr(tournament.tournament_creator, 'username', 'The organiser')
    note = invitation.message or ''

    body = (
        '<p>%s has invited you to <strong>%s</strong> on V-ENT.</p>'
        '%s'
        '<p><a href="%s">Have a look at the tournament</a></p>'
        '<p>You can read everything about it without an account. '
        'You will need one to enter.</p>'
    ) % (organiser, tournament.tournament_title,
         ('<p>%s</p>' % note) if note else '', link)

    try:
        send_email(invitation.email,
                   'You have been invited to %s' % tournament.tournament_title,
                   body)
    except Exception:                                       # noqa: BLE001
        # Same reasoning as the notification below: an invitation that exists
        # and was not announced is recoverable, one that was not created is not.
        pass


def _tell_them(invitation, tournament):
    """Say it, once, to whoever can answer it."""
    if invitation.email and not invitation.user_id:
        _email_them(invitation, tournament)
        return
    if invitation.user_id:
        recipient = invitation.user
    elif invitation.team_id:
        recipient = invitation.team.team_owner
    else:
        return
    if recipient is None:
        return
    try:
        from vent_auth.views_notifications import create_notification
        create_notification(
            user=recipient, category='tournament',
            title='You have been invited to %s' % tournament.tournament_title,
            body=invitation.message or 'The organiser asked you to enter.',
            link='/tournaments/%s' % (tournament.slug or tournament.tournament_id),
            metadata={'invitation_id': invitation.id},
        )
    except Exception:                                       # noqa: BLE001
        # An invitation that exists and was not announced is recoverable: the
        # organiser can see it pending and chase. One that failed to be created
        # because the notification failed is not.
        pass


@api_view(['GET', 'POST'])
def invitations(request, tournament_id):
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)
    if not _may_place(user, tournament):
        return _place_refusal()

    if request.method == 'GET':
        rows = (TournamentInvitation.objects
                .filter(tournament=tournament)
                .select_related('user', 'team'))
        return _ok({'invitations': [serialize(i) for i in rows],
                    'count': rows.count()})

    # Asking people is what costs mail, so POST (never the list) is limited:
    # 10 requests a minute per organiser, the project's own limiter.
    from django.conf import settings
    from vent_auth.throttle import too_many
    if getattr(settings, 'AUTH_THROTTLE_ENABLED', True) and too_many(
            request, 'tournament-invite', 10, extra=str(user.user_id)):
        return Response(
            {'status': 'error', 'code': 'TOO_MANY_ATTEMPTS',
             'message': 'Too many invitations just now. Wait a minute and try again.',
             'retry_after_seconds': 60},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={'Retry-After': '60'})

    if 'emails' in request.data:
        return _invite_many(request, user, tournament)

    return _invite_one(
        user, tournament,
        str(request.data.get('username') or '').strip(),
        str(request.data.get('team') or '').strip(),
        str(request.data.get('email') or '').strip().lower(),
        str(request.data.get('message') or '').strip()[:280])


def _invite_one(user, tournament, username, team_ref, email, note,
                quiet_repeat=False):
    """Ask one player, team or address. The single path, and the bulk path's
    only way in, so the rules cannot drift apart. Answers a Response."""
    given = [bool(username), bool(team_ref), bool(email)]
    if sum(given) != 1:
        return _error('Name a player, a team, or an email address.',
                      'VALIDATION_ERROR')

    invited_user = None
    invited_team = None
    if email:
        try:
            validate_email(email)
        except ValidationError:
            return _error('That is not an email address.', 'VALIDATION_ERROR',
                          extra={'field': 'email'})
        # An address that already belongs to somebody becomes an invitation to
        # THEM, so it appears in their invitations in the app rather than only
        # in a mailbox they may never open. The organiser typed an address
        # because that is what they had, not because they wanted email.
        invited_user = Users.objects.filter(email__iexact=email).first()
        if invited_user is not None:
            if invited_user.user_id == user.user_id:
                return _error('You do not need to invite yourself.',
                              'VALIDATION_ERROR')
            email = ''
    elif username:
        invited_user = Users.objects.filter(username__iexact=username).first()
        if invited_user is None:
            return _error('No player by that name.', 'NOT_FOUND',
                          status.HTTP_404_NOT_FOUND)
        if invited_user.user_id == user.user_id:
            return _error('You do not need to invite yourself.',
                          'VALIDATION_ERROR')
    else:
        invited_team = team_by_ref(team_ref)
        if invited_team is None:
            return _error('No team by that name.', 'NOT_FOUND',
                          status.HTTP_404_NOT_FOUND)

    # Somebody already in the tournament needs no invitation (both paths).
    entered = TournamentRegistration.objects.filter(
        tournament=tournament, status__in=('pending', 'confirmed'))
    if invited_user is not None and entered.filter(user=invited_user).exists():
        return _error('They are already entered in this tournament.',
                      'ALREADY_ENTERED', status.HTTP_409_CONFLICT)
    if invited_team is not None and entered.filter(team=invited_team).exists():
        return _error('That team is already entered in this tournament.',
                      'ALREADY_ENTERED', status.HTTP_409_CONFLICT)

    if email:
        existing = TournamentInvitation.objects.filter(
            tournament=tournament, email=email).first()
    else:
        existing = TournamentInvitation.objects.filter(
            tournament=tournament, user=invited_user, team=invited_team).first()
    if existing is not None:
        if existing.status == TournamentInvitation.PENDING:
            if quiet_repeat and existing.created_at >= (
                    timezone.now() - datetime.timedelta(hours=24)):
                # A pasted list sent twice must not mail everyone twice.
                return _ok({'invitation': serialize(existing),
                            'already_invited': True},
                           'They were asked in the last day.')
            # Asking again is a reminder, not a second invitation.
            _tell_them(existing, tournament)
            return _ok({'invitation': serialize(existing), 'reminded': True},
                       'They have been reminded.')
        if existing.status == TournamentInvitation.ACCEPTED:
            return _error('They have already accepted.', 'ALREADY_ACCEPTED',
                          status.HTTP_409_CONFLICT)
        # Declined or withdrawn: asking again reopens the same row, so the
        # recipient's list does not fill up with the same tournament.
        existing.status = TournamentInvitation.PENDING
        existing.answered_at = None
        existing.message = note
        existing.save(update_fields=['status', 'answered_at', 'message'])
        _tell_them(existing, tournament)
        return _ok({'invitation': serialize(existing), 'reopened': True},
                   'Asked again.')

    invitation = TournamentInvitation.objects.create(
        tournament=tournament, user=invited_user, team=invited_team,
        email=email,
        message=note,
        invited_by=user)
    _tell_them(invitation, tournament)
    return Response({'status': 'success',
                     'data': {'invitation': serialize(invitation)},
                     'message': 'Invitation sent.'},
                    status=status.HTTP_201_CREATED)


BULK_LIMIT = 50


def _invite_many(request, user, tournament):
    """Ask a pasted list of addresses (CEO, 10 December 2026, inbox 657:
    "SHOULD BE A WAY TO SEND MAILS IN BULK").

    Every address goes through `_invite_one`, so the validation, the "already
    a member" routing, the reminder and the email are the single path's own.
    The permission check already ran once, for the request.
    """
    raw = request.data.get('emails')
    if isinstance(raw, str):
        import re
        raw = [p for p in re.split(r'[\s,;]+', raw) if p]
    if not isinstance(raw, (list, tuple)):
        return _error('Send a list of email addresses.', 'VALIDATION_ERROR')

    seen = set()
    addresses = []
    for item in raw:
        address = str(item or '').strip().lower()
        if address and address not in seen:
            seen.add(address)
            addresses.append(address)
    if not addresses:
        return _error('Send a list of email addresses.', 'VALIDATION_ERROR')
    if len(addresses) > BULK_LIMIT:
        return _error('Send at most %d addresses at a time.' % BULK_LIMIT,
                      'BULK_TOO_MANY', extra={'limit': BULK_LIMIT,
                                              'received': len(addresses)})

    note = str(request.data.get('message') or '').strip()[:280]
    results = []
    counts = {'invited': 0, 'reminded': 0, 'reopened': 0,
              'already_invited': 0, 'refused': 0}
    for address in addresses:
        response = _invite_one(user, tournament, '', '', address, note,
                              quiet_repeat=True)
        data = response.data.get('data') or {}
        if response.status_code >= 400:
            kind = 'refused'
            entry = {'email': address, 'result': kind,
                     'code': response.data.get('code'),
                     'message': response.data.get('message')}
        else:
            if data.get('already_invited'):
                kind = 'already_invited'
            elif data.get('reminded'):
                kind = 'reminded'
            elif data.get('reopened'):
                kind = 'reopened'
            else:
                kind = 'invited'
            entry = {'email': address, 'result': kind,
                     'invitation': data.get('invitation')}
        counts[kind] += 1
        results.append(entry)
    counts['total'] = len(addresses)
    return _ok({'results': results, 'counts': counts},
               '%d of %d sent.' % (counts['invited'] + counts['reopened'],
                                   len(addresses)))


@api_view(['DELETE'])
def invitation_detail(request, tournament_id, invitation_id):
    """The organiser taking it back."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)
    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)
    if not _may_place(user, tournament):
        return _place_refusal()

    invitation = TournamentInvitation.objects.filter(
        tournament=tournament, pk=invitation_id).first()
    if invitation is None:
        return _error('Invitation not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    # Withdrawn rather than deleted: the recipient was told about it, and a row
    # that vanishes leaves them with a notification pointing at nothing.
    invitation.status = TournamentInvitation.WITHDRAWN
    invitation.answered_at = timezone.now()
    invitation.save(update_fields=['status', 'answered_at'])
    return _ok({'invitation': serialize(invitation)}, 'Invitation withdrawn.')


@api_view(['POST'])
def respond(request, tournament_id, invitation_id):
    """The player, or the team's owner, saying yes or no."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    user = _viewer(request)
    if user is None:
        return _error('Sign in first.', 'AUTH_REQUIRED',
                      status.HTTP_401_UNAUTHORIZED)

    invitation = (TournamentInvitation.objects
                  .select_related('user', 'team')
                  .filter(tournament=tournament, pk=invitation_id).first())
    if invitation is None:
        return _error('Invitation not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)
    if not _may_answer(user, invitation):
        return _error('This invitation is not yours to answer.',
                      'NOT_YOURS', status.HTTP_403_FORBIDDEN)
    if invitation.status == TournamentInvitation.WITHDRAWN:
        return _error('The organiser withdrew this invitation.',
                      'WITHDRAWN', status.HTTP_409_CONFLICT)

    answer = str(request.data.get('answer') or '').strip().lower()
    if answer not in ('accept', 'decline'):
        return _error('Answer with accept or decline.', 'VALIDATION_ERROR')

    invitation.status = (TournamentInvitation.ACCEPTED if answer == 'accept'
                         else TournamentInvitation.DECLINED)
    invitation.answered_at = timezone.now()
    invitation.save(update_fields=['status', 'answered_at'])

    try:
        from vent_auth.views_notifications import create_notification
        who = (invitation.team.team_name if invitation.team_id
               else invitation.user.username)
        create_notification(
            user=tournament.tournament_creator, category='tournament',
            title='%s %sed your invitation' % (who, answer),
            body=tournament.tournament_title,
            link='/tournaments/%s/manage' % (tournament.slug
                                             or tournament.tournament_id),
            metadata={'invitation_id': invitation.id},
        )
    except Exception:                                       # noqa: BLE001
        pass

    return _ok({
        'invitation': serialize(invitation),
        # Accepting is not registering. Registration is the path that checks the
        # entry requirements and takes the entry fee, and an invitation that
        # quietly did that would be one that quietly charged somebody.
        'next': ('/tournaments/%s/register' % (tournament.slug
                                               or tournament.tournament_id)
                 if answer == 'accept' else None),
    }, 'Answer recorded.')


@api_view(['GET'])
def my_invitation(request, tournament_id):
    """The invitation this viewer can answer, if there is one.

    The organiser's list is theirs alone, so without this the recipient has no
    way to find the thing they were told about: the notification links to the
    tournament, and the tournament page had nothing to show them. An endpoint
    they cannot reach makes the accept and decline endpoint unreachable too,
    which is what `tools/endpoint-callers.py` caught.

    Answers `{invitation: null}` rather than 404 when there is none, because
    "you have not been invited" is a normal state of this page, not an error.
    """
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _error('Tournament not found.', 'NOT_FOUND',
                      status.HTTP_404_NOT_FOUND)

    user = _viewer(request)
    if user is None:
        return _ok({'invitation': None})

    # Theirs, or one addressed to a team they own.
    from vent_auth.models import Teams

    owned = list(Teams.objects.filter(team_owner=user).values_list('team_id', flat=True))
    invitation = (TournamentInvitation.objects
                  .select_related('user', 'team')
                  .filter(tournament=tournament, status=TournamentInvitation.PENDING)
                  .filter(models.Q(user=user) | models.Q(team_id__in=owned))
                  .first())
    return _ok({'invitation': serialize(invitation) if invitation else None})
