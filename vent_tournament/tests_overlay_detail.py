"""Detail inside one sentence and inside one design (inbox 728), and pieces
added to a design that exists (inbox 729): what the server stores and refuses."""
from django.core.files.uploadedfile import SimpleUploadedFile

from .models import StudioAsset, TournamentOverlay
from .tests_production_kit import PAGE, Base

ADDED = '[data-vent-added="%s"]'


def gradient(*stops, angle=90):
    return {'kind': 'linear', 'angle': angle,
            'stops': [list(s) for s in stops] or [['#000000', 0], ['#FFFFFF', 100]]}


def picture(**kw):
    return dict({'kind': 'picture', 'name': 'Player photo', 'box': [10, 20, 300, 400]}, **kw)


def words(**kw):
    return dict({'kind': 'words', 'name': 'Line', 'box': [0, 0, 500, 80], 'words': 'UNITED'}, **kw)


class DetailBase(Base):
    def setUp(self):
        super().setUp()
        self.overlay = self.upload()
        self.at = self.url('overlays/%d/looks/' % self.overlay.id)

    def put(self, looks):
        return self.put_looks(self.at, looks)

    def saved(self, looks):
        res = self.put(looks)
        self.assertEqual(res.status_code, 200, res.content[:600])
        return res.json()['data']['looks']

    def refused(self, looks, code, naming=None):
        res = self.put(looks)
        self.assertEqual(res.status_code, 400, (code, res.content[:300]))
        self.assertEqual(res.json()['code'], code, res.content[:300])
        if naming:
            self.assertIn(naming, res.json()['message'])

    def stored(self):
        self.overlay.refresh_from_db()
        return self.overlay.looks


class PartsTests(DetailBase):
    def test_parts_by_words_letters_and_text_come_back_in_order(self):
        parts = [
            {'at': {'by': 'words', 'from': -1, 'to': -1}, 'colour': '#D4AF37'},
            {'at': {'by': 'letters', 'from': 0, 'to': 40}, 'font': 'clash', 'size': 90,
             'weight': 900, 'italic': True, 'fill': 'kit:secondary', 'dy': -12},
            {'at': {'by': 'text', 'is': 'Ọlá Àbẹ́'}, 'colour': gradient(['kit:primary', 50],
                                                                     ['#000000', 50])},
        ]
        got = self.saved({'pieces': {'.name': {'parts': parts}}})['pieces']['.name']['parts']
        self.assertEqual(got[0]['at'], parts[0]['at'])
        self.assertEqual(got[1]['dy'], -12)
        self.assertEqual(got[2]['at']['is'], 'Ọlá Àbẹ́')
        self.assertEqual(got[2]['colour']['stops'], [['kit:primary', 50], ['#000000', 50]])

    def test_overlapping_parts_and_a_repeated_row_are_kept(self):
        at = {'by': 'words', 'from': 0, 'to': 1}
        row = 'tbody > tr:nth-of-type(1) > td'
        got = self.saved({'pieces': {row: {'parts': [{'at': at, 'colour': '#111111'},
                                                     {'at': at, 'colour': '#222222'}]}}})
        self.assertEqual([p['colour'] for p in got['pieces'][row]['parts']], ['#111111', '#222222'])

    def test_clearing_the_parts_leaves_nothing(self):
        self.saved({'pieces': {'.name': {'parts': [
            {'at': {'by': 'words', 'from': 0, 'to': 0}, 'colour': '#111111'}]}}})
        self.assertEqual(self.saved({'pieces': {'.name': {'parts': []}}}), {})
        # A part that changes nothing is no part.
        self.assertEqual(self.saved({'pieces': {'.name': {'parts': [
            {'at': {'by': 'words', 'from': 0, 'to': 0}, 'italic': False}]}}}), {})

    def test_every_part_out_of_shape_is_refused_and_names_the_piece(self):
        at = {'by': 'words', 'from': 0, 'to': 0}
        for parts in ({}, ['x'], [{'colour': '#000000'}], [{'at': at, 'blink': 1}],
                      [{'at': {'by': 'lines', 'from': 0, 'to': 1}}],
                      [{'at': {'by': 'words', 'from': 0}}],
                      [{'at': {'by': 'words', 'from': 0.5, 'to': 1}}],
                      [{'at': {'by': 'words', 'from': True, 'to': 1}}],
                      [{'at': {'by': 'text', 'is': '  '}}],
                      [{'at': {'by': 'text', 'is': 'x' * 201}}],
                      [{'at': at, 'size': 7}], [{'at': at, 'weight': 50}],
                      [{'at': at, 'italic': 'yes'}], [{'at': at, 'dy': 401}]):
            self.refused({'pieces': {'.name': {'parts': parts}}}, 'PART_OUT_OF_SHAPE', '.name')
        self.refused({'pieces': {'.name': {'parts': [{'at': at, 'colour': '#000000'}] * 25}}},
                     'TOO_MANY_PARTS', '.name')
        self.refused({'pieces': {'.name': {'parts': [{'at': at, 'font': 'comic'}]}}},
                     'LOOKS_BAD_FONT', '.name')
        self.refused({'pieces': {'.name': {'parts': [{'at': at, 'fill': gradient()}]}}},
                     'LOOKS_BAD_COLOUR', '.name')
        self.assertEqual(self.stored(), {})


class PaintTests(DetailBase):
    def test_colour_fill_and_stroke_take_a_paint(self):
        got = self.saved({'pieces': {'path': {'colour': gradient(), 'fill': gradient(angle=0),
                                              'stroke': '#abcdef'}}})['pieces']['path']
        self.assertEqual(got['colour']['kind'], 'linear')
        self.assertEqual(got['stroke'], '#ABCDEF')

    def test_every_paint_not_valid(self):
        one = ['#000000', 0]
        for paint in ({'kind': 'radial', 'angle': 0, 'stops': [one, one]},
                      {'kind': 'linear', 'angle': 361, 'stops': [one, one]},
                      {'kind': 'linear', 'stops': [one, one]},
                      {'kind': 'linear', 'angle': 0, 'stops': [one]},
                      {'kind': 'linear', 'angle': 0, 'stops': [one] * 7},
                      gradient(one, ['#000000', 101]), gradient(one, ['red', 50]),
                      gradient(one, ['#000000']), dict(gradient(), extra=1)):
            self.refused({'pieces': {'.name': {'colour': paint}}}, 'PAINT_NOT_VALID', '.name')
        self.refused({'pieces': {'.name': {'fill': gradient(one, ['kit:nope', 9])}}},
                     'LOOKS_UNKNOWN_KIT_KEY', '.name')

    def test_a_piece_has_its_own_swap(self):
        swap = {'colours': {'#ED1C24': 'kit:primary'}, 'fonts': {'Bebas Neue': 'monument'}}
        got = self.saved({'pieces': {'.plate': {'swap': swap}}})['pieces']['.plate']['swap']
        self.assertEqual(got, {'colours': {'#ed1c24': 'kit:primary'},
                               'fonts': {'bebas neue': 'monument'}})
        self.refused({'pieces': {'.plate': {'swap': {'colours': {'red': '#000000'}}}}},
                     'LOOKS_BAD_SWAP', '.plate')
        self.refused({'pieces': {'.plate': {'swap': {'sizes': {}}}}}, 'LOOKS_UNKNOWN_KEY')
        self.refused({'pieces': {'.plate': {'swap': {'colours': {
            '#%06x' % i: '#000000' for i in range(41)}}}}}, 'LOOKS_TOO_MANY_SWAPS')

    def test_fonts_inside_parts_and_a_pieces_swap_reach_the_page(self):
        font = self.asset(name='deep')
        self.saved({'pieces': {
            '.name': {'parts': [{'at': {'by': 'words', 'from': 0, 'to': 0},
                                 'font': 'asset:%d' % font.id}]},
            '.plate': {'swap': {'fonts': {'bebas neue': 'monument'}}}},
            'added': [words(id='a1')]})
        self.saved(dict(self.stored_shown(), pieces=dict(
            self.stored_shown()['pieces'], **{ADDED % 'a1': {'font': 'barlow'}})))
        fonts = self.client.get('/overlay/%s/state/' % self.overlay.token).json()['data']['fonts']
        self.assertEqual({f['key'] for f in fonts},
                         {'asset:%d' % font.id, 'monument', 'barlow'})

    def stored_shown(self):
        return self.send('get', self.at).json()['data']['looks']

    def test_a_removed_kit_entry_leaves_parts_stops_and_a_pieces_swap(self):
        kit = self.kit()
        kit['colours'].append({'key': 'colour_4', 'name': 'Blue', 'value': '#0000FF'})
        self.put_kit(kit)
        at = {'by': 'words', 'from': 0, 'to': 0}
        self.saved({'pieces': {
            '.name': {'parts': [{'at': at, 'colour': 'kit:colour_4'},
                                {'at': at, 'colour': 'kit:colour_4', 'size': 40}]},
            '.plate': {'colour': gradient(['kit:colour_4', 0], ['#000000', 1]), 'stroke': 'kit:colour_4',
                       'swap': {'colours': {'#ed1c24': 'kit:colour_4'}}, 'size': 20}},
            'added': [words(id='a1')]})
        kit['colours'].pop()
        self.assertEqual(self.put_kit(kit).status_code, 200)
        looks = self.stored()
        self.assertEqual(looks['pieces'], {'.name': {'parts': [{'at': at, 'size': 40}]},
                                           '.plate': {'size': 20}})
        self.assertEqual(len(looks['added']), 1)


class AddedTests(DetailBase):
    def test_ids_are_made_by_the_server_and_pieces_follow_them(self):
        photo = self.asset(kind='image', name='p')
        got = self.saved({'added': [picture(picture=str(photo.id)), words(id='a7', group='.plate')],
                          'pieces': {ADDED % 'a7': {'size': 30}}})
        self.assertEqual([r['id'] for r in got['added']], ['a1', 'a2'])
        self.assertEqual(list(got['pieces']), [ADDED % 'a2'])
        self.assertEqual(got['added'][0]['picture'], str(photo.id))
        self.assertTrue(got['added'][0]['over'])
        self.assertEqual(got['added'][1]['group'], '.plate')
        self.assertNotIn('added_n', got)
        self.assertEqual(self.saved(got), got)

    def test_an_id_is_never_used_again(self):
        self.saved({'added': [words(), words()]})
        self.assertEqual(self.saved({}), {})
        got = self.saved({'added': [words(id='a1')]})
        self.assertEqual([r['id'] for r in got['added']], ['a3'])

    def test_all_removed_leaves_the_page_as_it_was(self):
        before = self.client.get('/overlay/%s/' % self.overlay.token).content
        self.saved({'added': [words()]})
        self.saved({})
        self.assertEqual(self.client.get('/overlay/%s/' % self.overlay.token).content, before)
        state = self.client.get('/overlay/%s/state/' % self.overlay.token).json()['data']
        self.assertEqual(state['looks_stamp'], '')

    def test_the_page_carries_the_added_pieces(self):
        self.saved({'added': [words()]})
        state = self.client.get('/overlay/%s/state/' % self.overlay.token).json()['data']
        self.assertEqual(state['looks']['added'][0]['id'], 'a1')
        self.assertNotIn('added_n', state['looks'])
        self.assertNotIn('added_n', self.client.get(
            '/overlay/%s/' % self.overlay.token).content.decode())

    def test_a_group_follows_another_added_piece_and_lets_go_when_it_leaves(self):
        got = self.saved({'added': [words(id='a9'), words(group=ADDED % 'a9')]})
        self.assertEqual(got['added'][1]['group'], ADDED % 'a1')
        rows = [got['added'][1]]
        left = self.saved({'added': rows, 'pieces': {ADDED % 'a1': {'size': 12}}})
        self.assertNotIn('group', left['added'][0])
        self.assertNotIn('pieces', left)

    def test_every_refusal(self):
        for row in ('x', words(extra=1), words(kind='video'), words(box=[0, 0, 0, 10]),
                    words(box=[0, 0, 10]), words(box=[9000, 0, 10, 10]), words(words='x' * 201),
                    words(over='yes'), words(over=0), words(order=1.5), words(name='x' * 61),
                    words(picture='3'), picture(words='hi'), picture(shape='star'), words(id='b1'),
                    words(group='div { x }'), words(group=ADDED % 'a44'),
                    {'kind': 'shape', 'box': [0, 0, 10, 10], 'shape': 'star'}):
            self.refused({'added': [row]}, 'ADDED_OUT_OF_SHAPE')
        self.refused({'added': {}}, 'ADDED_OUT_OF_SHAPE')
        self.refused({'added': [words(id='a5'), words(id='a5')]}, 'ADDED_OUT_OF_SHAPE')
        self.refused({'added': [words()] * 41}, 'TOO_MANY_ADDED')
        self.refused({'pieces': {ADDED % 'a3': {'size': 12}}}, 'LOOKS_BAD_SELECTOR')
        self.refused({'added_n': 4}, 'LOOKS_UNKNOWN_KEY')
        self.assertEqual(self.stored(), {})

    def test_a_kept_id_cannot_change_its_kind(self):
        got = self.saved({'added': [words()]})
        self.refused({'added': [picture(id=got['added'][0]['id'])]}, 'ADDED_OUT_OF_SHAPE')

    def test_a_picture_belongs_to_this_owner(self):
        theirs = self.asset(kind='image', event=True, name='e')
        self.refused({'added': [picture(picture=str(theirs.id))]}, 'LOOKS_UNKNOWN_ASSET')
        self.refused({'added': [picture(picture='kit:primary')]}, 'LOOKS_BAD_PICTURE')
        self.saved({'added': [picture(picture='kit:logo'), picture(picture='')]})


class PageShapeTests(DetailBase):
    """What the page (L2b) does, which the server has to match."""

    def test_letter_counts_are_stored_as_given(self):
        # The page counts letters without spaces; the server never counts or clamps.
        at = {'by': 'letters', 'from': -3, 'to': -1}
        got = self.saved({'pieces': {'.name': {'parts': [{'at': at, 'colour': '#111111'}]}}})
        self.assertEqual(got['pieces']['.name']['parts'][0]['at'], at)

    def test_the_wiring_takes_the_selector_the_page_names_an_added_piece_by(self):
        self.saved({'added': [picture()]})
        res = self.send('post', self.url('overlays/%d/bindings/' % self.overlay.id), {
            'version': self.send('get', self.at).json()['data']['version'], 'bindings': [
            {'selector': '[data-vent-added="a1"]', 'kind': 'src', 'field': 'tournament.logo'}]})
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_the_kit_answer_gives_a_preview_the_logo_addresses(self):
        crest = self.asset(kind='image', name='crest')
        kit = self.kit()
        kit['logos'] = {'logo': str(crest.id), 'logo_secondary': 'default'}
        data = self.put_kit(kit).json()['data']
        self.assertEqual(data['logos'], {
            'logo': 'http://testserver' + crest.file.url,
            'logo_secondary': 'https://v-ent.co/overlays/v-ent-logo-white.png'})
        self.assertEqual(data['kit']['logos']['logo'], str(crest.id))
        self.assertEqual(self.send('get', self.url('kit/')).json()['data']['logos'], data['logos'])

    def test_a_picture_and_words_may_have_a_shape(self):
        got = self.saved({'added': [picture(shape='circle'), words(shape='round')]})
        self.assertEqual([r['shape'] for r in got['added']], ['circle', 'round'])


class AddedWiringTests(DetailBase):
    def setUp(self):
        super().setUp()
        self.saved({'added': [picture(), words(), {'kind': 'shape', 'box': [0, 0, 10, 10],
                                                   'shape': 'circle', 'name': 'Dot'}]})
        self.wire_at = self.url('overlays/%d/bindings/' % self.overlay.id)

    def wire(self, *rows):
        now = self.send('get', self.at).json()['data']['version']
        return self.send('post', self.wire_at, {'version': now, 'bindings': [
            {'selector': ADDED % i if i.startswith('a') else i, 'kind': k, 'field': f}
            for i, k, f in rows]})

    def studio(self, slot, kind='image', event=False):
        return StudioAsset.objects.create(
            tournament=None if event else self.tournament, event=self.event if event else None,
            kind=kind, name=slot, slot=slot, file=SimpleUploadedFile('%s.png' % slot, b'x'))

    def test_added_pieces_are_wired_like_any_other(self):
        self.studio('hero')
        for field in ('player.img', 'match.home.logo', 'knockout.champion.logo',
                      'tournament.logo', 'asset.hero'):
            res = self.wire(('a1', 'src', field))
            self.assertEqual(res.status_code, 200, (field, res.content[:300]))
        res = self.wire(('a1', 'show', 'knockout.champion.name'), ('a2', 'text', 'tournament.title'),
                        ('a3', 'show', 'match.is_final'), ('.name', 'text', 'tournament.title'))
        self.assertEqual(res.status_code, 200, res.content[:300])

    def refused(self, row, code):
        res = self.wire(row)
        self.assertEqual(res.status_code, 400, (row, res.content[:300]))
        self.assertEqual(res.json()['code'], code, (row, res.content[:300]))

    def test_kinds_are_checked(self):
        self.refused(('a1', 'src', 'tournament.title'), 'ADDED_WRONG_KIND')
        self.refused(('a1', 'text', 'tournament.title'), 'ADDED_WRONG_KIND')
        self.refused(('a2', 'text', 'tournament.logo'), 'ADDED_WRONG_KIND')
        self.refused(('a2', 'src', 'tournament.logo'), 'ADDED_WRONG_KIND')
        self.refused(('a2', 'repeat', 'standings'), 'ADDED_WRONG_KIND')
        self.refused(('a2', 'show', 'standings'), 'LIST_NEEDS_A_REPEAT')
        self.refused(('a3', 'text', 'tournament.title'), 'ADDED_WRONG_KIND')
        self.refused(('a8', 'src', 'tournament.logo'), 'UNKNOWN_ELEMENT')

    def test_a_studio_name_is_this_owners_picture(self):
        self.studio('theirs', event=True)
        self.studio('clip', kind='video')
        for name in ('theirs', 'clip', 'nothing'):
            self.refused(('a1', 'src', 'asset.%s' % name), 'UNKNOWN_ASSET')

    def test_removing_a_piece_drops_its_wiring_and_only_it(self):
        self.assertEqual(self.wire(('a1', 'src', 'tournament.logo'),
                                   ('a2', 'text', 'tournament.title'),
                                   ('.name', 'text', 'tournament.title')).status_code, 200)
        self.overlay.refresh_from_db()
        before = self.overlay.updated_at
        rows = self.send('get', self.at).json()['data']['looks']['added']
        self.saved({'added': rows[1:]})
        self.overlay.refresh_from_db()
        self.assertEqual([b['selector'] for b in self.overlay.bindings], [ADDED % 'a2', '.name'])
        self.assertGreater(self.overlay.updated_at, before)

    def test_the_looks_and_the_wiring_change_together_or_not_at_all(self):
        from unittest import mock
        self.wire(('a1', 'src', 'tournament.logo'))
        with mock.patch.object(TournamentOverlay, 'save', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.put({})
        self.assertEqual(len(self.stored()['added']), 3)
        self.assertEqual(len(self.overlay.bindings), 1)

    def test_replacing_the_file_and_running_again_keep_them(self):
        from .rehearsal import make
        photo = self.studio('hero')
        looks = self.send('get', self.at).json()['data']['looks']
        looks['added'][0]['picture'] = str(photo.id)
        looks['pieces'] = {ADDED % 'a1': {'size': 30}}
        self.saved(looks)
        self.wire(('a1', 'src', 'asset.hero'))
        res = self.client.post(
            self.url('overlays/%d/file/' % self.overlay.id),
            {'file': SimpleUploadedFile('o.html', PAGE + b' ', 'text/html')}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['lost_looks'], [])
        self.assertEqual(len(self.stored()['added']), 3)
        self.assertEqual(len(self.overlay.bindings), 1)

        copy = make(self.tournament)['tournament']
        new = TournamentOverlay.objects.get(tournament=copy)
        new_photo = StudioAsset.objects.get(tournament=copy)
        self.assertEqual(new.looks['added'][0]['picture'], str(new_photo.id))
        self.assertEqual(new.looks['added_n'], self.overlay.looks['added_n'])
        self.assertEqual(new.bindings, self.overlay.bindings)

    def test_the_drawn_page_may_name_an_added_piece_for_suggestions(self):
        res = self.send('post', self.url('overlays/%d/suggest/' % self.overlay.id), {'elements': [
            {'selector': ADDED % 'a1', 'kind': 'src', 'id': 'tournament-logo'}]})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual([s['selector'] for s in res.json()['data']['suggestions']],
                         [ADDED % 'a1'])
