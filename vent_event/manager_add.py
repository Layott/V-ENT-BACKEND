"""Adding somebody to help run an event: the one place the rule lives.

The event twin of vent_tournament/staff_add.py. Two doors add a manager: the
event console (views_promos.event_managers) and the creation wizard (build list
B5, inbox 608-4: "the staff and moderators should be added in the creation").
`check` decides before anything is written; `add` writes once the event exists.
"""
import json

from vent_auth.invites import invitee_for, offer_role

ROLES = ('manager', 'door')
MAX_IN_WIZARD = 30


class ManagerError(ValueError):
    MESSAGES = {
        'USERNAME_REQUIRED': 'Say who, by username or email.',
        'USER_NOT_FOUND': 'There is no account with that username.',
        'VALIDATION_FAILED': 'That is not a role on an event.',
        'ALREADY_THE_ORGANIZER': 'They already own this event.',
        'STAFF_NOT_A_LIST': 'Send the helpers as a list.',
        'TOO_MANY_STAFF': 'Add at most %d helpers here; more can be added from the console.' % MAX_IN_WIZARD,
    }

    def __init__(self, code, who='', message=None):
        super().__init__(code)
        self.code, self.who = code, who
        self._message = message

    @property
    def message(self):
        return self._message or self.MESSAGES.get(self.code, 'That helper could not be added.')


def check(raw, role, *, organiser_id=None):
    """(person, email, role) or ManagerError."""
    text = str(raw or '').strip()
    if not text:
        raise ManagerError('USERNAME_REQUIRED')
    role = role or 'manager'
    if role not in ROLES:
        raise ManagerError('VALIDATION_FAILED', text)
    person, email, problem = invitee_for(text)
    if problem:
        raise ManagerError('USER_NOT_FOUND', text, problem)
    if person is not None and organiser_id is not None and person.user_id == organiser_id:
        raise ManagerError('ALREADY_THE_ORGANIZER', text)
    return person, email, role


def add(event, actor, person, email, role):
    """{'invite': RoleInvite} for somebody not on V-ENT yet, else
    {'manager': EventManager, 'made': bool}. Adding somebody again sets the
    role asked for."""
    from .models import EventManager
    if person is None:
        from vent_auth.models import RoleInvite
        return {'invite': offer_role(RoleInvite.KIND_EVENT, event, email, role, actor)}
    manager, made = EventManager.objects.get_or_create(
        event=event, user=person, defaults={'role': role, 'added_by': actor})
    changed = False
    if not made and manager.role != role:
        manager.role = role
        manager.save(update_fields=['role'])
        changed = True
    if made or changed:
        tell_helper(event, actor, person, role)
    return {'manager': manager, 'made': made}


def tell_helper(event, actor, person, role):
    """A new helper is told, in the bell and by email, with the way in.

    The event twin of vent_tournament/staff_add.tell_helper (inbox 684, 692,
    11 December 2026): somebody added to an event, or moved between the door
    and managing it, was changed in silence and had no link to what they had
    been given. Never raises: the role stands whether or not the message goes.
    """
    try:
        from vent_auth.views_notifications import create_notification
        name = event.name or 'an event'
        who = getattr(actor, 'username', '') or 'The organiser'
        ref = event.slug or ''
        if role == 'door':
            title = 'You are on the door at %s' % name
            body = ('%s put you on the door at %s. Open the door list to check '
                    'tickets in.' % (who, name))
            link = ('/events/%s/attendees' % ref) if ref else ''
        else:
            title = 'You are helping run %s' % name
            body = ('%s added you as a manager on %s. Open the event console to '
                    'start.' % (who, name))
            link = ('/events/%s/manage' % ref) if ref else ''
        create_notification(person, 'event', title, body, link=link,
                            metadata={'event': ref, 'kind': 'manager_added', 'role': role})
    except Exception:
        import logging
        logging.getLogger(__name__).exception('could not tell event helper %s',
                                              getattr(person, 'pk', None))


def check_wizard_list(raw, *, organiser_id):
    """The wizard's list, [{who, role}], every entry checked."""
    if raw in (None, ''):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ManagerError('STAFF_NOT_A_LIST')
    if not isinstance(raw, list):
        raise ManagerError('STAFF_NOT_A_LIST')
    if len(raw) > MAX_IN_WIZARD:
        raise ManagerError('TOO_MANY_STAFF')
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ManagerError('STAFF_NOT_A_LIST')
        who = str(item.get('who') or '').strip()
        if not who or who.lower() in seen:
            continue
        seen.add(who.lower())
        out.append(check(who, item.get('role'), organiser_id=organiser_id))
    return out
