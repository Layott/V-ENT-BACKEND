"""One review of one thing by one person (inbox 721, owner rule R90).

Everything somebody can think well or badly of (an event, a tournament, a
stall, a product, a listing, a comic, Premium) is reviewed here and nowhere
else. WHAT can be reviewed and who may is in `subjects.py`; every read and
write goes through `service.py`.
"""
from django.db import models
from django.utils import timezone

from vent_auth.slugs import ensure_token


class Review(models.Model):
    #: The public address of the review. Never the primary key.
    token = models.CharField(max_length=20, unique=True)
    author = models.ForeignKey('vent_auth.Users', on_delete=models.CASCADE,
                               related_name='reviews_by')
    #: A key of `subjects.SUBJECTS`, and that kind's own id.
    kind = models.CharField(max_length=12)
    object_id = models.PositiveIntegerField()
    stars = models.PositiveSmallIntegerField()
    words = models.TextField(blank=True, default='')
    #: How the author was entitled when they wrote it (`subjects.VERIFIED`).
    #: Stored, so a list of reviews asks nothing per row.
    verified = models.CharField(max_length=10, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)
    edited_at = models.DateTimeField(null=True, blank=True)
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_by = models.ForeignKey('vent_auth.Users', on_delete=models.SET_NULL,
                                  null=True, blank=True, related_name='+')
    hidden_reason = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['author', 'kind', 'object_id'],
                                    name='one_review_each'),
            models.CheckConstraint(condition=models.Q(stars__gte=1, stars__lte=5),
                                   name='review_stars_1_to_5'),
        ]
        indexes = [models.Index(fields=['kind', 'object_id', '-created_at'])]

    def save(self, *args, **kwargs):
        ensure_token(self, 'rv', field='token')
        super().save(*args, **kwargs)

    def __str__(self):
        return '%s %s: %s stars' % (self.kind, self.object_id, self.stars)
