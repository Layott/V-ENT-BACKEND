"""Prize distribution.

Credits VENT COINS to winners based on final placement. Atomic and idempotent:
the (tournament, position) unique constraint on PrizePayout guarantees a position
can never be paid twice, so re-running only fills gaps.

`plan()` is the same resolution WITHOUT paying anybody, and it exists because
the spec asks for a warning before coins leave. A confirmation that says "are
you sure" warns nobody; one that lists four names, four amounts and a total is
something an organiser can actually check. Both functions resolve the winners
through the same code, so the list somebody approves is the list that gets
paid.

## Where the prize money comes from (13 September 2026)

Until then a prize was minted: credited to the winner and debited from nobody,
whatever the organiser had announced, on a free tournament as much as a paid
one. CEO, asked whether tournaments should pay organisers a share of entries:
"i want it". So the two move together. Entries build a pool on the ledger
(`vent_event.ledger`, the same one events use), each prize is a negative line
against it, and when the pool is short the organiser's OWN wallet covers the
rest in whole coins, taken before any winner is paid. `plan()` says which is
which, so the confirmation names both numbers.
"""
import math

from django.db import transaction

from . import wallet as wallet_service
from vent_auth import coins


class PrizeError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# Cap enforced by spec (§6/§7): synchronous payout kept bounded.
MAX_POSITIONS = 16


def resolve(tournament, prize_rows):
    """Who is paid what, by place: [{position, registration, amount, shared}].

    Equal finishers share a place (P0, 16 October 2026: "these are fine."), so
    a place held by several people is a band covering as many positions as it
    has members: two on third cover 3rd and 4th. The band's prizes are added up
    and split equally in whole coins; a leftover coin goes one each to the
    band's members in order (seed, then registration). Each member is paid
    under one distinct position of the band, so a position is still paid once
    and a re-run pays nothing twice. `plan` and `distribute` both read this, so
    the list somebody approves is the list that is paid.
    """
    from ..models import TournamentRegistration

    amounts = {row.position: int(row.prize) for row in prize_rows}
    regs = (TournamentRegistration.objects
            .filter(tournament=tournament, final_position__isnull=False)
            .select_related('user', 'team'))
    bands = {}
    for reg in sorted(regs, key=lambda r: (r.final_position, r.seed if r.seed is not None else 10 ** 6, r.id)):
        bands.setdefault(reg.final_position, []).append(reg)
    out = []
    for place in sorted(bands):
        members = bands[place]
        covered = list(range(place, place + len(members)))
        if not any(p in amounts for p in covered):
            continue
        share, extra = divmod(sum(amounts.get(p, 0) for p in covered), len(members))
        shared = '%d-%d' % (covered[0], covered[-1]) if len(members) > 1 else None
        for index, (position, reg) in enumerate(zip(covered, members)):
            out.append({'position': position, 'registration': reg,
                        'amount': share + (1 if index < extra else 0), 'shared': shared})
    return out


def plan(tournament):
    """Who would be paid what, and what is wrong with it. Writes nothing.

    Returns {'rows': [...], 'total': n, 'already_paid': n, 'problems': [...]}.
    A problem is a code, never a sentence: this is shown to an organiser who may
    be reading in French.
    """
    from ..models import PrizePayout, TournamentPrizeDistribution

    problems = []
    if tournament.status != 'completed' or tournament.completed_at is None:
        problems.append('tournament_not_completed')
    if tournament.prize_type == 'no_prize':
        problems.append('no_prize_configured')

    prize_rows = list(
        TournamentPrizeDistribution.objects.filter(tournament=tournament)
        .order_by('position')[:MAX_POSITIONS])
    if not prize_rows:
        problems.append('prize_distribution_missing')

    paid = {p.position: p for p in PrizePayout.objects.filter(tournament=tournament)}

    resolved = {r['position']: r for r in resolve(tournament, prize_rows)}
    positions = sorted(set(row.position for row in prize_rows) | set(resolved))
    rows = []
    total = 0
    for position in positions:
        found = resolved.get(position)
        reg = found['registration'] if found else None
        amount = found['amount'] if found else next(
            (int(r.prize) for r in prize_rows if r.position == position), 0)
        already = paid.get(position)
        entry = {
            'position': position,
            'amount': int(already.amount) if already is not None else amount,
            'name': _participant_label(reg) if reg else '',
            'registration_id': reg.id if reg else None,
            'shared': found['shared'] if found else None,
            'paid': already is not None,
            'problem': None,
        }
        if already is not None:
            rows.append(entry)
            continue
        if amount <= 0:
            entry['problem'] = 'no_amount'
        elif reg is None:
            # Fewer entrants than prize positions. Not an error, and the
            # organiser should see the money is NOT going anywhere rather than
            # wondering later where it went.
            entry['problem'] = 'nobody_finished_here'
        elif not wallet_service.has_wallet(reg):
            entry['problem'] = 'winner_wallet_missing'
        else:
            total += amount
        rows.append(entry)

    funding = pool_funding(tournament, total)
    if funding['from_wallet_vc'] > 0 and not funding['wallet_can_cover']:
        problems.append('pool_short')

    # A tournament announced in naira is checked in naira (B13): "500 VC" beside
    # a prize the organiser typed as 500,000 naira makes them do the sum before
    # they can trust the list. Naira only, because a coin is a fixed 1000 naira;
    # a dollar figure moves with the day's rate and is not restated here.
    total_announced = None
    if (getattr(tournament, 'prize_currency', '') or 'VC').upper() == 'NGN':
        from decimal import Decimal
        from ..money import amount_label, ngn_per_coin
        rate = ngn_per_coin()
        for entry in rows:
            entry['announced'] = amount_label(Decimal(entry['amount']) * rate, 'NGN')
        total_announced = amount_label(Decimal(total) * rate, 'NGN')

    return {
        'rows': rows,
        'total': total,
        'total_announced': total_announced,
        'already_paid': len(paid),
        'problems': problems,
        **funding,
    }


def pool_funding(tournament, prizes_vc):
    """How `prizes_vc` coins of prizes would be funded, without moving any.

    The pool is what the organiser is owed on this tournament right now:
    entries less the platform's fee, less prizes already paid. What it does
    not cover comes from the organiser's own wallet, in whole coins, rounded
    UP so a prize is never short by a fraction of a coin.
    """
    from vent_auth.models import UserWallet
    from vent_event import ledger

    unit = ledger.ngn_per_coin()
    pool = ledger.pool_ngn(tournament)
    prizes_ngn = ledger._ngn(prizes_vc) * unit
    short = max(ledger._ngn(0), prizes_ngn - max(pool, ledger._ngn(0)))
    from_wallet = int(math.ceil(float(short) / float(unit))) if short > 0 else 0
    wallet = UserWallet.objects.filter(user_id=tournament.tournament_creator_id).first()
    balance = wallet.wallet_balance if wallet else 0
    return {
        'pool_ngn': float(pool),
        'pool_vc': ledger._floor_vc(pool) if pool > 0 else 0,
        'from_pool_vc': int(prizes_vc) - from_wallet,
        'from_wallet_vc': from_wallet,
        'organiser_balance_vc': balance,
        'wallet_can_cover': balance >= from_wallet,
    }


def distribute(tournament, *, triggered_by=None, auto=False, force_recompute=False):
    """Distribute prizes for a completed tournament. Wraps its own atomic block.

    Returns a list of distribution dicts. Raises PrizeError on precondition fail.
    """
    from ..models import TournamentPrizeDistribution, PrizePayout

    if tournament.status != 'completed' or tournament.completed_at is None:
        raise PrizeError('tournament_not_completed', 'Tournament is not completed yet.')
    if tournament.prize_type == 'no_prize':
        raise PrizeError('no_prize_configured', 'This tournament awards no prizes.')

    prize_rows = list(
        TournamentPrizeDistribution.objects.filter(tournament=tournament).order_by('position')[:MAX_POSITIONS]
    )
    if not prize_rows:
        raise PrizeError('prize_distribution_missing', 'No prize distribution configured.')

    existing = {p.position: p for p in PrizePayout.objects.filter(tournament=tournament)}
    if existing and not force_recompute and len(existing) >= len(prize_rows):
        raise PrizeError('already_distributed', 'Prizes have already been distributed.')

    results = []
    with transaction.atomic():
        # Lock the tournament row so two admins can't race the same payout.
        from ..models import Tournament
        Tournament.objects.select_for_update().get(pk=tournament.pk)

        # Pass 1 - resolve every position that still needs paying.
        targets = []  # (position, reg, amount)
        # Nobody finished at a position (fewer entrants than prize positions):
        # resolve() leaves it out, and it is skipped, per spec.
        for found in resolve(tournament, prize_rows):
            position = found['position']
            if position in existing:
                results.append(_result(existing[position]))
                continue
            if found['amount'] <= 0:
                continue
            targets.append((position, found['registration'], found['amount']))

        # Where the coins come from, BEFORE any winner is paid. The pool the
        # entries built covers what it can; the organiser's own wallet covers
        # the rest, and if it cannot, nothing moves and the organiser is told
        # the number rather than finding half a podium paid.
        from vent_auth.models import UserWallet
        from vent_event import ledger
        prizes_now = sum(t[2] for t in targets)
        funding = pool_funding(tournament, prizes_now)
        if funding['from_wallet_vc'] > 0:
            organiser_wallet = UserWallet.objects.select_for_update().filter(
                user_id=tournament.tournament_creator_id).first()
            if organiser_wallet is None or organiser_wallet.wallet_balance < funding['from_wallet_vc']:
                raise PrizeError(
                    'pool_short',
                    'Entries cover %d of the %d VC in prizes; the other %d VC comes from '
                    'your wallet, which holds %s VC.' % (
                        funding['from_pool_vc'], prizes_now, funding['from_wallet_vc'],
                        coins.label(organiser_wallet.wallet_balance if organiser_wallet else 0)))
            wallet_service.debit(
                organiser_wallet, funding['from_wallet_vc'], tx_type='deduction',
                description=f'Prize top-up - {tournament.tournament_title}',
                tournament=tournament)
            ledger.record_prize_topup(tournament, funding['from_wallet_vc'])

        # Lock all recipient wallets up front in PK order (deadlock avoidance).
        locked_wallets = wallet_service.lock_wallets_for_registrations([t[1] for t in targets])

        # Pass 2 - credit each winner using the already-locked wallet.
        for position, reg, amount in targets:
            wallet = wallet_service.wallet_for_registration(reg, locked_wallets)
            if wallet is None:
                raise PrizeError(
                    'winner_wallet_missing',
                    f'No wallet to credit for position {position} (registration {reg.id}).',
                )
            label = _participant_label(reg)
            tx = wallet_service.credit(
                wallet, amount,
                tx_type='prize',
                description=f'Prize payout - position {position} - {tournament.tournament_title}',
                tournament=tournament,
            )
            payout = PrizePayout.objects.create(
                tournament=tournament,
                winner_registration=reg,
                position=position,
                amount=amount,
                transaction=tx,
                paid_by=triggered_by,
                auto_distributed=auto,
            )
            # Out of the pool, on the ledger, so what the organiser is owed
            # is entries less fee less prizes, and a settlement pays that.
            ledger.record_prize(tournament, payout, amount)
            results.append(_result(payout, label=label))

    return results


def _participant_label(reg):
    # One accessor for all three kinds. A squad used to come back as the empty
    # string, so a prize for Nigeria was recorded against nobody.
    return getattr(reg, 'entrant_name', '') or ''


def _result(payout, label=None):
    return {
        'position': payout.position,
        'winner_registration_id': payout.winner_registration_id,
        'amount': payout.amount,
        'transaction_id': payout.transaction_id,
        'payout_id': payout.id,
        'name': label,
    }
