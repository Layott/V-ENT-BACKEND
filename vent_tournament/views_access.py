"""Who may enter a tournament: invite codes, and the approval queue.

Three things the PRD asks for that the platform had settings for and no
machinery behind:

  "generate unique URLs or codes for the tournament that can be shared with
   specific groups or teams (generate up to 64 codes for free users)"

  "Automated or manual procedure to accept or decline teams from your
   tournament (select yes or no)"

  "An option to download the text in txt, docx, pdf and xls should be available"

The download is here as plain text and CSV. Those two open in everything an
organiser is likely to have, including a phone, and a spreadsheet reads the CSV
directly. Word and PDF are a rendering job rather than a data one and would sit
behind a library nobody needs to run a tournament.
"""
import csv
import io

from django.db import transaction
from rest_framework import status
from rest_framework.decorators import api_view
from django.http import HttpResponse
from rest_framework.response import Response

from vent_auth.actors import actor_from_request, may_override
from vent_auth.throttle import over_limit

from vent_auth import premium

from .access import PLACE_REFUSAL, may_decline, may_place, plays_in, runs_it
from . import documents
from . import invite_codes
from . import match_shape
from . import slot_claims
from .models import Tournament, TournamentInvite, TournamentRegistration
from vent_auth.text import count as _count
from vent_auth import inputs

#: How many codes one press may make for a tournament with no size set. Not a
#: limit on the tournament (there is none since inbox 441): a bound on one
#: request, so a typo of 100000 does not mint a hundred thousand rows.
CODES_PER_REQUEST = 1000


def _code_limit(tournament):
    """How many invite codes this tournament may have.

    CEO: "WHY IS THIS SHOWING 0/64 FOR AN EVENT THAT HAS 10 PLAYERS AND 5
    TEAMS, IT SHOULD BE MAPPED TO THE EVENT."

    A code is a way IN, so the number worth minting is the number of places.
    There used to be a 64 ceiling on top of that; the CEO removed every limit
    on entrants on 12 October 2026 (inbox 441: "no more limits"), so a
    200-place tournament may hold 200 codes. A tournament with no size set has
    no total, only the per-request bound above.
    """
    places = tournament.max_number_of_teams or tournament.player_size
    if not places:
        return None
    return max(1, int(places))


def _over_limit(tournament, total):
    """Whether `total` codes would be more places than this tournament has."""
    limit = _code_limit(tournament)
    return limit is not None and total > limit


def _ok(data, message='OK', http=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message},
                    status=http)


def _err(message, code, http=status.HTTP_400_BAD_REQUEST, data=None):
    return Response({'status': 'error', 'code': code, 'message': message, 'data': data or {}},
                    status=http)


def _tournament(ref):
    from vent_auth.slugs import resolve_or_redirect
    try:
        found, _moved = resolve_or_redirect(
            ref, entity_type='tournament', id_field='tournament_id',
            model=Tournament)
        if found is not None:
            return found
    except Exception:
        pass
    from .lookup import find

    # One resolver, in lookup.py, which reads the slug history; this copy
    # did not (18 September 2026).
    return find(ref)


def _organiser(request, tournament):
    user, err = actor_from_request(request)
    if err:
        return None, err
    if runs_it(user, tournament):
        return user, None
    if may_override(user, 'cancel_tournament'):
        return user, None
    return None, _err('Only the tournament organizer can do that.',
                      'ONLY_TOURNAMENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)


def _refused(exc):
    """A refusal from invite_codes or slot_claims, in the envelope."""
    return _err(exc.message, exc.code, exc.http, data=exc.data)


@api_view(['GET', 'POST', 'DELETE'])
def invites(request, tournament_id):
    """List, mint or clear the codes that open this tournament."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    user, err = _organiser(request, tournament)
    if err:
        return err

    base = '%s/tournaments/%s' % (
        request.data.get('base_url') or '', tournament.slug or tournament.pk)

    if request.method == 'GET':
        rows = (TournamentInvite.objects.filter(tournament=tournament)
                .select_related('tournament'))
        return _ok({
            'invites': [invite_codes.row(i) for i in rows],
            'count': rows.count(),
            'limit': _code_limit(tournament),
        }, 'Invite codes')

    if request.method == 'DELETE':
        # Only the untouched ones. A code somebody has already registered with
        # is part of the record of how they got in.
        removed = TournamentInvite.objects.filter(
            tournament=tournament, used_count=0).delete()[0]
        return _ok({'removed': removed}, 'Unused codes cleared.')

    # POST: mint a batch, or take the ones the organiser typed.
    given = request.data.get('codes')
    try:
        terms = invite_codes.read_terms(request.data)
        invite_codes.check_times(terms.get('opens_at'), terms.get('closes_at'),
                                 'closes_at' in terms)
    except invite_codes.InviteError as exc:
        return _refused(exc)
    terms['max_uses'] = max(1, terms.get('max_uses', 1))

    existing = TournamentInvite.objects.filter(tournament=tournament).count()

    if isinstance(given, list) and given:
        wanted = [str(c).strip().upper() for c in given if str(c).strip()]
    elif isinstance(given, str) and given.strip():
        # Uploaded or pasted: one per line, or comma separated. Both are what
        # somebody actually produces from a spreadsheet.
        wanted = [c.strip().upper()
                  for c in given.replace(',', '\n').splitlines() if c.strip()]
    else:
        try:
            count = inputs.read_int(request.data, 'count', default=0)
        except (TypeError, ValueError):
            return _err('How many has to be a whole number.', 'INVALID_NUMBER')
        if count < 1:
            return _err('Say how many codes to make, or send the codes themselves.',
                        'VALIDATION_ERROR')
        if count > CODES_PER_REQUEST:
            return _err('At most %s codes at a time.' % CODES_PER_REQUEST,
                        'CODE_LIMIT', status.HTTP_409_CONFLICT,
                        data={'limit': CODES_PER_REQUEST})
        if _over_limit(tournament, existing + count):
            return _err(
                'That would be more than %s codes. Remove some first.'
                % _code_limit(tournament), 'CODE_LIMIT',
                status.HTTP_409_CONFLICT, data={'limit': _code_limit(tournament)})
        wanted = []
        seen = set(TournamentInvite.objects.filter(tournament=tournament)
                   .values_list('code', flat=True))
        while len(wanted) < count:
            code = invite_codes.new_code()
            if code not in seen:
                seen.add(code)
                wanted.append(code)

    if not wanted:
        return _err('No codes given.', 'VALIDATION_ERROR')
    # A longer code does not fit, and anything else makes a link that opens nothing.
    if any(len(c) > invite_codes.CODE_LENGTH or not invite_codes.SHAPE.fullmatch(c)
           for c in wanted):
        return _err('A code is at most %s letters, numbers, dashes or underscores.'
                    % invite_codes.CODE_LENGTH, 'VALIDATION_ERROR')
    # The same limit the screen displays. Showing 0/5 and then minting 64 is
    # two rules disagreeing about one number, which is worse than either.
    if len(wanted) > CODES_PER_REQUEST:
        return _err('At most %s codes at a time.' % CODES_PER_REQUEST,
                    'CODE_LIMIT', status.HTTP_409_CONFLICT,
                    data={'limit': CODES_PER_REQUEST})
    if _over_limit(tournament, existing + len(wanted)):
        return _err('That would be more than %s codes. Remove some first.'
                    % _code_limit(tournament), 'CODE_LIMIT',
                    status.HTTP_409_CONFLICT, data={'limit': _code_limit(tournament)})

    made = []
    with transaction.atomic():
        for code in wanted:
            invite, created = TournamentInvite.objects.get_or_create(
                tournament=tournament, code=code,
                defaults=dict(terms, created_by=user))
            if created:
                made.append(invite)

    return _ok({'invites': [invite_codes.row(i, base) for i in made],
                'made': len(made),
                'total': TournamentInvite.objects.filter(tournament=tournament).count()},
               '%s ready.' % _count(len(made), 'code'), status.HTTP_201_CREATED)


@api_view(['POST', 'DELETE'])
def invite_detail(request, tournament_id, code):
    """Change one code's terms, or remove one nobody has used."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)
    _user, err = _organiser(request, tournament)
    if err:
        return err
    invite = invite_codes.find(tournament, code)
    if invite is None:
        return _err('No such code.', 'INVITE_NOT_FOUND', status.HTTP_404_NOT_FOUND)

    try:
        if request.method == 'DELETE':
            invite_codes.remove(invite)
            return _ok({'removed': 1}, 'Code removed.')
        invite = invite_codes.change(invite, request.data)
    except invite_codes.InviteError as exc:
        return _refused(exc)
    return _ok({'invite': invite_codes.row(invite)}, 'Saved.')


# ------------------------------------------------ the join link and claims

def _signed_in(request):
    """The viewer of a public page, or None. An expired session is signed out."""
    if not request.headers.get('Authorization'):
        return None
    user, err = actor_from_request(request)
    return None if err else user


def _joinable(ref):
    """The tournament a join link may speak about: not a draft, not deleted."""
    tournament = _tournament(ref)
    if tournament is None or tournament.is_draft or tournament.deleted_at is not None:
        return None
    return tournament


def _no_link():
    return _err('This link does not work.', 'INVITE_NOT_FOUND', status.HTTP_404_NOT_FOUND)


@api_view(['GET'])
def join_link(request, tournament_id, code):
    """What a join link says. Public: the code is the thing that was sent."""
    user = _signed_in(request)
    # A venue's players share one address and each has this page open, so a
    # signed-in person is counted on their own and strangers get a wide door.
    slow = (over_limit(request, 'join-link', 60, extra=str(user.pk)) if user is not None
            else over_limit(request, 'join-link', 600))
    if slow is not None:
        return slow
    tournament = _joinable(tournament_id)
    invite = invite_codes.find(tournament, code) if tournament else None
    if invite is None:
        return _no_link()

    if invite.lets_claim:
        slot_claims.settle(tournament)
        invite.refresh_from_db()
    link_state = invite_codes.state(invite)
    free = slot_claims.slots(tournament) if invite.lets_claim else []
    game = tournament.tournament_game
    return _ok({
        'state': link_state,
        'opens_at': invite.opens_at,
        'closes_at': invite.closes_at,
        'lets_claim': invite.lets_claim,
        'approve_claims': invite.approve_claims,
        'tournament': {
            'slug': tournament.slug,
            'title': tournament.tournament_title,
            'game': game.game_title if game else None,
            'logo': tournament.tournament_logo.url if tournament.tournament_logo else None,
            'starts_at': tournament.start_date_and_time,
            'status': tournament.status,
            'visibility': tournament.tournament_visibility,
            'entry_fee_vc': (int(tournament.entry_fee_price or 0)
                             if tournament.entry_fee == 'Paid' else 0),
            'individual': (tournament.tournament_access or '').lower() == 'individual',
        },
        # The names themselves only to somebody signed in, while the link works.
        'slots': free if user is not None and link_state == invite_codes.OPEN else [],
        'slots_open': len(free),
        'my_entry': user is not None and plays_in(user, tournament),
        'my_claim': slot_claims.mine(user, tournament) if user is not None else None,
    }, 'Join link')


@api_view(['POST'])
def join_claim(request, tournament_id, code):
    """"That name is me."""
    user, err = actor_from_request(request)
    if err:
        return err
    slow = over_limit(request, 'slot-claim', 10, extra=str(user.pk))
    if slow is not None:
        return slow
    tournament = _joinable(tournament_id)
    if tournament is None:
        return _no_link()
    registration_id = inputs.read_int(request.data, 'registration_id', required=True,
                                      minimum=1, maximum=2147483647)
    try:
        claim = slot_claims.ask(tournament, user,
                                invite_codes.find(tournament, code), registration_id)
    except (slot_claims.ClaimError, invite_codes.InviteError) as exc:
        return _refused(exc)
    return _ok({'claim': slot_claims.row(claim)},
               'That place is yours.' if claim.status == 'approved'
               else 'Sent to the organiser.', status.HTTP_201_CREATED)


@api_view(['POST'])
def claim_withdraw(request, tournament_id, token):
    user, err = actor_from_request(request)
    if err:
        return err
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)
    try:
        claim = slot_claims.withdraw(tournament, token, user)
    except slot_claims.ClaimError as exc:
        return _refused(exc)
    return _ok({'claim': slot_claims.row(claim)}, 'Taken back.')


def _placer(request, tournament_id):
    """(tournament, user, refusal) for the doors that decide who is in."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return None, None, _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                                status.HTTP_404_NOT_FOUND)
    user, err = actor_from_request(request)
    if err:
        return None, None, err
    if not may_place(user, tournament):
        code, sentence = PLACE_REFUSAL
        return None, None, _err(sentence, code, status.HTTP_403_FORBIDDEN)
    return tournament, user, None


@api_view(['GET'])
def claims(request, tournament_id):
    tournament, _user, err = _placer(request, tournament_id)
    if err:
        return err

    def person(user):
        from vent_auth.views_community import _person
        row = _person(request, user)
        return {'username': row['username'], 'full_name': row['full_name'] or row['username'],
                'picture': row['avatar']}

    slot_claims.settle(tournament)
    return _ok(slot_claims.listing(tournament, person), 'Claims')


@api_view(['POST'])
def claim_answer(request, tournament_id, token):
    tournament, user, err = _placer(request, tournament_id)
    if err:
        return err
    decision = inputs.read_text(request.data, 'decision', max_length=12).lower()
    if decision not in ('approve', 'refuse'):
        return _err('Say approve or refuse.', 'VALIDATION_ERROR')
    try:
        claim = slot_claims.answer(tournament, token, user, decision == 'approve')
    except slot_claims.ClaimError as exc:
        return _refused(exc)
    return _ok({'claim': slot_claims.row(claim)},
               'Accepted.' if claim.status == 'approved' else 'Declined.')


@api_view(['GET'])
def invites_download(request, tournament_id):
    """The codes as a file: txt, csv, xlsx, docx or pdf.

    Not `?format=`: DRF reserves that for content negotiation, so asking for
    `format=csv` looks like a request for a renderer that does not exist and
    answers 404 rather than the file. `?as=` it is.

    The spec asks for all five, and calls the document formats premium. txt and
    csv stay free, because a list of codes somebody has to send out is not a
    feature to sell; the formatted document is.
    """
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    _user, err = _organiser(request, tournament)
    if err:
        return err

    wanted = documents.FORMATS.get(
        str(request.GET.get('as') or 'txt').lower())
    if wanted is None:
        return _err('That file type is not one this can make.', 'UNKNOWN_FORMAT')

    # The document formats are premium. Asked in ONE place, and the refusal
    # names what would lift it rather than pretending the format does not exist.
    if wanted in ('xlsx', 'docx', 'pdf') and not premium.has_premium(tournament):
        return Response(premium.refuse('ticket_codes'),
                        status=status.HTTP_402_PAYMENT_REQUIRED)

    rows = list(TournamentInvite.objects.filter(tournament=tournament))
    stem = (tournament.slug or str(tournament.pk))
    title = '%s: entry codes' % tournament.tournament_title
    header = ['Code', 'Label', 'Uses allowed', 'Uses taken', 'Spent']
    table = [[i.code, i.label, i.max_uses, i.used_count,
              'yes' if i.spent else 'no'] for i in rows]
    note = '%s. Each one lets its holder register.' % _count(len(rows), 'code')

    if wanted == 'txt':
        # One per line and nothing else, because the usual next step is pasting
        # them into a message.
        return documents.as_txt([i.code for i in rows],
                                '%s-invite-codes.txt' % stem)
    if wanted == 'csv':
        return documents.as_csv(header, table, '%s-invite-codes.csv' % stem)
    if wanted == 'xlsx':
        return documents.as_xlsx(header, table, '%s-invite-codes.xlsx' % stem,
                                 sheet_title='Entry codes')
    if wanted == 'docx':
        return documents.as_docx(title, header, table,
                                 '%s-invite-codes.docx' % stem, note=note)
    return documents.as_pdf(title, header, table,
                            '%s-invite-codes.pdf' % stem, note=note)


@api_view(['GET', 'POST'])
def registrations(request, tournament_id):
    """The entrants waiting, and the organiser accepting or declining them."""
    tournament = _tournament(tournament_id)
    if tournament is None:
        return _err('Tournament not found', 'TOURNAMENT_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    user, err = _organiser(request, tournament)
    if err:
        return err

    if request.method == 'GET':
        rows = (TournamentRegistration.objects
                .filter(tournament=tournament)
                .select_related('team', 'user')
                .order_by('registered_at'))
        return _ok({
            'approval_required': tournament.approve_registrations,
            'registrations': [{
                'id': r.pk,
                'status': r.status,
                'status_said': r.status_said,
                'entry_fee_paid': r.entry_fee_paid,
                'can_decline': may_decline(user, tournament, r),
                'registered_at': r.registered_at,
                # One accessor, so a squad is listed by its own name rather
                # than blank and typed as a team.
                'name': match_shape.names(r)[0],
                'type': r.entrant_kind,
            } for r in rows],
            'pending': rows.filter(status='pending').count(),
        }, 'Registrations')

    decision = str(request.data.get('decision') or '').strip().lower()
    if decision not in ('accept', 'decline'):
        return _err('Say accept or decline.', 'VALIDATION_ERROR')

    ids = request.data.get('registration_ids')
    if not isinstance(ids, list) or not ids:
        return _err('Send the registrations to decide on.', 'VALIDATION_ERROR')

    rows = TournamentRegistration.objects.filter(tournament=tournament, pk__in=ids)
    if rows.count() != len(set(ids)):
        # Somebody else's registration in the list changes nothing at all.
        return _err('Those registrations are not in this tournament.', 'NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    if decision == 'decline' and not all(may_decline(user, tournament, r) for r in rows):
        return _err('Only the organiser can decline an entry.', 'CREATOR_ONLY_MONEY',
                    status.HTTP_403_FORBIDDEN)

    # A decline gives back what was paid: the fee is taken when somebody
    # enters, before the organiser answers, and a person never let in owes
    # nothing. It lands on their statement and reverses the organiser's take.
    new_status = 'confirmed' if decision == 'accept' else 'withdrawn'
    refunded = 0
    told = {}
    with transaction.atomic():
        if decision == 'decline':
            from .services import wallet as wallet_service
            paid = list(rows.select_for_update().filter(entry_fee_paid=True))
            locked = wallet_service.lock_wallets_for_registrations(paid)
            told = {r.pk: 0 for r in rows.exclude(status='withdrawn')}
            for registration in paid:
                back = wallet_service.refund_entry(
                    registration, locked, reason='Entry declined',
                    description=f'Refund - entry declined: {tournament.tournament_title}') or 0
                refunded += back
                told[registration.pk] = back
        elif tournament.entry_fee == 'Paid' and rows.filter(
                status='withdrawn', entry_fee_paid=False).exists():
            # Turned down and paid back: letting them in now would be a free place.
            return _err('This entry was declined and its fee given back. It cannot be let in again.',
                        'ENTRY_REFUNDED', status.HTTP_409_CONFLICT)
        if decision == 'decline':
            # An entry that had already ended keeps its own reason.
            rows.exclude(status='withdrawn').update(status=new_status, turned_down=True)
        else:
            rows.update(status=new_status, turned_down=False)

    # The welcome goes to each entrant the moment they are let in (inbox 663).
    # Once per registration, so accepting somebody twice sends nothing more.
    if new_status == 'confirmed':
        from .welcome import welcome_registration
        for registration in rows.select_related('tournament', 'user', 'team__team_owner'):
            welcome_registration(registration)

    # The page promises a waiting player they will be told, whichever way it goes.
    if told:
        from vent_auth.views_notifications import create_notification
        for registration in rows.filter(pk__in=told).select_related('user', 'team__team_owner'):
            back = told[registration.pk]
            create_notification(
                registration.acting_user, 'tournament',
                f'Your entry to {tournament.tournament_title} was declined',
                body=(f'Your {back} VENT COINS are back in your wallet.' if back else ''),
                link=f'/tournaments/{tournament.slug or tournament.tournament_id}',
                metadata={'tournament_id': tournament.tournament_id})

    return _ok({'updated': rows.count(), 'status': new_status, 'refunded_vc': refunded},
               'Accepted.' if decision == 'accept' else 'Declined.')
