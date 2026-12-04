# -*- coding: utf-8 -*-
"""Putting players in by hand (inbox 633, 4 December 2026).

The CEO asked: "SO people can create tournaments and manually fill in the
players themselves right?" Two things stood in the way:

1. "Put somebody in" took only an existing account, so a player with no V-ENT
   account needed a one-row paste through the import.
2. The import asked the `place` permission ("place entrants"); invitations,
   the direct add and squads asked for the organiser alone, so a helper given
   exactly this job could do none of it, and the invitations list refused an
   admin who runs the tournament.
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth import placeholders
from vent_auth.models import Games, Users
from vent_tournament.models import (
    Tournament, TournamentInvitation, TournamentRegistration, TournamentStaff)


def a_user(name, email=None):
    user = Users.objects.create(
        username=name, email=email or ('%s@vent.test' % name), is_active=True,
        login_session_token=(name + 'x' * 16)[:16])
    return user, {'HTTP_AUTHORIZATION': 'Bearer ' + user.login_session_token}


class PutInTests(TestCase):

    def setUp(self):
        self.organiser, self.auth = a_user('pi_org')
        self.placer, self.placer_auth = a_user('pi_placer')
        self.reporter, self.reporter_auth = a_user('pi_reporter')
        self.stranger, self.stranger_auth = a_user('pi_stranger')
        self.known, _ = a_user('pi_known', email='known@vent.test')
        game = Games.objects.create(game_title='EA FC PUT IN')
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Put In Cup', tournament_game=game,
            tournament_creator=self.organiser,
            start_date_and_time=now + timedelta(days=1),
            end_date_and_time=now + timedelta(days=2),
            tournament_visibility='public', tournament_type='online',
            prize_type='no_prize', tournament_access='individual',
            entry_fee='Free', is_draft=False, bracket_type='round_robin')
        TournamentStaff.objects.create(tournament=self.tournament, user=self.placer,
                                       permissions=['place'])
        TournamentStaff.objects.create(tournament=self.tournament, user=self.reporter,
                                       permissions=['report'])
        ref = self.tournament.slug or self.tournament.tournament_id
        self.url = '/tournament/%s/entrants/' % ref
        self.invitations = '/tournament/%s/invitations/' % ref
        self.squads = '/tournament/%s/squads/' % ref

    def _in(self, user):
        return TournamentRegistration.objects.filter(
            tournament=self.tournament, user=user, status='confirmed').exists()

    # ------------------------------------------------ a player with no account

    def test_a_name_nobody_has_is_refused_by_name_and_makes_nothing(self):
        before = Users.objects.count()
        res = self.client.post(self.url, data={'username': 'KingSlayer'}, **self.auth)
        self.assertEqual(res.status_code, 404, res.content[:300])
        body = res.json()
        self.assertEqual(body['code'], 'NO_SUCH_PLAYER')
        self.assertEqual(body['data']['name'], 'KingSlayer')
        self.assertEqual(Users.objects.count(), before)

    def test_a_new_player_gets_an_account_and_goes_straight_in(self):
        res = self.client.post(self.url, data={'new_player': 'King Slayer'}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        self.assertTrue(data['added'])
        self.assertTrue(data['new_account'])
        self.assertEqual(data['who'], 'King_Slayer')
        user = Users.objects.get(username='King_Slayer')
        self.assertTrue(placeholders.is_placeholder(user))
        self.assertTrue(placeholders.is_no_mail(user.email))
        self.assertTrue(self._in(user))
        registration = TournamentRegistration.objects.get(tournament=self.tournament, user=user)
        self.assertFalse(registration.entry_fee_paid)

    def test_a_new_player_with_an_email_can_take_the_account_over_with_it(self):
        res = self.client.post(self.url, data={'new_player': 'Ada', 'email': 'Ada@Example.com',
                                               'full_name': 'Ada Obi'}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        user = Users.objects.get(username='Ada')
        self.assertEqual(user.email, 'ada@example.com')
        self.assertEqual(user.full_name, 'Ada Obi')

    def test_pressed_twice_the_same_name_is_already_in_not_a_second_account(self):
        self.client.post(self.url, data={'new_player': 'Twice'}, **self.auth)
        before = Users.objects.count()
        res = self.client.post(self.url, data={'new_player': 'Twice'}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        self.assertFalse(data['added'])
        self.assertFalse(data['new_account'])
        self.assertEqual(Users.objects.count(), before)

    def test_an_email_that_has_an_account_puts_that_account_in(self):
        before = Users.objects.count()
        res = self.client.post(self.url, data={'new_player': 'Somebody',
                                               'email': 'known@vent.test'}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertFalse(res.json()['data']['new_account'])
        self.assertEqual(Users.objects.count(), before)
        self.assertTrue(self._in(self.known))

    def test_a_name_somebody_else_has_gets_a_free_one(self):
        """A different person who happens to share a tag is not that account."""
        res = self.client.post(self.url, data={'new_player': 'pi_known'}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['who'], 'pi_known_2')
        self.assertFalse(self._in(self.known))

    def test_a_bad_email_is_refused_before_anything_is_made(self):
        before = Users.objects.count()
        res = self.client.post(self.url, data={'new_player': 'Bad', 'email': 'not-an-email'},
                               **self.auth)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'INVALID_EMAIL')
        self.assertEqual(Users.objects.count(), before)

    def test_naming_two_ways_at_once_is_refused(self):
        res = self.client.post(self.url, data={'username': 'pi_known', 'new_player': 'X'},
                               **self.auth)
        self.assertEqual(res.status_code, 400)

    # --------------------------------------------------- who may put people in

    def test_a_helper_holding_place_can_put_people_in(self):
        res = self.client.post(self.url, data={'new_player': 'By Helper'}, **self.placer_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        res = self.client.post(self.url, data={'username': 'pi_known'}, **self.placer_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_a_helper_holding_place_reaches_invitations_and_squads(self):
        res = self.client.get(self.invitations, **self.placer_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        res = self.client.post(self.invitations, data={'username': 'pi_known'},
                               content_type='application/json', **self.placer_auth)
        self.assertIn(res.status_code, (200, 201), res.content[:300])
        invitation = TournamentInvitation.objects.get(tournament=self.tournament)
        res = self.client.delete('%s%d/' % (self.invitations, invitation.id), **self.placer_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        res = self.client.get(self.squads, **self.placer_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_a_helper_without_place_and_a_stranger_are_refused_everywhere(self):
        for auth in (self.reporter_auth, self.stranger_auth):
            for method, url, data in (
                    ('post', self.url, {'new_player': 'Nope'}),
                    ('get', self.invitations, None),
                    ('post', self.invitations, {'username': 'pi_known'}),
                    ('get', self.squads, None)):
                res = getattr(self.client, method)(url, data=data, **auth)
                self.assertEqual(res.status_code, 403, '%s %s' % (method, url))
                self.assertEqual(res.json()['code'], 'PLACE_REQUIRED')
        self.assertFalse(Users.objects.filter(username='Nope').exists())

    def test_an_admin_running_it_reaches_the_invitations(self):
        """The invitations doors asked for the creator alone, so an admin who
        runs the tournament saw the tab and was refused its list."""
        from vent_tournament.tests_staff_permissions import two_factor
        admin, admin_auth = a_user('pi_admin')
        admin.is_staff = True
        admin.admin_role = 'tournament_admin'
        admin.save(update_fields=['is_staff', 'admin_role'])
        two_factor(admin)
        res = self.client.get(self.invitations, **admin_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        res = self.client.post(self.url, data={'new_player': 'By Admin'}, **admin_auth)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_signed_out_is_refused_everywhere(self):
        invitation = TournamentInvitation.objects.create(
            tournament=self.tournament, user=self.known, invited_by=self.organiser)
        for method, url in (('post', self.url), ('get', self.invitations),
                            ('get', self.squads),
                            ('delete', '%s%d/' % (self.invitations, invitation.id))):
            res = getattr(self.client, method)(url)
            self.assertEqual(res.status_code, 401, '%s %s' % (method, url))
