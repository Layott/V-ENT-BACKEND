"""The wiring picker's server side (inbox 719).

CEO, 23 December 2026: adding an HTML file "DIDNT EVEN FIND THE RIGHT PLACE FOR
DATA TO BE ABLE TO CONNECT TO AND THERE WAS NO WAY FOR YOU TO SELECT WHAT YOU
WANTED IT TO CONNECT TO". The page now lists what it drew, so the server has to
accept those selectors, name them by the same rule as its own static read, and
suggest (never apply) what each may show.
"""
import json
import os

from django.conf import settings
from django.test import SimpleTestCase

from . import design_binding, overlay_suggest, overlay_vocabulary
from .tests_design_binding_b9 import DesignBindingTests
from .tests_overlays import version_of

FIXTURES = os.path.join(settings.BASE_DIR, 'tools', 'fixtures')


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding='utf-8') as fh:
        return fh.read()


class SelectorRuleTests(SimpleTestCase):
    """The same document the node harness reads: `tools/check-overlay-runtime.mjs`
    holds the runtime to the same list, so the two sides cannot drift."""

    def expected(self):
        return json.loads(fixture('overlay-selectors.json'))

    def test_the_static_read_names_elements_as_the_drawn_page_does(self):
        def shape(e):
            row = [e['selector'], e['kind']]
            if e['kind'] == 'repeat':
                row += [e['rows'], [[f['selector'], f['kind']] for f in e['row_fields']
                                    if not f.get('empty')]]
            return row

        got = [shape(e) for e in design_binding.elements(fixture('overlay-selectors.html'))]
        # The file's text alone cannot list an empty box; everything else it
        # lists, in the same order, under the same selector.
        self.assertEqual(got, [shape(e) for e in self.expected() if not e.get('empty')])


class SelectorGrammarTests(SimpleTestCase):
    def test_what_a_drawn_page_can_name_is_accepted(self):
        for selector in ('#hn', 'html > body > div:nth-of-type(2) > span', '#sb > div.side.home',
                         'ul > li:nth-child(3)', '.plate', '#tbl > div:nth-of-type(1) > span'):
            self.assertTrue(design_binding.well_formed(selector), selector)

    def test_anything_else_is_refused(self):
        for selector in ('', 'a {', '<b>', 'a[title="x"]', 'a"', 'a;', 'a, b', 'a(', 'a (', 'div  span',
                         'div span', 'div >span', 'div + p', 'a:hover', 'div:nth-of-type(n)',
                         '#1st', 'x' * 301, 'div\n', '*'):
            self.assertFalse(design_binding.well_formed(selector), repr(selector))

    def test_clean_bindings_takes_a_well_formed_selector_the_file_does_not_hold(self):
        markup = '<html><body><div id="a"></div></body></html>'
        out = design_binding.clean_bindings(markup, [
            {'selector': '#hn', 'kind': 'text', 'field': 'match.home.name'},
            {'selector': '#tbl', 'kind': 'repeat', 'field': 'standings',
             'row_fields': [{'selector': 'div.nm', 'kind': 'text', 'field': 'name'}]},
        ])
        self.assertEqual(out[0]['selector'], '#hn')
        self.assertEqual(out[1]['row_fields'][0]['selector'], 'div.nm')
        self.assertEqual(out[1]['limit'], 64)  # rows drawn by script: all of them

    def test_clean_bindings_refuses_a_malformed_selector(self):
        markup = '<html><body></body></html>'
        for selector in ('#a, #b', 'a{', '<a>', 'a"', 'a;', 'a('):
            with self.assertRaises(design_binding.BindingError) as caught:
                design_binding.clean_bindings(
                    markup, [{'selector': selector, 'kind': 'text', 'field': 'match.home.name'}])
            self.assertEqual(caught.exception.code, 'UNKNOWN_ELEMENT', selector)
        with self.assertRaises(design_binding.BindingError) as caught:
            design_binding.clean_bindings(markup, [
                {'selector': '#tbl', 'kind': 'repeat', 'field': 'standings',
                 'row_fields': [{'selector': 'a; b', 'kind': 'text', 'field': 'name'}]}])
        self.assertEqual(caught.exception.code, 'UNKNOWN_ELEMENT')


def thing(selector, sample='', kind='text', ident='', classes=(), empty=False):
    return {'selector': selector, 'kind': kind, 'tag': 'div', 'sample': sample, 'id': ident,
            'classes': list(classes), 'rect': [0, 0, 10, 10], 'empty': empty}


def got(elements):
    return {s['selector']: s['field'] for s in overlay_suggest.suggest(elements)}


class SuggestTests(SimpleTestCase):
    def test_every_hint_key_is_in_the_vocabulary(self):
        known = set(overlay_vocabulary.names(overlay_vocabulary.TOURNAMENT))
        self.assertTrue(overlay_suggest.HINTS)
        for key in overlay_suggest.HINTS:
            self.assertIn(key, known)

    def test_a_plain_design(self):
        self.assertEqual(got([
            thing('a', 'Player One'), thing('b', '0'), thing('c', '0'), thing('d', 'Player Two'),
            thing('e', '12:34'), thing('f', 'Grand Final'),
        ]), {'a': 'match.home.name', 'd': 'match.away.name', 'e': 'clock.text',
             'f': 'match.round_label'})

    def test_the_cup_scorebug_as_drawn(self):
        self.assertEqual(got([
            thing('#c-stage', 'GROUP A', ident='c-stage', classes=['plate', 'green', 'sm']),
            thing('#c-match', 'MATCH 1', ident='c-match', classes=['plate', 'dark', 'sm']),
            thing('#hp', ident='hp', classes=['pic', 'circle'], empty=True),
            thing('#hn', 'SAMPLE A1', ident='hn'),
            thing('#hs', '0', ident='hs'), thing('#as', '1', ident='as'),
            thing('#an', 'SAMPLE A2', ident='an'),
            thing('#ap', kind='src', ident='ap', classes=['pic', 'circle']),
            thing('#pens', 'PENS 0-0', ident='pens', classes=['plate', 'pens']),
        ]), {'#c-stage': 'match.stage_label', '#hp': 'match.home.logo', '#hn': 'match.home.name',
             '#hs': 'match.home.score', '#as': 'match.away.score', '#an': 'match.away.name',
             '#ap': 'match.away.logo'})

    def test_the_kind_must_fit(self):
        self.assertEqual(got([
            thing('a', kind='src', classes=['home', 'name']),
            thing('b', 'Lagos Kings', classes=['home', 'logo']),
            thing('c', kind='src', classes=['home', 'logo']),
            thing('d', ident='homeLogo', empty=True),
            thing('e', ident='homeName', empty=True),
            thing('f', kind='src', ident='winner'),
        # A picture never takes a name: on the home side it is the home picture.
        ]), {'a': 'match.home.logo', 'c': 'match.home.logo', 'd': 'match.home.logo', 'e': 'match.home.name',
             'f': 'knockout.champion.logo'})

    def test_two_fields_that_fit_equally_suggest_nothing(self):
        self.assertEqual(got([
            thing('a', classes=['home', 'away', 'name']),
            thing('b', classes=['round', 'group'], sample='x'),
            thing('c', classes=['name']),
            thing('d', classes=['home']),
            thing('e', 'x', classes=['champion', 'mvp']),
        ]), {})

    def test_next_champion_and_mvp_do_not_fall_back_to_the_match(self):
        self.assertEqual(got([
            thing('a', 'x', ident='next-home-name'), thing('b', '2', ident='next-home-score'),
            thing('c', 'x', ident='mvpName'), thing('d', 'x', classes=['winner', 'name']),
            thing('e', 'x', ident='p2_name'), thing('f', 'x', classes=['left', 'score']),
        ]), {'a': 'next.home.name', 'c': 'knockout.mvp.name', 'd': 'knockout.champion.name',
             'e': 'match.away.name', 'f': 'match.home.score'})

    def test_junk_is_ignored(self):
        self.assertEqual(overlay_suggest.suggest([None, 'x', {}, {'selector': 1, 'kind': 'text'},
                                                  thing('a; b', '12:34'),
                                                  thing('#t', '12:34', kind='repeat')]), [])


class SuggestEndpointTests(DesignBindingTests):
    def post(self, body):
        return self.client.post(self.base + 'suggest/', body, format='json')

    def test_the_organiser_gets_suggestions_and_nothing_is_saved(self):
        self._as(self.organiser)
        res = self.post({'elements': [thing('#hn', 'SAMPLE', ident='hn')]})
        self.assertEqual(res.status_code, 200, res.content[:300])
        rows = res.json()['data']['suggestions']
        self.assertEqual([(r['selector'], r['field']) for r in rows], [('#hn', 'match.home.name')])
        self.assertTrue(rows[0]['why'])
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.bindings, [])

    def test_elements_must_be_a_list(self):
        self._as(self.organiser)
        res = self.post({'elements': 'no'})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'VALIDATION_ERROR')

    def test_a_body_that_is_not_an_object_is_refused_not_a_500(self):
        self._as(self.organiser)
        for path in ('suggest/', 'bindings/', 'animation/'):
            res = self.client.post(self.base + path, ['x'], format='json')
            self.assertEqual(res.status_code, 400, path)

    def test_a_stranger_and_a_signed_out_caller_are_refused(self):
        self._as(self.stranger)
        self.assertEqual(self.post({'elements': []}).status_code, 403)
        self.client.credentials()
        self.assertEqual(self.post({'elements': []}).status_code, 403)
        self.assertEqual(self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': []}, format='json')
                         .status_code, 403)  # guarded exactly like its neighbour

    def test_a_selector_from_the_drawn_page_is_saved_and_served(self):
        self._as(self.organiser)
        res = self.client.post(self.base + 'bindings/', {'version': version_of(self.client, self.base),
                'bindings': [
            {'selector': '#hn', 'kind': 'text', 'field': 'match.home.name'}]}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['bindings'][0]['selector'], '#hn')


def part(selector, sample='', kind='text', heading='', ident='', classes=()):
    return {'selector': selector, 'kind': kind, 'tag': 'span', 'sample': sample,
            'heading': heading, 'id': ident, 'classes': list(classes)}


def parts_of(rows, field='groups.0.rows', kind=overlay_vocabulary.TOURNAMENT):
    return overlay_suggest.suggest_parts({'selector': '#t', 'kind': 'repeat', 'row_fields': rows},
                                         field, kind)


#: The Cup's group table as walked on 24 December: #, picture, name,
#: QUALIFIED, P W D L GD PTS.
CUP_ROW = [
    part('.pos', '1', heading='#'),
    part('.face', kind='src'),
    part('.nm', 'SAMPLE TEAM', heading=''),
    part('.q', 'QUALIFIED'),
    part('.p', '3', heading='P'),
    part('.w', '3', heading='W'),
    part('.d', '0', heading='D'),
    part('.l', '0', heading='L'),
    part('.gd', '+5', heading='GD'),
    part('.pts', '9', heading='PTS'),
]
CUP_ANSWER = {'.pos': 'place', '.face': 'logo', '.nm': 'name', '.q': 'qualified',
              '.p': 'played', '.w': 'won', '.d': 'drawn', '.l': 'lost',
              '.gd': 'goal_difference', '.pts': 'points'}


class PartSuggestTests(SimpleTestCase):
    def test_the_cup_group_table_gets_every_part_right(self):
        self.assertEqual(parts_of(CUP_ROW), CUP_ANSWER)

    def test_heading_words(self):
        rows = [part('a', '1', heading='Rank'), part('b', 'x', heading='Team'),
                part('c', '3', heading='GP'), part('d', '3', heading='GF'),
                part('e', '1', heading='GA'), part('f', '2', heading='+/-'),
                part('g', '9', heading='Points'), part('h', '2', heading='Lost')]
        self.assertEqual(parts_of(rows), {
            'a': 'place', 'b': 'name', 'c': 'played', 'd': 'goals_for', 'e': 'goals_against',
            'f': 'goal_difference', 'g': 'points', 'h': 'lost'})

    def test_the_table_has_points_scored_where_a_group_has_goals(self):
        rows = [part('a', '3', heading='GF'), part('b', '1', heading='GA')]
        self.assertEqual(parts_of(rows, 'standings'), {'a': 'points_for', 'b': 'points_against'})

    def test_ids_classes_content_and_place(self):
        rows = [part('a', '1'), part('b', 'x', classes=['team-name']), part('c', '2', ident='pts'),
                part('d', kind='src', classes=['crest'])]
        self.assertEqual(parts_of(rows), {'a': 'place', 'b': 'name', 'c': 'points', 'd': 'logo'})

    def test_words_that_are_no_heading_are_the_name(self):
        self.assertEqual(parts_of([part('a', 'Lagos Kings')]), {'a': 'name'})

    def test_two_parts_equally_good_get_none(self):
        self.assertEqual(parts_of([part('a', 'Lagos Kings'), part('b', 'Abuja Stars')]), {})
        self.assertEqual(parts_of([part('a', '3', heading='P'), part('b', '2', heading='Played')]), {})
        self.assertEqual(parts_of([part('a', kind='src'), part('b', kind='src')]), {})
        self.assertEqual(parts_of([part('a', 'x', classes=['won', 'lost'])], 'groups.0.rows'), {})

    def test_the_stronger_clue_wins(self):
        rows = [part('a', '3', heading='P'), part('b', '2', classes=['played'])]
        self.assertEqual(parts_of(rows), {'a': 'played'})

    def test_a_picture_under_a_word_heading_is_still_the_logo(self):
        for head in ('TEAM', 'PLAYER', 'NAME'):
            rows = [part('.logo', kind='src', heading=head, classes=['logo']),
                    part('.n', 'Lagos Kings')]
            self.assertEqual(parts_of(rows, 'groups.0.rows'), {'.logo': 'logo', '.n': 'name'}, head)

    def test_a_list_without_a_field_never_offers_it(self):
        rows = [part('a', '3', heading='D'), part('b', '1', heading='PTS'),
                part('c', 'x', heading='Name')]
        self.assertEqual(parts_of(rows, 'standings'), {'c': 'name'})
        self.assertEqual(parts_of([part('a', 'x', heading='Player')], 'players'), {'a': 'ign'})
        self.assertEqual(parts_of(rows, 'nothing.at.all'), {})

    def test_junk_is_ignored(self):
        for element in (None, 'x', {}, {'row_fields': 'x'}, {'row_fields': [None, 1, {}, {'selector': 3}]}):
            self.assertEqual(overlay_suggest.suggest_parts(element, 'standings',
                                                           overlay_vocabulary.TOURNAMENT), {})


class SingleSuggestionTests(SimpleTestCase):
    def test_title_alone_is_not_the_tournament(self):
        self.assertEqual(got([thing('#title', 'Head Coach', ident='title')]), {})
        self.assertEqual(overlay_suggest.suggest(
            [thing('#title', 'Head Coach', ident='title')], overlay_vocabulary.EVENT), [])
        self.assertEqual(got([thing('a', 'x', classes=['tournament', 'title'])]),
                         {'a': 'tournament.title'})

    def test_third_place_is_the_round_and_not_the_stage(self):
        self.assertEqual(got([thing('#c-stage', 'THIRD PLACE', ident='c-stage')]),
                         {'#c-stage': 'match.round_label'})
        self.assertEqual(got([thing('a', 'Third-Place Match')]), {'a': 'match.round_label'})


class PartSuggestEndpointTests(DesignBindingTests):
    def post(self, body):
        return self.client.post(self.base + 'suggest/', body, format='json')

    def body(self):
        return {'elements': [{'selector': '#t', 'kind': 'repeat', 'row_fields': CUP_ROW}],
                'lists': {'#t': 'groups.0.rows'}}

    def test_the_parts_of_a_list_are_suggested_and_nothing_is_saved(self):
        self._as(self.organiser)
        res = self.post(self.body())
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['parts'], {'#t': CUP_ANSWER})
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.bindings, [])

    def test_an_old_body_answers_as_before(self):
        self._as(self.organiser)
        res = self.post({'elements': [thing('#hn', 'SAMPLE', ident='hn')]})
        self.assertEqual(sorted(res.json()['data']), ['suggestions'])

    def test_a_stranger_is_refused(self):
        self._as(self.stranger)
        self.assertEqual(self.post(self.body()).status_code, 403)

    def test_junk_lists_are_not_a_500(self):
        self._as(self.organiser)
        for lists in ('x', ['x'], {'#t': 3}, {'#none': 'standings'}, {'#t': 'no.such'}):
            res = self.post({'elements': [], 'lists': lists})
            self.assertEqual(res.status_code, 200, (lists, res.content[:200]))
