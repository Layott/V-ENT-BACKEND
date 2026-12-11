"""Everything the create wizard sets can be set again after (inbox 665).

CEO: "everything that i had to do while creating the tournament should still
be editable, every single thing". Each test here is one wizard field: create
it, edit it, read it back, and a stranger is refused.
"""
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test.client import MULTIPART_CONTENT, encode_multipart
from django.utils import timezone

from vent_auth.models import GameSeries, Games, Users
from vent_tournament.models import (
    LeagueRules, Sponsors, Tournament, TournamentPrizeDistribution)
from vent_tournament.tests_edit_everything import a_png


class EditWizardFieldsTests(TestCase):
    def setUp(self):
        self.owner = Users.objects.create(
            username='wizOwner', email='wo@vent.test',
            login_session_token='wiz-owner-tk'[:16], is_active=True)
        self.owner.login_session_created_at = timezone.now()
        self.owner.save()
        self.auth = {'HTTP_AUTHORIZATION': 'Bearer %s' % self.owner.login_session_token}
        self.stranger = Users.objects.create(
            username='wizStranger', email='ws@vent.test',
            login_session_token='wiz-strngr-tk'[:16], is_active=True)
        self.stranger.login_session_created_at = timezone.now()
        self.stranger.save()
        self.stranger_auth = {
            'HTTP_AUTHORIZATION': 'Bearer %s' % self.stranger.login_session_token}
        self.game, _ = Games.objects.get_or_create(game_title='Free Fire')
        self.t = Tournament.objects.create(
            tournament_title='Wizard Cup', tournament_game=self.game,
            tournament_creator=self.owner,
            tournament_location='Lagos Arena',
            start_date_and_time=timezone.now() + timezone.timedelta(days=7),
            end_date_and_time=timezone.now() + timezone.timedelta(days=8),
            is_draft=False)

    def url(self):
        return '/tournament/edit-tournament/%d/' % self.t.tournament_id

    def edit(self, auth=None, **body):
        return self.client.put(self.url(), data=body, content_type='application/json',
                               **(self.auth if auth is None else auth))

    def edit_multipart(self, fields, auth=None):
        return self.client.put(
            self.url(), data=encode_multipart('BoUnDaRyStRiNg', fields),
            content_type=MULTIPART_CONTENT, **(self.auth if auth is None else auth))

    # --- banner, logo, rules document: replace and remove

    def test_banner_and_logo_can_be_removed(self):
        self.edit_multipart({'tournament_logo': a_png(), 'tournament_banner': a_png()})
        self.t.refresh_from_db()
        self.assertTrue(self.t.tournament_banner and self.t.tournament_logo)
        res = self.edit(clear_tournament_banner=True, clear_tournament_logo='true')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertFalse(self.t.tournament_banner)
        self.assertFalse(self.t.tournament_logo)

    def test_rules_document_can_be_replaced_and_removed(self):
        pdf = SimpleUploadedFile('rules.pdf', b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF',
                                 content_type='application/pdf')
        res = self.edit_multipart({'rules_document': pdf})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertTrue(self.t.rules_document)
        res = self.edit(clear_rules_document=True)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertFalse(self.t.rules_document)

    def test_a_stranger_cannot_remove_the_banner(self):
        self.edit_multipart({'tournament_banner': a_png()})
        res = self.edit(auth=self.stranger_auth, clear_tournament_banner=True)
        self.assertEqual(res.status_code, 403)
        self.t.refresh_from_db()
        self.assertTrue(self.t.tournament_banner)

    # --- prize distribution, winner prize, currency

    def test_prize_distribution_round_trip(self):
        rows = [{'position': 1, 'amount': '5000', 'currency': 'VC', 'extras': 'Trophy'},
                {'position': 2, 'amount': '2000', 'currency': 'VC', 'extras': ''}]
        res = self.edit(prize_data=rows, prize_currency='VC')
        self.assertEqual(res.status_code, 200, res.content[:300])
        got = {p.position: p for p in self.t.prize_distributions.all()}
        self.assertEqual(set(got), {1, 2})
        self.assertEqual(got[1].extras, 'Trophy')
        # replaced, not added to
        self.edit(prize_data=[{'position': 1, 'amount': '9000', 'currency': 'VC'}])
        self.assertEqual(self.t.prize_distributions.count(), 1)
        self.assertEqual(int(self.t.prize_distributions.get().prize), 9000)

    def test_prize_distribution_refused_for_stranger(self):
        res = self.edit(auth=self.stranger_auth,
                        prize_data=[{'position': 1, 'amount': '1', 'currency': 'VC'}])
        self.assertEqual(res.status_code, 403)
        self.assertEqual(TournamentPrizeDistribution.objects.filter(tournament=self.t).count(), 0)

    def test_winner_prize_and_currency(self):
        res = self.edit(winner_prize='7000', prize_currency='VC')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(int(self.t.prize_distributions.get(position=1).prize), 7000)

    # --- sponsors

    def test_sponsors_add_remove_and_keep_logo(self):
        res = self.edit_multipart({
            'sponsor_names': json.dumps(['Alpha', 'Beta']),
            'sponsor_types': json.dumps(['', '']),
            'sponsor_usernames': json.dumps(['', '']),
            'sponsor_logos': [a_png(), a_png()],
        })
        self.assertEqual(res.status_code, 200, res.content[:300])
        alpha = self.t.sponsors.get(name='Alpha')
        self.assertTrue(alpha.logo)
        # Keep Alpha (renamed, no new logo), drop Beta, add Gamma without a logo.
        res = self.edit_multipart({
            'sponsor_names': json.dumps(['Alpha Two', 'Gamma']),
            'sponsor_types': json.dumps(['', '']),
            'sponsor_usernames': json.dumps(['', '']),
            'sponsor_ids': json.dumps([str(alpha.sponsor_id), '']),
        })
        self.assertEqual(res.status_code, 200, res.content[:300])
        names = sorted(self.t.sponsors.values_list('name', flat=True))
        self.assertEqual(names, ['Alpha Two', 'Gamma'])
        kept = self.t.sponsors.get(name='Alpha Two')
        self.assertEqual(kept.sponsor_id, alpha.sponsor_id)
        self.assertTrue(kept.logo)

    def test_another_tournaments_sponsor_id_cannot_be_borrowed(self):
        other = Sponsors.objects.create(name='Elsewhere', logo=a_png())
        res = self.edit(sponsor_names=['Mine'], sponsor_ids=[str(other.sponsor_id)])
        self.assertEqual(res.status_code, 200, res.content[:300])
        mine = self.t.sponsors.get()
        self.assertNotEqual(mine.sponsor_id, other.sponsor_id)
        self.assertFalse(mine.logo)
        other.refresh_from_db()
        self.assertEqual(other.name, 'Elsewhere')

    # --- hide location, series, league

    def test_hide_location_round_trip(self):
        res = self.edit(hide_location=True)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertFalse(self.t.tournament_location)
        res = self.edit(hide_location=False, tournament_location='Abuja Hall')
        self.t.refresh_from_db()
        self.assertEqual(self.t.tournament_location, 'Abuja Hall')

    def test_series_can_be_set_and_cleared(self):
        series = GameSeries.objects.create(game=self.game, name='Season 2')
        self.edit(series_id=series.series_id)
        self.t.refresh_from_db()
        self.assertEqual(self.t.tournament_series_id, series.series_id)
        self.edit(series_id='')
        self.t.refresh_from_db()
        self.assertIsNone(self.t.tournament_series)

    def test_league_points_and_tiebreakers(self):
        self.edit(bracket_type='league')
        res = self.edit(points_win=4, points_draw=2, points_loss=1,
                        tiebreakers=['goal_difference', 'head_to_head'])
        self.assertEqual(res.status_code, 200, res.content[:300])
        row = LeagueRules.objects.get(tournament=self.t)
        self.assertEqual((row.points_win, row.points_draw, row.points_loss), (4, 2, 1))
        self.assertEqual(row.tiebreakers, ['goal_difference', 'head_to_head'])

    # --- review fixes

    def test_a_new_logo_lands_on_its_own_sponsor_not_the_one_before(self):
        """Sponsors [A kept, B new with a logo]: only B's logo is uploaded, so
        position cannot say whose it is. sponsor_logo_index does."""
        self.edit_multipart({
            'sponsor_names': json.dumps(['Alpha']),
            'sponsor_types': json.dumps(['']),
            'sponsor_usernames': json.dumps(['']),
            'sponsor_logos': [a_png()],
        })
        alpha = self.t.sponsors.get(name='Alpha')
        old_logo = alpha.logo.name
        res = self.edit_multipart({
            'sponsor_names': json.dumps(['Alpha', 'Bravo']),
            'sponsor_types': json.dumps(['', '']),
            'sponsor_usernames': json.dumps(['', '']),
            'sponsor_ids': json.dumps([str(alpha.sponsor_id), '']),
            'sponsor_logo_index': json.dumps([1]),
            'sponsor_logos': [a_png()],
        })
        self.assertEqual(res.status_code, 200, res.content[:300])
        kept = self.t.sponsors.get(name='Alpha')
        bravo = self.t.sponsors.get(name='Bravo')
        self.assertEqual(kept.sponsor_id, alpha.sponsor_id)
        self.assertEqual(kept.logo.name, old_logo)
        self.assertTrue(bravo.logo)
        self.assertNotEqual(bravo.logo.name, old_logo)

    def test_winner_takes_all_leaves_exactly_one_row(self):
        self.edit(prize_data=[{'position': 1, 'amount': '5000', 'currency': 'VC'},
                              {'position': 2, 'amount': '2000', 'currency': 'VC'},
                              {'position': 3, 'amount': '1000', 'currency': 'VC'}])
        self.assertEqual(self.t.prize_distributions.count(), 3)
        res = self.edit(prize_type='winner_takes_all', winner_prize='8000', prize_currency='VC')
        self.assertEqual(res.status_code, 200, res.content[:300])
        rows = list(self.t.prize_distributions.all())
        self.assertEqual([r.position for r in rows], [1])
        self.assertEqual(int(rows[0].prize), 8000)

    def test_switching_to_winner_takes_all_alone_trims_the_split(self):
        self.edit(prize_data=[{'position': 1, 'amount': '5000', 'currency': 'VC'},
                              {'position': 2, 'amount': '2000', 'currency': 'VC'}])
        self.edit(prize_type='winner_takes_all')
        self.assertEqual(self.t.prize_distributions.count(), 1)
