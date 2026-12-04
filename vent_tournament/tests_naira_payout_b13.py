"""Prize payout from the site, in naira (build list B13, inbox 608-12).

Layo, 3 December 2026: "even if they will paid from the site, that solution
should be made available." The Challengers Cup announces naira: a 16-player
knockout, first to eighth paid, third and fourth shared by the two semi-final
losers, fifth to eighth shared by the four quarter-final losers. The prize table
stores the coins that pay (1000 naira a coin) beside what was typed; this walks
the plan, the payout and what the broadcast says.
"""
from decimal import Decimal

from django.test import RequestFactory, TestCase

from vent_auth.models import UserWallet

from . import knockout_feed
from .models import PrizePayout, TournamentPrizeDistribution
from .money import to_coins
from .services import prizes
from .tests import gen_bracket
from .tests_shared_places import play_chalk
from .tests_stage_engine import field

# What Layo would type, in naira, by place.
NAIRA = {1: 500000, 2: 250000, 3: 100000, 4: 100000, 5: 50000, 6: 50000, 7: 50000, 8: 50000}


def naira_cup():
    t, creator, _regs = field(16, 'single_elimination')
    t.prize_type = 'distributed'
    t.prize_currency = 'NGN'
    t.save(update_fields=['prize_type', 'prize_currency'])
    gen_bracket(t, creator, 'registration')
    play_chalk(t)
    for position, naira in NAIRA.items():
        TournamentPrizeDistribution.objects.create(
            tournament=t, position=position, prize=to_coins(naira, 'NGN'),
            amount_original=Decimal(naira), currency='NGN')
    UserWallet.objects.filter(user=creator).update(wallet_balance=5000)
    return t, creator


class NairaPayoutTests(TestCase):
    def test_the_table_pays_coins_worth_the_naira(self):
        t, _creator = naira_cup()
        coins = {r.position: int(r.prize) for r in TournamentPrizeDistribution.objects.filter(tournament=t)}
        self.assertEqual(coins, {p: n // 1000 for p, n in NAIRA.items()})

    def test_the_plan_names_the_shared_places_and_the_total(self):
        t, _creator = naira_cup()
        plan = prizes.plan(t)
        self.assertEqual(plan['problems'], [])
        by_position = {r['position']: r for r in plan['rows']}
        self.assertEqual(by_position[1]['amount'], 500)
        self.assertEqual(by_position[2]['amount'], 250)
        self.assertEqual({by_position[p]['amount'] for p in (3, 4)}, {100})
        self.assertEqual({by_position[p]['shared'] for p in (3, 4)}, {'3-4'})
        self.assertEqual({by_position[p]['amount'] for p in (5, 6, 7, 8)}, {50})
        self.assertEqual({by_position[p]['shared'] for p in (5, 6, 7, 8)}, {'5-8'})
        self.assertEqual(plan['total'], sum(NAIRA.values()) // 1000)
        # Checked in the money it was announced in.
        self.assertEqual(by_position[1]['announced'], '₦500,000')
        self.assertEqual(by_position[5]['announced'], '₦50,000')
        self.assertEqual(plan['total_announced'], '₦1,150,000')

    def test_distribute_credits_each_winner_once(self):
        t, creator = naira_cup()
        before = {r.user_id: UserWallet.objects.get(user=r.user).wallet_balance
                  for r in t.registrations.select_related('user')}
        prizes.distribute(t, triggered_by=creator)
        payouts = list(PrizePayout.objects.filter(tournament=t).select_related('winner_registration'))
        self.assertEqual(len(payouts), 8)
        self.assertEqual(sorted(int(p.amount) for p in payouts), [50, 50, 50, 50, 100, 100, 250, 500])
        for p in payouts:
            reg = p.winner_registration
            after = UserWallet.objects.get(user=reg.user).wallet_balance
            self.assertEqual(after - before[reg.user_id], p.amount)
        # The ninth to sixteenth are paid nothing.
        paid_users = {p.winner_registration.user_id for p in payouts}
        for reg in t.registrations.exclude(user_id__in=paid_users):
            self.assertEqual(UserWallet.objects.get(user=reg.user).wallet_balance, before[reg.user_id])
        # Pressed twice, nothing is paid twice.
        with self.assertRaises(prizes.PrizeError):
            prizes.distribute(t, triggered_by=creator)
        self.assertEqual(PrizePayout.objects.filter(tournament=t).count(), 8)

    def test_the_broadcast_shows_the_naira_that_was_announced(self):
        t, _creator = naira_cup()
        rows = knockout_feed.places(t, RequestFactory().get('/'))
        first = next(r for r in rows if r['place'] == 1)
        self.assertEqual(first['prize_currency'], 'NGN')
        self.assertEqual(Decimal(first['prize']), Decimal(500000))
        self.assertEqual(Decimal(first['prize_vc']), Decimal(500))
        # Ready to print on a graphic, which has no locale of its own.
        self.assertEqual(first['prize_label'], '₦500,000')
        fifth = [r for r in rows if r['place'] == 5]
        self.assertEqual(len(fifth), 4)
        self.assertEqual({Decimal(r['prize']) for r in fifth}, {Decimal(50000)})

    def test_a_prize_set_in_coins_still_reads_as_coins(self):
        t, _creator = naira_cup()
        TournamentPrizeDistribution.objects.filter(tournament=t, position=1).update(
            prize=700, amount_original=None, currency='VC')
        first = next(r for r in knockout_feed.places(t, RequestFactory().get('/')) if r['place'] == 1)
        self.assertEqual((Decimal(first['prize']), first['prize_currency']), (Decimal(700), 'VC'))
        self.assertEqual(first['prize_label'], '700 VC')

    def test_the_label_keeps_part_amounts(self):
        from .money import amount_label
        self.assertEqual(amount_label('1234.50', 'USD'), '$1,234.50')
        self.assertEqual(amount_label('', 'NGN'), '')
