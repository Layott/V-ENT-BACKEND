"""Every new account gets one welcome email and one notification (inbox 686)."""
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import Notification, Users
from .tests_social_auth import CLAIMS, VERIFY

SEND = 'vent_auth.emails.send_welcome'


@override_settings(GOOGLE_CLIENT_ID='client-id.apps.googleusercontent.com')
class WelcomeNewAccountTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def google(self):
        with patch(VERIFY, return_value=CLAIMS):
            return self.client.post('/auth/social-auth/',
                                    {'provider': 'google', 'id_token': 't'}, format='json')

    def test_a_new_google_account_is_welcomed_once(self):
        with patch(SEND, return_value=True) as send:
            res = self.google()
        self.assertEqual(res.status_code, 201, res.data)
        send.assert_called_once()
        self.assertEqual(send.call_args[0][0], 'ada@example.com')
        user = Users.objects.get(email='ada@example.com')
        self.assertEqual(Notification.objects.filter(
            user=user, title='Welcome to V-ENT').count(), 1)

    def test_signing_in_again_sends_nothing(self):
        with patch(SEND, return_value=True):
            self.google()
        with patch(SEND, return_value=True) as send:
            res = self.google()
        self.assertEqual(res.status_code, 200, res.data)
        send.assert_not_called()
        self.assertEqual(Notification.objects.filter(title='Welcome to V-ENT').count(), 1)

    def test_a_mail_failure_does_not_break_google_sign_in(self):
        with patch(SEND, side_effect=RuntimeError('relay down')):
            res = self.google()
        self.assertEqual(res.status_code, 201, res.data)
        self.assertIn('session_token', res.data['data'])

    @override_settings(DEBUG=True)
    def test_email_signup_is_welcomed_once(self):
        with patch(SEND, return_value=True) as send, \
                patch('vent_auth.emails.send_verify_email', return_value=True):
            res = self.client.post('/auth/signup/', {
                'username': 'newbie', 'email': 'newbie@example.com',
                'password': 'Str0ng!Passw0rd'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        send.assert_called_once()
        self.assertEqual(Notification.objects.filter(
            user__username='newbie', title='Welcome to V-ENT').count(), 1)
