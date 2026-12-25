"""The addresses. Reading is public; writing needs a session and is limited."""
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from vent_auth import bot_check, inputs
from vent_auth.actors import actor_from_request
from vent_auth.decorators import ROLE_PERMISSIONS, admin_role_required
from vent_auth.throttle import limited
from vent_event.serializers import absolute_media_url

from . import service, subjects
from .models import Review


def _ok(data, message='OK', http=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message}, status=http)


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, data=None):
    return Response({'status': 'error', 'code': code, 'message': message,
                     'data': data or {}}, status=http)


def _refused(exc):
    return _err(exc.message, exc.code, exc.status, exc.data)


def _no_thing():
    return _err('There is nothing here to review.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)


def _no_review():
    return _err('No such review.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)


@api_view(['GET', 'POST', 'DELETE'])
@permission_classes([AllowAny])
def thing_reviews(request, kind, ref):
    """GET, POST or DELETE /reviews/<kind>/<ref>/."""
    subject = subjects.get(kind)
    if request.method == 'GET':
        # An expired or bad session reads as a stranger.
        viewer = None
        if request.headers.get('Authorization'):
            viewer, _ = actor_from_request(request)
        thing = subject.find(ref, viewer) if subject else None
        if thing is None:
            return _no_thing()
        after = inputs.read_text(request.GET, 'after', max_length=20)
        return _ok(service.page(subject, thing, viewer, after), 'Reviews.')

    user, err = actor_from_request(request)
    if err:
        return err
    return _write(request, subject, ref, user)


@api_view(['GET'])
@permission_classes([AllowAny])
def waiting(request):
    """GET /reviews/waiting/ - the signed-in person's own list, nobody else's."""
    user, err = actor_from_request(request)
    if err:
        return err
    return _ok({'waiting': [{
        'kind': subject.kind,
        'ref': subject.ref(thing),
        'title': subject.title(thing),
        'url': subject.url(thing),
        'image': absolute_media_url(request, *subject.image(thing)),
        'when': when.isoformat() if when else None,
    } for subject, thing, when in service.waiting(user)]}, 'Waiting for your review.')


#: Writes share one bucket; reading is never refused by it.
_limit = limited('review_write', 10)(lambda request: None)


def _write(request, subject, ref, user):
    refused = _limit(request)
    if refused is not None:
        return refused
    if request.method == 'POST':
        refused = bot_check.verify_challenge(request)
        if refused:
            return refused
    thing = subject.find(ref, user) if subject else None
    if thing is None:
        return _no_thing()
    try:
        if request.method == 'DELETE':
            service.remove(subject, thing, user)
            message, created = 'Your review is gone.', False
        else:
            # Who may is asked before what was sent.
            service.check(subject, thing, user)
            stars = inputs.read_int(request.data, 'stars', required=True, minimum=1, maximum=5)
            words = inputs.read_text(request.data, 'words', max_length=service.WORDS_MAX)
            _review, created = service.write(subject, thing, user, stars, words)
            message = 'Thank you.' if created else 'Your review is changed.'
    except service.ReviewError as exc:
        return _refused(exc)
    data = service.page(subject, thing, user)
    data['review'] = data['mine']
    return _ok(data, message, status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@api_view(['POST'])
@limited('review_report', 10)
def report_review(request, token):
    """POST /reviews/<token>/report/ - into the queue the admins already read."""
    user, err = actor_from_request(request)
    if err:
        return err
    review = Review.objects.select_related('author').filter(
        token=token, hidden_at__isnull=True).first()
    if review is None:
        return _no_review()
    reason = inputs.read_text(request.data, 'reason', max_length=20, default='other')
    detail = inputs.read_text(request.data, 'detail', max_length=2000)
    try:
        created = service.report(review, user, reason, detail)
    except service.ReviewError as exc:
        return _refused(exc)
    return _ok({}, 'Reported. Somebody will look at it.',
               status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@api_view(['POST'])
@admin_role_required(ROLE_PERMISSIONS['moderate_content'])
def moderate_review(request, token):
    """POST /reviews/<token>/moderate/ - {action: hide|restore, reason}."""
    review = Review.objects.select_related('author').filter(token=token).first()
    if review is None:
        return _no_review()
    action = inputs.read_choice(request.data, 'action', ('hide', 'restore'), required=True)
    reason = inputs.read_text(request.data, 'reason', max_length=300, required=True)
    service.moderate(review, request.admin_user, action == 'hide', reason)
    return _ok({'token': review.token, 'hidden': review.hidden_at is not None},
               'Hidden.' if action == 'hide' else 'Back.')
