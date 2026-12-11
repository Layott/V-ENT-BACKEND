"""The welcome an entrant gets when their place is confirmed (inbox 663).

CEO: "there is no welcome message for when people join? there should be a
welcome message."
"""
from datetime import timedelta

from django.core import mail
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, Notification, Users

from .models import Tournament, TournamentRegistration


def signed_in(username):
    user = Users.objects.create(
        username=username, email='%s@vent.test' % username,
        login_session_token=('w-%s' % username)[:16], is_active=True)
    user.login_session_created_at = timezone.now()
    user.login_session_2fa_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class JoinWelcomeTests(TestCase):
    def setUp(self):
        self.owner, self.owner_auth = signed_in('welcome_owner')
        self.player, self.player_auth = signed_in('welcome_player')
        self.stranger, self.stranger_auth = signed_in('welcome_stranger')
        game = Games.objects.get_or_create(game_title='Welcome Probe')[0]
        now = timezone.now()
        self.t = Tournament.objects.create(
            tournament_title='Welcome Cup', tournament_creator=self.owner,
            tournament_game=game, tournament_type='online',
            tournament_access='individual', tournament_visibility='public',
            entry_fee='Free', entry_fee_price=0, prize_type='no_prize',
            bracket_type='single_elimination', team_size=1,
            min_number_of_teams=2, max_number_of_teams=16,
            start_date_and_time=now + timedelta(days=2),
            end_date_and_time=now + timedelta(days=3), is_draft=False,
            status='registration_open',
        )

    def join(self, auth=None):
        return self.client.post(
            '/tournament/join-tournament/',
            data={'tournament_id': self.t.slug or self.t.tournament_id},
            content_type='application/json',
            **(auth if auth is not None else self.player_auth))

    def welcomes(self, user):
        return Notification.objects.filter(
            user=user, title='Welcome to Welcome Cup')

    def welcome_mail(self):
        return [m for m in mail.outbox if m.subject == 'Welcome to Welcome Cup']

    def test_joining_sends_the_organisers_message_once(self):
        self.t.welcome_message = 'Lobby opens at 9. Bring your game ID.'
        self.t.save()
        res = self.join()
        self.assertEqual(res.status_code, 201, res.content)
        rows = self.welcomes(self.player)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().body, 'Lobby opens at 9. Bring your game ID.')
        self.assertEqual(rows.first().link, '/tournaments/%s' % self.t.slug)
        sent = self.welcome_mail()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].to, ['welcome_player@vent.test'])
        self.assertIn('Lobby opens at 9. Bring your game ID.', sent[0].body)

    def test_blank_message_uses_the_default_sentence(self):
        self.join()
        body = self.welcomes(self.player).first().body
        self.assertTrue(body.startswith('You are in. Welcome Cup starts '), body)
        self.assertIn('WAT', body)
        self.assertIn('matches and check-in', body)
        self.assertNotIn('\u2014', body)

    def test_a_second_confirmation_sends_nothing_more(self):
        self.join()
        registration = TournamentRegistration.objects.get(user=self.player)
        self.assertIsNotNone(registration.welcomed_at)
        from .welcome import welcome_registration
        self.assertFalse(welcome_registration(registration))
        registration.status = 'confirmed'
        registration.save()
        self.assertEqual(self.welcomes(self.player).count(), 1)
        self.assertEqual(len(self.welcome_mail()), 1)

    def test_pending_sends_nothing_until_approved(self):
        self.t.approve_registrations = True
        self.t.save()
        self.join()
        registration = TournamentRegistration.objects.get(user=self.player)
        self.assertEqual(registration.status, 'pending')
        self.assertEqual(self.welcomes(self.player).count(), 0)
        self.assertEqual(len(self.welcome_mail()), 0)

        url = '/tournament/%s/registrations/' % self.t.tournament_id
        body = {'decision': 'accept', 'registration_ids': [registration.pk]}
        res = self.client.post(url, data=body, content_type='application/json',
                               **self.owner_auth)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.welcomes(self.player).count(), 1)
        self.assertEqual(len(self.welcome_mail()), 1)

        # Accepting the same entrant again sends nothing more.
        self.client.post(url, data=body, content_type='application/json',
                         **self.owner_auth)
        self.assertEqual(self.welcomes(self.player).count(), 1)
        self.assertEqual(len(self.welcome_mail()), 1)

    def test_a_failing_email_never_breaks_the_join(self):
        from unittest import mock
        with mock.patch('vent_auth.emails._send', side_effect=RuntimeError('smtp down')):
            res = self.join()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(TournamentRegistration.objects.filter(user=self.player).exists())

    def test_a_failed_send_is_tried_again_at_the_next_confirmation(self):
        from unittest import mock
        with mock.patch('vent_auth.emails._send', side_effect=RuntimeError('smtp down')):
            self.join()
        reg = TournamentRegistration.objects.get(user=self.player)
        self.assertIsNone(reg.welcomed_at)
        from .welcome import welcome_registration
        self.assertTrue(welcome_registration(reg))
        self.assertEqual(len(self.welcome_mail()), 1)

    def test_an_organiser_direct_add_welcomes_the_player_once(self):
        url = '/tournament/%s/entrants/' % self.t.tournament_id
        for _ in range(2):
            res = self.client.post(url, data={'username': self.player.username},
                                   content_type='application/json', **self.owner_auth)
            self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.welcomes(self.player).count(), 1)
        self.assertEqual(len(self.welcome_mail()), 1)

    # ---------------------------------------------------------- the edit

    def edit(self, body, auth):
        return self.client.put(
            '/tournament/edit-tournament/%s/' % self.t.tournament_id,
            data=body, content_type='application/json', **auth)

    def test_the_organiser_can_save_the_message(self):
        res = self.edit({'welcome_message': 'Good luck everyone.'}, self.owner_auth)
        self.assertEqual(res.status_code, 200, res.content)
        self.t.refresh_from_db()
        self.assertEqual(self.t.welcome_message, 'Good luck everyone.')

    def test_a_stranger_cannot_save_it(self):
        res = self.edit({'welcome_message': 'Hijacked'}, self.stranger_auth)
        self.assertIn(res.status_code, (401, 403), res.content)
        self.t.refresh_from_db()
        self.assertEqual(self.t.welcome_message, '')

    def test_an_over_long_message_is_refused_with_a_code(self):
        res = self.edit({'welcome_message': 'x' * 1001}, self.owner_auth)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'WELCOME_MESSAGE_TOO_LONG')

    # ------------------------------------------------------- the page

    def page(self, auth):
        return self.client.get(
            '/tournament/view-tournament/%s/' % self.t.tournament_id, **auth)

    def test_confirmed_entrant_sees_the_message_and_a_stranger_does_not(self):
        self.t.welcome_message = 'See you at 9.'
        self.t.save()
        self.join()
        mine = self.page(self.player_auth).json()['data']
        self.assertEqual(mine['my_welcome'], 'See you at 9.')
        theirs = self.page(self.stranger_auth).json()['data']
        self.assertIsNone(theirs['my_welcome'])
        self.assertEqual(mine['welcome_message'], 'See you at 9.')
