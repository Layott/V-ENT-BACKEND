"""Helpers named in the event creation wizard (build list B5, inbox 608-4).

The event twin of vent_tournament/tests_wizard_staff_b5.py: the same name is
answered the same way at the wizard and at the console's own door, a wrong name
is refused before the event is written, and only the organiser hands out
management.
"""
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import RoleInvite, Users

from .models import Event, EventManager
from . import tests_create_event_rules as event_rules


def person(name):
    user = Users.objects.create(username=name, email='%s@vent.test' % name,
                                login_session_token=('t-%s' % name)[:16], is_active=True)
    user.login_session_created_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class EventWizardStaffTests(TestCase):
    create = event_rules.CreateEventRulesTests.create

    def setUp(self):
        event_rules.CreateEventRulesTests.setUp(self)
        self.helper, self.helper_auth = person('ew_helper')

    def test_helpers_arrive_with_the_event(self):
        res = self.create(staff=[{'who': '@ew_helper', 'role': 'door'},
                                 {'who': 'usher@newcomer.test', 'role': 'manager'}])
        self.assertEqual(res.status_code, 201, res.content[:300])
        event = Event.objects.get(name='Rules Con')
        self.assertEqual(EventManager.objects.get(event=event, user=self.helper).role, 'door')
        self.assertEqual(RoleInvite.objects.get(email='usher@newcomer.test').role, 'manager')

    def test_a_wrong_name_is_refused_before_the_event_is_written(self):
        res = self.create(staff=[{'who': 'nobody_by_that_name'}])
        self.assertEqual(res.status_code, 400)
        body = res.json()
        self.assertEqual(body['code'], 'USER_NOT_FOUND')
        self.assertEqual(body['data']['field_errors'], {'staff': 'nobody_by_that_name'})
        self.assertFalse(Event.objects.exists())

    def test_a_role_that_is_not_an_event_role_is_refused(self):
        res = self.create(staff=[{'who': 'ew_helper', 'role': 'owner'}])
        self.assertEqual(res.json()['code'], 'VALIDATION_FAILED')
        self.assertFalse(Event.objects.exists())

    def test_saving_again_adds_helpers_but_only_for_the_organiser(self):
        self.create()
        event = Event.objects.get(name='Rules Con')
        url = '/event/edit-event/%s/' % event.slug
        res = self.client.put(url, data={'staff': [{'who': 'ew_helper'}]},
                              content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertTrue(EventManager.objects.filter(event=event, user=self.helper).exists())
        # The manager just added cannot add a third person this way.
        third, _ = person('ew_third')
        res = self.client.put(url, data={'staff': [{'who': 'ew_third'}]},
                              content_type='application/json', **self.helper_auth)
        self.assertEqual(res.status_code, 403)
        self.assertFalse(EventManager.objects.filter(event=event, user=third).exists())

    def test_an_organisation_that_does_not_exist_is_a_refusal_not_a_crash(self):
        res = self.create(organization='no-such-organisation-anywhere')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'ORG_NOT_FOUND')

    def test_the_console_door_answers_the_same_name_the_same_way(self):
        self.create()
        event = Event.objects.get(name='Rules Con')
        res = self.client.post('/event/%s/managers/' % event.slug, data={'username': 'nobody_by_that_name'},
                               content_type='application/json', **self.auth)
        self.assertEqual((res.status_code, res.json()['code']), (404, 'USER_NOT_FOUND'))
        res = self.client.post('/event/%s/managers/' % event.slug, data={'username': 'ruleOwner'},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.json()['code'], 'ALREADY_THE_ORGANIZER')
