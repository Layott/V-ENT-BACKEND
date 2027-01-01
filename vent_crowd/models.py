"""Crowd games (inbox 764 to 768, CEO 1 January 2027).

A `CrowdShow` is one sitting of games: a break in an event or tournament, or a
show of its own. It holds games in order, and the people playing. Only
`vent_crowd` writes these rows; every rule about play lives in `engine.py`.
"""
import hashlib
import secrets

from django.db import models

from vent_auth import slugs
from vent_auth.models import Users


def secret_hash(secret):
    return hashlib.sha256(str(secret or '').encode()).hexdigest()


class CrowdShow(models.Model):
    DRAFT, LIVE, ENDED, CANCELLED = 'draft', 'live', 'ended', 'cancelled'
    STATUSES = [(DRAFT, 'Being set up'), (LIVE, 'Live'), (ENDED, 'Ended'),
                (CANCELLED, 'Cancelled')]
    ANYONE, TICKET, ACCOUNT = 'anyone', 'ticket', 'account'
    ACCESS = [(ANYONE, 'Anyone with the link'), (TICKET, 'Ticket holders'),
              (ACCOUNT, 'V-ENT accounts')]

    slug = models.SlugField(max_length=160, unique=True, blank=True)
    name = models.CharField(max_length=120)
    host = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='crowd_shows')
    # At most one of the two; neither is a show of its own (`engine.attach`).
    event = models.ForeignKey('vent_event.Event', on_delete=models.CASCADE, null=True,
                              blank=True, related_name='crowd_shows')
    tournament = models.ForeignKey('vent_tournament.Tournament', on_delete=models.CASCADE,
                                   null=True, blank=True, related_name='crowd_shows')
    # Typed by a viewer who cannot scan.
    code = models.CharField(max_length=8, unique=True, blank=True)
    # The credential in the OBS link, as StudioKey is for the studio.
    screen_key = models.CharField(max_length=48, unique=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT)
    access = models.CharField(max_length=8, choices=ACCESS, default=ANYONE)
    # How a player gets a side (inbox 774).
    PICK, RANDOM, PLACED = 'pick', 'random', 'host'
    GROUPING = [(PICK, 'Players pick'), (RANDOM, 'Shared out at random'),
                (PLACED, 'The host places them')]
    grouping = models.CharField(max_length=8, choices=GROUPING, default=PICK)
    # Hidden names read "Player 12" everywhere but the host's own page (inbox 775).
    hide_names = models.BooleanField(default=False)
    # Whether the stream names whoever is pulling or running least.
    show_last = models.BooleanField(default=True)
    # Two or more names when the show is played in teams, else empty.
    teams = models.JSONField(default=list, blank=True)
    # How far the stream runs behind the host, added to every answer window.
    delay_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.name

    def _free_code(self):
        while True:
            code = ''.join(secrets.choice(slugs.TOKEN_ALPHABET) for _ in range(6)).upper()
            if not CrowdShow.objects.filter(code=code).exists():
                return code

    def save(self, *args, **kwargs):
        changed = set()
        if slugs.sync_slug(self, self.name, entity_type='crowd_show', id_attr='pk'):
            changed.add('slug')
        if not self.code:
            self.code = self._free_code()
            changed.add('code')
        if not self.screen_key:
            self.screen_key = secrets.token_urlsafe(24)
            changed.add('screen_key')
        if changed and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | changed)
        super().save(*args, **kwargs)


class CrowdGame(models.Model):
    """One game in a show. `step` counts from 1; 0 is not started.

    Only `waiting`, `step` and `done` are stored. Whether a step is still open
    is worked out from the clock (`engine.phase_of`), so nothing has to run at
    the second it closes.
    """
    WAITING, STEP, REVEALED, DONE = 'waiting', 'step', 'revealed', 'done'
    STAGES = [(WAITING, 'Not started'), (STEP, 'In play'), (REVEALED, 'Answer shown'),
              (DONE, 'Finished')]

    show = models.ForeignKey(CrowdShow, on_delete=models.CASCADE, related_name='games')
    kind = models.CharField(max_length=24)
    title = models.CharField(max_length=120, blank=True, default='')
    config = models.JSONField(default=dict, blank=True)
    position = models.PositiveIntegerField(default=0)
    stage = models.CharField(max_length=10, choices=STAGES, default=WAITING)
    step = models.PositiveIntegerField(default=0)
    opens_at = models.DateTimeField(null=True, blank=True)
    closes_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True)
    # The cards still to turn and the kicks taken. Never sent to anybody as it is.
    hidden = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['position', 'id']


class CrowdPlayer(models.Model):
    """One person in a show, known by a secret their phone keeps."""
    show = models.ForeignKey(CrowdShow, on_delete=models.CASCADE, related_name='players')
    public_id = models.CharField(max_length=16, unique=True, blank=True)
    secret_hash = models.CharField(max_length=64, unique=True)
    # 1 for the first to join. What a hidden name is called by.
    number = models.PositiveIntegerField()
    nickname = models.CharField(max_length=20)
    # Lower-cased, so "Ada" and "ADA" are the same name on screen.
    nickname_key = models.CharField(max_length=20)
    team = models.PositiveSmallIntegerField(null=True, blank=True)
    user = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='crowd_plays')
    ticket = models.ForeignKey('vent_event.Ticket', on_delete=models.SET_NULL, null=True,
                               blank=True, related_name='crowd_plays')
    removed_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['joined_at', 'id']
        constraints = [
            models.UniqueConstraint(fields=['show', 'nickname_key'],
                                    name='crowd_one_nickname_per_show'),
            models.UniqueConstraint(fields=['show', 'number'], name='crowd_one_number_per_show'),
            models.UniqueConstraint(fields=['show', 'user'], name='crowd_one_play_per_account'),
            models.UniqueConstraint(fields=['show', 'ticket'], name='crowd_one_play_per_ticket'),
        ]

    @property
    def shown_name(self):
        return 'Player %d' % self.number if self.show.hide_names else self.nickname

    def save(self, *args, **kwargs):
        slugs.ensure_token(self, 'pl', field='public_id')
        self.nickname_key = self.nickname.casefold()[:20]
        super().save(*args, **kwargs)


class CrowdSeat(models.Model):
    """How one player stands in one game."""
    game = models.ForeignKey(CrowdGame, on_delete=models.CASCADE, related_name='seats')
    player = models.ForeignKey(CrowdPlayer, on_delete=models.CASCADE, related_name='seats')
    points = models.PositiveIntegerField(default=0)
    taps = models.PositiveIntegerField(default=0)
    # Taps a second at the last count, and when that was: how hard they are going now.
    tap_rate = models.FloatField(default=0)
    tapped_at = models.DateTimeField(null=True, blank=True)
    # When they crossed the line in a sprint.
    home_at = models.DateTimeField(null=True, blank=True)
    # The step that knocked them out (last one standing).
    out_step = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['game', 'player'],
                                               name='crowd_one_seat_per_game')]


class CrowdAnswer(models.Model):
    game = models.ForeignKey(CrowdGame, on_delete=models.CASCADE, related_name='answers')
    player = models.ForeignKey(CrowdPlayer, on_delete=models.CASCADE, related_name='answers')
    step = models.PositiveIntegerField()
    value = models.JSONField()
    took_ms = models.PositiveIntegerField(default=0)
    correct = models.BooleanField(default=False)
    points = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['game', 'step', 'player'],
                                               name='crowd_one_answer_per_step')]
