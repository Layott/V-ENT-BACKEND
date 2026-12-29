"""Partner sign-ups: taking an entrant out, team names, and the sender's own id.

Gemini Hub inbox 810 (owner, 29 December 2026: V-ENT gets a way to receive
sign-ups from our site). The partner sends players to
`POST /api/v1/tournaments/<slug or id>/registrations/`; these hold what was
missing there.
"""
import json
from datetime import timedelta

from django.test import Client, TestCase
from django.utils import timezone

from vent_auth import placeholders
from vent_auth.models import Teams, Users
from vent_partners.models import PartnerApiKey
from vent_partners.tests_api import make_partner

from .models import PartnerEntry, SquadMember, TournamentRegistration, TournamentSquad
from .tests import make_tournament, make_user

SCOPE = 'tournaments:registrations:write'
COLUMNS = {'tag': 'gamer_tag', 'team': 'team'}


class _Base(TestCase):
    def setUp(self):
        self.organiser = make_user(8101)
        self.tournament = make_tournament(self.organiser)
        self.auth = self.key()

    def key(self, owner=None, scopes=(SCOPE,)):
        partner = make_partner(owner=owner or self.organiser, approved_scopes=list(scopes))
        _key, secret = PartnerApiKey.issue(partner, scopes=list(scopes))
        return {'HTTP_AUTHORIZATION': 'Bearer %s' % secret}

    def url(self, tournament=None):
        return '/api/v1/tournaments/%s/registrations/' % (tournament or self.tournament).slug

    def send(self, records, auth=None, **extra):
        body = dict({'records': records, 'columns': COLUMNS}, **extra)
        res = Client().generic('POST', self.url(), json.dumps(body), content_type='application/json',
                               **(auth or self.auth))
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()['data']

    def take_out(self, reference, auth=None, tournament=None):
        return Client().delete(self.url(tournament) + reference + '/', **(auth or self.auth))

    def gone(self, username):
        return not TournamentRegistration.objects.filter(
            tournament=self.tournament, user__username=username).exclude(status='withdrawn').exists()


class TakeOutTests(_Base):
    def test_by_outside_id_then_a_repeat_says_already_gone(self):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        res = self.take_out('g-1')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['data'], {'reference': 'g-1', 'outside_id': 'g-1', 'username': 'Kojo',
                                              'team': None, 'already_gone': False})
        self.assertTrue(self.gone('Kojo'))
        again = self.take_out('g-1')
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.json()['data']['already_gone'])

    def test_by_username(self):
        self.send([{'tag': 'Kojo'}])
        self.assertEqual(self.take_out('kojo').status_code, 200)
        self.assertTrue(self.gone('Kojo'))

    def test_somebody_who_signed_up_on_vent_is_never_removed(self):
        member = make_user(8102)
        TournamentRegistration.objects.create(tournament=self.tournament, user=member, status='confirmed')
        line = self.send([{'tag': member.username, 'outside_id': 'g-2'}])['rows'][0]
        self.assertEqual((line['status'], line['ours']), ('already_in', False))
        for reference in (member.username, 'g-2', 'nobody'):
            res = self.take_out(reference)
            self.assertEqual((res.status_code, res.json()['code']), (404, 'ENTRY_NOT_FOUND'), reference)
        self.assertFalse(self.gone(member.username))

    def test_another_partners_entrant_answers_the_same_404(self):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        other = self.key()
        for reference in ('g-1', 'Kojo'):
            self.assertEqual(self.take_out(reference, auth=other).status_code, 404)
        self.assertFalse(self.gone('Kojo'))

    def test_the_scope_the_owner_and_the_method_are_checked(self):
        self.send([{'tag': 'Kojo'}])
        res = self.take_out('Kojo', auth=self.key(scopes=('tournaments:read',)))
        self.assertEqual(res.json()['code'], 'SCOPE_REQUIRED')
        res = self.take_out('Kojo', auth=self.key(owner=make_user(8103)))
        self.assertEqual(res.json()['code'], 'FORBIDDEN')
        self.assertEqual(Client().delete(self.url() + 'Kojo/').status_code, 401)
        self.assertFalse(self.gone('Kojo'))

    def test_refused_once_started(self):
        self.send([{'tag': 'Kojo'}])
        self.tournament.start_date_and_time = timezone.now() - timedelta(minutes=1)
        self.tournament.save(update_fields=['start_date_and_time'])
        res = self.take_out('Kojo')
        self.assertEqual((res.status_code, res.json()['code']), (409, 'TOURNAMENT_STARTED'))
        self.assertFalse(self.gone('Kojo'))

    def test_refused_once_drawn(self):
        self.send([{'tag': 'Kojo'}, {'tag': 'Lola'}])
        a, b = TournamentRegistration.objects.filter(tournament=self.tournament).order_by('pk')
        self.tournament.bracket_matches.create(round_number=1, match_number=1,
                                               participant_1=a, participant_2=b)
        res = self.take_out('Kojo')
        self.assertEqual((res.status_code, res.json()['code']), (409, 'BRACKET_DRAWN'))
        self.assertFalse(self.gone('Kojo'))

    def test_the_place_is_free_again_and_sending_again_puts_them_back(self):
        self.tournament.max_number_of_teams = 1
        self.tournament.save(update_fields=['max_number_of_teams'])
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        self.take_out('g-1')
        data = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        self.assertEqual(data['warnings'], [])
        self.assertEqual(data['rows'][0]['status'], 'new')
        self.assertEqual(data['rows'][0]['username'], 'Kojo')
        self.assertFalse(self.gone('Kojo'))
        self.assertEqual(Users.objects.filter(username__istartswith='kojo').count(), 1)

    def test_an_entry_the_organiser_declined_is_not_brought_back(self):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        TournamentRegistration.objects.filter(tournament=self.tournament).update(
            status='withdrawn', turned_down=True)
        line = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual(line['status'], 'already_in')
        self.assertTrue(self.take_out('g-1').json()['data']['already_gone'])
        line = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((line['status'], line['code']), ('skipped', 'ENTRY_DECLINED'))
        self.assertTrue(self.gone('Kojo'))


    def test_one_the_organiser_put_back_is_no_longer_the_partners(self):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        self.take_out('g-1')
        TournamentRegistration.objects.create(tournament=self.tournament, status='confirmed',
                                              user=Users.objects.get(username='Kojo'))
        for preview in (True, False):
            line = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}], preview=preview)['rows'][0]
            self.assertEqual((line['status'], line['ours']), ('already_in', False), preview)
        self.assertTrue(self.take_out('g-1').json()['data']['already_gone'])
        self.assertFalse(self.gone('Kojo'))


class OutsideIdTests(_Base):
    def test_echoed_stored_and_the_same_id_is_already_in(self):
        first = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((first['outside_id'], first['ours'], first['status']), ('g-1', True, 'new'))
        again = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((again['status'], again['code'], again['username'], again['ours']),
                         ('already_in', 'ALREADY_IN', 'Kojo', True))
        self.assertEqual(PartnerEntry.objects.get().outside_id, 'g-1')

    def test_a_changed_name_renames_the_account_the_intake_made(self):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        preview = self.send([{'tag': 'Kojo FC', 'outside_id': 'g-1'}], preview=True)['rows'][0]
        self.assertEqual((preview['username'], preview['renamed']), ('Kojo_FC', True))
        self.assertTrue(Users.objects.filter(username='Kojo').exists())
        line = self.send([{'tag': 'Kojo FC', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((line['status'], line['username'], line['renamed']), ('already_in', 'Kojo_FC', True))
        self.assertEqual(Users.objects.get(username='Kojo_FC').full_name, 'Kojo_FC')
        self.assertFalse(Users.objects.filter(username='Kojo').exists())
        self.assertNotIn('renamed', self.send([{'tag': 'Kojo FC', 'outside_id': 'g-1'}])['rows'][0])

    def test_an_existing_members_account_is_never_renamed(self):
        member = make_user(8110)
        columns = {'tag': 'gamer_tag', 'user': 'username'}
        self.send([{'tag': 'x', 'user': member.username, 'outside_id': 'g-3'}], columns=columns)
        line = self.send([{'tag': 'Renamed', 'user': member.username, 'outside_id': 'g-3'}],
                         columns=columns)['rows'][0]
        self.assertEqual((line['status'], line['note']), ('already_in', 'NAME_NOT_CHANGED'))
        member.refresh_from_db()
        self.assertEqual(member.username, 'player8110')

    def test_an_account_taken_over_is_never_renamed(self):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])
        user = Users.objects.get(username='Kojo')
        user.set_password('Theirs-now-123')
        user.save()
        line = self.send([{'tag': 'Other', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((line['username'], line['note']), ('Kojo', 'NAME_NOT_CHANGED'))

    def test_two_ids_with_one_name_are_two_people(self):
        rows = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}, {'tag': 'Kojo', 'outside_id': 'g-2'}])['rows']
        self.assertEqual([(r['status'], r['username']) for r in rows], [('new', 'Kojo'), ('new', 'Kojo_2')])
        later = self.send([{'tag': 'Kojo', 'outside_id': 'g-3'}])['rows'][0]
        self.assertEqual((later['status'], later['username']), ('new', 'Kojo_3'))
        again = self.send([{'tag': 'Kojo', 'outside_id': 'g-2'}])['rows'][0]
        self.assertEqual((again['status'], again['username']), ('already_in', 'Kojo_2'))

    def test_an_entrant_sent_before_ids_takes_the_id(self):
        self.send([{'tag': 'Kojo'}])
        line = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((line['status'], line['ours']), ('already_in', True))
        self.assertEqual(PartnerEntry.objects.get().outside_id, 'g-1')

    def test_the_id_is_checked(self):
        for bad in ('a/b', 'x' * 65, 'sp ace'):
            line = self.send([{'tag': 'Kojo', 'outside_id': bad}])['rows'][0]
            self.assertEqual((line['status'], line['code']), ('skipped', 'OUTSIDE_ID_INVALID'), bad)
        self.assertFalse(PartnerEntry.objects.exists())

    def test_twice_in_one_list(self):
        rows = self.send([{'tag': 'Kojo', 'outside_id': 'g-1'}, {'tag': 'Ama', 'outside_id': 'g-1'}])['rows']
        self.assertEqual(rows[1]['code'], 'DUPLICATE_IN_LIST')

    def test_it_can_be_named_by_a_column(self):
        self.send([{'tag': 'Kojo', 'ref': 'g-9'}], columns={'tag': 'gamer_tag', 'ref': 'outside_id'})
        self.assertEqual(PartnerEntry.objects.get().outside_id, 'g-9')


class TeamTests(_Base):
    def setUp(self):
        super().setUp()
        self.tournament.team_size = 2
        self.tournament.tournament_access = 'team'
        self.tournament.save(update_fields=['team_size', 'tournament_access'])

    def records(self, *pairs):
        return [{'tag': tag, 'team': team, 'outside_id': 'g-' + tag} for tag, team in pairs]

    def test_players_sharing_a_name_become_one_team(self):
        records = self.records(('Ama', 'Lions'), ('Kojo', 'lions '), ('Lola', 'Hawks'))
        preview = self.send(records, preview=True)
        self.assertFalse(TournamentSquad.objects.exists())
        self.assertEqual([(t['name'], t['status'], t['players'], t['size']) for t in preview['teams']],
                         [('Lions', 'new', 2, 2), ('Hawks', 'new', 1, 2)])
        data = self.send(records)
        self.assertEqual([r['team'] for r in data['rows']], ['Lions', 'Lions', 'Hawks'])
        self.assertEqual(TournamentRegistration.objects.filter(tournament=self.tournament,
                                                               squad__isnull=False).count(), 2)
        self.assertFalse(TournamentRegistration.objects.filter(tournament=self.tournament,
                                                               user__isnull=False).exists())
        self.assertEqual(SquadMember.objects.filter(squad__name='Lions').count(), 2)

    def test_a_second_send_joins_the_team_and_adds_nobody_twice(self):
        self.send(self.records(('Ama', 'Lions')))
        data = self.send(self.records(('Ama', 'Lions'), ('Kojo', 'LIONS')))
        self.assertEqual([r['status'] for r in data['rows']], ['already_in', 'new'])
        self.assertEqual(data['teams'][0], {'name': 'Lions', 'status': 'existing', 'code': '',
                                            'players': 2, 'size': 2})
        self.assertEqual(TournamentSquad.objects.count(), 1)

    def test_a_full_team_takes_nobody_more(self):
        data = self.send(self.records(('Ama', 'Lions'), ('Kojo', 'Lions'), ('Lola', 'Lions')))
        self.assertEqual((data['rows'][2]['status'], data['rows'][2]['code']), ('skipped', 'TEAM_FULL'))
        self.assertFalse(Users.objects.filter(username='Lola').exists())

    def test_somebody_elses_team_name_is_never_joined(self):
        TournamentSquad.objects.create(tournament=self.tournament, name='Lions')
        owner = make_user(8120)
        from vent_auth.models import Games
        club = Teams.objects.create(team_name='Hawks', team_owner=owner, team_creator=owner,
                                    game=Games.objects.create(game_title='G810'),
                                    penalty_points=0, number_of_members=1)
        TournamentRegistration.objects.create(tournament=self.tournament, team=club, status='confirmed')
        data = self.send(self.records(('Ama', 'lions'), ('Kojo', 'Hawks')))
        self.assertEqual([r['code'] for r in data['rows']], ['TEAM_NOT_YOURS', 'TEAM_NOT_YOURS'])
        self.assertEqual([t['status'] for t in data['teams']], ['refused', 'refused'])
        self.assertFalse(SquadMember.objects.exists())
        self.send(self.records(('Zed', 'Owls')))
        line = self.send(self.records(('Ama', 'Owls')), auth=self.key())['rows'][0]
        self.assertEqual(line['code'], 'TEAM_NOT_YOURS')

    def test_taking_out_players_withdraws_the_empty_team_and_they_can_return(self):
        self.send(self.records(('Ama', 'Lions'), ('Kojo', 'Lions')))
        reg = TournamentRegistration.objects.get(tournament=self.tournament)
        res = self.take_out('g-Ama')
        self.assertEqual((res.status_code, res.json()['data']['team']), (200, 'Lions'))
        reg.refresh_from_db()
        self.assertEqual((reg.status, SquadMember.objects.count()), ('confirmed', 1))
        self.take_out('g-Kojo')
        reg.refresh_from_db()
        self.assertEqual(reg.status, 'withdrawn')
        self.send(self.records(('Ama', 'Lions')))
        reg.refresh_from_db()
        self.assertEqual((reg.status, SquadMember.objects.count()), ('confirmed', 1))

    def test_a_changed_team_is_said_not_done(self):
        self.send(self.records(('Ama', 'Lions')))
        line = self.send(self.records(('Ama', 'Hawks')))['rows'][0]
        self.assertEqual((line['status'], line['team'], line['note']),
                         ('already_in', 'Lions', 'TEAM_NOT_CHANGED'))
        self.assertFalse(TournamentSquad.objects.filter(name='Hawks').exists())

    def test_capacity_counts_teams(self):
        self.tournament.max_number_of_teams = 1
        self.tournament.save(update_fields=['max_number_of_teams'])
        data = self.send(self.records(('Ama', 'Lions'), ('Kojo', 'Lions')))
        self.assertEqual(data['warnings'], [])
        data = self.send(self.records(('Lola', 'Hawks')), preview=True)
        self.assertEqual(data['warnings'], [{'code': 'OVER_CAPACITY', 'cap': 1, 'total': 2}])


class OldAnswerTests(_Base):
    def test_a_list_without_the_new_things_answers_as_before(self):
        data = self.send([{'tag': 'Kojo', 'team': 'Lions'}, {'tag': 'Kojo'}])
        self.assertEqual(data, {
            'rows': [
                {'row': 1, 'name': 'Kojo', 'status': 'new', 'code': 'NEW_PLACEHOLDER', 'username': 'Kojo',
                 'note': '', 'done': True},
                {'row': 2, 'name': 'Kojo', 'status': 'duplicate', 'code': 'DUPLICATE_IN_LIST', 'username': '',
                 'note': ''}],
            'counts': {'new': 1, 'duplicate': 1}, 'warnings': [], 'committed': True})
        self.assertFalse(TournamentSquad.objects.exists())
        again = self.send([{'tag': 'Kojo'}])
        self.assertEqual(again['rows'][0], {'row': 1, 'name': 'Kojo', 'status': 'already_in',
                                            'code': 'ALREADY_IN', 'username': 'Kojo', 'note': ''})
