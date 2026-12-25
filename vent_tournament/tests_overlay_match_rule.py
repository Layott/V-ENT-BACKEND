"""One vocabulary, one match rule, third place, and a page that keeps itself
current (production audit package P1, inbox 715 to 719).

What was wrong on 23 December 2026, each run on a real tournament: the upload
warned that names it fills were unknown; a wired list emptied the table; there
was no `?m=` pin; the third place match was called Final; and a replaced file
stayed on air until somebody pressed "Refresh cache".
"""
import json
import os
import re

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase
from rest_framework.test import APIClient

from . import design_binding, overlay_audit, overlay_vocabulary as vocabulary, stage_engine
from .models import (BracketMatch, StudioAsset, TournamentOverlay, TournamentStation)
from .tests import client_for, gen_bracket
from .tests_overlays import version_of
from .tests_stage_engine import add_stage, draw, field, play, play_out
from .views_overlays import BINDINGS_FOR_TOURNAMENT

MARKUP = ('<!doctype html><html><head></head><body><div id="a">'
          '<span class="who">NAME</span></div><ul class="rows">'
          '<li><b class="n">A</b></li><li><b class="n">B</b></li></ul></body></html>')


def resolve(path, data, row=None):
    """What `read()` in static/overlay-runtime.js does with a path."""
    parts = str(path).split('|')[0].strip().split('.')
    if parts[0] == 'on_air' and len(parts) > 1 and parts[1] in ('match', 'next'):
        parts = parts[1:]
    if parts == ['clock', 'text']:
        # worked out by the runtime from the broadcast's clock, so it ticks
        return data['clock']['seconds'] if 'clock' in data else KeyError
    if len(parts) == 1:
        root = data if row is None else row
    elif parts[0] == 'tournament':
        root, parts = data.get('tournament'), parts[1:]
    elif parts[0] == 'team':
        root, parts = (data.get('teams') or [None])[0], parts[1:]
    elif parts[0] == 'player':
        players = ((data.get('teams') or [{}])[0].get('players')) or [None]
        root, parts = players[0], parts[1:]
    elif parts[0] == 'asset':
        root, parts = data.get('asset'), parts[1:]
    elif parts[0] in ('match', 'next'):
        root = row if row is not None and isinstance(row.get(parts[0]), dict) else data
    else:
        root = data if row is None else row
    value = root
    for part in parts:
        if part.startswith('<') and part.endswith('>'):
            return value
        if isinstance(value, list):
            if not part.isdigit() or int(part) >= len(value):
                return KeyError
            value = value[int(part)]
            continue
        if not isinstance(value, dict) or part not in value:
            return KeyError
        value = value[part]
    return value


def rows_of(key, data):
    """The runtime's one list function: which rows a list name means."""
    teams = data.get('teams') or []
    if key == 'players':
        return (teams[0].get('players') if teams else []) or []
    if key == 'standings':
        return teams
    if key == 'slots':
        lineups = data.get('lineups') or []
        return (lineups[0].get('slots') if lineups else []) or []
    found = resolve(key, data) if '.' in key else data.get(key)
    return found if isinstance(found, list) else None


class Base(TestCase):
    def setUp(self):
        cache.clear()

    def ref(self, t):
        return t.slug or t.tournament_id

    def public(self, t, query=''):
        cache.clear()
        res = APIClient().get('/tournament/%s/overlay-feed/%s' % (self.ref(t), query))
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def session(self, t, organiser):
        res = client_for(organiser).post('/tournament/%s/studio/sessions/' % self.ref(t),
                                         {'name': 'Day 1'}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['session']

    def studio(self, session, query=''):
        cache.clear()
        return APIClient().get('/studio/%s/feed/%s' % (session['token'], query)).json()['data']

    def station(self, t, name, position):
        return TournamentStation.objects.create(
            tournament=t, name=name, slug=name.lower().replace(' ', '-'), position=position)

    def advance(self, stage, organiser):
        with transaction.atomic():
            stage_engine.advance(stage, organiser)

    def cup(self):
        """Groups, then a knockout with a third place match."""
        t, organiser, regs = field(8)
        groups = add_stage(t, 0, 'round_robin', advances=2, groups=2, label='Group league stage')
        knockout = add_stage(t, 1, 'single_elimination', label='Knockout stage',
                             settings={'third_place': True})
        draw(groups, organiser)
        return t, organiser, regs, groups, knockout

    def straight(self):
        """A drawn knockout of four with a third place match."""
        t, organiser, regs = field(4)
        stage = add_stage(t, 0, 'single_elimination', label='Knockout',
                          settings={'third_place': True})
        draw(stage, organiser)
        semis = list(stage.matches.filter(round_number=1).order_by('match_number'))
        final = stage.matches.get(round_number=2, match_number=1)
        third = stage.matches.get(round_number=2, match_number=2)
        return t, organiser, semis, final, third


class EveryNameResolvesTests(Base):
    def test_every_name_and_row_field_resolves_against_a_real_feed(self):
        t, organiser, regs, groups, knockout = self.cup()
        play_out(groups)
        self.advance(groups, organiser)
        knockout.refresh_from_db()
        for m in knockout.matches.filter(round_number=1):
            play(m, 2, 0)
        final = knockout.matches.get(round_number=2, match_number=1)
        third = knockout.matches.get(round_number=2, match_number=2)
        play(final, 3, 1)
        self.station(t, 'Station 1', 1)
        self.station(t, 'Station 2', 2)
        BracketMatch.objects.filter(pk__in=[final.pk, third.pk]).update(station='Station 1')
        again = groups.matches.filter(status='completed').first()
        BracketMatch.objects.filter(pk=again.pk).update(status='in_progress', station='Station 2')

        from vent_tournament.models import Sponsors
        t.sponsors.add(Sponsors.objects.create(name='Vocabulary Telecom', website='https://vt.example'))
        StudioAsset.objects.create(
            tournament=t, kind='image', name='Hero shot', slot='hero', team_tag='VOC',
            file=SimpleUploadedFile('hero.png', b'a picture', content_type='image/png'))
        from vent_cards.models import GameCard, Lineup, LineupSlot
        card = GameCard.objects.create(
            source='futbin', source_id='voc2', name='Vocabulary Striker', slug='voc_striker2',
            rating=91, position='ST', item_type='gold', club='Vocab FC', nation='Nigeria',
            image_url='https://cdn.futbin.com/img/players/1.png',
            frame_url='https://cdn.futbin.com/img/cards/tiny/gold.png')
        lineup = Lineup.objects.create(tournament=t, user=regs[0].user, formation='4-3-3')
        LineupSlot.objects.create(lineup=lineup, card=card, slot_index=9, position='ST')

        session = self.session(t, organiser)
        url = '/tournament/%s/studio/sessions/%s/' % (self.ref(t), session['id'])
        self.assertEqual(client_for(organiser).post(url + 'clock/', {'action': 'start', 'label': 'Half'},
                                                    format='json').status_code, 200)
        self.assertEqual(client_for(organiser).post(url + 'on-air/', {'match_id': final.id},
                                                    format='json').status_code, 200)
        self.assertEqual(client_for(organiser).post('/tournament/%s/studio/mvp/' % self.ref(t),
                                                    {'registration_id': regs[0].id, 'note': 'Six goals'},
                                                    format='json').status_code, 200)

        data = self.studio(session)
        missing = [n for n in vocabulary.names('tournament')
                   if resolve(n.replace('<n>', '0'), data) is KeyError]
        self.assertEqual(missing, [], 'names the feed does not send: %s' % missing)

        for entry in vocabulary.lists('tournament'):
            key = entry['key'].replace('<n>', '0')
            if 'lower_rounds' in key:       # the same rows as `rounds`, in a double elimination
                self.assertEqual(data['knockout']['lower_rounds'], [])
                continue
            if key == 'battle_royale.rows':     # resolved in tests_battle_royale
                self.assertEqual(data['battle_royale']['rows'], [])
                continue
            rows = rows_of(key, data)
            self.assertIsInstance(rows, list, key)
            self.assertTrue(rows, 'no rows for %s' % key)
            lost = [f for f in entry['fields']
                    if all(resolve(f, data, row=r) is KeyError for r in rows)]
            self.assertEqual(lost, [], '%s row fields the feed does not send: %s' % (key, lost))

        self.assertEqual(data['match']['match_id'], final.id)
        self.assertEqual(data['match_source'], 'on_air')
        self.assertEqual(data['next']['match_id'], third.id)
        self.assertEqual(data['knockout']['final']['match_id'], final.id)
        self.assertEqual(data['knockout']['third_place']['match_id'], third.id)
        self.assertIsNotNone(data['match']['home']['record']['points'])
        self.assertTrue(data['match']['home']['group_name'].startswith('Group '))

    def test_the_head_to_head_numbers_are_the_match_numbers(self):
        t, organiser, _regs, groups, knockout = self.cup()
        play_out(groups)
        self.advance(groups, organiser)
        data = self.public(t)
        pair = next(h for h in data['head_to_head'] if h['match_id'] == data['match']['match_id'])
        for side, i in (('home', 0), ('away', 1)):
            mine = data['match'][side]
            theirs = pair['sides'][i]
            for key in ('played', 'won', 'drawn', 'lost', 'goals_for', 'goals_against',
                        'goal_difference', 'points'):
                self.assertEqual(mine['record'][key], theirs['record'][key], key)
            self.assertEqual((mine['place'], mine['group_name']),
                             (theirs['place'], theirs['group_name']))


class UploadAuditTests(Base):
    def notes(self, markup):
        return ' '.join(n['text'] for n in overlay_audit.review(markup, BINDINGS_FOR_TOURNAMENT)
                        if n['code'] == 'unknown_names')

    def test_a_name_the_wiring_offers_is_never_reported(self):
        marks = ['match.home.name', 'on_air.match.home.name', 'clock.text',
                 'knockout.champion.name', 'knockout.places.3.name', 'groups.1.rows',
                 'knockout.rounds.0.matches', 'next.away.logo', 'on_air.next.round_label']
        markup = ''.join('<div data-vent="%s">x</div>' % m for m in marks)
        self.assertEqual(self.notes(markup), '')
        offered = ''.join('<div data-vent="%s">x</div>' % f['key']
                          for f in vocabulary.catalogue(places=4, groups=2, rounds=2))
        self.assertEqual(self.notes(offered), '')

    def test_a_path_the_feed_sends_is_not_reported(self):
        marks = ['knockout.places.0.place', 'knockout.places.1.tag', 'knockout.places.2.qualified',
                 'match.match_id', 'match.winner', 'next.match_id', 'last.status', 'on_air.match.winner',
                 'tournament.slug', 'knockout.stations.0.now.home.name']
        markup = ''.join('<div data-vent="%s">x</div>' % m for m in marks)
        self.assertEqual(self.notes(markup), '')

    def test_a_truly_unknown_name_is_still_reported(self):
        self.assertIn('match.banana', self.notes('<div data-vent="match.banana">x</div>'))


class PinTests(Base):
    def setUp(self):
        super().setUp()
        self.t, self.organiser, self.semis, self.final, self.third = self.straight()
        self.st = self.station(self.t, 'Station 1', 1)
        BracketMatch.objects.filter(pk=self.semis[1].pk).update(station='Station 1')

    def got(self, query):
        data = self.public(self.t, query)
        return (data['match'] or {}).get('match_id'), data['match_source'], data['match_note']

    def test_a_match_pin(self):
        for query in ('?m=%d' % self.final.id, '?M=%d' % self.final.id, '?m=final', '?m=FINAL'):
            self.assertEqual(self.got(query), (self.final.id, 'pin', ''), query)
        self.assertEqual(self.got('?m=third'), (self.third.id, 'pin', ''))

    def test_a_station_pin(self):
        for query in ('?station=station-1', '?Station=STATION%201'):
            self.assertEqual(self.got(query), (self.semis[1].id, 'station', ''), query)

    def test_the_last_result_stays_while_the_next_match_waits(self):
        last = lambda query='': (self.public(self.t, query)['last'] or {}).get('match_id')
        self.assertIsNone(last())
        play(self.semis[0], 2, 0)
        data = self.public(self.t)
        self.assertEqual((data['match']['match_id'], data['last']['match_id'], data['last']['status']),
                         (self.semis[1].id, self.semis[0].id, 'completed'))
        from .tests_overlay_vocabulary import resolve
        for f in vocabulary.catalogue(places=4, groups=2, rounds=2):
            if f['key'].startswith('last.'):
                self.assertIsNot(resolve(f['key'], data), KeyError, f['key'])
        # A pin is about its own match, a station about what was played there.
        self.assertIsNone(last('?m=%d' % self.semis[1].id))
        self.assertEqual(last('?m=%d' % self.semis[0].id), self.semis[0].id)
        self.assertIsNone(last('?station=station-1'))
        play(self.semis[1], 1, 0)
        self.assertEqual(last('?station=station-1'), self.semis[1].id)

    def test_a_station_shows_a_match_with_both_sides_before_one_without(self):
        """A run order given to round one only leaves the final at 0, which
        sorts first while neither side of it is known."""
        for order, match in enumerate(self.semis, start=1):
            BracketMatch.objects.filter(pk=match.pk).update(running_order=order)
        BracketMatch.objects.filter(tournament=self.t).update(station='Station 1')
        data = self.public(self.t, '?station=station-1')
        self.assertEqual(data['match']['match_id'], self.semis[0].id)
        self.assertEqual(data['next']['match_id'], self.semis[1].id)
        now_next = data['knockout']['stations'][0]['next']['match_id']
        self.assertEqual(now_next, self.semis[0].id)
        self.assertEqual(data['on_air']['match']['match_id'], self.semis[0].id)
        session = self.session(self.t, self.organiser)
        url = '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref(self.t), session['id'])
        res = client_for(self.organiser).post(url, {'station': self.st.slug}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(self.studio(session)['on_air']['match']['match_id'], self.semis[0].id)

    def test_a_pin_that_cannot_be_shown_says_why(self):
        self.assertEqual(self.got('?m=999999'), (None, '', 'No match 999999 in this tournament.'))
        self.assertEqual(self.got('?station=Stage%209'), (None, '', 'No station called Stage 9.'))
        # a digit character int() cannot read
        self.assertEqual(self.got('?m=%C2%B2'), (None, '', 'No match \u00b2 in this tournament.'))
        t, organiser, _regs, _groups, _knockout = self.cup()
        data = self.public(t, '?m=final')
        self.assertEqual((data['match'], data['match_note']), (None, 'The final is not drawn yet.'))

    def test_another_tournaments_match_is_not_found(self):
        _t, _o, _s, other_final, _third = self.straight()
        self.assertEqual(self.got('?m=%d' % other_final.id)[0], None)

    def test_the_studio_feed_reads_the_pin_too(self):
        session = self.session(self.t, self.organiser)
        data = self.studio(session, '?m=third')
        self.assertEqual((data['match']['match_id'], data['match_source']), (self.third.id, 'pin'))

    def test_a_pin_leaves_the_shared_answer_alone_and_moves_the_version(self):
        plain = self.public(self.t)
        pinned = self.public(self.t, '?m=third')
        self.assertNotEqual(plain['version'], pinned['version'])
        self.assertEqual(self.public(self.t)['version'], plain['version'])
        before = pinned['version']
        BracketMatch.objects.filter(pk=self.third.pk).update(score_p1=1)
        self.assertNotEqual(self.public(self.t, '?m=third')['version'], before)


class OrderTests(Base):
    def setUp(self):
        super().setUp()
        self.t, self.organiser, self.semis, self.final, self.third = self.straight()

    def got(self):
        data = self.public(self.t)
        return data['match']['match_id'], data['match_source']

    def test_the_order_with_no_pin(self):
        self.assertEqual(self.got(), (self.semis[0].id, 'next_up'))
        BracketMatch.objects.filter(pk=self.semis[1].pk).update(status='in_progress')
        self.assertEqual(self.got(), (self.semis[1].id, 'playing'))
        session = self.session(self.t, self.organiser)
        url = '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref(self.t), session['id'])
        client_for(self.organiser).post(url, {'match_id': self.semis[0].id}, format='json')
        self.assertEqual(self.got(), (self.semis[0].id, 'on_air'))
        data = self.studio(session)
        self.assertEqual((data['match']['match_id'], data['match_source']),
                         (self.semis[0].id, 'on_air'))

    def test_all_played_is_the_last_one(self):
        for m in self.semis:
            play(m, 2, 0)
        play(self.final, 2, 1)
        play(self.third, 1, 0)
        self.assertEqual(self.got(), (self.third.id, 'last'))

    def test_no_matches_at_all(self):
        t, _organiser, _regs = field(4)
        data = self.public(t)
        self.assertEqual((data['match'], data['next'], data['match_source'], data['match_note']),
                         (None, None, '', ''))


class ThirdPlaceTests(Base):
    def test_third_place_is_flagged_and_labelled_everywhere_and_the_final_is_not(self):
        t, organiser, semis, final, third = self.straight()
        self.station(t, 'Station 1', 1)
        for m in semis:
            play(m, 2, 0)
        BracketMatch.objects.filter(pk=third.pk).update(station='Station 1', status='in_progress')
        session = self.session(t, organiser)
        url = '/tournament/%s/studio/sessions/%s/on-air/' % (self.ref(t), session['id'])
        client_for(organiser).post(url, {'match_id': third.id}, format='json')
        data = self.studio(session)

        for shape in (data['match'], data['on_air']['match'], data['knockout']['third_place'],
                      data['knockout']['stations'][0]['now']):
            self.assertEqual((shape['match_id'], shape['is_third_place'], shape['round_label']),
                             (third.id, True, 'Third place'))
        last = data['knockout']['rounds'][-1]
        self.assertEqual([(m['match_id'], m['is_third_place'], m['round_label'], m['half'])
                          for m in last['matches']],
                         [(final.id, False, 'Final', None), (third.id, True, 'Third place', None)])
        self.assertEqual((data['knockout']['final']['round_label'],
                          data['knockout']['final']['is_third_place']), ('Final', False))
        marked = [m['match_id'] for s in data['bracket'] for r in s['rounds']
                  for m in r['matches'] if m['is_third_place']]
        self.assertEqual(marked, [third.id])

        play(third, 1, 0)
        results = self.public(t)['knockout']['results_today']
        self.assertEqual({(r['match_id'], r['is_third_place']) for r in results
                          if r['match_id'] in (third.id, semis[0].id)},
                         {(third.id, True), (semis[0].id, False)})

    def test_a_knockout_after_longer_groups_still_calls_its_final_the_final(self):
        t, organiser, _regs, groups, knockout = self.cup()
        play_out(groups)
        self.advance(groups, organiser)
        data = self.public(t, '?m=final')
        self.assertEqual((data['match']['round_label'], data['match']['stage_label']),
                         ('Final', 'Knockout stage'))
        first = groups.matches.order_by('round_number', 'match_number').first()
        data = self.public(t, '?m=%d' % first.id)
        self.assertEqual((data['match']['round_label'], data['match']['group_name']),
                         ('Round 1', 'Group A'))

    def test_the_block_is_null_before_the_draw(self):
        t, _organiser, _regs, _groups, _knockout = self.cup()
        block = self.public(t)['knockout']
        self.assertEqual((block['final'], block['third_place']), (None, None))


class OverlayBase(Base):
    def setUp(self):
        super().setUp()
        self.t, self.organiser, _semis, _final, _third = self.straight()
        res = client_for(self.organiser).post(
            '/tournament/%s/overlays/' % self.ref(self.t),
            {'file': SimpleUploadedFile('a.html', MARKUP.encode('utf-8'), content_type='text/html')},
            format='multipart')
        self.assertEqual(res.status_code, 201, res.content[:300])
        self.overlay = TournamentOverlay.objects.get(tournament=self.t)
        self.base = '/tournament/%s/overlays/%d/' % (self.ref(self.t), self.overlay.id)

    def elements(self):
        res = client_for(self.organiser).get(self.base + 'elements/')
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']


class CatalogueTests(OverlayBase):
    def test_a_legacy_saved_wiring_comes_back_canonical(self):
        data = self.elements()
        name = next(e for e in data['elements'] if e['sample'] == 'NAME')['selector']
        rows = next(e for e in data['elements'] if e['kind'] == 'repeat')
        cell = rows['row_fields'][0]['selector']
        self.overlay.bindings = [
            {'selector': name, 'kind': 'text', 'field': 'on_air.match.home.name', 'delay_ms': 0},
            {'selector': rows['selector'], 'kind': 'repeat', 'field': 'standings', 'limit': 2,
             'row_fields': [{'selector': cell, 'kind': 'text', 'field': 'points'}]}]
        self.overlay.save()
        got = self.elements()['bindings']
        self.assertEqual(got[0]['field'], 'match.home.name')
        self.assertEqual(got[1]['row_fields'], [])  # no `points` on a row of the table
        res = client_for(self.organiser).post(self.base + 'bindings/', {'version': version_of(client_for(self.organiser), self.base),
                'bindings': [
            {'selector': name, 'kind': 'text', 'field': 'on_air.next.away.name'}]}, format='json')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(res.json()['data']['bindings'][0]['field'], 'next.away.name')

    def test_a_cell_is_never_offered_a_list_of_its_own(self):
        """`rows` of a group and `matches` of a round are lists: a cell wired
        to one would print [object Object]."""
        t, organiser, _regs, _groups, _knockout = self.cup()
        for key, inner in (('groups', 'rows'), ('knockout.rounds', 'matches')):
            self.assertNotIn(inner, vocabulary.row_fields(key))
            self.assertNotIn(inner, vocabulary.row_field_labels(key))
            prompt = {row[0]: row[2] for row in vocabulary.prompt_repeats('tournament')}
            self.assertIn(inner, prompt[key])

    def test_every_list_and_row_field_has_a_label(self):
        data = self.elements()
        lists = [f['key'] for f in data['fields'] if f['kind'] == 'list']
        self.assertTrue(lists)
        for key in lists:
            self.assertEqual(sorted(data['row_fields'][key]),
                             sorted(data['row_field_labels'][key]), key)
            self.assertTrue(all(data['row_field_labels'][key].values()), key)

    def test_the_lists_are_this_tournaments_own(self):
        t, organiser, _regs, _groups, _knockout = self.cup()
        labels = {f['key']: f['label'] for f in design_binding.catalogue_for(t)}
        self.assertEqual(labels['groups.0.rows'], 'Group A table, one row each')
        self.assertEqual(labels['groups.1.rows'], 'Group B table, one row each')
        self.assertNotIn('groups.2.rows', labels)
        self.assertEqual(labels['knockout.rounds.0.matches'], 'Semi-finals, one match each')
        self.assertEqual(labels['knockout.rounds.1.matches'], 'Final, one match each')
        self.assertIn('knockout.places.7.name', labels)


class StampTests(OverlayBase):
    def stamp(self):
        return APIClient().get('/overlay/%s/state/' % self.overlay.token).json()['data']['stamp']

    def page(self, query=''):
        return APIClient().get('/overlay/%s/%s' % (self.overlay.token, query)).content.decode()

    def test_the_page_carries_the_stamp_it_was_served_with(self):
        first = self.stamp()
        self.assertTrue(first)
        self.assertIn('data-stamp="%s"' % first, self.page())
        self.assertEqual(self.stamp(), first)

    def test_it_moves_when_the_file_changes_on_disk(self):
        first = self.stamp()
        path = self.overlay.file.path
        with open(path, 'ab') as handle:
            handle.write(b'<!-- swapped by shell -->')
        self.assertNotEqual(self.stamp(), first)
        second = self.stamp()
        os.utime(path, (1, 1))
        self.assertNotEqual(self.stamp(), second)

    def test_it_moves_with_wiring_and_position_and_not_with_play(self):
        first = self.stamp()
        client_for(self.organiser).post(self.base + 'animation/', {'action': 'play'}, format='json')
        self.assertEqual(self.stamp(), first)
        name = next(e for e in self.elements()['elements'] if e['sample'] == 'NAME')['selector']
        client_for(self.organiser).post(self.base + 'bindings/', {'version': version_of(client_for(self.organiser), self.base),
                'bindings': [
            {'selector': name, 'kind': 'text', 'field': 'match.home.name'}]}, format='json')
        second = self.stamp()
        self.assertNotEqual(second, first)
        self.overlay.refresh_from_db()
        self.overlay.options = {'position': 'top_left'}
        self.overlay.save()
        self.assertNotEqual(self.stamp(), second)

    def test_s_off_is_read_case_blind(self):
        session = self.session(self.t, self.organiser)
        self.assertNotIn('/studio/%s/feed/' % session['token'], self.page('?S=OFF'))
        self.assertIn('/studio/%s/feed/' % session['token'], self.page())


class VersionTests(Base):
    """A page on air redraws only when the feed's `version` moves."""

    def test_a_renamed_player_moves_the_version(self):
        t, organiser, regs, groups, knockout = self.cup()
        before = self.public(t)
        # Somebody the match on this link does not name: that one has a stamp of its own.
        shown = json.dumps([before.get('match'), before.get('next')])
        user = next(r.user for r in regs if (r.user.full_name or r.user.username) not in shown)
        type(user).objects.filter(pk=user.pk).update(full_name='Renamed Off Air')
        after = self.public(t)
        self.assertIn('Renamed Off Air', [team['name'] for team in after['teams']])
        self.assertNotEqual(after['version'], before['version'])
        self.assertEqual(self.public(t)['version'], after['version'])
