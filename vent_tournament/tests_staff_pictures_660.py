"""Inbox 660: any staff of a tournament may take or upload a player's picture.

CEO, 10 December 2026: any staff added to the event or tournament can snap and
upload a picture. The picture is the tournament's studio picture of that
player, the one the overlay feed reads, newest first.
"""
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from vent_auth.models import Games
from django.test import TestCase

from .models import StudioAsset, Tournament, TournamentRegistration, TournamentStaff
from .tests_access import a_user
from .views_overlay_feed import player_pictures

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
       b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00'
       b'\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82')


class StaffPictureTests(TestCase):
    def setUp(self):
        self.organiser, self.org_auth = a_user('sp_org')
        self.helper, self.helper_auth = a_user('sp_helper')
        self.stranger, self.stranger_auth = a_user('sp_other')
        self.player, _ = a_user('sp_player')
        game = Games.objects.create(game_title='EA FC SP')
        now = timezone.now()
        self.t = Tournament.objects.create(
            tournament_title='Picture Probe', tournament_game=game,
            tournament_creator=self.organiser,
            start_date_and_time=now + timedelta(days=5),
            end_date_and_time=now + timedelta(days=7),
            bracket_type='single_elimination', is_draft=False,
            tournament_access='individual', tournament_visibility='public',
            entry_fee='Free', entry_fee_price=0,
            min_number_of_teams=2, max_number_of_teams=32)
        TournamentStaff.objects.create(tournament=self.t, user=self.helper, permissions=['report'])
        TournamentRegistration.objects.create(tournament=self.t, user=self.player, status='confirmed')
        self.url = '/tournament/%s/studio/player-picture/' % self.t.tournament_id

    def post(self, auth, data=b'', name='shot.jpg', player=None):
        body = {'file': SimpleUploadedFile(name, data or PNG, content_type='image/png'),
                'player': player or self.player.username}
        return self.client.post(self.url, data=body, **auth)

    def test_helper_with_only_report_uploads_a_player_picture(self):
        res = self.post(self.helper_auth, name='shot.png')
        self.assertEqual(res.status_code, 200, res.content)
        row = StudioAsset.objects.get(tournament=self.t)
        self.assertEqual(row.player_id, self.player.pk)
        self.assertEqual(row.kind, 'image')
        self.assertEqual(row.uploaded_by_id, self.helper.pk)

    def test_newest_picture_comes_first_in_the_feed(self):
        self.post(self.helper_auth, name='a.png')
        self.post(self.org_auth, name='b.png')
        newest = StudioAsset.objects.filter(tournament=self.t).order_by('-id').first()

        class R:
            def build_absolute_uri(self, u):
                return u
        shots = player_pictures(self.t, 'tournament', R())[self.player.username.lower()]
        self.assertEqual(len(shots), 2)
        self.assertIn(newest.file.url, shots[0])

    def test_a_stranger_is_refused(self):
        res = self.post(self.stranger_auth, name='x.png')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(StudioAsset.objects.count(), 0)

    def test_signed_out_is_refused(self):
        res = self.post({}, name='x.png')
        self.assertEqual(res.status_code, 401)

    def test_a_non_image_is_refused(self):
        res = self.post(self.helper_auth, data=b'<html>hi</html>', name='x.png')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(StudioAsset.objects.count(), 0)

    def test_a_video_name_is_refused_here(self):
        res = self.post(self.helper_auth, name='x.mp4')
        self.assertEqual(res.status_code, 400)

    def test_unknown_player_is_refused(self):
        res = self.post(self.helper_auth, name='x.png', player='nobody_here')
        self.assertEqual(res.status_code, 404)

    def test_a_player_only_in_another_tournament_is_refused(self):
        other, _ = a_user('sp_elsewhere')
        now = timezone.now()
        b = Tournament.objects.create(
            tournament_title='Other Cup', tournament_game=self.t.tournament_game,
            tournament_creator=self.organiser,
            start_date_and_time=now + timedelta(days=5), end_date_and_time=now + timedelta(days=7),
            bracket_type='single_elimination', is_draft=False, tournament_access='individual',
            tournament_visibility='public', entry_fee='Free', entry_fee_price=0,
            min_number_of_teams=2, max_number_of_teams=32)
        TournamentRegistration.objects.create(tournament=b, user=other, status='confirmed')
        res = self.post(self.helper_auth, name='x.png', player=other.username)
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json().get('code'), 'PLAYER_NOT_IN_TOURNAMENT')
        self.assertEqual(StudioAsset.objects.count(), 0)

    def test_a_gif_is_refused(self):
        res = self.post(self.helper_auth, name='x.gif')
        self.assertEqual(res.status_code, 400)

    def test_helper_still_cannot_use_the_general_library(self):
        res = self.client.get('/tournament/%s/studio/assets/' % self.t.tournament_id, **self.helper_auth)
        self.assertEqual(res.status_code, 403)
