"""The create wizard and the Edit screen, server side (inbox 720, package B2).

One publish on 24 December sent team_size 1 for a Duo, 8 as the fewest for a
4 team tournament, `teams` and `virtual` where the model says `team` and
`online`, and a Naira prize the public page read as coins. These hold the
server half: one spelling, one capacity, a draft that comes back whole, and the
linked event.
"""
import importlib
import json
from datetime import timedelta

from django.apps import apps
from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games
from vent_event.models import Event, EventTournamentLink

from .models import Tournament
from .tests_admin_override import a_user as a_staff_user
from .tests_draft_round_trip import a_user


class Base(TestCase):
    def setUp(self):
        self.organiser, self.auth = a_user('b2_org')
        Games.objects.create(game_title='EA FC B2')
        now = timezone.now()
        self.body = {
            'tournament_title': 'B2 Probe',
            'game': 'EA FC B2',
            'tournament_description': 'probe',
            'tournament_type': 'online',
            'start_date_and_time': (now + timedelta(days=7)).isoformat(),
            'end_date_and_time': (now + timedelta(days=8)).isoformat(),
            'bracket_type': 'single_elimination',
            'entry_type': 'Free',
            'tournament_visibility': 'public',
            'tournament_access': 'team',
            'team_size': '2',
            'max_number_of_participants': '4',
            'is_draft': '0',
        }

    def create(self, drop=(), **overrides):
        body = dict(self.body, **overrides)
        for key in drop:
            body.pop(key, None)
        return self.client.post('/tournament/create-tournament/', body, **self.auth)

    def made(self, **kwargs):
        res = self.create(**kwargs)
        self.assertEqual(res.status_code, 201, res.content[:400])
        return Tournament.objects.get(tournament_id=res.data['data']['tournament_id'])

    def edit(self, tournament, **body):
        return self.client.put('/tournament/edit-tournament/%s/' % tournament.pk, body,
                               content_type='application/json', **self.auth)

    def view(self, tournament, auth=None):
        res = self.client.get('/tournament/view-tournament/%s/' % tournament.pk,
                              **(self.auth if auth is None else auth))
        self.assertEqual(res.status_code, 200, res.content[:400])
        data = res.data['data']
        return data.get('tournament') or data


class SpellingTests(Base):
    def test_the_old_words_are_stored_as_the_models_own(self):
        for sent, stored in (('teams', 'team'), ('individuals', 'individual'),
                             ('both', 'team_and_individual')):
            t = self.made(tournament_title='A %s' % sent, tournament_access=sent)
            self.assertEqual(t.tournament_access, stored)
        t = self.made(tournament_title='V', tournament_type='virtual')
        self.assertEqual(t.tournament_type, 'online')

    def test_an_unknown_word_is_refused_with_a_code(self):
        for field, code in (('tournament_access', 'INVALID_ENTRY_KIND'),
                            ('tournament_type', 'INVALID_PLAY_TYPE')):
            res = self.create(**{field: 'nobody'})
            self.assertEqual(res.status_code, 400, res.content[:300])
            self.assertEqual(res.data['code'], code)
            self.assertEqual(res.data['field'], field)
        self.assertFalse(Tournament.objects.exists())

    def test_edit_reads_the_same_words(self):
        t = self.made()
        res = self.edit(t, tournament_access='individuals', tournament_type='virtual')
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual((t.tournament_access, t.tournament_type), ('individual', 'online'))
        res = self.edit(t, tournament_access='nobody')
        self.assertEqual(res.data['code'], 'INVALID_ENTRY_KIND')

    def test_an_old_link_still_filters(self):
        self.made()
        for word in ('team', 'teams'):
            res = self.client.get('/tournament/search-tournament/', {'access': word})
            self.assertEqual(res.status_code, 200, res.content[:300])
            self.assertIn('B2 Probe', res.content.decode())

    def test_the_migration_corrects_stored_rows(self):
        t = self.made()
        Tournament.objects.filter(pk=t.pk).update(
            tournament_access='teams', tournament_type='virtual',
            max_number_of_teams=None, player_size=16)
        migration = importlib.import_module(
            'vent_tournament.migrations.0097_wizard_answers_and_one_spelling')
        migration.correct_rows(apps, None)
        t.refresh_from_db()
        self.assertEqual((t.tournament_access, t.tournament_type), ('team', 'online'))
        self.assertEqual((t.max_number_of_teams, t.player_size), (16, 16))


class CapacityTests(Base):
    def test_the_fewest_is_what_the_format_needs(self):
        t = self.made()
        self.assertEqual(t.min_number_of_teams, 2)
        t = self.made(tournament_title='DE', bracket_type='double_elimination')
        self.assertEqual(t.min_number_of_teams, 4)

    def test_the_organisers_fewest_wins(self):
        t = self.made(min_number_of_participants='3')
        self.assertEqual(t.min_number_of_teams, 3)
        t = self.made(tournament_title='Blank', min_number_of_participants='')
        self.assertEqual(t.min_number_of_teams, 2)

    def test_the_fewest_cannot_pass_the_places(self):
        res = self.create(min_number_of_participants='8')
        self.assertEqual(res.data.get('code'), 'MIN_ABOVE_MAX', res.content[:300])

    def test_places_below_what_the_format_needs_are_refused(self):
        res = self.create(bracket_type='double_elimination', max_number_of_participants='3')
        self.assertEqual(res.data.get('code'), 'PLACES_TOO_FEW', res.content[:300])
        self.assertEqual(res.data['data']['needed'], 4)

    def test_no_places_sent_is_empty_not_zero(self):
        t = self.made(drop=('max_number_of_participants',))
        self.assertIsNone(t.max_number_of_teams)
        self.assertIsNone(t.player_size)

    def test_every_name_for_places_moves_both_columns(self):
        t = self.made()
        for name, value in (('player_size', 6), ('max_number_of_teams', 8),
                            ('max_number_of_participants', 10)):
            res = self.edit(t, **{name: value})
            self.assertEqual(res.status_code, 200, res.content[:300])
            t.refresh_from_db()
            self.assertEqual((t.max_number_of_teams, t.player_size), (value, value), name)

    def test_the_one_that_changed_wins_when_both_are_sent(self):
        t = self.made()
        res = self.edit(t, player_size=4, max_number_of_teams=12)
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual((t.max_number_of_teams, t.player_size), (12, 12))
        res = self.edit(t, player_size=6, max_number_of_teams=12)
        t.refresh_from_db()
        self.assertEqual((t.max_number_of_teams, t.player_size), (6, 6))


class EntryFeeTests(Base):
    def test_a_continued_draft_can_change_free_and_paid(self):
        t = self.made(is_draft='1')
        res = self.edit(t, entry_type='Paid', entry_fee_price='5')
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual((t.entry_fee, str(t.entry_fee_price)), ('Paid', '5.00'))
        res = self.edit(t, entry_type='Free', entry_fee_price='5')
        t.refresh_from_db()
        self.assertEqual((t.entry_fee, str(t.entry_fee_price)), ('Free', '0.00'))


class ContinuedDraftPrizeTests(Base):
    def test_an_empty_prize_table_does_not_wipe_the_winner_figure(self):
        t = self.made(is_draft='1')
        res = self.edit(t, prize_type='winner-takes-all', prize_currency='NGN',
                        winner_prize='5000', prize_data='[]')
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = self.view(t)
        self.assertEqual((data['prize_type'], data['winner_prize'], data['prize_currency']),
                         ('winner_takes_all', '5000.00', 'NGN'))

    def test_the_pool_in_coins_follows_the_pool_typed(self):
        t = self.made(is_draft='1')
        res = self.edit(t, prize_currency='NGN', prize_pool_total='10000')
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual(int(t.prize_pool_total_vc), 10)

    def test_no_prize_takes_the_rows_off(self):
        t = self.made(is_draft='1', prize_type='winner_takes_all', winner_prize='7')
        res = self.edit(t, prize_type='no_prize')
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertFalse(t.prize_distributions.exists())


class SponsorLogoTests(Base):
    def test_a_logo_goes_to_the_sponsor_it_names(self):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        from PIL import Image
        import tempfile

        picture = io.BytesIO()
        Image.new('RGB', (4, 4)).save(picture, 'PNG')
        with override_settings(MEDIA_ROOT=tempfile.mkdtemp()):
            t = self.made(
                sponsor_names=json.dumps(['First', 'Second']),
                sponsor_logo_index=json.dumps([1]),
                sponsor_logos=SimpleUploadedFile('b.png', picture.getvalue(), 'image/png'))
            logos = {s.name: bool(s.logo) for s in t.sponsors.all()}
        self.assertEqual(logos, {'First': False, 'Second': True})


class EditScreenReadsTests(Base):
    def test_the_payload_says_how_scores_become_final_and_if_drawn(self):
        t = self.made(score_confirmation_mode='organizer_only')
        data = self.view(t)
        self.assertEqual(data.get('score_confirmation_mode'), 'organizer_only')
        self.assertIs(data.get('bracket_drawn'), False)


class TeamSizeTests(Base):
    def test_a_word_is_an_error_on_the_field_never_a_one(self):
        res = self.create(team_size='duo')
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertEqual(res.data.get('field'), 'team_size')
        self.assertFalse(Tournament.objects.exists())

    def test_teams_cannot_publish_with_a_blank_team_size(self):
        res = self.create(team_size='')
        self.assertEqual(res.data.get('code'), 'TEAM_SIZE_REQUIRED', res.content[:300])

    def test_one_player_entries_are_one(self):
        t = self.made(tournament_access='individual', team_size='4')
        self.assertEqual(t.team_size, 1)


class DraftTests(Base):
    def test_a_name_is_enough_to_save_a_draft(self):
        res = self.client.post('/tournament/create-tournament/',
                               {'tournament_title': 'Only a name', 'is_draft': '1'}, **self.auth)
        self.assertEqual(res.status_code, 201, res.content[:300])
        t = Tournament.objects.get(tournament_title='Only a name')
        self.assertIsNone(t.start_date_and_time)
        self.assertIsNone(t.tournament_game)
        self.view(t)
        res = self.client.get('/tournament/view-user-drafted-tournaments/', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        res = self.edit(t, tournament_title='Still a draft', start_date_and_time='')
        self.assertEqual(res.status_code, 200, res.content[:300])

    def drafts(self):
        res = self.client.get('/tournament/view-user-drafted-tournaments/', **self.auth)
        return {row['tournament_title']: row['missing'] for row in res.data['data']}

    def test_the_drafts_page_says_what_publishing_will_refuse(self):
        self.client.post('/tournament/create-tournament/',
                         {'tournament_title': 'Only a name', 'is_draft': '1'}, **self.auth)
        t = Tournament.objects.get(tournament_title='Only a name')
        missing = self.drafts()['Only a name']
        self.assertIn('game', missing)
        self.assertIn('dates', missing)
        self.assertEqual(self.edit(t, is_draft=False).status_code, 400)
        ready = self.made(is_draft='1')
        for name, column in (('game', 'tournament_game'), ('dates', 'end_date_and_time')):
            kept = getattr(ready, column)
            setattr(ready, column, None)
            ready.save()
            self.assertEqual(self.drafts()[ready.tournament_title], [name])
            self.assertEqual(self.edit(ready, is_draft=False).status_code, 400, name)
            setattr(ready, column, kept)
            ready.save()
        self.assertEqual(self.drafts()[ready.tournament_title], [])
        res = self.edit(ready, is_draft=False)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_a_rename_answers_the_new_address(self):
        t = self.made()
        res = self.edit(t, tournament_title='Another name altogether')
        self.assertEqual(res.data['data']['slug'], 'another-name-altogether')

    def test_no_name_is_a_coded_refusal(self):
        res = self.create(tournament_title='', is_draft='1')
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertEqual(res.data['code'], 'TITLE_REQUIRED')

    def test_publishing_still_needs_the_dates_and_the_game(self):
        res = self.create(drop=('start_date_and_time',))
        self.assertEqual(res.data.get('code'), 'DATES_REQUIRED', res.content[:300])
        res = self.create(drop=('game',))
        self.assertEqual(res.data.get('code'), 'GAME_REQUIRED', res.content[:300])
        t = self.made(drop=('start_date_and_time', 'game'), is_draft='1')
        res = self.edit(t, is_draft=False)
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertIn(res.data['code'], ('GAME_REQUIRED', 'DATES_REQUIRED'))
        t.refresh_from_db()
        self.assertTrue(t.is_draft)

    def test_a_published_tournament_cannot_lose_its_dates(self):
        t = self.made()
        res = self.edit(t, start_date_and_time='')
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertEqual(res.data['code'], 'DATES_REQUIRED')

    def test_publishing_with_a_blank_entry_type_is_refused(self):
        res = self.create(entry_type='')
        self.assertEqual(res.data.get('code'), 'ENTRY_FEE_CHOICE_REQUIRED', res.content[:300])

    def test_a_full_draft_comes_back_field_by_field(self):
        answers = {'hide_location': True, 'scheduleType': 'recurring',
                   'recurrenceFrequency': 'weekly', 'endCriteria': 'number_cycle',
                   'number_cycle': '4'}
        t = self.made(
            is_draft='1', entry_type='Paid', entry_fee_price='5',
            prize_type='winner_takes_all', prize_currency='NGN', winner_prize='5000',
            team_size='4', max_number_of_participants='16',
            sponsor_names=json.dumps(['Acme', 'b2_org']),
            sponsor_types=json.dumps(['individual', 'user']),
            sponsor_usernames=json.dumps(['', 'b2_org']),
            tiktok_link='https://tiktok.com/@b2', bigolive_link='https://bigo.tv/b2',
            facebook_link='https://facebook.com/b2',
            wizard_answers=json.dumps(answers),
        )
        data = self.view(t)
        for key, value in (
            ('tournament_access', 'team'), ('tournament_type', 'online'),
            ('entry_fee', 'Paid'), ('entry_fee_price', '5.00'),
            ('prize_type', 'winner_takes_all'), ('prize_currency', 'NGN'),
            ('winner_prize', '5000.00'), ('team_size', 4),
            ('max_number_of_teams', 16), ('player_size', 16),
            ('tiktok_link', 'https://tiktok.com/@b2'),
            ('bigolive_link', 'https://bigo.tv/b2'),
            ('facebook_link', 'https://facebook.com/b2'),
        ):
            self.assertEqual(data.get(key), value, key)
        self.assertEqual(
            [(s['name'], s.get('type'), s.get('username')) for s in data['sponsors']],
            [('Acme', 'individual', ''), ('b2_org', 'user', 'b2_org')])
        self.assertEqual(data['wizard_answers'], answers)

    def test_the_answers_are_the_organisers_alone(self):
        t = self.made(wizard_answers=json.dumps({'hide_location': True, 'evil': 'x'}))
        self.assertEqual(t.wizard_answers, {'hide_location': True})
        _other, auth = a_user('b2_other')
        self.assertNotIn('wizard_answers', self.view(t, auth=auth))


class LinkedEventTests(Base):
    def event(self, creator):
        return Event.objects.create(name='B2 Con', creator=creator, event_type='virtual')

    def test_publishing_links_an_event_the_organiser_runs(self):
        event = self.event(self.organiser)
        t = self.made(wizard_answers=json.dumps({'linked_event': event.slug}))
        self.assertEqual(EventTournamentLink.objects.get(tournament=t).event_id, event.pk)

    def test_a_draft_is_linked_when_it_is_published(self):
        event = self.event(self.organiser)
        t = self.made(is_draft='1', wizard_answers=json.dumps({'linked_event': event.slug}))
        self.assertFalse(EventTournamentLink.objects.exists())
        res = self.edit(t, is_draft=False)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(EventTournamentLink.objects.get(tournament=t).event_id, event.pk)

    def test_somebody_elses_event_is_not_linked(self):
        stranger, _auth = a_user('b2_stranger')
        event = self.event(stranger)
        res = self.create(wizard_answers=json.dumps({'linked_event': event.slug}))
        self.assertEqual(res.status_code, 403, res.content[:300])
        self.assertEqual(res.data['code'], 'EVENT_NOT_YOURS')
        self.assertFalse(Tournament.objects.exists())


class ReviewRoundOneTests(Base):
    def test_a_resave_that_says_nothing_of_the_fewest_keeps_it(self):
        t = self.made(is_draft='1', min_number_of_participants='3')
        res = self.edit(t, tournament_title='Again', tournament_access='team')
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual(t.min_number_of_teams, 3)

    def test_a_fewest_left_from_single_players_does_not_block_a_team_publish(self):
        # The wizard has no fewest box for teams, so it could not be fixed there.
        t = self.made(is_draft='1', tournament_access='individual',
                      max_number_of_participants='20', min_number_of_participants='6')
        res = self.edit(t, tournament_access='team', team_size='2',
                        max_number_of_participants='4', is_draft=False)
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual(t.min_number_of_teams, 2)

    def test_a_venue_typed_later_takes_the_hidden_tick_off(self):
        t = self.made(is_draft='1', tournament_type='physical', hide_location='true',
                      wizard_answers=json.dumps({'hide_location': True, 'scheduleType': 'once'}))
        res = self.edit(t, tournament_location='Hall A')
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual(t.tournament_location, 'Hall A')
        self.assertEqual(t.wizard_answers, {'scheduleType': 'once'})

    def test_clearing_places_really_clears_them(self):
        t = self.made()
        res = self.edit(t, max_number_of_participants='')
        self.assertEqual(res.status_code, 200, res.content[:300])
        t.refresh_from_db()
        self.assertEqual((t.max_number_of_teams, t.player_size), (None, None))

    def test_the_migration_can_be_reversed_with_a_name_only_draft(self):
        t = self.made(drop=('start_date_and_time', 'end_date_and_time'), is_draft='1')
        migration = importlib.import_module(
            'vent_tournament.migrations.0097_wizard_answers_and_one_spelling')
        # The last operation, so its reverse runs before the columns go NOT NULL.
        reverse = migration.Migration.operations[-1].reverse_code
        reverse(apps, None)
        t.refresh_from_db()
        self.assertIsNotNone(t.start_date_and_time)
        self.assertIsNotNone(t.end_date_and_time)

    def test_the_migration_lowers_a_fewest_above_the_places(self):
        a = self.made()
        b = self.made(tournament_title='Four groups', bracket_type='double_elimination')
        Tournament.objects.filter(pk=a.pk).update(min_number_of_teams=8, max_number_of_teams=4)
        Tournament.objects.filter(pk=b.pk).update(min_number_of_teams=8, max_number_of_teams=3,
                                                  player_size=3)
        migration = importlib.import_module(
            'vent_tournament.migrations.0097_wizard_answers_and_one_spelling')
        migration.correct_rows(apps, None)
        a.refresh_from_db()
        b.refresh_from_db()
        # What the format needs; never more than the places there are.
        self.assertEqual((a.min_number_of_teams, b.min_number_of_teams), (2, 3))

    def test_check_in_cannot_be_extended_on_a_draft_with_no_start(self):
        t = self.made(drop=('start_date_and_time', 'end_date_and_time'), is_draft='1')
        res = self.client.post('/tournament/%s/extend-check-in/' % t.pk, {'minutes': 10},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 409, res.content[:300])
        self.assertEqual(res.data['code'], 'DATES_REQUIRED')

    def test_an_admin_publishing_somebodys_draft_links_their_event(self):
        event = Event.objects.create(name='B2 Admin Con', creator=self.organiser,
                                     event_type='virtual')
        t = self.made(is_draft='1', wizard_answers=json.dumps({'linked_event': event.slug}))
        _admin, auth = a_staff_user('b2_admin', is_staff=True, admin_role='mod_admin')
        res = self.client.put('/tournament/edit-tournament/%s/' % t.pk, {'is_draft': False},
                              content_type='application/json', **auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.assertEqual(EventTournamentLink.objects.get(tournament=t).event_id, event.pk)


class FinishedTests(Base):
    CHANGES = (
        {'tournament_access': 'individual'}, {'team_size': '3'},
        {'entry_type': 'Paid', 'entry_fee_price': '9'},
        {'entry_fee': 'Paid', 'entry_fee_price': '9'},
        {'max_number_of_participants': '8'}, {'player_size': 8}, {'max_number_of_teams': ''},
        {'min_number_of_participants': '3'}, {'min_number_of_teams': 3},
        {'bracket_type': 'double_elimination'},
    )
    HELD = ('tournament_access', 'team_size', 'entry_fee', 'entry_fee_price',
            'max_number_of_teams', 'player_size', 'min_number_of_teams', 'bracket_type')

    def held(self, t):
        t.refresh_from_db()
        return [getattr(t, name) for name in self.HELD]

    def test_a_finished_or_cancelled_one_keeps_who_how_many_and_the_fee(self):
        t = self.made()
        for state in ('completed', 'cancelled'):
            Tournament.objects.filter(pk=t.pk).update(status=state)
            before = self.held(t)
            for change in self.CHANGES:
                res = self.edit(t, **change)
                self.assertEqual(res.status_code, 409, (state, change, res.content[:300]))
                self.assertEqual(res.data['code'], 'TOURNAMENT_FINISHED')
                self.assertEqual(self.held(t), before, change)

    def test_the_same_values_and_other_fields_still_save(self):
        t = self.made()
        Tournament.objects.filter(pk=t.pk).update(status='completed')
        res = self.edit(t, tournament_title='Renamed', tournament_access='team', team_size='2',
                        entry_type='Free', max_number_of_participants='4',
                        min_number_of_participants='2')
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_a_repeat_sent_twice_is_made_once(self):
        from .models import TournamentBlueprint
        t = self.made()
        body = {'tournament': t.slug, 'every': 'week', 'timezone': 'Africa/Lagos', 'after_tournament': True}
        sent = [self.client.post('/tournament/blueprints/', body, content_type='application/json', **self.auth)
                for _ in range(2)]
        self.assertEqual([r.status_code for r in sent], [201, 200], sent[-1].content[:300])
        self.assertEqual(*[r.data['data']['blueprint']['token'] for r in sent])
        self.assertEqual(TournamentBlueprint.objects.filter(tournament=t).count(), 1)
        other = self.client.post('/tournament/blueprints/', dict(body, every='month'),
                                 content_type='application/json', **self.auth)
        self.assertEqual(other.status_code, 201, other.content[:300])

    def test_a_started_one_can_still_be_edited(self):
        t = self.made()
        Tournament.objects.filter(pk=t.pk).update(status='live')
        res = self.edit(t, max_number_of_participants='8', team_size='3')
        self.assertEqual(res.status_code, 200, res.content[:300])
