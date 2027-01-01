from django.db import models, transaction
from vent_auth.deletion import CASCADE_IN_ORDER
from django.contrib.auth.models import AbstractUser
from .premium import PremiumMixin
from django.core.exceptions import ValidationError
from django.utils import timezone
import datetime
import uuid

from .storages import private_storage
from vent_auth.uploads import OpaqueName


class Users(AbstractUser, PremiumMixin):
    # The seven roles the admin spec of 7 September asks for, mapped onto the
    # four that already existed rather than replacing them. See
    # vent_auth/decorators.py for what each one may actually do.
    #
    # `marketplace_admin` and `wager_admin` deliberately grant NOTHING today:
    # the marketplace and the wager system are Phases 4 and 6 and neither is
    # built. A role that grants nothing is honest; a console section for a
    # feature that does not exist is not.
    ADMIN_ROLE_CHOICES = [
        ('super_admin', 'Super Admin'),
        ('admin', 'Admin'),
        ('finance_admin', 'Financial Manager'),
        ('mod_admin', 'Moderator'),
        ('tournament_admin', 'Tournament Organizer'),
        ('marketplace_admin', 'Marketplace Manager'),
        ('wager_admin', 'Wager Manager'),
        ('support_admin', 'Support Admin'),
    ]

    user_id = models.AutoField(primary_key=True)
    full_name = models.CharField(max_length=148, null=True)
    username = models.CharField(max_length=128, unique=True)
    email = models.EmailField(unique=True)
    password = models.CharField(max_length=256, null=True)
    country = models.CharField(max_length=256, null=True)
    state = models.CharField(max_length=256, null=True)

    # Where the account signed in from, refreshed on the first login of each
    # day rather than on every request: the lookup is a local database read, but
    # a write on every call would be a write on every call.
    last_login_ip = models.GenericIPAddressField(null=True, blank=True)
    location_updated_at = models.DateTimeField(null=True, blank=True)
    # Whether the country on this account was worked out from an address rather
    # than chosen by the person. A guess and an answer look identical once
    # stored, and a screen that cannot tell them apart presents the guess as a
    # fact. It is cleared the moment somebody sets their own country.
    country_is_guess = models.BooleanField(default=False)

    # Deactivation hides an account and is undone by signing in. A scheduled
    # deletion is the same thing with a date attached - nothing is destroyed
    # while it runs, because other people's tournament results, disputes and
    # wallet history point at this row.
    is_deactivated = models.BooleanField(default=False)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    deletion_requested_at = models.DateTimeField(null=True, blank=True)
    login_session_token = models.CharField(max_length=16, null=True)
    # When this session was last USED, not when it was created. Moved forward
    # by SessionActivityMiddleware while somebody is working, so the timeout
    # measures inactivity. The name is historical; renaming it would have meant
    # touching 67 comparison sites at once for no behavioural gain.
    login_session_created_at = models.DateTimeField(null=True, blank=True)
    signup_type = models.CharField(max_length=32, default='normal', null=True)  # normal, google, facebook
    provider_id = models.CharField(max_length=256, null=True, blank=True)  # Social provider ID
    tst = models.CharField(max_length=44, null=True)
    social_id = models.CharField(max_length=100, blank=True, null=True)
    role = models.CharField(
        max_length=20,
        choices=[('user', 'User'), ('organizer', 'Organizer'), ('admin', 'Admin')],
        default='user',
    )
    # RBAC sub-role. NULL for non-admins; required when role == 'admin'.
    admin_role = models.CharField(
        max_length=32, null=True, blank=True, choices=ADMIN_ROLE_CHOICES
    )

    # Set when an account is created by claiming a pre-launch waitlist
    # reservation. Kept on the user rather than read through the reservation so
    # a profile can show it without a join, and so it survives if the
    # reservation row is ever cleaned up. `founding_position` is the queue
    # number they earned on the waitlist, referral boosts included.
    is_founding_member = models.BooleanField(default=False)
    founding_position = models.IntegerField(null=True, blank=True)

    # A founder can carry a badge beside their name, and can switch it off.
    # Being a founder is a fact; wearing it is a choice, and somebody who does
    # not want a mark on every post they make should not have to have one.
    # Retired 2026-08-27. The console used to hold its own grant, because the
    # admin signed in a second time at its own door. It no longer has a door:
    # an admin proves the second factor at the ordinary sign-in, and the
    # console reads the same session as the rest of the site. Kept as columns
    # so the change is a code change rather than a data migration; nothing
    # reads them.
    admin_session_token = models.CharField(max_length=256, null=True, blank=True,
                                           db_index=True)
    admin_session_created_at = models.DateTimeField(null=True, blank=True)

    # When this session last passed a second-factor challenge.
    #
    # This is what the console checks. An admin's session is only an admin
    # session if the person holding it typed a code from their authenticator to
    # get it, so the second factor is not weaker for having moved to the front
    # door - it is now unavoidable rather than being asked for once the site
    # session already existed.
    #
    # Cleared on logout, and never set by a sign-in that skipped the challenge.
    login_session_2fa_at = models.DateTimeField(null=True, blank=True)

    is_founder = models.BooleanField(default=False)
    show_founder_badge = models.BooleanField(default=True)

    USERNAME_FIELD = 'username'  # Use 'username' for authentication
    REQUIRED_FIELDS = ['full_name']  # Exclude 'username'

    def clean(self):
        # Advisory: enforced at the API layer (admin_set_user_role). Only fires
        # when full_clean() is called (e.g. Django admin forms).
        super().clean()
        if self.role == 'admin' and not self.admin_role:
            raise ValidationError({'admin_role': 'admin_role is required when role is admin.'})

    def check_password(self, raw_password):
        # An account made through Google, or claimed from the waitlist, has no
        # password at all: the column is null. Django's own check_password
        # hands that null to identify_hasher, which raises TypeError, and
        # every authentication backend in the list calls it (ours was guarded
        # on 17 September; the stock ModelBackend and allauth's, asked next,
        # were not). So signing in with the USERNAME of any such account was a
        # 500, and 100 of 173 production accounts have no password
        # (27 September 2026). No password means no password matches it.
        if not self.password:
            return False
        return super().check_password(raw_password)

    def __str__(self):
        return f"{self.username} ({self.signup_type})"


# class SocialAccount(models.Model):
#     user = models.ForeignKey(Users, related_name="social_accounts", on_delete=models.CASCADE)
#     provider = models.CharField(max_length=32)  # google, facebook
#     provider_id = models.CharField(max_length=256)

#     class Meta:
#         unique_together = ('provider', 'provider_id')  # Prevent duplicate provider entries

#     def __str__(self):
#         return f"{self.provider} - {self.user.email}"


class UserProfile(models.Model):
    profile_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    profile_picture = models.ImageField(upload_to=OpaqueName('profile_pictures/'), null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    banner = models.ImageField(upload_to=OpaqueName('banners/'), null=True)
    description = models.CharField(max_length=140, null=True)
    penalty_point = models.IntegerField(default=0, null=True)


class UserInterests(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    interests = models.CharField(max_length=30)


class UserGallery(models.Model):
    """A picture somebody put on their profile, and what may be done with it.

    CEO, 31 August 2026: "there should be another type of upload for those who
    want to upload their Esports pictures, let them know that the Esports
    images will be used publicly and inside events or tournaments. that they
    grant use of it to organizers for those events."

    So a picture is one of two things:

    - **personal**  it sits on the profile and goes no further. Whether a
                    stranger sees it at all follows the profile's own privacy
                    setting.
    - **esports**   the person has released it for organisers to use on event
                    and tournament pages. That is a licence somebody grants,
                    and a licence is worthless unless it is recorded, so the
                    moment and the wording they agreed to are stored ON THE ROW.
                    An image with no `released_at` was never released, whatever
                    its kind says.

    `RELEASE_TERMS_VERSION` moves whenever the wording changes. Rows keep the
    version they were released under, because consent is to a specific sentence
    and not to a policy that can be edited afterwards.
    """

    KIND_PERSONAL = 'personal'
    KIND_ESPORTS = 'esports'
    KIND_CHOICES = [
        (KIND_PERSONAL, 'Personal'),
        (KIND_ESPORTS, 'Esports'),
    ]

    # Bump this when the release wording changes. The string is stored, not the
    # sentence, so the wording lives in one place and every row says which one.
    RELEASE_TERMS_VERSION = '2026-08-31'

    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    image = models.ImageField(upload_to=OpaqueName('gallery/'), null=True, blank=True)
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default=KIND_PERSONAL)
    caption = models.CharField(max_length=140, blank=True, default='')
    # When the person granted organisers use of this picture, and under which
    # wording. Null on a personal picture, and null is the only honest answer
    # for an esports one that somehow lost its consent.
    released_at = models.DateTimeField(null=True, blank=True)
    release_terms_version = models.CharField(max_length=32, blank=True, default='')
    date_added = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date_added']

    def __str__(self):
        return f"Gallery of {self.user.username}"

    @property
    def is_released(self):
        """Whether an organiser may use this. Both halves, always together."""
        return self.kind == self.KIND_ESPORTS and self.released_at is not None


class IPLocation(models.Model):
    """What a location provider said about one address, remembered.

    An address's city does not move, so asking again on every sign-in spends a
    third-party quota to learn the same thing. This makes the common path a
    local read: 50,000 requests a month is 50,000 DISTINCT addresses rather
    than 50,000 sign-ins, which is a different order of problem.

    A row saying "we asked and got nothing" is kept deliberately. Re-asking
    about an address the provider does not know, forever, is the same waste
    with none of the benefit.
    """

    ip = models.GenericIPAddressField(primary_key=True)
    country = models.CharField(max_length=120, blank=True, default='')
    city = models.CharField(max_length=120, blank=True, default='')
    # Which provider answered. Worth storing: when somebody asks why a profile
    # says what it says, "ipinfo, on 31 August" is an answer and "we looked it
    # up somehow" is not.
    source = models.CharField(max_length=20, blank=True, default='')
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return '%s -> %s, %s (%s)' % (self.ip, self.city or '?', self.country or '?',
                                      self.source or '?')


class VerificationToken(models.Model):
    user_email = models.EmailField(unique=True)
    token = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    # Proof that whoever is asking to set a new password actually read the code
    # we mailed. Minted when the code checks out, spent when the password
    # changes. Before this existed, /forgot-password/change-password/ took an
    # email address and a new password and nothing else, so anyone could take
    # over any account by naming it.
    reset_ticket = models.CharField(max_length=64, blank=True, default='')
    ticket_created_at = models.DateTimeField(null=True, blank=True)

    # Six digits is 1,000,000 guesses, and nginx rate limiting alone would let a
    # patient attacker walk it. Five wrong codes burns the token.
    attempts = models.PositiveSmallIntegerField(default=0)

    RESET_CODE_MINUTES = 15
    RESET_TICKET_MINUTES = 15
    MAX_ATTEMPTS = 5

    def is_valid(self, window_minutes=None):
        now = timezone.now()
        if window_minutes is None:
            # Read the setting directly - importing views_helpers here would be
            # a circular import, since that module imports this one.
            from django.conf import settings
            window_minutes = int(getattr(settings, 'SESSION_TOKEN_TIMEOUT_MINUTES', 60 * 24 * 14))
        return now - self.created_at < datetime.timedelta(minutes=window_minutes)

    def ticket_is_valid(self, ticket):
        """True only for the exact unspent ticket, inside its window."""
        import hmac
        if not ticket or not self.reset_ticket or not self.ticket_created_at:
            return False
        if not hmac.compare_digest(str(ticket), self.reset_ticket):
            return False
        return timezone.now() - self.ticket_created_at < datetime.timedelta(minutes=self.RESET_TICKET_MINUTES)


class LoginEvent(models.Model):
    """One row per successful sign-in.

    The Security page showed a fixed list of invented sign-ins - a MacBook, an
    iPad, addresses in Lagos and Abuja - on every account, which is worse than
    showing nothing: the whole point of that table is to let somebody spot a
    sign-in that was not theirs.

    Kept short on purpose. The last twenty per account is plenty for "does
    anything here look unfamiliar", and it keeps a table of addresses from
    growing forever.
    """

    KEEP_PER_USER = 20

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='login_events')
    ip = models.GenericIPAddressField(null=True, blank=True)
    city = models.CharField(max_length=120, blank=True, default='')
    country = models.CharField(max_length=120, blank=True, default='')
    user_agent = models.CharField(max_length=400, blank=True, default='')
    method = models.CharField(max_length=20, default='password')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)

    def __str__(self):
        return f'{self.user_id} @ {self.created_at:%Y-%m-%d %H:%M}'


class UserCommunity(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    is_gamer = models.BooleanField(default=False)
    is_anime_enth = models.BooleanField(default=False)


class Genres(models.Model):
    genre_id = models.AutoField(primary_key=True)
    genre_name = models.CharField(max_length=40)


class Games(models.Model):
    game_id = models.AutoField(primary_key=True)
    game_title = models.CharField(max_length=40, unique=True)
    description = models.TextField(null=True)
    logo = models.ImageField(upload_to=OpaqueName('game_logos/'), null=True, blank=True)  # Add the logo field
    # A game that is no longer run leaves the pickers without being deleted.
    # Deleting is not an option: tournaments point at it, and some of those FKs
    # cascade.
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'game_title']

    def __str__(self):
        return self.game_title


class Currency(models.Model):
    """A currency people read prices in, and what it is worth against the naira.

    V-ENT prices in naira because that is what Paystack settles and what a VENT
    COIN is worth. Somebody in Accra still thinks in cedis, and should not have
    to do arithmetic to find out what a ticket costs.

    The rate lives here rather than being fetched per page load: the platform
    runs itself, and a price that changes between the page and the checkout
    because a third party moved is worse than one a day stale.

    **Display only.** Money moves in naira. A converted figure tells somebody
    roughly what they are paying; it never bills them in another currency.
    """
    code = models.CharField(max_length=3, primary_key=True)  # ISO 4217
    name = models.CharField(max_length=60)
    symbol = models.CharField(max_length=8)
    rate_from_ngn = models.DecimalField(
        max_digits=18, decimal_places=8, default=1,
        help_text='How many of this currency one naira buys.')
    rate_updated = models.DateTimeField(default=timezone.now)
    # How many of this currency one US dollar buys, from the published feed.
    # The CBN only gives naira for a dollar, so every other currency is worked
    # out through it (vent_auth.rates.apply).
    per_usd = models.DecimalField(max_digits=18, decimal_places=8, null=True, blank=True)
    per_usd_at = models.DateTimeField(null=True, blank=True)
    # An admin typed this rate. It stays until they press "Follow the CBN
    # rate": without this, a typed rate would last until the next read.
    set_by_hand = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name_plural = 'Currencies'
        ordering = ['sort_order', 'code']

    def from_ngn(self, amount):
        """A naira amount in this currency. Rounded for reading, not for billing."""
        from decimal import Decimal, ROUND_HALF_UP

        if amount is None:
            return None
        converted = Decimal(amount) * Decimal(self.rate_from_ngn)
        return converted.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    def __str__(self):
        return self.code


class DollarRate(models.Model):
    """What one US dollar cost in naira on a day, as its source printed it.

    Written and read only by `vent_auth.rates`. One row per CBN business day,
    and one row for the published feed, used only until the CBN has been read.
    The admin's margin is not in here: these are the source's own figures.
    """
    SOURCES = [('cbn', 'Central Bank of Nigeria'), ('feed', 'Published feed')]

    source = models.CharField(max_length=8, choices=SOURCES)
    day = models.DateField()
    naira = models.DecimalField(max_digits=12, decimal_places=4)
    first_seen = models.DateTimeField(default=timezone.now)
    # The last read that still said this figure.
    checked_at = models.DateTimeField(default=timezone.now)
    # Admins are told once when this day has been in use too long, or is being
    # held back because it jumped.
    warned_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-day']
        constraints = [models.UniqueConstraint(fields=['source', 'day'], name='one_dollar_rate_a_day')]

    def __str__(self):
        return '%s %s %s' % (self.source, self.day, self.naira)


class GameSeries(models.Model):
    """One edition of a game: EA FC 25, CODM Season 4, Street Fighter 6.

    Annual titles were being added as whole new games, so nothing tied this
    year's EA FC to last year's. An organiser picks the game, then the edition.
    """
    series_id = models.AutoField(primary_key=True)
    game = models.ForeignKey(Games, on_delete=models.CASCADE, related_name='series')
    name = models.CharField(max_length=60)
    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    release_year = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name_plural = 'Game series'
        ordering = ['sort_order', '-release_year', 'name']
        # Two editions of the SAME game cannot share a name. Two different games
        # can both have a "2025", which is why this is not unique on its own.
        unique_together = ('game', 'name')

    def save(self, *args, **kwargs):
        from vent_auth.slugs import sync_slug

        changed = sync_slug(
            self, '%s %s' % (self.game.game_title if self.game_id else '', self.name),
            entity_type='game_series', id_attr='series_id',
        )
        if changed and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)

    def __str__(self):
        return '%s %s' % (self.game.game_title, self.name)


class GameMode(models.Model):
    """A way a game is played: Battle Royale, Clash Squad, 5v5 Bomb, Ultimate Team.

    The wizard had a Game Mode select fed by a fixed list, so it offered Free
    Fire's modes to somebody running EA FC. A mode belongs to a game, and to an
    edition where the edition changed it - Clash Squad is Free Fire's, Ultimate
    Team is EA FC's, and neither should appear under the other.

    `default_format` and `default_placement_table` are what this mode is
    normally run as, so picking Battle Royale pre-selects points scoring with
    the right placement table instead of leaving an organiser to work it out.
    They are defaults, not constraints: an organiser can still choose otherwise.
    """

    mode_id = models.AutoField(primary_key=True)
    game = models.ForeignKey(Games, on_delete=models.CASCADE, related_name='modes')
    # Null means it applies to every edition of the game, which is the usual case.
    series = models.ForeignKey(
        GameSeries, on_delete=models.CASCADE, null=True, blank=True,
        related_name='modes',
    )
    name = models.CharField(max_length=60)
    description = models.CharField(max_length=200, blank=True, default='')

    # How many a side, when the mode fixes it. 0 means the organiser decides.
    team_size = models.PositiveIntegerField(default=0)

    default_format = models.CharField(max_length=40, blank=True, default='')
    default_placement_table = models.CharField(max_length=40, blank=True, default='')

    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name']
        # The same game cannot have two modes with one name IN THE SAME EDITION.
        # The edition is part of the key because the class above says a mode
        # belongs to a game and to an edition where the edition changed it, and
        # without it that is not expressible: a global "Battle Royale" and a
        # 2026-specific one with a different team size could not both exist.
        # Two games can both have a "Ranked", which is why game is in the key
        # and name is not unique on its own.
        unique_together = ('game', 'series', 'name')

    def __str__(self):
        return f'{self.game.game_title}: {self.name}'


class Achievement(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(null=True)
    logo = models.ImageField(upload_to=OpaqueName('achievements/'), blank=True, null=True)  # Updated folder name
    awarded_to = models.ManyToManyField(Users, related_name="achievements", blank=True)

    def __str__(self):
        return self.name


class UserGameStats(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE)  # Changed to custom Users model
    game = models.ForeignKey(Games, on_delete=models.CASCADE)  # Fixed Games reference
    kills = models.IntegerField(default=0)

    def __str__(self):
        return f"{self.user.username} - {self.game.game_title} ({self.kills} kills)"

    def add_kills(self, kill_count):
        self.kills += kill_count
        self.save()
        self.check_for_achievement()  # Renamed method

    def check_for_achievement(self):
        if self.kills >= 100:
            achievement, created = Achievement.objects.get_or_create(
                name="100 Kills", 
                description="Achieved 100 kills in total",
                defaults={'logo': 'path/to/logo.png'}
            )
            self.user.achievements.add(achievement)


class UserGenre(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    genre = models.ForeignKey(Genres, on_delete=models.CASCADE)


class FavoriteGames(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    game = models.ForeignKey(Games, on_delete=models.CASCADE)

    # The editor has asked for both of these since it was built, and the model
    # held neither, so every save dropped them and the panel came back blank.
    gamertag = models.CharField(max_length=64, blank=True, default='')
    is_main = models.BooleanField(default=False)


class PlatformAccount(models.Model):
    """A player's handle on an external platform: PSN, Steam, Discord, others.

    Distinct from GameAccount, which is a handle for one game. The Gaming
    Accounts panel posted to /auth/update-gaming-accounts/, an endpoint that did
    not exist, so nothing a person typed there had ever been stored.

    `verified` stays False for anything typed by hand. It is reserved for a
    handle confirmed by the platform itself - Discord and Steam can do that, and
    most of the others have no public way to.
    """

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='platform_accounts')
    platform = models.CharField(max_length=32)
    display_name = models.CharField(max_length=64, blank=True, default='')
    gamertag = models.CharField(max_length=64, blank=True, default='')

    #: The platform's OWN id for this account. Discord calls it a snowflake;
    #: Steam calls it a steamid.
    #:
    #: Stored because a handle is not an identity. Discord lets anybody rename
    #: themselves, and the name they had yesterday can be taken by somebody
    #: else tomorrow, so a handle can neither address a direct message nor
    #: recognise a returning person at sign-in. The id does both and never
    #: changes.
    #:
    #: Blank on rows linked before this field existed. Nothing may assume it is
    #: present: a DM is skipped rather than misdelivered, and sign-in falls
    #: back to refusing rather than guessing.
    provider_user_id = models.CharField(max_length=64, blank=True, default='',
                                        db_index=True)

    #: The account's own picture, as the platform serves it (Discord's CDN,
    #: Steam's). CEO, 8 October 2026 (inbox 417): "You shouldn't as a user
    #: have to input your usernames or id for discord or steams, it should
    #: show once you connect." The name and the face both come from the
    #: platform; blank when it has none or would not say.
    avatar_url = models.CharField(max_length=400, blank=True, default='')

    #: Whether this person wants V-ENT to send them a direct message on
    #: Discord. Off until they say so: an unasked-for DM from a platform is
    #: the fastest way to be blocked.
    dm_enabled = models.BooleanField(default=False)

    #: Why the last DM did not arrive, so a person can be told rather than
    #: left wondering. Discord refuses a DM when the two of you share no
    #: server and when the recipient has DMs closed, and neither is a fault
    #: worth retrying for ever.
    dm_error = models.CharField(max_length=200, blank=True, default='')
    dm_last_sent_at = models.DateTimeField(null=True, blank=True)

    connected = models.BooleanField(default=False)
    verified = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('user', 'platform')

    def __str__(self):
        return f'{self.user_id}:{self.platform}' 


class Teams(models.Model):
    team_id = models.AutoField(primary_key=True)
    team_name = models.CharField(unique=True, max_length=60)
    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    # A team may be fielded by an organization (org profiles list their rosters).
    organization = models.ForeignKey(
        'Organization', on_delete=models.SET_NULL, null=True, blank=True, related_name='teams',
    )
    team_logo = models.ImageField(upload_to=OpaqueName('teams_logos/'), null=True, blank=True)
    team_banner = models.ImageField(upload_to=OpaqueName('teams_banners/'), null=True, blank=True)
    
    game = models.ForeignKey(
        Games,
        on_delete=models.CASCADE,
        related_name='vent_auth_teams'
    )

    # Blank, not a sentence about a person. This defaulted to "Passionate gamer
    # with a sharp eye for detail...", so every team created without a
    # description introduced itself with somebody's profile bio.
    description = models.TextField(blank=True, default='')
    allow_membership_requests = models.BooleanField(default=True)
    creation_date = models.DateField(default=timezone.now)

    team_creator = models.ForeignKey(
        Users,
        on_delete=models.CASCADE,
        related_name='vent_auth_created_teams'
    )
    team_owner = models.ForeignKey(
        Users,
        on_delete=models.CASCADE,
        related_name='vent_auth_owned_teams'
    )

    penalty_points = models.IntegerField(default=0)
    number_of_members = models.IntegerField(default=0)

    # Membership-settings columns (teams-consolidation-contract Part A).
    max_members = models.PositiveIntegerField(null=True, blank=True)
    password_protected = models.BooleanField(default=False)
    join_password = models.CharField(max_length=128, null=True, blank=True)  # hashed via make_password

    def __str__(self):
        return self.team_name

    def save(self, *args, **kwargs):
        # The slug follows the name. Whatever it replaces is kept in SlugHistory
        # and redirects here, so a renamed team keeps every link ever shared.
        from vent_auth.slugs import sync_slug

        changed = sync_slug(
            self, self.team_name, entity_type='team', id_attr='team_id',
        )
        # A caller that named its fields (edit_team does) would otherwise
        # compute the new slug and never write it, which is the whole rename path.
        if changed and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)


class TeamProfile(models.Model):
    team_profile_id = models.AutoField(primary_key=True)
    team = models.OneToOneField(Teams, on_delete=models.CASCADE)
    matches = models.IntegerField(default=0)
    tournament_played = models.IntegerField(default=0)
    country = models.CharField(max_length=40, null=True, blank=True)
    facebook_link = models.URLField(null=True, blank=True)
    twitter_link = models.URLField(null=True, blank=True)
    instagram_link = models.URLField(null=True, blank=True)
    youtube_link = models.URLField(null=True, blank=True)
    twitch_link = models.URLField(null=True, blank=True)
    kick_link = models.URLField(null=True, blank=True)

    def __str__(self):
        return f"Profile of {self.team.team_name}"


class TeamMembers(models.Model):
    ROLE_CHOICES = [
        ('owner', 'Owner'),
        ('captain', 'Captain'),
        ('vice_captain', 'Vice Captain'),
        ('member', 'Member'),
        ('coach', 'Coach'),
        ('manager', 'Manager'),
        ('analyst', 'Analyst'),
    ]
    team_member_id = models.AutoField(primary_key=True)
    team = models.ForeignKey(Teams, on_delete=models.CASCADE)
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='member')
    is_captain = models.BooleanField(default=False)
    join_date = models.DateField(default=timezone.now)


class TeamJoinRequest(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('accepted', 'Accepted'),
        ('rejected', 'Rejected'),
    ]
    team = models.ForeignKey(Teams, on_delete=models.CASCADE, related_name='join_requests')
    applicant = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='team_join_requests')
    message = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"JoinRequest {self.applicant_id}→{self.team_id} ({self.status})"


class GameAccount(models.Model):
    game_account_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(Users, on_delete=models.CASCADE)
    game = models.ForeignKey(Games, on_delete=models.CASCADE)
    game_username = models.CharField(max_length=20)


class Organization(PremiumMixin):
    """An esports organization: a brand that fields teams and runs tournaments.

    The model was four columns (id, name, creator, owner) while the UI expected a
    full profile - identity, stats, verification. The rest of it lives here now.
    """

    # What KIND of organisation this is.
    #
    # CEO, 7 September 2026: "not all orgs will be esports orgs or event orgs,
    # can just be for teams. so lets manage accordingly."
    #
    # Every organisation was assumed to run tournaments and sell tickets, so a
    # club that exists only to field a squad was asked about ticketing, prize
    # pools and event consoles it will never use. The type does not RESTRICT
    # anything - an org that changes what it does changes its type - it decides
    # what the console leads with and what it stops asking about.
    #
    # `mixed` is the honest default for everything created before this existed:
    # claiming to know is worse than saying it has not been said.
    #: A place people play at: consoles or PCs, a desk, a room. Tournaments can
    #: be played there, and its people then set the stations (inbox 753).
    GAME_HOUSE = 'game_house'

    TYPE_CHOICES = [
        ('team', 'Team or club'),
        ('esports', 'Esports organisation'),
        ('events', 'Event organiser'),
        (GAME_HOUSE, 'Game house'),
        ('brand', 'Brand or sponsor'),
        ('community', 'Community or fan group'),
        ('mixed', 'A bit of everything'),
    ]

    # Which parts of the platform each type actually uses. Read by the API so
    # the console and the frontend agree without either one holding a second
    # copy of this table - the two-sources-of-truth fault this codebase keeps
    # producing.
    # `hosting`: tournaments run by somebody else can be played here.
    CAPABILITIES_BY_TYPE = {
        'team':      {'teams': True,  'tournaments': True,  'events': False, 'ticketing': False, 'vendors': False},
        'esports':   {'teams': True,  'tournaments': True,  'events': True,  'ticketing': True,  'vendors': False},
        'events':    {'teams': False, 'tournaments': True,  'events': True,  'ticketing': True,  'vendors': True},
        GAME_HOUSE:  {'teams': True,  'tournaments': True,  'events': True,  'ticketing': True,  'vendors': True},
        'brand':     {'teams': False, 'tournaments': False, 'events': True,  'ticketing': True,  'vendors': True},
        'community': {'teams': True,  'tournaments': True,  'events': True,  'ticketing': False, 'vendors': False},
        'mixed':     {'teams': True,  'tournaments': True,  'events': True,  'ticketing': True,  'vendors': True},
    }

    org_id = models.AutoField(primary_key=True)
    org_name = models.CharField(max_length=148, unique=True)
    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    org_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default='mixed')
    org_creator = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='created_organizations')
    org_owner = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='owned_organizations')

    def capabilities(self):
        """What this organisation actually does, from its type.

        A dict rather than a list so the frontend can ask a direct question -
        `capabilities.ticketing` - instead of searching an array, which is the
        shape that ends up written two different ways on two screens.
        """
        return {**self.CAPABILITIES_BY_TYPE.get(
            self.org_type, self.CAPABILITIES_BY_TYPE['mixed']),
            'hosting': self.org_type == self.GAME_HOUSE}

    def change_type(self, wanted, user):
        """Set what kind of organisation this is. The one way it changes: one that
        stops being a game house hosts nothing any more. False for no such type."""
        if wanted not in dict(self.TYPE_CHOICES):
            return False
        with transaction.atomic():
            # Locked, so a tournament cannot be added while the type changes.
            was = Organization.objects.select_for_update().get(pk=self.pk).org_type
            self.org_type = wanted
            if wanted != was:
                self.save(update_fields=['org_type'])
                if was == self.GAME_HOUSE:
                    from vent_tournament import houses
                    houses.end_for(self, user)
        return True

    # Identity
    tag = models.CharField(max_length=12, blank=True, default='')        # e.g. VEC
    bio = models.CharField(max_length=280, blank=True, default='')
    mission = models.TextField(blank=True, default='')
    focus = models.CharField(max_length=120, blank=True, default='')     # e.g. "Free Fire · FIFA"
    location = models.CharField(max_length=120, blank=True, default='')
    region = models.CharField(max_length=60, blank=True, default='')
    contact_email = models.EmailField(blank=True, default='')
    founded = models.DateField(null=True, blank=True)
    logo = models.ImageField(upload_to=OpaqueName('org_logos/'), null=True, blank=True)
    banner = models.ImageField(upload_to=OpaqueName('org_banners/'), null=True, blank=True)
    social_links = models.JSONField(default=dict, blank=True)

    # Trust
    verified = models.BooleanField(default=False)
    verification_requested = models.BooleanField(default=False)
    verification_note = models.TextField(blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True, null=True)

    class Meta:
        ordering = ['org_name']

    def __str__(self):
        return self.org_name

    def save(self, *args, **kwargs):
        # Addresses carry the name, and every name it has had keeps working.
        from vent_auth.slugs import sync_slug

        changed = sync_slug(
            self, self.org_name, entity_type='organization', id_attr='org_id',
        )
        if changed and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)
class OrgMember(models.Model):
    """Somebody in an organisation, and what they are allowed to run in it.

    CEO, 31 August 2026: "I should be able to invite people and give them
    different roles to manage different things."

    So role decides how far somebody reaches, and for a manager, `scopes`
    decides which parts of the organisation they reach into:

    - **owner**    the organisation is theirs. Exactly one. Appoints admins,
                   cannot be removed, and holds every scope.
    - **admin**    everything except appointing another admin: edits the
                   profile, invites and removes people below them, runs every
                   area.
    - **manager**  runs only the areas named in `scopes` - any of teams,
                   events, tournaments, clubs. A tournament manager who cannot
                   touch the shop is the whole point of the role.
    - **member**   represents the organisation and runs nothing.

    Scopes are stored rather than derived, because "which areas" is a decision
    the owner makes per person and there is no rule that recovers it.
    """

    ROLE_OWNER = 'owner'
    ROLE_ADMIN = 'admin'
    ROLE_MANAGER = 'manager'
    ROLE_MEMBER = 'member'
    ROLE_CHOICES = [
        (ROLE_OWNER, 'Owner'),
        (ROLE_ADMIN, 'Admin'),
        (ROLE_MANAGER, 'Manager'),
        (ROLE_MEMBER, 'Member'),
    ]
    RANK = {ROLE_MEMBER: 0, ROLE_MANAGER: 1, ROLE_ADMIN: 2, ROLE_OWNER: 3}

    # The things an organisation holds. Adding another means adding it here
    # and nowhere else: every check reads this list.
    SCOPE_TEAMS = 'teams'
    SCOPE_EVENTS = 'events'
    SCOPE_TOURNAMENTS = 'tournaments'
    SCOPE_CLUBS = 'clubs'
    # The organisation's MONEY, which is its own scope and not a corner of any
    # of the other four. A tournaments manager runs brackets and a teams
    # manager fields rosters; neither of them is thereby entitled to empty the
    # wallet, and the wallet is the one thing here that cannot be undone by
    # editing a row back. It is granted deliberately or not at all.
    SCOPE_FINANCE = 'finance'
    ALL_SCOPES = [SCOPE_TEAMS, SCOPE_EVENTS, SCOPE_TOURNAMENTS, SCOPE_CLUBS,
                  SCOPE_FINANCE]

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='members')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='org_memberships')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='member')
    scopes = models.JSONField(default=list, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('org', 'user')
        ordering = ['role', 'joined_at']

    def __str__(self):
        return f"{self.user_id}@{self.org_id} ({self.role})"

    @property
    def rank(self):
        return self.RANK.get(self.role, 0)

    def outranks(self, other):
        """Whether this member may act on `other`. Equal rank is not enough:
        two admins that can demote each other leaves an organisation with no
        management, decided by whoever pressed first."""
        return other is not None and self.rank > other.rank

    @property
    def areas(self):
        """Which parts of the organisation this person may run."""
        if self.rank >= self.RANK[self.ROLE_ADMIN]:
            return list(self.ALL_SCOPES)
        if self.role == self.ROLE_MANAGER:
            return [s for s in (self.scopes or []) if s in self.ALL_SCOPES]
        return []

    def may_run(self, area):
        return area in self.areas


class OrgInvite(models.Model):
    """An invitation to join an organisation with a role already chosen.

    An invite names the role and the areas up front, so accepting is one press
    rather than a request that somebody then has to grade. It is addressed to a
    V-ENT account: an organisation invites a player it can already see, and an
    invite to an email address nobody has claimed is a signup funnel rather
    than a membership.

    It carries an opaque token rather than its primary key, because an
    invitation identifier that can be guessed by counting is an invitation
    anybody can accept.
    """

    STATUS_PENDING = 'pending'
    STATUS_ACCEPTED = 'accepted'
    STATUS_DECLINED = 'declined'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_DECLINED, 'Declined'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='invites')
    # NULL until somebody with this email has an account.
    #
    # CEO, 7 September 2026: "you should be able to type in peoples emails and
    # it shows users or just even people who dont have accounts and they
    # receive invites to the website and to the org." An organiser knows the
    # caterer's email address, not their V-ENT username, and being told to find
    # that out first is how the invite never gets sent.
    user = models.ForeignKey(Users, on_delete=models.CASCADE, null=True,
                             blank=True, related_name='org_invites')
    # Who it was addressed to. Always set, even when `user` is, so an invite
    # can be found by the address it was sent to whatever happens to the
    # account afterwards.
    email = models.EmailField(blank=True, default='', db_index=True)
    invited_by = models.ForeignKey(
        Users, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='org_invites_sent')
    role = models.CharField(max_length=20, choices=OrgMember.ROLE_CHOICES, default='member')
    scopes = models.JSONField(default=list, blank=True)
    message = models.CharField(max_length=280, blank=True, default='')
    token = models.CharField(max_length=32, unique=True, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"invite {self.token} -> {self.user_id}@{self.org_id}"

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = 'oi_' + uuid.uuid4().hex[:20]
        super().save(*args, **kwargs)


class RoleInvite(models.Model):
    """A role on ONE event or ONE tournament, offered to an email address.

    CEO, 13 October 2026 (inbox 455): "when trying to add someone to help you
    manage an even or a tournament or organization, even if the person does
    not have an account they should be able to get the mail in their email and
    then, they can create an account using the link in their mail and still
    accept the invite."

    `EventManager` and `TournamentStaff` name a user, because every permission
    check reads them; somebody with no account had nowhere to be written, so
    the event door emailed "join V-ENT" and told the organiser to add them
    again afterwards, and the tournament door refused an email outright. This
    is the offer that waits for them: `invites.claim_pending` attaches it when
    they sign up with that address, and accepting it writes the real row. An
    organisation's own invite (`OrgInvite`) already worked this way.

    A person who already has an account is still added at once, as before.
    """

    KIND_EVENT = 'event'
    KIND_TOURNAMENT = 'tournament'
    # A seat in the admin console, offered by email to somebody who may not
    # have an account yet (inbox 626). No event or tournament: `role` carries
    # the console role (Users.ADMIN_ROLE_CHOICES).
    KIND_ADMIN = 'admin'
    KINDS = [(KIND_EVENT, 'Event'), (KIND_TOURNAMENT, 'Tournament'), (KIND_ADMIN, 'Admin console')]
    # 'staff' is a helper on a tournament, with `scopes` naming what they run
    # (vent_tournament.access.PERMISSIONS, P7). 'scorekeeper' is how a
    # tournament invitation was written before 17 October 2026 and grants
    # results only.
    ROLES = [('manager', 'Manager'), ('door', 'Door staff'), ('scorekeeper', 'Scorekeeper'),
             ('staff', 'Tournament staff')] + list(Users.ADMIN_ROLE_CHOICES)

    STATUS_PENDING = 'pending'
    STATUS_ACCEPTED = 'accepted'
    STATUS_DECLINED = 'declined'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = OrgInvite.STATUS_CHOICES

    kind = models.CharField(max_length=12, choices=KINDS)
    event = models.ForeignKey('vent_event.Event', on_delete=models.CASCADE, null=True,
                              blank=True, related_name='role_invites')
    tournament = models.ForeignKey('vent_tournament.Tournament', on_delete=models.CASCADE,
                                   null=True, blank=True, related_name='role_invites')
    role = models.CharField(max_length=32, choices=ROLES)
    # For a tournament: the permissions the helper will hold once they accept.
    scopes = models.JSONField(default=list, blank=True)
    email = models.EmailField(db_index=True)
    # NULL until somebody with this email has an account.
    user = models.ForeignKey(Users, on_delete=models.CASCADE, null=True, blank=True,
                             related_name='role_invites')
    invited_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='role_invites_sent')
    token = models.CharField(max_length=32, unique=True, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"role invite {self.token} {self.role} -> {self.email}"

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = 'ri_' + uuid.uuid4().hex[:20]
        super().save(*args, **kwargs)

    @property
    def target(self):
        if self.kind == self.KIND_ADMIN:
            return None
        return self.event if self.kind == self.KIND_EVENT else self.tournament


class OrgJoinRequest(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('accepted', 'Accepted'),
        ('rejected', 'Rejected'),
    ]

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='join_requests')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='org_join_requests')
    message = models.CharField(max_length=280, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class OrgFollower(models.Model):
    """Somebody following an organisation.

    Kept as the organisation's own table because it holds real rows and every
    organisation screen reads it. `Follow` below is the general form, for
    teams and people, and the two are reconciled by `follower_count()` rather
    than by having organisations in both - which would be the same concept in
    two tables, and this codebase has unpicked that migration once already.
    """

    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name='followers')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='followed_orgs')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('org', 'user')


class Follow(models.Model):
    """One person following a team or another person.

    CEO, 7 September 2026: "org owners should also be able to see their
    followers, same for teams and users and info on like how many."

    Organisations already had `OrgFollower`. Teams and people had nothing at
    all - no table, no endpoint, no count - so "same for teams and users" is
    the whole of this model.

    ONE table for both rather than `TeamFollower` and `UserFollower`, because
    following is one concept and two tables of it drift: the day somebody adds
    a mute, or a notification preference, or a blocked flag, they add it to
    one. `Teams` was defined twice in this codebase and it took a migration to
    unpick; this is that lesson applied before rather than after.
    """

    KIND_CHOICES = [
        ('team', 'Team'),
        ('user', 'Person'),
    ]

    id = models.AutoField(primary_key=True)
    follower = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='follows')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # The primary key of the thing being followed. Not a ForeignKey because it
    # points at two different tables; the pair (kind, target_id) is the address.
    target_id = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Following twice is not a thing somebody can mean, and without this a
        # double tap on a slow connection makes two rows and a count of two.
        unique_together = ('follower', 'kind', 'target_id')
        indexes = [
            models.Index(fields=['kind', 'target_id']),
        ]

    def __str__(self):
        return f'{self.follower_id} follows {self.kind}:{self.target_id}'


def follower_count(kind, target_id):
    """How many people follow this thing, whatever kind of thing it is.

    One function so a count is computed the same way everywhere. Organisations
    read their own table; teams and people read `Follow`. Callers do not need
    to know which, and that is the point: the day organisations move into
    `Follow`, this is the only place that changes.
    """
    if kind == 'org':
        return OrgFollower.objects.filter(org_id=target_id).count()
    return Follow.objects.filter(kind=kind, target_id=target_id).count()


def is_following(viewer, kind, target_id):
    """Whether this viewer follows it. False for a signed-out visitor.

    Never `viewer and ...` returning None: a screen reading this puts it
    straight into `is_following` on the payload, and None there is a third
    state nothing on the frontend handles.
    """
    if viewer is None or not getattr(viewer, 'pk', None):
        return False
    if kind == 'org':
        return OrgFollower.objects.filter(org_id=target_id, user=viewer).exists()
    return Follow.objects.filter(follower=viewer, kind=kind,
                                 target_id=target_id).exists()


class UserWallet(models.Model):
    user_wallet_id = models.CharField(primary_key=True, max_length=10)
    user = models.OneToOneField(Users, on_delete=models.CASCADE, related_name='wallet')
    #: DECIMAL(14, 2): hundredths of a coin since 30 September 2026. See coins.py.
    wallet_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    pin_hash = models.CharField(max_length=128, blank=True, null=True)  # hashed 4-digit PIN via make_password
    #: Wrong PINs in a row, and until when the wallet refuses every PIN.
    #: Owner rule R58/R59, 17 September 2026: five wrong tries lock it for
    #: fifteen minutes. Counted in the row rather than a cache so a restart
    #: does not hand an attacker a fresh five. See `wallets.check_pin`.
    pin_failures = models.PositiveSmallIntegerField(default=0)
    pin_locked_until = models.DateTimeField(null=True, blank=True)
    kyc_verified = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user.username}'s Wallet"


class TeamWallet(models.Model):
    """A team's own money, for entry fees, prizes and paying its players.

    CEO, 7 September 2026: "Teams should have their own wallets and
    organizations should also have their own wallets."

    `pin_hash` sits beside the old integer `team_wallet_pin`, which is left in
    place and unused so nothing that still reads it breaks. A PIN stored as the
    integer 1234 is not a PIN, and these wallets held nothing until today,
    which is why the moment to fix it is before they hold anything.
    """
    team_wallet_id = models.CharField(primary_key=True, max_length=10)
    team = models.OneToOneField(Teams, on_delete=models.CASCADE, related_name='wallet')
    #: DECIMAL(14, 2): hundredths of a coin since 30 September 2026. See coins.py.
    wallet_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    #: Legacy, unused. See the note above.
    team_wallet_pin = models.IntegerField(null=True, blank=True)
    pin_hash = models.CharField(max_length=128, null=True, blank=True)
    #: Wrong PINs in a row, and until when the wallet refuses every PIN.
    #: Owner rule R58/R59, 17 September 2026: five wrong tries lock it for
    #: fifteen minutes. Counted in the row rather than a cache so a restart
    #: does not hand an attacker a fresh five. See `wallets.check_pin`.
    pin_failures = models.PositiveSmallIntegerField(default=0)
    pin_locked_until = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return '%s wallet (%s VC)' % (self.team.team_name, self.wallet_balance)


class OrgWallet(models.Model):
    """An organisation's money, for the events and tournaments it runs.

    Same shape as `TeamWallet`, and the same note about the PIN.
    """
    org_wallet_id = models.CharField(primary_key=True, max_length=10)
    org = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name='wallet')
    #: DECIMAL(14, 2): hundredths of a coin since 30 September 2026. See coins.py.
    wallet_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    #: Legacy, unused. See TeamWallet.
    org_wallet_pin = models.IntegerField(null=True, blank=True)
    pin_hash = models.CharField(max_length=128, null=True, blank=True)
    #: Wrong PINs in a row, and until when the wallet refuses every PIN.
    #: Owner rule R58/R59, 17 September 2026: five wrong tries lock it for
    #: fifteen minutes. Counted in the row rather than a cache so a restart
    #: does not hand an attacker a fresh five. See `wallets.check_pin`.
    pin_failures = models.PositiveSmallIntegerField(default=0)
    pin_locked_until = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return '%s wallet (%s VC)' % (self.org.org_name, self.wallet_balance)


class SocialLink(models.Model):
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='social_links')
    title = models.CharField(max_length=100)  # e.g., "Facebook", "Instagram"
    url = models.URLField(max_length=200)

    def __str__(self):
        return f"{self.title}: {self.url}"
    

class Waitlist(models.Model):
    email = models.EmailField(unique=True)
    is_notified = models.BooleanField(default=False)
    join_date = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.email


class WaitlistReservation(models.Model):
    """Somebody who signed up before launch, imported from the waitlist site.

    The waitlist ran on its own site and its own database, and it never captured
    a password - the join endpoint passed `password_hash: null` for every one of
    the 102 rows. So there are no credentials to migrate and nobody can "log in
    with what they saved". What they actually reserved is a **username**.

    Claiming converts that reservation into a real account. The token mailed to
    them proves they control the address, so no separate verification step is
    needed; they pick a password and the handle they chose is waiting.

    The row is kept here rather than read from the waitlist database at request
    time, so the platform never depends on the marketing site being up to let
    somebody sign in.
    """
    email = models.EmailField(unique=True)
    username = models.CharField(max_length=128, null=True, blank=True)
    display_name = models.CharField(max_length=148, blank=True)
    game = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True)
    position = models.IntegerField(default=0)
    referral_code = models.CharField(max_length=32, blank=True)
    boost_count = models.IntegerField(default=0)
    email_verified = models.BooleanField(default=False)
    # waitlist_entries.id on the waitlist site, so a re-import updates rather
    # than duplicates and the two sides stay traceable to each other.
    source_id = models.BigIntegerField(null=True, blank=True)

    claim_token = models.CharField(max_length=64, unique=True, null=True, blank=True)
    claim_sent_at = models.DateTimeField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_user = models.ForeignKey(
        'Users', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='waitlist_reservation')
    # After this, the reserved username goes back into the open pool. Without a
    # deadline a name someone reserved and abandoned is burned forever.
    hold_expires_at = models.DateTimeField(null=True, blank=True)
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position']

    def __str__(self):
        return f"{self.username or self.email} (#{self.position})"

    @property
    def is_claimed(self):
        return self.claimed_at is not None

    def holds_username(self):
        """True while this reservation still blocks the handle from open signup."""
        if self.is_claimed or not self.username:
            return False
        if self.hold_expires_at is None:
            return True
        return timezone.now() < self.hold_expires_at


# ---------------------------------------------------------------------------
# Wallet - extended models
# ---------------------------------------------------------------------------

class Transaction(models.Model):
    TYPE_CHOICES = [
        ('top_up', 'Top Up'),
        ('deduction', 'Deduction'),
        ('prize', 'Prize'),
        ('send', 'Send'),
        ('receive', 'Receive'),
        ('withdrawal', 'Withdrawal'),
        ('refund', 'Refund'),
        # Money moving between two V-ENT wallets. Not a `send`, which means
        # money leaving for somebody else: calling both the same makes a
        # statement impossible to read.
        ('transfer', 'Transfer'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
        ('cancelled', 'Cancelled'),
    ]

    # A transaction belongs to exactly ONE of three wallets.
    #
    # Nullable columns beside the original rather than a rewrite: every row
    # written before today keeps its `wallet`, every query that filters on it
    # keeps working, and nothing has to be migrated. The constraint below is
    # what stops this becoming three half-filled columns.
    wallet = models.ForeignKey(
        UserWallet, related_name='transactions', on_delete=CASCADE_IN_ORDER,
        null=True, blank=True,
    )
    team_wallet = models.ForeignKey(
        'TeamWallet', related_name='transactions', on_delete=CASCADE_IN_ORDER,
        null=True, blank=True,
    )
    org_wallet = models.ForeignKey(
        'OrgWallet', related_name='transactions', on_delete=CASCADE_IN_ORDER,
        null=True, blank=True,
    )
    type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    # Positive for credits (top_up, prize, receive, refund), negative for debits.
    # Hundredths of a coin since 30 September 2026, see coins.py.
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    description = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    # Paystack reference. Unique so a single payment reference can credit the
    # wallet at most once (idempotency backstop for topup verify + webhook).
    # NULL (not '') for transactions with no gateway reference - MySQL permits
    # many NULLs under a unique index but not many empty strings.
    reference = models.CharField(
        max_length=255, blank=True, null=True, default=None, unique=True
    )  # Paystack reference
    # Lazy string reference avoids circular import with vent_tournament
    tournament = models.ForeignKey(
        'vent_tournament.Tournament',
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name='transactions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Exactly one owner. Without this the three nullable columns are
            # three chances to write a transaction that belongs to nobody, or
            # to two wallets at once, and either one makes a balance summed
            # from lines wrong in a way nothing would notice.
            models.CheckConstraint(
                name='transaction_has_exactly_one_wallet',
                check=(
                    models.Q(wallet__isnull=False, team_wallet__isnull=True,
                             org_wallet__isnull=True)
                    | models.Q(wallet__isnull=True, team_wallet__isnull=False,
                               org_wallet__isnull=True)
                    | models.Q(wallet__isnull=True, team_wallet__isnull=True,
                               org_wallet__isnull=False)
                ),
            ),
        ]

    @property
    def owner_name(self):
        """Whose statement this line is on, whichever kind of wallet it is."""
        if self.wallet_id:
            return self.wallet.user.username
        if self.team_wallet_id:
            return self.team_wallet.team.team_name
        if self.org_wallet_id:
            return self.org_wallet.org.org_name
        return '?'

    def __str__(self):
        return f"{self.type} {self.amount} - {self.owner_name}"


class WithdrawalRequest(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('processing', 'Processing'),
        ('completed', 'Completed'),
    ]

    #: How the money leaves. `bank` is naira through the payout queue that has
    #: always been here; `usdt` is a crypto payout to an address the account
    #: owner has proved. ONE queue, one approval and one hold for both, because
    #: a second payout table would be a second place a balance is debited and
    #: the two would eventually disagree about what has been paid.
    METHOD_BANK = 'bank'
    METHOD_USDT = 'usdt'
    METHOD_CHOICES = [(METHOD_BANK, 'Bank transfer'), (METHOD_USDT, 'USDT')]

    wallet = models.ForeignKey(
        UserWallet, on_delete=models.CASCADE, related_name='withdrawals'
    )
    amount = models.IntegerField()  # in VENT COINS
    method = models.CharField(max_length=10, choices=METHOD_CHOICES,
                              default=METHOD_BANK)
    # Blank for a USDT payout. They were required columns when a bank was the
    # only destination; making them optional rather than adding a second model
    # is what keeps one queue.
    bank_name = models.CharField(max_length=100, blank=True, default='')
    account_number = models.CharField(max_length=20, blank=True, default='')
    account_name = models.CharField(max_length=100, blank=True, default='')

    #: The proved address, for a USDT payout. PROTECT rather than CASCADE: a
    #: person removing an address must not take the record of where a past
    #: payout went with it, and where money went is the part an auditor asks
    #: about.
    payout_address = models.ForeignKey(
        'PayoutAddress', null=True, blank=True, on_delete=models.PROTECT,
        related_name='withdrawals')

    #: What the sending rail called it: a bank reference, or a chain
    #: transaction hash. Written when the money actually leaves, which is a
    #: step a person does today. Without it, "did this get paid" is somebody's
    #: memory rather than a lookup.
    payout_reference = models.CharField(max_length=120, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    admin_note = models.TextField(blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    # What the platform keeps of this payout, in naira, stamped at the moment
    # it was asked for. The coins leave the wallet in full (`amount`); the
    # fee comes off the naira the bank receives, so `payout_ngn` is what an
    # admin sends. The rate lives on the dashboard (withdrawal_fee_pct and
    # withdrawal_fee_flat_ngn) and a change there never rewrites a request
    # already in the queue, which is why the rate is copied here and not
    # looked up at approval.
    fee_pct = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    fee_flat_ngn = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fee_ngn = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    payout_ngn = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # The statement line the money is sitting on while this is pending.
    #
    # Nullable, and it has to be: every request made before 8 September was
    # written under the old shape, where nothing was debited until an admin
    # approved. Approving one of those must still take the money, and the only
    # way to tell the two apart is whether a hold exists. See
    # `wallets.settle_payout`.
    hold = models.OneToOneField(
        'Transaction', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='payout_request',
    )

    def __str__(self):
        return f"Withdrawal {self.amount} COINS - {self.wallet.user.username} ({self.status})"


class KYCDocument(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ]
    DOCUMENT_TYPE_CHOICES = [
        ('national_id', 'National ID'),
        ('passport', 'Passport'),
        ('drivers_license', "Driver's License"),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='kyc_documents')
    document_type = models.CharField(max_length=50, choices=DOCUMENT_TYPE_CHOICES)
    # Identity documents live outside MEDIA_ROOT (see vent_auth/storages.py).
    # nginx serves MEDIA_ROOT directly, so a file written there is public to
    # anyone who guesses the name. Read these through GET /auth/kyc/document/<id>/.
    document_image = models.ImageField(upload_to=OpaqueName('kyc/'), storage=private_storage)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    rejection_reason = models.TextField(blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    # Who actually decided this identity was real, and what they can be asked
    # to show for it.
    #
    # The spec asks for KYC "through a third-party service" and no provider is
    # contracted yet, so the seam is here and the reviewer behind it is a
    # person. What matters is that the answer to "who verified this, when, and
    # against what" is a stored fact rather than a memory. On the day a
    # provider is signed, `provider` becomes its name, `provider_reference`
    # becomes the check id it returns, and nothing else about this model or the
    # screens over it changes. See `vent_auth/kyc.py`.
    provider = models.CharField(max_length=40, default='in_house')
    provider_reference = models.CharField(max_length=128, blank=True)
    provider_response = models.JSONField(default=dict, blank=True)
    reviewed_by = models.ForeignKey(
        Users, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='kyc_reviews',
    )

    def __str__(self):
        return f"KYC {self.document_type} - {self.user.username} ({self.status})"


# ---------------------------------------------------------------------------
# Admin audit log
# ---------------------------------------------------------------------------

class AdminAction(models.Model):
    admin = models.ForeignKey(
        Users, related_name='admin_actions', on_delete=models.CASCADE
    )
    action_type = models.CharField(max_length=50)  # 'ban_user', 'approve_payout', etc.
    target_model = models.CharField(max_length=50)  # 'User', 'Tournament', etc.
    target_id = models.CharField(max_length=100)
    reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict)
    performed_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.action_type} by {self.admin.username} @ {self.performed_at}"


class RecordBin(models.Model):
    """A record deleted from the admin console, kept for 90 days (inbox 420).

    `snapshot` holds every row the delete took with it, serialized, plus the
    columns other rows had set to NULL, so a restore puts all of it back
    exactly. Tournaments and events delete softly already; for those the
    snapshot is `{"soft": true}` and a restore clears `deleted_at`. Rows here
    are never returned whole: the bin screen shows the label and the counts.
    See vent_auth/records.py.
    """
    model_label = models.CharField(max_length=100)
    object_pk = models.CharField(max_length=64)
    label = models.CharField(max_length=160, blank=True, default='')
    counts = models.JSONField(default=dict)
    snapshot = models.JSONField(default=dict)
    reason = models.CharField(max_length=500, blank=True, default='')
    deleted_by = models.ForeignKey(Users, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')
    deleted_at = models.DateTimeField(auto_now_add=True)
    purge_after = models.DateTimeField(db_index=True)
    restored_at = models.DateTimeField(null=True, blank=True)
    restored_by = models.ForeignKey(Users, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+')

    class Meta:
        ordering = ['-deleted_at']

    def __str__(self):
        return f"{self.model_label} {self.object_pk} in the bin"


class RecordVersion(models.Model):
    """One edit made in the admin console: what each column was and became.

    `changes` is {field: [before, after]} in the console's own JSON form, so a
    revert can put the before back exactly. A revert is itself a version that
    names the one it undoes.
    """
    model_label = models.CharField(max_length=100, db_index=True)
    object_pk = models.CharField(max_length=64, db_index=True)
    label = models.CharField(max_length=160, blank=True, default='')
    changes = models.JSONField(default=dict)
    reason = models.CharField(max_length=500, blank=True, default='')
    changed_by = models.ForeignKey(Users, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')
    changed_at = models.DateTimeField(auto_now_add=True)
    reverts = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='reverted_by')

    class Meta:
        ordering = ['-changed_at']

    def __str__(self):
        return f"{self.model_label} {self.object_pk} changed"


# ---------------------------------------------------------------------------
# User settings
# ---------------------------------------------------------------------------

class UserSetting(models.Model):
    """Per-user preferences for the /settings page.

    Stored as a single JSON blob keyed by section (notifications, privacy,
    security, payments, language) so new toggles don't need a migration. The
    view merges DEFAULT_SETTINGS on read, so a missing key is never a crash.
    """
    user = models.OneToOneField(Users, related_name='settings', on_delete=models.CASCADE)
    data = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Settings - {self.user.username}"


# ---------------------------------------------------------------------------
# Platform-wide admin settings  (admin dashboard §21)
# ---------------------------------------------------------------------------

# Sensible defaults so a fresh install returns a complete settings object with
# no migration required for new toggles. The view deep-merges the stored blob
# over this so a missing key is never a crash.
#
# EVERY PRICE AND RATE THE PLATFORM CHARGES IS IN HERE, AND NOWHERE ELSE.
#
# CEO, 13 September 2026: "the 5% + NGN100 is something admins should be able
# to set on the admin dashboard, they should be able to set what prices it is
# now for any premium feature or option and it updates everywhere on the
# platform." So a key in `platform_fees` or `premium` has three things, and
# `tools/check-pricing.py` fails the build when any is missing:
#
#   1. a default here, which is what production runs until an admin changes it;
#   2. a control on the admin settings page that writes exactly this key;
#   3. a reader in the code that charges it, at the moment of the sale, which
#      stamps the number it used on the row it writes. A rate changed on the
#      dashboard applies to the next sale and never rewrites an earlier one.
#
# A key with no reader is a control that changes nothing, which is what four
# of these were on 13 September. A rate typed into a view as a number is a
# price nobody can change without a deploy. Neither is allowed to come back.
DEFAULT_ADMIN_SETTINGS = {
    'platform_fees': {
        # What the platform takes from a ticket, and from everything a stall
        # sells at an event: a percentage of the price plus a flat amount per
        # paid unit. CEO, 12 September 2026: "V-ent takes 5% + N100 of all
        # tickets sold." Whether the buyer or the seller bears it is the
        # event's (or the stall's) own setting; this is the rate.
        # Read by vent_event.ledger.platform_fee.
        'ticket_fee_pct': 5,
        'ticket_fee_flat_ngn': 100,
        # What the platform takes of a tournament entry fee, the same shape as
        # a ticket: a percentage plus a flat amount per paid entry. CEO, 13
        # September 2026, asked whether tournaments should pay organisers a
        # share of entries: "i want it". Entries fund prizes, the organiser
        # keeps the rest, and their own wallet covers a prize pool the
        # entries did not. Read by vent_event.ledger.tournament_fee.
        'tournament_fee_pct': 5,
        'tournament_fee_flat_ngn': 100,
        # The platform's cut of an organiser's membership subscription, as a
        # percentage of what the member pays. Its own key: a membership and a
        # ticket are not the same trade. Read by vent_billing.charging.
        'subscription_fee_pct': 5,
        # The marketplace's commission on a listing, when it opens. Read by
        # vent_marketplace.holds.commission_rate.
        'listing_fee_pct': 0,
        # The platform's cut of a comic chapter or series sale, in whole
        # coins off the author's credit. Nobody has decided a rate, so 0.
        # Read by vent_anime.money.
        'anime_fee_pct': 0,
        # What comes off a payout before it is sent, in naira, off the naira
        # the bank receives: a percentage of the payout plus a flat amount.
        # The coins leave the wallet in full; the fee is what the platform
        # keeps of the money it sends. CEO, 13 September 2026: 1%. The
        # smallest payout is 5 coins (5,000 naira), so 1% is 50 naira there,
        # which covers a bank transfer at every size; no flat part needed.
        # Read by vent_auth.payouts.fee_on.
        'withdrawal_fee_pct': 1,
        'withdrawal_fee_flat_ngn': 0,
        # The smallest payout, and the most one account may ask for in a
        # day, both in VENT COINS. 0 on the ceiling means none. These were
        # environment variables until 13 September, while the dashboard
        # showed a minimum of 0 that nothing read. Read by
        # vent_auth.payouts.limits.
        'payout_min_vc': 5,
        'payout_daily_max_vc': 500,
        # The most one account may top up in a day, in naira. 0 means no
        # ceiling. Read by vent_auth.views_wallet.topup_initiate.
        'topup_max_ngn_per_day': 0,
    },
    'feature_flags': {
        'tournaments_enabled': True,
        'events_enabled': True,
        'wallet_enabled': True,
        'marketplace_enabled': False,
        'shop_enabled': False,
        'anime_enabled': False,
        'wager_enabled': False,
        'referral_program_enabled': False,
        # Crowd games, paid crowd games and prize draws (inbox 769). Read by
        # vent_crowd.switch; the last two need the first.
        'crowd_games_enabled': False,
        'crowd_paid_enabled': False,
        'crowd_draws_enabled': False,
    },
    'premium': {
        # What V-ENT premium costs, per month and per year, in VENT COINS.
        #
        # ZERO MEANS NOT ON SALE, and it is the default, because the pricing is
        # still open. It does not mean free. With no price the offer page still
        # has a working control and pressing it records that somebody wants it,
        # so nobody is ever told to go and find a member of staff.
        'price_vc_monthly': 0,
        'price_vc_yearly': 0,
    },
    'banner': {
        'enabled': False,
        'title': '',
        'message': '',
        'type': 'info',   # info | warn | error | success
    },
    'maintenance': {
        'enabled': False,
        'message': '',
    },
    'ocr': {
        # How many battle royale result screenshots one person may have read
        # in a day. Every read is a paid call to the reading service (owner
        # rule R75: a per-user cap on every paid AI feature, checked before
        # the call). Read by vent_tournament.br_ocr.daily_cap.
        'reads_per_person_per_day': 40,
    },
    'exchange_rates': {
        # What is added to the CBN's dollar before prices are shown in other
        # currencies, in percent. CEO, 30 December 2026: "CBN rate plus a
        # margin". The figure is the admin's to choose, so it starts at 0.
        # Set on the Exchange rates page and written only by
        # vent_auth.rates.set_margin.
        'margin_pct': 0,
    },
}


def _deep_merge_settings(defaults, stored):
    """Two-level deep-merge of `stored` over `defaults`.

    Section dicts (platform_fees, feature_flags, banner, maintenance) merge
    key-by-key; scalars fall back to the default when absent. Extra top-level
    keys the caller saved are carried through untouched.
    """
    stored = stored or {}
    out = {}
    for key, default_val in defaults.items():
        if isinstance(default_val, dict):
            out[key] = {**default_val, **(stored.get(key) or {})}
        else:
            out[key] = stored.get(key, default_val)
    for key, val in stored.items():
        if key not in out:
            out[key] = val
    return out


class AdminSetting(models.Model):
    """Singleton row holding the platform-wide admin config as a JSON blob.

    Mirrors UserSetting but scoped to the whole platform (one row, pk=1). Read
    via `AdminSetting.load()`; `merged()` returns the blob deep-merged over
    DEFAULT_ADMIN_SETTINGS so every documented key is always present.
    """
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    data = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.id = 1  # enforce singleton
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1, defaults={'data': {}})
        return obj

    def merged(self):
        out = _deep_merge_settings(DEFAULT_ADMIN_SETTINGS, self.data or {})
        # A money key nothing reads is not served. `tournament_fee_pct` sat
        # in the defaults for months with no reader; an install that stored
        # it would otherwise hand it back to the dashboard, which would post
        # it again and be refused. The defaults are the one list.
        for section in ('platform_fees', 'premium'):
            known = DEFAULT_ADMIN_SETTINGS[section]
            out[section] = {k: v for k, v in out[section].items() if k in known}
        return out

    @classmethod
    def put(cls, section, **values):
        """Write a few keys of one section, keeping the rest. Returns the row.

        The one way code sets a platform number: `AdminSetting.put(
        'platform_fees', ticket_fee_pct=7)`. Tests were doing this by hand in
        three places with three copies of the same six lines.
        """
        row = cls.load()
        data = dict(row.data or {})
        block = dict(data.get(section) or {})
        block.update(values)
        data[section] = block
        row.data = data
        row.save()
        return row

    def __str__(self):
        return "Admin platform settings"


class Notification(models.Model):
    """A single in-app notification for a user. Written fire-and-forget from the
    platform's real event sites (wallet receive, tournament registration, team
    join request, dispute raised/resolved, KYC + payout decisions) via
    `views_notifications.create_notification`. Powers the /notifications inbox
    and the header bell unread badge."""

    CATEGORY_CHOICES = [
        ('tournament', 'Tournament'),
        ('event', 'Event'),
        ('wallet', 'Wallet'),
        ('dispute', 'Dispute'),
        ('team', 'Team'),
        ('kyc', 'KYC'),
        ('payout', 'Payout'),
        ('system', 'System'),
        ('mention', 'Mention'),
        ('follower', 'Follower'),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='notifications')
    category = models.CharField(max_length=40, default='system')
    title = models.CharField(max_length=160)
    body = models.CharField(max_length=500, blank=True, default='')
    link = models.CharField(max_length=300, blank=True, default='')
    is_read = models.BooleanField(default=False, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    # False when the person switched this kind of notification off for the
    # in-app inbox (CEO, 30 September 2026: every switch must work as set).
    # The row is still written, so the other channels have something to send
    # and a caller can tell "delivered elsewhere" from "failed"; the inbox and
    # the bell only ever read rows where this is true.
    in_inbox = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.category}] {self.title} -> {self.user_id}"


class PushSubscription(models.Model):
    """One browser that agreed to receive push notifications for one person.

    Written by the browser's own Push API (endpoint + the two keys it hands
    out), so a person can hold several: a phone and a laptop. A subscription
    the push service answers 404 or 410 for is gone and is deleted on the spot.
    """
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='push_subscriptions')
    endpoint = models.URLField(max_length=600, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Push for {self.user_id}"


class AdminTOTP(models.Model):
    """Time-based one-time password enrolment for an admin account.

    The admin portal used to accept any six digits - the "2FA" step was
    frontend theatre with no server involvement. This stores the shared secret
    so codes are verified against RFC 6238 for real.

    `last_used_step` blocks replay: a code is valid for its 30-second step, and
    each step can only be spent once.
    """

    user = models.OneToOneField(Users, on_delete=models.CASCADE, related_name='admin_totp')
    secret = models.CharField(max_length=64)              # base32, no padding
    confirmed = models.BooleanField(default=False)        # set once a code verifies
    last_used_step = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"TOTP<{self.user_id} confirmed={self.confirmed}>"


class SavedCard(models.Model):
    """A card that can be charged again, described by what Paystack told us.

    There is no card number here and there never will be. Paystack returns an
    authorization code plus the brand, the last four digits, the expiry and the
    issuing bank; that is enough to recognise a card and to charge it, and it is
    the only version of "saving a card" that does not put this platform inside
    PCI DSS scope.
    """

    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='saved_cards')
    authorization_code = models.CharField(max_length=128, blank=True, default='')
    # Paystack's signature identifies the same physical card across
    # authorizations, so re-adding a card updates it instead of duplicating it.
    signature = models.CharField(max_length=128, blank=True, default='', db_index=True)

    brand = models.CharField(max_length=32, blank=True, default='')
    last4 = models.CharField(max_length=4, blank=True, default='')
    exp_month = models.CharField(max_length=2, blank=True, default='')
    exp_year = models.CharField(max_length=4, blank=True, default='')
    bank = models.CharField(max_length=120, blank=True, default='')
    channel = models.CharField(max_length=32, blank=True, default='card')
    country = models.CharField(max_length=8, blank=True, default='')

    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-is_default', '-created_at')

    def __str__(self):
        return f'{self.brand} ****{self.last4}'


class UserTOTP(models.Model):
    """An ordinary account's authenticator.

    Separate from AdminTOTP on purpose: an admin's second factor protects the
    dashboard, a member's protects their own account, and revoking one should
    never touch the other.
    """

    user = models.OneToOneField(Users, on_delete=models.CASCADE, related_name='user_totp')
    secret = models.CharField(max_length=64)
    confirmed = models.BooleanField(default=False)
    last_used_step = models.BigIntegerField(null=True, blank=True)
    #: Wrong codes in a row, and until when every code is refused. Ten wrong
    #: tries lock it for fifteen minutes (owner rule R59, 17 September 2026).
    #: `last_used_step` stops a replay; this stops a walk through the space.
    code_failures = models.PositiveSmallIntegerField(default=0)
    code_locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f'UserTOTP<{self.user_id} confirmed={self.confirmed}>'


# ---------------------------------------------------------------------------
# Community - feed posts, clubs, discussion threads, scrims, direct messages
# ---------------------------------------------------------------------------

class Post(models.Model):
    """A feed post. Text plus an optional image, attributed to a real user."""

    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    author = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='posts')
    body = models.TextField()
    image = models.ImageField(upload_to=OpaqueName('post_images/'), null=True, blank=True)
    game = models.ForeignKey(Games, on_delete=models.SET_NULL, null=True, blank=True, related_name='posts')
    club = models.ForeignKey('Club', on_delete=models.CASCADE, null=True, blank=True, related_name='posts')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"post {self.pk} by {self.author_id}"

    def save(self, *args, **kwargs):
        # No name to build an address from, so it carries an opaque token
        # instead of the primary key - a sequential id in a URL lets anybody
        # walk the whole table by counting.
        from vent_auth.slugs import ensure_token

        if ensure_token(self, 'p') and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)
class PostLike(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='likes')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='post_likes')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('post', 'user')


class PostComment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='post_comments')
    body = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']


class Club(models.Model):
    """A community group - usually built around a game."""

    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True, default='')
    game = models.ForeignKey(Games, on_delete=models.SET_NULL, null=True, blank=True, related_name='clubs')
    logo = models.ImageField(upload_to=OpaqueName('club_logos/'), null=True, blank=True)
    banner = models.ImageField(upload_to=OpaqueName('club_banners/'), null=True, blank=True)
    owner = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='owned_clubs')
    # A club can belong to an organisation, which is how an org holds its
    # community alongside its teams, events and tournaments.
    organization = models.ForeignKey(
        'Organization', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='clubs')
    is_private = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Addresses carry the name, and every name it has had keeps working.
        from vent_auth.slugs import sync_slug

        changed = sync_slug(
            self, self.name, entity_type='club', id_attr='id',
        )
        if changed and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)
class ClubMember(models.Model):
    """Somebody in a club, and what they are allowed to do in it.

    CEO, 31 August 2026: "Clubs are meant to be like group chats, that people
    can join and stay an read and send messages around particular set topics,
    then you have people who manage the group chat and manage it, they also can
    add also admins too with varying levels of control to their clubs."

    So four levels, and they are a ladder rather than a set of switches:

    - **owner**     the person whose club it is. Exactly one. Can do everything,
                    including appointing admins, and cannot be removed.
    - **admin**     can appoint and demote moderators, manage topics, and remove
                    or mute anybody below them. Cannot touch another admin or the
                    owner - otherwise two admins can remove each other and the
                    club has no management left.
    - **moderator** looks after the conversation: delete a message, mute a member
                    for a while. Cannot change anybody's role.
    - **member**    reads and writes.

    `muted_until` is a time rather than a flag, so a mute expires by itself
    instead of relying on somebody remembering to lift it.
    """

    ROLE_OWNER = 'owner'
    ROLE_ADMIN = 'admin'
    ROLE_MODERATOR = 'moderator'
    ROLE_MEMBER = 'member'
    ROLE_CHOICES = [
        (ROLE_OWNER, 'Owner'),
        (ROLE_ADMIN, 'Admin'),
        (ROLE_MODERATOR, 'Moderator'),
        (ROLE_MEMBER, 'Member'),
    ]
    # Higher outranks lower. Every "may I act on this person" question is this
    # comparison, in one place, so the rule cannot be written differently in two
    # endpoints.
    RANK = {ROLE_MEMBER: 0, ROLE_MODERATOR: 1, ROLE_ADMIN: 2, ROLE_OWNER: 3}

    club = models.ForeignKey(Club, on_delete=models.CASCADE, related_name='members')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='club_memberships')
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_MEMBER)
    muted_until = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('club', 'user')

    def __str__(self):
        return f'{self.user_id} in {self.club_id} as {self.role}'

    @property
    def rank(self):
        return self.RANK.get(self.role, 0)

    @property
    def is_muted(self):
        return bool(self.muted_until and self.muted_until > timezone.now())

    def outranks(self, other):
        """Whether this member may act on `other`. Equal rank is not enough."""
        return other is not None and self.rank > other.rank


class ClubTopic(models.Model):
    """One conversation inside a club.

    The CEO asked for messages "around particular set topics", so a club is not
    one undifferentiated wall: it holds named topics and every message belongs to
    one. A club gets a "General" topic when it is created, because a club with no
    topic has nowhere to say anything.
    """

    club = models.ForeignKey(Club, on_delete=models.CASCADE, related_name='topics')
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=200, blank=True, default='')
    position = models.PositiveIntegerField(default=0)
    # A locked topic still reads. It is how an announcement channel is made, and
    # how a thread that has run its course is closed without deleting what was
    # said in it.
    is_locked = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        Users, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_club_topics')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'id']
        unique_together = ('club', 'name')

    def __str__(self):
        return f'{self.club_id}/{self.name}'


class ClubMessage(models.Model):
    """Something somebody said in a topic.

    Deleting is soft. A moderator removing a message should not also remove the
    evidence of what was moderated, and a thread with holes punched through it
    cannot be read back later to settle an argument about what happened.
    """

    topic = models.ForeignKey(ClubTopic, on_delete=models.CASCADE, related_name='messages')
    author = models.ForeignKey(
        Users, on_delete=models.SET_NULL, null=True, related_name='club_messages')
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        Users, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='deleted_club_messages')

    class Meta:
        ordering = ['id']
        indexes = [models.Index(fields=['topic', 'id'])]

    def __str__(self):
        return f'msg {self.id} in {self.topic_id}'

    @property
    def is_deleted(self):
        return self.deleted_at is not None


class Thread(models.Model):
    """A discussion thread - longer-form than a feed post."""

    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    CATEGORY_CHOICES = [
        ('general', 'General'),
        ('lfg', 'Looking for group'),
        ('strategy', 'Strategy'),
        ('support', 'Support'),
        ('marketplace', 'Marketplace'),
    ]

    title = models.CharField(max_length=180)
    body = models.TextField()
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='general')
    author = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='threads')
    club = models.ForeignKey(Club, on_delete=models.CASCADE, null=True, blank=True, related_name='threads')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    last_activity_at = models.DateTimeField(auto_now_add=True)
    view_count = models.PositiveIntegerField(default=0)
    is_pinned = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)

    class Meta:
        ordering = ['-is_pinned', '-last_activity_at']

    def save(self, *args, **kwargs):
        # Addresses carry the name, and every name it has had keeps working.
        from vent_auth.slugs import sync_slug

        changed = sync_slug(
            self, self.title, entity_type='thread', id_attr='id',
        )
        if changed and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)
class ThreadReply(models.Model):
    thread = models.ForeignKey(Thread, on_delete=models.CASCADE, related_name='replies')
    author = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='thread_replies')
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']


class ThreadUpvote(models.Model):
    """One upvote per user per thread."""

    thread = models.ForeignKey(Thread, on_delete=models.CASCADE, related_name='upvotes')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='thread_upvotes')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('thread', 'user')


class ThreadReplyUpvote(models.Model):
    """One upvote per user per reply."""

    reply = models.ForeignKey(ThreadReply, on_delete=models.CASCADE, related_name='upvotes')
    user = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='thread_reply_upvotes')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('reply', 'user')


class Scrim(models.Model):
    """A practice-match request posted by one team, accepted by another."""

    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    STATUS_CHOICES = [
        ('open', 'Open'),
        ('accepted', 'Accepted'),
        ('cancelled', 'Cancelled'),
        ('played', 'Played'),
    ]

    # A scrim is posted by a team OR by one player.
    #
    # CEO, 29 August 2026: "should be able to create solo challenges also."
    # Most of what is played on this platform is 1v1 - EA FC, Lone Wolf, a
    # Clash Squad duel - and requiring a team to post one meant a player had to
    # invent a team of themselves first. `team` is nullable now and `player`
    # carries the other case; exactly one of them is set, which `clean()`
    # enforces.
    team = models.ForeignKey(
        Teams, on_delete=models.CASCADE, null=True, blank=True, related_name='scrims_posted',
    )
    player = models.ForeignKey(
        Users, on_delete=models.CASCADE, null=True, blank=True, related_name='scrims_as_player',
    )
    opponent = models.ForeignKey(
        Teams, on_delete=models.SET_NULL, null=True, blank=True, related_name='scrims_accepted',
    )
    opponent_player = models.ForeignKey(
        Users, on_delete=models.SET_NULL, null=True, blank=True, related_name='scrims_accepted_solo',
    )
    # Set when the post is a direct challenge: only this team may accept.
    challenged = models.ForeignKey(
        Teams, on_delete=models.SET_NULL, null=True, blank=True, related_name='scrims_challenged',
    )
    challenged_player = models.ForeignKey(
        Users, on_delete=models.SET_NULL, null=True, blank=True, related_name='scrims_challenged_solo',
    )
    game = models.ForeignKey(Games, on_delete=models.SET_NULL, null=True, blank=True, related_name='scrims')
    created_by = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='scrims_created')
    scheduled_for = models.DateTimeField(null=True, blank=True)

    # Which way the game is being played. Free Fire alone is four different
    # games depending on this answer, and the format that makes sense follows
    # from it: a Battle Royale is points across N matches and Clash Squad is
    # first to N rounds, so "Bo3" is meaningless in one and wrong in the other.
    # See vent_auth/game_modes.py.
    mode = models.CharField(max_length=40, blank=True, default='')
    # How many a side. 1 for a solo challenge.
    team_size = models.PositiveSmallIntegerField(default=1)
    match_format = models.CharField(max_length=40, blank=True, default='')
    # Free Fire Craftland is played on a map somebody built, shared as a code.
    map_code = models.CharField(max_length=40, blank=True, default='')

    # Where the players are, as a country.
    #
    # This was `region`, and its list was 'NG-West', 'NG-East', 'ZA', 'KE',
    # 'EU-West', 'NA-East', 'SA', 'AS-East' - Nigerian zones, ISO country
    # codes and continental shards in one picker, so it could not be compared
    # with anything. The rest of the platform stores a country as a full name
    # from src/constants/countries.js, and a scrim is now the same, which means
    # "scrims near me" can actually be a query instead of a guess.
    country = models.CharField(max_length=60, blank=True, default='')

    # Who may answer this, by where they are.
    #
    # CEO, 30 August 2026: "for country should be able to open it to all, or
    # select a group of countries they want also."
    #
    # One country was the only option, which is wrong at both ends: somebody
    # happy to play anybody had to pick a country and turn everyone else away,
    # and somebody running a West African scrim had to post four separate
    # challenges. `anywhere` and a list cover both without making the simple
    # case harder.
    OPEN_TO_CHOICES = [
        ('anywhere', 'Anyone, anywhere'),
        ('countries', 'A chosen group of countries'),
        ('country', 'One country'),
    ]
    open_to = models.CharField(max_length=20, choices=OPEN_TO_CHOICES, default='country')
    # Used only when open_to is `countries`. Full names, from the one list the
    # rest of the platform compares against.
    countries = models.JSONField(default=list, blank=True)

    notes = models.CharField(max_length=280, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def is_solo(self):
        return self.player_id is not None

    def open_to_country(self, country):
        """Whether somebody from this country may answer this challenge.

        Enforced on accept as well as drawn on the page: a filter that only
        hides things is a suggestion, and the person who edits the request gets
        in anyway.
        """
        if self.open_to == 'anywhere':
            return True
        wanted = (country or '').strip().lower()
        if self.open_to == 'countries':
            return wanted in {str(c).strip().lower() for c in (self.countries or [])}
        # A single country, and a challenge with no country set turns nobody away.
        return not self.country or wanted == self.country.strip().lower()

    @property
    def open_to_label(self):
        if self.open_to == 'anywhere':
            return 'Anyone, anywhere'
        if self.open_to == 'countries':
            return ', '.join(self.countries or []) or 'A chosen group'
        return self.country or 'Anywhere'

    @property
    def poster_name(self):
        """Who posted it, whichever kind it is."""
        if self.player_id:
            return self.player.username
        return self.team.team_name if self.team_id else ''

    def clean(self):
        """Exactly one side, and it is either a team or a player.

        A row with both set would render twice and be acceptable by two
        different people; a row with neither has nobody to play it.
        """
        from django.core.exceptions import ValidationError

        if bool(self.team_id) == bool(self.player_id):
            raise ValidationError(
                'A scrim is posted either by a team or by one player, not both '
                'and not neither.'
            )

    def save(self, *args, **kwargs):
        # No name to build an address from, so it carries an opaque token
        # instead of the primary key - a sequential id in a URL lets anybody
        # walk the whole table by counting.
        from vent_auth.slugs import ensure_token

        if ensure_token(self, 's') and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)
class Conversation(models.Model):
    """A direct-message thread between exactly two people."""

    slug = models.SlugField(max_length=160, unique=True, null=True, blank=True, db_index=True)
    user_a = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='conversations_a')
    user_b = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='conversations_b')
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        unique_together = ('user_a', 'user_b')
        ordering = ['-last_message_at']

    def save(self, *args, **kwargs):
        # There is nothing here to name, and the first line of somebody's
        # message has no business being in a URL. So it carries an opaque
        # token rather than the primary key: a sequential id in an address
        # lets anybody walk the table by counting, and a private conversation
        # is the last thing that should be enumerable.
        from vent_auth.slugs import ensure_token

        if ensure_token(self, 'd') and kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = list(set(kwargs['update_fields']) | {'slug'})
        super().save(*args, **kwargs)


class DirectMessage(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(Users, on_delete=models.CASCADE, related_name='sent_messages')
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at']


# Every address a thing has ever had, so a rename never kills a shared link.
# Defined in its own module and re-exported here so Django picks it up as a
# model of this app without models.py growing another table nobody reads.
from .models_slughistory import SlugHistory  # noqa: E402,F401


class TeamInvite(models.Model):
    """An invitation to join a team: to one named player, or as a link.

    CEO, 29 August 2026: "There is no way for me to add players to my teams or
    invite people, or get a link players can use to join directly."

    Both are the same act - somebody with authority saying "you may join" - and
    they differ only in who it is addressed to, so they are one model with a
    `kind` rather than two tables that would need the same accept path written
    twice.

    A DIRECT invite names a person. It is spent when they answer, and only they
    can answer it.

    A LINK invite names nobody and carries a token. An owner posts it in a
    group chat and whoever follows it joins. That is the whole point and also
    the whole risk, so a link has limits a direct invite does not need: it can
    expire, it can be capped at a number of uses, and it can be revoked
    outright. Without those, one leaked link is a permanent open door into the
    roster.
    """

    KIND_CHOICES = [
        ('direct', 'To one player'),
        ('link', 'A link anyone may use'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Waiting for an answer'),
        ('accepted', 'Accepted'),
        ('declined', 'Declined'),
        ('revoked', 'Withdrawn'),
    ]

    id = models.AutoField(primary_key=True)
    team = models.ForeignKey(Teams, on_delete=models.CASCADE, related_name='invites')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default='direct')
    invited_by = models.ForeignKey(Users, on_delete=models.CASCADE,
                                   related_name='team_invites_sent')
    # Null on a link invite: it is addressed to nobody in particular. Also null
    # on a DIRECT invite sent to an email address nobody has claimed yet - see
    # vent_auth/invites.py, which attaches it the moment they sign up.
    user = models.ForeignKey(Users, on_delete=models.CASCADE, null=True, blank=True,
                             related_name='team_invites_received')
    # Who a direct invite was addressed to, whether or not they have an account.
    email = models.EmailField(blank=True, default='', db_index=True)
    # The role they arrive as. An owner inviting a coach should not have to
    # invite them and then change their role in a second step.
    role = models.CharField(max_length=20, default='member')
    message = models.CharField(max_length=280, blank=True, default='')

    # Link invites only. Opaque and not enumerable: a sequential id here would
    # let anybody walk every team's open link by counting.
    token = models.CharField(max_length=40, blank=True, default='', db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    # 0 means no limit.
    max_uses = models.PositiveIntegerField(default=0)
    uses = models.PositiveIntegerField(default=0)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            # One live invitation per person per team. Asking twice is a
            # reminder, not a second row, so their list never shows the same
            # team twice and accepting cannot happen twice.
            models.UniqueConstraint(
                fields=['team', 'user'],
                condition=models.Q(status='pending', kind='direct'),
                name='one_pending_direct_team_invite',
            ),
        ]

    def __str__(self):
        who = self.user.username if self.user_id else 'link'
        return f'{self.team.team_name} -> {who}'

    def save(self, *args, **kwargs):
        if self.kind == 'link' and not self.token:
            import secrets
            # `t_` so a token is recognisable in a log or a support message.
            self.token = 't_' + secrets.token_urlsafe(16)
        super().save(*args, **kwargs)

    @property
    def is_spent(self):
        """Whether this link can still be used.

        A direct invite is spent by being answered. A link is spent by expiry,
        by its cap, or by being revoked.
        """
        from django.utils import timezone as _tz

        if self.status != 'pending':
            return True
        if self.kind == 'link':
            if self.expires_at and self.expires_at <= _tz.now():
                return True
            if self.max_uses and self.uses >= self.max_uses:
                return True
        return False


class ScrimResult(models.Model):
    """How a challenge actually finished, agreed by both sides.

    CEO, 30 August 2026: "record results also, the results should also show on
    their profiles as history".

    One side reports and the other confirms. That is the whole design, and the
    reason for it is that a scrim has no referee: there is no bracket, no
    organiser and no admin watching, so whatever one player types is the only
    account of what happened. If reporting were enough, the ledger would record
    whatever the faster typist claimed, and a history built on that is worse
    than no history because people would rely on it.

    So a result is `reported` until the other side agrees. A disagreement is
    recorded as `disputed` and kept - both numbers, both names - rather than
    letting the second report overwrite the first. Nobody is adjudicated here;
    the point is that the disagreement is visible instead of silently resolved
    in favour of whoever went last.
    """

    STATUS_CHOICES = [
        ('reported', 'Waiting to be confirmed'),
        ('confirmed', 'Agreed by both sides'),
        ('disputed', 'The two sides disagree'),
    ]

    id = models.AutoField(primary_key=True)
    scrim = models.OneToOneField(Scrim, on_delete=models.CASCADE, related_name='result')

    # `a` is whoever posted the challenge, `b` is whoever accepted it, and that
    # never changes, so a score always means the same thing however it is read.
    score_a = models.IntegerField(default=0)
    score_b = models.IntegerField(default=0)

    reported_by = models.ForeignKey(Users, on_delete=models.CASCADE,
                                    related_name='scrim_results_reported')
    reported_at = models.DateTimeField(auto_now_add=True)

    confirmed_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True,
                                     blank=True, related_name='scrim_results_confirmed')
    confirmed_at = models.DateTimeField(null=True, blank=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='reported')

    # What the other side said it was, when they disagree. Kept beside the
    # original rather than replacing it: a dispute with only one set of numbers
    # in it is not a dispute, it is a rewrite.
    disputed_score_a = models.IntegerField(null=True, blank=True)
    disputed_score_b = models.IntegerField(null=True, blank=True)
    disputed_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True,
                                    blank=True, related_name='scrim_results_disputed')
    disputed_at = models.DateTimeField(null=True, blank=True)

    note = models.CharField(max_length=280, blank=True, default='')

    class Meta:
        ordering = ['-reported_at']

    def __str__(self):
        return f'{self.scrim_id}: {self.score_a}-{self.score_b} ({self.status})'

    @property
    def winner(self):
        """'a', 'b' or 'draw'. Only meaningful once it is confirmed."""
        if self.score_a > self.score_b:
            return 'a'
        if self.score_b > self.score_a:
            return 'b'
        return 'draw'


# ---------------------------------------------------------------------------
# Blocking, muting and reporting
# ---------------------------------------------------------------------------
#
# CEO, 2 September 2026: "build and fix them all fully".
#
# All three existed as buttons that showed a toast and made no request. Somebody
# who blocked a harasser was told "Block requested" and nothing happened. That is
# worse than the feature being absent: an absent control sends somebody to look
# for another way to protect themselves, and a fake one stops them looking.

class UserBlock(models.Model):
    """One person has decided they want nothing from another.

    **Blocking is one-directional and asymmetric on purpose.** The blocker stops
    receiving; the blocked person is not told. Telling them converts "I want to
    be left alone" into a notification that somebody has been rebuffed, which is
    exactly the message a harasser reacts to.

    What it does, and the list is deliberately short so each part is enforced
    rather than implied:

    * they cannot start a conversation with you, or send into an existing one
    * you do not see their messages, posts or comments
    * they are removed from your followers and cannot follow you again

    What it does NOT do: hide public content from them. A block is not a ban,
    and pretending a public tournament page is hidden would be a promise the
    platform cannot keep.
    """

    id = models.AutoField(primary_key=True)
    blocker = models.ForeignKey(
        'Users', on_delete=models.CASCADE, related_name='blocks_made')
    blocked = models.ForeignKey(
        'Users', on_delete=models.CASCADE, related_name='blocks_received')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('blocker', 'blocked')
        indexes = [models.Index(fields=['blocker', 'blocked'])]

    def __str__(self):
        return '%s blocked %s' % (self.blocker_id, self.blocked_id)

    @staticmethod
    def between(a, b):
        """Is there a block in EITHER direction?

        Almost every caller wants this rather than a one-way check. If A blocked
        B, then B must not be able to message A either - otherwise the block
        stops the wrong half of the conversation and the person who asked to be
        left alone still receives.
        """
        if not a or not b or a.pk == b.pk:
            return False
        return UserBlock.objects.filter(
            models.Q(blocker=a, blocked=b) | models.Q(blocker=b, blocked=a)
        ).exists()


class UserMute(models.Model):
    """Quieter, not gone.

    A mute hides somebody's posts and messages from your feeds without cutting
    the connection: they can still reach you, you simply are not shown them
    unprompted. It is the thing people actually want for somebody who is loud
    rather than dangerous, and offering only Block for that makes Block carry
    weight it should not.

    Expires by itself when `until` is set, because "mute for a week" is the
    common case and a mute nobody remembers setting is a mute nobody undoes.
    """

    id = models.AutoField(primary_key=True)
    muter = models.ForeignKey(
        'Users', on_delete=models.CASCADE, related_name='mutes_made')
    muted = models.ForeignKey(
        'Users', on_delete=models.CASCADE, related_name='mutes_received')
    until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('muter', 'muted')

    def __str__(self):
        return '%s muted %s' % (self.muter_id, self.muted_id)

    @property
    def is_active(self):
        from django.utils import timezone
        return self.until is None or timezone.now() < self.until


class UserReport(models.Model):
    """Somebody told us about somebody else, and a human has to read it.

    The point of a report is the queue. A report that goes nowhere is the same
    fake as the toast this replaces, so the row carries a status an admin moves
    through and a note saying what was done.

    `context` holds where it was reported from - a profile, a message, a post -
    because "this person is abusive" without a location is a report nobody can
    action.
    """

    REASONS = [
        ('harassment', 'Harassment or abuse'),
        ('spam', 'Spam'),
        ('cheating', 'Cheating'),
        ('impersonation', 'Impersonation'),
        ('scam', 'Scam or fraud'),
        ('other', 'Something else'),
    ]

    STATUS = [
        ('open', 'Open'),
        ('reviewing', 'Being reviewed'),
        ('actioned', 'Actioned'),
        ('dismissed', 'Dismissed'),
    ]

    id = models.AutoField(primary_key=True)
    reporter = models.ForeignKey(
        'Users', on_delete=models.CASCADE, related_name='reports_made')
    reported = models.ForeignKey(
        'Users', on_delete=models.CASCADE, related_name='reports_received')
    reason = models.CharField(max_length=20, choices=REASONS, default='other')
    detail = models.TextField(blank=True, default='')
    # Where it happened: 'profile', 'dm:<id>', 'post:<token>', 'club:<slug>'.
    context = models.CharField(max_length=120, blank=True, default='')

    status = models.CharField(max_length=12, choices=STATUS, default='open')
    admin_note = models.TextField(blank=True, default='')
    reviewed_by = models.ForeignKey(
        'Users', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reports_reviewed')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', '-created_at'])]

    def __str__(self):
        return 'report %s on %s (%s)' % (self.id, self.reported_id, self.status)


class Feedback(models.Model):
    """Something somebody told us about the platform.

    CEO, 7 September 2026: "Let'salso have a place for feedbck."

    Asked for beside the pricing page, and the two belong together: while
    everything is free the thing being asked of people is that they use it hard
    and say what broke, and a page that asks for that with nowhere to put it is
    the same as not asking.

    **No account required.** The most useful feedback comes from somebody who
    hit a wall, and a wall is often the sign-in page itself. A signed-in person
    is recorded as themselves; anybody else may leave an address or not.

    Kept as a row rather than emailed onward, because email is where feedback
    goes to be read once and lost. A row can be counted, filtered by area, and
    answered.
    """

    AREAS = [
        ('tournaments', 'Tournaments'),
        ('events', 'Events and tickets'),
        ('door', 'Check-in and the door'),
        ('studio', 'Production and streaming'),
        ('teams', 'Teams and squads'),
        ('wallet', 'Wallet and payments'),
        ('community', 'Community'),
        ('pricing', 'Pricing'),
        ('other', 'Something else'),
    ]

    KINDS = [
        ('broken', 'Something is broken'),
        ('confusing', 'Something is confusing'),
        ('missing', 'Something is missing'),
        ('praise', 'Something works well'),
    ]

    id = models.AutoField(primary_key=True)
    user = models.ForeignKey('Users', on_delete=models.SET_NULL, null=True,
                             blank=True, related_name='feedback')
    # For somebody with no account, and optional even then: demanding an
    # address before hearing the problem loses the report.
    email = models.EmailField(blank=True, default='')
    area = models.CharField(max_length=20, choices=AREAS, default='other')
    kind = models.CharField(max_length=20, choices=KINDS, default='broken')
    message = models.TextField()
    # Where they were when they wrote it. Worth more than most of the message:
    # "the button does nothing" is unactionable until you know which page.
    page = models.CharField(max_length=200, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Whether somebody has dealt with it. A feedback table nobody marks off is
    # a feedback table nobody reads twice.
    handled = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return '%s/%s from %s' % (self.area, self.kind,
                                  self.user or self.email or 'anonymous')


class PayoutAddress(models.Model):
    """A crypto address a payout is allowed to go to, once it is proved.

    From the VENT WALLET spec: "Request payouts in USDT to my crypto wallet".
    Nothing here touches a chain, and that is now settled rather than pending.
    CEO, 8 September 2026, asked which of the three custody answers applies:
    "A way in or out, once it enters the platform it turns to VENT coins."

    So nobody ever holds a USDT balance on V-ENT. USDT is a rail in and a rail
    out, the internal balance is always VENT COINS, and V-ENT holds no keys and
    no customer crypto: only its own short lived payout float. That is the
    lightest of the three answers in `tasks/specs/crypto-and-custody.md`, and
    this model is what it needs: a proved destination, and nothing that looks
    like an account somebody can leave coins in.

    ## Why an address is a row rather than a field on the request

    A typed address is the most common way a platform loses money: somebody
    gets into an account, changes the destination, and the payout leaves for
    ever, because a chain transaction does not reverse. So an address is added
    once, PROVED once with a code sent to the account's email, and afterwards
    it is chosen from a list. A request carrying an address typed in the same
    breath cannot be made.

    ## The network is part of the address, never a label beside it

    USDT on TRON and USDT on Ethereum are different assets at different
    addresses. Sending TRC-20 to an ERC-20 address destroys the money with no
    error anywhere, which is why the shape of the address is checked against
    the network it was filed under rather than trusted.
    """

    NETWORK_TRC20 = 'trc20'
    NETWORK_ERC20 = 'erc20'
    NETWORK_CHOICES = [
        # TRON first, and first on the screen too: it is what most Nigerian
        # holders actually use, because the fee is cents where Ethereum gas
        # can cost more than the payout is worth.
        (NETWORK_TRC20, 'USDT on TRON (TRC-20)'),
        (NETWORK_ERC20, 'USDT on Ethereum (ERC-20)'),
    ]

    user = models.ForeignKey(Users, on_delete=models.CASCADE,
                             related_name='payout_addresses')
    network = models.CharField(max_length=10, choices=NETWORK_CHOICES,
                               default=NETWORK_TRC20)
    address = models.CharField(max_length=128)
    #: What the person calls it. Their own word, shown back to them.
    label = models.CharField(max_length=60, blank=True, default='')

    #: Not the primary key. A payout address is somebody's money leaving, and
    #: a sequential id in a payload lets anybody count how many exist.
    ref = models.CharField(max_length=24, unique=True, blank=True)

    confirm_code = models.CharField(max_length=12, blank=True, default='')
    confirm_sent_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'network', 'address')
        ordering = ['-created_at']

    def __str__(self):
        return '%s %s (%s)' % (self.user_id, self.short, self.network)

    def save(self, *args, **kwargs):
        if not self.ref:
            import secrets
            self.ref = 'pa_' + secrets.token_hex(8)
            if kwargs.get('update_fields'):
                # Without this, a save naming its own fields computes the ref
                # and silently drops it. Same trap the slug helper carries a
                # note about, and the same one line answer.
                kwargs['update_fields'] = list(kwargs['update_fields']) + ['ref']
        super().save(*args, **kwargs)

    @property
    def confirmed(self):
        return self.confirmed_at is not None

    @property
    def short(self):
        """Enough of the address to recognise, never the whole of it.

        Somebody checking a payout is going to the right place reads the first
        and last characters, which is also all that belongs in an email or a
        notification.
        """
        if len(self.address) <= 12:
            return self.address
        return '%s...%s' % (self.address[:6], self.address[-4:])


# The Discord webhook a tournament or an event announces into. Kept in its
# own module for length, imported here so Django discovers it with every
# other model in this app.
from .models_discord import (DiscordAction, DiscordServer,   # noqa: E402,F401
                             DiscordWebhook)


class PremiumPurchase(models.Model):
    """One payment for premium, by somebody who bought it themselves.

    Written by `premium_sale.buy` and by nothing else. It is the record of what
    was charged and what it bought, kept separately from the flag it sets for
    the same reason the marketplace keeps `Purchase` beside the wallet: the flag
    says what is true now, and this says what was paid to make it true.

    Exactly one of `user` and `org` is set. The BUYER is always a person, even
    when what they bought is an organisation's premium, because an organisation
    has no wallet of its own to charge and somebody has to be accountable for
    the spend.
    """

    purchase_id = models.AutoField(primary_key=True)

    buyer = models.ForeignKey('Users', on_delete=models.CASCADE,
                              related_name='premium_purchases')
    user = models.ForeignKey('Users', on_delete=models.CASCADE, null=True,
                             blank=True, related_name='premium_bought_for')
    org = models.ForeignKey('Organization', on_delete=models.CASCADE, null=True,
                            blank=True, related_name='premium_purchases')

    #: What was actually charged, in VENT COINS, stamped here rather than read
    #: back from the settings row. A price change next month must never rewrite
    #: what somebody paid last month, which is the same rule the ticketing fee
    #: and the marketplace commission both follow.
    coins = models.IntegerField()
    months = models.PositiveSmallIntegerField(default=1)

    #: Where the period landed. Both ends, because "one month from when" is a
    #: question a receipt has to answer without recomputing anything.
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()

    transaction = models.ForeignKey('Transaction', on_delete=models.SET_NULL,
                                    null=True, blank=True,
                                    related_name='premium_purchases')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['period_end']),
        ]

    def __str__(self):
        who = self.org.org_name if self.org_id else (
            self.user.username if self.user_id else '?')
        return 'Premium %s months for %s' % (self.months, who)


class PremiumInterest(models.Model):
    """Somebody pressed the button while premium was not on sale.

    The alternative to this row is the sentence the CEO objected to on
    10 September: "Ask a V-ENT admin to turn premium on for this account". A
    refusal that names a person to go and find is not a path, it is a dead end
    with instructions.

    So when there is no price set, the offer page still has a control, it still
    does something, and what it does is recorded here where the console can
    read it. One row per account: pressing twice is the same person still
    wanting it, not two of them.
    """

    interest_id = models.AutoField(primary_key=True)
    user = models.OneToOneField('Users', on_delete=models.CASCADE,
                                related_name='premium_interest')

    #: Which refusal they came from, so the console can see WHICH feature is
    #: the one people are hitting. A count with no cause cannot be acted on.
    surface = models.CharField(max_length=60, blank=True, default='')
    times = models.PositiveIntegerField(default=1)

    created_at = models.DateTimeField(auto_now_add=True)
    last_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_at']

    def __str__(self):
        return 'Wants premium: %s' % self.user.username


class ModuleInterest(models.Model):
    """Somebody asked to be told when a module that is not open yet opens.

    CEO, 8 October 2026 (inbox 421): "For the pages that are not yet built and
    open, we can put something there that will show what we want to build in
    the future for those pages/features." Each of those pages offers "Tell me
    when it opens"; this is what that button writes, and
    `manage.py notify_module_open <module>` is what keeps the promise.
    """

    MODULES = ('shop', 'wager', 'marketplace', 'anime')

    user = models.ForeignKey('Users', on_delete=models.CASCADE, related_name='module_interests')
    module = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    #: When they were told it opened. A second run of the command skips them.
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('user', 'module')
        ordering = ['-created_at']

    def __str__(self):
        return '%s wants %s' % (self.user.username, self.module)


class UsedChallenge(models.Model):
    """A bot-check puzzle that has been answered once (vent_auth.bot_check).

    A row, not a cache entry: seven gunicorn workers each hold their own
    memory, and a puzzle answered on one must be refused on all of them.
    Swept as it expires, so the table holds twenty minutes of signups."""

    digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return self.digest[:12]


class ForeignCharge(models.Model):
    """A Flutterwave checkout charged in a currency other than naira (inbox 361).

    Written when the checkout starts, read by verify (that currency, at least
    that amount) and by refund (that currency, in proportion). `amount_ngn` is
    the naira price the charge stands for, which is what gets credited: a rate
    that moves after payment changes nothing somebody receives."""

    reference = models.CharField(max_length=64, unique=True)
    currency = models.CharField(max_length=3)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    rate = models.DecimalField(max_digits=18, decimal_places=6,
                               help_text='NGN per one unit of the currency, Flutterwave\'s figure at the time')
    amount_ngn = models.DecimalField(max_digits=14, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return '%s %s %s' % (self.reference, self.amount, self.currency)


class ConnectedKey(models.Model):
    """An organiser's own key to a paid service (inbox 551, CEO 25 October 2026).

    "let create this in a way where they have to connect their own API keys to
    use this features." Reading battle royale results from screenshots calls a
    paid model; the organiser brings the key and pays for it, and V-ENT holds no
    key of its own. The key is encrypted at rest (R63) and never sent back:
    screens see the provider and the last four characters only (R55).

    Held by a person, or by an organisation they own, so an organisation's
    tournaments read with the organisation's key whoever created them.
    """
    # Every AI service an organiser may bring a key for (inbox 555: "any api
    # key from any ai"). The list lives in ai_providers; this mirrors it.
    PROVIDERS = (('gemini', 'Google Gemini'), ('openai', 'OpenAI'), ('anthropic', 'Anthropic Claude'),
                 ('openrouter', 'OpenRouter (any model)'), ('mistral', 'Mistral'), ('groq', 'Groq'),
                 ('xai', 'xAI Grok'))

    user = models.ForeignKey(Users, on_delete=models.CASCADE, null=True, blank=True,
                             related_name='connected_keys')
    organization = models.ForeignKey('Organization', on_delete=models.CASCADE, null=True,
                                     blank=True, related_name='connected_keys')
    provider = models.CharField(max_length=20, choices=PROVIDERS)
    secret = models.TextField()
    last4 = models.CharField(max_length=4)
    # The model this key reads with, when the organiser names one; blank uses
    # the provider's default (ai_providers.PROVIDERS[...]['default_model']).
    model = models.CharField(max_length=80, blank=True, default='')
    added_by = models.ForeignKey(Users, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='connected_keys_added')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'provider'], name='one_key_per_user_provider',
                                    condition=models.Q(organization__isnull=True)),
            models.UniqueConstraint(fields=['organization', 'provider'], name='one_key_per_org_provider',
                                    condition=models.Q(organization__isnull=False)),
        ]

    def __str__(self):
        return '%s key ...%s' % (self.provider, self.last4)
