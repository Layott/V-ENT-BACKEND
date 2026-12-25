"""Reviews (inbox 721, R90): every row of the subject table both ways, the six
roles, and that a hidden review counts nowhere."""
from django.test import TestCase, override_settings

from vent_auth.models import AdminAction, Notification, UserReport

from . import factories as make
from . import service
from .models import Review


@override_settings(MARKETPLACE_ENABLED=True, ANIME_ENABLED=True)
class Base(TestCase):

    def setUp(self):
        self.owner = make.person('owner')
        self.holder = make.person('holder')
        self.stranger = make.person('stranger')

    def url(self, kind, ref):
        return '/reviews/%s/%s/' % (kind, ref)

    def get(self, kind, ref, user=None):
        res = make.client_for(user).get(self.url(kind, ref))
        self.assertEqual(res.status_code, 200, res.content[:400])
        return res.json()['data']

    def post(self, kind, ref, user, body=None):
        return make.client_for(user).post(
            self.url(kind, ref), {'stars': 4} if body is None else body, format='json')

    def allowed(self, kind, ref, user, label):
        res = self.post(kind, ref, user)
        self.assertEqual(res.status_code, 201, res.content[:400])
        self.assertEqual(res.json()['data']['review']['verified'], label)

    def refused(self, kind, ref, user, code, status=403):
        res = self.post(kind, ref, user)
        self.assertEqual((res.status_code, res.json().get('code')), (status, code),
                         res.content[:400])
        if user is not None:
            self.assertEqual(self.get(kind, ref, user)['may']['code'], code)


class EventTests(Base):

    def setUp(self):
        super().setUp()
        self.event = make.event(self.owner)
        make.ticket(self.event, self.holder)
        self.ref = self.event.slug

    def test_a_ticket_holder_may_and_the_owner_is_told(self):
        self.allowed('event', self.ref, self.holder, 'Ticket holder')
        self.assertEqual(Notification.objects.filter(user=self.owner, category='event').count(), 1)

    def test_somebody_checked_in_may(self):
        other = make.person('walkin')
        make.ticket(self.event, other, status='checked_in')
        self.allowed('event', self.ref, other, 'Ticket holder')

    def test_a_stranger_and_a_refunded_or_cancelled_ticket_may_not(self):
        self.refused('event', self.ref, self.stranger, 'NOT_ATTENDED')
        for status in ('refunded', 'cancelled'):
            user = make.person(status)
            make.ticket(self.event, user, status=status)
            self.refused('event', self.ref, user, 'NOT_ATTENDED')

    def test_signed_out_reads_and_never_writes(self):
        data = self.get('event', self.ref)
        self.assertEqual((data['may']['ok'], data['may']['code'], data['mine']), (False, 'SIGN_IN', None))
        self.assertEqual(self.post('event', self.ref, None).status_code, 401)
        self.assertEqual(make.client_for(None).delete(self.url('event', self.ref)).status_code, 401)
        self.assertEqual(Review.objects.count(), 0)

    def test_the_owner_and_the_door_staff_may_not(self):
        door = make.person('door')
        make.manager(self.event, door, 'door')
        make.ticket(self.event, door)
        make.ticket(self.event, self.owner)
        self.refused('event', self.ref, self.owner, 'REVIEW_OWN')
        self.refused('event', self.ref, door, 'REVIEW_OWN')

    def test_before_it_starts_the_date_is_in_the_data(self):
        later = make.event(self.owner, days=5)
        make.ticket(later, self.holder)
        self.refused('event', later.slug, self.holder, 'NOT_YET')
        may = self.get('event', later.slug, self.holder)['may']
        self.assertTrue(may['data']['starts_at'])
        self.assertNotIn(str(later.start_date.year), may['message'])

    def test_a_cancelled_event_takes_no_new_review(self):
        self.allowed('event', self.ref, self.holder, 'Ticket holder')
        self.event.is_active = False
        self.event.save()
        other = make.person('late')
        make.ticket(self.event, other)
        self.refused('event', self.event.slug, other, 'REVIEW_CANCELLED')
        self.assertEqual(self.get('event', self.event.slug)['summary']['count'], 1)

    def test_a_renamed_event_still_answers_at_its_old_address(self):
        self.event.name = 'A new name %s' % self.event.pk
        self.event.save()
        self.assertEqual(self.get('event', self.ref)['summary']['count'], 0)

    def test_the_author_is_the_session_whatever_the_body_says(self):
        res = self.post('event', self.ref, self.holder,
                        {'stars': 5, 'author': self.stranger.user_id, 'user_id': self.stranger.user_id})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(Review.objects.get().author, self.holder)

    def test_one_review_each_changed_then_taken_away(self):
        self.post('event', self.ref, self.holder, {'stars': 2, 'words': 'Loud.'})
        res = self.post('event', self.ref, self.holder, {'stars': 5, 'words': 'Better.'})
        self.assertEqual(res.status_code, 200)
        row = Review.objects.get()
        self.assertEqual((row.stars, row.words), (5, 'Better.'))
        self.assertIsNotNone(row.edited_at)
        self.assertTrue(row.token.startswith('rv_'))
        mine = self.get('event', self.ref, self.holder)
        self.assertEqual(mine['mine']['token'], row.token)
        self.assertEqual(mine['reviews'], [])
        others = self.get('event', self.ref, self.stranger)
        self.assertEqual(others['reviews'][0]['author']['username'], self.holder.username)
        self.assertEqual(others['summary'], {'average': 5.0, 'count': 1,
                                             'stars': {'1': 0, '2': 0, '3': 0, '4': 0, '5': 1}})
        res = make.client_for(self.stranger).delete(self.url('event', self.ref))
        self.assertEqual(res.status_code, 404)
        res = make.client_for(self.holder).delete(self.url('event', self.ref))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Review.objects.count(), 0)

    def test_bad_input_is_refused_with_a_code(self):
        for body in ({}, {'stars': 0}, {'stars': 6}, {'stars': 'five'},
                     {'stars': 4, 'words': 'x' * 1001}):
            res = self.post('event', self.ref, self.holder, body)
            self.assertEqual((res.status_code, res.json()['code']), (400, 'INVALID_INPUT'), body)
        self.assertEqual(Review.objects.count(), 0)

    def test_ownership_is_asked_before_validation(self):
        res = self.post('event', self.ref, self.stranger, {'stars': 99})
        self.assertEqual(res.status_code, 403)

    def test_an_unknown_kind_or_thing_is_404(self):
        for kind, ref in (('nothing', 'x'), ('event', 'no-such-event'), ('product', 'abc')):
            res = make.client_for(self.holder).get(self.url(kind, ref))
            self.assertEqual((res.status_code, res.json()['code']), (404, 'NOT_FOUND'), kind)

    @override_settings(BOT_CHECK_ENABLED=True)
    def test_a_write_answers_the_bot_check(self):
        res = self.post('event', self.ref, self.holder)
        self.assertEqual(res.json()['code'], 'BOT_CHECK_FAILED')

    @override_settings(AUTH_THROTTLE_ENABLED=True)
    def test_writes_are_limited_and_reads_are_not(self):
        codes = [self.post('event', self.ref, self.holder).status_code for _ in range(12)]
        self.assertIn(429, codes)
        self.get('event', self.ref, self.holder)

    def test_the_list_pages(self):
        for n in range(13):
            user = make.person('p%s' % n)
            make.ticket(self.event, user)
            self.post('event', self.ref, user, {'stars': 1 + n % 5})
        first = self.get('event', self.ref)
        self.assertEqual(len(first['reviews']), 10)
        res = make.client_for(None).get(self.url('event', self.ref), {'after': first['next']})
        second = res.json()['data']
        self.assertEqual((len(second['reviews']), second['next']), (3, None))
        seen = {r['token'] for r in first['reviews'] + second['reviews']}
        self.assertEqual(len(seen), 13)


class TournamentTests(Base):

    def setUp(self):
        super().setUp()
        self.cup = make.tournament(self.owner)

    def test_a_lone_entrant_may(self):
        make.enter(self.cup, user=self.holder)
        self.allowed('tournament', self.cup.slug, self.holder, 'Played')
        self.assertEqual(Notification.objects.filter(user=self.owner, category='tournament').count(), 1)

    def test_every_member_of_a_team_and_a_squad_counts_once_each(self):
        a, b, c, d = [make.person(n) for n in 'abcd']
        make.enter(self.cup, team=make.team(a, b))
        make.enter(self.cup, squad=make.squad(self.cup, c, d))
        for user in (a, b, c, d):
            self.allowed('tournament', self.cup.slug, user, 'Played')
        self.assertEqual(self.get('tournament', self.cup.slug)['summary']['count'], 4)

    def test_not_entered_withdrawn_disqualified_pending_may_not(self):
        self.refused('tournament', self.cup.slug, self.stranger, 'NOT_ENTERED')
        for status in ('withdrawn', 'disqualified', 'pending', 'declined'):
            user = make.person(status)
            make.enter(self.cup, user=user, status=status)
            self.refused('tournament', self.cup.slug, user, 'NOT_ENTERED')

    def test_the_organiser_and_a_helper_may_not(self):
        hand = make.person('hand')
        make.helper(self.cup, hand)
        make.enter(self.cup, user=hand)
        self.refused('tournament', self.cup.slug, self.owner, 'REVIEW_OWN')
        self.refused('tournament', self.cup.slug, hand, 'REVIEW_OWN')

    def test_not_started_cancelled_and_draft(self):
        later = make.tournament(self.owner, days=3)
        make.enter(later, user=self.holder)
        self.refused('tournament', later.slug, self.holder, 'NOT_YET')
        gone = make.tournament(self.owner, status='cancelled')
        make.enter(gone, user=self.holder)
        self.refused('tournament', gone.slug, self.holder, 'REVIEW_CANCELLED')
        draft = make.tournament(self.owner, is_draft=True, status='draft')
        res = make.client_for(self.holder).get(self.url('tournament', draft.slug))
        self.assertEqual(res.status_code, 404)


class StallAndProductTests(Base):

    def setUp(self):
        super().setUp()
        self.event = make.event(self.owner)
        self.trader = make.person('trader')
        self.stall = make.stall(self.event, self.trader)
        self.item = make.product(self.stall)

    def test_a_handed_over_order_may_review_stall_and_product(self):
        for status in ('collected', 'delivered'):
            user = make.person(status)
            make.order(self.stall, user, self.item, status=status)
            self.allowed('stall', self.stall.slug, user, 'Bought here')
            self.allowed('product', self.item.id, user, 'Bought here')
        self.assertEqual(Notification.objects.filter(user=self.trader).count(), 4)

    def test_an_order_not_handed_over_may_not(self):
        for status in ('paid', 'ready', 'sent', 'cancelled'):
            user = make.person(status)
            make.order(self.stall, user, self.item, status=status)
            self.refused('stall', self.stall.slug, user, 'NOT_BOUGHT')
            self.refused('product', self.item.id, user, 'NOT_BOUGHT')

    def test_another_product_on_the_same_stall_is_not_bought(self):
        other = make.product(self.stall)
        make.order(self.stall, self.holder, self.item)
        self.refused('product', other.id, self.holder, 'NOT_BOUGHT')

    def test_the_owner_and_stall_staff_may_not(self):
        hand = make.person('hand')
        make.stall_staff(self.stall, hand)
        for user in (self.trader, hand):
            make.order(self.stall, user, self.item)
            self.refused('stall', self.stall.slug, user, 'REVIEW_OWN')
            self.refused('product', self.item.id, user, 'REVIEW_OWN')

    def test_the_event_shop_is_the_organisers(self):
        shop = make.stall(self.event, self.owner, kind='organiser')
        door = make.person('mgr')
        make.manager(self.event, door, 'manager')
        make.order(shop, door)
        self.refused('stall', shop.slug, door, 'REVIEW_OWN')

    def test_a_stall_waiting_for_approval_is_not_there(self):
        waiting = make.stall(self.event, self.trader, status='pending')
        res = make.client_for(None).get(self.url('stall', waiting.slug))
        self.assertEqual(res.status_code, 404)


class ListingSeriesPlanTests(Base):

    def test_the_buyer_of_a_listing_once_released(self):
        item = make.listing(self.owner)
        make.purchase(item, self.holder, status='held')
        self.refused('listing', item.slug, self.holder, 'NOT_BOUGHT')
        make.purchase(item, self.holder)
        self.allowed('listing', item.slug, self.holder, 'Bought here')
        self.refused('listing', item.slug, self.owner, 'REVIEW_OWN')

    def test_a_closed_marketplace_answers_nothing(self):
        item = make.listing(self.owner)
        with self.settings(MARKETPLACE_ENABLED=False):
            res = make.client_for(self.holder).get(self.url('listing', item.slug))
        self.assertEqual(res.status_code, 404)

    def test_any_signed_in_reader_may_rate_a_series_and_a_reader_is_said_so(self):
        comic = make.series(self.owner)
        make.opened(comic, self.holder)
        self.allowed('series', comic.slug, self.holder, 'Read it')
        self.allowed('series', comic.slug, self.stranger, '')
        self.refused('series', comic.slug, self.owner, 'REVIEW_OWN')
        self.assertEqual(self.get('series', comic.slug)['may']['code'], 'SIGN_IN')

    def test_premium_is_for_somebody_who_has_paid(self):
        self.refused('plan', 'premium', self.stranger, 'NOT_PAID')
        make.premium_paid(self.stranger, coins=0)
        self.refused('plan', 'premium', self.stranger, 'NOT_PAID')
        make.premium_paid(self.holder)
        self.allowed('plan', 'premium', self.holder, 'Premium member')
        self.assertEqual(Notification.objects.count(), 0)


class ReportAndModerationTests(Base):

    def setUp(self):
        super().setUp()
        self.event = make.event(self.owner)
        make.ticket(self.event, self.holder)
        self.post('event', self.event.slug, self.holder, {'stars': 1, 'words': 'Rubbish.'})
        self.row = Review.objects.get()
        self.admin = make.person('mod', is_staff=True, admin_role='mod_admin',
                                 login_session_2fa_at=self.holder.login_session_created_at)
        self.support = make.person('sup', is_staff=True, admin_role='support_admin',
                                   login_session_2fa_at=self.holder.login_session_created_at)

    def moderate(self, user, action='hide', reason='Abuse.'):
        return make.client_for(user).post('/reviews/%s/moderate/' % self.row.token,
                                          {'action': action, 'reason': reason}, format='json')

    def test_report_goes_to_the_queue_once(self):
        url = '/reviews/%s/report/' % self.row.token
        self.assertEqual(make.client_for(None).post(url, {}).status_code, 401)
        res = make.client_for(self.holder).post(url, {}, format='json')
        self.assertEqual(res.json()['code'], 'REVIEW_OWN')
        res = make.client_for(self.stranger).post(
            url, {'reason': 'harassment', 'detail': 'Look.'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        make.client_for(self.stranger).post(url, {}, format='json')
        report = UserReport.objects.get()
        self.assertEqual((report.reported, report.context),
                         (self.holder, 'review:%s' % self.row.token))
        queue = make.client_for(self.admin).get('/auth/admin/reports/').json()['data']
        self.assertEqual(queue['results'][0]['review']['words'], 'Rubbish.')

    def test_only_a_moderator_hides_and_it_counts_nowhere(self):
        self.assertEqual(self.moderate(None).status_code, 401)
        for user in (self.stranger, self.owner, self.holder, self.support):
            self.assertEqual(self.moderate(user).status_code, 403)
        self.assertEqual(self.moderate(self.admin, reason='').status_code, 400)
        self.assertEqual(self.moderate(self.admin).status_code, 200)

        data = self.get('event', self.event.slug, self.stranger)
        self.assertEqual((data['summary']['count'], data['summary']['average'], data['reviews']),
                         (0, None, []))
        self.assertEqual(service.score_of_owner(self.owner), {'average': None, 'count': 0})
        self.assertEqual(service.ratings('event', [self.event.pk])[self.event.pk]['count'], 0)
        self.assertTrue(self.get('event', self.event.slug, self.holder)['mine']['hidden'])
        # Neither a rewrite nor a delete brings it back.
        self.assertEqual(self.post('event', self.event.slug, self.holder).json()['code'], 'REVIEW_HIDDEN')
        res = make.client_for(self.holder).delete(self.url('event', self.event.slug))
        self.assertEqual(res.json()['code'], 'REVIEW_HIDDEN')
        action = AdminAction.objects.get()
        self.assertEqual((action.action_type, action.target_id, action.reason),
                         ('hide_review', self.row.token, 'Abuse.'))

        self.assertEqual(self.moderate(self.admin, action='restore', reason='Fine.').status_code, 200)
        self.assertEqual(self.get('event', self.event.slug)['summary']['count'], 1)
        self.assertEqual(AdminAction.objects.count(), 2)


class OwnerScoreTests(Base):

    def test_everything_of_theirs_in_one_score(self):
        ev = make.event(self.owner)
        cup = make.tournament(self.owner)
        item = make.listing(self.owner)
        make.ticket(ev, self.holder)
        make.enter(cup, user=self.holder)
        make.purchase(item, self.holder)
        self.post('event', ev.slug, self.holder, {'stars': 5})
        self.post('tournament', cup.slug, self.holder, {'stars': 4})
        self.post('listing', item.slug, self.holder, {'stars': 3})
        with self.assertNumQueries(1):
            self.assertEqual(service.score_of_owner(self.owner), {'average': 4.0, 'count': 3})
        self.assertEqual(service.score_of_owner(self.stranger), {'average': None, 'count': 0})


@override_settings(BILLING_ENABLED=True)
class MembershipTests(Base):

    def setUp(self):
        super().setUp()
        self.plan = make.plan(self.owner)

    def test_a_subscription_paid_once_may_and_the_owner_is_told(self):
        make.invoiced(self.plan, self.holder)
        self.allowed('membership', self.plan.slug, self.holder, 'Member')
        self.assertEqual(Notification.objects.filter(user=self.owner).count(), 1)
        self.assertEqual(service.score_of_owner(self.owner), {'average': 4.0, 'count': 1})

    def test_never_paid_may_not(self):
        self.refused('membership', self.plan.slug, self.stranger, 'NOT_PAID')
        for state in ('open', 'failed', 'refunded', 'void'):
            user = make.person(state)
            make.invoiced(self.plan, user, state=state)
            self.refused('membership', self.plan.slug, user, 'NOT_PAID')
        trial = make.person('trial')
        make.invoiced(self.plan, trial, coins=0)
        self.refused('membership', self.plan.slug, trial, 'NOT_PAID')
        other = make.person('other')
        make.invoiced(make.plan(self.owner), other)
        self.refused('membership', self.plan.slug, other, 'NOT_PAID')

    def test_the_owner_and_whoever_manages_the_organisation_may_not(self):
        boss, admin, manager, member = [make.person(n) for n in ('boss', 'adm', 'mgr', 'mem')]
        club = make.org(boss, admin=admin, manager=manager, member=member)
        theirs = make.plan(self.owner, org=club)
        for user in (self.owner, boss, admin, manager):
            make.invoiced(theirs, user)
            self.refused('membership', theirs.slug, user, 'REVIEW_OWN')
        make.invoiced(theirs, member)
        self.allowed('membership', theirs.slug, member, 'Member')

    def test_a_plan_nobody_can_open_is_404(self):
        draft = make.plan(self.owner, status='draft')
        for user in (None, self.stranger, self.owner):
            res = make.client_for(user).get(self.url('membership', draft.slug))
            self.assertEqual(res.status_code, 404)
        with self.settings(BILLING_ENABLED=False):
            res = make.client_for(None).get(self.url('membership', self.plan.slug))
        self.assertEqual(res.status_code, 404)

    def test_signed_out_reads(self):
        self.assertEqual(self.get('membership', self.plan.slug)['may']['code'], 'SIGN_IN')
