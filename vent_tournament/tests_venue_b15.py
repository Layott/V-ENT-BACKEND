"""The venue fallback (build list B15, inbox 608-2): copy down, play at the
venue, send the results back.

The round trip is tested in one database standing in for two: the copy is
taken, the day is played, the results file is written, then the copy is loaded
back over the played rows (the live bracket as it was before play) and the
results are sent back. Live must end exactly where the venue ended.
"""
import json

from django.db import transaction
from django.test import TestCase, override_settings

from vent_auth.models import Users

from . import venue
from .models import BracketMatch, BroadcastElement, BroadcastSession, TournamentRegistration
from .tests import client_for, make_user
from .tests_stage_engine import add_stage, draw, field, play, play_out


def played_cup(n=8):
    t, organiser, regs = field(n, 'single_elimination')
    t.is_draft = False
    t.save(update_fields=['is_draft'])
    stage = add_stage(t, 0, 'single_elimination', label='Cup')
    draw(stage, organiser)
    return t, stage, organiser, regs


def final_of(t):
    return BracketMatch.objects.filter(tournament=t).order_by('-round_number').first()


@override_settings(VENT_VENUE=True)
class VenueTests(TestCase):
    def setUp(self):
        self.t, self.stage, self.organiser, self.regs = played_cup()
        session = BroadcastSession.objects.create(tournament=self.t, token='venue-test-token', name='Day 1')
        BroadcastElement.objects.create(session=session, kind='scorebar', payload={'title': 'Cup'})
        # Something private on a person, to be sure it does not travel.
        player = self.regs[0].user
        player.login_session_token = 'secret-sess-0001'
        player.save(update_fields=['login_session_token'])

    # ---------------------------------------------------------- the copy down
    def test_the_copy_carries_the_day_and_nothing_private(self):
        data = venue.snapshot(self.t)
        self.assertEqual(data['format'], venue.FORMAT)
        models = {o['model'] for o in data['objects']}
        for needed in ('vent_tournament.tournament', 'vent_tournament.tournamentregistration',
                       'vent_tournament.bracketmatch', 'vent_tournament.tournamentstage',
                       'vent_tournament.broadcastsession', 'vent_tournament.broadcastelement',
                       'vent_auth.users'):
            self.assertIn(needed, models)
        text = json.dumps(data)
        self.assertNotIn('secret-sess-0001', text)
        for user in (o for o in data['objects'] if o['model'] == 'vent_auth.users'):
            f = user['fields']
            self.assertTrue(f['email'].endswith('@venue.invalid'))
            self.assertEqual(f['password'], '!')
            self.assertIsNone(f['login_session_token'])
            self.assertFalse(f['is_staff'])
        real_emails = [u.email for u in Users.objects.all()]
        self.assertFalse(any(e and e in text for e in real_emails))

    def test_only_a_venue_pc_may_load_a_copy(self):
        data = venue.snapshot(self.t)
        with override_settings(VENT_VENUE=False):
            with self.assertRaises(venue.VenueError) as caught:
                venue.load(data, replace=True)
        self.assertEqual(caught.exception.code, 'NOT_A_VENUE_PC')
        with self.assertRaises(venue.VenueError) as caught:
            venue.load(data)
        self.assertEqual(caught.exception.code, 'ALREADY_HERE')

    def test_a_loaded_copy_is_the_same_bracket(self):
        data = venue.snapshot(self.t)
        before = list(BracketMatch.objects.filter(tournament=self.t).order_by('pk')
                      .values_list('pk', 'participant_1_id', 'participant_2_id', 'status'))
        play_out(self.stage)
        venue.load(data, replace=True)
        after = list(BracketMatch.objects.filter(tournament=self.t).order_by('pk')
                     .values_list('pk', 'participant_1_id', 'participant_2_id', 'status'))
        self.assertEqual(before, after)

    # --------------------------------------------------------- the send back
    def test_results_sent_back_leave_live_where_the_venue_ended(self):
        copy = venue.snapshot(self.t)
        # The venue plays the day.
        play_out(self.stage)
        venue_final = final_of(self.t)
        played = venue.results(self.t)
        self.assertEqual(len(played['results']), 7)
        venue_bracket = list(BracketMatch.objects.filter(tournament=self.t).order_by('pk').values_list(
            'pk', 'participant_1_id', 'participant_2_id', 'score_p1', 'score_p2', 'winner_id'))
        # Live as it was before play.
        venue.load(copy, replace=True)
        self.assertEqual(BracketMatch.objects.filter(tournament=self.t, status='completed').count(), 0)
        # Preview first: nothing moves.
        preview = venue.apply_results(self.t, played, actor=self.organiser, commit=False)
        self.assertEqual(preview['counts'], {'APPLIED': 7})
        self.assertEqual(BracketMatch.objects.filter(tournament=self.t, status='completed').count(), 0)
        # Then for real: the same bracket, the same champion.
        done = venue.apply_results(self.t, played, actor=self.organiser, commit=True)
        self.assertEqual(done['counts'], {'APPLIED': 7})
        live_bracket = list(BracketMatch.objects.filter(tournament=self.t).order_by('pk').values_list(
            'pk', 'participant_1_id', 'participant_2_id', 'score_p1', 'score_p2', 'winner_id'))
        self.assertEqual(live_bracket, venue_bracket)
        self.assertEqual(final_of(self.t).winner_id, venue_final.winner_id)
        # Sent twice: nothing changes.
        again = venue.apply_results(self.t, played, actor=self.organiser, commit=True)
        self.assertEqual(again['counts'], {'ALREADY_THERE': 7})

    def test_a_result_live_already_has_differently_is_refused_not_overwritten(self):
        copy = venue.snapshot(self.t)
        play_out(self.stage)
        played = venue.results(self.t)
        venue.load(copy, replace=True)
        # On live the first match was settled the other way.
        first = BracketMatch.objects.filter(tournament=self.t, round_number=1).order_by('match_number').first()
        venue_row = next(r for r in played['results'] if r['match'] == first.pk)
        p1_won_at_venue = venue_row['winner'] == first.participant_1_id
        play(first, 0, 3) if p1_won_at_venue else play(first, 3, 0)
        first.refresh_from_db()
        live_winner = first.winner_id
        done = venue.apply_results(self.t, played, actor=self.organiser, commit=True)
        codes = {r['match']: r['code'] for r in done['rows']}
        self.assertEqual(codes[first.pk], 'LIVE_DIFFERS')
        first.refresh_from_db()
        self.assertEqual(first.winner_id, live_winner)
        # The match it fed has different sides on live now, and says so.
        self.assertIn('SIDES_DIFFER', codes.values())

    def test_a_file_for_another_tournament_is_refused(self):
        other, _stage, _org, _regs = played_cup()
        played = venue.results(other)
        with self.assertRaises(venue.VenueError) as caught:
            venue.apply_results(self.t, played, actor=self.organiser)
        self.assertEqual(caught.exception.code, 'OTHER_TOURNAMENT')

    # ------------------------------------------------------------- the doors
    def test_the_doors_are_the_organisers(self):
        stranger = client_for(make_user(5101))
        ref = self.t.slug or self.t.pk
        self.assertEqual(stranger.get('/tournament/%s/venue/snapshot/' % ref).status_code, 403)
        self.assertEqual(stranger.post('/tournament/%s/venue/results/' % ref, {'results': {}},
                                       format='json').status_code, 403)
        organiser = client_for(self.organiser)
        res = organiser.get('/tournament/%s/venue/snapshot/' % ref)
        self.assertEqual(res.status_code, 200)
        self.assertIn('venue-copy.json', res['Content-Disposition'])
        self.assertEqual(json.loads(res.content)['format'], venue.FORMAT)

    def test_the_send_back_door_previews_by_default(self):
        copy = venue.snapshot(self.t)
        play_out(self.stage)
        played = venue.results(self.t)
        venue.load(copy, replace=True)
        # One database stands in for two here, so the load also made the
        # organiser anonymous; give them back their live session.
        from django.utils import timezone
        Users.objects.filter(pk=self.organiser.pk).update(
            login_session_token=self.organiser.login_session_token,
            login_session_created_at=timezone.now(), login_session_2fa_at=timezone.now())
        organiser = client_for(self.organiser)
        ref = self.t.slug or self.t.pk
        res = organiser.post('/tournament/%s/venue/results/' % ref, {'results': played}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertFalse(res.json()['data']['committed'])
        self.assertEqual(BracketMatch.objects.filter(tournament=self.t, status='completed').count(), 0)
        res = organiser.post('/tournament/%s/venue/results/' % ref, {'results': played, 'preview': False},
                             format='json')
        self.assertTrue(res.json()['data']['committed'])
        self.assertEqual(BracketMatch.objects.filter(tournament=self.t, status='completed').count(), 7)
        # As a file: read, or refused by its size and its bytes (R70).
        import json
        from django.core.files.uploadedfile import SimpleUploadedFile

        def sent(content):
            return organiser.post('/tournament/%s/venue/results/' % ref,
                                  {'file': SimpleUploadedFile('results.json', content)}, format='multipart')
        self.assertEqual(sent(json.dumps(played, default=str).encode()).status_code, 200)
        self.assertEqual(sent(b'\x89PNG\r\n\x1a\n' + b'0' * 40).json()['code'], 'NOT_A_RESULTS_FILE')
        self.assertEqual(sent(b' ' * (5 * 1024 * 1024 + 1)).json()['code'], 'FILE_TOO_LARGE')
        bad = organiser.post('/tournament/%s/venue/results/' % ref, {'results': {'nope': 1}}, format='json')
        self.assertEqual(bad.json()['code'], 'NOT_A_RESULTS_FILE')


@override_settings(VENT_VENUE=True)
class VenueDesignTests(TestCase):
    """The event's own uploaded design travels in the copy and arrives whole."""

    def test_an_uploaded_overlay_file_goes_and_comes_back(self):
        import tempfile
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from .models import TournamentOverlay
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            t, _stage, _organiser, _regs = played_cup(4)
            overlay = TournamentOverlay(tournament=t, name='challengers.html', token='venue-overlay-token')
            overlay.file.save('challengers.html', ContentFile(b'<html><body data-vent="score"></body></html>'),
                              save=True)
            name = overlay.file.name
            data = venue.snapshot(t)
            self.assertIn(name, data['files'])
            self.assertTrue(any(o['model'] == 'vent_tournament.tournamentoverlay' for o in data['objects']))
            default_storage.delete(name)
            self.assertFalse(default_storage.exists(name))
            venue.load(data, replace=True)
            with default_storage.open(name, 'rb') as handle:
                self.assertIn(b'data-vent="score"', handle.read())
