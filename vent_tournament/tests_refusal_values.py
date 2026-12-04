"""A refusal sends every value its translation names (translation pass, 4 December 2026).

api.FORMAT_CANNOT_FOLLOW reads {detail.previous} and api.TOO_LARGE reads {max_mb}.
Three doors raised those codes without the value, so a French or Portuguese
reader fell back to the English sentence; and the publish door sent
FIELD_REQUIRED, whose translation reads a {label} it never had. Each case is
held here from the error outward, the way check-server-codes reads it.
"""
from django.test import TestCase

from . import format_later, formats, stage_settings
from .intake_sources import SourceError
from .models import TournamentStage
from .tests import make_tournament, make_user
from .views_intake import _source_refuse
from .views_stages import _later_err


class FormatNeighbourTests(TestCase):
    def setUp(self):
        self.t = make_tournament(make_user(3990001))

    def stage(self, order, label, fmt):
        raw = ({'decide_by': 'organiser', 'options': ['swiss', 'gsl']}
               if fmt == 'undecided' else {})
        return TournamentStage.objects.create(
            tournament=self.t, order=order, label=label, format=fmt,
            settings=stage_settings.clean(fmt, raw))

    def refusal(self, stage, key):
        with self.assertRaises(format_later.FormatLaterError) as caught:
            format_later._check_neighbours(stage, formats.get(key))
        return caught.exception

    def test_a_format_the_stage_before_cannot_feed_names_that_stage(self):
        self.stage(0, 'Groups', 'gsl')
        later = self.stage(1, 'Finals', 'undecided')
        exc = self.refusal(later, 'swiss')
        self.assertEqual(exc.code, 'FORMAT_CANNOT_FOLLOW')
        self.assertEqual(_later_err(exc).data['detail']['previous'], 'Groups')

    def test_a_format_that_cannot_feed_the_stage_after_says_so_and_names_it(self):
        opening = self.stage(0, 'Opening', 'undecided')
        self.stage(1, 'Finals', 'swiss')
        exc = self.refusal(opening, 'gsl')
        self.assertEqual(exc.code, 'FORMAT_CANNOT_LEAD')
        self.assertEqual(_later_err(exc).data['detail']['next'], 'Finals')


class SourceTooLargeTests(TestCase):
    def test_the_refusal_carries_the_limit(self):
        res = _source_refuse(SourceError('TOO_LARGE', 'url', max_mb=5))
        self.assertEqual(res.data['code'], 'TOO_LARGE')
        self.assertEqual(res.data['data']['max_mb'], 5)
        self.assertEqual(res.data['data']['field'], 'url')

    def test_a_refusal_with_no_values_is_unchanged(self):
        res = _source_refuse(SourceError('TIMEOUT', 'url'))
        self.assertEqual(res.data['data'], {'field': 'url'})


class PublishChoicesTests(TestCase):
    def test_each_missing_choice_has_its_own_code(self):
        from .views import _choices_refusal
        both = _choices_refusal([('tournament_type', 'x'), ('tournament_access', 'y')])
        self.assertEqual(both.data['code'], 'PUBLISH_CHOICES_REQUIRED')
        self.assertEqual(both.data['data']['fields'], ['tournament_type', 'tournament_access'])
        self.assertEqual(_choices_refusal([('tournament_type', 'x')]).data['code'],
                         'PLAY_TYPE_REQUIRED')
        self.assertEqual(_choices_refusal([('tournament_access', 'y')]).data['code'],
                         'ENTRY_TYPE_REQUIRED')
