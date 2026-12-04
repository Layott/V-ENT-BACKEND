"""A first screen asking for the wallet twice at once (venue copy walk, 4 December 2026).

The home page asks for the balance and the history together. For somebody with no
wallet yet both requests found none and both made one; the second broke the
one-wallet-per-person rule and answered 500.
"""
from unittest import mock

from django.test import TestCase

from .models import Users, UserWallet
from .views_helpers import create_user_wallet, get_or_create_user_wallet


class WalletRaceTests(TestCase):
    def test_the_loser_of_the_race_gets_the_winners_wallet(self):
        user = Users.objects.create(username='race_user', email='race@vent.test')
        made = create_user_wallet(user)  # the other request, a moment earlier
        real_filter = UserWallet.objects.filter
        calls = {'n': 0}

        def filter_missing_once(*args, **kwargs):
            # This request looked before the other one had saved.
            calls['n'] += 1
            if calls['n'] == 1:
                return UserWallet.objects.none()
            return real_filter(*args, **kwargs)

        with mock.patch.object(UserWallet.objects, 'filter', side_effect=filter_missing_once):
            wallet = get_or_create_user_wallet(user)
        self.assertEqual(wallet.pk, made.pk)
        self.assertEqual(UserWallet.objects.filter(user=user).count(), 1)

    def test_somebody_with_no_wallet_gets_one(self):
        user = Users.objects.create(username='race_user2', email='race2@vent.test')
        wallet = get_or_create_user_wallet(user)
        self.assertEqual(wallet.user_id, user.pk)
        self.assertEqual(get_or_create_user_wallet(user).pk, wallet.pk)
