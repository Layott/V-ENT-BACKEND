"""The rehearsal copy command: a private copy of a live tournament."""
from io import StringIO

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from rest_framework.test import APIClient

from vent_auth.models import Users

from .models import (
    BracketMatch, StudioAsset, Tournament, TournamentOverlay, TournamentRegistration,
    TournamentStage,
)
from .tests import make_tournament, make_user


def run(*args):
    out = StringIO()
    call_command('rehearsal_copy', *args, stdout=out)
    return out.getvalue()


class RehearsalCopyTests(TestCase):
    def setUp(self):
        self.creator = make_user(8100001)
        self.src = make_tournament(self.creator)
        self.src.tournament_title = 'Challengers Cup'
        self.src.options = {'check_in': 15}
        self.src.save()
        self.src.refresh_from_db()
        for n in ('score.html', 'bracket.html'):
            TournamentOverlay.objects.create(
                tournament=self.src, name=n,
                file=ContentFile(b'<html>%s</html>' % n.encode(), name=n))
        StudioAsset.objects.create(tournament=self.src, kind='image', name='logo',
                                   file=ContentFile(b'x', name='a.png'))

    def make(self):
        run(self.src.slug)
        return Tournament.objects.get(tournament_title='REHEARSAL Challengers Cup')

    def test_source_is_untouched(self):
        before = {f.attname: getattr(self.src, f.attname) for f in Tournament._meta.concrete_fields}
        self.make()
        self.src.refresh_from_db()
        after = {f.attname: getattr(self.src, f.attname) for f in Tournament._meta.concrete_fields}
        self.assertEqual(before, after)
        self.assertEqual(self.src.registrations.count(), 0)
        self.assertEqual(self.src.stages.count(), 0)
        self.assertEqual(self.src.overlays.count(), 2)
        self.assertEqual(self.src.studio_assets.count(), 1)

    def test_copy_shape(self):
        c = self.make()
        self.assertEqual(c.tournament_visibility, 'private')
        self.assertFalse(c.is_draft)
        # The draw moves it to live, as it does for a real one.
        self.assertIn(c.status, ('registration_open', 'live'))
        self.assertEqual(c.start_date_and_time, self.src.start_date_and_time)
        self.assertEqual(c.options, self.src.options)
        regs = c.registrations.all()
        self.assertEqual(regs.count(), 32)
        self.assertTrue(all(r.status == 'confirmed' for r in regs))
        self.assertEqual(sorted(r.seed for r in regs), list(range(1, 33)))
        s1, s2 = c.stages.order_by('order')
        self.assertEqual((s1.format, s1.groups, s1.advances), ('round_robin', 8, 2))
        self.assertIsNotNone(s1.drawn_at)
        self.assertEqual(set(s1.matches.values_list('group_number', flat=True)), set(range(1, 9)))
        self.assertEqual(s1.matches.count(), 8 * 6)
        self.assertEqual(s2.format, 'single_elimination')
        self.assertTrue(s2.settings.get('third_place'))
        self.assertIsNone(s2.drawn_at)

    def test_overlays_copied_new_tokens_same_files(self):
        c = self.make()
        old = {o.name: o for o in self.src.overlays.all()}
        new = {o.name: o for o in c.overlays.all()}
        self.assertEqual(set(old), set(new))
        for name in old:
            self.assertNotEqual(old[name].token, new[name].token)
            self.assertEqual(old[name].file.name, new[name].file.name)
        self.assertEqual(c.studio_assets.count(), 1)
        self.assertEqual(c.studio_assets.first().file.name, self.src.studio_assets.first().file.name)

    def test_invisible_in_listing_and_search_but_feed_works(self):
        c = self.make()
        api = APIClient()
        for path in ('/tournament/get-all-tournaments/', '/tournament/search-tournament/?q=REHEARSAL'):
            body = api.get(path).content.decode()
            self.assertNotIn('REHEARSAL', body, path)
        feed = api.get('/tournament/%s/overlay-feed/' % c.slug)
        self.assertEqual(feed.status_code, 200)
        self.assertGreaterEqual(len(feed.json()['data']['teams']), 32)
        token = c.overlays.first().token
        self.assertEqual(api.get('/overlay/%s/' % token).status_code, 200)

    def test_dry_run_writes_nothing(self):
        run(self.src.slug, '--dry-run')
        self.assertEqual(Tournament.objects.count(), 1)

    def test_delete(self):
        c = self.make()
        users_before = Users.objects.count()
        files = [o.file.name for o in self.src.overlays.all()]
        run('--delete', c.slug)
        self.assertFalse(Tournament.objects.filter(pk=c.pk).exists())
        self.assertEqual(Users.objects.count(), users_before - 32)
        self.src.refresh_from_db()
        self.assertEqual(sorted(o.file.name for o in self.src.overlays.all()), sorted(files))
        self.assertEqual(self.src.overlays.count(), 2)
        self.assertEqual(TournamentStage.objects.count(), 0)
        self.assertEqual(BracketMatch.objects.count(), 0)

    def test_delete_refuses_source_and_real_tournaments(self):
        c = self.make()
        with self.assertRaises(CommandError):
            run('--delete', self.src.slug)
        with self.assertRaises(CommandError):
            run(self.src.slug, '--delete', self.src.slug)
        TournamentRegistration.objects.create(
            tournament=c, user=make_user(8100002), status='confirmed')
        with self.assertRaises(CommandError):
            run('--delete', c.slug)
        self.assertTrue(Tournament.objects.filter(pk=c.pk).exists())
