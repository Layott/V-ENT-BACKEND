"""A person sets their own date of birth, and changes it whenever they like (inbox 351, 634)."""
import datetime

from django.test import TestCase

from .models import UserProfile
from .tests_dm_policy import a_user


class BirthdayTests(TestCase):

    def setUp(self):
        self.me, self.auth = a_user('bday')
        self.other, _ = a_user('bdayother')

    def post(self, value, **extra):
        return self.client.post('/setting/birthday/', data=dict({'date_of_birth': value}, **extra),
                                content_type='application/json', **self.auth)

    def test_set_then_changed_whenever(self):
        """CEO, 4 December 2026 (inbox 634): "allow them swap it whenever"."""
        res = self.post('2004-05-06')
        self.assertEqual(res.status_code, 200, res.content[:200])
        again = self.post('1990-01-01')
        self.assertEqual(again.status_code, 200, again.content[:200])
        self.assertEqual(again.json()['data']['date_of_birth'], '1990-01-01')
        self.assertEqual(UserProfile.objects.get(user=self.me).date_of_birth, datetime.date(1990, 1, 1))

    def test_read_back(self):
        self.post('2001-02-03')
        data = self.client.get('/setting/birthday/', **self.auth).json()['data']
        self.assertEqual(data, {'date_of_birth': '2001-02-03'})

    def test_impossible_dates_are_refused(self):
        future = (datetime.date.today() + datetime.timedelta(days=2)).isoformat()
        for value in (future, '1850-01-01', 'yesterday', ''):
            res = self.post(value)
            self.assertEqual(res.json()['code'], 'BIRTHDAY_INVALID', value)

    def test_only_your_own(self):
        self.post('2000-01-01', user_id=self.other.user_id)
        self.assertIsNone(UserProfile.objects.filter(user=self.other).values_list(
            'date_of_birth', flat=True).first())

    def test_signed_out_is_refused(self):
        res = self.client.post('/setting/birthday/', data={'date_of_birth': '2000-01-01'},
                               content_type='application/json')
        self.assertIn(res.status_code, (401, 403))
