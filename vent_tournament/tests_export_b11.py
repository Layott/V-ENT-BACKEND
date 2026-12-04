"""The record of the day (build list B11).

Results with who won, the shoot-out, the station, who entered it and when, and
how often it was taken back; the places with their prizes; an activity sheet of
every result entered and every correction; and one download for everything.
"""
import csv
import io
import zipfile
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games

from . import bracket_edit
from .models import (BracketEdit, BracketMatch, Tournament, TournamentPrizeDistribution,
                     TournamentRegistration)
from .tests_export import a_user


def rows_of(response):
    return list(csv.reader(io.StringIO(response.content.decode('utf-8'))))


class RecordOfTheDayTests(TestCase):
    def setUp(self):
        self.organiser, self.auth = a_user('b11_org')
        self.stranger, self.stranger_auth = a_user('b11_other')
        game = Games.objects.create(game_title='FC B11')
        now = timezone.now()
        self.tournament = Tournament.objects.create(
            tournament_title='Record Probe', tournament_game=game,
            tournament_creator=self.organiser,
            start_date_and_time=now - timedelta(hours=2),
            end_date_and_time=now + timedelta(days=1),
            bracket_type='single_elimination', is_draft=False,
            tournament_access='individual')
        self.players = []
        self.regs = []
        for name in ('kojo', 'lola', 'zara', 'femi'):
            user = a_user('b11_%s' % name)[0]
            self.players.append(user)
            self.regs.append(TournamentRegistration.objects.create(
                tournament=self.tournament, user=user, status='confirmed'))
        self.final = BracketMatch.objects.create(
            tournament=self.tournament, round_number=2, match_number=1)
        self.semi1 = BracketMatch.objects.create(
            tournament=self.tournament, round_number=1, match_number=1,
            participant_1=self.regs[0], participant_2=self.regs[1],
            winner_to_match=self.final, winner_to_slot=1, station='PS5 3')
        self.semi2 = BracketMatch.objects.create(
            tournament=self.tournament, round_number=1, match_number=2,
            participant_1=self.regs[2], participant_2=self.regs[3],
            winner_to_match=self.final, winner_to_slot=2)
        # Semi 1: level after play, won on penalties, entered by the organiser.
        self._result(self.semi1, 2, 2, winner=self.regs[0], pens=(4, 3))
        TournamentPrizeDistribution.objects.create(
            tournament=self.tournament, position=1, prize=500000, extras='Trophy')

    def _result(self, match, s1, s2, winner, pens=None, at=None):
        stamp = at or timezone.now()
        BracketMatch.objects.filter(pk=match.pk).update(
            score_p1=s1, score_p2=s2, winner=winner, status='completed',
            penalties_p1=(pens or (None, None))[0], penalties_p2=(pens or (None, None))[1],
            recorded_by=self.organiser, recorded_at=stamp, completed_at=stamp)
        match.refresh_from_db()

    def get(self, sheet, as_='csv', auth=None):
        return self.client.get('/tournament/%s/export/' % self.tournament.pk,
                               {'sheet': sheet, 'as': as_}, **(auth or self.auth))

    # ------------------------------------------------------------ results
    def test_results_carry_winner_penalties_station_and_who(self):
        res = self.get('results')
        self.assertEqual(res.status_code, 200)
        rows = rows_of(res)
        header = rows[0]
        for column in ('winner', 'penalties_1', 'penalties_2', 'station', 'recorded_by',
                       'recorded_at', 'completed_at', 'times_reopened'):
            self.assertIn(column, header)
        # The columns that were there before keep their places.
        self.assertEqual(header[:13], [
            'fixture_id', 'round', 'match_number', 'day', 'running_order', 'seat', 'side_1',
            'player_1', 'goals_1', 'goals_2', 'player_2', 'side_2', 'status'])
        row = next(r for r in rows[1:] if r[0] == str(self.semi1.pk))
        at = dict(zip(header, row))
        self.assertEqual(at['winner'], self.regs[0].entrant_name)
        self.assertEqual((at['penalties_1'], at['penalties_2']), ('4', '3'))
        self.assertEqual(at['station'], 'PS5 3')
        self.assertEqual(at['recorded_by'], 'b11_org')
        self.assertTrue(at['recorded_at'])
        self.assertEqual(at['times_reopened'], '0')

    def test_a_reopened_result_is_counted_and_kept_in_the_activity(self):
        bracket_edit.reopen(BracketMatch.objects.get(pk=self.semi1.pk), self.organiser)
        # Entered again a minute later, as it would be at a station.
        self._result(BracketMatch.objects.get(pk=self.semi1.pk), 1, 0, winner=self.regs[1],
                     at=timezone.now() + timedelta(minutes=1))

        rows = rows_of(self.get('results'))
        at = dict(zip(rows[0], next(r for r in rows[1:] if r[0] == str(self.semi1.pk))))
        self.assertEqual(at['times_reopened'], '1')
        self.assertEqual(at['winner'], self.regs[1].entrant_name)

        activity = rows_of(self.get('activity'))
        self.assertEqual(activity[0], ['at', 'by', 'what', 'match_id', 'round',
                                       'match_number', 'detail'])
        whats = [r[2] for r in activity[1:]]
        # Oldest first: the first entry, its taking back, the new entry.
        self.assertEqual(whats[0], 'Result entered (later taken back)')
        self.assertIn('Result reopened', whats)
        self.assertEqual(whats[-1], 'Result entered')
        reopened = next(r for r in activity[1:] if r[2] == 'Result reopened')
        self.assertIn('2-2', reopened[6])
        self.assertIn('penalties 4-3', reopened[6])
        self.assertIn('entered by b11_org', reopened[6])
        self.assertEqual(reopened[1], 'b11_org')
        times = [r[0] for r in activity[1:]]
        self.assertEqual(times, sorted(times))

    # ------------------------------------------------------------- places
    def test_places_carry_the_prize(self):
        self.tournament.mvp_note = ''
        TournamentRegistration.objects.filter(pk=self.regs[0].pk).update(final_position=1)
        TournamentRegistration.objects.filter(pk=self.regs[1].pk).update(final_position=2)
        rows = rows_of(self.get('places'))
        self.assertEqual(rows[0], ['place', 'name', 'tag', 'prize', 'currency', 'prize_coins',
                                   'prize_extras', 'qualified'])
        first = rows[1]
        self.assertEqual(first[0], '1')
        self.assertTrue(first[1])
        self.assertIn('500000', first[3])
        self.assertEqual(first[6], 'Trophy')
        self.assertEqual([r[0] for r in rows[1:]], ['1', '2'])

    # --------------------------------------------------------- everything
    def test_everything_as_csv_is_a_zip_of_every_sheet(self):
        res = self.get('everything')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/zip')
        self.assertIn('everything.zip', res['Content-Disposition'])
        names = zipfile.ZipFile(io.BytesIO(res.content)).namelist()
        stem = self.tournament.slug or str(self.tournament.pk)
        self.assertEqual(sorted(names), sorted('%s-%s.csv' % (stem, s) for s in (
            'participants', 'results', 'places', 'standings', 'activity')))
        results = zipfile.ZipFile(io.BytesIO(res.content)).read('%s-results.csv' % stem).decode()
        self.assertIn('times_reopened', results.splitlines()[0])

    def test_everything_as_excel_is_premium_then_one_workbook(self):
        self.assertEqual(self.get('everything', 'xlsx').status_code, 402)
        self.organiser.is_premium = True
        self.organiser.save(update_fields=['is_premium'])
        res = self.get('everything', 'xlsx')
        self.assertEqual(res.status_code, 200)
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(res.content))
        self.assertEqual(book.sheetnames, ['Participants', 'Results', 'Places', 'Standings',
                                           'Activity'])

    def test_everything_refuses_a_document_format(self):
        self.organiser.is_premium = True
        self.organiser.save(update_fields=['is_premium'])
        res = self.get('everything', 'pdf')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'UNKNOWN_FORMAT')

    def test_an_unknown_sheet_names_the_ones_there_are(self):
        res = self.get('nonsense')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['code'], 'VALIDATION_ERROR')
        self.assertIn('everything', res.json()['message'])

    # ------------------------------------------------------------- access
    def test_a_stranger_gets_none_of_it(self):
        for sheet in ('places', 'activity', 'everything'):
            res = self.get(sheet, auth=self.stranger_auth)
            self.assertIn(res.status_code, (401, 403), sheet)
            self.assertNotEqual(res.get('Content-Type'), 'application/zip')

    def test_signed_out_gets_none_of_it(self):
        res = self.client.get('/tournament/%s/export/' % self.tournament.pk,
                              {'sheet': 'everything'})
        self.assertIn(res.status_code, (401, 403))
        self.assertEqual(BracketEdit.objects.count(), 0)
