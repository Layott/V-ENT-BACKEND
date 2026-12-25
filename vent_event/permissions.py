# -*- coding: utf-8 -*-
"""Who may run an event, answered in one place.

CEO, 4 September 2026: "URGENTLY I NEED TO BBE ABLE TO ADD PEOPLE TO MANAGE AN
EVENT", then "but there is no way to add events to an organization", then the
decision: "dont ulock it, instead do a way to add events to an oganizatio and
the whe ou add people to your organization you can then have them manage events
ad they will see everyrthing".

So there are two ways somebody reaches an event they did not create:

1. **Through the organisation it belongs to.** An owner, an admin, or a manager
   whose scopes include `events` runs every event that organisation holds, with
   no per event row anywhere. This is the answer for a team: add the person to
   the organisation once and they see everything it runs.
2. **Named on the one event.** `EventManager` is still there for the other
   case, which is usually door staff for a single day.

## Why this file exists at all

The same question was being answered in six places, each with its own
`EventManager.objects.filter(...)`, and each with a slightly different idea of
which roles counted. Adding the organisation to five of the six would have left
one screen quietly refusing the person every other screen had just admitted.
The rule is written once here, with the levels named, and every one of those
six reads it.

The three levels, and they are ordered:

    RUN    everything except deleting the event. Owner, org owner, org admin,
           org events manager, or somebody named `manager` on the event.
    DOOR   check tickets in and read the door numbers. Everybody above, plus
           somebody named `door` on the event.
    READ   see the console at all, including a member of the organisation who
           runs nothing.
"""
from vent_auth.models import OrgMember


def _org_role(event, user):
    """This person's standing in the organisation the event belongs to.

    None for a personal event, for an anonymous caller, or for somebody with no
    membership. The organisation's owner is an owner whether or not a row says
    so, the same rule `org_link.role_of` uses, because the owner column is the
    record and a membership row is not always written for them.
    """
    if user is None or getattr(event, 'organization_id', None) is None:
        return None

    org = event.organization
    if org is None:
        return None
    if org.org_owner_id == getattr(user, 'user_id', None):
        return OrgMember.ROLE_OWNER

    row = OrgMember.objects.filter(org_id=event.organization_id,
                                   user=user).first()
    return row.role if row else None


def org_may_run_events(event, user):
    """Whether the organisation's own roles let this person run this event.

    A manager reaches only the areas named in their scopes: an organisation
    with a tournaments manager and an events manager is the whole point of the
    role, and a tournaments manager must not inherit the door list.
    """
    role = _org_role(event, user)
    if role in (OrgMember.ROLE_OWNER, OrgMember.ROLE_ADMIN):
        return True
    if role != OrgMember.ROLE_MANAGER:
        return False

    row = OrgMember.objects.filter(org_id=event.organization_id,
                                   user=user).first()
    scopes = (row.scopes if row else None) or []
    return OrgMember.SCOPE_EVENTS in scopes


def runs_event_itself(user, event):
    """The event is this person's to run: the creator, a named manager, or the
    organisation's events people. No admin override.

    Asked only where it matters WHO is acting, not whether they may: an admin
    correcting somebody else's event is written to the audit log and the
    organiser is told, and telling the two apart needs this question.
    """
    if user is None or event is None:
        return False
    if event.creator_id == getattr(user, 'user_id', None):
        return True
    if org_may_run_events(event, user):
        return True

    from .models import EventManager
    return EventManager.objects.filter(
        event=event, user=user, role='manager').exists()


def may_run_event(user, event):
    """Everything except deleting the event.

    The people who run it, or an admin whose role carries manage_events on a
    session that met the authenticator. Seven doors asked the admin half beside
    this call and twenty-five did not, so a super admin opening an event's
    console got Money and Tiers and was refused Numbers, Earnings and Attendees
    on the same screen (seven-role walk, 28 September). Asked here, every door
    gives one answer.
    """
    if runs_event_itself(user, event):
        return True
    if user is None or event is None:
        return False
    from vent_auth.actors import may_override
    return may_override(user, 'manage_events')


def may_work_the_door(user, event):
    """Check tickets in, and read the numbers that go with that.

    Wider than `may_run_event` by exactly one role: somebody put on the door
    for the day, who can admit people and do nothing else.
    """
    if may_run_event(user, event):
        return True

    from .models import EventManager
    return EventManager.objects.filter(
        event=event, user=user, role__in=('manager', 'door')).exists()


def may_read_event_console(user, event):
    """See the console, including somebody who runs nothing in it.

    A member of the organisation is not given the door list by being a member,
    which is why this is a third level rather than the same one: it decides
    whether the screen opens, and each control on it still asks its own
    question.
    """
    if may_work_the_door(user, event):
        return True
    return _org_role(event, user) is not None


# The words My events and the event page use for this person's part. Highest
# first: somebody named on the door who is also the organisation's events
# manager runs the event, and is told so.
ROLE_OWNER, ROLE_MANAGER, ROLE_ORG, ROLE_DOOR = 'owner', 'manager', 'org', 'door'


def role_of(user, event):
    """'owner', 'manager', 'org', 'door', or None for somebody who runs nothing.

    'org' is the organisation's own events people (owner, admin, or a manager
    with the events scope), who reach the event with no row on it. An admin's
    override is not a role: `access_payload` reports it as `as_admin`.
    """
    if user is None or event is None:
        return None
    if event.creator_id == getattr(user, 'user_id', None):
        return ROLE_OWNER

    from .models import EventManager
    named = (EventManager.objects.filter(event=event, user=user)
             .values_list('role', flat=True).first())
    if named == ROLE_MANAGER:
        return ROLE_MANAGER
    if org_may_run_events(event, user):
        return ROLE_ORG
    if named == ROLE_DOOR:
        return ROLE_DOOR
    return None


def access_payload(user, event):
    """What this viewer may do with this event: GET /event/<ref>/access/.

    Inbox 692 (11 December 2026, the event twin of 685): the event page offered
    its organiser links to the creator alone, so a manager or door steward
    opening the page had no way in but a pasted link. Every flag comes from the
    rules above; a stranger or a signed-out caller gets the same shape with
    every flag false, so the page has one code path for everybody.
    """
    if user is None or event is None:
        return {'signed_in': user is not None, 'role': None, 'is_owner': False,
                'may_run': False, 'may_work_the_door': False,
                'may_read_console': False, 'as_admin': False}
    role = role_of(user, event)
    may_run = may_run_event(user, event)
    return {
        'signed_in': True,
        'role': role,
        'is_owner': role == ROLE_OWNER,
        'may_run': may_run,
        'may_work_the_door': may_work_the_door(user, event),
        'may_read_console': may_read_event_console(user, event),
        # Runs it only through the admin override (manage_events on a session
        # that met the authenticator): the page names that rather than calling
        # them a helper.
        'as_admin': may_run and role is None,
    }
