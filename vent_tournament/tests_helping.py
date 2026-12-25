"""My tournaments lists the tournaments a person helps run (inbox 684, 685).

A TournamentStaff row used to give its holder a console and no way to find it.
The helping list is the viewer's own staff rows and nothing else.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, Users, UserWallet

from .models import Tournament, TournamentStaff

URL = '/tournament/get-helping-tournaments/'
OWN = '/tournament/get-organizer-tournaments/'


def a_user(name):
    user = Users.objects.create(
        username=name, email='%s@vent.test' % name,
        login_session_token=('h-%s' % name)[:16], is_active=True)
    user.login_session_created_at = timezone.now()
    user.login_session_2fa_at = timezone.now()
    user.save()
    UserWallet.objects.create(
        user_wallet_id=('hw%s' % name)[:10], user=user, wallet_balance=0)
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class HelpingTournamentsTests(TestCase):
    def setUp(self):
        self.organiser, self.org_auth = a_user('hp_org')
        self.helper, self.helper_auth = a_user('hp_helper')
        self.stranger, self.stranger_auth = a_user('hp_other')
        game = Games.objects.create(game_title='EA FC HP')
        now = timezone.now()

        def make(title, draft=False):
            return Tournament.objects.create(
                tournament_title=title, tournament_game=game,
                tournament_creator=self.organiser,
                start_date_and_time=now + timedelta(days=5),
                end_date_and_time=now + timedelta(days=7),
                bracket_type='single_elimination', is_draft=draft,
                tournament_access='individual', tournament_visibility='public',
                entry_fee='Free', entry_fee_price=0,
                min_number_of_teams=2, max_number_of_teams=32)

        self.helped = make('Helped Cup')
        self.other = make('Not Helped Cup')
        self.draft = make('Draft Cup', draft=True)
        TournamentStaff.objects.create(
            tournament=self.helped, user=self.helper, permissions=['report', 'place'])
        TournamentStaff.objects.create(
            tournament=self.draft, user=self.helper, permissions=['report'])

    def test_helper_sees_the_helped_tournament_with_role_and_permissions(self):
        res = self.client.get(URL, **self.helper_auth)
        self.assertEqual(res.status_code, 200)
        rows = res.json()['data']
        self.assertEqual({r['id'] for r in rows}, {self.helped.tournament_id, self.draft.tournament_id})
        rows = [r for r in rows if r['id'] == self.helped.tournament_id]
        self.assertEqual(rows[0]['role'], 'staff')
        self.assertEqual(rows[0]['permissions'], ['report', 'place'])
        self.assertTrue(rows[0]['slug'])

    def test_a_draft_opens_for_its_helpers_and_for_nobody_else(self):
        """The notice says "open the console" the day they are added, draft or not."""
        TournamentStaff.objects.filter(tournament=self.draft).update(permissions=['report'])
        Tournament.objects.filter(pk=self.draft.pk).update(wizard_answers={'hide_location': True})
        url = '/tournament/view-tournament/%s/' % self.draft.slug
        seen = self.client.get(url, **self.helper_auth)
        self.assertEqual(seen.status_code, 200, seen.content[:200])
        self.assertNotIn('wizard_answers', seen.json()['data'])
        self.assertIn('wizard_answers', self.client.get(url, **self.org_auth).json()['data'])
        self.assertEqual(self.client.get(url, **self.stranger_auth).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_stranger_sees_nothing(self):
        res = self.client.get(URL, **self.stranger_auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data'], [])

    def test_anonymous_is_refused(self):
        self.assertEqual(self.client.get(URL).status_code, 401)

    def test_organiser_does_not_see_their_own_here_and_own_list_is_unchanged(self):
        self.assertEqual(self.client.get(URL, **self.org_auth).json()['data'], [])
        own = self.client.get(OWN, **self.org_auth).json()['data']
        self.assertEqual(len(own), 3)
        self.assertTrue(all(r['role'] == 'owner' for r in own))
        # A helper's own-tournaments list does not gain the helped one.
        self.assertEqual(self.client.get(OWN, **self.helper_auth).json()['data'], [])
