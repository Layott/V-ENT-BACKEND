"""Registrations from any list, mapped by the organiser (inbox 608-8, gates/100).

CEO, 3 December 2026: "very flexible enough to be able to woek with all types
of APIs or even anytype of export, arranged in any manner."
"""
import io
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from vent_auth import placeholders
from vent_auth.models import Users

from . import intake
from .models import RegistrationIntakeMapping, TournamentRegistration
from .tests import client_for, make_tournament, make_user, register

PASTE = ('Gamer Tag\tFull Name\tWhatsApp\tPaid\tTicket ref\n'
         'KayKay\tKayode Ade\t0801\tyes\tA1\n'
         'Dadaboi\tDada Boy\t0802\tno\tA2\n')


class PlaceholderTests(TestCase):
    def test_two_without_email_do_not_collide(self):
        a = placeholders.make('Tactical')
        b = placeholders.make('Tactical')
        self.assertNotEqual(a.username.lower(), b.username.lower())
        self.assertTrue(placeholders.is_no_mail(a.email))
        self.assertNotEqual(a.email, b.email)
        self.assertFalse(a.has_usable_password())

    def test_a_free_real_email_is_kept_a_taken_one_is_not(self):
        make_user(1)   # player1@test.co
        mine = placeholders.make('Wole', 'Wole V', 'wole@example.com')
        self.assertEqual(mine.email, 'wole@example.com')
        clash = placeholders.make('Other', '', 'player1@test.co')
        self.assertTrue(placeholders.is_no_mail(clash.email))

    def test_the_roster_command_makes_two_in_a_row(self):
        from vent_tournament.management.commands.rivalry_roster import Command
        cmd = Command()
        first = cmd._make('seat_one', 'Seat One')
        second = cmd._make('seat_two', 'Seat Two')
        self.assertNotEqual(first.pk, second.pk)


class ReadTests(TestCase):
    def test_a_paste_from_a_sheet(self):
        table = intake.read_text(PASTE)
        self.assertEqual(table['headings'][:2], ['Gamer Tag', 'Full Name'])
        self.assertEqual(len(table['rows']), 2)
        self.assertEqual(table['rows'][1]['Gamer Tag'], 'Dadaboi')

    def test_any_separator(self):
        for sep in (',', ';', '|'):
            table = intake.read_text('name%stag\nA%sa\nB%sb\n' % (sep, sep, sep))
            self.assertEqual(table['headings'], ['name', 'tag'], sep)
            self.assertEqual(len(table['rows']), 2, sep)

    def test_no_heading_row(self):
        table = intake.read_text('KayKay,Kayode\nDadaboi,Dada\n', has_headings=False)
        self.assertEqual(table['headings'], ['Column 1', 'Column 2'])
        self.assertEqual(len(table['rows']), 2)

    def test_json_with_the_list_anywhere(self):
        doc = {'ok': True, 'data': {'registrants': [
            {'profile': {'tag': 'KayKay', 'name': 'Kayode'}, 'email': 'k@x.co'},
            {'profile': {'tag': 'Dadaboi', 'name': 'Dada'}, 'email': 'd@x.co'}]}}
        table = intake.read_text(json.dumps(doc))
        self.assertIn('profile.tag', table['headings'])
        self.assertEqual(table['rows'][0]['profile.tag'], 'KayKay')
        self.assertEqual(intake.read_json(doc, 'data.registrants')['rows'][1]['email'], 'd@x.co')

    def test_an_excel_file(self):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.append(['PSN ID', 'Name', 'Seed'])
        sheet.append(['KayKay', 'Kayode', 1])
        sheet.append(['Dadaboi', 'Dada', 2])
        buffer = io.BytesIO()
        book.save(buffer)
        upload = SimpleUploadedFile('list.xlsx', buffer.getvalue())
        table = intake.read_file(upload)
        self.assertEqual(table['headings'], ['PSN ID', 'Name', 'Seed'])
        self.assertEqual(table['rows'][1]['Seed'], '2')

    def test_an_empty_list_is_refused_by_name(self):
        with self.assertRaises(intake.IntakeError) as caught:
            intake.read_text('   \n')
        self.assertEqual(caught.exception.code, 'NO_ROWS')

    def test_the_first_guess(self):
        guessed = intake.guess(['Gamer Tag', 'Full Name', 'WhatsApp', 'Paid', 'Ticket ref'])
        self.assertEqual(guessed, {'Gamer Tag': 'gamer_tag', 'Full Name': 'full_name',
                                   'WhatsApp': 'phone', 'Paid': 'paid', 'Ticket ref': 'keep'})

    def test_a_field_twice_and_no_name_are_refused(self):
        with self.assertRaises(intake.IntakeError) as twice:
            intake.clean_columns({'a': 'email', 'b': 'email'}, ['a', 'b'])
        self.assertEqual(twice.exception.code, 'FIELD_TWICE')
        with self.assertRaises(intake.IntakeError) as nameless:
            intake.clean_columns({'a': 'phone'}, ['a'])
        self.assertEqual(nameless.exception.code, 'NO_NAME_COLUMN')
        with self.assertRaises(intake.IntakeError) as unknown:
            intake.clean_columns({'a': 'shoe_size'}, ['a'])
        self.assertEqual(unknown.exception.code, 'UNKNOWN_FIELD')


class ApplyTests(TestCase):
    def setUp(self):
        self.org = make_user(10)
        self.t = make_tournament(self.org)
        self.existing = make_user(11)          # player11, player11@test.co
        self.inside = make_user(12)
        register(self.t, self.inside)
        self.columns = {'Tag': 'gamer_tag', 'Name': 'full_name', 'Email': 'email',
                        'User': 'username', 'Phone': 'phone', 'Seed': 'seed', 'Paid': 'paid',
                        'Ref': 'keep', 'Junk': 'ignore'}

    def rows(self):
        blank = {k: '' for k in self.columns}
        def r(**kw):
            return dict(blank, **kw)
        return [
            r(Tag='KayKay', Name='Kayode Ade', Phone='0801', Seed='1', Paid='yes', Ref='A1', Junk='x'),
            r(Tag='Someone', Email='player11@test.co'),               # matches by email
            r(User='player12'),                                       # already in
            r(Tag='KayKay'),                                          # duplicate in the list
            r(Phone='0803'),                                          # no name
            r(User='nobody_here'),                                    # username not found
            r(Tag='player10'),                                        # tag taken by another account
            r(Tag='Twin'), r(Name='Twin', Email='twin2@x.co'),        # same handle wanted twice
        ]

    def test_the_preview_writes_nothing_and_names_every_row(self):
        before = (Users.objects.count(), TournamentRegistration.objects.count())
        result = intake.apply(self.t, self.rows(), self.columns, commit=False)
        self.assertEqual(before, (Users.objects.count(), TournamentRegistration.objects.count()))
        codes = [r['code'] for r in result['rows']]
        self.assertEqual(codes, ['NEW_PLACEHOLDER', 'ACCOUNT_FOUND', 'ALREADY_IN', 'DUPLICATE_IN_LIST',
                                 'NO_NAME', 'USERNAME_NOT_FOUND', 'NEW_PLACEHOLDER',
                                 'NEW_PLACEHOLDER', 'NEW_PLACEHOLDER'])
        self.assertEqual(result['rows'][1]['username'], 'player11')
        self.assertEqual(result['rows'][6]['note'], 'NAME_TAKEN')
        twins = {result['rows'][7]['username'].lower(), result['rows'][8]['username'].lower()}
        self.assertEqual(len(twins), 2, 'two new players were promised the same name')

    def test_the_import_does_what_the_preview_said(self):
        preview = intake.apply(self.t, self.rows(), self.columns, commit=False)
        result = intake.apply(self.t, self.rows(), self.columns, commit=True)
        self.assertEqual([r['code'] for r in preview['rows']], [r['code'] for r in result['rows']])
        self.assertEqual(sum(1 for r in result['rows'] if r.get('done')), 5)

        kay = TournamentRegistration.objects.get(tournament=self.t, user__username__iexact='KayKay')
        self.assertEqual((kay.status, kay.source, kay.seed, kay.entry_fee_paid),
                         ('confirmed', 'import', 1, True))
        self.assertEqual(kay.intake_data, {'Ref': 'A1', 'phone': '0801', '_key': 't:kaykay'})
        self.assertFalse(kay.user.has_usable_password())
        self.assertEqual(kay.user.full_name, 'Kayode Ade')
        self.assertTrue(TournamentRegistration.objects.filter(tournament=self.t, user=self.existing).exists())

    def test_the_import_gives_the_names_the_check_promised(self):
        preview = intake.apply(self.t, self.rows(), self.columns, commit=False)
        result = intake.apply(self.t, self.rows(), self.columns, commit=True)
        promised = [r['username'] for r in preview['rows'] if r['code'] == 'NEW_PLACEHOLDER']
        given = [r['username'] for r in result['rows'] if r['code'] == 'NEW_PLACEHOLDER']
        self.assertEqual(promised, given)
        self.assertIn('player10_2', given)

    def test_running_it_twice_adds_nobody_twice(self):
        intake.apply(self.t, self.rows(), self.columns, commit=True)
        again = intake.apply(self.t, self.rows(), self.columns, commit=True)
        self.assertFalse(any(r.get('done') for r in again['rows']))

    def test_over_capacity_is_warned_not_refused(self):
        self.t.max_number_of_teams = 3
        self.t.save(update_fields=['max_number_of_teams'])
        result = intake.apply(self.t, self.rows(), self.columns, commit=False)
        self.assertEqual(result['warnings'][0]['code'], 'OVER_CAPACITY')


class DoorTests(TestCase):
    def setUp(self):
        self.org = make_user(20)
        self.stranger = make_user(21)
        self.t = make_tournament(self.org)
        self.base = '/tournament/%s/intake/' % (self.t.slug or self.t.tournament_id)

    def test_signed_out_and_stranger_are_refused(self):
        self.assertEqual(APIClient().post(self.base + 'read/', {'text': PASTE}, format='json').status_code, 401)
        for step in ('read/', 'preview/', 'import/'):
            code = client_for(self.stranger).post(self.base + step, {'text': PASTE}, format='json').status_code
            self.assertEqual(code, 403, step)

    def test_read_preview_import_as_the_organiser(self):
        c = client_for(self.org)
        read = c.post(self.base + 'read/', {'text': PASTE}, format='json').json()
        self.assertEqual(read['status'], 'success')
        self.assertEqual(read['data']['row_count'], 2)
        body = {'rows': read['data']['rows'], 'columns': read['data']['columns']}
        preview = c.post(self.base + 'preview/', body, format='json').json()
        self.assertEqual(preview['data']['counts'], {'new': 2})
        self.assertEqual(TournamentRegistration.objects.filter(tournament=self.t).count(), 0)
        done = c.post(self.base + 'import/', dict(body, save_as='CADE app'), format='json').json()
        self.assertEqual(done['message'], '2 added.')
        self.assertEqual(TournamentRegistration.objects.filter(tournament=self.t).count(), 2)
        saved = RegistrationIntakeMapping.objects.get(owner=self.org, name='CADE app')
        self.assertEqual(saved.columns['Gamer Tag'], 'gamer_tag')

    def test_a_file_upload(self):
        upload = SimpleUploadedFile('list.csv', b'tag,name\nKayKay,Kayode\n', content_type='text/csv')
        res = client_for(self.org).post(self.base + 'read/', {'file': upload}, format='multipart').json()
        self.assertEqual(res['data']['columns'], {'tag': 'gamer_tag', 'name': 'full_name'})

    def test_a_refusal_carries_a_code(self):
        res = client_for(self.org).post(self.base + 'preview/', {'rows': 'nope', 'columns': {}},
                                        format='json')
        self.assertEqual((res.status_code, res.json()['code']), (400, 'ROWS_NOT_A_LIST'))

    def test_a_saved_mapping_fills_the_next_read(self):
        c = client_for(self.org)
        saved = c.post('/tournament/intake/mappings/',
                       {'name': 'CADE app', 'columns': {'Ticket ref': 'ignore', 'Gamer Tag': 'gamer_tag'}},
                       format='json').json()['data']
        read = c.post(self.base + 'read/', {'text': PASTE, 'mapping_id': saved['id']}, format='json').json()
        self.assertEqual(read['data']['columns']['Ticket ref'], 'ignore')
        self.assertEqual(read['data']['mapping_id'], saved['id'])

    def test_mappings_are_private(self):
        mine = RegistrationIntakeMapping.objects.create(owner=self.org, name='m',
                                                        columns={'a': 'gamer_tag'})
        other = client_for(self.stranger)
        self.assertEqual(other.get('/tournament/intake/mappings/').json()['data']['mappings'], [])
        res = other.delete('/tournament/intake/mappings/%d/' % mine.id)
        self.assertEqual(res.status_code, 404)
        self.assertTrue(RegistrationIntakeMapping.objects.filter(pk=mine.id).exists())
