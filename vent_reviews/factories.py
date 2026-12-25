"""Records the review tests are built from. Test support only."""
import uuid

from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import (Games, OrgMember, PremiumPurchase, TeamMembers, Teams,
                              UserWallet, Users)
from vent_anime.models import Chapter, ReadingProgress, Series
from vent_billing.factories import a_plan, an_org
from vent_billing.models import Invoice, Subscription
from vent_event.models import (Event, EventManager, Ticket, TicketTier, Vendor,
                               VendorOrder, VendorOrderItem, VendorProduct,
                               VendorStaff)
from vent_marketplace.models import Listing, Purchase
from vent_tournament.models import (SquadMember, Tournament, TournamentRegistration,
                                    TournamentSquad, TournamentStaff)


def person(name, **extra):
    tail = uuid.uuid4().hex[:6]
    user = Users.objects.create(
        username='%s_%s' % (name, tail), email='%s_%s@vent.test' % (name, tail),
        login_session_token=('rv%s' % uuid.uuid4().hex)[:16],
        login_session_created_at=timezone.now(), is_active=True, **extra)
    UserWallet.objects.create(user_wallet_id=uuid.uuid4().hex[:10], user=user)
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.credentials(HTTP_AUTHORIZATION='Bearer %s' % user.login_session_token)
    return client


def game():
    return Games.objects.get_or_create(game_title='EA FC 26')[0]


def event(creator, *, days=-1, **extra):
    """An event that started a day ago; `days` moves its start."""
    start = timezone.now() + timezone.timedelta(days=days)
    return Event.objects.create(
        name='Fest %s' % uuid.uuid4().hex[:6], game=game(), creator=creator,
        event_type='physical', desc='x', entry_fee=0, reg_start_date=start,
        reg_end_date=start, start_date=start,
        end_date=start + timezone.timedelta(hours=6), **extra)


def ticket(ev, user, status='valid', **extra):
    tier = ev.ticket_tiers.first() or TicketTier.objects.create(
        event=ev, name='General', quantity=500)
    return Ticket.objects.create(event=ev, tier=tier, user=user, status=status,
                                 code=uuid.uuid4().hex[:12], **extra)


def manager(ev, user, role='door'):
    return EventManager.objects.create(event=ev, user=user, role=role)


def tournament(creator, *, days=-1, **extra):
    start = timezone.now() + timezone.timedelta(days=days)
    extra.setdefault('status', 'published')
    extra.setdefault('is_draft', False)
    return Tournament.objects.create(
        tournament_title='Cup %s' % uuid.uuid4().hex[:6], tournament_game=game(),
        tournament_creator=creator, start_date_and_time=start, **extra)


def enter(cup, *, user=None, team=None, squad=None, status='confirmed'):
    return TournamentRegistration.objects.create(
        tournament=cup, user=user, team=team, squad=squad, status=status)


def team(owner, *members):
    row = Teams.objects.create(team_name='T%s' % uuid.uuid4().hex[:8],
                               team_owner=owner, team_creator=owner, game=game())
    for member in members:
        # Members of a month ago, so they were there when a test cup started.
        TeamMembers.objects.create(
            team=row, user=member, role='member',
            join_date=timezone.localdate() - timezone.timedelta(days=30))
    return row


def squad(cup, *members):
    row = TournamentSquad.objects.create(tournament=cup, name='S%s' % uuid.uuid4().hex[:6])
    for member in members:
        SquadMember.objects.create(squad=row, user=member)
    return row


def helper(cup, user):
    return TournamentStaff.objects.create(tournament=cup, user=user,
                                          permissions=['report'])


def stall(ev, owner, **extra):
    extra.setdefault('status', 'approved')
    return Vendor.objects.create(event=ev, owner=owner,
                                 name='Stall %s' % uuid.uuid4().hex[:6], **extra)


def stall_staff(shop, user):
    return VendorStaff.objects.create(vendor=shop, user=user)


def product(shop):
    return VendorProduct.objects.create(vendor=shop, name='Jersey', price=100, stock=5)


def order(shop, buyer, item=None, status='collected'):
    row = VendorOrder.objects.create(vendor=shop, buyer=buyer, status=status,
                                     code=uuid.uuid4().hex[:12])
    if item is not None:
        VendorOrderItem.objects.create(order=row, product=item, quantity=1)
    return row


def listing(seller, **extra):
    extra.setdefault('status', 'active')
    return Listing.objects.create(
        seller=seller, kind='sale', category='merchandise',
        title='Item %s' % uuid.uuid4().hex[:6], price=10, quantity=9, **extra)


def purchase(item, buyer, status='released'):
    return Purchase.objects.create(listing=item, buyer=buyer, seller=item.seller,
                                   amount=10, status=status)


def series(author, **extra):
    extra.setdefault('visibility', 'public')
    return Series.objects.create(author=author, title='Comic %s' % uuid.uuid4().hex[:6],
                                 **extra)


def opened(comic, user):
    chapter = comic.chapters.first() or Chapter.objects.create(series=comic, number=1)
    return ReadingProgress.objects.create(user=user, series=comic, chapter=chapter)


def premium_paid(user, coins=100):
    now = timezone.now()
    return PremiumPurchase.objects.create(buyer=user, user=user, coins=coins,
                                          period_start=now, period_end=now)


def plan(owner, *, org=None, **extra):
    return a_plan(owner, org=org, name='Circle %s' % uuid.uuid4().hex[:6], **extra)


def org(owner, **roles):
    """An organisation with `role=user` members."""
    row = an_org(owner, name='Org %s' % uuid.uuid4().hex[:6])
    for role, user in roles.items():
        OrgMember.objects.create(org=row, user=user, role=role)
    return row


def invoiced(what, user, state='paid', coins=None):
    now = timezone.now()
    sub = Subscription.objects.create(
        plan=what, subscriber=user, token=uuid.uuid4().hex[:24],
        period_start=now, period_end=now)
    Invoice.objects.create(
        subscription=sub, plan=what, token=uuid.uuid4().hex[:24], state=state,
        amount_vc=what.price_vc if coins is None else coins,
        period_start=now, period_end=now)
    return sub
