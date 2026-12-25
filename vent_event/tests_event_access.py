"""A helper on an event is told, and the event page shows them the way in.

Inbox 692 (11 December 2026), the event twin of 684 and 685 on tournaments:
the event page offered its organiser links to the creator alone, and somebody
added as a manager or put on the door was added in silence. GET
/event/<ref>/access/ answers every viewer with the same shape, and adding a
helper writes a notification carrying the link to what they were given.
"""
import uuid

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, Notification, Organization, OrgMember, Users
from vent_event import manager_add
from vent_event.models import Event, EventManager


def a_user(tag):
    user = Users.objects.create(
        username='%s_%s' % (tag, uuid.uuid4().hex[:5]),
        email='%s@vent.test' % uuid.uuid4().hex[:8], is_active=True,
        login_session_token=('tk%s' % uuid.uuid4().hex)[:16])
    user.login_session_created_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class EventAccessTests(TestCase):
    def setUp(self):
        self.creator, self.creator_auth = a_user('ea_creator')
        self.manager, self.manager_auth = a_user('ea_manager')
        self.org_events, self.org_events_auth = a_user('ea_orgevents')
        self.door, self.door_auth = a_user('ea_door')
        self.stranger, self.stranger_auth = a_user('ea_stranger')
        org_owner, _ = a_user('ea_orgowner')
        self.org = Organization.objects.create(
            org_name='Access Org %s' % uuid.uuid4().hex[:4],
            org_owner=org_owner, org_creator=org_owner)
        OrgMember.objects.create(org=self.org, user=self.org_events,
                                 role='manager', scopes=['events'])
        game, _ = Games.objects.get_or_create(game_title='EA FC 26')
        now = timezone.now()
        self.event = Event.objects.create(
            name='Access %s' % uuid.uuid4().hex[:4], game=game,
            creator=self.creator, organization=self.org,
            event_type='physical', desc='x', entry_fee=0,
            reg_start_date=now, reg_end_date=now + timezone.timedelta(days=5),
            start_date=now + timezone.timedelta(days=10),
            end_date=now + timezone.timedelta(days=10, hours=6))
        EventManager.objects.create(event=self.event, user=self.manager, role='manager')
        EventManager.objects.create(event=self.event, user=self.door, role='door')

    def access(self, auth=None, ref=None):
        res = self.client.get('/event/%s/access/' % (ref or self.event.slug), **(auth or {}))
        return res.status_code, res.json()

    def test_everybody_gets_the_same_shape(self):
        keys = {'signed_in', 'role', 'is_owner', 'may_run', 'may_work_the_door',
                'may_read_console', 'as_admin'}
        for auth in (None, self.stranger_auth, self.creator_auth, self.manager_auth,
                     self.org_events_auth, self.door_auth):
            code, body = self.access(auth)
            self.assertEqual(code, 200)
            self.assertEqual(body['status'], 'success')
            self.assertEqual(set(body['data']), keys)

    def test_signed_out_and_strangers_may_do_nothing(self):
        _, out = self.access()
        self.assertFalse(out['data']['signed_in'])
        _, stranger = self.access(self.stranger_auth)
        self.assertTrue(stranger['data']['signed_in'])
        for body in (out, stranger):
            data = body['data']
            self.assertIsNone(data['role'])
            self.assertFalse(any(data[k] for k in ('is_owner', 'may_run', 'may_work_the_door',
                                                   'may_read_console', 'as_admin')))

    def test_a_dead_token_is_answered_as_signed_out_not_refused(self):
        code, body = self.access({'HTTP_AUTHORIZATION': 'Bearer nobodyhasthis1234'})
        self.assertEqual(code, 200)
        self.assertFalse(body['data']['signed_in'])

    def test_each_role_is_named_for_what_it_does(self):
        cases = [
            (self.creator_auth, 'owner', True, True),
            (self.manager_auth, 'manager', True, True),
            (self.org_events_auth, 'org', True, True),
            (self.door_auth, 'door', False, True),
        ]
        for auth, role, may_run, door in cases:
            _, body = self.access(auth)
            data = body['data']
            self.assertEqual(data['role'], role)
            self.assertEqual(data['may_run'], may_run, role)
            self.assertEqual(data['may_work_the_door'], door, role)
            self.assertTrue(data['may_read_console'], role)
            self.assertEqual(data['is_owner'], role == 'owner')
            self.assertFalse(data['as_admin'])

    def test_the_org_events_manager_named_on_the_door_still_runs_it(self):
        EventManager.objects.create(event=self.event, user=self.org_events, role='door')
        _, body = self.access(self.org_events_auth)
        self.assertEqual(body['data']['role'], 'org')
        self.assertTrue(body['data']['may_run'])

    def test_the_old_numeric_address_answers_too(self):
        code, body = self.access(self.manager_auth, ref=str(self.event.event_id))
        self.assertEqual(code, 200)
        self.assertEqual(body['data']['role'], 'manager')

    def test_an_unknown_event_is_404_with_a_code(self):
        code, body = self.access(self.manager_auth, ref='no-such-event-692')
        self.assertEqual(code, 404)
        self.assertEqual(body['code'], 'NOT_FOUND')


class EventHelperIsToldTests(TestCase):
    def setUp(self):
        self.creator, self.creator_auth = a_user('et_creator')
        self.person, _ = a_user('et_person')
        org = Organization.objects.create(
            org_name='Tell Org %s' % uuid.uuid4().hex[:4],
            org_owner=self.creator, org_creator=self.creator)
        game, _ = Games.objects.get_or_create(game_title='EA FC 26')
        now = timezone.now()
        self.event = Event.objects.create(
            name='Tell %s' % uuid.uuid4().hex[:4], game=game,
            creator=self.creator, organization=org,
            event_type='physical', desc='x', entry_fee=0,
            reg_start_date=now, reg_end_date=now + timezone.timedelta(days=5),
            start_date=now + timezone.timedelta(days=10),
            end_date=now + timezone.timedelta(days=10, hours=6))

    def told(self):
        return list(Notification.objects.filter(user=self.person).order_by('id'))

    def add(self, role):
        res = self.client.post('/event/%s/managers/' % self.event.slug,
                               {'username': self.person.username, 'role': role},
                               content_type='application/json', **self.creator_auth)
        self.assertIn(res.status_code, (200, 201), res.content[:300])
        return res

    def test_a_new_manager_is_told_with_the_console_link(self):
        self.add('manager')
        notes = self.told()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].link, '/events/%s/manage' % self.event.slug)
        self.assertIn(self.event.name, notes[0].title)
        self.assertIn(self.creator.username, notes[0].body)

    def test_door_staff_are_told_with_the_door_list_link(self):
        self.add('door')
        notes = self.told()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].link, '/events/%s/attendees' % self.event.slug)
        self.assertIn('door', notes[0].title)

    def test_adding_again_with_the_same_role_says_nothing_new(self):
        self.add('manager')
        self.add('manager')
        self.assertEqual(len(self.told()), 1)

    def test_moving_from_the_door_to_managing_is_told(self):
        self.add('door')
        self.add('manager')
        notes = self.told()
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[-1].link, '/events/%s/manage' % self.event.slug)

    def test_a_failed_message_never_stops_the_role(self):
        from unittest import mock
        with mock.patch('vent_auth.views_notifications.create_notification',
                        side_effect=RuntimeError('mail down')):
            done = manager_add.add(self.event, self.creator, self.person, None, 'manager')
        self.assertTrue(done['made'])
        self.assertTrue(EventManager.objects.filter(event=self.event, user=self.person).exists())
