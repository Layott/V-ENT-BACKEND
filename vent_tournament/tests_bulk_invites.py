"""Inviting many email addresses in one request (CEO, 10 December 2026,
inbox 657: "SHOULD BE A WAY TO SEND MAILS IN BULK").

Every address goes through the single-invite path, so these pin the shape of
the per-address answer, the cap, the collapse of duplicates and the permission.
"""

from django.core import mail
import datetime

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from vent_tournament.models import TournamentInvitation, TournamentRegistration
from vent_tournament import tests_invitations


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class BulkInviteTests(TestCase):
    def setUp(self):
        base = tests_invitations.InvitationTests('_invite')
        base.setUp()
        self.base = base
        self.tournament = base.tournament
        self.organiser = base.organiser
        self.stranger = base.stranger
        self.client = base.client

    def _post(self, user, payload):
        self.base._as(user)
        return self.client.post(
            '/tournament/%s/invitations/' % self.base._key(), payload,
            format='json')

    def test_mixed_list_in_one_request(self):
        mail.outbox = []
        response = self._post(self.organiser, {
            'emails': ['a@x.test', 'B@x.test', 'nonsense', 'A@X.test',
                       'c@x.test'],
            'message': 'Come play.'})
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['counts']['total'], 4)
        self.assertEqual(data['counts']['invited'], 3)
        self.assertEqual(data['counts']['refused'], 1)
        bad = [r for r in data['results'] if r['result'] == 'refused'][0]
        self.assertEqual(bad['email'], 'nonsense')
        self.assertEqual(bad['code'], 'VALIDATION_ERROR')
        self.assertEqual(TournamentInvitation.objects.filter(
            tournament=self.tournament).count(), 3)
        self.assertEqual(len(mail.outbox), 3)

    def test_pasted_text_is_split(self):
        response = self._post(self.organiser, {
            'emails': 'a@x.test, b@x.test;c@x.test\nd@x.test'})
        self.assertEqual(response.data['data']['counts']['invited'], 4)

    def test_asking_again_within_a_day_is_not_mailed_again(self):
        self._post(self.organiser, {'emails': ['a@x.test']})
        response = self._post(self.organiser, {'emails': ['a@x.test']})
        self.assertEqual(response.data['data']['counts']['already_invited'], 1)
        self.assertEqual(TournamentInvitation.objects.count(), 1)

    def test_over_the_cap_is_refused(self):
        emails = ['p%d@x.test' % i for i in range(51)]
        response = self._post(self.organiser, {'emails': emails})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'BULK_TOO_MANY')
        self.assertEqual(TournamentInvitation.objects.count(), 0)

    def test_a_stranger_is_refused(self):
        response = self._post(self.stranger, {'emails': ['a@x.test']})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(TournamentInvitation.objects.count(), 0)

    def test_signed_out_is_refused(self):
        self.client.credentials()
        response = self.client.post(
            '/tournament/%s/invitations/' % self.base._key(),
            {'emails': ['a@x.test']}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_empty_list_is_refused(self):
        response = self._post(self.organiser, {'emails': []})
        self.assertEqual(response.status_code, 400)

    def test_single_email_form_unchanged(self):
        response = self._post(self.organiser, {'email': 'solo@x.test'})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['invitation']['email'],
                         'solo@x.test')


    def test_bulk_repeat_within_a_day_sends_no_second_email(self):
        self._post(self.organiser, {'emails': ['a@x.test']})
        mail.outbox = []
        response = self._post(self.organiser, {'emails': ['a@x.test']})
        self.assertEqual(response.data['data']['counts']['already_invited'], 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_bulk_repeat_after_a_day_is_a_reminder(self):
        self._post(self.organiser, {'emails': ['a@x.test']})
        TournamentInvitation.objects.update(
            created_at=timezone.now() - datetime.timedelta(hours=25))
        response = self._post(self.organiser, {'emails': ['a@x.test']})
        self.assertEqual(response.data['data']['counts']['reminded'], 1)

    def test_single_repeat_still_reminds(self):
        self._post(self.organiser, {'email': 'a@x.test'})
        response = self._post(self.organiser, {'email': 'a@x.test'})
        self.assertTrue(response.data['data']['reminded'])

    def test_somebody_already_entered_is_refused_on_both_paths(self):
        TournamentRegistration.objects.create(
            tournament=self.tournament, user=self.stranger, status='confirmed')
        single = self._post(self.organiser, {'email': self.stranger.email})
        self.assertEqual(single.status_code, 409)
        self.assertEqual(single.data['code'], 'ALREADY_ENTERED')
        bulk = self._post(self.organiser, {'emails': [self.stranger.email]})
        self.assertEqual(bulk.data['data']['results'][0]['code'],
                         'ALREADY_ENTERED')
        self.assertEqual(TournamentInvitation.objects.count(), 0)

    @override_settings(AUTH_THROTTLE_ENABLED=True)
    def test_posting_is_limited_and_reading_is_not(self):
        cache.clear()
        codes = [self._post(self.organiser, {'email': 'p%d@x.test' % i}).status_code
                 for i in range(11)]
        self.assertEqual(codes[-1], 429)
        self.assertNotIn(429, codes[:10])
        self.base._as(self.organiser)
        listing = self.client.get('/tournament/%s/invitations/' % self.base._key())
        self.assertEqual(listing.status_code, 200)
        cache.clear()
