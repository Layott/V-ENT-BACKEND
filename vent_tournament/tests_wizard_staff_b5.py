"""Helpers and game settings set in the creation wizard (build list B5, inbox 608-4).

What would hurt: a mistyped helper discovered only after the tournament was
published; a tournament half created because one name was wrong; the console's
staff door and the wizard answering the same name differently.
"""
import json

from django.test import TestCase

from vent_auth.models import RoleInvite

from .models import Tournament, TournamentStaff
from . import tests_draft_round_trip as round_trip
from .tests_draft_round_trip import a_user


class WizardStaffTests(TestCase):
    # The round trip's fixture, borrowed rather than inherited so its own
    # tests run once, in their own module.
    create = round_trip.DraftRoundTripTests.create

    def setUp(self):
        round_trip.DraftRoundTripTests.setUp(self)
        self.helper, _ = a_user('wz_helper')

    def test_helpers_and_settings_arrive_with_the_tournament(self):
        res = self.create(
            staff=json.dumps([{'who': '@wz_helper', 'permissions': ['report', 'structure']},
                              {'who': 'ref@newcomer.test', 'permissions': ['report']}]),
            game_settings=json.dumps([{'label': 'Half length', 'value': '6 minutes', 'shown': True}]))
        self.assertIn(res.status_code, (200, 201), res.data)
        t = Tournament.objects.get(tournament_title='Draft Probe')
        row = TournamentStaff.objects.get(tournament=t, user=self.helper)
        self.assertEqual(sorted(row.permissions), ['report', 'structure'])
        invite = RoleInvite.objects.get(email='ref@newcomer.test')
        self.assertEqual(list(invite.scopes), ['report'])
        self.assertEqual(t.game_settings, [{'label': 'Half length', 'value': '6 minutes', 'shown': True}])

    def test_an_unknown_username_is_refused_before_anything_is_written(self):
        res = self.create(staff=json.dumps([{'who': 'nobody_by_that_name', 'permissions': ['report']}]))
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'USER_NOT_FOUND')
        self.assertEqual(res.data['field'], 'staff')
        self.assertEqual(res.data['data']['who'], 'nobody_by_that_name')
        self.assertFalse(Tournament.objects.filter(tournament_title='Draft Probe').exists())

    def test_a_draft_with_no_dates_is_a_refusal_not_a_crash(self):
        body = dict(self.payload, is_draft='0')
        body.pop('start_date_and_time')
        body.pop('end_date_and_time')
        res = self.client.post('/tournament/create-tournament/', body, **self.auth)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'DATES_REQUIRED')
        self.assertFalse(Tournament.objects.exists())

    def test_an_early_draft_saves_and_cannot_be_published_until_the_choices_are_made(self):
        body = dict(self.payload)
        for key in ('tournament_type', 'tournament_access'):
            body.pop(key, None)
        res = self.client.post('/tournament/create-tournament/', dict(body, is_draft='1'), **self.auth)
        self.assertIn(res.status_code, (200, 201), res.data)
        t = Tournament.objects.get(tournament_title='Draft Probe')
        self.assertEqual((t.tournament_type, t.tournament_access), ('', ''))
        res = self.client.put('/tournament/edit-tournament/%s/' % t.pk, {'is_draft': False},
                              content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'PUBLISH_CHOICES_REQUIRED')
        self.assertEqual(res.data['data']['fields'], ['tournament_type', 'tournament_access'])
        t.refresh_from_db()
        self.assertTrue(t.is_draft)
        res = self.client.put('/tournament/edit-tournament/%s/' % t.pk,
                              {'is_draft': False, 'tournament_type': 'online', 'tournament_access': 'individual'},
                              content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.data)
        # Published straight from create without them is refused too.
        res = self.client.post('/tournament/create-tournament/',
                               dict(body, tournament_title='Second', is_draft='0'), **self.auth)
        self.assertEqual(res.data['code'], 'PUBLISH_CHOICES_REQUIRED')

    def test_the_organiser_cannot_be_their_own_helper(self):
        res = self.create(staff=json.dumps([{'who': 'dr_org'}]))
        self.assertEqual(res.data['code'], 'ALREADY_ORGANISER')
        self.assertFalse(Tournament.objects.exists())

    def test_a_bad_settings_list_is_refused(self):
        res = self.create(game_settings=json.dumps([{'label': '', 'value': '6'}]))
        self.assertEqual(res.data['code'], 'SETTING_NEEDS_A_NAME')
        self.assertFalse(Tournament.objects.exists())

    def test_saving_a_draft_again_keeps_helpers_and_replaces_settings(self):
        self.create(staff=json.dumps([{'who': 'wz_helper'}]),
                    game_settings=json.dumps([{'label': 'Half length', 'value': '6'}]))
        t = Tournament.objects.get(tournament_title='Draft Probe')
        res = self.client.put('/tournament/edit-tournament/%s/' % t.pk,
                              {'tournament_title': 'Draft Probe', 'staff': [{'who': 'wz_helper'}],
                               'game_settings': [{'label': 'Half length', 'value': '8', 'shown': False}]},
                              content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.data)
        t.refresh_from_db()
        self.assertEqual(t.game_settings, [{'label': 'Half length', 'value': '8', 'shown': False}])
        self.assertEqual(TournamentStaff.objects.filter(tournament=t).count(), 1)
        # A save that does not mention them changes neither.
        self.client.put('/tournament/edit-tournament/%s/' % t.pk, {'tournament_title': 'Draft Probe'},
                        content_type='application/json', **self.auth)
        t.refresh_from_db()
        self.assertEqual(len(t.game_settings), 1)

    def test_the_console_door_answers_the_same_name_the_same_way(self):
        self.create()
        t = Tournament.objects.get(tournament_title='Draft Probe')
        res = self.client.post('/tournament/%s/staff/' % t.pk, {'username': 'nobody_by_that_name'},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['code'], 'USER_NOT_FOUND')
        res = self.client.post('/tournament/%s/staff/' % t.pk, {'username': 'dr_org'},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.data['code'], 'ALREADY_ORGANISER')
