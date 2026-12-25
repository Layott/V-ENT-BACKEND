"""What the compact Production page asks the server (production audit P6, D2 and D4).

The page lists nothing itself: which graphics follow the match a link is pinned
to, how many graphics there are, what a note on a file is worth saying, and how
the names a file can show are grouped are all answers from here.
"""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from . import overlay_audit, overlay_vocabulary as vocabulary
from .models import BracketMatch, BroadcastElement, TournamentOverlay
from .tests import client_for
from .tests_overlay_match_rule import Base
from .tests_stage_engine import add_stage, draw, field
from .views_overlays import BINDINGS_FOR_TOURNAMENT

MARKUP = '<!doctype html><html><body><p data-vent="tournament.title">T</p></body></html>'


class _Cup(Base):
    def cup_with_matches(self):
        t, organiser, _regs = field(8)
        groups = add_stage(t, 0, 'round_robin', advances=2, groups=2, label='Groups')
        draw(groups, organiser)
        return t, organiser


class MatchKindsTests(_Cup):
    def test_the_kinds_that_follow_a_match_are_flagged(self):
        t, organiser = self.cup_with_matches()
        data = client_for(organiser).get('/tournament/%s/studio/sessions/' % self.ref(t)).json()['data']
        flags = {k['kind']: k['follows_match'] for k in data['kinds']}
        self.assertEqual(sorted(k for k, on in flags.items() if on), ['scorebar', 'versus_card'])
        links = client_for(organiser).get('/tournament/%s/studio/links/' % self.ref(t)).json()['data']
        self.assertEqual({k['kind']: k['follows_match'] for k in links['kinds']}, flags)

    def test_the_flag_names_real_kinds(self):
        kinds = {k for k, _ in BroadcastElement.TOURNAMENT_KINDS}
        self.assertLessEqual(set(BroadcastElement.MATCH_KINDS), kinds)


class PinnedGraphicTests(_Cup):
    def test_a_pinned_link_draws_that_match(self):
        t, organiser = self.cup_with_matches()
        session = self.session(t, organiser)
        matches = list(BracketMatch.objects.filter(tournament=t).order_by('id'))
        wanted = matches[-1]
        data = self.studio(session, '?m=%d' % wanted.id)
        self.assertTrue(data['on_air']['pinned'])
        self.assertEqual(data['on_air']['match']['match_id'], wanted.id)

    def test_a_pin_that_cannot_be_shown_draws_no_match(self):
        t, organiser = self.cup_with_matches()
        session = self.session(t, organiser)
        data = self.studio(session, '?m=999999')
        self.assertTrue(data['on_air']['pinned'])
        self.assertIsNone(data['on_air']['match'])

    def test_a_station_pin_reaches_the_graphic_too(self):
        t, organiser = self.cup_with_matches()
        station = self.station(t, 'Station 1', 1)
        match = BracketMatch.objects.filter(tournament=t).order_by('id').last()
        BracketMatch.objects.filter(pk=match.pk).update(station=station.name)
        session = self.session(t, organiser)
        data = self.studio(session, '?station=station-1')
        self.assertTrue(data['on_air']['pinned'])
        self.assertEqual(data['on_air']['match']['match_id'], match.id)

    def test_a_link_with_no_pin_follows_the_broadcast(self):
        t, organiser = self.cup_with_matches()
        session = self.session(t, organiser)
        data = self.studio(session)
        self.assertFalse((data['on_air'] or {}).get('pinned'))


class ClockInSessionTests(_Cup):
    def test_the_console_is_told_what_the_clock_says(self):
        t, organiser = self.cup_with_matches()
        session = self.session(t, organiser)
        self.assertEqual(session['clock']['seconds'], 0)
        self.assertFalse(session['clock']['running'])


class CatalogueTests(TestCase):
    def test_anybody_can_read_which_graphics_there_are(self):
        res = APIClient().get('/studio/kinds/')
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        self.assertEqual([k['kind'] for k in data['tournament']],
                         [k for k, _ in BroadcastElement.TOURNAMENT_KINDS])
        self.assertEqual([k['kind'] for k in data['event']],
                         [k for k, _ in BroadcastElement.EVENT_KINDS])
        self.assertTrue(all(k['label'] for k in data['tournament'] + data['event']))


class NoRotateTests(_Cup):
    def test_an_uploaded_overlay_has_no_new_address_door(self):
        t, organiser = self.cup_with_matches()
        overlay = TournamentOverlay.objects.create(
            tournament=t, name='a', token='tok-p6-1',
            file=SimpleUploadedFile('a.html', MARKUP.encode()))
        res = client_for(organiser).post(
            '/tournament/%s/overlays/%d/rotate/' % (self.ref(t), overlay.id))
        self.assertEqual(res.status_code, 404)
        # By route: an address for an event that does not exist is a 404 either way.
        from django.urls import Resolver404, resolve
        for owner in ('tournament', 'event'):
            self.assertTrue(resolve('/%s/x/overlays/%d/on-air/' % (owner, overlay.id)))
            with self.assertRaises(Resolver404):
                resolve('/%s/x/overlays/%d/rotate/' % (owner, overlay.id))


class HelperPutsOnAirTests(_Cup):
    def test_somebody_who_runs_production_may_press_it(self):
        from .models import TournamentStaff
        t, organiser = self.cup_with_matches()
        overlay = TournamentOverlay.objects.create(
            tournament=t, name='a', token='tok-p6-2',
            file=SimpleUploadedFile('a.html', MARKUP.encode()))
        from vent_auth.models import Users
        from django.utils import timezone
        helper = Users.objects.create(username='p6helper', email='p6helper@vent.test',
                                      login_session_token='p6helper', is_active=True)
        helper.login_session_created_at = helper.login_session_2fa_at = timezone.now()
        helper.save()
        TournamentStaff.objects.create(tournament=t, user=helper, permissions=['caster'])
        res = client_for(helper).post(
            '/tournament/%s/overlays/%d/on-air/' % (self.ref(t), overlay.id),
            {'on': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertTrue(res.json()['data']['overlay']['on_program'])


class NoteTests(TestCase):
    def note(self, script):
        found = overlay_audit.review('<!doctype html><p data-vent="team.name">x</p>'
                                     '<script>%s</script>' % script, BINDINGS_FOR_TOURNAMENT)
        return [n for n in found if n['code'] == 'risky_code']

    def test_what_cannot_reach_an_account_is_only_a_note(self):
        for script in ('localStorage.setItem("a", 1)', 'var f = "<iframe>"'):
            self.assertEqual([n['level'] for n in self.note(script)], ['note'], script)

    def test_what_can_reach_an_account_is_a_warning_in_plain_words(self):
        for script in ('fetch("/x")', 'var c = document.cookie',
                       'navigator.credentials.get()'):
            found = self.note(script)
            self.assertEqual([n['level'] for n in found], ['warning'], script)
            self.assertNotIn('document.cookie', found[0]['text'])
            self.assertIn('did not make', found[0]['text'])


class VocabularyHelpTests(TestCase):
    def test_every_name_says_which_group_it_is_in(self):
        for kind in (vocabulary.TOURNAMENT, vocabulary.EVENT):
            for row in vocabulary.help_names(kind) + vocabulary.help_repeats(kind):
                self.assertTrue(row['group'], row['name'])
