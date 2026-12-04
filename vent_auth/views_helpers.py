import re
import logging
import os
import random
import string
import requests
from io import BytesIO
from django.conf import settings
from PIL import Image, ImageDraw, ImageFont
from .models import Users, UserWallet

logger = logging.getLogger(__name__)


# Cross-platform font resolution for the generated default avatar.
# Ordered by preference: bundled repo font first (works everywhere), then the
# fonts that ship by default on the common host OSes, then Pillow's built-in
# bitmap font as a last resort. This must never raise on Linux (prod EC2).
_BUNDLED_FONT = os.path.join(settings.BASE_DIR, 'assets', 'fonts', 'Inter-Bold.ttf')
_FONT_CANDIDATES = [
    _BUNDLED_FONT,
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',      # Debian/Ubuntu (EC2)
    '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
    '/usr/share/fonts/truetype/freefont/FreeSansBold.ttf',
    '/Library/Fonts/Arial Bold.ttf',                            # macOS
    'C:\\Windows\\Fonts\\arialbd.ttf',                          # Windows
]


def _load_avatar_font(size=40):
    """Return a usable PIL font, trying bundled + system fonts, never raising."""
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size=size)
        except (OSError, IOError):
            continue
    # Pillow >= 10.1 can scale the built-in bitmap font; older falls back to 1x.
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def generate_wallet_id():
    """Generate a unique 10-digit wallet ID."""
    return str(random.randint(10**9, 10**10 - 1))


def create_user_wallet(user):
    """Create the user's wallet and return it.

    Returned the string "Wallet created successfully" before, which no caller
    used and which made the function awkward to reuse.
    """
    while True:
        wallet_id = generate_wallet_id()
        if not UserWallet.objects.filter(user_wallet_id=wallet_id).exists():
            break

    return UserWallet.objects.create(user=user, user_wallet_id=wallet_id)


def get_or_create_user_wallet(user):
    """The user's wallet, creating it if it is missing.

    Wallets were only created at email verification, so any account that
    reached an authenticated screen without going through that path had none -
    and the wallet endpoints answered 401 "Invalid or expired session token",
    which signed the user out of the whole app. A missing wallet is not an
    authentication failure; it is a row we can create.
    """
    wallet = UserWallet.objects.filter(user=user).first()
    if wallet is not None:
        return wallet
    # Two requests on a first screen (the home page asks for the balance and
    # the history at once) both found no wallet and both made one; the second
    # broke the one-wallet-per-person rule and answered 500 (venue copy walk,
    # 4 December 2026). Whoever loses the race reads the winner's wallet.
    from django.db import IntegrityError, transaction
    try:
        with transaction.atomic():
            return create_user_wallet(user)
    except IntegrityError:
        return UserWallet.objects.get(user=user)


def send_email(to_address, subject, html_body):
    """Send one HTML email through whatever backend settings configure.

    This used to open a hardcoded connection to smtp.gmail.com:465 with
    credentials from EMAIL_ADDRESS/EMAIL_PASSWORD, ignoring Django's mail
    settings entirely, and swallow every exception. In production that meant
    signup answered "Verification link sent to email" while nothing was sent
    and nothing was logged.

    Now it uses the configured backend - on the server that is the local
    Postfix, which relays to the mail provider - and failures are logged.
    Callers still get True/False so no existing flow changes shape.
    """
    from django.conf import settings
    from django.core.mail import EmailMultiAlternatives

    try:
        message = EmailMultiAlternatives(
            subject=subject,
            body=html_body,
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None),
            to=[to_address],
        )
        message.attach_alternative(html_body, 'text/html')
        message.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('send_email failed for %s (subject=%r)', to_address, subject)
        return False

def generate_session_token(length=16):
    """Generate a random 16-character token"""
    characters = string.ascii_letters + string.digits
    return ''.join(random.choice(characters) for _ in range(length))


def create_default_profile_picture(full_name):
    image = Image.new('RGB', (100, 100), color='#46484F')
    draw = ImageDraw.Draw(image)

    font = _load_avatar_font(size=40)

    names = (full_name or '').split()
    initials = ''.join(name[0].upper() for name in names[:2]) or 'V'

    text_bbox = draw.textbbox((0, 0), initials, font=font)
    text_width = text_bbox[2] - text_bbox[0]
    text_height = text_bbox[3] - text_bbox[1]

    width, height = image.size
    x = (width - text_width) / 2
    y = (height - text_height) / 2

    draw.text((x, y), initials, fill='#ED1C24', font=font)

    temp_image = BytesIO()
    image.save(temp_image, format='PNG')
    temp_image.seek(0)

    return temp_image


def generate_unique_username(email):
    base_username = email.split('@')[0]
    username = base_username
    counter = 1

    while Users.objects.filter(username=username).exists():
        suffix = ''.join(random.choices(string.digits, k=3))
        username = f"{base_username}_{suffix}"
        counter += 1

    return username


def download_image_from_url(url):
    response = requests.get(url)
    if response.status_code == 200:
        return BytesIO(response.content)
    raise Exception("Failed to download profile picture.")


def session_timeout_minutes():
    """Minutes of INACTIVITY before a login_session_token stops being valid.

    Inactivity, not age. `login_session_created_at` is moved forward while
    somebody is using the account (see
    `vent_auth.middleware_session.SessionActivityMiddleware`), so this window
    measures the gap since they were last here rather than the time since they
    signed in. Before that change, a person working steadily was signed out
    mid-task the moment the window elapsed, which is what it was reported as.

    Centralised so the window is one setting rather than the same literal
    repeated in eighteen places, which is how it ended up meaning "two hours"
    everywhere long after that stopped being a sensible answer.
    """
    from django.conf import settings
    return int(getattr(settings, 'SESSION_TOKEN_TIMEOUT_MINUTES', 60 * 24 * 14))


# ---------------------------------------------------------------------------
# Usernames
# ---------------------------------------------------------------------------
# One place decides what a username may be, because there are four ways to get
# one (signup, save-username, a waitlist claim, and changing it in settings) and
# they disagreed. Two rules matter:
#
#   1. Case does not create a new name. `Layott` and `layott` are the same
#      person's handle, so the second one cannot be taken. MySQL's
#      utf8mb4_unicode_ci collation already refuses it at the unique index; the
#      application checks too, so the error is a message rather than a 500.
#
#   2. Plain characters only. Styled unicode - the mathematical alphanumerics
#      people paste as "fonts", zero-width joiners, right-to-left overrides -
#      renders as letters but is not letters, and it is how somebody
#      impersonates a name that is already taken.

USERNAME_MIN = 3
USERNAME_MAX = 20
USERNAME_PATTERN = re.compile(r'^[a-z0-9_]+$')


def normalize_username(raw):
    """Lowercase and strip. The stored form is the compared form."""
    return (raw or '').strip().lower()


def username_problem(raw):
    """Why this username cannot be used, or None if it can.

    Returns a sentence meant to be shown to the person typing it.
    """
    name = normalize_username(raw)
    if not name:
        return 'Choose a username.'
    if len(name) < USERNAME_MIN:
        return f'A username needs at least {USERNAME_MIN} characters.'
    if len(name) > USERNAME_MAX:
        return f'A username can be at most {USERNAME_MAX} characters.'
    if not USERNAME_PATTERN.match(name):
        return 'Use letters, numbers and underscores only - no spaces, symbols or styled fonts.'
    return None


def username_taken(raw, *, exclude_user=None):
    """True when somebody else already holds this handle, ignoring case."""
    from .models import Users, WaitlistReservation

    name = normalize_username(raw)
    users = Users.objects.filter(username__iexact=name)
    if exclude_user is not None:
        users = users.exclude(pk=exclude_user.pk)
    if users.exists():
        return True

    # A handle held by an unclaimed waitlist reservation is not free either.
    return WaitlistReservation.objects.filter(
        username__iexact=name, claimed_at__isnull=True,
    ).exists()


def username_refusal(raw, *, email=None, exclude_user=None):
    """Why this handle cannot be used, said precisely. `None` when it is free.

    Returns `(code, message, data)`. The code is what gets translated; the
    message is the English fallback; `data` carries anything the sentence names.

    CEO, 1 September: "if there is a username that was saved during the waitlist
    time and it is inputted, dont just show this username has been taken, tell
    them that the taken username is one of the unique ones taken during the
    waitlist."

    The reason this matters is that "that username is taken" invites somebody to
    keep trying variations of a name they will never get, and it reads as though
    a stranger beat them to it. 102 people reserved a handle before launch, and
    those names were gone before the platform opened. Somebody typing one is
    owed the actual explanation, which is also the one that tells a returning
    waitlist member "that is your own name, go and claim it" rather than sending
    them off to invent a new one.

    Four outcomes, and they are genuinely different situations:

    | Reserved, still held, not by you | it may come back when the hold lapses |
    | Reserved and since claimed       | it is that person's account now       |
    | Reserved, hold lapsed, now free  | no refusal at all                     |
    | Taken by an ordinary account     | the plain message, unchanged          |
    """
    from .models import Users, WaitlistReservation

    name = normalize_username(raw)
    if not name:
        return None

    reservation = WaitlistReservation.objects.filter(username__iexact=name).first()

    # The reserver themselves is never refused their own name. Matched by
    # address, because that is the only thing the waitlist actually captured.
    theirs = bool(
        reservation and email
        and reservation.email.lower() == str(email).strip().lower())

    holder = Users.objects.filter(username__iexact=name)
    if exclude_user is not None:
        holder = holder.exclude(pk=exclude_user.pk)
    holder = holder.first()

    if holder is not None:
        # Somebody has it. If the name was ever reserved on the waitlist, say
        # so, whatever the reservation row's bookkeeping says.
        #
        # This checks the reservation EXISTS rather than that `claimed_at` was
        # written. Found on production: `layott` is a reserved handle whose
        # reserver holds the account, and the claim was never recorded, so the
        # platform could not tell "the reserver has it" from "a stranger took
        # it" and fell back to the plain message - the exact thing the CEO asked
        # to stop saying. The reservation existing is the fact that matters; the
        # claim timestamp is bookkeeping, and bookkeeping that was not done is
        # not evidence that the thing did not happen.
        if reservation is not None:
            return ('USERNAME_TAKEN_WAITLIST',
                    'That name was one of the handles reserved before launch '
                    'on the V-ENT waitlist, and it belongs to an account now. '
                    'Please choose another.',
                    {'username': name})
        return ('USERNAME_ALREADY_TAKEN', 'Username already taken',
                {'username': name})

    if reservation is not None and reservation.holds_username() and not theirs:
        return ('USERNAME_RESERVED',
                'That name is one of the handles reserved before launch on the '
                'V-ENT waitlist. It is being held for the member who reserved '
                'it. Please choose another.',
                {'username': name})

    # Either no reservation, or one whose hold has lapsed with nobody holding
    # the name. A lapsed hold puts the handle back in the open pool, which is
    # the whole reason the hold has a deadline.
    return None
