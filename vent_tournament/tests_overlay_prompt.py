"""The prompt people copy to turn a design into an overlay (inbox 716).

CEO, 23 December 2026: "can also imnprove the default prompt on the site they
ill use to convert their designs to html".

It has two starts (a design, or an HTML file) and one body built from
`overlay_vocabulary`, so it can never name something the feed does not send.
"""
import os
import re

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from vent_auth.models import Games, Users
from vent_event.models import Event
from vent_tournament.models import StudioAsset, Tournament
from vent_tournament.tests import client_for

from . import overlay_audit, overlay_templates, overlay_vocabulary as vocabulary
from .views_overlays import DESIGNER_PROMPTS, prompt_data_tree

KINDS = (vocabulary.TOURNAMENT, vocabulary.EVENT)
STARTS = ('design', 'html')

#: Anything written as a dotted name under one of the feed's roots.
DOTTED = re.compile(r'(?<![\w.\-/])(?:match|next|clock|tournament|team|player|knockout|groups|'
                    r'event|on_air|asset)(?:\.(?:\w+|<\w+>))+')
ATTRIBUTE = re.compile(r'data-vent(?:-src|-show|-repeat)?="([^"]*)"')


class PromptIsTheVocabularyTests(TestCase):
    def test_every_name_and_list_is_in_both_starts(self):
        for kind in KINDS:
            for start in STARTS:
                prompt = DESIGNER_PROMPTS[kind][start]
                lines = prompt.splitlines()
                lists = lines[next(i for i, line in enumerate(lines)
                                   if line == '3. THE LISTS'):]
                for name in vocabulary.names(kind):
                    self.assertTrue(
                        any(line.split()[:1] == [name] for line in lines),
                        '%s/%s does not list %s' % (kind, start, name))
                for row in vocabulary.lists(kind):
                    at = next((i for i, line in enumerate(lists)
                               if line.split()[:1] == [row['key']]), None)
                    self.assertIsNotNone(at, '%s/%s does not list %s' % (kind, start, row['key']))
                    fields = lists[at + 1].split('inside a row:')[1]
                    self.assertEqual([f.strip() for f in fields.split(',')], row['fields'])

    def test_no_name_appears_that_the_vocabulary_does_not_hold(self):
        for kind in KINDS:
            known = set(vocabulary.names(kind)) | {r['key'] for r in vocabulary.lists(kind)}
            rows = {f for r in vocabulary.lists(kind) for f in r['fields']}
            for start in STARTS:
                prompt = DESIGNER_PROMPTS[kind][start]
                for name in DOTTED.findall(prompt):
                    if name.startswith('asset.'):
                        continue  # the organiser's own word after the dot
                    self.assertIn(name, known | rows, '%s/%s names %s' % (kind, start, name))
                marked = ATTRIBUTE.findall(prompt)
                self.assertTrue(marked)
                for name in marked:
                    if name in ('...',) or name.startswith('asset.'):
                        continue
                    self.assertIn(name, known | rows, '%s/%s marks %s' % (kind, start, name))


class PromptBodyTests(TestCase):
    def all_prompts(self):
        return [(k, s, DESIGNER_PROMPTS[k][s]) for k in KINDS for s in STARTS]

    def test_the_two_starts(self):
        for kind in KINDS:
            design, html = DESIGNER_PROMPTS[kind]['design'], DESIGNER_PROMPTS[kind]['html']
            self.assertTrue(design.startswith('I am giving you a design'))
            self.assertIn('a PSD export, a Figma frame', design)
            self.assertIn('20 characters', design)
            self.assertTrue(html.startswith('I am giving you an HTML file that already exists.'))
            self.assertIn('Do not redesign it', html)
            self.assertIn('Change nothing but what is needed', html)

    def test_one_body(self):
        for kind in KINDS:
            design, html = (DESIGNER_PROMPTS[kind][s].split('1. HOW DATA GETS IN')
                            for s in STARTS)
            self.assertEqual(len(design), 2)
            self.assertEqual(design[1], html[1])

    def test_the_body_is_in_order(self):
        headings = ('1. HOW DATA GETS IN', '2. THE NAMES', '3. THE LISTS',
                    '4. THE DATA A SCRIPT GETS', '5. WHAT THE LINK SHOWS',
                    '6. MOTION', '7. CHECK BEFORE YOU HAND IT BACK', '8. SEND BACK')
        for kind, start, prompt in self.all_prompts():
            places = [prompt.find(h) for h in headings]
            self.assertNotIn(-1, places, '%s/%s' % (kind, start))
            self.assertEqual(places, sorted(places), '%s/%s' % (kind, start))
            self.assertTrue(prompt.rstrip().endswith('Add nothing else.'), prompt[-200:])

    def test_the_old_advice_is_gone(self):
        for kind, start, prompt in self.all_prompts():
            low = prompt.lower().replace('`', '')
            self.assertNotIn('do not add a <script>', low)
            self.assertNotIn('avoid infinite', low)
            self.assertIsNone(re.search(r'respect\w*\W+(the\W+)?(prefers-)?reduced', low),
                              '%s/%s' % (kind, start))
            self.assertIn('NEVER use prefers-reduced-motion', prompt)

    def test_the_file_rules_and_three_ways_in(self):
        for kind, start, prompt in self.all_prompts():
            for text in ('1920 by 1080', '1920x1080', 'see-through', 'data:font/woff2;base64',
                         'data-vent=', 'data-vent-src=', 'data-vent-repeat=', 'data-vent-show=',
                         'presses any text or picture', 'id="',
                         'window.build = function (data)', 'window.VENT', 'never fetch',
                         'loop for ever', 'Web Animations API', 'animation-fill-mode: both'):
                self.assertIn(text, prompt, '%s/%s misses %r' % (kind, start, text))

    def test_the_examples_and_warnings_are_safe_to_copy(self):
        for kind, start, prompt in self.all_prompts():
            self.assertNotIn('data-vent-src="asset.<', prompt, '%s/%s' % (kind, start))
            self.assertIn('empty,%snull or missing' % ' ', ' '.join(prompt.split()))

    def test_what_a_helper_had_to_guess_is_said(self):
        """Gate B8, 24 December 2026: somebody given only the prompt and three
        pictures built three overlays and wrote down every guess they made."""
        for kind, start, prompt in self.all_prompts():
            flat = ' '.join(prompt.split())
            for text in ('V-ENT replaces them all', 'V-ENT fills the marks first, then calls it',
                         'With no value it goes empty', 'what shows when there is no picture',
                         'carries its background on an element', 'which of the checks above you could not run'):
                self.assertIn(text, flat, '%s/%s misses %r' % (kind, start, text))
            self.assertNotIn('exactly one child', flat)
        for kind in KINDS:
            flat = ' '.join(DESIGNER_PROMPTS[kind]['design'].split())
            self.assertIn('Ask for the font files', flat)
            self.assertIn('Where the design puts something wins', flat)

    def test_the_formats_it_describes_are_the_feeds(self):
        from .views_overlay_feed import _group_name
        flat = ' '.join(DESIGNER_PROMPTS['tournament']['html'].split())
        self.assertIn('group_name is the whole name, like %s' % _group_name(1), flat)

    def test_which_match_a_link_shows(self):
        for start in STARTS:
            prompt = DESIGNER_PROMPTS['tournament'][start]
            for text in ('on air', '?m=', '?m=final', '?m=third', '?station=', '?t=TAG',
                         'not case sensitive', 'Never write a particular match'):
                self.assertIn(text, prompt)
            event = DESIGNER_PROMPTS['event'][start]
            for text in ('?m=', '?station=', '?t='):
                self.assertNotIn(text, event)


class DataShapeTests(TestCase):
    """The shape a script is told about is the shape the feed has."""

    def test_the_roots_are_in_the_feed(self):
        owner = Users.objects.create(username='promptOwner', email='po@vent.test', is_active=True,
                                     login_session_token='prompt-owner')
        game = Games.objects.create(game_title='Prompt FC')
        tournament = Tournament.objects.create(
            tournament_title='Prompt Cup', tournament_game=game, tournament_creator=owner,
            start_date_and_time=timezone.now(), end_date_and_time=timezone.now(), is_draft=False)
        res = client_for(owner).post(
            '/tournament/%s/studio/sessions/' % (tournament.slug or tournament.tournament_id),
            {'name': 'Day 1'}, format='json')
        data = self.client.get('/studio/%s/feed/' % res.json()['data']['session']['token']).json()['data']
        roots = set(prompt_data_tree('tournament'))
        self.assertEqual(roots - set(data), {'__team'}, sorted(data))
        event = Event.objects.create(name='Prompt Fest', creator=owner,
                                     start_date=timezone.now(), end_date=timezone.now())
        data = self.client.get('/event/%s/overlay-feed/' % (event.slug or event.pk)).json()['data']
        self.assertEqual(set(prompt_data_tree('event')) - set(data), set())

    def test_the_runtime_really_hands_over_the_pointed_team(self):
        with open(os.path.join(settings.BASE_DIR, 'static', 'overlay-runtime.js'), encoding='utf-8') as f:
            self.assertIn('data.__team =', f.read())

    def test_the_skeleton_is_in_the_prompt(self):
        prompt = DESIGNER_PROMPTS['tournament']['design']
        for text in ('data.match = {', 'away: the same keys as home', 'data.teams = [',
                     'data.__team = {', 'data.knockout = {', 'data.sponsors = ['):
            self.assertIn(text, prompt)
        self.assertNotIn('data.standings', prompt)
        self.assertIn('data.programme = [', DESIGNER_PROMPTS['event']['html'])


class ReducedMotionAuditTests(TestCase):
    def codes(self, markup):
        return [(n['code'], n['level']) for n in overlay_audit.notes(markup)]

    def test_a_media_query_is_warned_about(self):
        found = overlay_audit.notes(
            '<style>.a{width:1920px}@media (prefers-reduced-motion: reduce){.a{animation:none}}</style>')
        self.assertEqual([(n['code'], n['level']) for n in found], [('reduced_motion', 'warning')])
        self.assertIn('Venue PCs often do', found[0]['text'])
        self.assertIn('Remove the prefers-reduced-motion rule', found[0]['text'])

    def test_a_script_asking_is_warned_about(self):
        self.assertEqual(
            self.codes("<script>if (matchMedia('(prefers-reduced-motion: reduce)').matches) stop();</script>"),
            [('reduced_motion', 'warning')])

    def test_a_clean_file_and_a_comment_are_quiet(self):
        self.assertEqual(self.codes('<style>.a{width:1920px;animation:in 1s both}</style>'), [])
        self.assertEqual(self.codes('<!-- no prefers-reduced-motion here --><style>'
                                    '/* never prefers-reduced-motion */.a{width:1920px}</style>'), [])

    def test_nothing_tells_anybody_to_stop_looping(self):
        found = overlay_audit.notes(
            '.t{animation:x 2s infinite}@media (prefers-reduced-motion: reduce){.t{animation:none}}')
        for note in found:
            self.assertNotRegex(note['text'].lower(), r'avoid|respect|remove the loop|infinite')


@override_settings(FRONTEND_URL='https://v-ent.co')
class TheListCarriesBothStartsTests(TestCase):
    def setUp(self):
        self.owner = Users.objects.create(username='promptLister', email='pl@vent.test', is_active=True,
                                          login_session_token='prompt-lister')
        game = Games.objects.create(game_title='Prompt FC')
        self.tournament = Tournament.objects.create(
            tournament_title='Prompt Cup', tournament_game=game, tournament_creator=self.owner,
            start_date_and_time=timezone.now(), end_date_and_time=timezone.now(), is_draft=False)
        self.event = Event.objects.create(name='Prompt Fest', creator=self.owner,
                                          start_date=timezone.now(), end_date=timezone.now())
        StudioAsset.objects.create(
            tournament=self.tournament, kind='image', name='Crowd', slot='crowd',
            file=SimpleUploadedFile('crowd.png', b'a picture', content_type='image/png'))

    def listed(self, path):
        res = client_for(self.owner).get(path)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def test_a_tournament_list(self):
        data = self.listed('/tournament/%s/overlays/' % (self.tournament.slug or self.tournament.tournament_id))
        self.assertEqual(sorted(data['prompts']), ['design', 'html'])
        self.assertEqual(data['prompt'], data['prompts']['design'])
        for start in STARTS:
            self.assertTrue(data['prompts'][start].startswith(DESIGNER_PROMPTS['tournament'][start]))
            self.assertIn('data-vent-src="asset.crowd"', data['prompts'][start])

    def test_an_event_list(self):
        data = self.listed('/event/%s/overlays/' % (self.event.slug or self.event.pk))
        self.assertEqual(data['prompt'], data['prompts']['design'])
        self.assertIn('NO UPLOADED FONTS OR PICTURES YET', data['prompts']['html'])
        self.assertIn('event.now_on', data['prompts']['html'])


class BuiltInTemplatesPassTheAuditTests(TestCase):
    """An organiser did not write a template and cannot edit it, so it never warns."""

    def test_no_template_of_either_kind_warns(self):
        for kind, table in (('tournament', overlay_templates.TOURNAMENT_TEMPLATES),
                            ('event', overlay_templates.EVENT_TEMPLATES)):
            for key in table:
                with self.subTest(kind=kind, template=key):
                    found = overlay_audit.notes(overlay_templates.render(kind, key))
                    self.assertEqual(
                        [n['code'] for n in found if n['level'] == 'warning'], [])


class PictureAuditReadsSrcOnlyTests(TestCase):
    def codes(self, img):
        return [n['code'] for n in overlay_audit.notes(img)]

    def test_data_vent_src_is_not_a_picture_address(self):
        self.assertEqual(self.codes('<img data-vent-src="team.logo" alt="">'), [])
        self.assertEqual(self.codes('<img data-vent-src="asset.hero" src="data:image/png;base64,AA">'), [])
        self.assertEqual(self.codes('<img src="data:image/png;base64,AA" data-vent-src="asset.hero">'), [])

    def test_a_marked_placeholder_is_quiet_in_either_order(self):
        self.assertEqual(self.codes('<img data-vent-src="team.logo" src="sample.png">'), [])
        self.assertEqual(self.codes('<img src="sample.png" data-vent-src="team.logo">'), [])

    def test_a_relative_picture_is_still_warned_about(self):
        for img in ('<img src="art/a.png">', '<img data-src="art/a.png">',
                    '<img alt="" data-vent-show="team.logo" src="art/a.png">'):
            with self.subTest(img=img):
                self.assertEqual(self.codes(img), ['picture_missing'])


class NoSecondCopyTests(TestCase):
    def test_the_document_copy_is_gone(self):
        self.assertFalse(os.path.exists(os.path.join(settings.BASE_DIR, 'docs', 'OVERLAY-PROMPT.md')))
