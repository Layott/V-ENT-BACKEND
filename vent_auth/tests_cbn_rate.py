"""The CBN's dollar behind every converted price (inbox 761).

CEO, 30 December 2026: "CBN rate plus a margin". The network is never touched:
`cbn.fetch` is replaced, and `read_days` is given answers in the exact shape the
CBN sends.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from . import cbn, rates
from .models import AdminSetting, Currency, DollarRate, Notification
from .tests_rates import an_admin

D = Decimal


def row(day='December-29-2026', rate='1390.8991', **more):
    """One row as the CBN sends it, every field."""
    return dict({'id': 2527, 'closingrate': '1384.0000', 'ratedate': day,
                 'highestrate': '1384.9900', 'lowestrate': '1379.0000',
                 'weightedAvgRate': rate, 'simpleAvgRate': '1383.0629',
                 'noOfDeals': '261'}, **more)


class ReadingTests(SimpleTestCase):
    def test_a_day_and_its_weighted_average(self):
        self.assertEqual(cbn.read_days([row()]), {date(2026, 12, 29): D('1390.8991')})

    def test_things_that_are_not_rates(self):
        for bad in (None, '', '0', '13.9089', '1390899.1', '1390.89911', '1,390.89',
                    'NaN', '-1390.89', '1e3', '\u0661\u0663\u0669\u0660'):
            self.assertIsNone(cbn.rate_of(bad), bad)

    def test_things_that_are_not_days(self):
        for bad in (None, '', '2026-12-29', 'Smarch-01-2026', 'February-30-2026'):
            self.assertIsNone(cbn.day_of(bad), bad)

    def test_a_day_with_two_figures_is_left_out(self):
        got = cbn.read_days([row(), row(rate='1400.0000'), row('December-28-2026', '1389.5')])
        self.assertEqual(got, {date(2026, 12, 28): D('1389.5000')})

    def test_an_answer_that_is_mostly_unreadable_is_refused(self):
        with self.assertRaises(cbn.CbnError):
            cbn.read_days([row(), row(rate=''), row(rate='')])

    def test_an_answer_that_is_not_a_list_is_refused(self):
        for bad in (None, {}, [], {'error': 'down'}, 'maintenance'):
            with self.assertRaises(cbn.CbnError):
                cbn.read_days(bad)

    def test_a_connection_that_fails_is_a_cbn_error(self):
        for fault in (TimeoutError('slow'), ConnectionResetError('gone')):
            with mock.patch('urllib.request.urlopen', side_effect=fault):
                with self.assertRaises(cbn.CbnError):
                    cbn.fetch()


class CbnCase(TestCase):
    def setUp(self):
        Currency.objects.update_or_create(code='NGN', defaults={
            'name': 'Naira', 'symbol': 'N', 'rate_from_ngn': 1})
        for code, per in (('USD', None), ('GHS', D('11.5')), ('GBP', D('0.75'))):
            Currency.objects.update_or_create(code=code, defaults={
                'name': code, 'symbol': code, 'rate_from_ngn': D('0.5'),
                'per_usd': per, 'per_usd_at': timezone.now() if per else None})
        self.today = timezone.localdate()

    def read(self, days):
        with mock.patch('vent_auth.cbn.fetch', return_value=days):
            return rates.read_cbn()

    def rate(self, code):
        return Currency.objects.get(code=code).rate_from_ngn


class FollowingTests(CbnCase):
    def test_every_currency_follows_the_cbn_dollar(self):
        self.assertIsNone(self.read({self.today: D('1400.0000')}))
        self.assertEqual(self.rate('USD'), D('0.00071429'))
        self.assertEqual(self.rate('GHS'), D('0.00821429'))
        self.assertEqual(self.rate('GBP'), D('0.00053571'))
        self.assertEqual(self.rate('NGN'), 1)

    def test_a_margin_makes_the_dollar_cost_more_naira(self):
        self.read({self.today: D('1400.0000')})
        rates.set_margin(D('5'))
        self.assertEqual(self.rate('USD'), D('0.00068027'))   # 1 / 1470
        self.assertEqual(self.rate('GHS'), D('0.00782313'))   # 11.5 / 1470
        # The stored figure stays the CBN's own.
        self.assertEqual(rates.in_use()[0].naira, D('1400.0000'))

    def test_a_revised_day_takes_its_new_figure(self):
        self.read({self.today: D('1400.0000')})
        self.read({self.today: D('1410.0000')})
        self.assertEqual(DollarRate.objects.filter(source='cbn').count(), 1)
        self.assertEqual(rates.in_use()[0].naira, D('1410.0000'))

    def test_a_failed_read_changes_nothing_and_warns_nobody(self):
        an_admin()
        self.read({self.today: D('1400.0000')})
        before = self.rate('USD')
        with mock.patch('vent_auth.cbn.fetch', side_effect=cbn.CbnError('down')):
            self.assertEqual(rates.read_cbn(), 'down')
        self.assertEqual(self.rate('USD'), before)
        self.assertFalse(Notification.objects.exists())

    def test_the_feed_is_the_dollar_only_until_the_cbn_is_read(self):
        feed = {'USD': 0.000718, 'GHS': 0.0083, 'GBP': 0.00053}
        with mock.patch('vent_auth.rates.fetch_rates', return_value=(feed, None)):
            rates.refresh_rates()
        self.assertEqual(rates.in_use()[0].source, 'feed')
        self.read({self.today - timedelta(days=1): D('1400.0000')})
        with mock.patch('vent_auth.rates.fetch_rates', return_value=(feed, None)):
            rates.refresh_rates()
        self.assertEqual(rates.in_use()[0].source, 'cbn')
        self.assertEqual(self.rate('USD'), D('0.00071429'))
        self.assertEqual(DollarRate.objects.filter(source='feed').count(), 1)

    def test_a_feed_with_no_dollar_writes_nothing(self):
        with mock.patch('vent_auth.rates.fetch_rates', return_value=({'GHS': 0.0083}, None)):
            updated, _skipped, error = rates.refresh_rates()
        self.assertEqual(updated, 0)
        self.assertTrue(error)
        self.assertEqual(self.rate('GHS'), D('0.5'))

    def test_a_rate_is_as_fresh_as_its_older_half(self):
        old = timezone.now() - timedelta(days=9)
        Currency.objects.filter(code='GHS').update(per_usd_at=old)
        self.read({self.today: D('1400.0000')})
        self.assertEqual(Currency.objects.get(code='GHS').rate_updated, old)
        self.assertGreater(Currency.objects.get(code='USD').rate_updated, old)


class JumpTests(CbnCase):
    def days(self, *figures):
        start = self.today - timedelta(days=len(figures) - 1)
        return {start + timedelta(days=i): D(f) for i, f in enumerate(figures)}

    def test_one_slipped_day_is_held(self):
        self.read(self.days('1400', '14000'))
        used, waiting = rates.in_use()
        self.assertEqual(used.naira, D('1400'))
        self.assertEqual([r.naira for r in waiting], [D('14000')])

    def test_the_next_normal_day_is_used(self):
        self.read(self.days('1400', '14000', '1410'))
        self.assertEqual(rates.in_use()[0].naira, D('1410'))
        self.assertEqual(rates.in_use()[1], [])

    def test_a_real_move_is_used_when_a_second_day_agrees(self):
        self.read(self.days('1400', '1900', '1950'))
        self.assertEqual(rates.in_use()[0].naira, D('1950'))

    def test_the_admins_hear_of_a_held_day_once(self):
        admin, _ = an_admin()
        an_admin(role='mod_admin', token='mod-cbn')
        self.read(self.days('1400', '14000'))
        self.read(self.days('1400', '14000'))
        self.assertEqual([n.user_id for n in Notification.objects.all()], [admin.user_id])


class StaleTests(CbnCase):
    def test_weekdays_between(self):
        friday = date(2026, 12, 18)
        for days, missed in ((0, 0), (1, 0), (3, 0), (4, 1), (5, 2)):
            self.assertEqual(rates.business_days_missed(friday, friday + timedelta(days=days)),
                             missed, days)

    def test_an_old_rate_tells_the_admins_once_and_stays(self):
        admin, _ = an_admin()
        self.read({self.today - timedelta(days=8): D('1400')})
        with mock.patch('vent_auth.cbn.fetch', side_effect=cbn.CbnError('down')):
            rates.read_cbn()
        self.assertEqual(Notification.objects.filter(user=admin).count(), 1)
        self.assertEqual(rates.in_use()[0].naira, D('1400'))


class ScreenTests(CbnCase):
    def setUp(self):
        super().setUp()
        self.admin, self.auth = an_admin(role='finance_admin')
        self.read({self.today: D('1400.0000')})

    def patch(self, path, data, auth=None):
        return self.client.patch('/auth/admin/rates/%s/' % path, data=data,
                                 content_type='application/json', **(auth or self.auth))

    def test_the_margin_is_set_from_the_rates_page(self):
        res = self.patch('margin', {'margin_pct': '2.5'})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['data']['margin_pct'], '2.5')
        self.assertEqual(res.json()['data']['naira'], '1400.0000')
        self.assertEqual(res.json()['data']['naira_with_margin'], '1435.0000')
        self.assertEqual(self.rate('USD'), D('0.00069686'))

    def test_a_margin_that_is_not_one_is_refused(self):
        for bad in (-1, 101, 'lots', '', None, 'NaN', True):
            res = self.patch('margin', {'margin_pct': bad})
            self.assertEqual((res.status_code, res.json()['code']), (400, 'MARGIN_INVALID'), bad)
        self.assertEqual(rates.margin_pct(), 0)

    def test_only_who_keeps_the_rates_may_set_it(self):
        _u, moderator = an_admin(role='mod_admin', token='mod-cbn')
        self.assertEqual(self.patch('margin', {'margin_pct': 5}, moderator).status_code, 403)
        self.assertIn(self.client.patch('/auth/admin/rates/margin/', {'margin_pct': 5},
                                        content_type='application/json').status_code, (401, 403))
        self.assertEqual(rates.margin_pct(), 0)

    def test_an_old_settings_tab_does_not_undo_the_margin(self):
        _u, root = an_admin(token='root-cbn')
        blob = self.client.get('/auth/admin/settings/', **root).json()['data']
        rates.set_margin(D('4'))
        res = self.client.post('/auth/admin/settings/', data=blob,
                               content_type='application/json', **root)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(rates.margin_pct(), 4)

    def test_a_typed_rate_stays_until_it_is_told_to_follow(self):
        self.assertTrue(self.patch('GHS', {'rate_from_ngn': 0.009}).json()['data']['set_by_hand'])
        self.read({self.today: D('1500.0000')})
        self.assertEqual(self.rate('GHS'), D('0.009'))
        self.assertEqual(self.rate('USD'), D('0.00066667'))
        res = self.patch('GHS', {'follow': True})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['data']['rate_from_ngn'], '0.00766667')
        self.assertFalse(res.json()['data']['set_by_hand'])

    def test_a_currency_the_feed_never_priced_cannot_follow(self):
        Currency.objects.filter(code='GBP').update(per_usd=None)
        self.assertEqual(self.patch('GBP', {'follow': True}).json()['code'], 'RATE_NOT_AUTOMATIC')

    def test_a_refresh_says_when_the_cbn_did_not_answer(self):
        with mock.patch('vent_auth.views_admin_rates.refresh_rates', return_value=(2, [], None)), \
                mock.patch('vent_auth.cbn.fetch', side_effect=cbn.CbnError('down')):
            res = self.client.post('/auth/admin/rates/refresh/', **self.auth)
        self.assertEqual((res.status_code, res.json()['code']), (502, 'CBN_UNAVAILABLE'))

    def test_everybody_is_told_the_source_and_not_the_figures(self):
        rates.set_margin(D('3'))
        dollar = self.client.get('/auth/currencies/').json()['data']['dollar']
        self.assertEqual(dollar, {'source': 'cbn', 'day': self.today.isoformat(), 'has_margin': True})

    def test_the_page_answers_before_any_read(self):
        DollarRate.objects.all().delete()
        res = self.client.get('/auth/admin/rates/', **self.auth)
        self.assertIsNone(res.json()['data']['dollar']['naira'])
        self.assertIsNone(self.client.get('/auth/currencies/').json()['data']['dollar']['source'])
        self.assertEqual(self.patch('margin', {'margin_pct': 1}).status_code, 200)

    def test_the_command_says_what_it_read(self):
        from io import StringIO
        out, err = StringIO(), StringIO()
        with mock.patch('vent_auth.cbn.fetch', return_value={self.today: D('1400')}):
            call_command('read_cbn_rate', stdout=out)
        self.assertIn('N1400.0000 for $1', out.getvalue())
        with mock.patch('vent_auth.cbn.fetch', side_effect=cbn.CbnError('down')):
            call_command('read_cbn_rate', stdout=out, stderr=err)
        self.assertIn('still in place', err.getvalue())

    def test_the_margin_starts_at_nothing(self):
        AdminSetting.objects.all().delete()
        self.assertEqual(rates.margin_pct(), 0)

    def test_the_records_screen_cannot_write_a_rate(self):
        from . import records
        may = {f.name for f in Currency._meta.concrete_fields if records.editable(Currency, f)}
        self.assertIn('name', may)
        self.assertFalse(may & {'rate_from_ngn', 'rate_updated', 'per_usd', 'per_usd_at', 'set_by_hand'})
        self.assertFalse([f for f in DollarRate._meta.concrete_fields if records.editable(DollarRate, f)])
