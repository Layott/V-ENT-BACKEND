"""GET /reviews/waiting/: what this person may review now and has not."""
from django.db import connection
from django.test.utils import CaptureQueriesContext

from . import factories as make
from .tests import Base


class WaitingBase(Base):

    def waiting(self, user):
        res = make.client_for(user).get('/reviews/waiting/')
        self.assertEqual(res.status_code, 200, res.content[:400])
        return res.json()['data']['waiting']

    def kinds(self, user):
        return sorted(r['kind'] for r in self.waiting(user))


class WaitingTests(WaitingBase):

    def used_everything(self, user, days=-1):
        """One thing of each kind that `user` used."""
        ev = make.event(self.owner, days=days)
        make.ticket(ev, user)
        cup = make.tournament(self.owner, days=days)
        make.enter(cup, user=user)
        shop = make.stall(ev, self.owner)
        item = make.product(shop)
        make.order(shop, user, item)
        thing = make.listing(self.owner)
        make.purchase(thing, user)
        circle = make.plan(self.owner)
        make.invoiced(circle, user)
        make.premium_paid(user)
        return {'event': ev.slug, 'tournament': cup.slug, 'stall': shop.slug,
                'product': str(item.pk), 'listing': thing.slug,
                'membership': circle.slug, 'plan': 'premium'}

    def test_signed_out(self):
        res = make.client_for(None).get('/reviews/waiting/')
        self.assertIn(res.status_code, (401, 403))

    def test_every_kind_in_with_its_address(self):
        refs = self.used_everything(self.holder)
        rows = self.waiting(self.holder)
        self.assertEqual({r['kind']: r['ref'] for r in rows}, refs)
        for r in rows:
            self.assertEqual(set(r), {'kind', 'ref', 'title', 'url', 'image', 'when'})
            self.assertTrue(r['title'] and r['url'].startswith('/') and r['when'], r)
            # The address it names takes the review.
            self.assertTrue(self.get(r['kind'], r['ref'], self.holder)['may']['ok'], r)
        self.assertEqual([r['when'] for r in rows],
                         sorted([r['when'] for r in rows], reverse=True))

    def test_nobody_elses_list(self):
        self.used_everything(self.holder)
        self.assertEqual(self.waiting(self.stranger), [])

    def test_reviewed_is_out(self):
        for r in self.used_everything(self.holder).items():
            self.assertEqual(self.post(r[0], r[1], self.holder).status_code, 201, r)
        self.assertEqual(self.waiting(self.holder), [])

    def test_own_things_are_out(self):
        self.used_everything(self.owner)
        # Premium is nobody's own thing.
        self.assertEqual(self.kinds(self.owner), ['plan'])

    def test_not_started_is_out(self):
        ev = make.event(self.owner, days=3)
        make.ticket(ev, self.holder)
        make.enter(make.tournament(self.owner, days=3), user=self.holder)
        self.assertEqual(self.waiting(self.holder), [])

    def test_not_qualifying_is_out(self):
        ev = make.event(self.owner)
        make.ticket(ev, self.holder, status='refunded')
        make.enter(make.tournament(self.owner), user=self.holder, status='withdrawn')
        shop = make.stall(ev, self.owner)
        make.order(shop, self.holder, make.product(shop), status='paid')
        make.purchase(make.listing(self.owner), self.holder, status='held')
        make.invoiced(make.plan(self.owner), self.holder, state='failed')
        self.assertEqual(self.waiting(self.holder), [])


class WaitingCostTests(WaitingBase):

    def more(self, n):
        for _ in range(n):
            ev = make.event(self.owner)
            make.ticket(ev, self.holder)
            make.purchase(make.listing(self.owner), self.holder)
            shop = make.stall(ev, self.owner)
            make.order(shop, self.holder, make.product(shop))

    def test_queries_do_not_grow_with_what_is_owned(self):
        self.more(25)
        with CaptureQueriesContext(connection) as seen:
            self.assertEqual(len(self.waiting(self.holder)), 20)
        before = len(seen.captured_queries)
        self.more(25)
        with self.assertNumQueries(before):
            self.assertEqual(len(self.waiting(self.holder)), 20)
