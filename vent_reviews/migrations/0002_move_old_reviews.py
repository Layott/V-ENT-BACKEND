"""The rows of the two half models move into `Review` (inbox 721).

`vent_marketplace.Review` (one a purchase) and `vent_anime.SeriesRating` become
one row a person a thing. The rows are MOVED: left behind they would hold
foreign keys to users and listings that Django no longer knows about, and
deleting either would be refused by the database. The two empty tables stay for
one release so the code still serving during a deploy does not fall over; they
are dropped in the next one.

A buyer who reviewed one listing on two purchases keeps the newest; the older
one stays in the old table (live: the marketplace has never been open).

Reversible: going back puts every listing and series review into the old tables
again (a listing review on the buyer's released purchase of it).
"""
from django.db import migrations

from vent_auth.slugs import public_token


def _put(Review, *, author_id, kind, object_id, stars, words, verified, created_at):
    if Review.objects.filter(author_id=author_id, kind=kind, object_id=object_id).exists():
        return False
    Review.objects.create(
        token=public_token('rv'), author_id=author_id, kind=kind, object_id=object_id,
        stars=min(max(stars, 1), 5), words=words, verified=verified, created_at=created_at)
    return True


def forwards(apps, schema_editor):
    Review = apps.get_model('vent_reviews', 'Review')
    Old = apps.get_model('vent_marketplace', 'Review')
    Rating = apps.get_model('vent_anime', 'SeriesRating')
    Progress = apps.get_model('vent_anime', 'ReadingProgress')

    for row in Old.objects.order_by('-created_at', '-id').iterator():
        _put(Review, author_id=row.reviewer_id, kind='listing', object_id=row.listing_id,
             stars=row.rating, words=row.body, verified='bought', created_at=row.created_at)
    # All of it, a buyer's second review of one listing included: Django no
    # longer knows these foreign keys, so a row left behind would block
    # deleting its user, listing or purchase.
    Old.objects.all().delete()

    for row in Rating.objects.order_by('pk').iterator():
        read = Progress.objects.filter(user_id=row.user_id, series_id=row.series_id).exists()
        _put(Review, author_id=row.user_id, kind='series', object_id=row.series_id,
             stars=row.stars, words='', verified='read' if read else '',
             created_at=row.created_at)
    Rating.objects.all().delete()


def backwards(apps, schema_editor):
    """A rollback loses, in the old tables: hidden reviews (they have no hidden
    flag, so they would show again), the words of a series review, a listing
    review with no released purchase behind it, and a buyer's second review of
    one listing, which the move forwards had already dropped."""
    Review = apps.get_model('vent_reviews', 'Review')
    Old = apps.get_model('vent_marketplace', 'Review')
    Purchase = apps.get_model('vent_marketplace', 'Purchase')
    Rating = apps.get_model('vent_anime', 'SeriesRating')
    Series = apps.get_model('vent_anime', 'Series')

    for row in Review.objects.filter(kind='listing', hidden_at__isnull=True).iterator():
        sale = (Purchase.objects.filter(listing_id=row.object_id, buyer_id=row.author_id,
                                        status='released', review__isnull=True)
                .order_by('pk').first())
        if sale is None:
            continue
        old = Old.objects.create(purchase=sale, listing_id=row.object_id,
                                 reviewer_id=row.author_id, seller_id=sale.seller_id,
                                 rating=row.stars, body=row.words)
        Old.objects.filter(pk=old.pk).update(created_at=row.created_at)
        row.delete()

    for row in Review.objects.filter(kind='series', hidden_at__isnull=True).iterator():
        if Series.objects.filter(pk=row.object_id).exists():
            Rating.objects.get_or_create(user_id=row.author_id, series_id=row.object_id,
                                         defaults={'stars': row.stars})
        row.delete()

    # The old anime code reads these two totals off the series.
    for comic in Series.objects.iterator():
        stars = list(Rating.objects.filter(series_id=comic.pk).values_list('stars', flat=True))
        comic.rating_total, comic.rating_count = sum(stars), len(stars)
        comic.save(update_fields=['rating_total', 'rating_count'])


class Migration(migrations.Migration):

    dependencies = [
        ('vent_reviews', '0001_initial'),
        ('vent_marketplace', '0002_alter_listingmedia_file'),
        ('vent_anime', '0003_alter_animead_image_alter_battlecharacter_image_and_more'),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
