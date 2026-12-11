"""An invited person may register after the window closes, until it starts (inbox 671)."""
import itertools
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from . import next_actions
from .models import TournamentInvitation
from .tests import client_for, make_tournament, make_user

_N = itertools.count(4900000)


def person():
    return make_user(next(_N))


class InvitedLateRegisterTests(TestCase):
    def setUp(self):
        self.org = person()
        self.t = make_tournament(self.org)
        self.t.registration_closes_at = timezone.now() - timedelta(hours=1)
        self.t.start_date_and_time = timezone.now() + timedelta(days=1)
        self.t.save(update_fields=['registration_closes_at', 'start_date_and_time'])
        self.player = person()

    def join(self, user=None):
        return client_for(user or self.player).post(
            '/tournament/join-tournament/', {'tournament_id': self.t.slug}, format='json')

    def invite(self, status, user=None):
        return TournamentInvitation.objects.create(
            tournament=self.t, user=user or self.player, status=status, invited_by=self.org)

    def test_a_stranger_is_refused(self):
        res = self.join()
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'REGISTRATION_CLOSED')

    def test_pending_invitation_registers(self):
        self.invite(TournamentInvitation.PENDING)
        self.assertEqual(self.join().status_code, 201)
        self.assertTrue(self.t.registrations.filter(user=self.player).exists())

    def test_accepted_invitation_registers(self):
        self.invite(TournamentInvitation.ACCEPTED)
        self.assertEqual(self.join().status_code, 201)

    def test_declined_and_withdrawn_do_not_help(self):
        row = self.invite(TournamentInvitation.DECLINED)
        self.assertEqual(self.join().json()['code'], 'REGISTRATION_CLOSED')
        row.status = TournamentInvitation.WITHDRAWN
        row.save(update_fields=['status'])
        self.assertEqual(self.join().json()['code'], 'REGISTRATION_CLOSED')

    def test_someone_elses_invitation_does_not_help(self):
        self.invite(TournamentInvitation.ACCEPTED, user=person())
        self.assertEqual(self.join().json()['code'], 'REGISTRATION_CLOSED')

    def test_after_the_start_nobody_registers(self):
        self.invite(TournamentInvitation.ACCEPTED)
        self.t.start_date_and_time = timezone.now() - timedelta(minutes=1)
        self.t.save(update_fields=['start_date_and_time'])
        self.assertEqual(self.join().json()['code'], 'REGISTRATION_CLOSED')

    def test_a_closed_status_still_refuses_the_invited(self):
        self.invite(TournamentInvitation.ACCEPTED)
        self.t.status = 'registration_closed'
        self.t.save(update_fields=['status'])
        self.assertEqual(self.join().json()['code'], 'STATE_CONFLICT')

    def test_capacity_still_applies(self):
        self.invite(TournamentInvitation.ACCEPTED)
        self.t.player_size = 1
        self.t.max_number_of_teams = 1
        self.t.save(update_fields=['player_size', 'max_number_of_teams'])
        self.assertEqual(self.join(person()).json()['code'], 'REGISTRATION_CLOSED')
        # fill the one place through a second invited person, then the first is refused
        other = person()
        self.invite(TournamentInvitation.ACCEPTED, user=other)
        self.assertEqual(self.join(other).status_code, 201)
        res = self.join()
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['code'], 'TOURNAMENT_FULL')

    def test_duplicate_registration_still_refused(self):
        self.invite(TournamentInvitation.ACCEPTED)
        self.assertEqual(self.join().status_code, 201)
        self.assertGreaterEqual(self.join().status_code, 400)
        self.assertEqual(self.t.registrations.filter(user=self.player).count(), 1)

    def test_the_viewer_flag_is_open_for_the_invited_only(self):
        self.invite(TournamentInvitation.PENDING)
        self.assertEqual([a['action'] for a in next_actions.for_viewer(self.player, self.t)],
                         ['register'])
        self.assertEqual(next_actions.for_viewer(person(), self.t), [])
        self.assertEqual(next_actions.for_viewer(None, self.t), [])
        url = '/tournament/%s/next-actions/' % self.t.slug
        acts = client_for(self.player).get(url).json()['data']['actions']
        self.assertEqual([a['action'] for a in acts], ['register'])
