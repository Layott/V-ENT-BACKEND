"""What a partner's intake put into a tournament, and everything it may do with it.

Gemini Hub inbox 810 (owner, 29 December 2026: V-ENT gets a way to receive
sign-ups from our site). `intake.apply` still turns a row into an entrant; this
is the memory beside it: who each partner added (`PartnerEntry`), so that the
partner can name them by its own id, rename the account the intake made for
them, put them in a team (a `TournamentSquad`, the side V-ENT already has for
people from anywhere) and take them out again. Nothing a partner did not add is
ever renamed, joined or removed.
"""
import re
import unicodedata

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from vent_auth import placeholders
from vent_auth.models import TeamMembers, Users

from .models import (PartnerEntry, SquadMember, TournamentRegistration,
                     TournamentSquad)

#: The sender's own id for a player: it goes in an address, so no slash and no space.
OUTSIDE_ID = re.compile(r'^(?=.*[A-Za-z0-9])[A-Za-z0-9._:-]{1,64}$')
TEAM_NAME_MAX = TournamentSquad._meta.get_field('name').max_length


class TakeOutRefused(Exception):
    def __init__(self, code, message, http_status):
        super().__init__(code)
        self.code, self.message, self.http_status = code, message, http_status


def column(columns, headings):
    """Which heading holds the sender's id: the one `columns` points at
    `outside_id`, else a heading called exactly that and pointed at nothing else."""
    columns = columns or {}
    for heading in headings:
        if columns.get(heading) == 'outside_id':
            return heading
    if 'outside_id' in headings and columns.get('outside_id') is None:
        return 'outside_id'
    return None


def _not_gone(tournament):
    return tournament.registrations.exclude(status__in=TournamentRegistration.GONE)


class TeamFull(Exception):
    pass


def team_key(name):
    """Two names MySQL holds as one (case and accents) are one team."""
    plain = unicodedata.normalize('NFKD', name)
    return ''.join(c for c in plain if not unicodedata.combining(c)).casefold()


def closed(tournament):
    """Why a partner can no longer change who is in it, or None. One rule for
    adding and taking out: what it cannot take out it must not add."""
    if tournament.is_drawn:
        return 'BRACKET_DRAWN'
    starts = tournament.start_date_and_time
    if tournament.status in ('live', 'completed') or (starts and starts <= timezone.now()):
        return 'TOURNAMENT_STARTED'
    return None


class Book:
    """One call's view of what this partner has in this tournament."""

    def __init__(self, tournament, partner, *, commit, reserved):
        self.t, self.partner, self.commit = tournament, partner, commit
        self.size = tournament.team_size or 1
        self.closed = closed(tournament)
        #: handles promised earlier in this list, shared with the intake's own
        self.reserved = reserved
        self.entries = list(PartnerEntry.objects.filter(tournament=tournament, partner=partner)
                            .select_related('user', 'registration', 'squad'))
        self.by_user = {e.user_id: e for e in self.entries}
        self.by_oid = {e.outside_id: e for e in self.entries if e.outside_id}
        #: (squad, user) for everybody still in one of this partner's teams
        self.seated = set(SquadMember.objects.filter(squad__tournament=tournament, squad__partner=partner)
                          .values_list('squad_id', 'user_id'))
        self.teams = {}
        self.new_sides = 0
        self.sides_before = _not_gone(tournament).count()
        self._on_a_side = None

    # ------------------------------------------------------------ who is here

    def gone(self):
        """Accounts this partner had here and no longer has."""
        return {e.user_id for e in self.entries if not self.here(e)}

    def turned_away(self, entry):
        """The organiser deleted their team, or took them out of it: out, and
        not by the partner, so sending them again does not bring them back."""
        return entry.removed_at is None and (
            entry.registration_id is None
            or (entry.squad_id is not None and (entry.squad_id, entry.user_id) not in self.seated))

    def here(self, entry):
        """Still counted as in. One the organiser declined is: sending them
        again must not put them back, the same as for anybody else."""
        return entry.removed_at is None and not self.turned_away(entry)

    def remember(self, already, known):
        """Players in a team are in too, though no registration names them.
        One taken out is still known by name, so the same list sent again finds
        the same account instead of making a second one."""
        for e in self.entries:
            who = (e.user_id, e.user.username)
            if e.registration_id is not None or self.turned_away(e):
                already.add(e.user_id)
            known.setdefault('t:' + e.user.username.lower(), who)
            if e.sent_name:
                known.setdefault('t:' + e.sent_name.lower(), who)
                known.setdefault('n:' + e.sent_name.lower(), who)

    def for_id(self, outside_id):
        return self.by_oid.get(outside_id)

    def verdict(self, user_id, outside_id):
        """A row matched somebody already counted, by account or name.
        'revive': ours and taken out, put them back. 'ours'/'theirs': already in.
        'another': ours under a different id, so a different person."""
        e = self.by_user.get(user_id)
        if e is None:
            return 'theirs'
        if outside_id and e.outside_id and e.outside_id != outside_id:
            return 'another'
        if not self.here(e):
            return 'revive'
        if outside_id and not e.outside_id and self.commit:
            e.outside_id = outside_id
            e.save(update_fields=['outside_id'])
            self.by_oid[outside_id] = e
        return 'ours'

    def put_back(self, entry):
        """Taken out by the partner, then in again by another door (their own
        sign-up, the organiser, any side): not the partner's any more."""
        return (_not_gone(self.t).filter(user_id=entry.user_id).exists()
                or self.on_another_side(entry.user))

    def declined(self, entry):
        reg = entry.registration
        return self.turned_away(entry) or (
            reg is not None and (reg.turned_down or reg.status in ('disqualified', 'declined')))

    def shut_out(self, entry):
        """Turned away, and not in again by another door since."""
        return self.turned_away(entry) and not self.put_back(entry)

    # ------------------------------------------------------------- their name

    def rename(self, line, entry, values):
        """A new name for the account the intake made, never for one a person has."""
        wanted = values.get('gamer_tag') or values.get('full_name')
        if not wanted or not entry.sent_name or wanted == entry.sent_name:
            return
        user = entry.user
        elsewhere = (TournamentRegistration.objects.filter(user=user).exclude(tournament=self.t).exists()
                     or SquadMember.objects.filter(user=user).exclude(squad__tournament=self.t).exists())
        if not entry.made_account or not placeholders.is_placeholder(user) or elsewhere:
            line['note'] = 'NAME_NOT_CHANGED'
            return
        handle = placeholders.handle_from(wanted)
        if handle.lower() != user.username.lower():
            free = placeholders.free_handle(handle)
            n = 2
            while free.lower() in self.reserved:
                free = placeholders.free_handle('%s_%d' % (handle, n))
                n += 1
            if free.lower() != handle.lower():
                line['note'] = 'NAME_TAKEN'
            handle = free
        self.reserved.add(handle.lower())
        line.update(username=handle, renamed=True)
        if self.commit:
            old = user.username, user.full_name
            user.username = handle
            user.full_name = (values.get('full_name') or handle)[:148]
            try:
                with transaction.atomic():
                    user.save(update_fields=['username', 'full_name'])
            except IntegrityError:   # Somebody took the handle just now.
                user.username, user.full_name = old
                line.update(username=old[0], renamed=False, note='NAME_NOT_CHANGED')
                return
            entry.sent_name = wanted[:200]
            entry.save(update_fields=['sent_name'])

    # ------------------------------------------------------------------ teams

    def on_another_side(self, user):
        """Already playing here for a team or a club: one player, one side."""
        if self._on_a_side is None:
            self._on_a_side = set(SquadMember.objects
                                  .filter(squad__registrations__in=_not_gone(self.t))
                                  .values_list('user_id', flat=True))
            clubs = _not_gone(self.t).filter(team__isnull=False).values_list('team_id', flat=True)
            self._on_a_side |= set(TeamMembers.objects.filter(team_id__in=clubs)
                                   .values_list('user_id', flat=True))
        return user is not None and user.user_id in self._on_a_side

    def team(self, name):
        """The team a row names: joined only when this partner brought it."""
        name = ' '.join(name.split())
        key = team_key(name)
        if key in self.teams:
            return self.teams[key]
        state = {'name': name, 'squad': None, 'status': 'new', 'code': '', 'players': 0,
                 'entered': False}
        self.teams[key] = state
        if len(name) > TEAM_NAME_MAX:
            state.update(status='refused', code='TEAM_NAME_TOO_LONG')
            return state
        squad = TournamentSquad.objects.filter(tournament=self.t, name__iexact=name).first()
        club = self.t.registrations.filter(team__team_name__iexact=name).exists()
        if club or (squad is not None and squad.partner_id != self.partner.pk):
            state.update(status='refused', code='TEAM_NOT_YOURS')
        elif squad is not None:
            reg = squad.registrations.filter(tournament=self.t).first()
            if reg is not None and (reg.turned_down or reg.status in ('disqualified', 'declined')):
                state.update(status='refused', code='TEAM_DECLINED')
            else:
                state.update(name=squad.name, squad=squad, status='existing',
                             players=squad.members.count(),
                             entered=reg is not None and reg.status != 'withdrawn')
        return state

    def seat(self, line, state):
        """A place in the team for one more, or the reason there is none."""
        if state['status'] == 'refused':
            line.update(status='skipped', code=state['code'])
            return False
        if state['players'] >= self.size:
            line.update(status='skipped', code='TEAM_FULL')
            return False
        state['players'] += 1
        if not state['entered']:
            state['entered'] = True
            self.new_sides += 1
        line['team'] = state['name']
        return True

    def already_in_team(self, line, entry, team_name):
        """What to say about the team of one already in; nothing moves them."""
        held = entry.squad.name if entry.squad_id else ''
        if held:
            line['team'] = held
            self.team(held)
        if team_name and ' '.join(team_name.split()).casefold() != held.casefold():
            line['note'] = line['note'] or 'TEAM_NOT_CHANGED'

    def join(self, state, user, creator, data, seed, paid):
        """Put them in the team, making and entering it when it is not yet."""
        from .views_squads import home_of

        squad = state['squad']
        if squad is None:
            squad, _made = TournamentSquad.objects.get_or_create(
                tournament=self.t, name=state['name'],
                defaults={'created_by': creator, 'partner': self.partner})
        reg, made = TournamentRegistration.objects.get_or_create(
            tournament=self.t, squad=squad,
            defaults={'status': 'confirmed', 'source': 'api', 'intake_data': {'players': {}}})
        changed = []
        if not made and reg.status == 'withdrawn' and not reg.turned_down:
            reg.status = 'confirmed'
            changed.append('status')
        if seed is not None and reg.seed is None:
            reg.seed = seed
            changed.append('seed')
        if paid is not None and made:
            reg.entry_fee_paid = paid
            changed.append('entry_fee_paid')
        reg.intake_data = dict(reg.intake_data or {})
        reg.intake_data.setdefault('players', {})[user.username] = data
        reg.save(update_fields=changed + ['intake_data'])
        # The database has the last word on which names are one team.
        others = SquadMember.objects.filter(squad=squad).exclude(user=user)
        if others.count() >= self.size:
            raise TeamFull
        home = home_of(user)
        SquadMember.objects.get_or_create(
            squad=squad, user=user,
            defaults={'represents_team': home, 'represents_name': home.team_name if home else ''})
        state['squad'] = squad
        return reg

    def teams_said(self):
        return [{'name': s['name'], 'status': s['status'], 'code': s['code'],
                 'players': s['players'], 'size': self.size} for s in self.teams.values()]

    # ---------------------------------------------------------------- the book

    def record(self, user, registration, *, outside_id, sent_name, made_account):
        entry = self.by_user.get(user.user_id)
        if entry is None:
            entry = PartnerEntry(tournament=self.t, partner=self.partner, user=user,
                                 made_account=made_account)
        entry.registration = registration
        entry.squad = registration.squad
        entry.removed_at = None
        entry.outside_id = outside_id or entry.outside_id
        entry.sent_name = entry.sent_name if entry.pk and not sent_name else sent_name[:200]
        entry.save()
        self.by_user[user.user_id] = entry
        if entry.squad_id:
            self.seated.add((entry.squad_id, entry.user_id))
        if entry.outside_id:
            self.by_oid[entry.outside_id] = entry


# ------------------------------------------------------------------ taking out

def take_out(tournament, partner, reference):
    """Withdraw one this partner added, by its own id or by username.

    The caller holds the tournament's row lock. What a withdrawal does on V-ENT
    is what an organiser declining an entry does: the entry is marked
    withdrawn (so it stops holding a place), anything it paid on V-ENT goes
    back, and the person is told. A team goes when its last player does.
    """
    mine = (PartnerEntry.objects.filter(tournament=tournament, partner=partner)
            .select_related('user', 'squad'))
    entry = (mine.filter(outside_id=reference).first()
             or mine.filter(user__username__iexact=reference).first())
    if entry is None:
        # The same answer for a stranger's entry as for none at all (R88).
        raise TakeOutRefused('ENTRY_NOT_FOUND', 'You have no entrant by that reference in this tournament.', 404)
    said = {'reference': reference, 'outside_id': entry.outside_id, 'username': entry.user.username,
            'team': entry.squad.name if entry.squad_id else None, 'already_gone': True}
    reg = (TournamentRegistration.objects.select_for_update().filter(pk=entry.registration_id).first()
           if entry.registration_id else None)
    member = (SquadMember.objects.filter(squad_id=reg.squad_id, user=entry.user).first()
              if reg is not None and reg.squad_id else None)
    in_it = (entry.removed_at is None and reg is not None and reg.status not in TournamentRegistration.GONE
             and (reg.squad_id is None or member is not None))
    if in_it:
        why = closed(tournament)
        if why == 'BRACKET_DRAWN':
            raise TakeOutRefused(why, 'The bracket is drawn. The organiser can take them out.', 409)
        if why:
            raise TakeOutRefused(why, 'The tournament has started.', 409)
        last = member is None or not SquadMember.objects.filter(squad_id=reg.squad_id).exclude(pk=member.pk).exists()
        if member is not None:
            member.delete()
        if last:
            _withdraw(tournament, reg)
        entry.refresh_from_db(fields=['registration'])
        said['already_gone'] = False
        _tell(tournament, entry.user)
    # Out by the organiser's hand stays that way: marking it as the partner's own
    # removal would let the next list bring them back.
    by_organiser = reg is None or (reg.squad_id is not None and member is None)
    if entry.removed_at is None and (in_it or not by_organiser):
        entry.removed_at = timezone.now()
        entry.save(update_fields=['removed_at'])
    return said


def _withdraw(tournament, reg):
    """One entry out, through the rules every other withdrawal uses."""
    from vent_event.models import EventLedgerEntry

    from .services import wallet as wallet_service

    if reg.entry_fee_paid:
        locked = wallet_service.lock_wallets_for_registrations([reg])
        wallet_service.refund_entry(reg, locked, reason='Entry withdrawn',
                                    description=f'Refund - entry withdrawn: {tournament.tournament_title}')
    reg.status = 'withdrawn'
    reg.save(update_fields=['status'])
    # A player's own row would still shut them out of signing up on V-ENT
    # ("already registered", and the page reading it as turned down), so what a
    # partner added alone goes with it unless money is written against it.
    if (reg.user_id and not reg.entry_fee_paid
            and not EventLedgerEntry.objects.filter(registration=reg).exists()):
        reg.delete()


def _tell(tournament, user):
    """A person with a V-ENT account is told; an account nobody has taken has nobody to tell."""
    if placeholders.is_placeholder(user):
        return
    from vent_auth.views_notifications import create_notification

    def send():
        create_notification(
            user, 'tournament', f'You were taken out of {tournament.tournament_title}',
            link=f'/tournaments/{tournament.slug or tournament.tournament_id}',
            metadata={'tournament_id': tournament.tournament_id})

    transaction.on_commit(send)
