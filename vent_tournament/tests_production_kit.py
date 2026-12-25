"""The production kit: one show's colours, fonts and logos (inbox 725 to 727)."""
import importlib
from datetime import timedelta
from decimal import Decimal

from django.apps import apps as django_apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from vent_auth.models import Games, Users
from vent_event.models import Event

from .models import (BroadcastSession, ProductionKit, StudioAsset, Tournament,
                     TournamentOverlay)


def person(name):
    user = Users.objects.create(
        username=name, email='%s@vent.test' % name, is_active=True,
        login_session_token=('%s_tok' % name)[:16])
    user.login_session_created_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer ' + user.login_session_token}


PAGE = (b'<!doctype html><html><head><title>o</title><style>'
        b'.name{color:#ED1C24;font-family:"Bebas Neue",sans-serif}'
        b'.plate{background:#212225;color:var(--kit-primary,#ED1C24)}'
        b'</style></head><body><div class="stage"><div class="plate">'
        b'<span class="name" data-vent="tournament.title">Cup</span></div></div></body></html>')


@override_settings(FRONTEND_URL='https://v-ent.co')
class Base(TestCase):
    def setUp(self):
        self.organiser, self.auth = person('kit_org')
        self.stranger, self.other = person('kit_other')
        game = Games.objects.create(game_title='Kit FC')
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Kit Cup', tournament_game=game, tournament_creator=self.organiser,
            start_date_and_time=now + timedelta(days=1), end_date_and_time=now + timedelta(days=2),
            is_draft=False)
        self.event = Event.objects.create(
            name='Kit Con', creator=self.organiser, event_type='physical', desc='x',
            entry_fee=Decimal('0'), reg_start_date=now, reg_end_date=now,
            event_date=now.date(), start_time=now.time(), end_time=now.time())

    def url(self, tail):
        return '/tournament/%s/%s' % (self.tournament.slug, tail)

    def eurl(self, tail):
        return '/event/%s/%s' % (self.event.slug, tail)

    def send(self, method, url, body=None, auth=None):
        call = getattr(self.client, method)
        headers = self.auth if auth is None else auth
        if body is None:
            return call(url, **headers)
        return call(url, body, content_type='application/json', **headers)

    def upload(self, markup=PAGE, name='o.html', tournament=None, event=None):
        owner_url = self.eurl('overlays/') if event else self.url('overlays/')
        res = self.client.post(owner_url, {'file': SimpleUploadedFile(name, markup, 'text/html'),
                                           'name': name}, **self.auth)
        self.assertEqual(res.status_code, 201, res.content[:300])
        return TournamentOverlay.objects.get(pk=res.json()['data']['overlay']['id'])

    def asset(self, kind='font', event=False, name='a'):
        return StudioAsset.objects.create(
            tournament=None if event else self.tournament,
            event=self.event if event else None, kind=kind, name=name,
            file=SimpleUploadedFile('%s.woff2' % name, b'xx'))

    def kit(self, **kw):
        res = self.send('get', self.url('kit/'))
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['kit']

    def version(self, url):
        """What the organiser's screen would send back with its next save."""
        return self.send('get', url).json()['data']['version']

    def put_kit(self, kit, url=None, version=None):
        url = url or self.url('kit/')
        return self.send('put', url, {'kit': kit, 'version': version or self.version(url)})

    def put_looks(self, url, looks, version=None, auth=None):
        return self.send('put', url, {'looks': looks, 'version': version or self.version(url)},
                         auth=auth)

    def with_values(self, **values):
        kit = self.kit()
        for group in ('colours', 'fonts'):
            for entry in kit[group]:
                if entry['key'] in values:
                    entry['value'] = values[entry['key']]
        res = self.put_kit(kit)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['kit']

    def session(self):
        res = self.client.post(self.url('studio/sessions/'), {'name': 'n'}, **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['session']


class KitRouteTests(Base):
    def test_an_owner_with_nothing_set_answers_the_five_fixed_entries(self):
        kit = self.kit()
        self.assertEqual([c['key'] for c in kit['colours']], ['primary', 'secondary', 'text'])
        self.assertEqual([f['key'] for f in kit['fonts']], ['font_primary', 'font_secondary'])
        self.assertTrue(all(c['value'] == '' for c in kit['colours']))
        self.assertEqual(ProductionKit.objects.count(), 0)
        data = self.send('get', self.url('kit/')).json()['data']
        self.assertIn('clash', [f['key'] for f in data['builtin_fonts']])

    def test_colours_and_fonts_are_added_beside_the_fixed_ones(self):
        font = self.asset()
        kit = self.kit()
        kit['colours'][0]['value'] = '#ed1c24'
        kit['colours'].append({'key': 'colour_4', 'name': 'Sponsor blue', 'value': '#0044FF'})
        kit['fonts'].append({'key': 'font_3', 'name': 'Numbers', 'value': 'asset:%d' % font.id})
        res = self.put_kit(kit)
        self.assertEqual(res.status_code, 200, res.content[:300])
        out = self.kit()
        self.assertEqual(out['colours'][0]['value'], '#ED1C24')
        self.assertEqual(out['colours'][3]['name'], 'Sponsor blue')
        self.assertEqual(out['fonts'][2]['value'], 'asset:%d' % font.id)

    def test_the_event_twin(self):
        res = self.send('get', self.eurl('kit/'))
        kit = res.json()['data']['kit']
        kit['colours'][0]['value'] = '#112233'
        self.assertEqual(self.put_kit(kit, self.eurl('kit/')).status_code, 200)
        self.assertEqual(ProductionKit.objects.get().event, self.event)

    def refused(self, mutate, code):
        kit = self.kit()
        mutate(kit)
        res = self.put_kit(kit)
        self.assertEqual(res.status_code, 400, (code, res.content[:300]))
        self.assertEqual(res.json()['code'], code, res.content[:300])
        self.assertTrue(res.json()['message'])
        self.assertEqual(ProductionKit.objects.count(), 0)

    def test_every_refusal_has_its_own_code(self):
        theirs = Tournament.objects.create(
            tournament_title='Other Cup', tournament_game=self.tournament.tournament_game,
            tournament_creator=self.stranger, start_date_and_time=timezone.now(),
            end_date_and_time=timezone.now())
        foreign = StudioAsset.objects.create(tournament=theirs, kind='font', name='f',
                                             file=SimpleUploadedFile('f.woff2', b'x'))
        self.refused(lambda k: k['colours'].pop(0), 'KIT_FIXED_ENTRY')
        self.refused(lambda k: k['colours'][0].update(value='red'), 'KIT_BAD_VALUE')
        self.refused(lambda k: k['fonts'][0].update(value='comic'), 'KIT_BAD_VALUE')
        self.refused(lambda k: k['colours'].append({'key': 'colour_4', 'name': '', 'value': ''}),
                     'KIT_BAD_NAME')
        self.refused(lambda k: k['colours'].append({'key': 'colour_4', 'name': 'x' * 41,
                                                    'value': ''}), 'KIT_BAD_NAME')
        self.refused(lambda k: k['colours'].append({'key': 'colour_2', 'name': 'a', 'value': ''}),
                     'KIT_BAD_KEY')
        self.refused(lambda k: k['colours'].extend(
            [{'key': 'colour_%d' % n, 'name': 'a', 'value': ''} for n in range(4, 14)]),
            'KIT_TOO_MANY')
        self.refused(lambda k: k['colours'].extend(
            [{'key': 'colour_4', 'name': 'a', 'value': ''}] * 2), 'KIT_DUPLICATE_KEY')
        self.refused(lambda k: k.update(extra=1), 'KIT_BAD_SHAPE')
        self.refused(lambda k: k['colours'][0].update(shade=1), 'KIT_BAD_SHAPE')
        self.refused(lambda k: k['fonts'][0].update(value='asset:%d' % foreign.id), 'UNKNOWN_ASSET')
        self.refused(lambda k: k.update(logos={'logo': '999999', 'logo_secondary': ''}),
                     'UNKNOWN_ASSET')

    def test_a_missing_studio_file_is_named(self):
        kit = self.kit()
        kit['fonts'][0]['value'] = 'asset:999999'
        self.assertIn('Headlines', self.put_kit(kit).json()['message'])
        kit['fonts'][0]['value'] = ''
        kit['logos'] = {'logo': '', 'logo_secondary': '999999'}
        self.assertIn('second logo', self.put_kit(kit).json()['message'])

    def test_signed_out_and_strangers_are_refused(self):
        for url in (self.url('kit/'), self.eurl('kit/'), self.url('kit/apply/'),
                    self.eurl('kit/apply/')):
            method = 'post' if url.endswith('apply/') else 'get'
            res = self.send(method, url, {} if method == 'post' else None, auth={})
            self.assertEqual(res.status_code, 401, url)
            self.assertEqual(res.json()['code'], 'AUTH_REQUIRED', url)
            res = self.send(method, url, {} if method == 'post' else None, auth=self.other)
            self.assertEqual(res.status_code, 403, url)
        res = self.send('put', self.url('kit/'), {'kit': {}}, auth=self.other)
        self.assertEqual(res.status_code, 403)

    def test_a_kit_belongs_to_exactly_one_owner(self):
        for kwargs in ({}, {'tournament': self.tournament, 'event': self.event}):
            with self.assertRaises(ValueError):
                ProductionKit.objects.create(data={}, **kwargs)


class BuiltInFaceTests(Base):
    """A built in font the organiser names has to reach the overlay page, or it
    draws there as Times New Roman."""

    def setUp(self):
        super().setUp()
        self.overlay = self.upload()

    def state(self):
        return self.client.get('/overlay/%s/state/' % self.overlay.token).json()['data']

    def test_every_face_on_the_list_has_its_file(self):
        from django.contrib.staticfiles import finders
        from .production_kit import BUILTIN_FONTS
        for face in BUILTIN_FONTS:
            self.assertTrue(finders.find('overlay-fonts/%s' % face['file']), face['key'])

    def test_the_kit_answer_says_where_each_face_is(self):
        faces = self.send('get', self.url('kit/')).json()['data']['builtin_fonts']
        self.assertEqual(len(faces), 5)
        for face in faces:
            self.assertEqual(set(face), {'key', 'label', 'family', 'url'})
            self.assertTrue(face['url'].startswith('http://testserver/static/overlay-fonts/'))

    def test_a_face_named_anywhere_travels_to_the_page(self):
        self.with_values(font_primary='clash')
        self.overlay.looks = {'pieces': {'.name': {'font': 'monument'}},
                              'swap': {'fonts': {'bebas neue': 'barlow'}},
                              'kit': {'font_secondary': 'pixel'}}
        self.overlay.save(update_fields=['looks'])
        fonts = {f['key']: f for f in self.state()['fonts']}
        self.assertEqual(set(fonts), {'clash', 'monument', 'barlow', 'pixel'})
        self.assertEqual(set(fonts['clash']), {'key', 'family', 'url'})
        self.assertEqual(fonts['clash']['family'], 'VentFaceClash')
        self.assertIn('/static/overlay-fonts/', fonts['clash']['url'])
        page = self.client.get('/overlay/%s/' % self.overlay.token).content.decode()
        self.assertIn('data-fonts=', page)
        self.assertIn('VentFaceMonument', page)


class StudioStyleIsTheKitTests(Base):
    def set_style(self, session, style):
        return self.client.post(
            self.url('studio/sessions/%s/' % session['id']), {'style': style},
            content_type='application/json', **self.auth)

    def test_a_session_with_no_kit_answers_an_empty_style(self):
        self.assertEqual(self.session()['style'], {})

    def test_putting_a_style_writes_the_kit_and_keeps_added_entries(self):
        kit = self.kit()
        kit['colours'].append({'key': 'colour_4', 'name': 'Blue', 'value': '#0000FF'})
        self.put_kit(kit)
        session = self.session()
        res = self.set_style(session, {'primary': '#aa0000', 'font_primary': 'pixel',
                                       'logo': 'none'})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['session']['style'],
                         {'primary': '#AA0000', 'font_primary': 'pixel', 'logo': 'none'})
        kit = self.kit()
        self.assertEqual(kit['colours'][0]['value'], '#AA0000')
        self.assertEqual(kit['colours'][3]['value'], '#0000FF')
        self.assertEqual(kit['logos']['logo'], 'none')

    def test_a_style_replaces_the_fixed_entries_as_a_whole(self):
        session = self.session()
        self.set_style(session, {'primary': '#AA0000', 'text': '#FFFFFF'})
        self.set_style(session, {'text': '#000000'})
        kit = self.kit()
        self.assertEqual(kit['colours'][0]['value'], '')
        self.assertEqual(kit['colours'][2]['value'], '#000000')

    def test_a_kit_change_reaches_the_broadcast_and_the_next_one(self):
        first = self.session()
        self.with_values(primary='#123456')
        detail = self.client.post(self.url('studio/sessions/%s/' % first['id']), {},
                                  content_type='application/json', **self.auth)
        self.assertEqual(detail.json()['data']['session']['style'], {'primary': '#123456'})
        second = self.session()
        self.assertEqual(second['style'], {'primary': '#123456'})
        feed = self.client.get('/studio/%s/feed/' % second['token']).json()['data']
        self.assertEqual(feed['session']['style'], {'primary': '#123456'})
        self.assertEqual(BroadcastSession.objects.get(pk=second['id']).style, {})

    def test_the_feed_version_moves_when_the_kit_does(self):
        session = self.session()
        url = '/studio/%s/feed/' % session['token']
        before = self.client.get(url).json()['data']['version']
        self.with_values(primary='#123456')
        self.assertNotEqual(self.client.get(url).json()['data']['version'], before)


class SeedingTests(Base):
    def run_seed(self):
        migration = importlib.import_module(
            'vent_tournament.migrations.0098_prod725_looks_and_kit')
        migration.seed_kits(django_apps, None)
        return migration

    def test_each_kit_comes_from_the_newest_session_style(self):
        old = BroadcastSession.objects.create(tournament=self.tournament, token='a1',
                                              status='ended', style={'primary': '#111111'})
        BroadcastSession.objects.filter(pk=old.pk).update(
            started_at=timezone.now() - timedelta(days=2))
        BroadcastSession.objects.create(tournament=self.tournament, token='a2',
                                        style={'primary': '#222222', 'logo': 'none'})
        BroadcastSession.objects.create(event=self.event, token='a3', style={})
        migration = self.run_seed()
        kit = ProductionKit.objects.get()
        self.assertEqual(kit.tournament, self.tournament)
        self.assertEqual(kit.data['colours'][0]['value'], '#222222')
        self.assertEqual(kit.data['logos']['logo'], 'none')
        self.run_seed()
        self.assertEqual(ProductionKit.objects.count(), 1)
        BroadcastSession.objects.filter(token='a2').update(style={})
        migration.unseed_kits(django_apps, None)
        self.assertEqual(BroadcastSession.objects.get(token='a2').style,
                         {'primary': '#222222', 'logo': 'none'})


class ApplyTests(Base):
    def setUp(self):
        super().setUp()
        self.a = self.upload(name='a.html')
        self.b = self.upload(name='b.html')
        self.with_values(primary='#FF0000', font_primary='clash')

    def apply(self, body, auth=None):
        return self.send('post', self.url('kit/apply/'), body, auth=auth)

    def looks(self, overlay):
        overlay.refresh_from_db()
        return overlay.looks

    def set_looks(self, overlay, looks):
        overlay.looks = looks
        overlay.save(update_fields=['looks'])

    def test_to_all_clears_each_overlays_own_value(self):
        self.set_looks(self.a, {'kit': {'primary': '#00FF00', 'text': '#000000'}})
        res = self.apply({'keys': ['primary'], 'to': 'all'})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.looks(self.a), {'kit': {'text': '#000000'}})
        self.assertEqual(self.looks(self.b), {})
        data = res.json()['data']
        self.assertEqual([o['id'] for o in data['changed']], [self.a.id])

    def test_a_list_writes_the_kit_value_on_those_only(self):
        res = self.apply({'keys': ['primary', 'font_primary'], 'to': [self.b.id]})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.looks(self.a), {})
        self.assertEqual(self.looks(self.b),
                         {'kit': {'primary': '#FF0000', 'font_primary': 'clash'}})

    def test_a_swap_is_written_into_each_chosen_overlay(self):
        swap = {'colours': {'#ED1C24': 'kit:primary'}, 'fonts': {'Bebas Neue': 'kit:font_primary'}}
        res = self.apply({'keys': [], 'to': [self.a.id], 'swap': swap})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.looks(self.a)['swap'],
                         {'colours': {'#ed1c24': 'kit:primary'},
                          'fonts': {'bebas neue': 'kit:font_primary'}})
        self.assertEqual(self.looks(self.b), {})

    def test_nothing_is_changed_when_any_part_is_refused(self):
        for body, code, http in (
                ({'keys': ['primary'], 'to': [self.a.id, 999999]}, 'NOT_FOUND', 404),
                ({'keys': ['colour_9'], 'to': 'all'}, 'LOOKS_UNKNOWN_KIT_KEY', 400),
                ({'keys': ['primary'], 'to': 'some'}, 'VALIDATION_ERROR', 400),
                ({'keys': [], 'to': 'all'}, 'VALIDATION_ERROR', 400),
                ({'keys': ['primary'], 'to': [self.a.id],
                  'swap': {'colours': {'red': '#000000'}}}, 'LOOKS_BAD_SWAP', 400)):
            res = self.apply(body)
            self.assertEqual(res.status_code, http, (body, res.content[:300]))
            self.assertEqual(res.json()['code'], code, body)
            self.assertEqual(self.looks(self.a), {})

    def test_another_owners_overlay_is_never_applied_to(self):
        theirs = self.upload(event=True, name='e.html')
        res = self.apply({'keys': ['primary'], 'to': [theirs.id]})
        self.assertEqual(res.status_code, 404, res.content[:300])
        self.assertEqual(self.looks(theirs), {})

    def test_a_stranger_changes_nothing(self):
        self.assertEqual(self.apply({'keys': ['primary'], 'to': [self.a.id]},
                                    auth=self.other).status_code, 403)
        self.assertEqual(self.looks(self.a), {})


class CopiesTests(Base):
    def test_a_duplicate_carries_colours_and_built_in_fonts_but_no_asset(self):
        from .duplicate import duplicate
        font = self.asset()
        self.with_values(primary='#FF0000', font_primary='clash',
                         font_secondary='asset:%d' % font.id)
        copy = duplicate(self.tournament, self.organiser)
        data = ProductionKit.objects.get(tournament=copy).data
        self.assertEqual(data['colours'][0]['value'], '#FF0000')
        self.assertEqual(data['fonts'][0]['value'], 'clash')
        self.assertEqual(data['fonts'][1]['value'], '')

    def test_a_duplicate_of_a_tournament_without_a_kit_has_none(self):
        from .duplicate import duplicate
        duplicate(self.tournament, self.organiser)
        self.assertEqual(ProductionKit.objects.count(), 0)

    def test_a_rehearsal_copy_carries_looks_and_kit_pointing_at_its_own_assets(self):
        from .rehearsal import make
        font = self.asset()
        overlay = self.upload()
        overlay.looks = {'pieces': {'.name': {'font': 'asset:%d' % font.id}},
                         'kit': {'font_primary': 'asset:%d' % font.id}}
        overlay.save(update_fields=['looks'])
        self.with_values(font_primary='asset:%d' % font.id)
        made = make(self.tournament)
        copy = made['tournament']
        new_font = StudioAsset.objects.get(tournament=copy)
        new = TournamentOverlay.objects.get(tournament=copy)
        wanted = 'asset:%d' % new_font.id
        self.assertEqual(new.looks['pieces']['.name']['font'], wanted)
        self.assertEqual(new.looks['kit']['font_primary'], wanted)
        self.assertEqual(ProductionKit.objects.get(tournament=copy).data['fonts'][0]['value'],
                         wanted)

    def test_the_venue_copy_carries_the_kit(self):
        from .venue import _scope
        self.with_values(primary='#FF0000')
        models = [qs.model for qs in _scope(self.tournament)]
        self.assertIn(ProductionKit, models)


class RemovedKitEntryTests(Base):
    """An entry that leaves the kit leaves every overlay of that owner too."""

    def setUp(self):
        super().setUp()
        self.overlay = self.upload()
        kit = self.kit()
        kit['colours'].append({'key': 'colour_4', 'name': 'Blue', 'value': '#0000FF'})
        kit['fonts'].append({'key': 'font_3', 'name': 'Numbers', 'value': 'pixel'})
        self.assertEqual(self.put_kit(kit).status_code, 200)
        self.at = self.url('overlays/%d/looks/' % self.overlay.id)

    def without_added(self):
        kit = self.kit()
        kit['colours'] = kit['colours'][:3]
        kit['fonts'] = kit['fonts'][:2]
        return self.put_kit(kit)

    def set_up_looks(self):
        self.overlay.looks = {
            'pieces': {'.name': {'colour': 'kit:colour_4', 'font': 'kit:font_3', 'size': 30},
                       '.plate': {'fill': 'kit:colour_4'}},
            'swap': {'colours': {'#ed1c24': 'kit:colour_4', '#212225': 'kit:primary'},
                     'fonts': {'bebas neue': 'kit:font_3'}},
            'kit': {'colour_4': '#000000', 'font_3': 'clash', 'primary': '#111111'}}
        self.overlay.save(update_fields=['looks'])

    def test_the_answer_of_get_can_be_put_back(self):
        res = self.send('post', self.url('kit/apply/'),
                        {'keys': ['colour_4'], 'to': [self.overlay.id]})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.without_added().status_code, 200)
        got = self.send('get', self.at).json()['data']['looks']
        res = self.put_looks(self.at, got)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_only_the_property_that_named_it_is_dropped(self):
        self.set_up_looks()
        self.assertEqual(self.without_added().status_code, 200)
        self.overlay.refresh_from_db()
        self.assertEqual(self.overlay.looks, {
            'pieces': {'.name': {'size': 30}},
            'swap': {'colours': {'#212225': 'kit:primary'}},
            'kit': {'primary': '#111111'}})

    def test_another_owners_overlays_are_left_alone(self):
        theirs = self.upload(event=True, name='e.html')
        theirs.looks = {'pieces': {'.name': {'colour': 'kit:primary'}}}
        theirs.save(update_fields=['looks'])
        self.without_added()
        theirs.refresh_from_db()
        self.assertEqual(theirs.looks, {'pieces': {'.name': {'colour': 'kit:primary'}}})

    def test_the_kit_and_the_overlays_change_together_or_not_at_all(self):
        from unittest import mock
        self.set_up_looks()
        kit = self.kit()
        kit['colours'] = kit['colours'][:3]
        with mock.patch.object(TournamentOverlay, 'save', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.put_kit(kit)
        self.assertEqual(len(ProductionKit.objects.get().data['colours']), 4)


class KitLogoTests(Base):
    def setUp(self):
        super().setUp()
        self.overlay = self.upload()

    def set_logos(self, logo, second=''):
        kit = self.kit()
        kit['logos'] = {'logo': logo, 'logo_secondary': second}
        res = self.put_kit(kit)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def state(self):
        return self.client.get('/overlay/%s/state/' % self.overlay.token).json()['data']

    def test_the_state_and_the_page_carry_addresses(self):
        picture = self.asset(kind='image', name='crest')
        self.set_logos(str(picture.id), 'default')
        logos = self.state()['kit']['logos']
        self.assertEqual(logos['logo'], 'http://testserver' + picture.file.url)
        self.assertEqual(logos['logo_secondary'],
                         'https://v-ent.co/overlays/v-ent-logo-white.png')
        page = self.client.get('/overlay/%s/' % self.overlay.token).content.decode()
        self.assertIn(picture.file.url, page)
        self.assertIn('v-ent-logo-white.png', page)
        # The stored kit keeps the ids; the editor needs them.
        self.assertEqual(self.kit()['logos']['logo'], str(picture.id))

    def test_none_and_a_deleted_picture_are_empty(self):
        picture = self.asset(kind='image', name='crest')
        self.set_logos(str(picture.id), 'none')
        picture.delete()
        self.assertEqual(self.state()['kit']['logos'], {'logo': '', 'logo_secondary': ''})

    def test_a_piece_may_take_a_kit_logo(self):
        url = self.url('overlays/%d/looks/' % self.overlay.id)
        for value in ('kit:logo', 'kit:logo_secondary'):
            res = self.put_looks(url, {'pieces': {'img': {'picture': value}}})
            self.assertEqual(res.status_code, 200, res.content[:300])
            self.assertEqual(res.json()['data']['looks']['pieces']['img']['picture'], value)
        res = self.put_looks(url, {'pieces': {'img': {'picture': 'kit:primary'}}})
        self.assertEqual(res.json()['code'], 'LOOKS_BAD_PICTURE')

    def test_a_rehearsal_keeps_a_kit_logo_piece(self):
        from .rehearsal import make
        self.overlay.looks = {'pieces': {'img': {'picture': 'kit:logo'}}}
        self.overlay.save(update_fields=['looks'])
        copy = make(self.tournament)['tournament']
        self.assertEqual(TournamentOverlay.objects.get(tournament=copy).looks, self.overlay.looks)


class OneListTests(TestCase):
    def test_the_fixed_entries_are_the_studio_styles_roles(self):
        from . import overlay_style, production_kit
        self.assertEqual(tuple(k for k, _ in production_kit.FIXED['colours']), overlay_style.COLOURS)
        self.assertEqual(tuple(k for k, _ in production_kit.FIXED['fonts']), overlay_style.FONTS)
