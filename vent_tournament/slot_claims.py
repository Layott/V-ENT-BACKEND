"""The one owner of claims on a named slot (inbox 743).

An organiser typed (or imported) a player by name, so the place belongs to an
account V-ENT made that nobody has signed in to (`vent_auth.placeholders`).
The player opens the join link, says "that is me", and takes the place over:
the registration is re-pointed at their account, so the bracket, the scores
and the seed stay where they are.

The invite's use is counted when the claim is made (`invite_codes.spend`) and
given back when it is refused or withdrawn. Every write to `SlotClaim` is here.
"""
import secrets

from django.db import IntegrityError, transaction
from django.utils import timezone

from vent_auth import placeholders
from vent_auth.models import TeamMembers
from vent_auth.views_notifications import create_notification

from . import invite_codes, match_shape, requirements
from .access import people_who_place, plays_in
from .models import (BRNameAlias, BRPlayerLine, MatchPlayerStat, SlotClaim,
                     SquadMember, StudioAsset, TieFixture, Tournament,
                     TournamentInvitation, TournamentMVP, TournamentRegistration)

#: No claim is made or approved on a tournament in one of these.
SHUT = ('completed', 'cancelled')
#: A place in one of these states can still be taken over.
HELD = ('pending', 'confirmed')


class ClaimError(Exception):
    """A refusal the screen translates by `code`."""

    def __init__(self, code, message, http=409, data=None):
        super().__init__(code)
        self.code = code
        self.message = message
        self.http = http
        self.data = data or {}


# ------------------------------------------------------------------ reading

def claimable(registration):
    """A solo place held by an account V-ENT made and nobody has signed in to.

    All of it is asked: a Google account has no usable password either, so the
    password alone would hand over real people's places.
    """
    if registration is None or registration.status not in HELD:
        return False
    if registration.team_id or registration.squad_id or not registration.user_id:
        return False
    user = registration.user
    return (not user.has_usable_password()
            and placeholders.is_no_mail(user.email)
            and user.last_login is None
            and user.login_session_created_at is None
            and not user.last_login_ip)


def slots(tournament):
    """The names still free: [{registration_id, name}]."""
    if tournament.status in SHUT:
        return []
    rows = (tournament.registrations
            .filter(status__in=HELD, team__isnull=True, squad__isnull=True,
                    user__email__iendswith='@' + placeholders.NO_MAIL_DOMAIN)
            .select_related('user'))
    found = [{'registration_id': r.pk, 'name': match_shape.names(r)[0]}
             for r in rows if claimable(r)]
    return sorted(found, key=lambda s: (s['name'].lower(), s['registration_id']))


def row(claim):
    return {'token': claim.token, 'name': claim.name, 'status': claim.status}


def mine(user, tournament):
    """This person's latest claim here, or None."""
    claim = (SlotClaim.objects.filter(tournament=tournament, user=user)
             .order_by('-pk').first())
    return row(claim) if claim else None


def listing(tournament, person):
    """What the organiser reads. `person(user)` draws the claimant."""
    claims = list(SlotClaim.objects.filter(tournament=tournament)
                  .select_related('user').order_by('pk'))
    waiting = [c for c in claims if c.status == SlotClaim.PENDING]

    def short(claim):
        return {'token': claim.token, 'name': claim.name, 'claimant': person(claim.user)}

    # Those still waiting first, then the answered; each in the order asked.
    rows = [dict(short(c), status=c.status, asked_at=c.asked_at, answered_at=c.answered_at,
                 rivals=[short(o) for o in waiting
                         if o.registration_id == c.registration_id and o.pk != c.pk])
            for c in sorted(claims, key=lambda c: c.status != SlotClaim.PENDING)]
    return {'claims': rows, 'waiting': len(waiting)}


# ------------------------------------------------------------------ writing

def _outcome(claim):
    """What became of a waiting claim that nobody answered, or None."""
    if _already_in(claim.user, claim.tournament):
        return SlotClaim.WITHDRAWN      # they entered another way
    if not claimable(claim.registration):
        return SlotClaim.REFUSED        # the place was removed, or is a person's now
    return None


def settle(tournament):
    """Close waiting claims that can no longer be answered, giving their uses
    back. An entry is made and ended at many doors; asking here, where claims
    are read and made, covers all of them."""
    def stale():
        waiting = (SlotClaim.objects.filter(tournament=tournament, status=SlotClaim.PENDING)
                   .select_related('user', 'tournament', 'registration__user'))
        return [(claim, status) for claim in waiting
                for status in [_outcome(claim)] if status]

    if not stale():
        return
    with transaction.atomic():
        _locked_tournament(tournament)
        closed = [claim for claim, status in stale() if _close(claim, status, None)]
    for claim in closed:
        if claim.status == SlotClaim.REFUSED:
            _tell_claimant(claim)


def _already_in(user, tournament):
    # Any row of theirs counts, a withdrawn one too: (tournament, user) is
    # unique, and the join endpoint refuses on the same question.
    return (tournament.registrations.filter(user=user).exists()
            or plays_in(user, tournament))


def _check_account(user):
    # A banned account is one that is not active; refused as signing in is.
    if not user.is_active:
        raise ClaimError('ACCOUNT_NOT_CONFIRMED_PLEASE',
                         'Your account is not confirmed. Please verify your email address.',
                         403)


def _check_slot(registration):
    if claimable(registration):
        return
    if registration is not None and registration.claims.filter(
            status=SlotClaim.APPROVED).exists():
        raise ClaimError('SLOT_TAKEN', 'Somebody has already taken that name.')
    raise ClaimError('SLOT_NOT_FOUND', 'That name is not one you can take.', 404)


def _check_rules(tournament, user):
    refused = (requirements.entry_gate(tournament, user)
               or requirements.ticket_refusal(tournament, user)
               or requirements.identity_refusal(tournament, user))
    if refused:
        raise ClaimError(refused['code'], refused['message'], 403, refused.get('data'))


def _over(tournament):
    if tournament.status in SHUT:
        raise ClaimError('STATE_CONFLICT', 'This tournament is over.')


def _locked_tournament(tournament):
    return Tournament.objects.select_for_update().get(pk=tournament.pk)


def _locked_registration(tournament, registration_id):
    return (TournamentRegistration.objects.select_for_update()
            .filter(pk=registration_id, tournament=tournament)
            .select_related('user').first())


def ask(tournament, user, invite, registration_id):
    """`user` says the name on this place is them. Returns the claim, already
    approved when the link does not ask the organiser.

    Raises ClaimError, or invite_codes.InviteError for the link's own refusals;
    either way nothing is written and no use is counted.
    """
    settle(tournament)
    with transaction.atomic():
        tournament = _locked_tournament(tournament)
        if invite is not None:
            invite.refresh_from_db()
        else:
            raise invite_codes.refusal(None)
        if not invite.lets_claim:
            raise ClaimError('CLAIMS_OFF', 'This link does not let you take a name.', 403)
        _check_account(user)
        _over(tournament)
        # Before the link's own state: somebody waiting on a single-use link
        # should be told they are waiting, not that the code is used up.
        if _already_in(user, tournament):
            raise ClaimError('ALREADY_REGISTERED',
                             'You are already registered for this tournament')
        key = '%s:%s' % (tournament.pk, user.pk)
        if SlotClaim.objects.filter(live_key=key).exists():
            raise ClaimError('CLAIM_WAITING', 'You already have a claim waiting here.')
        shut = invite_codes.refusal(invite)
        if shut is not None:
            raise shut
        registration = _locked_registration(tournament, registration_id)
        _check_slot(registration)
        _check_rules(tournament, user)
        if not invite_codes.spend(invite):
            invite.refresh_from_db()
            raise invite_codes.refusal(invite) or invite_codes.InviteError(
                'INVITE_SPENT', 'This code has been used up.', 403)
        try:
            with transaction.atomic():
                claim = SlotClaim.objects.create(
                    token='sc_' + secrets.token_hex(16), tournament=tournament,
                    registration=registration, user=user, invite=invite,
                    from_user=registration.user,
                    name=(match_shape.names(registration)[0] or '')[:148],
                    live_key=key)
        except IntegrityError:
            raise ClaimError('CLAIM_WAITING', 'You already have a claim waiting here.') from None
        taken = None
        if not invite.approve_claims:
            taken = _take(tournament, claim, None)

    if taken is None:
        _tell_staff(claim)
    else:
        _after_taking(*taken)
    return claim


def _take(tournament, claim, answered_by):
    """Hand the place over. Inside the caller's transaction, tournament locked;
    everything is asked again. Returns (claim, registration, rivals refused)."""
    registration = _locked_registration(tournament, claim.registration_id)
    user = claim.user
    _check_account(user)
    _over(tournament)
    _check_slot(registration)
    if _already_in(user, tournament):
        raise ClaimError('ALREADY_REGISTERED',
                         'They are already registered for this tournament')
    _check_rules(tournament, user)

    stand_in = registration.user
    registration.user = user
    # The welcome went to an account nobody reads; this person gets their own.
    registration.welcomed_at = None
    registration.save(update_fields=['user', 'welcomed_at'])
    _move_rows(tournament, stand_in, user)
    _retire(stand_in)

    _close(claim, SlotClaim.APPROVED, answered_by)
    rivals = [other for other in SlotClaim.objects.filter(
                  registration=registration, status=SlotClaim.PENDING)
              .exclude(pk=claim.pk).select_related('user', 'tournament')
              if _close(other, SlotClaim.REFUSED, answered_by)]
    return claim, registration, rivals


def _move_rows(tournament, old, new):
    """Rows of THIS tournament that name the stand-in as the player follow the
    claimant. Never another tournament's, and never a permission (a helper or a
    station moderator row would hand the claimant powers nobody gave them)."""
    for stat in MatchPlayerStat.objects.filter(match__tournament=tournament, player=old):
        if not MatchPlayerStat.objects.filter(
                match_id=stat.match_id, player=new, key=stat.key).exists():
            stat.player = new
            stat.save(update_fields=['player'])
    for member in SquadMember.objects.filter(squad__tournament=tournament, user=old):
        if not SquadMember.objects.filter(squad_id=member.squad_id, user=new).exists():
            member.user = new
            member.save(update_fields=['user'])
    if not TournamentInvitation.objects.filter(tournament=tournament, user=new).exists():
        TournamentInvitation.objects.filter(tournament=tournament, user=old).update(user=new)
    TournamentMVP.objects.filter(tournament=tournament, player=old).update(player=new)
    TieFixture.objects.filter(tie__tournament=tournament, player_1=old).update(player_1=new)
    TieFixture.objects.filter(tie__tournament=tournament, player_2=old).update(player_2=new)
    BRPlayerLine.objects.filter(
        result__registration__tournament=tournament, user=old).update(user=new)
    BRNameAlias.objects.filter(tournament=tournament, user=old).update(user=new)
    StudioAsset.objects.filter(tournament=tournament, player=old).update(player=new)


def _retire(stand_in):
    """A stand-in with no place left anywhere is switched off, never deleted."""
    if (TournamentRegistration.objects.filter(user=stand_in).exists()
            or SquadMember.objects.filter(user=stand_in).exists()
            or TeamMembers.objects.filter(user=stand_in).exists()):
        return
    stand_in.is_active = False
    stand_in.save(update_fields=['is_active'])


def _close(claim, status, by):
    """Answer a waiting claim once. Gives the invite's use back unless it was
    approved. False when somebody else got there first."""
    now = timezone.now()
    changed = SlotClaim.objects.filter(pk=claim.pk, status=SlotClaim.PENDING).update(
        status=status, answered_at=now, answered_by=by, live_key=None)
    if not changed:
        return False
    claim.status, claim.answered_at, claim.answered_by, claim.live_key = status, now, by, None
    if status != SlotClaim.APPROVED:
        invite_codes.give_back(claim.invite_id)
    return True


def _waiting_claim(tournament, token, **whose):
    claim = (SlotClaim.objects.select_for_update()
             .filter(tournament=tournament, token=token, **whose).first())
    if claim is None:
        raise ClaimError('CLAIM_NOT_FOUND', 'No such claim.', 404)
    if claim.status != SlotClaim.PENDING:
        raise ClaimError('CLAIM_ANSWERED', 'That claim has already been answered.')
    return claim


def withdraw(tournament, token, user):
    """The claimant takes it back."""
    with transaction.atomic():
        tournament = _locked_tournament(tournament)
        claim = _waiting_claim(tournament, token, user=user)
        _close(claim, SlotClaim.WITHDRAWN, user)
    return claim


def answer(tournament, token, by, approve):
    """Staff approve or refuse a waiting claim."""
    taken = None
    with transaction.atomic():
        tournament = _locked_tournament(tournament)
        claim = _waiting_claim(tournament, token)
        if approve:
            taken = _take(tournament, claim, by)
        else:
            _close(claim, SlotClaim.REFUSED, by)
    if taken is None:
        _tell_claimant(claim)
    else:
        _after_taking(*taken)
    return claim


# ------------------------------------------------------------------ telling

def _link(tournament):
    return '/tournaments/%s' % (tournament.slug or tournament.tournament_id)


def _tell_staff(claim):
    tournament = claim.tournament
    for user_id in people_who_place(tournament):
        create_notification(
            user_id, 'tournament',
            '%s says they are %s' % (claim.user.username, claim.name),
            body='Accept or decline it for %s.' % tournament.tournament_title,
            link=_link(tournament) + '/manage',
            metadata={'tournament_id': tournament.tournament_id, 'kind': 'slot_claim'})


def _tell_claimant(claim):
    tournament = claim.tournament
    if claim.status == SlotClaim.APPROVED:
        title = 'You are in %s as yourself' % tournament.tournament_title
        body = 'The place under %s is now yours.' % claim.name
    else:
        title = 'Your claim in %s was declined' % tournament.tournament_title
        body = 'You asked for the place under %s.' % claim.name
    create_notification(
        claim.user, 'tournament', title, body=body, link=_link(tournament),
        metadata={'tournament_id': tournament.tournament_id, 'kind': 'slot_claim'})


def _after_taking(claim, registration, rivals):
    from .views_registration_draft import clear_after_registering
    from .welcome import welcome_registration

    # Somebody who approved their own claim on the spot needs no note about it.
    if claim.answered_by_id is not None:
        _tell_claimant(claim)
    for other in rivals:
        _tell_claimant(other)
    welcome_registration(registration)
    clear_after_registering(claim.user, claim.tournament)
