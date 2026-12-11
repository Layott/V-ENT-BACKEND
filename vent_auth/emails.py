"""Every email V-ENT sends, named.

Views used to build their own HTML inline, which is how the platform ended up
sending `<p>Hi,</p>` with a broken image tag pointing at a host that no longer
exists. Each message now has one function here, so a view says what it wants to
send and never how it looks, and the eleven templates under `templates/emails/`
are the only place the design lives.

Nothing in this module raises. A verification code that reaches the database but
not the inbox is recoverable (the user asks for a resend); a signup that 500s
because the mail relay hiccuped is not.
"""
import logging
import os
import re

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

logger = logging.getLogger(__name__)

# Every link and every host name printed in a message comes from here, so the
# day the platform moves host there is one value to change. FRONTEND_URL is
# guarded in settings, so this cannot end up pointing at a dead host.
APP_URL = getattr(settings, 'FRONTEND_URL', 'https://v-ent.co').rstrip('/')
APP_HOST = APP_URL.split('://', 1)[-1]

# The V-ENT mark, embedded in every message rather than linked.
#
# A remote <img> is the easy version and the wrong one: most clients block
# remote images until the reader opts in, so the first thing anyone sees from us
# would be a broken box, and it makes the mail depend on the app being up.
# Attaching the file as a related part with a Content-ID means the image travels
# inside the message and renders on open. Resend is only the relay here - it
# forwards the MIME we build, so this works the same through any SMTP path.
LOGO_PATH = os.path.join(os.path.dirname(__file__), 'assets', 'email_logo.png')
LOGO_CID = 'ventlogo'
_logo_bytes = None


def _logo():
    """The logo file, read once. None if it is missing, which is not fatal."""
    global _logo_bytes
    if _logo_bytes is None:
        try:
            with open(LOGO_PATH, 'rb') as handle:
                _logo_bytes = handle.read()
        except OSError:
            logger.warning('email logo missing at %s; sending without it', LOGO_PATH)
            _logo_bytes = b''
    return _logo_bytes or None


class _RelatedEmail(EmailMultiAlternatives):
    """An email whose multipart/related part says which part is the document.

    RFC 2387 makes `type` a required parameter on multipart/related: it names
    the content type of the root, so a client knows which enclosed part is the
    document and which are the things it refers to. Django builds the tree
    correctly - related wrapping alternative wrapping text and html, plus the
    inline image - but writes a bare `Content-Type: multipart/related;
    boundary=...`.

    Gmail on Android drew the V-ENT mark as a broken image because of it: with
    no root declared it would not resolve `cid:ventlogo` against the sibling
    part. The structure was right and the declaration was not, which is why
    nothing in the send path could see it - the message it built looked correct
    at every level a test walks.

    Done as a subclass rather than by rewriting the message on the way out, so
    what lands in `mail.outbox` is still an EmailMessage with a `.subject` on
    it, which is what every test that checks an email reads.
    """

    def message(self):
        payload = super().message()
        if payload.get_content_subtype() == 'related':
            payload.set_param('type', 'multipart/alternative')
        return payload


def _plain_text(html):
    """A readable text/plain part.

    EmailMultiAlternatives was being handed the HTML as its plain body, so any
    client preferring text got a wall of table markup. Stripping tags is crude
    but it leaves the code, the amount, and the link readable, which is all the
    text part has to do.
    """
    text = re.sub(r'(?is)<(script|style|head).*?</\1>', '', html)
    text = re.sub(r'(?i)<br\s*/?>|</(p|tr|div|h1|h2|table)>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'&nbsp;|&#847;|&zwnj;', ' ', text)
    text = re.sub(r'&copy;', '(c)', text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n\s*\n+', '\n\n', text)
    return text.strip()


TICKET_QR_CID = 'ticket-qr'


def ticket_qr_png(code):
    """The ticket code as a QR, for embedding in the email that carries it.

    The email used to say "the scannable version lives in My Tickets", which is
    true for somebody with an account and false for everybody else: a guest
    buys without one and has no My Tickets to visit. Their email WAS the
    ticket, and it could not be scanned.

    Black on white regardless of the email's dark styling, because a phone
    camera at a gate has to read it off a screen at whatever brightness the
    holder happens to have.
    """
    try:
        import io

        import qrcode

        image = qrcode.make(code, box_size=8, border=2)
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        return buffer.getvalue()
    except Exception:
        # The code is printed as text directly above it, so a failure here
        # costs a scan and never the entry itself.
        logger.exception('could not draw a QR for %r', code)
        return None


def _send(to_address, subject, template, context, inline_images=None):
    """Render `template` and send it. Returns True on success, never raises."""
    from django.template.loader import render_to_string

    context = dict(
        context,
        logo_cid=LOGO_CID if _logo() else '',
        app_url=APP_URL,
        app_host=APP_HOST,
    )

    try:
        html = render_to_string(f'emails/{template}', context)
    except Exception:
        logger.exception('email template %r failed to render for %s', template, to_address)
        return False

    try:
        message = _RelatedEmail(
            subject=subject,
            body=_plain_text(html),
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None),
            to=[to_address],
        )
        message.attach_alternative(html, 'text/html')

        attachments = []
        logo = _logo()
        if logo:
            attachments.append((LOGO_CID, logo, 'v-ent.png'))
        for cid, payload, filename in (inline_images or []):
            if payload:
                attachments.append((cid, payload, filename))

        if attachments:
            from email.mime.image import MIMEImage

            # multipart/related wraps the alternative parts and the images,
            # which is what lets `cid:` resolve. Marked inline so no client
            # lists them as attachments.
            message.mixed_subtype = 'related'
            for cid, payload, filename in attachments:
                image = MIMEImage(payload, 'png')
                image.add_header('Content-ID', f'<{cid}>')
                image.add_header('Content-Disposition', 'inline', filename=filename)
                message.attach(image)

        message.send(fail_silently=False)
        logger.info('sent %r to %s', template, to_address)
        return True
    except Exception:
        logger.exception('send failed: %r to %s', template, to_address)
        return False


def _expiry_label():
    """How long a verification token lasts, in the words the email uses."""
    minutes = getattr(settings, 'VERIFICATION_TOKEN_MINUTES', 120)
    hours = minutes // 60
    if hours >= 1:
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    return f"{minutes} minutes"


def _first_name(user):
    full = (getattr(user, 'full_name', '') or '').strip()
    if full:
        return full.split()[0]
    return getattr(user, 'username', None) or 'there'


# ---------------------------------------------------------------------------
# Getting in
# ---------------------------------------------------------------------------

def send_verify_email(to_address, *, name, code=None, verify_url=None, resend=False):
    """Confirm an address, by typed code or by one-tap link.

    Two flows share this message and they are not interchangeable. Signup
    verifies by link, so it passes `verify_url` and no code - its token is a
    URL token, and printing one as a code hands the reader forty characters
    with no screen to type them into. The email-first flow passes a real
    six-digit `code`. Whichever arrives is the one the email shows.
    """
    subject = 'Confirm your email to finish signing up'
    if resend:
        subject = 'Your V-ENT verification link' if verify_url else 'Your V-ENT verification code'
    return _send(
        to_address,
        subject,
        'verify_email.html',
        {'name': name, 'code': code, 'expires_in': _expiry_label(), 'verify_url': verify_url},
    )


def send_welcome(to_address, *, name):
    return _send(to_address, 'Welcome to V-ENT', 'welcome.html', {'name': name})


def send_waitlist_claim(to_address, *, name, username, position, claim_url, hold_days):
    """Launch-day invitation to a pre-launch reserver.

    Promises exactly two things, because both are free: the username they
    reserved, and a permanent founding-member number. No coin bonus is mentioned
    - coins exist only when somebody buys them.
    """
    return _send(
        to_address,
        'V-ENT is open. Claim your account',
        'waitlist_claim.html',
        {
            'name': name,
            'username': username,
            'position': position,
            'claim_url': claim_url,
            'hold_days': hold_days,
        },
    )


def send_invitation(to_address, *, what, who, role, join_url, message=''):
    """An invitation to somebody who may have no V-ENT account at all.

    CEO, 7 September 2026: invites go to email addresses, not only to handles.
    For somebody already here this is a courtesy beside the in-app
    notification; for somebody who is not, it is the ONLY delivery, so it has
    to carry enough to act on: what they are being invited to, by whom, as
    what, and one link.

    `what` is the thing - an organisation, a team, an event. Named plainly
    rather than templated per kind, because one email that says the truth beats
    three that drift apart.
    """
    return _send(
        to_address,
        '%s invited you to join %s' % (who, what),
        'invitation.html',
        {
            'what': what,
            'who': who,
            'role': role,
            'join_url': join_url,
            'message': message,
        },
    )


def send_password_reset(to_address, *, name, code, reset_url=None, resend=False):
    return _send(
        to_address,
        'Your new V-ENT password reset code' if resend else 'Your V-ENT password reset code',
        'reset_password.html',
        {'name': name, 'code': code, 'expires_in': _expiry_label(), 'reset_url': reset_url},
    )


def send_verify_new_email(to_address, *, name, code, old_email):
    return _send(
        to_address,
        'Confirm your new V-ENT address',
        'verify_new_email.html',
        {'name': name, 'code': code, 'expires_in': _expiry_label(),
         'new_email': to_address, 'old_email': old_email},
    )


def send_waitlist_welcome(to_address):
    return _send(to_address, 'You are on the V-ENT waitlist', 'waitlist_welcome.html', {})


# ---------------------------------------------------------------------------
# Playing
# ---------------------------------------------------------------------------

def send_tournament_registered(user, tournament, *, entry_paid_vc=0):
    """Confirmation that a slot is held. Sent once, on a confirmed registration."""
    starts = tournament.start_date_and_time
    rows = [
        ('Game', tournament.tournament_game.game_title if tournament.tournament_game else 'To be announced'),
        ('Starts', starts.strftime('%d %b %Y, %H:%M') if starts else 'To be announced'),
        ('Format', tournament.bracket_type or 'Single elimination'),
    ]
    if entry_paid_vc:
        rows.append(('Entry paid', f'{int(entry_paid_vc):,} VC', '#D4AF37'))
    pool = tournament.prize_pool_coins
    if pool:
        rows.append(('Prize pool', f'{pool:,} VC', '#D4AF37'))

    return _send(
        user.email,
        f'You are in: {tournament.tournament_title}',
        'tournament_registered.html',
        {
            'name': _first_name(user),
            'tournament': tournament.tournament_title,
            'starts': starts.strftime('%d %b, %H:%M') if starts else 'soon',
            # The slug, never the key. This link is emailed, so it outlives
            # every other copy of the address and gets forwarded.
            'bracket_url': f'{APP_URL}/tournaments/{tournament.slug or tournament.tournament_id}',
            'rows': rows,
        },
    )


def send_ticket_purchased(ticket):
    """One email per ticket, because each ticket admits one person by its code."""
    from vent_event.serializers import map_search_url
    event = ticket.event
    starts = event.start_date
    # The venue name and the address, because "Eko Convention Centre" is what
    # somebody asks a driver for and the street is what the driver needs.
    where = ', '.join(p for p in (event.venue_name, event.location) if p) or 'Online'
    rows = [
        ('Tier', ticket.tier.name),
        ('Venue', where),
        ('Doors', starts.strftime('%d %b %Y, %H:%M') if starts else 'To be announced'),
        ('Paid', f'{int(ticket.price_vc):,} VC', '#D4AF37'),
    ]
    # A guest has no account, so the email IS their ticket. It carries the
    # scannable code rather than pointing at a page they cannot reach.
    # The QR carries V-ENT's seal over the code, as the holder's page does
    # (inbox 525); the code under it stays readable to type at the door.
    from vent_event import ticket_seal
    qr = ticket_qr_png(ticket_seal.seal(ticket.code))
    return _send(
        ticket.attendee_email or ticket.user.email,
        f'Your ticket for {event.name}',
        'ticket_purchased.html',
        {
            'name': ticket.attendee_name or _first_name(ticket.user),
            'event': event.name,
            'code': ticket.code,
            'qr_cid': TICKET_QR_CID if qr else '',
            'has_account': bool(ticket.user_id),
            'ticket_url': f'{APP_URL}/events/my-tickets',
            'find_url': f'{APP_URL}/events/find-ticket',
            # Only when the organiser turned it on. Offering a check-in link
            # for an event that scans at the door sends somebody to a page
            # that refuses them, which is worse than not mentioning it.
            'check_in_url': (f'{APP_URL}/events/check-in/{ticket.code}'
                             if event.self_check_in else ''),
            # Getting there. `directions` is what a map cannot tell you: which
            # gate, where to park, what to bring.
            'map_url': event.map_link or map_search_url(event),
            'directions': event.directions,
            'rows': rows,
        },
        inline_images=[(TICKET_QR_CID, qr, 'ticket-qr.png')],
    )


# ---------------------------------------------------------------------------
# Money
# ---------------------------------------------------------------------------

def _payout_destination(withdrawal):
    """Where a payout went, in the same words every other screen uses."""
    from . import payouts

    return payouts.describe_destination(withdrawal)


def send_payout_approved(withdrawal, *, amount_ngn):
    """One payout, two destinations, and the words are not interchangeable.

    A USDT payout does not go "to your bank", and it does not arrive as a
    number of naira. There is no USDT rate on this platform that anybody
    transacts on, so this email states the coins and where they went and
    invents nothing. Quoting a naira figure for a crypto payment would be a
    number nobody can stand behind.
    """
    from . import payouts
    from .models import WithdrawalRequest

    user = withdrawal.wallet.user
    where = payouts.describe_destination(withdrawal)
    crypto = withdrawal.method == WithdrawalRequest.METHOD_USDT

    if crypto:
        rows = [
            ('Amount', f'{withdrawal.amount:,} VC', '#D4AF37'),
            ('Sent to', where),
            ('Reference', withdrawal.payout_reference or f'WDR-{withdrawal.id}'),
            ('Arrives', 'once the network confirms it'),
        ]
        intro = 'your payout has been approved and is on its way to your crypto address.'
    else:
        rows = [
            ('Amount', f'{withdrawal.amount:,} VC', '#D4AF37'),
        ]
        fee = int(withdrawal.fee_ngn or 0)
        if fee > 0:
            rows.append(('Service fee', f'NGN {fee:,}'))
        rows += [
            ('You receive', f'NGN {amount_ngn:,}', '#4CAF50'),
            ('Bank', f'{withdrawal.bank_name} {withdrawal.account_number}'),
            ('Reference', withdrawal.payout_reference or f'WDR-{withdrawal.id}'),
            ('Arrives', 'within 1 to 3 business days'),
        ]
        intro = 'your withdrawal has been approved and sent to your bank.'

    return _send(
        user.email,
        'Your withdrawal is on the way',
        'payout_processed.html',
        {
            'name': _first_name(user),
            'headline': 'Your withdrawal is on the way',
            'state': 'approved',
            'rejected': False,
            'intro': intro,
            'amount_ngn': '' if crypto else f'NGN {amount_ngn:,}',
            'rows': rows,
        },
    )


def send_payout_address_code(user, row):
    """The code that proves a crypto payout address belongs to this account.

    It goes to the mailbox, not to the session, and that is the whole point: a
    stolen session cannot add a destination without also holding the email. A
    chain payment does not reverse, so the only place to be careful is before
    the address exists.
    """
    from .models import PayoutAddress

    return _send(
        user.email,
        'Confirm a payout address',
        'payout_address_code.html',
        {
            'name': _first_name(user),
            'preheader': 'Code to confirm %s' % row.short,
            'code': row.confirm_code,
            'note': 'Expires in 30 minutes.',
            'address': row.address,
            'network_label': dict(PayoutAddress.NETWORK_CHOICES).get(
                row.network, row.network),
        },
    )


def send_payout_rejected(withdrawal, *, reason):
    user = withdrawal.wallet.user
    return _send(
        user.email,
        'We could not process your withdrawal',
        'payout_processed.html',
        {
            'name': _first_name(user),
            'headline': 'We could not process that withdrawal',
            'state': 'rejected',
            'rejected': True,
            'intro': 'your withdrawal request was not approved, and every coin is back in your wallet.',
            'reason': reason or 'No reason was recorded. Contact support and we will explain.',
            'rows': [
                ('Amount returned', f'{withdrawal.amount:,} VC', '#D4AF37'),
                # Where it WOULD have gone. Naming a bank on a refused crypto
                # payout is the kind of wrong detail that makes somebody
                # doubt the rest of the message.
                ('Destination', _payout_destination(withdrawal)),
                ('Reference', f'WDR-{withdrawal.id}'),
            ],
        },
    )


def send_kyc_approved(user):
    return _send(
        user.email,
        'Your identity has been verified',
        'kyc_result.html',
        {
            'name': _first_name(user),
            'approved': True,
            'headline': 'Identity verified',
            'preheader': 'Your ID check passed. Withdrawals are unlocked.',
            'intro': 'your document checked out.',
            'cta': 'View my wallet',
        },
    )


def send_kyc_rejected(user, *, reason):
    return _send(
        user.email,
        'We need a clearer copy of your ID',
        'kyc_result.html',
        {
            'name': _first_name(user),
            'approved': False,
            'headline': 'We need a clearer document',
            'preheader': 'Your ID check did not pass. Here is what to fix.',
            'intro': 'we could not verify the document you sent.',
            'reason': reason or 'The document could not be read. Retake the photo in good light '
                                'with all four corners visible.',
            'cta': 'Try again',
        },
    )


def send_login_alert(user, request=None):
    """Tell somebody their account was signed into from somewhere new.

    Only called when the address has not been seen on the account before, and
    only when the account has the alert switched on - it is on by default,
    because the first time this matters is the time nobody expected it.
    """
    try:
        from .models import UserSetting

        # Settings live in one JSON blob keyed by section, so read it that way
        # rather than expecting a column that does not exist.
        #
        # This read fails open on purpose. If the preference cannot be read, the
        # alert still goes out: telling somebody about a sign-in they did not
        # make is a small annoyance, and staying silent because a lookup errored
        # is how an account gets taken quietly.
        try:
            setting = UserSetting.objects.filter(user=user).first()
            if setting is not None:
                security = (setting.data or {}).get('security') or {}
                if isinstance(security, dict) and security.get('login_alerts') is False:
                    return False
        except Exception:
            logger.warning('could not read login alert preference; sending anyway', exc_info=True)

        latest = user.login_events.first() if hasattr(user, 'login_events') else None

        # The country, and deliberately not the city.
        #
        # CEO, 30 August 2026, on an alert that placed a Lagos sign-in in
        # Ilorin: "the ilorik there is wrong". It was, and it will keep being
        # wrong: an address on a mobile network belongs to the carrier's
        # gateway, not to the handset, so the city is the city of whichever
        # exchange the traffic came out of. Nigerian mobile data routinely
        # resolves hundreds of kilometres from the person holding the phone.
        #
        # That matters more here than anywhere else the guess is used. This
        # email exists so somebody can answer "was that me?", and a city they
        # have never been to answers "no" for a sign-in that was theirs. A
        # security alert that cries wolf gets ignored, and then the real one is
        # ignored too. The country is coarse enough to usually be right, and
        # the device and the time are what actually identify the session.
        country = getattr(latest, 'country', '') or ''
        rows = [
            ('When', latest.created_at.strftime('%d %b %Y, %H:%M') if latest else 'Just now'),
            ('Country', country or 'Could not tell'),
            ('IP address', getattr(latest, 'ip', '') or 'Unknown'),
            ('Device', _short_agent(getattr(latest, 'user_agent', ''))),
        ]
        return _send(
            user.email.strip().lower(),
            'New sign-in to your V-ENT account',
            'login_alert.html',
            {
                'name': user.full_name or user.username,
                'rows': rows,
                'reset_url': f'{APP_URL}/forgot-password',
                # Said out loud rather than left for the reader to work out
                # after they have already been alarmed.
                'note': ('The country is worked out from the network address. '
                         'On mobile data it is your network provider, which can '
                         'be some way from where you are.'),
            },
        )
    except Exception:
        logger.exception('login alert failed for %s', getattr(user, 'email', '?'))
        return False


def _short_agent(agent):
    """A user agent string, reduced to something a person can read."""
    if not agent:
        return 'Unknown device'
    browsers = [('Edg/', 'Edge'), ('OPR/', 'Opera'), ('Chrome/', 'Chrome'),
                ('Firefox/', 'Firefox'), ('Safari/', 'Safari')]
    systems = [('Windows NT 10', 'Windows'), ('Windows', 'Windows'), ('Android', 'Android'),
               ('iPhone', 'iPhone'), ('iPad', 'iPad'), ('Mac OS X', 'Mac'), ('Linux', 'Linux')]
    browser = next((label for token, label in browsers if token in agent), 'Unknown browser')
    system = next((label for token, label in systems if token in agent), 'Unknown device')
    return f'{browser} on {system}'


def send_partner_application_received(partner):
    """Acknowledge an application, and be clear that nothing is granted yet."""
    try:
        return _send(
            partner.contact_email,
            'We have your V-ENT partner application',
            'partner_status.html',
            {
                'name': partner.contact_name or partner.name,
                'heading': 'Application received',
                'intro': (
                    f'we have your application for {partner.name}. An admin reviews it before '
                    'any access is granted, and you will hear from us either way.'
                ),
                'rows': [
                    ('Partner', partner.name),
                    ('Access requested', ', '.join(partner.requested_scopes) or 'None specified'),
                    ('Sign-in with V-ENT', 'Requested' if partner.sso_status == 'requested' else 'Not requested'),
                ],
                'body': '',
                'cta_url': f'{APP_URL}/partners',
                'cta_label': 'Open the partner area',
            },
        )
    except Exception:
        logger.exception('partner application email failed')
        return False


def send_partner_credentials(partner, key, secret):
    """Send a partner the key that was just issued to them.

    The secret is stored as a hash, so this is the only moment it can be handed
    over - and doing it by hand, out of a console, is how AFC's key ended up
    revoked ten seconds after it was created.

    It goes to the contact address on the application, which is the address that
    asked for access. Nothing else in the platform ever emails a secret, and
    nothing else should.
    """
    try:
        return _send(
            partner.contact_email,
            'Your V-ENT API key',
            'partner_status.html',
            {
                'name': partner.contact_name or partner.name,
                'heading': 'Your API key',
                'intro': (
                    'here is the key for %s. This is the only time the secret is '
                    'shown - we store a hash of it and cannot send it again. Keep '
                    'it on your server and never in a browser.' % partner.name
                ),
                'rows': [
                    ('Key', '%s%s.%s' % (key.PREFIX, key.key_id, secret)),
                    ('Scopes', ', '.join(key.scopes) or 'None'),
                    ('Rate limit', '%s requests a minute' % key.rate_limit_per_minute),
                ],
                'body': (
                    'Send it as: Authorization: Bearer <the key above>. '
                    'If it is ever exposed, ask us to rotate it and the old one '
                    'stops working immediately.'
                ),
                'cta_url': f'{APP_URL}/partners/docs',
                'cta_label': 'Read the API documentation',
            },
        )
    except Exception:
        logger.exception('partner credentials email failed')
        return False


def send_partner_decision(partner):
    """Tell a partner what was decided, and exactly what they may read."""
    approved = partner.status == 'approved'
    try:
        return _send(
            partner.contact_email,
            f'Your V-ENT partner application was {partner.status}',
            'partner_status.html',
            {
                'name': partner.contact_name or partner.name,
                'heading': 'Partner access approved' if approved else f'Partner application {partner.status}',
                'intro': (
                    'your partner account is live. The scopes below are what your keys can read.'
                    if approved else
                    f'your application for {partner.name} was {partner.status}.'
                ),
                'rows': [
                    ('Partner', partner.name),
                    ('Status', partner.status.title()),
                    ('Scopes granted', ', '.join(partner.approved_scopes) or 'None'),
                ],
                'body': partner.review_note or '',
                'cta_url': f'{APP_URL}/partners',
                'cta_label': 'Open the partner area',
            },
        )
    except Exception:
        logger.exception('partner decision email failed')
        return False


KICKER = {
    'tournaments': 'Tournaments', 'teams': 'Teams', 'events': 'Events',
    'wallet': 'Wallet', 'mentions': 'Community', 'followers': 'Community',
    'dms': 'Messages', 'marketplace': 'Marketplace', 'anime': 'Anime',
    'account': 'Your account',
}


def send_notification(notification, row_id):
    """A notification the person asked to have by email (Settings, Notifications).

    CEO, 30 September 2026: every switch must work as each person set it. This
    is the email half of the grid; `views_notifications.create_notification`
    decides whether to call it.
    """
    user = notification.user
    if not getattr(user, 'email', ''):
        return False
    link = notification.link or '/notifications'
    url = link if link.startswith('http') else f'{APP_URL}{link}'
    return _send(
        user.email,
        notification.title,
        'notification.html',
        {
            'title': notification.title,
            'body': notification.body,
            'kicker': KICKER.get(row_id, 'V-ENT'),
            'preheader': (notification.body or notification.title)[:120],
            'url': url,
            'button': 'Open on V-ENT',
            'settings_url': f'{APP_URL}/settings?panel=notifications',
        },
    )


def send_event_announcement(to_address, *, event, subject, body):
    """One message from an organiser to one ticket holder.

    Sent per address rather than as one email with everybody in bcc, because a
    bcc list is one mistake away from publishing the attendee list of an event,
    and that list is the thing people handed over an address to be on rather
    than to be shown.
    """
    return _send(
        to_address,
        subject,
        'event_announcement.html',
        {
            'subject': subject,
            'body': body,
            'event': event.name,
            'preheader': (body or '')[:120],
            'event_url': f'{APP_URL}/events/{event.slug or event.event_id}',
        },
    )


def send_tournament_announcement(to_address, *, tournament, subject, body):
    """One message about a tournament to one person registered for it.

    The same shape as `send_event_announcement`, and per address for the same
    reason: a bcc list is one mistake away from publishing who is in the
    bracket, and a tournament entry list is somebody's own information.
    """
    return _send(
        to_address,
        subject,
        'tournament_announcement.html',
        {
            'subject': subject,
            'body': body,
            'tournament': tournament.tournament_title,
            'preheader': (body or '')[:120],
            'tournament_url': '%s/tournaments/%s' % (
                APP_URL, tournament.slug or tournament.tournament_id),
        },
    )


def send_tournament_welcome(user, tournament, *, message):
    """The welcome an entrant gets when their place is confirmed (inbox 663).

    `message` is the organiser's own words or the default sentence, decided
    once in vent_tournament/welcome.py. Plain, no tracking.
    """
    subject = 'Welcome to %s' % tournament.tournament_title
    return _send(
        user.email,
        subject,
        'tournament_welcome.html',
        {
            'subject': subject,
            'name': _first_name(user),
            'body': message,
            'tournament': tournament.tournament_title,
            'preheader': (message or '')[:120],
            'tournament_url': '%s/tournaments/%s' % (
                APP_URL, tournament.slug or tournament.tournament_id),
        },
    )


def send_discord_reconnect(user, typed_handle, intro, body):
    """Ask somebody to reconnect a Discord handle that was typed in by hand.

    CEO, 7 September 2026: "send those guys custom mails".

    `intro` and `body` are passed in rather than built here because these were
    written per person: one of the three had pasted a server INVITE where a
    username goes, and a sentence naming that is recognisable in a way no
    template string is. A mailshot dressed as a personal note is worse than an
    obvious mailshot.

    `typed_handle` is quoted back verbatim so the reader can see for themselves
    what is on their profile.
    """
    return _send(
        user.email,
        'Reconnect your Discord so V-ENT can message you there',
        'discord_reconnect.html',
        {
            'heading': 'Your Discord is not quite connected',
            'name': user.full_name or user.username,
            'intro': intro,
            'what_we_have': typed_handle,
            'body': body,
            'cta_url': f'{APP_URL}/settings?panel=linked',
            'cta_label': 'Connect Discord',
        },
    )


def send_checkout_unfinished(row):
    """One reminder to somebody who reached the payment page and never paid.

    Sent because an organiser pressed a button, never on a schedule. The
    address was given in order to pay for a ticket, and one message about that
    same purchase is the most it was given for. `AbandonedCheckout.reminded_at`
    is what stops a second.
    """
    event = row.event
    starts = event.start_date
    return _send(
        row.email,
        'You did not finish your %s tickets' % event.name,
        'checkout_unfinished.html',
        {
            'event': event.name,
            'quantity': row.quantity,
            'tier': row.tier.name if row.tier_id else 'Ticket',
            'when': (starts.strftime('%d %b %Y, %H:%M') if starts
                     else 'Date to be announced'),
            'event_url': '%s/events/%s' % (APP_URL, event.slug or event.event_id),
        })
