"""A new helper is told, with the way in (inbox 684).

CEO, 11 December 2026, the Challengers Cup: "it showed them as added but
nothing was sent to the person's email or their notification on the website".
Adding somebody who already had an account wrote the helper row and said
nothing to anybody.
"""
from django.test import TestCase

from vent_auth.models import Notification

from .tests import client_for, make_tournament, make_user


class HelperIsToldTests(TestCase):
    def setUp(self):
        self.organiser = make_user(7841)
        self.helper = make_user(7842)
        self.t = make_tournament(self.organiser)
        self.base = '/tournament/%s/staff/' % self.t.slug

    def add(self):
        return client_for(self.organiser).post(
            self.base, {'username': self.helper.username, 'permissions': ['report']},
            format='json')

    def test_an_added_helper_gets_a_notification_with_the_console_link(self):
        res = self.add()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['data']['added'])
        told = Notification.objects.filter(user=self.helper)
        self.assertEqual(told.count(), 1)
        note = told.first()
        self.assertEqual(note.link, '/tournaments/%s/manage' % self.t.slug)
        self.assertIn(self.t.tournament_title, note.title)
        self.assertIn(self.organiser.username, note.body)

    def test_adding_the_same_helper_again_tells_them_nothing_new(self):
        self.add()
        res = self.add()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(res.json()['data']['added'])
        self.assertEqual(Notification.objects.filter(user=self.helper).count(), 1)

    def test_the_organiser_is_not_notified_about_their_own_add(self):
        self.add()
        self.assertFalse(Notification.objects.filter(
            user=self.organiser, link__endswith='/manage').exists())
