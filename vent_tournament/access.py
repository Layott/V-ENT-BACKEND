"""Who may do what on a tournament, in one place.

CEO, 3 September 2026: "I also hope there will be a place to input results on
the website inside the tournament and then only those given the access to,
should be able to. Then its based off those results inputted that the
leaderboards and production and everything else gets their data."

The last sentence was already true: standings, the studio feed and the
overlays all read the recorded matches and fixtures, nothing else. What was
missing was the middle one: only the organiser could enter a result, so a
five-nation league with three pitches needed the organiser at every one of
them. A scorekeeper was somebody the organiser named who could record results
for that tournament and nothing else.

P7 (design section 16: "granular roles (structure, report, place entrants,
standings, caster)") splits the helper's job into five permissions, after
Toornament's permission attributes and Challengermode's caster role (research
section 2.13). A helper (`TournamentStaff`) holds any of them:

| permission | runs                                                                 |
|------------|----------------------------------------------------------------------|
| structure  | what the tournament is made of: stages, formats, match rules, battle  |
|            | royale lobbies and stage settings                                    |
| place      | who goes where: drawing a stage, undoing it, closing a stage and      |
|            | sending its places on, swapping and replacing entrants, a battle      |
|            | royale seat, finishing a battle royale stage, generating the bracket |
| report     | results: scores, fixtures, match times and rooms, battle royale      |
|            | results and reads, taking a result back off a match                  |
| standings  | the table and the awards: league scoring, adjustments, stat settings, |
|            | MVP metrics, match stats, the award                                  |
| caster     | production: the studio, overlays, studio assets, the run of show     |

The organiser and an admin overriding (`manage_tournaments`) hold all five.
So does whoever runs the tournaments of the organisation it belongs to (inbox
645: the owner, an admin, or a manager given the tournaments area), the way an
organisation's events people run its events. That is running it: all five, its
settings and its entries. `may_manage` is that question.

What stays the organiser's (and an admin's) is `may_own`: its money (earnings,
settling, prizes, the fee and the prize table), cancelling, deleting and
restoring it, copying it, naming helpers, and which organisation it sits under.

Every door asks `may(user, tournament, '<permission>')`. Every screen asks
`/tournament/<ref>/access/` what the viewer may do and renders that, so the
interface has one code path for organisers, helpers and strangers alike.
"""
from vent_auth.actors import may_override
from vent_auth.models import Organization, OrgMember

#: The five permissions a helper can hold, in the order every list is written.
PERMISSIONS = ('structure', 'place', 'report', 'standings', 'caster')

#: Asked of `may` for the organiser's own work.
MANAGE = 'manage'


class PermissionsError(ValueError):
    """A list of permissions that cannot be stored. `code` is translated by the screen."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def clean_permissions(raw):
    """`raw` as a stored list, in PERMISSIONS order, or PermissionsError.

    PERMISSIONS_REQUIRED for nothing at all: a helper who runs nothing is
    somebody to remove, not a row to keep. UNKNOWN_PERMISSION for anything that
    is not one of the five names.
    """
    if raw is None or (isinstance(raw, (list, tuple)) and len(raw) == 0):
        raise PermissionsError('PERMISSIONS_REQUIRED')
    if not isinstance(raw, (list, tuple)):
        raise PermissionsError('UNKNOWN_PERMISSION')
    for name in raw:
        if not isinstance(name, str) or name not in PERMISSIONS:
            raise PermissionsError('UNKNOWN_PERMISSION')
    asked = set(raw)
    return [name for name in PERMISSIONS if name in asked]


def permissions_list(held):
    """A held set as the list every payload carries, in PERMISSIONS order."""
    return [name for name in PERMISSIONS if name in held]


def _staff_row(user, tournament):
    from .models import TournamentStaff
    return TournamentStaff.objects.filter(tournament=tournament, user=user).first()


def orgs_run_by(user):
    """The ids of the organisations whose tournaments this person runs.

    Asked once and kept on the user object, which lives as long as one request:
    a list of twenty asks once, and somebody who loses the area loses every
    door on their next request.
    """
    if user is None:
        return []
    kept = getattr(user, '_orgs_run', None)
    if kept is None:
        ids = set(Organization.objects.filter(org_owner=user).values_list('org_id', flat=True))
        ids.update(row.org_id for row in OrgMember.objects.filter(user=user)
                   if row.may_run(OrgMember.SCOPE_TOURNAMENTS))
        kept = user._orgs_run = frozenset(ids)
    return kept


def runs_through_org(user, tournament):
    """Whether the organisation this tournament belongs to gives them the run of it."""
    if user is None or tournament is None:
        return False
    org_id = tournament.tournament_organization_id
    return org_id is not None and org_id in orgs_run_by(user)


def runs_it(user, tournament):
    """The tournament is this person's to run: its organiser, or its
    organisation's tournaments people. No admin override, which the doors that
    ask this add themselves (each with the admin permission it always used)."""
    if user is None or tournament is None:
        return False
    return (tournament.tournament_creator_id == user.user_id
            or runs_through_org(user, tournament))


def may_own(user, tournament):
    """The organiser's alone (or an admin's): money, cancel, delete, copy,
    naming helpers, and which organisation it sits under."""
    return role_of(user, tournament) in ('organiser', 'admin')


def may_close_check_in(user, tournament):
    """Whoever runs it, unless closing would refund no-shows out of the
    organiser's take: then only whoever may spend it."""
    from . import options
    if may_own(user, tournament) or bool(getattr(user, 'is_staff', False)):
        return True
    pays_back = (tournament.entry_fee == 'Paid'
                 and options.clean(tournament.options)['refund_no_shows'])
    return runs_it(user, tournament) and not pays_back


def may_decline(user, tournament, registration):
    """Declining a paid entry pays it back out of the organiser's take, so an
    organisation's tournaments people decline only the ones that paid nothing."""
    return may_own(user, tournament) or not (
        tournament.entry_fee == 'Paid' and registration.entry_fee_paid)


def role_of(user, tournament):
    """'organiser', 'admin', 'org', 'staff' or None, for this viewer."""
    if user is None or tournament is None:
        return None
    if tournament.tournament_creator_id == user.user_id:
        return 'organiser'
    if may_override(user, 'manage_tournaments'):
        return 'admin'
    if runs_through_org(user, tournament):
        return 'org'
    if _staff_row(user, tournament) is not None:
        return 'staff'
    # An admin who may correct a score but not run the tournament is, for the
    # results desk, a helper holding `report`.
    if may_override(user, 'override_match_score'):
        return 'staff'
    return None


def permissions_of(user, tournament):
    """The permissions this viewer holds here, as a frozenset."""
    if user is None or tournament is None:
        return frozenset()
    if runs_it(user, tournament) or may_override(user, 'manage_tournaments'):
        return frozenset(PERMISSIONS)
    held = set()
    row = _staff_row(user, tournament)
    if row is not None:
        # Read through the allowlist: a name that is not one of the five grants
        # nothing, whatever wrote it.
        held.update(name for name in (row.permissions or []) if name in PERMISSIONS)
    if may_override(user, 'override_match_score'):
        held.add('report')
    return frozenset(held)


def may(user, tournament, permission):
    """The one question a door asks. `permission` is one of PERMISSIONS, or
    MANAGE for running the whole tournament."""
    if permission == MANAGE:
        return may_manage(user, tournament)
    return permission in permissions_of(user, tournament)


def is_staff(user, tournament):
    """Whether this viewer is on the tournament's staff at all: the organiser,
    an admin, or a helper holding any permission (or the score override).

    The door for what any staff member may do, such as taking a player's
    picture at the venue (inbox 660). Anything that changes the tournament
    still asks `may` for its own permission.
    """
    return role_of(user, tournament) is not None


def may_manage(user, tournament):
    return role_of(user, tournament) in ('organiser', 'admin', 'org')


#: The refusal every door that decides who is in answers with: invitations, the
#: direct add, squads and the import (inbox 633, 4 December 2026). They all ask
#: `may(user, tournament, 'place')`, the permission a helper is given as "place
#: entrants"; before, the import asked it and the other three asked for the
#: organiser alone, so a helper given exactly this job could do none of it.
PLACE_REFUSAL = ('PLACE_REQUIRED',
                 'Only the organiser or a helper who puts players in can do that.')


def may_place(user, tournament):
    """Whether this viewer decides who is in: the organiser, an admin, or a helper holding `place`."""
    return may(user, tournament, 'place')


def may_record_results(user, tournament):
    """The one question a result-recording view asks."""
    return may(user, tournament, 'report')


def people_who_record(tournament):
    """Ids of everybody to tell when a result needs a ruling: the organiser,
    the organisation's tournaments people and helpers holding `report`. The
    same people `may_record_results` lets in, without V-ENT's own admins."""
    ids = {tournament.tournament_creator_id}
    org = tournament.tournament_organization
    if org is not None:
        ids.add(org.org_owner_id)
        ids.update(row.user_id for row in OrgMember.objects.filter(org=org)
                   if row.may_run(OrgMember.SCOPE_TOURNAMENTS))
    ids.update(row.user_id for row in tournament.staff.all()
               if 'report' in (row.permissions or []))
    ids.discard(None)
    return ids


def people_who_place(tournament):
    """Ids of everybody to tell when somebody is waiting to be let into a
    place: the organiser, the organisation's tournaments people and helpers
    holding `place`. The same people `may_place` lets in, without V-ENT's own
    admins."""
    ids = {tournament.tournament_creator_id}
    org = tournament.tournament_organization
    if org is not None:
        ids.add(org.org_owner_id)
        ids.update(row.user_id for row in OrgMember.objects.filter(org=org)
                   if row.may_run(OrgMember.SCOPE_TOURNAMENTS))
    ids.update(row.user_id for row in tournament.staff.all()
               if 'place' in (row.permissions or []))
    ids.discard(None)
    return ids


def match_for(match_id, user, matches):
    """The match when `user` plays in it or helps run its tournament, else None.

    A match that is not there and one that is nothing to do with them give the
    same None, and every door answers it with one MATCH_NOT_FOUND, so ids
    cannot be walked to learn which exist (R88)."""
    match = matches.filter(pk=match_id).first()
    if match is None or (match.side_of(user) is None
                         and role_of(user, match.tournament) is None):
        return None
    return match


def places_of(user, tournament):
    """Every place `user` is part of here, whatever its status: their own, a
    club's they own or play for, a squad's. The same people as
    `TournamentRegistration.plays_for`, asked in one query instead of one per
    entrant."""
    from django.db.models import Q
    return (tournament.registrations.filter(
        Q(user_id=user.user_id)
        | Q(team__team_owner_id=user.user_id)
        | Q(team__teammembers__user_id=user.user_id)
        | Q(squad__members__user_id=user.user_id))
        .select_related('user', 'team', 'squad').order_by('pk').distinct())


def plays_in(user, tournament):
    """Whether `user` plays in this tournament: a place of their own, or a place
    for a team, club or squad they are part of (`plays_for`). A withdrawn or
    disqualified place does not count.

    The lineup doors and the console ask it (16 October 2026): the lineup
    picker sat on a console that refused everybody but the people running the
    tournament, so no player could ever reach it, while the lineup door itself
    took a lineup from anybody signed in, entered or not.
    """
    if user is None or tournament is None:
        return False
    return places_of(user, tournament).exclude(status__in=tournament.registrations.model.GONE).exists()


def my_entry(user, tournament):
    """The place `user` plays under here, whether or not they act for it, or
    None. A squad or club member who is not the captain is in too."""
    if user is None or tournament is None:
        return None
    from .match_shape import names
    reg = places_of(user, tournament).exclude(status__in=tournament.registrations.model.GONE).first()
    if reg is None:
        return None
    actor = reg.acting_user
    return {'registration_id': reg.id, 'type': reg.entrant_kind,
            'name': names(reg)[0], 'status': reg.status,
            # Whether they are the one who reports, confirms and checks in.
            'you_act': actor is not None and actor.user_id == user.user_id}


def place_ended(user, tournament):
    """Why somebody who had a place here no longer has one, or None: the page
    says it and offers no Register, which the door would refuse.
    'not_accepted' (the organiser declined the entry) or 'place_given_up' (a
    qualifier's place, declined by them or taken back)."""
    if user is None or tournament.status == 'cancelled':
        return None
    places = list(places_of(user, tournament))
    if not places or any(r.status not in ('withdrawn', 'declined') for r in places):
        return None
    return 'place_given_up' if any(r.qualified_via_id for r in places) else 'not_accepted'


def access_payload(user, tournament):
    """What the interface renders from. 200 for everybody; false for a stranger."""
    role = role_of(user, tournament)
    held = permissions_of(user, tournament)
    from .bracket_edit import cancel_refusal
    refusal = cancel_refusal(tournament) if role == 'organiser' else None
    return {
        # Sent to the organiser only when Cancel and refund would be refused.
        **({'cancel_refusal': refusal} if refusal else {}),
        'role': role,
        'can_manage': role in ('organiser', 'admin', 'org'),
        # Money, cancel, delete, copy and helpers: never an area holder.
        'may_own': role in ('organiser', 'admin'),
        'can_record_results': 'report' in held,
        # A player opens the console for their lineup and nothing else.
        'is_entrant': plays_in(user, tournament),
        # Which parts of the console are this viewer's, in PERMISSIONS order.
        'permissions': permissions_list(held),
    }
