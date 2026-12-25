"""Brackets 720, package B1: the planner's rules on the server. The catalogue
says what a format can do, and everybody asks it."""
from datetime import timedelta

from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from . import formats, stage_engine, stage_settings, structure
from .duplicate import duplicate
from .models import BracketGeneration, Progression, TournamentStage
from .tests import client_for, register
from .tests_br720_b import body_of, line, url, who
from .services import bracket as bracket_service
from .tests_stage_engine import add_stage, draw, field, play, play_out


def _set(t, stages, lines=None):
    body = {'stages': stages}
    if lines is not None:
        body['progressions'] = lines
    return who(t).put(url(t, 'stages/set/'), body, format='json')


def _generate(t):
    return who(t).post(url(t, 'generate-bracket/'), {}, format='json')


# A field every drawable format accepts.
SIZE = {'page_playoff': 4, 'league_phase': 12}
CANNOT_RUN_ALONE = ('custom_bracket', 'challenge_ladder', 'bracket_groups', 'gsl')


class RunsAlone(TestCase):
    def test_the_catalogue_answers_for_every_format(self):
        rows = {f['key']: f for f in formats.catalogue()}
        self.assertEqual(sorted(k for k, f in rows.items() if not f['runs_alone']),
                         sorted(CANNOT_RUN_ALONE))
        res = client_for(field(2)[1]).get('/tournament/formats/')
        sent = {f['key']: f['runs_alone'] for f in res.json()['data']['formats']}
        self.assertEqual(sent, {k: f['runs_alone'] for k, f in rows.items()})

    def test_one_format_generate_is_refused_in_words(self):
        for key in CANNOT_RUN_ALONE:
            with self.subTest(key):
                t, _c, _r = field(8, key)
                res = _generate(t)
                self.assertEqual((res.status_code, res.data['code']), (409, 'FORMAT_NEEDS_STAGES'))
                self.assertEqual(
                    res.data['message'],
                    '%s is set up in stages. Open Brackets and press Run this in stages.'
                    % formats.get(key).label)
                t.refresh_from_db()
                self.assertEqual(t.bracket_matches.count(), 0)
                self.assertNotEqual(t.status, 'registration_closed')

    def test_every_format_that_runs_alone_draws_matches(self):
        for key, fmt in formats.FORMATS.items():
            # Battle royale has its own screen, which makes its own stage.
            if not fmt.runs_alone or key == 'battle_royale':
                continue
            with self.subTest(key):
                t, _c, _r = field(SIZE.get(key, 8), key)
                res = _generate(t)
                self.assertEqual(res.status_code, 201, body_of(res))
                self.assertGreater(t.bracket_matches.count(), 0)


def _signature(stage):
    return sorted((m.round_number, m.match_number, m.bracket_side, m.group_number or 0,
                   m.best_of, m.legs, m.is_final, m.draw_allowed)
                  for m in stage.matches.all())


class UsesWalk(TestCase):
    OUTSIDE = {'third_place': {'third_place': True}, 'every_place': {'every_place': True},
               'final_length': {'final_best_of': 7}, 'legs': {'legs': 2, 'knockout_legs': 2},
               'streak': {'streak_target': 3, 'max_matches': 5}}

    def _drawn(self, key, settings):
        t, creator, _r = field(SIZE.get(key, 8))
        stage = add_stage(t, 0, key, settings=settings)
        draw(stage, creator)
        return _signature(stage)

    def _base(self, key):
        return {'preset': 'gauntlet'} if key == 'custom_bracket' else {}

    def test_a_setting_outside_uses_changes_nothing_in_the_draw(self):
        from . import bracket_presets
        preset = next(k for k in bracket_presets.PRESETS if 8 in bracket_presets.SIZES[k])
        for key, fmt in formats.FORMATS.items():
            if key == 'battle_royale':
                continue
            base = {'preset': preset} if key == 'custom_bracket' else {}
            uses = stage_settings.uses_of(key, stage_settings.clean(key, base))
            plain = self._drawn(key, base)
            for name, extra in self.OUTSIDE.items():
                if name in uses:
                    continue
                with self.subTest('%s: %s' % (key, name)):
                    with_it = dict(base, **extra)
                    self.assertEqual(stage_settings.clean(key, with_it),
                                     stage_settings.clean(key, base))
                    self.assertEqual(self._drawn(key, with_it), plain)

    def test_the_options_each_format_offers(self):
        uses = {f['key']: set(f['uses']) for f in formats.catalogue()}
        self.assertEqual([k for k, u in uses.items() if 'third_place' in u], ['single_elimination'])
        for key in ('round_robin', 'league', 'swiss', 'winner_stays_on', 'challenge_ladder', 'gsl',
                    'league_phase', 'battle_royale'):
            self.assertNotIn('final_length', uses[key], key)
        for key in ('winner_stays_on', 'bracket_groups'):
            self.assertNotIn('legs', uses[key], key)
        self.assertNotIn('final_length',
                         stage_settings.uses_of('single_elimination', {'threshold': 4}))
        self.assertNotIn('final_length', stage_settings.uses_of('bracket_groups', {'threshold': 2}))
        self.assertIn('final_length', stage_settings.uses_of('bracket_groups', {'threshold': 0}))


class Winners(TestCase):
    def test_a_ladder_with_no_draws_sent_saves_and_a_knockout_that_picks_them_is_refused(self):
        t, _c, _r = field(4)
        res = _set(t, [{'format': 'challenge_ladder', 'settings': {}}], [])
        self.assertEqual(res.status_code, 200, body_of(res))
        self.assertEqual(TournamentStage.objects.get(tournament=t).settings['draws'], 'penalties')
        res = _set(t, [{'format': 'single_elimination', 'settings': {'draws': 'allowed'}}], [])
        self.assertEqual(res.data['code'], 'KNOCKOUT_NEEDS_A_WINNER')
        self.assertIn('When it ends level', res.data['message'])


class Undecided(TestCase):
    def rule(self, **extra):
        return dict({'decide_by': 'vote', 'options': [], 'bands': [], 'apply': 'auto'}, **extra)

    def test_a_format_that_needs_settings_is_refused_when_it_is_offered(self):
        for rule in (self.rule(options=['custom_bracket', 'round_robin']),
                     self.rule(decide_by='bands',
                               bands=[{'min': 0, 'format': 'custom_bracket'}])):
            with self.subTest(rule['decide_by']):
                t, _c, _r = field(4)
                res = _set(t, [{'format': 'undecided', 'settings': rule}], [])
                self.assertEqual((res.status_code, res.data['code']),
                                 (400, 'FORMAT_NEEDS_SETTINGS'), body_of(res))
                self.assertIn('Custom bracket needs its bracket first', res.data['message'])

    def test_a_stage_already_offering_one_reads_marked_on_every_address(self):
        t, creator, _r = field(4)
        stage = TournamentStage.objects.create(
            tournament=t, order=0, label='Main', format='undecided',
            settings=self.rule(options=['custom_bracket', 'round_robin']))
        for tail in ('stages/', 'stages/%s/format/' % stage.id, 'bracket/', 'standings/',
                     'next-actions/'):
            with self.subTest(tail):
                res = who(t).get(url(t, tail))
                self.assertLess(res.status_code, 500)
        self.assertEqual(who(t).get(url(t, 'stages/')).data['data']['stages'][0]['needs_settings'],
                         ['custom_bracket'])

    def test_links_of_a_decided_later_stage_are_checked_when_it_is_decided(self):
        t, _c, _r = field(8)
        stages = [{'format': 'round_robin', 'advances': 2},
                  {'format': 'undecided', 'settings': self.rule(decide_by='organiser')}]
        res = _set(t, stages, [line(0, 1, 2)])
        self.assertEqual(res.status_code, 200, body_of(res))
        second = TournamentStage.objects.get(tournament=t, order=1)
        res = who(t).post(url(t, 'stages/%s/format/settle/' % second.id),
                          {'format': 'double_elimination'}, format='json')
        self.assertEqual(res.data['code'], 'PROGRESSION_TARGET_TOO_FEW', body_of(res))
        self.assertEqual(res.data['data'], {'have': 2, 'need': 4})


class Counts(TestCase):
    def test_a_count_refusal_says_how_many(self):
        t, _c, _r = field(16)
        res = _set(t, [{'format': 'bracket_groups', 'advances': 2}, {'format': 'page_playoff'}], [line(0, 1)])
        self.assertEqual((res.data['code'], res.data['data']),
                         ('PROGRESSION_TARGET_TOO_MANY', {'have': 8, 'need': 4}))
        self.assertIn('8', res.data['message'])

        t, creator, _r = field(3)
        stage = add_stage(t, 0, 'page_playoff')
        res = who(t).post(url(t, 'stages/%s/draw/' % stage.id), {}, format='json')
        self.assertEqual((res.data['code'], res.data['data']),
                         ('NOT_ENOUGH_ENTRANTS', {'have': 3, 'need': 4}))
        self.assertIn('4', res.data['message'])

        for key, n, code, need in (('gsl', 10, 'GSL_NEEDS_GROUPS_OF_FOUR', 12),
                                   ('league_phase', 14, 'LEAGUE_PHASE_POTS', 16),
                                   ('league_phase', 8, 'LEAGUE_PHASE_PER_POT', 12)):
            with self.subTest(code):
                t, _c, _r = field(n)
                stage = add_stage(t, 0, key)
                res = who(t).post(url(t, 'stages/%s/draw/' % stage.id), {}, format='json')
                self.assertEqual((res.data['code'], res.data['data']),
                                 (code, {'have': n, 'need': need}), body_of(res))
                self.assertIn(str(need), res.data['message'])


class SmallFields(TestCase):
    def test_too_few_for_the_groups_says_how_many(self):
        t, creator, _r = field(3)
        stage = add_stage(t, 0, 'round_robin', groups=2)
        res = who(t).post(url(t, 'stages/%s/draw/' % stage.id), {}, format='json')
        self.assertEqual((res.data['code'], res.data['data']),
                         ('GROUP_TOO_SMALL', {'have': 3, 'need': 4}), body_of(res))


class Reformat(TestCase):
    def press(self, t, stage, **body):
        sent = {'format': stage.format, 'groups': 0, 'seed_strategy': 'ranked',
                'discard_results': False, 'draw': True}
        sent.update(body)
        return who(t).post(url(t, 'stages/%s/reformat/' % stage.id), sent, format='json')

    def test_what_the_new_format_does_not_use_is_listed_as_dropped(self):
        t, creator, _r = field(8)
        stage = add_stage(t, 0, 'single_elimination',
                          settings={'third_place': True, 'best_of': 3, 'check_in_minutes': 10})
        for preview in (True, False):
            res = self.press(t, stage, format='round_robin', preview=preview)
            self.assertEqual(res.status_code, 200, body_of(res))
            self.assertEqual(res.data['data']['dropped'], ['third_place'])
        stage.refresh_from_db()
        self.assertEqual((stage.settings['best_of'], stage.settings['check_in_minutes']), (3, 10))

    def test_a_table_made_from_an_untouched_knockout_counts_draws(self):
        for was, becomes, draws in (('single_elimination', 'round_robin', 'allowed'),
                                    ('round_robin', 'single_elimination', 'penalties')):
            with self.subTest(was):
                merged, dropped = stage_settings.carry(was, stage_settings.clean(was, {}), becomes)
                self.assertEqual(stage_settings.clean(becomes, merged)['draws'], draws)
                self.assertEqual(dropped, [])
        chosen = stage_settings.clean('single_elimination', {'draws': 'winner_named'})
        merged, _d = stage_settings.carry('single_elimination', chosen, 'round_robin')
        self.assertEqual(stage_settings.clean('round_robin', merged)['draws'], 'winner_named')

    def test_seeding_on_a_fed_stage_is_said_and_dropped(self):
        t, creator, _r = field(8)
        res = _set(t, [{'format': 'round_robin', 'advances': 4},
                       {'format': 'single_elimination'}], [line(0, 1, 4)])
        self.assertEqual(res.status_code, 200, body_of(res))
        first, second = TournamentStage.objects.filter(tournament=t).order_by('order')
        rows = who(t).get(url(t, 'stages/')).data['data']['stages']
        self.assertEqual([r['seeding_applies'] for r in rows], [True, False])
        self.assertIn('seeding', rows[0]['uses'])
        self.assertNotIn('seeding', rows[1]['uses'])
        res = self.press(t, second, format='double_elimination', draw=False)
        self.assertEqual(res.status_code, 200, body_of(res))
        self.assertIn('seeding', res.data['data']['dropped'])

    def test_how_many_go_through_moves_the_link(self):
        t, creator, _r = field(8)
        res = _set(t, [{'format': 'round_robin', 'advances': 2},
                       {'format': 'single_elimination'}], [line(0, 1, 2)])
        self.assertEqual(res.status_code, 200, body_of(res))
        first = TournamentStage.objects.get(tournament=t, order=0)
        draw(first, creator)
        res = self.press(t, first, advances=4)
        self.assertEqual(res.status_code, 200, body_of(res))
        first.refresh_from_db()
        self.assertEqual(first.advances, 4)
        self.assertEqual(list(first.outgoing.values_list('place_from', 'place_to')), [(1, 4)])

    def test_how_many_go_through_is_refused_when_two_links_share_it(self):
        t, creator, _r = field(8)
        res = _set(t, [{'format': 'round_robin', 'advances': 4},
                       {'format': 'single_elimination'}, {'format': 'single_elimination'}],
                   [line(0, 1, 2), line(0, 2, 4, 3, order=1)])
        self.assertEqual(res.status_code, 200, body_of(res))
        first = TournamentStage.objects.get(tournament=t, order=0)
        res = self.press(t, first, advances=6, draw=False)
        self.assertEqual(res.data['code'], 'ADVANCES_SET_BY_LINKS', body_of(res))
        first.refresh_from_db()
        self.assertEqual(first.advances, 4)


class Described(TestCase):
    """What structure.py says a format builds is what the engine draws."""

    def engine(self, key, n, settings):
        t, creator, _r = field(n)
        stage = add_stage(t, 0, key, settings=settings)
        draw(stage, creator)
        for _round in range(20):
            play_out(stage)
            if key != 'swiss':
                break
            with transaction.atomic():
                if stage_engine.next_swiss_round(stage) is None:
                    break
        return stage.matches.count()

    def test_every_format_that_can_be_counted(self):
        from . import bracket_presets
        preset = next(k for k in bracket_presets.PRESETS if 8 in bracket_presets.SIZES[k])
        cases = [('single_elimination', 8, {}), ('double_elimination', 8, {}),
                 ('round_robin', 6, {}), ('round_robin', 6, {'legs': 2}), ('league', 6, {}),
                 ('ladder', 5, {}), ('aggregate_2v2', 5, {}), ('league_phase', 12, {}),
                 ('swiss', 8, {}), ('gsl', 8, {}), ('bracket_groups', 8, {}),
                 ('custom_bracket', 8, {'preset': preset}), ('stepladder', 6, {}),
                 ('page_playoff', 4, {}), ('winner_stays_on', 6, {})]
        for key, n, settings in cases:
            with self.subTest('%s %s %s' % (key, n, settings)):
                said = structure.describe(key, participants=n,
                                          settings=stage_settings.clean(key, settings))
                self.assertEqual(said['drawn_as'], key)
                self.assertFalse(said['drawn_as_differs'])
                self.assertEqual(said['shape']['matches'], self.engine(key, n, settings))

    def test_a_streak_has_no_fixed_count(self):
        shape = structure.describe('winner_stays_on', participants=6,
                                   settings={'streak_target': 3})['shape']
        self.assertIsNone(shape['matches'])
        self.assertEqual(shape['games_at_most'], 18)

    def test_a_league_phase_that_cannot_be_potted_says_so(self):
        shape = structure.describe('league_phase', participants=10)['shape']
        self.assertEqual(shape['problem'], 'league_phase_pots')


# ---------------------------------------------------------------------------
# Review round 1
# ---------------------------------------------------------------------------

def _open_matches(t):
    return list(t.bracket_matches.filter(status='scheduled', participant_1__isnull=False,
                                         participant_2__isnull=False)
                .select_related('participant_1', 'participant_2'))


def _finish(case, t):
    """Play a tournament to its end, the better seed winning every match. It
    must not read completed while anything is still to be played."""
    t.refresh_from_db()
    for _ in range(300):
        open_ = _open_matches(t)
        if not open_:
            break
        for m in open_:
            t.refresh_from_db()
            case.assertNotEqual(t.status, 'completed', 'completed with matches still to play')
            a, b = m.participant_1.seed or 99, m.participant_2.seed or 99
            play(m, 2, 0) if a < b else play(m, 0, 2)
    t.refresh_from_db()
    rows = list(t.bracket_matches.exclude(status='bye'))
    return len({(m.bracket_side, m.round_number) for m in rows}), len(rows)


def _start(key, n):
    t, creator, regs = field(n, key)
    res = _generate_seeded(t)
    return t, creator, regs, res


def _generate_seeded(t):
    return who(t).post(url(t, 'generate-bracket/'), {'seed_strategy': 'registration'},
                       format='json')


def _log2(n):
    return (n - 1).bit_length()


def _table(n):
    return n - 1 if n % 2 == 0 else n


# key: {entrants: (rounds, matches played)}. A None is not asserted.
TO_THE_END = {
    'single_elimination': {8: (3, 7), 16: (4, 15)},
    'double_elimination': {8: (8, 14), 16: (11, 30)},
    'round_robin': {8: (7, 28), 9: (9, 36), 16: (15, 120)},
    'league': {8: (14, 56), 9: (18, 72), 16: (30, 240)},
    'league_phase': {12: (None, 48), 16: (None, 64)},
    'swiss': {8: (3, 12), 9: (4, 16), 16: (4, 32)},
    'stepladder': {8: (7, 7), 9: (8, 8), 16: (15, 15)},
    'page_playoff': {4: (None, 4)},
    'winner_stays_on': {8: (7, 7), 9: (8, 8), 16: (15, 15)},
    'ladder': {8: (7, 28), 9: (9, 36), 16: (15, 120)},
    'aggregate_2v2': {8: (7, 28), 9: (9, 36), 16: (15, 120)},
}


class EveryFormatIsPlayedToItsEnd(TestCase):
    def test_the_table_names_every_format_that_runs_alone(self):
        alone = {k for k, f in formats.FORMATS.items() if f.runs_alone}
        # Battle royale is played in maps on its own screen, not in matches.
        self.assertEqual(set(TO_THE_END), alone - {'battle_royale'})

    def test_each_one_completes_only_after_its_last_round(self):
        for key, sizes in TO_THE_END.items():
            for n, (rounds, matches) in sizes.items():
                with self.subTest('%s of %d' % (key, n)):
                    t, _c, _r, res = _start(key, n)
                    self.assertEqual(res.status_code, 201, body_of(res))
                    got_rounds, got_matches = _finish(self, t)
                    if rounds is not None:
                        self.assertEqual(got_rounds, rounds)
                    self.assertEqual(got_matches, matches)
                    self.assertEqual(t.status, 'completed')
                    self.assertTrue(t.registrations.filter(final_position=1).exists())


class OneFormatSwiss(TestCase):
    def test_it_is_one_stage_and_every_screen_reads_it(self):
        t, creator, _r, res = _start('swiss', 8)
        self.assertEqual(res.status_code, 201, body_of(res))
        stage = t.stages.get()
        self.assertEqual((stage.format, stage.label), ('swiss', 'Swiss'))
        self.assertEqual(res.data['data']['stage_id'], stage.id)
        self.assertEqual(res.data['data']['matches_created'], 4)
        self.assertEqual(sorted(r.seed for r in t.registrations.all()), list(range(1, 9)))
        _finish(self, t)
        client = who(t)
        bracket = client.get('/tournament/get-tournament-brackets/%s/' % t.slug)
        self.assertEqual(bracket.status_code, 200)
        self.assertEqual((bracket.data['data']['bracket_type'], len(bracket.data['data']['rounds']),
                          len(bracket.data['data']['standings'])), ('swiss', 3, 8))
        for path in (url(t, 'stages/'), url(t, 'standings/'), url(t, 'next-actions/'),
                     '/tournament/view-tournament/%s/' % t.slug):
            with self.subTest(path):
                self.assertEqual(client.get(path).status_code, 200)
        again = _generate(t)
        self.assertEqual(again.status_code, 409, body_of(again))

    def test_the_draw_can_be_undone_and_made_again(self):
        t, _c, _r, _res = _start('swiss', 8)
        stage = t.stages.get()
        res = who(t).post(url(t, 'stages/%d/undraw/' % stage.id), {}, format='json')
        self.assertEqual(res.status_code, 200, body_of(res))
        self.assertEqual(_generate(t).status_code, 201)
        self.assertEqual((t.stages.count(), t.bracket_matches.count()), (1, 4))

    def test_a_format_changed_after_the_undo_is_the_one_drawn(self):
        t, _c, _r, _res = _start('swiss', 8)
        stage = t.stages.get()
        who(t).post(url(t, 'stages/%d/undraw/' % stage.id), {}, format='json')
        t.refresh_from_db()
        t.bracket_type = 'single_elimination'
        t.save(update_fields=['bracket_type'])
        res = _generate(t)
        self.assertEqual(res.status_code, 201, body_of(res))
        self.assertEqual((t.stages.count(), t.bracket_matches.count()), (0, 7))

    def copied(self, t):
        """A copy given another format and eight entrants, then drawn."""
        copy = duplicate(t, t.tournament_creator)
        copy.bracket_type, copy.is_draft, copy.status = 'single_elimination', False, 'registration_open'
        copy.save()
        for reg in t.registrations.all():
            type(reg).objects.create(tournament=copy, user=reg.user, team=reg.team,
                                     status='confirmed', entry_fee_paid=reg.entry_fee_paid)
        return copy, _generate(copy)

    def test_a_copy_draws_the_format_it_is_given(self):
        t, _c, _r, _res = _start('swiss', 8)
        copy, res = self.copied(t)
        self.assertEqual(res.status_code, 201, body_of(res))
        self.assertEqual((copy.stages.count(), copy.bracket_matches.count()), (0, 7))

    def test_a_copy_left_as_swiss_is_paired_to_the_end(self):
        t, creator, _r, _res = _start('swiss', 8)
        copy = duplicate(t, creator)
        self.assertEqual((copy.bracket_type, copy.stages.count()), ('swiss', 0))

    def test_a_stage_whose_rules_somebody_changed_is_copied(self):
        t, creator, _r, _res = _start('swiss', 8)
        stage = t.stages.get()
        stage.settings = dict(stage.settings, match_wins_to_advance=2)
        stage.save()
        self.assertEqual(duplicate(t, creator).stages.count(), 1)

    def test_too_few_is_still_refused_with_the_numbers(self):
        t, _c, _r, res = _start('swiss', 3)
        self.assertEqual((res.status_code, res.data['code']), (400, 'NOT_ENOUGH_ENTRANTS'))
        self.assertEqual((res.data['data']['have'], res.data['data']['need']), (3, 4))
        t.refresh_from_db()
        self.assertEqual((t.stages.count(), t.status), (0, 'registration_open'))


def _drawn_the_old_way(n):
    """A Swiss as it was stored before this change: round one, no stage."""
    t, creator, regs = field(n, 'swiss')
    with transaction.atomic():
        bracket_service.draw_into(t, None, 'swiss', regs, stage_settings.for_tournament(t))
        BracketGeneration.objects.create(
            tournament=t, generated_by=creator, seed_strategy='registration',
            seed_payload={'registration_ids': [r.id for r in regs]},
            match_count=n // 2, rounds_count=_log2(n), notes='bracket_type=swiss')
    t.status = 'live'
    t.save(update_fields=['status'])
    return t, creator, regs


class SwissStoredBeforeThisChange(TestCase):
    def test_a_running_one_is_paired_on_and_does_not_end_after_round_one(self):
        t, _c, _r = _drawn_the_old_way(8)
        self.assertEqual(t.stages.count(), 0)
        rounds, matches = _finish(self, t)
        self.assertEqual((rounds, matches, t.status), (3, 12, 'completed'))
        self.assertEqual(t.stages.get().format, 'swiss')
        self.assertFalse(t.bracket_matches.filter(stage__isnull=True).exists())

    def test_taken_over_then_undone_it_draws_the_format_chosen_since(self):
        t, _c, _r = _drawn_the_old_way(8)
        for m in t.bracket_matches.all():
            play(m, 2, 0)
        stage = t.stages.get()
        t.bracket_matches.all().delete()
        type(stage).objects.filter(pk=stage.pk).update(drawn_at=None)
        t.bracket_type = 'single_elimination'
        t.save()
        res = _generate(t)
        self.assertEqual(res.status_code, 201, body_of(res))
        self.assertEqual((t.stages.count(), t.bracket_matches.count()), (0, 7))

    def test_a_knockout_called_swiss_afterwards_is_not_taken_over(self):
        t, _c, _r, res = _start('single_elimination', 8)
        self.assertEqual(res.status_code, 201, body_of(res))
        t.refresh_from_db()
        t.bracket_type = 'swiss'
        t.save()
        play(t.bracket_matches.order_by('round_number', 'match_number').first(), 2, 0)
        self.assertEqual((t.stages.count(), t.bracket_matches.count()), (0, 7))

    def test_one_already_completed_is_left_as_it_was(self):
        t, _c, _r = _drawn_the_old_way(8)
        t.status, t.completed_at = 'completed', timezone.now()
        t.save(update_fields=['status', 'completed_at'])
        play(t.bracket_matches.order_by('match_number').first(), 2, 0)
        self.assertEqual((t.stages.count(), t.bracket_matches.count()), (0, 4))


class AnOptionStoredBeforeItWasRefused(TestCase):
    def test_settling_the_stage_after_it_is_not_a_500(self):
        t, creator, _r = field(8)
        first = TournamentStage.objects.create(
            tournament=t, order=0, label='One', format='undecided', advances=4,
            settings={'decide_by': 'organiser', 'options': ['custom_bracket', 'round_robin'],
                      'bands': []})
        then = TournamentStage.objects.create(
            tournament=t, order=1, label='Two', format='undecided',
            settings={'decide_by': 'organiser', 'bands': [],
                      'options': ['single_elimination', 'double_elimination']})
        Progression.objects.create(source=first, target=then, place_from=1, place_to=4,
                                   side='any', fire='after_preview', order=0)
        res = who(t).post(url(t, 'stages/%d/format/settle/' % then.id),
                          {'format': 'single_elimination'}, format='json')
        self.assertEqual(res.status_code, 200, body_of(res))


class ThirdPlaceNeedsFour(TestCase):
    def test_three_entrants_get_no_third_place_match_and_are_not_offered_one(self):
        t, creator, _r = field(3)
        stage = add_stage(t, 0, 'single_elimination', settings={'third_place': True})
        draw(stage, creator)
        self.assertEqual(stage.matches.count(), 3)          # a bye, a semi-final, the final
        play_out(stage)
        self.assertEqual(sorted(r['rank'] for r in stage_engine.standings(stage)), [1, 2, 3])
        row = who(t).get(url(t, 'stages/')).data['data']['stages'][0]
        self.assertNotIn('third_place', row['uses'])
        self.assertEqual(structure.describe(stage.format, participants=3, settings=stage.settings)['shape']['matches'], 3)

    def test_four_entrants_still_play_for_third(self):
        t, creator, _r = field(4)
        stage = add_stage(t, 0, 'single_elimination', settings={'third_place': True})
        draw(stage, creator)
        self.assertEqual(stage.matches.count(), 4)
        row = who(t).get(url(t, 'stages/')).data['data']['stages'][0]
        self.assertIn('third_place', row['uses'])


class TheSmallestFieldInTheCatalogue(TestCase):
    def _draws(self, key, n):
        t, creator, _r = field(n)
        stage = add_stage(t, 0, key)
        try:
            draw(stage, creator)
        except stage_engine.StageEngineError:
            return False
        return True

    def test_it_is_the_smallest_that_works_on_default_settings(self):
        for row in formats.catalogue():
            key = row['key']
            # A custom bracket has no defaults; battle royale is drawn in lobbies.
            if key in ('custom_bracket', 'battle_royale'):
                continue
            with self.subTest(key):
                least = row['min_participants']
                self.assertTrue(self._draws(key, least), 'refused at %d' % least)
                for n in range(2, least):
                    self.assertFalse(self._draws(key, n), 'drew at %d' % n)

    def test_the_catalogue_offers_only_what_default_settings_read(self):
        rows = {f['key']: f for f in formats.catalogue()}
        self.assertNotIn('final_length', rows['bracket_groups']['uses'])
