"""Brackets 720, runner B: each test asserts the right behaviour, so it fails
while the suspected fault exists."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from .models import TournamentStage
from .tests import client_for, make_user, register
from .tests_stage_engine import add_stage, draw, field


def url(t, tail):
    return '/tournament/%s/%s' % (t.slug or t.tournament_id, tail)


def who(t):
    c = client_for(t.tournament_creator)
    c.raise_request_exception = False
    return c


def body_of(res):
    try:
        data = res.json()
    except Exception:
        return '(not json)'
    return {k: data.get(k) for k in ('code', 'field', 'message', 'detail', 'stage_index')
            if data.get(k) is not None}


def line(source, target, place_to=2, place_from=1, order=0):
    return {'source': source, 'target': target, 'group': None, 'place_from': place_from,
            'place_to': place_to, 'side': 'any', 'carry_points': False,
            'fire': 'after_preview', 'order': order}


class K3(TestCase):
    def test_k3_a_one_format_stage_only_format_draws_or_is_refused_in_words(self):
        for key in ('custom_bracket', 'challenge_ladder', 'league_phase', 'bracket_groups'):
            with self.subTest(key):
                t, creator, regs = field(4, bracket_type=key)
                res = who(t).post(url(t, 'generate-bracket/'), {}, format='json')
                t.refresh_from_db()
                matches = t.bracket_matches.count()
                seen = 'http %s %s, status %s, matches %s' % (
                    res.status_code, body_of(res), t.status, matches)
                print('K3', key, seen)
                self.assertLess(res.status_code, 500, seen)
                if res.status_code < 300:
                    self.assertGreater(matches, 0, seen)


class K4(TestCase):
    def test_k4_the_planner_default_challenge_ladder_saves(self):
        t, creator, regs = field(4)
        # What StagesPanel defaultSettings('challenge_ladder') sends untouched.
        settings = {'best_of': 1, 'draws': 'allowed', 'check_in_minutes': 0, 'room_host': 'p1',
                    'room_settings': '', 'reach': 3, 'shape': 'ladder'}
        res = who(t).put(url(t, 'stages/set/'), {
            'stages': [{'format': 'challenge_ladder', 'advances': 0, 'groups': 0,
                        'settings': settings}], 'progressions': []}, format='json')
        print('K4', res.status_code, body_of(res))
        self.assertEqual(res.status_code, 200, body_of(res))


class K18(TestCase):
    def test_k18_a_vote_won_by_custom_bracket_leaves_the_stages_readable(self):
        t, creator, regs = field(4)
        res = who(t).put(url(t, 'stages/set/'), {
            'stages': [{'format': 'undecided', 'label': 'Main',
                        'settings': {'decide_by': 'vote',
                                     'options': ['custom_bracket', 'round_robin']}}],
            'progressions': []}, format='json')
        print('K18 save', res.status_code, body_of(res))
        # Offering it is refused now; the stage below is one saved before that.
        self.assertEqual((res.status_code, res.data['code']), (400, 'FORMAT_NEEDS_SETTINGS'))
        stage = TournamentStage.objects.create(
            tournament=t, order=0, label='Main', format='undecided',
            settings={'decide_by': 'vote', 'options': ['custom_bracket', 'round_robin'],
                      'bands': [], 'apply': 'auto'})
        voter = client_for(regs[0].user).post(
            url(t, 'stages/%s/format/vote/' % stage.id), {'format': 'custom_bracket'}, format='json')
        print('K18 vote', voter.status_code, body_of(voter))
        self.assertEqual(voter.status_code, 200)
        t.registration_closes_at = timezone.now() - timedelta(minutes=1)
        t.save(update_fields=['registration_closes_at'])
        for tail in ('stages/', 'stages/%s/format/' % stage.id):
            with self.subTest(tail):
                anon = who(t)
                anon.credentials()
                res = anon.get(url(t, tail))
                print('K18 read', tail, res.status_code, body_of(res))
                if res.status_code >= 500 and getattr(res, 'exc_info', None):
                    print('K18 raised', repr(res.exc_info[1]))
                self.assertEqual(res.status_code, 200)


class K19(TestCase):
    def reformat(self, was, becomes, settings):
        t, creator, regs = field(8)
        stage = add_stage(t, 0, was, settings=settings)
        draw(stage, creator)
        before = dict(TournamentStage.objects.get(pk=stage.pk).settings)
        # Exactly what StagesPanel reformatBody sends for the last stage.
        res = who(t).post(url(t, 'stages/%s/reformat/' % stage.id), {
            'format': becomes, 'groups': 0, 'seed_strategy': 'ranked',
            'discard_results': False, 'draw': True}, format='json')
        self.assertEqual(res.status_code, 200, body_of(res))
        stage.refresh_from_db()
        keys = [k for k in settings]
        print('K19', was, '->', becomes, 'before', {k: before.get(k) for k in keys},
              'after', {k: stage.settings.get(k) for k in keys})
        return {k: before.get(k) for k in keys if k in stage.settings}, \
            {k: stage.settings.get(k) for k in keys if k in stage.settings}

    def test_k19_changing_the_format_keeps_how_matches_are_played(self):
        cases = [
            ('single_elimination', 'single_elimination',
             {'best_of': 3, 'third_place': True, 'check_in_minutes': 10,
              'room_host': 'organiser', 'room_settings': '6 minutes, extra time on',
              'knockout_legs': 2, 'final_best_of': 5}),
            ('single_elimination', 'double_elimination',
             {'best_of': 3, 'check_in_minutes': 10, 'room_host': 'organiser',
              'room_settings': '6 minutes, extra time on'}),
            ('round_robin', 'round_robin', {'best_of': 3, 'legs': 2}),
        ]
        for was, becomes, settings in cases:
            with self.subTest('%s to %s' % (was, becomes)):
                before, after = self.reformat(was, becomes, settings)
                self.assertEqual(after, before)


class K23(TestCase):
    def save(self, fmt, target, participants=16, groups=0):
        t, creator, regs = field(participants)
        res = who(t).put(url(t, 'stages/set/'), {
            'stages': [{'format': fmt, 'advances': 2, 'groups': groups},
                       {'format': target, 'advances': 0, 'groups': 0}],
            'progressions': [line(0, 1)]}, format='json')
        print('K23', fmt, '->', target, res.status_code, body_of(res))
        return res

    def test_k23_gsl_places_are_counted_in_every_group(self):
        # 16 entrants in GSL are four groups, so places 1 to 2 are 8 people.
        for fmt in ('gsl', 'bracket_groups'):
            with self.subTest(fmt + ' into double elimination'):
                res = self.save(fmt, 'double_elimination')
                self.assertEqual(res.status_code, 200, body_of(res))
        with self.subTest('gsl into page playoff, 8 into 4 places'):
            res = self.save('gsl', 'page_playoff')
            self.assertEqual(res.status_code, 400, body_of(res))


class K24(TestCase):
    def save(self, stages, lines):
        t, creator, regs = field(8)
        res = who(t).put(url(t, 'stages/set/'), {'stages': stages, 'progressions': lines},
                         format='json')
        print('K24', [s['format'] for s in stages], res.status_code, body_of(res))
        return res

    def test_k24_a_stage_to_be_decided_later_can_have_a_link(self):
        rule = lambda options: {'decide_by': 'vote', 'options': options, 'bands': [],
                                'apply': 'auto'}
        with self.subTest('stage 1 decided later'):
            res = self.save(
                [{'format': 'undecided', 'advances': 2, 'groups': 0,
                  'settings': rule(['round_robin', 'swiss'])},
                 {'format': 'single_elimination', 'advances': 0, 'groups': 0}], [line(0, 1)])
            self.assertEqual(res.status_code, 200, body_of(res))
        with self.subTest('stage 2 decided later'):
            res = self.save(
                [{'format': 'round_robin', 'advances': 4, 'groups': 0},
                 {'format': 'undecided', 'advances': 0, 'groups': 0,
                  'settings': rule(['single_elimination', 'double_elimination'])}],
                [line(0, 1, 4)])
            self.assertEqual(res.status_code, 200, body_of(res))


class LegsSentWithAPicture(TestCase):
    def test_leg_scores_arrive_as_text_when_the_result_has_a_picture(self):
        import json
        from .models import BracketMatch
        t, creator, regs = field(2)
        stage = add_stage(t, 0, 'single_elimination', settings={'knockout_legs': 2})
        draw(stage, creator)
        match = BracketMatch.objects.get(stage=stage)
        self.assertEqual(match.legs, 2)
        send = lambda games: client_for(match.participant_1.user).post(
            '/tournament/match/%s/report-score/' % match.pk,
            {'score_p1': '3', 'score_p2': '1', 'games': games}, format='multipart')
        refused = send('[object Object],[object Object]')
        self.assertEqual((refused.status_code, refused.json()['code']), (400, 'NOT_A_LIST'))
        res = send(json.dumps([{'p1': 2, 'p2': 0}, {'p1': 1, 'p2': 1}]))
        self.assertEqual(res.status_code, 200, body_of(res))
        self.assertEqual(match.score_submissions.first().games, [{'p1': 2, 'p2': 0}, {'p1': 1, 'p2': 1}])
        # The other side reads whose report it is.
        room = client_for(match.participant_2.user).get('/tournament/match/%s/' % match.pk)
        self.assertEqual([s['side'] for s in room.json()['data']['score_submissions']], [1])


class StagesTradePlaces(TestCase):
    """Taking the first stage out, moving one up and replacing them all each
    ended in a crash: two stages held one place halfway through the save."""

    def test_first_removed_moved_up_and_all_replaced(self):
        t, creator, regs = field(8)
        a = add_stage(t, 0, 'round_robin', label='Groups', advances=4)
        b = add_stage(t, 1, 'round_robin', label='Second', advances=4)
        c = add_stage(t, 2, 'single_elimination', label='Final')

        def save(rows):
            res = who(t).put(url(t, 'stages/set/'), {'stages': rows}, format='json')
            self.assertEqual(res.status_code, 200, body_of(res))
            return [(s.id, s.order) for s in t.stages.all().order_by('order')]
        row = lambda s: {'id': s.id, 'format': s.format, 'label': s.label,
                         'advances': 0 if s == c else 4}
        self.assertEqual(save([row(b), row(a), row(c)]), [(b.id, 0), (a.id, 1), (c.id, 2)])
        self.assertEqual(save([row(a), row(c)]), [(a.id, 0), (c.id, 1)])
        fresh = [{'format': 'round_robin', 'advances': 2}, {'format': 'single_elimination'}]
        after = save(fresh)
        self.assertEqual([o for _, o in after], [0, 1])
        self.assertFalse({a.id, c.id} & {i for i, _ in after})


class K28(TestCase):
    def test_k28_a_drawn_stage_of_a_split_league_can_change_format(self):
        t, creator, regs = field(8)
        made = who(t).get(url(t, 'stages/preset/?kind=split_league&entrants=8&legs=1&top=4'))
        self.assertEqual(made.status_code, 200, body_of(made))
        plan = made.json()['data']
        stages = [{k: v for k, v in s.items() if k not in ('kind', 'round')}
                  for s in plan['stages']]
        saved = who(t).put(url(t, 'stages/set/'),
                           {'stages': stages, 'progressions': plan['lines']}, format='json')
        self.assertEqual(saved.status_code, 200, body_of(saved))
        first = TournamentStage.objects.get(tournament=t, order=0)
        draw(first, creator)
        for becomes in ('round_robin', 'swiss'):
            with self.subTest(becomes):
                res = who(t).post(url(t, 'stages/%s/reformat/' % first.id), {
                    'format': becomes, 'groups': 0, 'advances': 8, 'seed_strategy': 'ranked',
                    'discard_results': False, 'draw': True, 'preview': True}, format='json')
                print('K28', becomes, res.status_code, body_of(res))
                self.assertEqual(res.status_code, 200, body_of(res))
