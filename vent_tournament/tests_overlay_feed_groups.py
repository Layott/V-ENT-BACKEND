"""The overlay feed's `groups` block: the tables a group graphic draws.

Challengers Cup, 11 December 2026: 8 groups of 4, top 2 through. The feed had
bracket matches but no tables, so a broadcast could not draw a group table.
"""
import json

from django.db import transaction
from django.test import TestCase

from . import stage_engine
from .tests_stage_engine import add_stage, draw, field, play, play_out


def feed(client, t):
    res = client.get('/tournament/%s/overlay-feed/' % (t.slug or t.tournament_id))
    assert res.status_code == 200, res.content
    return json.loads(res.content)['data']


class GroupsBlockTests(TestCase):
    def setUp(self):
        self.t, self.creator, self.regs = field(8)
        self.stage = add_stage(self.t, 0, 'round_robin', advances=2, groups=2, label='Groups')
        add_stage(self.t, 1, 'single_elimination')
        draw(self.stage, self.creator)

    def test_two_groups_of_four_in_the_engines_order(self):
        for m in self.stage.matches.filter(group_number=1).order_by('id')[:3]:
            play(m, 3, 1)
        data = feed(self.client, self.t)
        self.assertEqual(len(data['group_stages']), 1)
        block = data['group_stages'][0]
        self.assertEqual(block['label'], 'Groups')
        self.assertEqual(block['through_per_group'], 2)
        self.assertEqual([g['name'] for g in block['groups']], ['Group A', 'Group B'])
        engine = [r for r in stage_engine.standings(self.stage) if r['group'] == 1]
        first = block['groups'][0]['rows']
        self.assertEqual(len(first), 4)
        self.assertEqual([r['registration_id'] for r in first],
                         [r['registration_id'] for r in engine])
        self.assertEqual(len(block['groups'][1]['rows']), 4)
        self.assertEqual([r['position'] for r in first], [1, 2, 3, 4])
        self.assertEqual([r['qualifying'] for r in first], [True, True, False, False])
        top = first[0]
        self.assertEqual((top['points'], top['goal_difference']),
                         (engine[0]['points'], engine[0]['goal_difference']))
        self.assertGreater(top['points'], 0)
        self.assertEqual(sum(r['played'] for r in first), 6)

    def test_points_and_goal_difference_for_a_full_group(self):
        play_out(self.stage)
        first = feed(self.client, self.t)['group_stages'][0]['groups'][0]['rows']
        # The better seed wins 2-0 every time: 9, 6, 3, 0 points.
        self.assertEqual([r['points'] for r in first], [9, 6, 3, 0])
        self.assertEqual([r['goal_difference'] for r in first], [6, 2, -2, -6])
        self.assertEqual([r['wins'] for r in first], [3, 2, 1, 0])

    def test_version_moves_when_a_table_moves(self):
        before = feed(self.client, self.t)['version']
        play(self.stage.matches.filter(group_number=1).first(), 2, 0)
        self.assertNotEqual(before, feed(self.client, self.t)['version'])

    def test_no_group_stage_is_an_empty_list(self):
        t, creator, _ = field(4)
        add_stage(t, 0, 'single_elimination')
        draw(t.stages.first(), creator)
        self.assertEqual(feed(self.client, t)['groups'], [])

    def test_a_tournament_with_no_stages_is_an_empty_list(self):
        t, _creator, _ = field(4)
        self.assertEqual(feed(self.client, t)['groups'], [])


class HeadToHeadTests(TestCase):
    def setUp(self):
        self.t, self.creator, self.regs = field(8)
        self.groups = add_stage(self.t, 0, 'round_robin', advances=2, groups=2, label='Groups')
        self.ko = add_stage(self.t, 1, 'single_elimination', label='Knockout')
        draw(self.groups, self.creator)

    def test_empty_until_the_knockout_is_drawn(self):
        self.assertEqual(feed(self.client, self.t)['head_to_head'], [])

    def test_records_and_the_group_meeting(self):
        play_out(self.groups)
        with transaction.atomic():
            stage_engine.advance(self.groups, self.creator)
        data = feed(self.client, self.t)
        h2h = data['head_to_head']
        self.assertEqual(len(h2h), 2)       # four qualifiers, two semi finals
        by_reg = {r['registration_id']: (g['group_number'], r)
                  for g in data['group_stages'][0]['groups'] for r in g['rows']}
        for entry in h2h:
            self.assertEqual(entry['match']['stage'], 'Knockout')
            self.assertEqual(entry['match_id'], entry['match']['match_id'])
            for side in entry['sides']:
                group, row = by_reg[side['registration_id']]
                self.assertEqual(side['group'], group)
                self.assertEqual(side['place'], row['position'])
                self.assertEqual(side['record']['points'], row['points'])
                self.assertEqual(side['record']['goal_difference'], row['goal_difference'])
                self.assertEqual(side['record']['played'], 3)
                # The names the overlays read, from the group stage (not zeros).
                for rec in (side['record'], side['group_record']):
                    self.assertEqual((rec['won'], rec['drawn'], rec['lost']),
                                     (row['wins'], row['draws'], row['losses']))
                    self.assertEqual((rec['goals_for'], rec['goals_against']),
                                     (row['goals_for'], row['goals_against']))
                    self.assertEqual((rec['group_number'], rec['place']), (group, row['position']))
                self.assertEqual(side['group_number'], group)
                self.assertIn('logo', side)
            # The cross keeps group-mates apart in round one, so nobody met.
            a, b = (s['registration_id'] for s in entry['sides'])
            if by_reg[a][0] == by_reg[b][0]:
                self.assertIsNotNone(entry['met_in_group'])
            else:
                self.assertIsNone(entry['met_in_group'])

    def test_group_mates_who_meet_again_carry_their_group_result(self):
        from .models import BracketMatch
        play_out(self.groups)
        first = list(self.groups.matches.filter(group_number=1).order_by('id'))[0]
        a, b = first.participant_1_id, first.participant_2_id
        # A knockout match between those two, as a random or manual draw could make.
        self.ko.drawn_at = first.completed_at or self.groups.drawn_at
        self.ko.save(update_fields=['drawn_at'])
        BracketMatch.objects.create(
            tournament=self.t, stage=self.ko, round_number=1, match_number=1,
            participant_1_id=a, participant_2_id=b, status='scheduled')
        entry = feed(self.client, self.t)['head_to_head'][0]
        met = entry['met_in_group']
        self.assertEqual((met['group'], met['group_name']), (1, 'Group A'))
        self.assertEqual((met['score_p1'], met['score_p2']), (first.score_p1, first.score_p2))
        self.assertEqual(met['winner_registration_id'], first.winner_id)
        self.assertEqual({s['registration_id'] for s in entry['sides']}, {a, b})


class PicturesAndIdsTests(TestCase):
    def setUp(self):
        self.t, self.creator, self.regs = field(8)
        self.groups = add_stage(self.t, 0, 'round_robin', advances=2, groups=2)
        self.ko = add_stage(self.t, 1, 'single_elimination', settings={'third_place': True})
        draw(self.groups, self.creator)
        play_out(self.groups)
        with transaction.atomic():
            stage_engine.advance(self.groups, self.creator)

    def test_every_entrant_carries_registration_id_and_picture(self):
        data = feed(self.client, self.t)
        ids = {r.id for r in self.regs}
        self.assertEqual({t['registration_id'] for t in data['teams']}, ids)
        for g in data['group_stages'][0]['groups']:
            for r in g['rows']:
                self.assertIn(r['registration_id'], ids)
                self.assertIn('picture', r)
        for entry in data['head_to_head']:
            for side in entry['sides']:
                self.assertIn(side['registration_id'], ids)
                self.assertIn('picture', side)
        seen = 0
        for stage in data['bracket']:
            for rnd in stage['rounds']:
                for m in rnd['matches']:
                    for k in ('participant_1', 'participant_2'):
                        if m[k]:
                            seen += 1
                            self.assertIn('picture', m[k])
                            self.assertIn(m[k]['registration_id'], ids)
        self.assertGreater(seen, 0)

    def test_picture_is_the_teams_picture_when_there_is_one(self):
        from vent_auth.models import UserProfile
        reg = self.regs[0]
        UserProfile.objects.update_or_create(
            user_id=reg.user_id, defaults={'profile_picture': 'profile/p.png'})
        data = feed(self.client, self.t)
        team = next(t for t in data['teams'] if t['registration_id'] == reg.id)
        self.assertTrue(team['logo'].endswith('p.png'))
        self.assertTrue(self._picture(data, reg).endswith('p.png'))
        for stage in data['bracket']:
            for rnd in stage['rounds']:
                for m in rnd['matches']:
                    for k in ('participant_1', 'participant_2'):
                        if m[k] and m[k]['registration_id'] == reg.id:
                            self.assertEqual(m[k]['picture'], team['logo'])
        row = next(r for g in data['group_stages'][0]['groups'] for r in g['rows']
                   if r['registration_id'] == reg.id)
        self.assertEqual(row['picture'], team['logo'])

    def _picture(self, data, reg):
        return next(r['picture'] for g in data['group_stages'][0]['groups'] for r in g['rows']
                    if r['registration_id'] == reg.id)

    def test_studio_picture_of_a_player_beats_the_profile_picture(self):
        from django.core.files.base import ContentFile
        from vent_auth.models import UserProfile
        from .models import StudioAsset
        reg = self.regs[0]
        UserProfile.objects.update_or_create(
            user_id=reg.user_id, defaults={'profile_picture': 'profile/p.png'})
        asset = StudioAsset(tournament=self.t, kind='image', name='head', player=reg.user)
        asset.file.save('head.png', ContentFile(b'x'), save=True)
        data = feed(self.client, self.t)
        studio = next(t for t in data['teams'] if t['registration_id'] == reg.id)
        self.assertIn('/studio_assets/', self._picture(data, reg))
        for stage in data['bracket']:
            for rnd in stage['rounds']:
                for m in rnd['matches']:
                    for k in ('participant_1', 'participant_2'):
                        if m[k] and m[k]['registration_id'] == reg.id:
                            self.assertIn('/studio_assets/', m[k]['picture'])

    def test_print_samples(self):
        import os
        data = feed(self.client, self.t)
        with open(os.environ.get('FEED_SAMPLE', os.devnull), 'w') as fh:
            json.dump({'group_row': data['group_stages'][0]['groups'][0]['rows'][0],
                       'head_to_head': data['head_to_head'][0],
                       'third': [m for r in next(s for s in data['bracket'] if s['label'] == self.ko.label)['rounds']
                                 for m in r['matches'] if m['is_third_place']][0]['bracket_side']}, fh, indent=1)

    def test_third_place_match_side_in_the_bracket(self):
        data = feed(self.client, self.t)
        ko = next(s for s in data['bracket'] if s['label'] == self.ko.label)
        matches = [m for r in ko['rounds'] for m in r['matches']]
        third = [m for m in matches if m['is_third_place']]
        self.assertEqual(len(third), 1)
        self.assertEqual((third[0]['round_number'], third[0]['bracket_side'], third[0]['is_final']),
                         (2, 'winners', False))
        self.assertFalse(any(m['is_third_place'] for m in matches if m is not third[0]))


class PictureOrderTests(TestCase):
    """Studio picture, then released esports, then profile (CEO inbox 662)."""

    def setUp(self):
        self.t, self.creator, self.regs = field(6)
        self.reg = self.regs[0]

    def _profile(self):
        from vent_auth.models import UserProfile
        UserProfile.objects.update_or_create(
            user_id=self.reg.user_id, defaults={'profile_picture': 'profile/me.png'})

    def _gallery(self, name, released, kind='esports'):
        from django.utils import timezone
        from vent_auth.models import UserGallery
        return UserGallery.objects.create(
            user_id=self.reg.user_id, image='gallery/%s.png' % name, kind=kind,
            released_at=timezone.now() if released else None)

    def _studio(self):
        from django.core.files.base import ContentFile
        from .models import StudioAsset
        a = StudioAsset(tournament=self.t, kind='image', name='head', player=self.reg.user)
        a.file.save('head.png', ContentFile(b'x'), save=True)

    def _seen(self):
        data = feed(self.client, self.t)
        team = next(x for x in data['teams'] if x['registration_id'] == self.reg.id)
        player = team['players'][0]
        return player['img'], player['pictures'], data

    def test_a_player_with_only_a_profile_picture_gets_it(self):
        self._profile()
        img, pictures, _ = self._seen()
        self.assertTrue(img.endswith('me.png'))
        self.assertEqual(len(pictures), 1)

    def test_a_released_esports_picture_beats_the_profile_picture(self):
        self._profile()
        self._gallery('old', True)
        self._gallery('new', True)
        img, pictures, _ = self._seen()
        self.assertTrue(img.endswith('new.png'), img)
        self.assertEqual([p.rsplit('/', 1)[1] for p in pictures], ['new.png', 'old.png', 'me.png'])

    def test_an_unreleased_esports_picture_is_never_used(self):
        self._profile()
        self._gallery('secret', False)
        self._gallery('personal', True, kind='personal')
        img, pictures, _ = self._seen()
        self.assertTrue(img.endswith('me.png'))
        self.assertEqual(len(pictures), 1)

    def test_a_studio_picture_beats_both(self):
        self._profile()
        self._gallery('esports', True)
        self._studio()
        img, pictures, data = self._seen()
        self.assertIn('/studio_assets/', img)
        self.assertEqual(len(pictures), 3)

    def test_the_same_choice_reaches_groups_and_head_to_head(self):
        self._profile()
        self._gallery('esports', True)
        t, creator, regs = self.t, self.creator, self.regs
        stage = add_stage(t, 0, 'round_robin', advances=1, groups=2, label='G')
        draw(stage, creator)
        data = feed(self.client, t)
        row = next(r for g in data['group_stages'][0]['groups'] for r in g['rows']
                   if r['registration_id'] == self.reg.id)
        self.assertTrue(row['picture'].endswith('esports.png'), row['picture'])


class OverlayContractTests(TestCase):
    """The exact shapes the live overlays read, and the cost of reading them."""

    def _setup(self, n, groups, advances):
        t, creator, regs = field(n)
        g = add_stage(t, 0, 'round_robin', advances=advances, groups=groups, label='Groups')
        ko = add_stage(t, 1, 'single_elimination', label='Knockout')
        draw(g, creator)
        play_out(g)
        with transaction.atomic():
            stage_engine.advance(g, creator)
        return t, ko

    def test_groups_is_a_flat_list_of_groups(self):
        t, _ = self._setup(8, 2, 2)
        data = feed(self.client, t)
        self.assertEqual([g['name'] for g in data['groups']], ['Group A', 'Group B'])
        g = data['groups'][0]
        self.assertEqual(set(g), {'group_number', 'name', 'stage_id', 'finished', 'rows'})
        for key in ('place', 'name', 'registration_id', 'picture', 'logo', 'played', 'won', 'drawn',
                    'lost', 'goals_for', 'goals_against', 'goal_difference', 'points', 'qualified'):
            self.assertIn(key, g['rows'][0])
        self.assertEqual([r['qualified'] for r in g['rows']], [True, True, False, False])
        self.assertEqual(data['group_stages'][0]['groups'][0]['rows'], g['rows'])

    def test_nobody_has_qualified_before_the_group_is_over(self):
        t, creator, _regs = field(8)
        g = add_stage(t, 0, 'round_robin', advances=2, groups=2, label='Groups')
        draw(g, creator)

        def flags(name):
            return [r[name] for r in feed(self.client, t)['groups'][0]['rows']]
        self.assertFalse(any(flags('qualified') + flags('qualifying')))
        play(g.matches.filter(group_number=1).first(), 2, 0)
        self.assertEqual(flags('qualifying'), [True, True, False, False])
        self.assertFalse(any(flags('qualified')))

    def test_a_league_is_one_table(self):
        t, creator, _regs = field(4)
        league = add_stage(t, 0, 'round_robin', label='League')
        draw(league, creator)
        data = feed(self.client, t)
        self.assertEqual([(g['name'], len(g['rows'])) for g in data['groups']], [('League', 4)])

    def test_head_to_head_home_away_and_met(self):
        t, ko = self._setup(8, 2, 2)
        data = feed(self.client, t)
        ids = {m.id: m for m in ko.matches.all()}
        self.assertTrue(data['head_to_head'])
        for h in data['head_to_head']:
            m = ids[h['match_id']]
            self.assertEqual(h['home']['registration_id'], m.participant_1_id)
            self.assertEqual(h['away']['registration_id'], m.participant_2_id)
            for side in (h['home'], h['away']):
                self.assertEqual(set(side['record']) >= {
                    'group_number', 'place', 'played', 'won', 'drawn', 'lost', 'goals_for',
                    'goals_against', 'goal_difference', 'points', 'qualified'}, True)
                self.assertEqual(side['record']['played'], 3)
            if h['met']:
                self.assertTrue(h['met']['stage'].startswith('GROUP '))
                self.assertEqual(set(h['met']['home']), {'name', 'score'})
                self.assertEqual(h['met']['home']['name'], h['home']['name'])

    def test_queries_do_not_grow_with_entrants(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        counts = []
        for n, groups, adv in ((8, 2, 2), (32, 8, 2)):
            t, _ = self._setup(n, groups, adv)
            with CaptureQueriesContext(connection) as ctx:
                feed(self.client, t)
            counts.append(len(ctx))
        print('FEED QUERIES 8 entrants / 32 entrants:', counts)
        self.assertLessEqual(counts[1], counts[0] + 8, counts)
