"""The one sign-in screen asks what comes after an email address (inbox 722)."""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from vent_auth.models import Users

URL = '/auth/sign-in/start/'


class SignInStartTests(TestCase):
    def ask(self, email):
        return APIClient().post(URL, {'email': email}, format='json')

    def make(self, name, **fields):
        password = fields.pop('password', 'Passw0rd!x')
        user = Users(username=name, email=f'{name}@example.com', full_name=name, **fields)
        if password:
            user.set_password(password)
        user.save()
        return user

    def test_an_account_with_a_password_is_asked_for_it_and_its_name_is_not_said(self):
        self.make('ada', is_active=True)
        self.assertEqual(self.ask('ADA@example.com').data['data'], {'next': 'password'})

    def test_nobody_yet_goes_to_create(self):
        self.assertEqual(self.ask('new@example.com').data['data'], {'next': 'create'})

    def test_a_google_account_with_no_password_is_sent_to_google(self):
        self.make('gugu', is_active=True, signup_type='google', provider_id='1', password=None)
        self.assertEqual(self.ask('gugu@example.com').data['data'], {'next': 'google'})

    def test_a_google_account_that_set_a_password_may_use_it(self):
        self.make('gata', is_active=True, signup_type='google', provider_id='2')
        self.assertEqual(self.ask('gata@example.com').data['data'], {'next': 'password'})

    def test_a_waitlist_address_finishes_under_the_name_it_holds(self):
        self.make('wale', is_active=False, password=None)
        self.assertEqual(self.ask('wale@example.com').data['data'],
                         {'next': 'create', 'username': 'wale'})

    def test_a_username_is_never_looked_up(self):
        self.make('ada', is_active=True)
        self.assertEqual(self.ask('ada').data, self.ask('nobody_here').data)

    def test_nothing_typed_is_refused_with_a_code(self):
        res = self.ask('  ')
        self.assertEqual((res.status_code, res.data['code']), (400, 'EMAIL_REQUIRED'))

    def test_the_old_lookup_that_gave_out_usernames_is_gone(self):
        self.assertEqual(APIClient().post('/auth/get-username-with-email/',
                                          {'email': 'a@b.co'}, format='json').status_code, 404)

    @override_settings(AUTH_THROTTLE_ENABLED=True)
    def test_it_is_limited(self):
        cache.clear()
        codes = [self.ask('new@example.com').status_code for _ in range(21)]
        cache.clear()
        self.assertEqual((codes[19], codes[20]), (200, 429))
