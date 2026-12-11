"""The short permanent overlay address (inbox 679).

CEO: "I hope those urls for each of the overlays don't change and it's
permanent, I would prefer the urls to be short and simply just have the name of
the overlay."
"""
import importlib
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import Games, Users
from vent_event.models import Event
from vent_tournament import overlay_names
from vent_tournament.models import Tournament, TournamentOverlay

PAGE = b'<!doctype html><html><head><title>x</title></head><body><b>hi</b></body></html>'


def make_overlay(owner_kw, name):
    return TournamentOverlay.objects.create(
        name=name, file=SimpleUploadedFile(name, PAGE, content_type='text/html'),
        **owner_kw)


class ShortOverlayUrlTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.game = Games.objects.get_or_create(game_title='Short Probe')[0]
        self.user = Users.objects.create(
            username='short_org', email='short_org@vent.test', full_name='Short Org',
            login_session_token='tk-short-org-01')
        self.user.login_session_created_at = timezone.now()
        self.user.save()
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Short Url Cup', tournament_creator=self.user,
            tournament_game=self.game, tournament_type='online',
            tournament_access='team', tournament_visibility='public',
            entry_fee='Free', entry_fee_price=0, prize_type='no_prize',
            start_date_and_time=now + timedelta(days=2),
            end_date_and_time=now + timedelta(days=3), is_draft=False)
        self.event = Event.objects.create(
            name='Short Url Con', creator=self.user, event_type='physical',
            desc='A convention.', entry_fee=0,
            start_date=now + timedelta(days=10), end_date=now + timedelta(days=11),
            reg_start_date=now, reg_end_date=now + timedelta(days=9))
        self.t = {'tournament': self.tournament}
        self.e = {'event': self.event}

    def test_short_url_serves_same_body_as_token_url(self):
        o = make_overlay(self.t, 'Score bar.html')
        self.assertEqual(o.short_name, 'score-bar')
        short = self.client.get('/overlay/%s/score-bar/' % self.tournament.slug)
        token = self.client.get('/overlay/%s/' % o.token)
        three = self.client.get('/overlay/%s/score-bar/%s/' % (self.tournament.slug, o.token))
        self.assertEqual(short.status_code, 200)
        self.assertEqual(token.status_code, 200)
        self.assertEqual(three.status_code, 200)
        self.assertEqual(short.content, token.content)
        self.assertEqual(short['Cache-Control'], token['Cache-Control'])
        self.assertEqual(short['Content-Security-Policy'], token['Content-Security-Policy'])

    def test_state_route_is_untouched(self):
        o = make_overlay(self.t, 'bar.html')
        res = self.client.get('/overlay/%s/state/' % o.token)
        self.assertEqual(res.status_code, 200, res.content)

    def test_old_tournament_slug_still_works_after_rename(self):
        o = make_overlay(self.t, 'bar.html')
        old = self.tournament.slug
        self.tournament.tournament_title = 'A Completely New Name'
        self.tournament.save()
        self.assertNotEqual(self.tournament.slug, old)
        o.refresh_from_db()
        self.assertEqual(o.short_name, 'bar')
        self.assertEqual(self.client.get('/overlay/%s/bar/' % old).status_code, 200)
        self.assertEqual(
            self.client.get('/overlay/%s/bar/' % self.tournament.slug).status_code, 200)

    def test_rotated_token_keeps_short_url(self):
        o = make_overlay(self.t, 'bar.html')
        before = self.client.get('/overlay/%s/bar/' % self.tournament.slug).content
        o_token = o.token.encode()
        o.token = 'rotated-token-0123456789'
        o.save(update_fields=['token'])
        res = self.client.get('/overlay/%s/bar/' % self.tournament.slug)
        self.assertEqual(res.status_code, 200)
        # The state attribute carries the token internally, so only that differs.
        self.assertEqual(res.content.replace(b'rotated-token-0123456789', b'T'),
                         before.replace(o_token, b'T'))

    def test_rename_of_overlay_does_not_move_short_name(self):
        o = make_overlay(self.t, 'bar.html')
        o.name = 'Something else.html'
        o.save()
        o.refresh_from_db()
        self.assertEqual(o.short_name, 'bar')

    def test_duplicates_get_a_counter_by_creation_order(self):
        a = make_overlay(self.t, 'Score bar.html')
        b = make_overlay(self.t, 'score bar.html')
        c = make_overlay(self.t, 'SCORE-BAR.html')
        self.assertEqual([a.short_name, b.short_name, c.short_name],
                         ['score-bar', 'score-bar-2', 'score-bar-3'])
        # another owner starts again
        d = make_overlay(self.e, 'score bar.html')
        self.assertEqual(d.short_name, 'score-bar')

    def test_a_file_called_state_does_not_take_state(self):
        o = make_overlay(self.t, 'state.html')
        self.assertEqual(o.short_name, 'state-overlay')
        res = self.client.get('/overlay/%s/state-overlay/' % self.tournament.slug)
        self.assertEqual(res.status_code, 200)

    def test_event_overlay_works_the_same(self):
        o = make_overlay(self.e, 'Sponsors.html')
        self.assertEqual(o.short_name, 'sponsors')
        short = self.client.get('/overlay/%s/sponsors/' % self.event.slug)
        token = self.client.get('/overlay/%s/' % o.token)
        self.assertEqual(short.status_code, 200)
        self.assertEqual(short.content, token.content)

    def test_old_event_slug_still_works_after_rename(self):
        make_overlay(self.e, 'Sponsors.html')
        old = self.event.slug
        self.event.name = 'Totally Different Con'
        self.event.save()
        self.assertNotEqual(self.event.slug, old)
        self.assertEqual(self.client.get('/overlay/%s/sponsors/' % old).status_code, 200)

    def test_unknown_name_is_the_friendly_404(self):
        make_overlay(self.t, 'bar.html')
        for url in ('/overlay/%s/nope/' % self.tournament.slug,
                    '/overlay/no-such-owner/bar/'):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 404)
            self.assertIn(b'not valid any more', res.content)

    def test_name_of_another_owner_is_not_served(self):
        make_overlay(self.e, 'only-event.html')
        res = self.client.get('/overlay/%s/only-event/' % self.tournament.slug)
        self.assertEqual(res.status_code, 404)

    def test_fallback_by_file_label_when_short_name_empty(self):
        o = make_overlay(self.t, 'Legacy bar.html')
        TournamentOverlay.objects.filter(pk=o.pk).update(short_name='')
        res = self.client.get('/overlay/%s/legacy-bar/' % self.tournament.slug)
        self.assertEqual(res.status_code, 200)

    def test_list_api_url_is_the_short_form(self):
        o = make_overlay(self.t, 'Score bar.html')
        self.client.credentials(HTTP_AUTHORIZATION='Bearer %s' % self.user.login_session_token)
        res = self.client.get('/tournament/%s/overlays/' % self.tournament.slug)
        self.assertEqual(res.status_code, 200, res.content)
        rows = res.data['data']['overlays']
        self.assertEqual(rows[0]['url'].split('://', 1)[1].split('/', 1)[1],
                         'overlay/%s/score-bar/' % self.tournament.slug)
        self.assertNotIn(o.token, rows[0]['url'])

    def test_rotate_through_the_api_leaves_the_url_alone(self):
        o = make_overlay(self.t, 'Score bar.html')
        self.client.credentials(HTTP_AUTHORIZATION='Bearer %s' % self.user.login_session_token)
        res = self.client.post(
            '/tournament/%s/overlays/%d/rotate/' % (self.tournament.slug, o.id))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.data['data']['overlay']['url'].endswith(
            '/overlay/%s/score-bar/' % self.tournament.slug))
        old = o.token
        o.refresh_from_db()
        self.assertNotEqual(o.token, old)
        self.assertEqual(self.client.get('/overlay/%s/' % old).status_code, 404)
        self.assertEqual(
            self.client.get('/overlay/%s/score-bar/' % self.tournament.slug).status_code, 200)


class BackfillTests(TestCase):
    def test_backfill_gives_unique_names_per_owner(self):
        mig = importlib.import_module('vent_tournament.migrations.0092_overlay_short_name')
        # The migration's copy must agree with the model's helper.
        for name in ('Score bar.html', 'state.html', '', '!!!.html', 'a' * 90 + '.html'):
            self.assertEqual(mig.label_for(name), overlay_names.label_for(name))
            self.assertEqual(mig.pick(name, {'x'}), overlay_names.pick(name, {'x'}))

        user = Users.objects.create(username='bf', email='bf@vent.test')
        game = Games.objects.get_or_create(game_title='Backfill Probe')[0]
        now = timezone.now()
        t = Tournament.objects.create(
            tournament_title='Backfill Cup', tournament_creator=user,
            tournament_game=game, tournament_type='online', tournament_access='team',
            tournament_visibility='public', entry_fee='Free', entry_fee_price=0,
            prize_type='no_prize', start_date_and_time=now + timedelta(days=2),
            end_date_and_time=now + timedelta(days=3), is_draft=False)
        made = [make_overlay({'tournament': t}, n)
                for n in ('Bar.html', 'bar.html', 'state.html', 'bar.html')]
        TournamentOverlay.objects.update(short_name='')

        from django.apps import apps
        mig.backfill(apps, None)
        got = [TournamentOverlay.objects.get(pk=o.pk).short_name for o in made]
        self.assertEqual(got, ['bar', 'bar-2', 'state-overlay', 'bar-3'])
        self.assertEqual(len(set(got)), len(got))
