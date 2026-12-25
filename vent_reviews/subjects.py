"""The ONE list of what can be reviewed.

Each entry answers, for its kind: how a public address finds the thing, what it
is called and where its page is, who is told when a review arrives, who counts
as its own people (and so may never review it), who may review it, and which
things of this kind a person owns (for `service.score_of_owner`).

`entitled` returns None when the person used the thing, else the reason as
(code, sentence, data). Everything else about "may" is shared and lives in
`may` below.
"""
from django.db.models import F, Max, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from vent_auth.slugs import find_by_ref

#: What a review says about its author, stored code to words.
VERIFIED = {
    'ticket': 'Ticket holder',
    'played': 'Played',
    'bought': 'Bought here',
    'read': 'Read it',
    'member': 'Premium member',
    'subscriber': 'Member',
}

#: An order the stall has handed over.
HANDED_OVER = ('collected', 'delivered')

#: How many things `/reviews/waiting/` answers, and so the most any kind offers.
WAITING = 20


def _newest(rows, done, when):
    rows = (rows.exclude(pk__in=done).annotate(when=when)
            .order_by(F('when').desc(nulls_last=True), '-pk')[:WAITING])
    return [(row, row.when) for row in rows]


def _no(code, message, **data):
    return (code, message, data)


def _digits(ref):
    ref = str(ref)
    return int(ref) if ref.isdecimal() and len(ref) < 10 else None


class Subject:
    kind = ''
    #: The notification category its owner is told under.
    category = 'system'
    verified = ''
    #: Who can leave a review and when: the sentence under an empty list.
    rule = ''

    def is_open(self):
        return True

    def find(self, ref, viewer):
        raise NotImplementedError

    def object_id(self, thing):
        return thing.pk

    def title(self, thing):
        return str(thing)

    def url(self, thing):
        return ''

    def owner(self, thing):
        """Who is told about a new review, or None."""
        return None

    def is_own(self, user, thing):
        return False

    def entitled(self, user, thing):
        raise NotImplementedError

    def basis(self, user, thing):
        """The `verified` code a new review by this person carries."""
        return self.verified

    def owned_ids(self, user):
        """The ids of this kind that are this person's, as a subquery."""
        return None

    def candidates(self, user, done):
        """[(thing, when)] this person may be waiting to review, newest first,
        in one query, without the ids in `done`. A wide net that leaves out
        what `find` would not show: `may` gives the final yes."""
        return []

    def ref(self, thing):
        """The last part of /reviews/<kind>/<ref>/."""
        return thing.slug or str(thing.pk)

    def image(self, thing):
        """(uploaded file or None, outside address or None)."""
        return None, None


class EventSubject(Subject):
    kind = 'event'
    category = 'event'
    verified = 'ticket'
    rule = 'Anybody with a ticket can review this once the event has started.'

    def find(self, ref, viewer):
        from vent_event.models import Event
        return find_by_ref(ref, entity_type='event', id_field='event_id', model=Event)

    def title(self, event):
        return event.name

    def url(self, event):
        return '/events/%s' % (event.slug or event.pk)

    def owner(self, event):
        return event.creator

    def is_own(self, user, event):
        from vent_event.models import EventManager
        from vent_event.permissions import runs_event_itself
        return (runs_event_itself(user, event)
                or EventManager.objects.filter(event=event, user=user).exists())

    def entitled(self, user, event):
        from vent_event.models import Ticket
        if not event.is_active:
            return _no('REVIEW_CANCELLED', 'This event was cancelled, so it takes no new reviews.')
        starts = event.starts_at()
        if starts is None or starts > timezone.now():
            return _no('NOT_YET', self.rule,
                       starts_at=starts.isoformat() if starts else None)
        was_there = Ticket.objects.filter(event=event, user=user).filter(
            Q(status__in=('valid', 'checked_in')) | Q(checked_in_at__isnull=False))
        if not was_there.exists():
            return _no('NOT_ATTENDED', self.rule)
        return None

    def owned_ids(self, user):
        from vent_event.models import Event
        return Event.objects.filter(creator=user).values('pk')

    def candidates(self, user, done):
        from vent_event.models import Event, EventManager, Ticket
        tickets = Ticket.objects.filter(user=user).filter(
            Q(status__in=('valid', 'checked_in')) | Q(checked_in_at__isnull=False))
        rows = (Event.objects.filter(pk__in=tickets.values('event_id'), is_active=True)
                .filter(Q(start_date__lte=timezone.now()) | Q(start_date__isnull=True))
                .exclude(creator=user)
                .exclude(pk__in=EventManager.objects.filter(user=user).values('event_id')))
        return _newest(rows, done, Coalesce('start_date', 'created_at'))

    def image(self, event):
        return event.banner or event.logo, event.banner_url


def _in_a_lineup(user, cup):
    """Named as having played for a side that is still confirmed, whatever
    club they belong to today."""
    from vent_tournament.models import BRPlayerLine, MatchPlayerStat, TieFixture
    return (
        TieFixture.objects.filter(
            Q(player_1=user, tie__participant_1__status='confirmed')
            | Q(player_2=user, tie__participant_2__status='confirmed'),
            tie__tournament=cup).exists()
        or BRPlayerLine.objects.filter(
            user=user, result__registration__tournament=cup,
            result__registration__status='confirmed').exists()
        or MatchPlayerStat.objects.filter(
            player=user, registration__tournament=cup,
            registration__status='confirmed').exists())


class TournamentSubject(Subject):
    kind = 'tournament'
    category = 'tournament'
    verified = 'played'
    rule = 'Anybody who entered can review this once the tournament has started.'

    def find(self, ref, viewer):
        from vent_tournament.models import Tournament
        row = find_by_ref(ref, entity_type='tournament', id_field='tournament_id',
                          model=Tournament)
        if row is not None and row.is_draft and not (
                viewer is not None and self.is_own(viewer, row)):
            return None
        return row

    def title(self, cup):
        return cup.tournament_title

    def url(self, cup):
        return '/tournaments/%s' % (cup.slug or cup.pk)

    def owner(self, cup):
        return cup.tournament_creator

    def is_own(self, user, cup):
        from vent_tournament.access import runs_through_org
        # The organiser, the helpers and the organisation's tournament people;
        # a platform admin who entered may review.
        return (cup.tournament_creator_id == user.user_id
                or runs_through_org(user, cup)
                or cup.staff.filter(user=user).exists())

    def entitled(self, user, cup):
        from vent_auth.models import TeamMembers
        if cup.status == 'cancelled':
            return _no('REVIEW_CANCELLED', 'This tournament was cancelled, so it takes no new reviews.')
        starts = cup.start_date_and_time
        if cup.status not in ('live', 'completed') and (starts is None or starts > timezone.now()):
            return _no('NOT_YET', self.rule,
                       starts_at=starts.isoformat() if starts else None)
        # A club's members of today count only if they had joined by the start.
        member_of = TeamMembers.objects.filter(user=user)
        if starts is not None:
            member_of = member_of.filter(join_date__lte=starts.date())
        entered = cup.registrations.filter(status='confirmed').filter(
            Q(user=user)
            | Q(team__in=member_of.values('team_id'))
            | Q(team__team_owner=user)
            | Q(squad__members__user=user))
        if not entered.exists() and not _in_a_lineup(user, cup):
            return _no('NOT_ENTERED', self.rule)
        return None

    def owned_ids(self, user):
        from vent_tournament.models import Tournament
        return Tournament.objects.filter(tournament_creator=user).values('pk')

    def candidates(self, user, done):
        from vent_auth.models import TeamMembers
        from vent_tournament.models import (BRPlayerLine, MatchPlayerStat, TieFixture,
                                            Tournament, TournamentRegistration,
                                            TournamentStaff)
        entries = TournamentRegistration.objects.filter(status='confirmed').filter(
            Q(user=user)
            | Q(team__in=TeamMembers.objects.filter(user=user).values('team_id'))
            | Q(team__team_owner=user)
            | Q(squad__members__user=user))
        rows = (Tournament.objects.filter(
                    Q(pk__in=entries.values('tournament_id'))
                    | Q(pk__in=TieFixture.objects.filter(Q(player_1=user) | Q(player_2=user))
                        .values('tie__tournament_id'))
                    | Q(pk__in=BRPlayerLine.objects.filter(user=user)
                        .values('result__registration__tournament_id'))
                    | Q(pk__in=MatchPlayerStat.objects
                        .filter(player=user, registration__isnull=False)
                        .values('registration__tournament_id')))
                .filter(Q(status__in=('live', 'completed'))
                        | Q(start_date_and_time__lte=timezone.now()))
                .filter(is_draft=False).exclude(status='cancelled')
                .exclude(tournament_creator=user)
                .exclude(pk__in=TournamentStaff.objects.filter(user=user)
                         .values('tournament_id')))
        return _newest(rows, done, Coalesce('start_date_and_time', 'completed_at'))

    def image(self, cup):
        return cup.tournament_banner or cup.tournament_logo, None


class StallSubject(Subject):
    kind = 'stall'
    category = 'event'
    verified = 'bought'
    rule = 'Anybody can review this stall once an order there has been handed to them.'

    def find(self, ref, viewer):
        from vent_event.models import Vendor
        row = find_by_ref(ref, entity_type='vendor', id_field='id', model=Vendor)
        # A relation and a plain lookup both reach a deleted event: ask it.
        if row is None or row.status == 'pending' or row.event.deleted_at:
            return None
        return row

    def title(self, stall):
        return stall.name

    def url(self, stall):
        event = stall.event
        return '/events/%s/vendors/%s' % (event.slug or event.pk, stall.slug or stall.pk)

    def owner(self, stall):
        return stall.owner

    def is_own(self, user, stall):
        from vent_event.models import EventManager, VendorStaff
        from vent_event.permissions import runs_event_itself
        if stall.owner_id == user.user_id:
            return True
        if VendorStaff.objects.filter(vendor=stall, user=user).exists():
            return True
        # The event's own shop belongs to the people running the event.
        return stall.kind == stall.KIND_ORGANISER and (
            runs_event_itself(user, stall.event)
            or EventManager.objects.filter(event=stall.event, user=user).exists())

    def entitled(self, user, stall):
        if not stall.orders.filter(buyer=user, status__in=HANDED_OVER).exists():
            return _no('NOT_BOUGHT', self.rule)
        return None

    def owned_ids(self, user):
        from vent_event.models import Vendor
        return Vendor.objects.filter(owner=user).values('pk')

    def candidates(self, user, done):
        from vent_event.models import Vendor, VendorOrder, VendorStaff
        orders = VendorOrder.objects.filter(buyer=user, status__in=HANDED_OVER)
        rows = (Vendor.objects.select_related('event')
                .filter(pk__in=orders.values('vendor_id'), event__deleted_at__isnull=True)
                .exclude(status='pending').exclude(owner=user)
                .exclude(pk__in=VendorStaff.objects.filter(user=user).values('vendor_id')))
        return _newest(rows, done, Max('orders__created_at', filter=Q(
            orders__buyer=user, orders__status__in=HANDED_OVER)))

    def image(self, stall):
        return stall.banner or stall.logo, None


class ProductSubject(Subject):
    """A product has no slug, so its address here is its id."""
    kind = 'product'
    category = 'event'
    verified = 'bought'
    rule = 'Anybody can review this once they have bought it and it has been handed to them.'

    def find(self, ref, viewer):
        from vent_event.models import VendorProduct
        pk = _digits(ref)
        if pk is None:
            return None
        row = VendorProduct.objects.select_related('vendor__event').filter(pk=pk).first()
        if row is None or row.vendor.status == 'pending' or row.vendor.event.deleted_at:
            return None
        return row

    def title(self, item):
        return item.name

    def url(self, item):
        return SUBJECTS['stall'].url(item.vendor)

    def owner(self, item):
        return item.vendor.owner

    def is_own(self, user, item):
        return SUBJECTS['stall'].is_own(user, item.vendor)

    def entitled(self, user, item):
        if not item.order_items.filter(order__buyer=user,
                                       order__status__in=HANDED_OVER).exists():
            return _no('NOT_BOUGHT', self.rule)
        return None

    def owned_ids(self, user):
        from vent_event.models import VendorProduct
        return VendorProduct.objects.filter(vendor__owner=user).values('pk')

    def candidates(self, user, done):
        from vent_event.models import VendorOrderItem, VendorProduct, VendorStaff
        bought = VendorOrderItem.objects.filter(
            order__buyer=user, order__status__in=HANDED_OVER)
        rows = (VendorProduct.objects.select_related('vendor__event')
                .filter(pk__in=bought.values('product_id'),
                        vendor__event__deleted_at__isnull=True)
                .exclude(vendor__status='pending').exclude(vendor__owner=user)
                .exclude(vendor__in=VendorStaff.objects.filter(user=user)
                         .values('vendor_id')))
        return _newest(rows, done, Max('order_items__order__created_at', filter=Q(
            order_items__order__buyer=user,
            order_items__order__status__in=HANDED_OVER)))

    def ref(self, item):
        return str(item.pk)

    def image(self, item):
        return item.image or None, None


class ListingSubject(Subject):
    kind = 'listing'
    category = 'marketplace'
    verified = 'bought'
    rule = 'The buyer can review this once it is delivered and settled.'

    def is_open(self):
        from vent_marketplace.switch import marketplace_is_on
        return marketplace_is_on()

    def find(self, ref, viewer):
        from vent_marketplace.models import Listing
        row = find_by_ref(ref, entity_type='listing', id_field='listing_id', model=Listing)
        if row is not None and row.status == 'draft' and (
                viewer is None or viewer.user_id != row.seller_id):
            return None
        return row

    def title(self, item):
        return item.title

    def url(self, item):
        return '/marketplace/listing/%s' % (item.slug or item.pk)

    def owner(self, item):
        return item.seller

    def is_own(self, user, item):
        return item.seller_id == user.user_id

    def entitled(self, user, item):
        from vent_marketplace.models import Purchase
        if not Purchase.objects.filter(listing=item, buyer=user, status='released').exists():
            return _no('NOT_BOUGHT', self.rule)
        return None

    def owned_ids(self, user):
        from vent_marketplace.models import Listing
        return Listing.objects.filter(seller=user).values('pk')

    def candidates(self, user, done):
        from vent_marketplace.models import Listing, Purchase
        bought = Purchase.objects.filter(buyer=user, status='released')
        rows = (Listing.objects.prefetch_related('media')
                .filter(pk__in=bought.values('listing_id'))
                .exclude(status='draft').exclude(seller=user))
        return _newest(rows, done, Max(
            Coalesce('purchases__settled_at', 'purchases__created_at'),
            filter=Q(purchases__buyer=user, purchases__status='released')))

    def image(self, item):
        cover = next((m for m in item.media.all() if not m.portfolio), None)
        return cover.file if cover else None, None


class SeriesSubject(Subject):
    """Any signed-in reader, which is the rule the anime rating already had and
    the contract keeps. "Read it" is said only of somebody who opened it."""
    kind = 'series'
    category = 'anime_chapter'
    rule = 'Anybody signed in can rate this.'

    def is_open(self):
        from vent_anime.switch import anime_is_on
        return anime_is_on()

    def find(self, ref, viewer):
        from vent_anime.models import Series
        row = find_by_ref(ref, entity_type='anime_series', id_field='series_id', model=Series)
        if row is not None and row.visibility == 'private' and (
                viewer is None or viewer.user_id != row.author_id):
            return None
        return row

    def title(self, comic):
        return comic.title

    def url(self, comic):
        return '/anime/manga/%s' % (comic.slug or comic.pk)

    def owner(self, comic):
        return comic.author

    def is_own(self, user, comic):
        return comic.author_id == user.user_id

    def entitled(self, user, comic):
        return None

    def basis(self, user, comic):
        from vent_anime.models import ChapterPurchase, ReadingProgress
        opened = (
            ReadingProgress.objects.filter(user=user, series=comic).exists()
            or ChapterPurchase.objects.filter(user=user, chapter__series=comic).exists())
        return 'read' if opened else ''

    def owned_ids(self, user):
        from vent_anime.models import Series
        return Series.objects.filter(author=user).values('pk')


class Premium:
    """Premium is one thing: its address is `premium` and its id is 1."""
    pk = 1


class PlanSubject(Subject):
    kind = 'plan'
    verified = 'member'
    rule = 'Anybody who has paid for Premium can review it.'

    def find(self, ref, viewer):
        return Premium() if ref == 'premium' else None

    def title(self, plan):
        return 'Premium'

    def url(self, plan):
        return '/premium'

    def entitled(self, user, plan):
        from vent_auth.models import PremiumPurchase
        if not PremiumPurchase.objects.filter(buyer=user, coins__gt=0).exists():
            return _no('NOT_PAID', self.rule)
        return None

    def candidates(self, user, done):
        from vent_auth.models import PremiumPurchase
        paid = PremiumPurchase.objects.filter(buyer=user, coins__gt=0).aggregate(
            when=Max('created_at'))['when']
        if paid is None or done.filter(object_id=Premium.pk).exists():
            return []
        return [(Premium(), paid)]

    def ref(self, plan):
        return 'premium'


class MembershipSubject(Subject):
    """A plan somebody sells at /plans/<slug> (the billing app)."""
    kind = 'membership'
    verified = 'subscriber'
    rule = 'Members can review this once a payment for it has gone through.'

    def is_open(self):
        from vent_billing.switch import billing_is_on
        return billing_is_on()

    def find(self, ref, viewer):
        from vent_billing.models import Plan
        row = find_by_ref(ref, entity_type='plan', id_field='plan_id', model=Plan)
        # A draft cannot be opened publicly; a retired plan still can.
        return None if row is not None and row.status == Plan.STATUS_DRAFT else row

    def title(self, plan):
        return plan.name

    def url(self, plan):
        return '/plans/%s' % (plan.slug or plan.pk)

    def owner(self, plan):
        return plan.owner

    def is_own(self, user, plan):
        from vent_auth.models import OrgMember
        from vent_billing.permissions import may_manage_plan
        if may_manage_plan(user, plan):
            return True
        # A manager of another area is still one of the organisation's people.
        return bool(plan.org_id) and OrgMember.objects.filter(
            org_id=plan.org_id, user=user,
            role__in=(OrgMember.ROLE_OWNER, OrgMember.ROLE_ADMIN,
                      OrgMember.ROLE_MANAGER)).exists()

    def entitled(self, user, plan):
        from vent_billing.models import Invoice
        paid = Invoice.objects.filter(
            plan=plan, subscription__subscriber=user,
            state=Invoice.STATE_PAID, amount_vc__gt=0)
        if not paid.exists():
            return _no('NOT_PAID', self.rule)
        return None

    def owned_ids(self, user):
        from vent_billing.models import Plan
        return Plan.objects.filter(owner=user).values('pk')

    def candidates(self, user, done):
        from vent_billing.models import Invoice, Plan
        paid = Invoice.objects.filter(subscription__subscriber=user,
                                      state=Invoice.STATE_PAID, amount_vc__gt=0)
        rows = (Plan.objects.filter(pk__in=paid.values('plan_id'))
                .exclude(status=Plan.STATUS_DRAFT).exclude(owner=user))
        return _newest(rows, done, Max(
            Coalesce('invoices__paid_at', 'invoices__created_at'),
            filter=Q(invoices__subscription__subscriber=user,
                     invoices__state=Invoice.STATE_PAID, invoices__amount_vc__gt=0)))


SUBJECTS = {s.kind: s for s in (
    EventSubject(), TournamentSubject(), StallSubject(), ProductSubject(),
    ListingSubject(), SeriesSubject(), PlanSubject(), MembershipSubject())}


def get(kind):
    """The subject for `kind`, or None when there is none or its module is shut."""
    subject = SUBJECTS.get(kind)
    return subject if subject is not None and subject.is_open() else None


def may(subject, user, thing):
    """(True, None) or (False, (code, sentence, data))."""
    if user is None:
        return False, _no('SIGN_IN', 'Sign in to leave a review. %s' % subject.rule)
    if subject.is_own(user, thing):
        return False, _no('REVIEW_OWN', 'You cannot review something you run.')
    reason = subject.entitled(user, thing)
    return reason is None, reason
