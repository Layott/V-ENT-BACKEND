"""Adding somebody to help run a tournament: the one place the rule lives.

Two doors add a helper: the console's staff panel (views_staff.staff) and the
creation wizard (build list B5, inbox 608-4: "the staff and moderators should
be added in the creation"). Both read a username or an email address and the
parts of the tournament the person runs, and both must answer the same way, so
the checking and the adding are here and the doors only translate the result.

`check` decides before anything is written (the wizard checks every name before
it creates the tournament, so a mistyped username is refused on the wizard's
own step rather than after publishing). `add` writes once the tournament exists.
"""
from vent_auth.invites import invitee_for, offer_role

from .access import PermissionsError, clean_permissions
from .models import TournamentStaff

MAX_IN_WIZARD = 30


class StaffError(ValueError):
    MESSAGES = {
        'USERNAME_REQUIRED': 'Say who, by username or email.',
        'USER_NOT_FOUND': 'There is no account with that username.',
        'PERMISSIONS_REQUIRED': 'Choose at least one part of the tournament for them to run.',
        'UNKNOWN_PERMISSION': 'That is not one of the parts of a tournament a helper can run.',
        'ALREADY_ORGANISER': 'That is the organiser; they can already enter results.',
        'STAFF_NOT_A_LIST': 'Send the helpers as a list.',
        'TOO_MANY_STAFF': 'Add at most %d helpers here; more can be added from the console.' % MAX_IN_WIZARD,
    }

    def __init__(self, code, who=''):
        super().__init__(code)
        self.code, self.who = code, who

    @property
    def message(self):
        return self.MESSAGES.get(self.code, 'That helper could not be added.')


def permissions_from(raw, *, given):
    """The parts asked for. Not given means results only, which is what every
    screen before P7 meant by naming somebody."""
    if not given:
        return ['report']
    try:
        return clean_permissions(raw)
    except PermissionsError as exc:
        raise StaffError(exc.code if exc.code == 'PERMISSIONS_REQUIRED' else 'UNKNOWN_PERMISSION')


def check(raw, permissions, *, organiser_id=None):
    """(person, email, permissions) or StaffError. A real address with nobody
    behind it yet is fine: the role waits for them behind an emailed link."""
    text = str(raw or '').strip()
    if not text:
        raise StaffError('USERNAME_REQUIRED')
    person, email, problem = invitee_for(text)
    if problem:
        raise StaffError('USER_NOT_FOUND', text)
    if person is not None and organiser_id is not None and person.user_id == organiser_id:
        raise StaffError('ALREADY_ORGANISER', text)
    return person, email, permissions


def add(tournament, actor, person, email, permissions):
    """Write it. {'invite': RoleInvite} for somebody not on V-ENT yet, else
    {'row': TournamentStaff, 'made': bool}. Somebody already helping keeps what
    they hold: changing it is PATCH, so a second Add never takes anything away."""
    if person is None:
        from vent_auth.models import RoleInvite
        return {'invite': offer_role(RoleInvite.KIND_TOURNAMENT, tournament, email, 'staff', actor,
                                     scopes=permissions)}
    row, made = TournamentStaff.objects.get_or_create(
        tournament=tournament, user=person,
        defaults={'permissions': permissions, 'added_by': actor})
    if made:
        tell_helper(tournament, actor, person)
    return {'row': row, 'made': made}


def tell_helper(tournament, actor, person):
    """A new helper is told, in the bell and by email, with the way in.

    CEO, inbox 684 (11 December 2026, the Challengers Cup): "it showed them as
    added but nothing was sent to the person's email or their notification on
    the website". Only the emailed invitation (somebody with no account) said
    anything; somebody who already had an account was added in silence and had
    no link to the console, because My tournaments lists only what you created.
    Never raises: the helper is added whether or not the message goes out.
    """
    try:
        from vent_auth.views_notifications import create_notification
        name = tournament.tournament_title or 'a tournament'
        who = getattr(actor, 'username', '') or 'The organiser'
        create_notification(
            person, 'tournament',
            'You are helping run %s' % name,
            '%s added you as a helper on %s. Open the tournament console to start.' % (who, name),
            link=('/tournaments/%s/manage' % tournament.slug) if tournament.slug else '',
            metadata={'tournament': tournament.slug, 'kind': 'staff_added'})
    except Exception:
        import logging
        logging.getLogger(__name__).exception('could not tell helper %s', getattr(person, 'pk', None))


def check_wizard_list(raw, *, organiser_id):
    """The wizard's list, [{who, permissions}], every entry checked. Returns
    [(person, email, permissions)] or raises StaffError naming who."""
    import json
    if raw in (None, ''):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise StaffError('STAFF_NOT_A_LIST')
    if not isinstance(raw, list):
        raise StaffError('STAFF_NOT_A_LIST')
    if len(raw) > MAX_IN_WIZARD:
        raise StaffError('TOO_MANY_STAFF')
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise StaffError('STAFF_NOT_A_LIST')
        who = str(item.get('who') or '').strip()
        if not who or who.lower() in seen:
            continue
        seen.add(who.lower())
        try:
            permissions = permissions_from(item.get('permissions'), given='permissions' in item)
        except StaffError as err:
            raise StaffError(err.code, who)
        out.append(check(who, permissions, organiser_id=organiser_id))
    return out
