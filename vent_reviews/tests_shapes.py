"""`rating` in every list and detail shape, without a query for each row."""
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import factories as make
from . import service
from .models import Review


def review(kind, object_id, stars=4):
    return Review.objects.create(kind=kind, object_id=object_id, stars=stars,
                                 author=make.person('r'))


@override_settings(MARKETPLACE_ENABLED=True, ANIME_ENABLED=True)
class ShapeTests(TestCase):

    def setUp(self):
        self.owner = make.person('owner')

    def fetch(self, url, user=None):
        with CaptureQueriesContext(connection) as captured:
            res = make.client_for(user).get(url)
        self.assertEqual(res.status_code, 200, res.content[:400])
        asked = [q['sql'] for q in captured.captured_queries
                 if 'vent_reviews_review' in q['sql']]
        return res.json()['data'], len(asked)

    def assert_rated(self, rows, asked, *, count=50, queries=1):
        self.assertEqual(len(rows), count)
        self.assertEqual(sum(r['rating']['count'] for r in rows), count)
        self.assertEqual(asked, queries, 'one query for the whole list')

    def test_attach_is_one_query_for_fifty(self):
        events = [make.event(self.owner) for _ in range(50)]
        for row in events:
            review('event', row.pk)
        with self.assertNumQueries(1):
            service.attach('event', events)
            shapes = [service.rating_of('event', e) for e in events]
        self.assertEqual(shapes[0], {'average': 4.0, 'count': 1})

    def test_an_unrated_thing(self):
        ev = make.event(self.owner)
        self.assertEqual(service.rating_of('event', ev), {'average': None, 'count': 0})

    def test_tournament_cards(self):
        for _ in range(50):
            cup = make.tournament(self.owner)
            review('tournament', cup.pk)
        from vent_tournament.views import _card_lookups, serialize_tournament_card
        from vent_tournament.models import Tournament
        cups = list(Tournament.objects.select_related('tournament_game', 'tournament_series'))
        with CaptureQueriesContext(connection) as captured:
            _card_lookups(cups)
            rows = [serialize_tournament_card(t) for t in cups]
        asked = [q for q in captured.captured_queries if 'vent_reviews_review' in q['sql']]
        self.assert_rated(rows, len(asked))

    def test_tournament_detail(self):
        cup = make.tournament(self.owner)
        review('tournament', cup.pk, 5)
        data, asked = self.fetch('/tournament/view-tournament/%s/' % cup.slug)
        self.assertEqual((data['rating'], asked), ({'average': 5.0, 'count': 1}, 1))

    def test_event_cards(self):
        for _ in range(50):
            ev = make.event(self.owner)
            review('event', ev.pk)
        data, asked = self.fetch('/event/get-all-events/')
        self.assertTrue(data['events'])
        for key in ('events', 'featured', 'upcoming'):
            for row in data[key]:
                self.assertEqual(row['rating']['count'], 1, key)
        for rows in data['by_game'].values():
            self.assertEqual(sum(r['rating']['count'] for r in rows), 50)
        self.assertEqual(asked, 1)

    def test_stalls_and_products(self):
        ev = make.event(self.owner)
        for _ in range(50):
            shop = make.stall(ev, self.owner)
            item = make.product(shop)
            review('stall', shop.pk)
            review('product', item.pk)
        data, asked = self.fetch('/event/%s/vendors/' % ev.slug)
        self.assert_rated(data['vendors'], asked, queries=2)
        products = [v['products'][0] for v in data['vendors']]
        self.assertEqual(sum(p['rating']['count'] for p in products), 50)

    def test_listings(self):
        for _ in range(50):
            item = make.listing(self.owner)
            review('listing', item.pk)
        data, asked = self.fetch('/marketplace/listings/')
        self.assert_rated(data['listings'], asked)

    def test_series(self):
        for _ in range(50):
            comic = make.series(self.owner)
            review('series', comic.pk)
        data, asked = self.fetch('/anime/series/')
        rows = data['series'] if isinstance(data, dict) else data
        self.assert_rated(rows, asked)
        self.assertEqual(rows[0]['ratings'], 1)

    def test_membership_plans(self):
        for _ in range(50):
            review('membership', make.plan(self.owner).pk)
        data, asked = self.fetch('/billing/plans/?owner=%s' % self.owner.username)
        self.assert_rated(data['plans'], asked)
        one = data['plans'][0]['slug']
        data, asked = self.fetch('/billing/plan/%s/' % one)
        self.assertEqual((data['rating']['count'], asked), (1, 1))

    def test_the_premium_offer(self):
        review('plan', 1, 3)
        data, _asked = self.fetch('/auth/premium/offer/')
        self.assertEqual(data['rating'], {'average': 3.0, 'count': 1})
