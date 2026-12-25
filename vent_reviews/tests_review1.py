"""The faults the first review of R1 found (25 December 2026)."""
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from vent_auth import records
from vent_auth.models import Notification, OrgMember, TeamMembers
from vent_tournament.models import TieFixture, BracketMatch

from . import factories as make
from .models import Review
from .tests import Base


class PurchaseListTests(Base):
    """1 and 2: `has_review`, and one ratings query for the whole list."""

    def rows(self, user):
        res = make.client_for(user).get('/marketplace/purchases/')
        self.assertEqual(res.status_code, 200, res.content[:400])
        return res.json()['data']

    def test_has_review_follows_the_review(self):
        item = make.listing(self.owner)
        make.purchase(item, self.holder)
        self.assertFalse(self.rows(self.holder)['bought'][0]['has_review'])
        self.assertEqual(self.post('listing', item.slug, self.holder).status_code, 201)
        self.assertTrue(self.rows(self.holder)['bought'][0]['has_review'])
        self.assertTrue(self.rows(self.owner)['sold'][0]['has_review'])

    def test_somebody_elses_review_is_not_mine(self):
        item = make.listing(self.owner)
        make.purchase(item, self.holder)
        make.purchase(item, self.stranger)
        self.post('listing', item.slug, self.holder)
        self.assertFalse(self.rows(self.stranger)['bought'][0]['has_review'])

    def test_review_queries_do_not_grow_with_the_list(self):
        def asked():
            with CaptureQueriesContext(connection) as seen:
                self.rows(self.holder)
            return len([q for q in seen.captured_queries if 'vent_reviews_review' in q['sql']])

        make.purchase(make.listing(self.owner), self.holder)
        one = asked()
        for _ in range(3):
            make.purchase(make.listing(self.owner), self.holder)
        self.assertEqual(asked(), one)


class LateJoinerTests(Base):
    """3: joining the team afterwards earns nothing."""

    def setUp(self):
        super().setUp()
        self.cup = make.tournament(self.owner, days=-10, status='completed')
        self.side = make.team(self.holder, self.stranger)
        make.enter(self.cup, team=self.side)

    def joined(self, days):
        TeamMembers.objects.filter(team=self.side, user=self.stranger).update(
            join_date=self.cup.start_date_and_time.date() + timezone.timedelta(days=days))

    def test_joined_after_the_start_day(self):
        self.joined(1)
        self.refused('tournament', self.cup.slug, self.stranger, 'NOT_ENTERED')

    def test_joined_on_the_start_day(self):
        self.joined(0)
        self.allowed('tournament', self.cup.slug, self.stranger, 'Played')

    def test_played_a_fixture_then_left(self):
        TeamMembers.objects.filter(team=self.side, user=self.stranger).delete()
        tie = BracketMatch.objects.create(tournament=self.cup, round_number=1, match_number=1,
                                          participant_1=self.cup.registrations.get())
        TieFixture.objects.create(tie=tie, slot=1, player_1=self.stranger)
        self.allowed('tournament', self.cup.slug, self.stranger, 'Played')


class OrganisationTests(Base):
    """4: the organisation behind a tournament may not review it."""

    def test_its_tournament_people_are_refused(self):
        for role in ('owner', 'admin', 'manager'):
            boss, other = make.person('boss'), make.person(role)
            house = make.org(boss, **({} if role == 'owner' else {role: other}))
            cup = make.tournament(self.holder, status='completed',
                                  tournament_organization=house)
            who = boss if role == 'owner' else other
            OrgMember.objects.filter(org=house, role='manager').update(
                scopes=[OrgMember.SCOPE_TOURNAMENTS])
            make.enter(cup, user=who)
            self.refused('tournament', cup.slug, who, 'REVIEW_OWN')

    def test_a_plain_member_who_played_may(self):
        member = make.person('member')
        house = make.org(make.person('boss'), member=member)
        cup = make.tournament(self.owner, status='completed', tournament_organization=house)
        make.enter(cup, user=member)
        self.allowed('tournament', cup.slug, member, 'Played')


class DeletedEventTests(Base):
    """6: a stall goes with its event."""

    def test_stall_and_product_of_a_deleted_event(self):
        ev = make.event(self.owner)
        shop = make.stall(ev, self.owner)
        item = make.product(shop)
        make.order(shop, self.holder, item)
        ev.deleted_at = timezone.now()
        ev.save(update_fields=['deleted_at'])
        for kind, ref in (('stall', shop.slug), ('product', item.pk)):
            self.assertEqual(make.client_for().get(self.url(kind, ref)).status_code, 404)
            self.assertEqual(self.post(kind, ref, self.holder).status_code, 404)


class NoticeTests(Base):
    """10: writing again does not tell the owner again while the first is unread."""

    def told(self):
        return Notification.objects.filter(user=self.owner, title='A new review').count()

    def test_delete_and_write_again(self):
        item = make.listing(self.owner)
        other = make.listing(self.owner)
        for thing in (item, other):
            make.purchase(thing, self.holder)
        make.purchase(item, self.stranger)
        mine = make.client_for(self.holder)

        def again():
            mine.delete(self.url('listing', item.slug))
            self.assertEqual(self.post('listing', item.slug, self.holder).status_code, 201)

        again()
        again()
        self.assertEqual(self.told(), 1)
        self.post('listing', item.slug, self.stranger)
        self.post('listing', other.slug, self.holder)
        self.assertEqual(self.told(), 3)
        Notification.objects.filter(user=self.owner).update(is_read=True)
        again()
        self.assertEqual(self.told(), 4)


class ViewOnlyTests(Base):
    """The records console reads reviews; only hide and restore change one."""

    def test_no_edit_and_no_delete(self):
        item = make.listing(self.owner)
        make.purchase(item, self.holder)
        self.post('listing', item.slug, self.holder)
        review = Review.objects.get()
        self.assertFalse(any(records.editable(Review, f) for f in Review._meta.concrete_fields))
        with self.assertRaises(records.RecordError) as caught:
            records.apply_edit(review, {'words': 'changed'}, None, 'why')
        self.assertEqual(caught.exception.code, 'RECORD_IS_VIEW_ONLY')
        self.assertEqual(records.delete_preview(review)['code'], 'RECORD_IS_VIEW_ONLY')
        # Removing the account still takes their reviews with it.
        self.assertNotEqual(records.delete_preview(self.holder)['code'], 'RECORD_IS_VIEW_ONLY')
