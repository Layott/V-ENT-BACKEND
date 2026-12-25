"""Every read and write of a review. Nothing else touches the table.

A hidden review is left out of every list, average and count; only its author
still sees it, marked hidden.
"""
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from vent_auth.models import AdminAction, UserReport

from . import subjects
from .models import Review

PAGE = 10
WORDS_MAX = 1000


class ReviewError(Exception):
    def __init__(self, code, message, status=403, data=None):
        super().__init__(code)
        self.code = code
        self.message = message
        self.status = status
        self.data = data or {}


def shown():
    """The reviews that count."""
    return Review.objects.filter(hidden_at__isnull=True)


def _average(total, count):
    return round(total / count, 1) if count else None


# ---------------------------------------------------------------------------
# The numbers
# ---------------------------------------------------------------------------

def summary(kind, ids):
    """{id: {average, count, stars}} for every id asked, in one query."""
    ids = list(ids)
    spread = {i: {n: 0 for n in range(1, 6)} for i in ids}
    if ids:
        rows = (shown().filter(kind=kind, object_id__in=ids)
                .values('object_id', 'stars').order_by().annotate(n=Count('id')))
        for row in rows:
            spread[row['object_id']][row['stars']] = row['n']
    out = {}
    for i, stars in spread.items():
        count = sum(stars.values())
        out[i] = {'average': _average(sum(k * v for k, v in stars.items()), count),
                  'count': count, 'stars': {str(k): v for k, v in stars.items()}}
    return out


def ratings(kind, ids):
    """{id: {average, count}}, the shape a card carries. One query."""
    return {i: {'average': s['average'], 'count': s['count']}
            for i, s in summary(kind, ids).items()}


def attach(kind, things):
    """Put each thing's rating on it, one query for the whole list, so the
    serializer that draws it (`rating_of`) asks nothing per row."""
    things = list(things)
    found = ratings(kind, {t.pk for t in things})
    for thing in things:
        thing._rating = found[thing.pk]
    return things


def rating_of(kind, thing):
    """{average, count} for one card; attached by the list, else asked now."""
    attached = getattr(thing, '_rating', None)
    return attached if attached is not None else ratings(kind, [thing.pk])[thing.pk]


def score_of_owner(user):
    """A seller's or organiser's record over everything of theirs, one query."""
    mine = Q(pk__in=[])
    for kind, subject in subjects.SUBJECTS.items():
        ids = subject.owned_ids(user)
        if ids is not None:
            mine |= Q(kind=kind, object_id__in=ids)
    found = shown().filter(mine).aggregate(count=Count('id'), total=Sum('stars'))
    return {'average': _average(found['total'], found['count']), 'count': found['count']}


def written(kind, pairs):
    """Which of these (author id, object id) pairs hold a review, hidden or
    not: either way a second one is refused. One query for the whole list."""
    pairs = set(pairs)
    if not pairs:
        return set()
    found = Review.objects.filter(
        kind=kind, author_id__in={a for a, _ in pairs},
        object_id__in={o for _, o in pairs}).values_list('author_id', 'object_id')
    return pairs & set(found)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def person(user):
    from vent_auth.views_community import _avatar
    return {
        'username': user.username,
        'name': user.full_name or user.username,
        'avatar': _avatar(None, user),
        'founder_badge': bool(getattr(user, 'is_founder', False) and user.show_founder_badge),
    }


def row(review):
    return {
        'token': review.token,
        'author': person(review.author),
        'stars': review.stars,
        'words': review.words,
        'date': review.created_at.isoformat(),
        'edited': review.edited_at.isoformat() if review.edited_at else None,
        'verified': subjects.VERIFIED.get(review.verified, ''),
        'verified_code': review.verified,
    }


def mine(subject, thing, user):
    if user is None:
        return None
    return Review.objects.filter(kind=subject.kind, object_id=subject.object_id(thing),
                                 author=user).first()


def _mine_row(review):
    return None if review is None else {**row(review), 'hidden': review.hidden_at is not None}


def page(subject, thing, viewer, after=''):
    """What one thing's review section draws. The viewer's own review is `mine`
    and is not repeated in `reviews`."""
    pk = subject.object_id(thing)
    own = mine(subject, thing, viewer)
    rows = (shown().filter(kind=subject.kind, object_id=pk)
            .select_related('author').order_by('-created_at', '-id'))
    if own is not None:
        rows = rows.exclude(pk=own.pk)
    if after:
        last = Review.objects.filter(token=after, kind=subject.kind, object_id=pk).first()
        if last is not None:
            rows = rows.filter(Q(created_at__lt=last.created_at)
                               | Q(created_at=last.created_at, id__lt=last.id))
    rows = list(rows[:PAGE + 1])
    more = len(rows) > PAGE
    rows = rows[:PAGE]
    ok, reason = subjects.may(subject, viewer, thing)
    if ok and own is not None and own.hidden_at is not None:
        ok, reason = False, ('REVIEW_HIDDEN', 'A moderator has hidden your review.', {})
    may = {'ok': ok, 'code': '', 'message': subject.rule}
    if reason is not None:
        may.update(code=reason[0], message=reason[1], data=reason[2])
    return {
        'summary': summary(subject.kind, [pk])[pk],
        'reviews': [row(r) for r in rows],
        'next': rows[-1].token if more else None,
        'mine': _mine_row(own),
        'may': may,
    }


def waiting(user):
    """[(subject, thing, when)]: what this person may review now and has not,
    newest first. Each kind offers at most `WAITING` from one query; `may` is
    asked down the merged list until that many have passed."""
    offered = []
    for kind, subject in subjects.SUBJECTS.items():
        if not subject.is_open():
            continue
        done = Review.objects.filter(author=user, kind=kind).values('object_id')
        offered += [(subject, thing, when) for thing, when in subject.candidates(user, done)]
    offered.sort(key=lambda r: r[2].timestamp() if r[2] else 0, reverse=True)
    out = []
    for subject, thing, when in offered:
        if len(out) == subjects.WAITING:
            break
        if subjects.may(subject, user, thing)[0]:
            out.append((subject, thing, when))
    return out


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def check(subject, thing, user):
    """Raise ReviewError unless this person may write. Asked before any input is read."""
    ok, reason = subjects.may(subject, user, thing)
    if not ok:
        raise ReviewError(reason[0], reason[1], data=reason[2])


def write(subject, thing, user, stars, words=None):
    """Write or change the person's one review. Returns (review, created).

    `words=None` leaves the words already there (the anime rating sends none).
    """
    check(subject, thing, user)
    own = mine(subject, thing, user)
    if own is None:
        try:
            with transaction.atomic():
                own = Review.objects.create(
                    author=user, kind=subject.kind, object_id=subject.object_id(thing),
                    stars=stars, words=(words or '')[:WORDS_MAX],
                    verified=subject.basis(user, thing))
        except IntegrityError:
            own = mine(subject, thing, user)      # two presses at once
        else:
            _tell_owner(subject, thing, user, own)
            return own, True
    if own.hidden_at is not None:
        raise ReviewError('REVIEW_HIDDEN', 'A moderator has hidden your review.')
    own.stars = stars
    if words is not None:
        own.words = words[:WORDS_MAX]
    own.edited_at = timezone.now()
    own.save(update_fields=['stars', 'words', 'edited_at'])
    return own, False


def _tell_owner(subject, thing, author, review):
    owner = subject.owner(thing)
    if owner is None or owner.pk == author.pk:
        return
    from vent_auth.models import Notification
    from vent_auth.views_notifications import create_notification
    about = '%s:%s' % (subject.kind, subject.object_id(thing))
    # Delete and write again must not fill the owner's inbox.
    if Notification.objects.filter(user=owner, is_read=False, metadata__about=about,
                                   metadata__by=author.pk).exists():
        return
    create_notification(
        owner, subject.category, 'A new review',
        body='%s left %s stars on "%s".' % (author.username, review.stars, subject.title(thing)),
        link=subject.url(thing), metadata={'review': review.token, 'about': about, 'by': author.pk}, email=False)


def remove(subject, thing, user):
    own = mine(subject, thing, user)
    if own is None:
        raise ReviewError('NOT_FOUND', 'You have not reviewed this.', status=404)
    # Otherwise deleting and writing again would undo a moderator.
    if own.hidden_at is not None:
        raise ReviewError('REVIEW_HIDDEN', 'A moderator has hidden your review.')
    own.delete()


def report(review, user, reason, detail):
    """Into the queue that exists. Returns False when already waiting there."""
    if review.author_id == user.user_id:
        raise ReviewError('REVIEW_OWN', 'That is your own review.', status=400)
    context = 'review:%s' % review.token
    if UserReport.objects.filter(reporter=user, context=context,
                                 status__in=('open', 'reviewing')).exists():
        return False
    UserReport.objects.create(
        reporter=user, reported=review.author,
        reason=reason if reason in dict(UserReport.REASONS) else 'other',
        detail=detail, context=context)
    return True


def moderate(review, admin, hide, reason):
    review.hidden_at = timezone.now() if hide else None
    review.hidden_by = admin if hide else None
    review.hidden_reason = reason if hide else ''
    review.save(update_fields=['hidden_at', 'hidden_by', 'hidden_reason'])
    AdminAction.objects.create(
        admin=admin, action_type='hide_review' if hide else 'restore_review',
        target_model='Review', target_id=review.token, reason=reason,
        metadata={'kind': review.kind, 'author': review.author.username})


def in_reports(contexts):
    """{context: {token, stars, words, hidden}} for the admin queue, one query."""
    tokens = {c.split(':', 1)[1]: c for c in contexts if c.startswith('review:')}
    if not tokens:
        return {}
    return {tokens[r.token]: {'token': r.token, 'stars': r.stars, 'words': r.words,
                              'hidden': r.hidden_at is not None}
            for r in Review.objects.filter(token__in=list(tokens))}
