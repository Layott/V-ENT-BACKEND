"""The move of the two half models (`vent_marketplace.Review`,
`vent_anime.SeriesRating`) into this one: count and average the same before and
after, and back again."""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

BEFORE = [('vent_marketplace', '0002_alter_listingmedia_file'),
          ('vent_anime', '0003_alter_animead_image_alter_battlecharacter_image_and_more'),
          ('vent_reviews', '0001_initial')]


def migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    executor = MigrationExecutor(connection)
    return executor.loader.project_state(targets).apps


class MoveTests(TransactionTestCase):

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_count_and_average_survive_the_move_and_the_way_back(self):
        apps = migrate(BEFORE)
        Users = apps.get_model('vent_auth', 'Users')
        Listing = apps.get_model('vent_marketplace', 'Listing')
        Purchase = apps.get_model('vent_marketplace', 'Purchase')
        Old = apps.get_model('vent_marketplace', 'Review')
        Series = apps.get_model('vent_anime', 'Series')
        Rating = apps.get_model('vent_anime', 'SeriesRating')

        seller, a, b = [Users.objects.create(username='mv%s' % n, email='mv%s@vent.test' % n)
                        for n in range(3)]
        item = Listing.objects.create(seller=seller, kind='sale', category='merchandise',
                                      title='T', price=1, quantity=9, status='active', slug='m_mv1')
        comic = Series.objects.create(author=seller, title='C', slug='c-mv')
        then = timezone.now() - timezone.timedelta(days=30)
        for n, (buyer, stars) in enumerate(((a, 5), (b, 2))):
            sale = Purchase.objects.create(listing=item, buyer=buyer, seller=seller, amount=1,
                                           status='released', slug='m_p%s' % n)
            row = Old.objects.create(purchase=sale, listing=item, reviewer=buyer, seller=seller,
                                     rating=stars, body='Words %s' % n)
            Old.objects.filter(pk=row.pk).update(created_at=then)
            Rating.objects.create(user=buyer, series=comic, stars=stars - 1)

        apps = migrate([('vent_marketplace', '0003_move_reviews'),
                        ('vent_anime', '0004_move_ratings'),
                        ('vent_reviews', '0002_move_old_reviews')])
        Review = apps.get_model('vent_reviews', 'Review')
        rows = Review.objects.filter(kind='listing', object_id=item.pk).order_by('stars')
        self.assertEqual([(r.stars, r.words, r.verified) for r in rows],
                         [(2, 'Words 1', 'bought'), (5, 'Words 0', 'bought')])
        self.assertEqual({r.created_at for r in rows}, {then})
        self.assertEqual(len({r.token for r in rows}), 2)
        rows = Review.objects.filter(kind='series', object_id=comic.pk)
        self.assertEqual(sorted(r.stars for r in rows), [1, 4])

        apps = migrate(BEFORE)
        Old = apps.get_model('vent_marketplace', 'Review')
        Rating = apps.get_model('vent_anime', 'SeriesRating')
        self.assertEqual(sorted(Old.objects.values_list('rating', flat=True)), [2, 5])
        self.assertEqual(sorted(Rating.objects.values_list('stars', flat=True)), [1, 4])
        self.assertEqual(apps.get_model('vent_reviews', 'Review').objects.count(), 0)
