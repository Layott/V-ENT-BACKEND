"""Faults found reviewing partner sign-ups. The collation and locking ones only
show on MySQL, so run this file there as well as on sqlite."""
import json
import threading
import unittest
from unittest import mock

from django.db import connection, connections, transaction
from django.db.models.query import QuerySet
from django.test import Client, TransactionTestCase
from django.utils import timezone

from vent_auth.models import LoginEvent, Users

from .models import PartnerEntry, SquadMember, TournamentRegistration, TournamentSquad
from .tests import client_for, make_tournament, make_user
from .tests_partner_entries import COLUMNS, SCOPE, _Base

WITH_USER = {'tag': 'gamer_tag', 'user': 'username', 'team': 'team'}


class IdCaseTests(_Base):
    def test_ids_that_differ_only_in_case_are_two_people(self):
        rows = self.send([{'tag': 'Ama', 'outside_id': 'm-aB'}, {'tag': 'Kojo', 'outside_id': 'm-Ab'}])['rows']
        self.assertEqual([(r['status'], r.get('done')) for r in rows], [('new', True), ('new', True)])
        self.assertEqual(PartnerEntry.objects.count(), 2)
        self.assertEqual(self.take_out('m-ab').status_code, 404)
        self.assertEqual(self.take_out('m-Ab').json()['data']['username'], 'Kojo')
        self.assertFalse(self.gone('Ama'))


class AfterRemovalTests(_Base):
    def test_a_member_taken_out_can_still_sign_up_on_vent(self):
        member = make_user(8201)
        self.send([{'user': member.username, 'outside_id': 'g-1'}], columns=WITH_USER)
        self.assertEqual(self.take_out('g-1').status_code, 200)
        res = client_for(member).post('/tournament/join-tournament/',
                                      {'tournament_id': self.tournament.slug}, format='json')
        self.assertIn(res.status_code, (200, 201), res.content)
        self.assertEqual(TournamentRegistration.objects.get(user=member).status, 'confirmed')
        # Their own sign-up now: the partner can neither take it out nor claim it.
        self.assertTrue(self.take_out('g-1').json()['data']['already_gone'])
        line = self.send([{'user': member.username, 'outside_id': 'g-1'}], columns=WITH_USER)['rows'][0]
        self.assertEqual((line['status'], line['ours']), ('already_in', False))
        self.assertFalse(self.gone(member.username))

    def test_an_account_match_comes_back_under_a_new_id(self):
        member = make_user(8202)
        self.send([{'user': member.username, 'outside_id': 'old'}], columns=WITH_USER)
        self.take_out('old')
        line = self.send([{'user': member.username, 'outside_id': 'new'}], columns=WITH_USER)['rows'][0]
        self.assertEqual((line['status'], line.get('done')), ('match', True), line)
        self.assertFalse(self.gone(member.username))
        self.assertFalse(self.take_out('new').json()['data']['already_gone'])


class ClosedToNewTests(_Base):
    """A partner cannot take out after the draw or the start, so it cannot add then either."""

    def draw(self):
        from .models import BracketMatch
        BracketMatch.objects.create(tournament=self.tournament, round_number=1, match_number=1)

    def check(self, code):
        rows = self.send([{'tag': 'Ama', 'outside_id': 'g-1'}, {'tag': 'Late', 'outside_id': 'g-2'}])['rows']
        self.assertEqual((rows[0]['status'], rows[0]['ours']), ('already_in', True))
        self.assertEqual((rows[1]['status'], rows[1]['code'], rows[1]['username']), ('skipped', code, ''))
        self.assertFalse(Users.objects.filter(username='Late').exists())
        preview = self.send([{'tag': 'Late', 'outside_id': 'g-2'}], preview=True)['rows'][0]
        self.assertEqual(preview['code'], code)
        # A plain list, with no id of the sender's own, answers as it always did.
        self.assertEqual(self.send([{'tag': 'Walkin'}])['rows'][0]['status'], 'new')

    def test_a_drawn_bracket_takes_nobody_new(self):
        self.send([{'tag': 'Ama', 'outside_id': 'g-1'}])
        self.draw()
        self.check('BRACKET_DRAWN')

    def test_one_taken_out_stays_out_and_keeps_their_name(self):
        self.send([{'tag': 'Ama', 'outside_id': 'g-1'}])
        self.take_out('g-1')
        self.draw()
        row = self.send([{'tag': 'Renamed', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((row['status'], row['code']), ('skipped', 'BRACKET_DRAWN'))
        self.assertTrue(Users.objects.filter(username='Ama').exists())
        self.assertFalse(Users.objects.filter(username='Renamed').exists())

    def test_a_started_tournament_takes_nobody_new(self):
        self.send([{'tag': 'Ama', 'outside_id': 'g-1'}])
        self.tournament.status = 'live'
        self.tournament.save(update_fields=['status'])
        self.check('TOURNAMENT_STARTED')


class ClaimedAccountTests(_Base):
    def claimed(self, **how):
        self.send([{'tag': 'Kojo', 'outside_id': 'g-1', 'mail': 'kojo@real.co'}],
                  columns={'tag': 'gamer_tag', 'mail': 'email'})
        user = Users.objects.get(username='Kojo')
        for key, value in how.items():
            setattr(user, key, value)
        user.save()
        return user

    def check(self, user):
        line = self.send([{'tag': 'Other', 'outside_id': 'g-1'}])['rows'][0]
        self.assertEqual((line['username'], line.get('note')), ('Kojo', 'NAME_NOT_CHANGED'))
        user.refresh_from_db()
        self.assertEqual(user.username, 'Kojo')

    def test_taken_over_with_google_and_signed_out_again(self):
        self.check(self.claimed(provider_id='google-sub-1'))

    def test_taken_over_by_signing_in_without_a_password(self):
        user = self.claimed()
        LoginEvent.objects.create(user=user, method='discord')
        self.check(user)

    def test_signed_in_now(self):
        self.check(self.claimed(login_session_created_at=timezone.now()))


class SidesTests(_Base):
    def setUp(self):
        super().setUp()
        self.tournament.team_size = 2
        self.tournament.tournament_access = 'team'
        self.tournament.save(update_fields=['team_size', 'tournament_access'])

    def test_names_the_database_holds_equal_share_one_teams_places(self):
        records = [{'tag': t, 'team': team, 'outside_id': 'g-' + t}
                   for t, team in (('Ama', 'Lions'), ('Kojo', 'Lions'), ('Lola', 'L\u00edons'))]
        preview = self.send(records, preview=True)
        data = self.send(records)
        if connection.vendor == 'mysql':
            self.assertEqual(preview['rows'][2]['code'], 'TEAM_FULL')
            self.assertEqual(data['rows'][2]['code'], 'TEAM_FULL')
        for squad in TournamentSquad.objects.all():
            self.assertLessEqual(squad.members.count(), 2, squad.name)

    def test_coming_back_never_puts_them_on_a_second_side(self):
        records = [{'tag': 'Ama', 'team': 'Lions', 'outside_id': 'g-1'}]
        self.send(records)
        self.take_out('g-1')
        user = Users.objects.get(username='Ama')
        other = TournamentSquad.objects.create(tournament=self.tournament, name='Hawks')
        SquadMember.objects.create(squad=other, user=user)
        TournamentRegistration.objects.create(tournament=self.tournament, squad=other, status='confirmed')
        for team in ('Lions', ''):
            line = self.send([{'tag': 'Ama', 'team': team, 'outside_id': 'g-1'}])['rows'][0]
            self.assertEqual((line['status'], line['ours']), ('already_in', False), line)
        self.assertEqual(SquadMember.objects.filter(user=user).count(), 1)
        self.assertFalse(TournamentRegistration.objects.filter(user=user).exists())


class OrganiserTookThemOutTests(_Base):
    """The organiser's removal is a decision: the partner's next list, or a
    DELETE and then the list, does not undo it."""

    def setUp(self):
        super().setUp()
        self.tournament.team_size = 2
        self.tournament.save()
        self.sent = [{'tag': 'Kojo', 'team': 'Lions', 'outside_id': 'g-1'},
                     {'tag': 'Ama', 'team': 'Lions', 'outside_id': 'g-2'}]
        self.send(self.sent)

    def names(self):
        return sorted(SquadMember.objects.filter(squad__tournament=self.tournament)
                      .values_list('user__username', flat=True))

    def codes(self, records):
        return [(r['status'], r['code']) for r in self.send(records)['rows']]

    def test_a_deleted_team_stays_deleted(self):
        TournamentSquad.objects.get(tournament=self.tournament).delete()
        out = [('skipped', 'ENTRY_DECLINED')] * 2
        self.assertEqual(self.codes(self.sent), out)
        self.assertEqual(self.codes([{'tag': 'Kojo', 'team': 'Lions'}, {'tag': 'Ama', 'team': 'Lions'}]), out)
        res = self.take_out('g-1')
        self.assertTrue(res.json()['data']['already_gone'])
        self.assertEqual(self.codes(self.sent), out)
        self.assertEqual(self.names(), [])

    def test_somebody_new_may_still_use_the_name(self):
        TournamentSquad.objects.get(tournament=self.tournament).delete()
        self.send(self.sent + [{'tag': 'Efua', 'team': 'Lions', 'outside_id': 'g-3'}])
        self.assertEqual(self.names(), ['Efua'])

    def test_one_taken_out_of_the_team_stays_out(self):
        SquadMember.objects.get(user__username='Kojo').delete()
        want = [('skipped', 'ENTRY_DECLINED'), ('already_in', 'ALREADY_IN')]
        self.assertEqual(self.codes(self.sent), want)
        self.assertTrue(self.take_out('g-1').json()['data']['already_gone'])
        self.assertEqual(self.codes(self.sent), want)
        self.assertEqual(self.names(), ['Ama'])

    def test_a_member_matched_by_account_stays_out_too(self):
        member = make_user(8155)
        row = [{'tag': member.username, 'team': 'Tigers'}]
        self.send(row)
        TournamentSquad.objects.get(tournament=self.tournament, name='Tigers').delete()
        self.assertEqual(self.codes(row), [('skipped', 'ENTRY_DECLINED')])

    def test_in_again_by_the_organiser_is_already_in(self):
        TournamentSquad.objects.get(tournament=self.tournament).delete()
        kojo = Users.objects.get(username='Kojo')
        TournamentRegistration.objects.create(tournament=self.tournament, user=kojo, status='confirmed')
        self.assertEqual(self.codes(self.sent[:1]), [('already_in', 'ALREADY_IN')])

    def test_the_partners_own_removal_can_still_be_undone(self):
        self.assertFalse(self.take_out('g-1').json()['data']['already_gone'])
        self.send(self.sent)
        self.assertEqual(self.names(), ['Ama', 'Kojo'])


class NoNameTests(_Base):
    def test_an_id_with_no_name_is_not_a_new_player(self):
        before = Users.objects.count()
        for preview in (True, False):
            line = self.send([{'tag': '', 'outside_id': 'g-1'}], preview=preview)['rows'][0]
            self.assertEqual((line['status'], line['code']), ('skipped', 'NO_NAME'), line)
        self.assertEqual(Users.objects.count(), before)
        # Somebody already here is still known by the id alone.
        self.send([{'tag': 'Ama', 'outside_id': 'g-2'}])
        line = self.send([{'tag': '', 'outside_id': 'g-2'}])['rows'][0]
        self.assertEqual((line['status'], line['username']), ('already_in', 'Ama'), line)


class DrawTakesTheLockTests(_Base):
    """A take out or an addition holds the tournament's row, so every draw must."""

    def test_drawing_a_stage_holds_the_tournament(self):
        from . import stage_engine
        from .models import Tournament, TournamentStage
        stage = TournamentStage.objects.create(tournament=self.tournament, order=1, label='One',
                                               format='single_elimination')
        locked = []
        real = QuerySet.select_for_update

        def spy(queryset, *args, **kwargs):
            locked.append(queryset.model)
            return real(queryset, *args, **kwargs)

        with mock.patch.object(QuerySet, 'select_for_update', spy), transaction.atomic():
            with self.assertRaises(stage_engine.StageEngineError):   # nobody to draw
                stage_engine.draw(stage, self.organiser)
        self.assertIn(Tournament, locked)


@unittest.skipUnless(connection.vendor == 'mysql', 'row locks are MySQL')
class AtTheSameMomentTests(TransactionTestCase):
    """Two calls released together against one tournament, several rounds."""
    ROUNDS = 6

    def setUp(self):
        self.organiser = make_user(8301)
        self.auth = _Base.key(self)

    url = _Base.url

    def together(self, *calls):
        gate = threading.Barrier(len(calls))
        said = [None] * len(calls)

        def run(n, call):
            try:
                gate.wait()
                res = call()
                said[n] = (res.status_code, res.json())
            except Exception as exc:                        # noqa: BLE001
                said[n] = (0, repr(exc))
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(n, c)) for n, c in enumerate(calls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        for code, body in said:
            self.assertEqual(code, 200, body)
        return [body['data'] for _code, body in said]

    def post(self, tournament, records):
        body = json.dumps({'records': records, 'columns': COLUMNS})
        return lambda: Client().generic('POST', self.url(tournament), body,
                                        content_type='application/json', **self.auth)

    def fresh(self, size=1):
        t = make_tournament(self.organiser)
        t.team_size = size
        t.save(update_fields=['team_size'])
        return t

    def test_the_same_id_twice(self):
        for n in range(self.ROUNDS):
            t = self.fresh()
            row = [{'tag': 'Same%d' % n, 'outside_id': 'g-1'}]
            a, b = self.together(self.post(t, row), self.post(t, row))
            self.assertEqual(sorted([a['rows'][0]['status'], b['rows'][0]['status']]), ['already_in', 'new'])
            self.assertEqual(t.registrations.count(), 1)
            self.assertEqual(Users.objects.filter(username__startswith='Same%d' % n).count(), 1)

    def test_the_last_place_in_a_team(self):
        for n in range(self.ROUNDS):
            t = self.fresh(size=2)
            self.post(t, [{'tag': 'First%d' % n, 'team': 'Lions'}])()
            a, b = self.together(self.post(t, [{'tag': 'Aa%d' % n, 'team': 'Lions'}]),
                                 self.post(t, [{'tag': 'Bb%d' % n, 'team': 'Lions'}]))
            self.assertEqual(sorted([a['rows'][0]['code'], b['rows'][0]['code']]),
                             ['NEW_PLACEHOLDER', 'TEAM_FULL'])
            self.assertEqual(SquadMember.objects.filter(squad__tournament=t).count(), 2)

    def test_a_delete_against_a_resend(self):
        for n in range(self.ROUNDS):
            t = self.fresh()
            row = [{'tag': 'Back%d' % n, 'outside_id': 'g-1'}]
            self.post(t, row)()
            self.together(self.post(t, row),
                          lambda: Client().delete(self.url(t) + 'g-1/', **self.auth))
            entry = PartnerEntry.objects.get(tournament=t)
            left = list(t.registrations.values_list('status', flat=True))
            self.assertEqual(left, ['confirmed'] if entry.removed_at is None else [], entry.removed_at)

    def test_one_new_name_into_two_tournaments(self):
        for n in range(self.ROUNDS * 2):
            a, b = self.fresh(), self.fresh()
            row = [{'tag': 'Twin%d' % n, 'outside_id': 'g-1'}]
            got = self.together(self.post(a, row), self.post(b, row))
            self.assertEqual([g['rows'][0].get('done') for g in got], [True, True], got)
