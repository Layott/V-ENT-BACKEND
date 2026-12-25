"""Saves that must not write over somebody else, and files that are deleted or
replaced from under an overlay (L1b review 1)."""
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext

from . import production_kit
from .models import StudioAsset, TournamentOverlay
from .tests_overlay_detail import ADDED, DetailBase, gradient, picture, words
from .tests_production_kit import PAGE


def entry(key, name='Extra', value='#00FF00'):
    return {'key': key, 'name': name, 'value': value}


class SavesBase(DetailBase):
    def setUp(self):
        super().setUp()
        self.kit_at = self.url('kit/')

    def get(self, url=None):
        return self.send('get', url or self.at).json()['data']

    def wire(self, *bindings, overlay=None):
        url = self.url('overlays/%d/bindings/' % (overlay or self.overlay).id)
        now = self.get(self.url('overlays/%d/elements/' % (overlay or self.overlay).id))['version']
        res = self.send('post', url, {'bindings': list(bindings), 'version': now})
        self.assertEqual(res.status_code, 200, res.content[:400])
        return res.json()['data']

    def moved(self, res, key):
        self.assertEqual(res.status_code, 409, res.content[:400])
        body = res.json()
        self.assertEqual(body['code'], 'CHANGED_SINCE_YOU_OPENED')
        self.assertEqual(body['message'], 'Somebody else changed this since you opened it.')
        self.assertIn(key, body['data']['detail'])
        return body['data']['detail']


class VersionTests(SavesBase):
    def test_a_save_without_a_version_is_refused(self):
        for url, body in ((self.at, {'looks': {}}), (self.kit_at, {'kit': self.kit()})):
            for version in (None, '', 7):
                sent = dict(body) if version is None else dict(body, version=version)
                res = self.send('put', url, sent)
                self.assertEqual((res.status_code, res.json()['code']), (400, 'VERSION_REQUIRED'))

    def test_two_saves_from_one_version_cannot_both_win(self):
        seen = self.get()['version']
        first = self.put_looks(self.at, {'pieces': {'.name': {'size': 30}}}, seen)
        self.assertEqual(first.status_code, 200)
        self.assertNotEqual(first.json()['data']['version'], seen)
        self.assertEqual(first.json()['data']['version'], self.get()['version'])
        detail = self.moved(self.put_looks(self.at, {'pieces': {'.name': {'size': 50}}}, seen),
                            'looks')
        self.assertEqual(detail['looks']['pieces']['.name'], {'size': 30})
        self.assertEqual(detail['version'], self.get()['version'])
        self.assertEqual(self.stored()['pieces']['.name'], {'size': 30})

        seen = self.get(self.kit_at)['version']
        kit = self.kit()
        kit['colours'][0]['value'] = '#111111'
        first = self.put_kit(kit, version=seen)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()['data']['version'], self.get(self.kit_at)['version'])
        kit['colours'][0]['value'] = '#222222'
        detail = self.moved(self.put_kit(kit, version=seen), 'kit')
        self.assertEqual(detail['kit']['colours'][0]['value'], '#111111')

    def test_an_older_copy_does_not_remove_an_added_wired_picture(self):
        older = self.get()['version']
        self.saved({'added': [picture()]})
        self.wire({'selector': ADDED % 'a1', 'kind': 'src', 'field': 'tournament.logo'})
        self.moved(self.put_looks(self.at, {'pieces': {'.name': {'colour': '#000000'}}}, older),
                   'looks')
        self.overlay.refresh_from_db()
        self.assertEqual(len(self.overlay.looks['added']), 1)
        self.assertEqual(len(self.overlay.bindings), 1)

    def test_wiring_an_added_piece_moves_the_version_and_answers_it(self):
        self.saved({'added': [picture()]})
        before = self.get()['version']
        answer = self.wire({'selector': ADDED % 'a1', 'kind': 'src', 'field': 'tournament.logo'})
        self.assertNotEqual(answer['version'], before)
        self.assertEqual(answer['version'], self.get()['version'])

    def test_an_older_wiring_list_is_refused_and_never_told_the_version(self):
        """L1b review 2: it answered 200 with the version of work it had not read."""
        at = self.url('overlays/%d/bindings/' % self.overlay.id)
        older = self.get(self.url('overlays/%d/elements/' % self.overlay.id))['version']
        self.assertEqual(older, self.get()['version'])
        self.saved({'added': [picture()]})
        self.wire({'selector': ADDED % 'a1', 'kind': 'src', 'field': 'tournament.logo'})
        detail = self.moved(self.send('post', at, {'bindings': [], 'version': older}), 'bindings')
        self.assertEqual(len(detail['bindings']), 1)
        self.overlay.refresh_from_db()
        self.assertEqual((len(self.overlay.bindings), len(self.overlay.looks['added'])), (1, 1))
        res = self.send('post', at, {'bindings': []})
        self.assertEqual((res.status_code, res.json()['code']), (400, 'VERSION_REQUIRED'))

    def test_two_people_wiring_one_file_cannot_both_win(self):
        at = self.url('overlays/%d/bindings/' % self.overlay.id)
        version = self.get()['version']
        row = {'selector': '.name', 'kind': 'text', 'field': 'tournament.title'}
        first = self.send('post', at, {'bindings': [row], 'version': version})
        self.assertEqual(first.status_code, 200, first.content[:300])
        self.moved(self.send('post', at, {'bindings': [], 'version': version}), 'bindings')
        again = self.send('post', at, {'bindings': [], 'version': first.json()['data']['version']})
        self.assertEqual(again.status_code, 200, again.content[:300])

    def test_a_second_new_a1_does_not_take_over_the_first(self):
        older = self.get()['version']
        self.saved({'added': [picture(id='a1', name='Mine')]})
        self.wire({'selector': ADDED % 'a1', 'kind': 'src', 'field': 'tournament.logo'})
        self.moved(self.put_looks(self.at, {'added': [picture(id='a1', name='Yours')]}, older),
                   'looks')
        self.assertEqual(self.stored()['added'][0]['name'], 'Mine')

    def test_an_older_kit_does_not_remove_a_colour_and_empty_the_piece_using_it(self):
        older = self.get(self.kit_at)['version']
        stale = self.kit()
        kit = self.kit()
        kit['colours'].append(entry('colour_4'))
        self.assertEqual(self.put_kit(kit).status_code, 200)
        self.saved({'pieces': {'.name': {'colour': 'kit:colour_4'}}})
        self.moved(self.put_kit(stale, version=older), 'kit')
        self.assertEqual(self.stored()['pieces']['.name'], {'colour': 'kit:colour_4'})
        self.assertEqual(len(self.kit()['colours']), 4)

    def test_every_other_door_moves_the_version(self):
        def moves(url, what):
            before = self.get(url)['version']
            what()
            self.assertNotEqual(self.get(url)['version'], before, url)

        kit = self.kit()
        kit['colours'][0]['value'] = '#123456'
        kit['colours'].append(entry('colour_4'))
        self.assertEqual(self.put_kit(kit).status_code, 200)
        self.saved({'pieces': {'.name': {'colour': 'kit:colour_4'}}})

        def apply():
            res = self.send('post', self.url('kit/apply/'),
                            {'keys': ['primary'], 'to': [self.overlay.id]})
            self.assertEqual(res.status_code, 200, res.content[:300])
        moves(self.at, apply)

        def prune():
            kit = self.kit()
            kit['colours'].pop()
            self.assertEqual(self.put_kit(kit).status_code, 200)
        moves(self.at, prune)

        def replace():
            res = self.client.post(
                self.url('overlays/%d/file/' % self.overlay.id),
                {'file': SimpleUploadedFile('o.html', PAGE + b' ', 'text/html')}, **self.auth)
            self.assertEqual(res.status_code, 200, res.content[:300])
        moves(self.at, replace)

        def undo():
            res = self.send('post', self.url('overlays/%d/file/undo/' % self.overlay.id), {})
            self.assertEqual(res.status_code, 200, res.content[:300])
        moves(self.at, undo)

        def studio():
            res = self.client.post(
                self.url('studio/sessions/%d/' % self.session()['id']),
                {'style': {'primary': '#654321'}}, content_type='application/json', **self.auth)
            self.assertEqual(res.status_code, 200, res.content[:300])
        moves(self.kit_at, studio)

    def test_the_kit_is_compared_after_the_lock(self):
        seen = self.get(self.kit_at)['version']
        mine = self.kit()
        real = production_kit.lock

        def lock_after_somebody_else(owner):
            with mock.patch.object(production_kit, 'lock', real):
                owner_again = type(owner).objects.get(pk=owner.pk)   # not this request's copy
                theirs = production_kit.of(owner_again)
                theirs['colours'][0]['value'] = '#999999'
                production_kit.save(owner_again, theirs)
            return real(owner)

        with mock.patch.object(production_kit, 'lock', lock_after_somebody_else):
            res = self.send('put', self.kit_at, {'kit': mine, 'version': seen})
        self.moved(res, 'kit')

    def test_the_looks_are_compared_on_the_locked_row(self):
        seen = self.get()['version']
        real = TournamentOverlay.objects.select_for_update

        def lock_after_somebody_else(*args, **kwargs):
            TournamentOverlay.objects.filter(pk=self.overlay.pk).update(
                looks={'pieces': {'.name': {'size': 70}}})
            return real(*args, **kwargs)

        with mock.patch.object(TournamentOverlay.objects, 'select_for_update',
                               lock_after_somebody_else):
            res = self.send('put', self.at, {'looks': {}, 'version': seen})
        self.moved(res, 'looks')

    def test_apply_reads_the_kit_after_the_lock(self):
        kit = self.kit()
        kit['colours'].append(entry('colour_4'))
        self.assertEqual(self.put_kit(kit).status_code, 200)
        real = production_kit.lock

        def lock_after_the_colour_went(owner):
            with mock.patch.object(production_kit, 'lock', real):
                owner_again = type(owner).objects.get(pk=owner.pk)   # not this request's copy
                theirs = production_kit.of(owner_again)
                theirs['colours'].pop()
                production_kit.save(owner_again, theirs)
            return real(owner)

        with mock.patch.object(production_kit, 'lock', lock_after_the_colour_went):
            res = self.send('post', self.url('kit/apply/'),
                            {'keys': ['colour_4'], 'to': [self.overlay.id]})
        self.assertEqual(res.json().get('code'), 'LOOKS_UNKNOWN_KIT_KEY', res.content[:300])
        self.assertEqual(self.stored(), {})


class DeletedFileTests(SavesBase):
    def delete(self, asset):
        res = self.send('delete', self.url('studio/assets/%d/' % asset.pk))
        self.assertEqual(res.status_code, 200, res.content[:400])
        return res.json()['data']

    def rows(self):
        return {row['id']: row for row in self.get(self.url('studio/assets/'))['assets']}

    def state(self, stamp=''):
        return self.client.get('/overlay/%s/state/?looks=%s'
                               % (self.overlay.token, stamp)).json()['data']

    def gone(self, asset, looks, place, left):
        """Save `looks`, delete the file, and the overlay still saves."""
        self.saved(looks)
        where = {'overlay': self.overlay.pk, 'name': self.overlay.name, 'kind': place[0],
                 'place': place[1]}
        self.assertEqual(self.rows()[asset.pk]['used_by'], [where])
        stamp = self.state()['looks_stamp']
        self.assertEqual(self.delete(asset)['cleared'], [where])
        self.assertFalse(StudioAsset.objects.filter(pk=asset.pk).exists())
        got = self.get()['looks']
        self.assertEqual(got, left)
        self.saved(got)
        self.assertNotEqual(self.state()['looks_stamp'], stamp or 'none')

    def test_a_piece_font(self):
        font = self.asset()
        self.gone(font, {'pieces': {'.name': {'font': 'asset:%d' % font.pk, 'size': 40}}},
                  ('piece', '.name'), {'pieces': {'.name': {'size': 40}}})

    def test_a_piece_picture(self):
        image = self.asset('image')
        self.gone(image, {'pieces': {'.plate': {'picture': str(image.pk)}}},
                  ('piece', '.plate'), {})

    def test_an_added_picture_stays_empty_with_its_wiring(self):
        image = self.asset('image')
        image.slot = 'hero'
        image.save()
        self.saved({'added': [picture(picture=str(image.pk))]})
        wiring = {'selector': ADDED % 'a1', 'kind': 'src', 'field': 'asset.hero'}
        self.wire(wiring)
        where = {'overlay': self.overlay.pk, 'name': self.overlay.name, 'kind': 'added',
                 'place': 'Player photo'}
        self.assertEqual(self.delete(image)['cleared'], [where])
        row = self.stored()['added'][0]
        self.assertEqual((row['id'], row['box']), ('a1', [10, 20, 300, 400]))
        self.assertNotIn('picture', row)
        # The wiring stays, and the screen can still save it.
        self.assertEqual(len(self.wire(wiring)['bindings']), 1)
        self.saved(self.get()['looks'])

    def test_a_kit_value_and_parts_and_swaps(self):
        font = self.asset()
        value = 'asset:%d' % font.pk
        looks = {'kit': {'font_primary': value},
                 'swap': {'fonts': {'bebas neue': value}},
                 'pieces': {'.name': {'parts': [{'at': {'by': 'words', 'from': 0, 'to': 0},
                                                 'font': value}]}}}
        self.saved(looks)
        self.assertEqual(sorted(p['kind'] for p in self.rows()[font.pk]['used_by']),
                         ['kit', 'piece', 'swap'])
        self.assertEqual(len(self.delete(font)['cleared']), 3)
        self.assertEqual(self.stored(), {})
        self.saved({})

    def test_the_kit_font_and_logo_are_emptied_and_the_stamp_moves(self):
        font, logo = self.asset(), self.asset('image', name='logo')
        kit = self.kit()
        kit['fonts'][0]['value'] = 'asset:%d' % font.pk
        kit['logos']['logo'] = str(logo.pk)
        self.assertEqual(self.put_kit(kit).status_code, 200)
        self.assertEqual(self.rows()[logo.pk]['used_by'], [{'kit': 'logo', 'place': 'logo'}])
        before, version = self.state(), self.get(self.kit_at)['version']
        self.assertEqual(self.delete(logo)['cleared'], [{'kit': 'logo', 'place': 'logo'}])
        self.assertEqual(self.delete(font)['cleared'],
                         [{'kit': 'font_primary', 'place': 'Headlines'}])
        kit = self.kit()
        self.assertEqual((kit['logos']['logo'], kit['fonts'][0]['value']), ('', ''))
        self.assertEqual(self.put_kit(kit).status_code, 200)
        self.assertNotEqual(self.get(self.kit_at)['version'], version)
        self.assertNotEqual(self.state()['looks_stamp'], before['looks_stamp'])

    def test_a_delete_that_fails_clears_nothing(self):
        font = self.asset()
        self.saved({'pieces': {'.name': {'font': 'asset:%d' % font.pk}}})
        with mock.patch('django.db.models.query.QuerySet.delete', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.send('delete', self.url('studio/assets/%d/' % font.pk))
        self.assertIn('.name', self.stored()['pieces'])

    def test_a_file_that_is_only_wired_is_named_before_it_goes(self):
        hero = self.asset(kind='image', name='hero')
        type(hero).objects.filter(pk=hero.pk).update(slot='hero')
        self.saved({'added': [picture()]})
        self.wire({'selector': ADDED % 'a1', 'kind': 'src', 'field': 'asset.hero'})
        place = {'overlay': self.overlay.pk, 'name': self.overlay.name, 'kind': 'wiring',
                 'place': 'Player photo'}
        self.assertEqual(self.rows()[hero.pk]['used_by'], [place])
        self.assertEqual(self.delete(hero)['cleared'], [place])
        self.overlay.refresh_from_db()
        self.assertEqual(len(self.overlay.bindings), 1)

    def test_used_by_is_not_a_query_for_each_file(self):
        def asked():
            with CaptureQueriesContext(connection) as queries:
                self.rows()
            return len(queries)

        self.asset()
        one = asked()
        for i in range(5):
            self.asset(name='f%d' % i)
        self.assertEqual(asked(), one)


class LostGroupTests(SavesBase):
    def test_replacing_a_file_names_the_added_pieces_it_hides(self):
        self.saved({'added': [words(id='a1', name='Under the plate', group='.plate'),
                              words(id='a2', name='Under that', group=ADDED % 'a1'),
                              words(id='a3', name='Free')]})
        bare = PAGE.replace(b'class="plate"', b'class="card"')
        res = self.client.post(
            self.url('overlays/%d/file/' % self.overlay.id),
            {'file': SimpleUploadedFile('o.html', bare, 'text/html')}, **self.auth)
        data = res.json()['data']
        self.assertEqual(data['lost_looks'], [ADDED % 'a1', ADDED % 'a2'])
        said = ' '.join(data['warnings'])
        self.assertIn('they are hidden: Under the plate, Under that', said)
        self.assertNotIn('data-vent-added', said)


class RefusalTests(SavesBase):
    def test_half_a_surrogate_pair_is_refused_and_nothing_is_saved(self):
        kit = self.kit()
        kit['colours'].append(entry('colour_4', name='\udcff'))
        looks_v, kit_v = self.get()['version'], self.get(self.kit_at)['version']
        for method, url, body in (
                ('put', self.at, {'looks': {'swap': {'fonts': {'\udcff x': 'clash'}}},
                                  'version': looks_v}),
                ('put', self.at, {'looks': {'\udcff': 1}, 'version': looks_v}),
                ('put', self.kit_at, {'kit': kit, 'version': kit_v}),
                ('post', self.url('kit/apply/'), {'keys': ['\udcff'], 'to': 'all'})):
            res = self.send(method, url, body)
            self.assertEqual((res.status_code, res.json()['code']), (400, 'TEXT_NOT_VALID'))
        self.assertEqual(self.stored(), {})
        self.assertEqual(self.get(self.kit_at)['version'], kit_v)

    def test_a_gradient_fill_and_a_picture_cannot_both_be_set(self):
        image = str(self.asset('image').pk)
        self.refused({'pieces': {'.plate': {'fill': gradient(), 'picture': image}}},
                     'PAINT_WITH_PICTURE', '.plate')
        self.saved({'pieces': {'.plate': {'fill': '#000000', 'picture': image}}})

    def test_too_large_says_the_limit_and_the_size(self):
        rows = [words(name='n%d' % i, words='é' * 200) for i in range(40)]
        res = self.put({'added': rows})
        self.assertEqual(res.json()['code'], 'LOOKS_TOO_LARGE', res.content[:300])
        self.assertRegex(res.json()['message'],
                         r'These changes come to \d+ KB and at most 32 KB can be saved\.')

    def test_pieces_that_follow_each_other_in_a_circle_are_refused(self):
        for rows in ([words(id='a1', group=ADDED % 'a2'), words(id='a2', group=ADDED % 'a1')],
                     [words(id='a1', group=ADDED % 'a3'), words(id='a2', group=ADDED % 'a1'),
                      words(id='a3', group=ADDED % 'a2')]):
            self.refused({'added': rows}, 'ADDED_OUT_OF_SHAPE', 'circle')
