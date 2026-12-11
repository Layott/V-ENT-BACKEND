"""One welcome for every new account, whichever door made it.

CEO, 11 December 2026 (inbox 686): a helper signed up with Google and "didn't
even get any notification at all". The welcome email was sent by one legacy
endpoint only; email signup, Google, Discord never sent it. Every place that
creates an account calls `welcome_new_account(user)` once, at creation, and
a returning sign-in never calls it.

Never raises: a mail relay hiccup must not undo a sign-in. Returns True when
the email went out, so the one caller that reports it can still do so.
"""
import logging

from . import emails

logger = logging.getLogger(__name__)

WELCOME_BODY = (
    'Your V-ENT account is ready. Join a tournament, find an event, '
    'and set up your profile and wallet from your home page.'
)


def welcome_new_account(user, *, email_to=None, name=None):
    sent = False
    try:
        to = email_to or user.email
        if to:
            sent = bool(emails.send_welcome(
                to, name=name or user.full_name or user.username))
    except Exception:                                           # noqa: BLE001
        logger.exception('welcome email failed for user %s', getattr(user, 'pk', None))
    try:
        from .views_notifications import create_notification
        create_notification(user, 'system', 'Welcome to V-ENT', WELCOME_BODY,
                            link='/', email=False)
    except Exception:                                           # noqa: BLE001
        logger.exception('welcome notification failed for user %s', getattr(user, 'pk', None))
    return sent
