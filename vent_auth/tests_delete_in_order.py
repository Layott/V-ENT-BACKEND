"""A delete must not depend on the database deferring its checks (inbox 698).

Django's CASCADE, on a database that cannot defer constraint checks (MySQL),
first sets a NULLABLE foreign key to NULL and only then deletes the row. When
that key is one half of an "exactly one of these" check constraint, the NULL
breaks the check and the whole delete rolls back with IntegrityError 3819.

It was found on 11 December 2026 deleting two rehearsal copies of the
Challengers Cup: `rehearsal_copy --delete` refused on progression_one_source.
The same shape sat on thirteen keys in seven models (progression lines, short
links, circuit members, wallet transactions, embed locks, domains and views),
so deleting a tournament with a short link, a user with a wallet line, or a
stage with a line out of it failed the same way. sqlite defers its checks, so
no test could see it.

Two halves:
  * the catcher: no nullable CASCADE key may appear in a check constraint;
    such a key uses `vent_auth.deletion.CASCADE_IN_ORDER`, which deletes the
    row before its parent and never writes the NULL.
  * the proof: the real deletes, run with MySQL's behaviour switched on.
"""
import uuid
from unittest import mock

from django.apps import apps
from django.db import connection, models
from django.test import SimpleTestCase, TestCase

from vent_auth.deletion import CASCADE_IN_ORDER, keys_nulled_under_a_check


class NoNullableCascadeKeyInACheckTests(SimpleTestCase):
    def test_no_model_nulls_a_key_its_own_check_constraint_needs(self):
        found = keys_nulled_under_a_check(apps.get_models())
        self.assertEqual(found, [], 'nullable CASCADE keys inside a check constraint: '
                         'use on_delete=CASCADE_IN_ORDER: %s' % found)

    def test_the_catcher_finds_the_fault_when_it_is_there(self):
        # Proven both ways: put Django's CASCADE back on one key and the
        # catcher must name exactly that key.
        progression = apps.get_model('vent_tournament', 'Progression')
        key = progression._meta.get_field('source')
        self.assertIs(key.remote_field.on_delete, CASCADE_IN_ORDER)
        with mock.patch.object(key.remote_field, 'on_delete', models.CASCADE):
            found = keys_nulled_under_a_check(apps.get_models())
        self.assertEqual(found, ['vent_tournament.Progression.source'])

    def test_a_key_outside_every_check_is_left_alone(self):
        # Progression.target is CASCADE but not nullable and in no check.
        progression = apps.get_model('vent_tournament', 'Progression')
        self.assertIs(progression._meta.get_field('target').remote_field.on_delete,
                      models.CASCADE)
        found = keys_nulled_under_a_check([progression])
        self.assertNotIn('vent_tournament.Progression.target', found)
        with mock.patch.object(progression._meta.get_field('target').remote_field,
                               'on_delete', models.CASCADE):
            self.assertEqual(keys_nulled_under_a_check([progression]), found)


class _AsMySQL:
    """Run a block the way MySQL deletes: no deferred constraint checks."""

    def __enter__(self):
        self._patch = mock.patch.object(type(connection.features),
                                        'can_defer_constraint_checks', False)
        self._patch.start()

    def __exit__(self, *exc):
        self._patch.stop()


class DeletesUnderMySQLRulesTests(TestCase):
    def setUp(self):
        from vent_tournament.tests import make_user
        from vent_tournament.tests_stage_engine import add_stage, field
        self.t, self.creator, regs = field(4, 'round_robin')
        self.groups = add_stage(self.t, 0, 'round_robin', label='Groups')
        self.knockout = add_stage(self.t, 1, 'single_elimination', label='Knockout')
        Progression = apps.get_model('vent_tournament', 'Progression')
        Progression.objects.filter(source__tournament=self.t).delete()
        self.line = Progression.objects.create(source=self.groups, target=self.knockout,
                                               place_to=2, order=0)
        ShortLink = apps.get_model('vent_event', 'ShortLink')
        self.link = ShortLink.objects.create(token='d698%s' % uuid.uuid4().hex[:8],
                                             tournament=self.t, target='/tournaments/x')
        self.make_user = make_user

    def test_the_switch_really_is_mysql_behaviour(self):
        # Without CASCADE_IN_ORDER the same delete fails: Django's own CASCADE
        # writes the NULL first. This is the 11 December failure, on sqlite.
        from django.db import IntegrityError, transaction
        Progression = apps.get_model('vent_tournament', 'Progression')
        key = Progression._meta.get_field('source')
        with mock.patch.object(key.remote_field, 'on_delete', models.CASCADE), _AsMySQL():
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    self.groups.delete()
        self.assertTrue(Progression.objects.filter(pk=self.line.pk).exists())

    def test_a_tournament_with_a_line_and_a_short_link_deletes(self):
        Progression = apps.get_model('vent_tournament', 'Progression')
        ShortLink = apps.get_model('vent_event', 'ShortLink')
        with _AsMySQL():
            self.t.delete()
        self.assertFalse(Progression.objects.filter(pk=self.line.pk).exists())
        self.assertFalse(ShortLink.objects.filter(pk=self.link.pk).exists())

    def test_a_stage_with_a_line_out_of_it_deletes_and_takes_the_line(self):
        Progression = apps.get_model('vent_tournament', 'Progression')
        with _AsMySQL():
            self.groups.delete()
        self.assertFalse(Progression.objects.filter(pk=self.line.pk).exists())
        self.assertTrue(type(self.knockout).objects.filter(pk=self.knockout.pk).exists())

    def test_a_user_with_wallet_lines_deletes(self):
        UserWallet = apps.get_model('vent_auth', 'UserWallet')
        Transaction = apps.get_model('vent_auth', 'Transaction')
        member = self.make_user(6980001)
        wallet = (UserWallet.objects.filter(user=member).first()
                  or UserWallet.objects.create(user_wallet_id='w%s' % uuid.uuid4().hex[:8],
                                               user=member, wallet_balance=0))
        line = Transaction.objects.create(wallet=wallet, type='top_up', amount=5,
                                          status='completed', description='Top up')
        with _AsMySQL():
            wallet.delete()
        self.assertFalse(Transaction.objects.filter(pk=line.pk).exists())
