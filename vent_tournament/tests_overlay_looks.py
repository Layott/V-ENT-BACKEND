"""The looks of one overlay: what an organiser changed, beside the file."""
import json
import re

from django.core.files.uploadedfile import SimpleUploadedFile

from vent_tournament import overlay_looks

from .models import TournamentOverlay
from .tests_production_kit import PAGE, Base


class LooksRouteTests(Base):
    def setUp(self):
        super().setUp()
        self.overlay = self.upload()
        self.at = self.url('overlays/%d/looks/' % self.overlay.id)

    def put(self, looks, auth=None):
        return self.put_looks(self.at, looks, auth=auth)

    def test_an_untouched_overlay_answers_empty_looks_and_the_files_palette(self):
        data = self.send('get', self.at).json()['data']
        self.assertEqual(data['looks'], {})
        colours = {c['value']: c['count'] for c in data['palette']['colours']}
        self.assertEqual(colours['#ED1C24'], 1)
        self.assertEqual(colours['kit:primary'], 1)
        self.assertEqual(colours['#212225'], 1)
        self.assertEqual(data['palette']['fonts'][0], {'name': 'Bebas Neue', 'count': 1})

    def test_palette_leaves_out_transparent_and_data_uris(self):
        found = overlay_looks.palette(
            '<style>.a{color:rgba(0,0,0,0);background:url(data:x;base64,#fff);'
            'border-color:rgb(10, 20, 30);fill:#abc}</style>')
        self.assertEqual({c['value'] for c in found['colours']}, {'#0A141E', '#AABBCC'})

    def test_a_colour_that_is_not_a_number_does_not_break_the_palette(self):
        found = overlay_looks.palette('<style>.a{color:rgb(nan 0 0)}.b{color:rgb(inf 0 0)}</style>')
        self.assertEqual(found['colours'], [])

    def test_apply_refuses_a_kit_value_looks_would_refuse(self):
        # The studio style PUT takes any lower case name; looks do not.
        from . import production_kit
        production_kit.write_style(self.tournament, {'font_primary': 'comic'})
        res = self.send('post', self.url('kit/apply/'),
                        {'keys': ['font_primary'], 'to': [self.overlay.id]})
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertEqual(res.json()['code'], 'LOOKS_BAD_FONT')
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.looks, {})

    def test_looks_are_saved_and_come_back(self):
        font = self.asset()
        looks = {'pieces': {'.name': {'colour': '#ffffff', 'fill': 'kit:primary',
                                      'font': 'asset:%d' % font.id, 'size': 48, 'weight': 700,
                                      'align': 'center', 'dx': -10, 'dy': 12, 'scale': 1.5,
                                      'hidden': True}},
                 'swap': {'colours': {'#ED1C24': '#000000'}, 'fonts': {'bebas neue': 'clash'}},
                 'kit': {'primary': '#010203', 'font_primary': 'clash'}}
        res = self.put(looks)
        self.assertEqual(res.status_code, 200, res.content[:400])
        got = self.send('get', self.at).json()['data']['looks']
        self.assertEqual(got['pieces']['.name']['colour'], '#FFFFFF')
        self.assertEqual(got['swap']['colours'], {'#ed1c24': '#000000'})
        self.assertEqual(got['kit']['primary'], '#010203')

    def test_a_picture_piece_takes_a_picture_of_this_owner(self):
        picture = self.asset(kind='image', name='p')
        res = self.put({'pieces': {'img': {'picture': str(picture.id), 'fit': 'cover'}}})
        self.assertEqual(res.status_code, 200, res.content[:400])

    def test_a_refusal_carries_what_it_was_about_and_the_limits(self):
        # The screen writes its own sentence, so it needs these as data (R44).
        box = [0, 0, 10, 10]
        cases = (
            ({'pieces': {'.name': {'size': 7}}}, {'piece': '.name', 'min': 8, 'max': 600}),
            ({'pieces': {'.name': {'font': 'asset:999999'}}}, {'piece': '.name'}),
            ({'pieces': {'.name': {'parts': [{}] * 25}}}, {'piece': '.name', 'max': 24}),
            ({'kit': {'primary': 'red'}}, {'kit_key': 'primary'}),
            ({'added': [{'id': 'a1', 'kind': 'shape', 'name': 'x' * 61, 'box': box}]},
             {'added': 'a1', 'problem': 'name', 'max': 60}),
            ({'added': [{'id': 'a1', 'kind': 'shape', 'box': [0]}]}, {'added': 'a1', 'problem': 'box'}),
            ({'added': [{'kind': 'shape', 'box': box}] * 41}, {'max': 40}),
        )
        for looks, data in cases:
            with self.subTest(looks=str(looks)[:60]):
                res = self.put(looks)
                self.assertEqual(res.status_code, 400)
                self.assertEqual(res.json()['data'], data)

    def test_the_limits_come_with_the_looks(self):
        limits = self.send('get', self.at).json()['data']['limits']
        self.assertEqual(limits['piece']['size'], {'min': 8, 'max': 600})
        self.assertEqual((limits['added'], limits['words'], limits['stops']), (40, 200, 6))

    def test_empty_looks_leave_nothing_stored(self):
        self.put({'pieces': {'.name': {'size': 20}}})
        res = self.put({'pieces': {'.name': {}}, 'swap': {'colours': {}}, 'kit': {}})
        self.assertEqual(res.status_code, 200)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.looks, {})

    def test_every_refusal_has_its_own_code_and_names_the_piece(self):
        event_picture = self.asset(kind='image', event=True, name='e')
        a_video = self.asset(kind='video', name='v')
        cases = [
            ([], 'LOOKS_BAD_SHAPE'),
            ({'other': {}}, 'LOOKS_UNKNOWN_KEY'),
            ({'pieces': {'.name': {'colr': '#fff'}}}, 'LOOKS_UNKNOWN_KEY'),
            ({'pieces': {'div { x }': {'size': 10}}}, 'LOOKS_BAD_SELECTOR'),
            ({'pieces': {'.p%d' % i: {'size': 10} for i in range(201)}}, 'LOOKS_TOO_MANY_PIECES'),
            ({'swap': {'colours': {'#%06x' % i: '#000000' for i in range(41)}}},
             'LOOKS_TOO_MANY_SWAPS'),
            ({'pieces': {'.a%03d > div > div > div > div > div > .%s' % (i, 'x' * 150):
                         {'size': 10} for i in range(200)}}, 'LOOKS_TOO_LARGE'),
            ({'pieces': {'.name': {'colour': 'red'}}}, 'LOOKS_BAD_COLOUR'),
            ({'pieces': {'.name': {'fill': 'kit:nothing'}}}, 'LOOKS_UNKNOWN_KIT_KEY'),
            ({'pieces': {'.name': {'colour': 'kit:font_primary'}}}, 'LOOKS_UNKNOWN_KIT_KEY'),
            ({'pieces': {'.name': {'font': 'comic'}}}, 'LOOKS_BAD_FONT'),
            ({'pieces': {'.name': {'size': 7}}}, 'LOOKS_BAD_SIZE'),
            ({'pieces': {'.name': {'size': True}}}, 'LOOKS_BAD_SIZE'),
            ({'pieces': {'.name': {'weight': 1000}}}, 'LOOKS_BAD_WEIGHT'),
            ({'pieces': {'.name': {'align': 'justify'}}}, 'LOOKS_BAD_ALIGN'),
            ({'pieces': {'.name': {'dx': 4001}}}, 'LOOKS_BAD_OFFSET'),
            ({'pieces': {'.name': {'scale': 9}}}, 'LOOKS_BAD_SCALE'),
            ({'pieces': {'.name': {'hidden': 'yes'}}}, 'LOOKS_BAD_HIDDEN'),
            ({'pieces': {'.name': {'picture': 'x'}}}, 'LOOKS_BAD_PICTURE'),
            ({'pieces': {'.name': {'fit': 'fill'}}}, 'LOOKS_BAD_FIT'),
            ({'pieces': {'.name': {'picture': str(event_picture.id)}}}, 'LOOKS_UNKNOWN_ASSET'),
            ({'pieces': {'.name': {'picture': str(a_video.id)}}}, 'LOOKS_UNKNOWN_ASSET'),
            ({'pieces': {'.name': {'font': 'asset:999999'}}}, 'LOOKS_UNKNOWN_ASSET'),
            ({'swap': {'colours': {'red': '#000000'}}}, 'LOOKS_BAD_SWAP'),
            ({'swap': {'fonts': {'a;b': 'clash'}}}, 'LOOKS_BAD_SWAP'),
            ({'kit': {'logo': 'none'}}, 'LOOKS_UNKNOWN_KIT_KEY'),
            ({'kit': {'primary': 'kit:text'}}, 'LOOKS_BAD_COLOUR'),
        ]
        for looks, code in cases:
            res = self.put(looks)
            self.assertEqual(res.status_code, 400, (code, res.content[:300]))
            self.assertEqual(res.json()['code'], code, res.content[:300])
            self.assertTrue(res.json()['message'])
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.looks, {})

    def test_the_sentence_names_the_piece(self):
        res = self.put({'pieces': {'.name': {'size': 1}}})
        self.assertIn('.name', res.json()['message'])

    def test_signed_out_and_strangers(self):
        for method in ('get', 'put'):
            body = None if method == 'get' else {'looks': {}}
            res = self.send(method, self.at, body, auth={})
            self.assertEqual(res.status_code, 401, method)
            self.assertEqual(self.send(method, self.at, body, auth=self.other).status_code, 403)

    def test_signed_out_and_strangers_on_the_event_twin(self):
        overlay = self.upload(event=True, name='e.html')
        url = self.eurl('overlays/%d/looks/' % overlay.id)
        for method in ('get', 'put'):
            body = None if method == 'get' else {'looks': {}}
            self.assertEqual(self.send(method, url, body, auth={}).status_code, 401, method)
            self.assertEqual(self.send(method, url, body, auth=self.other).status_code, 403)

    def test_another_owners_overlay_is_not_found(self):
        theirs = self.upload(event=True, name='e.html')
        res = self.send('get', self.url('overlays/%d/looks/' % theirs.id))
        self.assertEqual(res.status_code, 404)

    def test_the_event_twin(self):
        overlay = self.upload(event=True, name='e.html')
        url = self.eurl('overlays/%d/looks/' % overlay.id)
        res = self.put_looks(url, {'pieces': {'.name': {'size': 30}}})
        self.assertEqual(res.status_code, 200, res.content[:300])


class ServingTests(Base):
    def setUp(self):
        super().setUp()
        self.overlay = self.upload()

    def page(self):
        res = self.client.get('/overlay/%s/' % self.overlay.token)
        self.assertEqual(res.status_code, 200)
        return res.content.decode()

    def state(self, seen=None):
        url = '/overlay/%s/state/' % self.overlay.token
        if seen is not None:
            url += '?looks=%s' % seen
        return self.client.get(url).json()['data']

    def set_looks(self, looks):
        self.overlay.looks = looks
        self.overlay.save(update_fields=['looks'])

    def attr(self, page, name):
        found = re.search(r' data-%s="([^"]*)"' % name, page)
        if not found:
            return None
        return json.loads(found.group(1).replace('&quot;', '"'))

    def test_an_untouched_overlay_is_served_byte_for_byte(self):
        before = self.page()
        self.assertNotIn('data-kit', before)
        self.assertNotIn('data-looks', before)
        self.assertNotIn('data-fonts', before)
        self.send('get', self.url('kit/'))
        kit = self.kit()
        self.put_kit(kit)          # an all empty kit
        self.assertEqual(self.page(), before)
        self.assertEqual(self.state()['looks_stamp'], '')

    def test_kit_and_looks_travel_beside_the_file(self):
        font = self.asset(name='headline')
        self.with_values(primary='#FF0000', font_primary='asset:%d' % font.id)
        self.set_looks({'pieces': {'.name': {'size': 40}}})
        page = self.page()
        self.assertIn(PAGE.decode()[PAGE.decode().index('<body>'):], page)
        self.assertEqual(self.attr(page, 'kit')['colours'][0]['value'], '#FF0000')
        self.assertEqual(self.attr(page, 'looks'), {'pieces': {'.name': {'size': 40}}})
        fonts = self.attr(page, 'fonts')
        self.assertEqual(fonts[0]['key'], 'asset:%d' % font.id)
        self.assertEqual(fonts[0]['family'], 'VentAsset%d' % font.id)
        self.assertIn('/media/', fonts[0]['url'])

    def test_the_state_sends_looks_only_to_a_caller_who_is_behind(self):
        self.set_looks({'pieces': {'.name': {'size': 40}}})
        first = self.state()
        self.assertTrue(first['looks_stamp'])
        self.assertEqual(first['looks'], self.overlay.looks)
        self.assertIn('kit', first)
        again = self.state(first['looks_stamp'])
        self.assertEqual(again['looks_stamp'], first['looks_stamp'])
        self.assertNotIn('looks', again)
        self.assertNotIn('kit', again)
        self.assertEqual(again['stamp'], first['stamp'])

    def test_a_kit_change_moves_the_looks_stamp_and_never_reloads_the_page(self):
        self.set_looks({'kit': {'primary': '#000000'}})
        first = self.state()
        self.with_values(secondary='#0000FF')
        second = self.state(first['looks_stamp'])
        self.assertNotEqual(second['looks_stamp'], first['looks_stamp'])
        self.assertEqual(second['kit']['colours'][1]['value'], '#0000FF')
        self.assertEqual(second['stamp'], first['stamp'])
        self.assertEqual(second['bindings_version'], first['bindings_version'])

    def test_clearing_everything_sends_the_empty_looks_back(self):
        self.set_looks({'pieces': {'.name': {'size': 40}}})
        first = self.state()
        self.set_looks({})
        after = self.state(first['looks_stamp'])
        self.assertEqual(after['looks_stamp'], '')
        self.assertEqual(after['looks'], {})

    def test_a_poll_with_nothing_new_adds_no_query(self):
        # Two, as before looks existed: the overlay and its text layers.
        with self.assertNumQueries(2):
            self.state()
        self.with_values(primary='#FF0000', font_primary='asset:%d' % self.asset().id)
        self.set_looks({'pieces': {'.name': {'size': 40}}})
        stamp = self.state()['looks_stamp']
        with self.assertNumQueries(2):
            self.state(stamp)

    def test_a_replaced_file_keeps_looks_and_names_the_pieces_that_went(self):
        self.set_looks({'pieces': {'.name': {'size': 40}, '.plate': {'size': 20},
                                   '.drawn-by-script': {'size': 12}}})
        newer = PAGE.replace(b'class="name"', b'class="title"')
        res = self.client.post(
            self.url('overlays/%d/file/' % self.overlay.id),
            {'file': SimpleUploadedFile('o.html', newer, 'text/html')}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        self.assertEqual(data['lost_looks'], ['.name'])
        self.assertTrue(any('.name' in w for w in data['warnings']))
        self.overlay.refresh_from_db()
        self.assertIn('.name', self.overlay.looks['pieces'])

    def test_replacing_a_file_with_no_looks_says_nothing_new(self):
        res = self.client.post(
            self.url('overlays/%d/file/' % self.overlay.id),
            {'file': SimpleUploadedFile('o.html', PAGE + b' ', 'text/html')}, **self.auth)
        self.assertEqual(res.json()['data']['lost_looks'], [])
