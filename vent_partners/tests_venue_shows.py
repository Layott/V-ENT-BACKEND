"""A private tournament or event shown by a venue the organiser allows (inbox 651).

The organiser gives a partner a grant; the partner API's reads then answer for
that private record, to that partner only, and say where it may be shown.
Without one they answer exactly what they answer for something that does not
exist.
"""
import uuid

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, Users
from vent_event.models import Event
from vent_tournament.models import Tournament

from vent_partners.models import PartnerApiKey, PartnerShowGrant
from vent_partners.tests_api import make_partner

TOURNAMENT_SCOPES = ['tournaments:read', 'tournaments:participants:read',
                     'tournaments:brackets:read', 'tournaments:structure:read']
# Every existing tournament read, and the scope it needs.
READS = ('', 'participants/', 'bracket/', 'stats/', 'structure/', 'standings/')


def person(prefix):
    tag = uuid.uuid4().hex[:8]
    user = Users.objects.create(
        username=f'{prefix}_{tag}', email=f'{prefix}_{tag}@vent.test', is_active=True,
        login_session_token=uuid.uuid4().hex[:16])
    user.login_session_created_at = timezone.now()
    user.save()
    return user


def session(user):
    return {'HTTP_AUTHORIZATION': f'Bearer {user.login_session_token}'}


def venue(name, scopes, status='approved'):
    partner = make_partner(name=name, approved_scopes=scopes, status=status)
    _key, secret = PartnerApiKey.issue(partner, scopes=scopes)
    return partner, {'HTTP_AUTHORIZATION': f'Bearer {secret}'}


def a_tournament(creator, visibility='private', draft=False, title=None):
    game, _ = Games.objects.get_or_create(game_title='EA FC 26')
    start = timezone.now() + timezone.timedelta(days=3)
    return Tournament.objects.create(
        tournament_title=title or f'Cup {uuid.uuid4().hex[:6]}', tournament_game=game,
        tournament_creator=creator, start_date_and_time=start,
        end_date_and_time=start + timezone.timedelta(hours=5),
        tournament_visibility=visibility, is_draft=draft)


def an_event(creator, listed=False, active=True):
    game, _ = Games.objects.get_or_create(game_title='EA FC 26')
    start = timezone.now() + timezone.timedelta(days=10)
    return Event.objects.create(
        name=f'Night {uuid.uuid4().hex[:6]}', game=game, creator=creator,
        event_type='physical', desc='x', entry_fee=0, is_listed=listed, is_active=active,
        reg_start_date=timezone.now(), reg_end_date=timezone.now() + timezone.timedelta(days=5),
        start_date=start, end_date=start + timezone.timedelta(hours=6))


class TournamentBase(TestCase):
    def setUp(self):
        self.organiser = person('org')
        self.stranger = person('other')
        self.tournament = a_tournament(self.organiser)
        self.partner, self.key = venue('Gemini Arena', TOURNAMENT_SCOPES)
        self.other, self.other_key = venue('Other Venue', TOURNAMENT_SCOPES)
        self.doors = f'/partners/shows/tournament/{self.tournament.slug}/'

    def give(self, partner=None, show_on='screens', who=None):
        return self.client.post(
            self.doors, {'partner': (partner or self.partner).slug, 'show_on': show_on},
            content_type='application/json', **session(who or self.organiser))

    def take_back(self, ref, who=None):
        return self.client.post(f'{self.doors}{ref}/take-back/', {},
                                content_type='application/json',
                                **session(who or self.organiser))

    def read(self, suffix, key, ref=None):
        ref = self.tournament.tournament_id if ref is None else ref
        return self.client.get(f'/api/v1/tournaments/{ref}/{suffix}', **key)

    def listed_ids(self, key):
        return [r['id'] for r in
                self.client.get('/api/v1/tournaments/', **key).json()['data']['results']]


class GrantedReadTests(TournamentBase):
    def test_not_granted_answers_exactly_like_missing(self):
        for suffix in READS:
            real = self.read(suffix, self.key)
            missing = self.read(suffix, self.key, ref=999999)
            self.assertEqual(real.status_code, 404, suffix)
            self.assertEqual(real.content, missing.content, suffix)
        self.assertNotIn(self.tournament.tournament_id, self.listed_ids(self.key))

    def test_granted_reads_answer_and_say_where(self):
        self.assertEqual(self.give(show_on='site').status_code, 201)
        for suffix in READS:
            res = self.read(suffix, self.key)
            self.assertEqual(res.status_code, 200, f'{suffix} {res.content[:200]}')
            self.assertEqual(res.json()['data']['show_on'], 'site', suffix)
            self.assertIn('no-store', res.get('Cache-Control', ''), suffix)
        row = next(r for r in self.client.get('/api/v1/tournaments/', **self.key)
                   .json()['data']['results'] if r['id'] == self.tournament.tournament_id)
        self.assertEqual(row['show_on'], 'site')

    def test_a_list_holding_a_private_one_is_not_kept(self):
        self.assertNotIn('no-store', self.client.get(
            '/api/v1/tournaments/', **self.key).get('Cache-Control', ''))
        self.give()
        self.assertIn('no-store', self.client.get(
            '/api/v1/tournaments/', **self.key).get('Cache-Control', ''))

    def edit(self, body):
        res = self.client.put(f'/tournament/edit-tournament/{self.tournament.slug}/', body,
                              content_type='application/json', **session(self.organiser))
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_making_it_public_ends_the_grant_for_good(self):
        self.give()
        self.edit({'welcome_message': 'Doors at six'})
        self.assertEqual(self.read('', self.key).status_code, 200)
        self.edit({'tournament_visibility': 'public'})
        grant = PartnerShowGrant.objects.get()
        self.assertIsNotNone(grant.taken_back_at)
        self.assertEqual(grant.taken_back_by_id, self.organiser.user_id)
        self.edit({'tournament_visibility': 'private'})
        for suffix in READS:
            self.assertEqual(self.read(suffix, self.key).status_code, 404, suffix)
        self.assertEqual(self.client.get(self.doors, **session(self.organiser))
                         .json()['data']['grants'], [])

    def test_the_shape_is_the_public_one_and_nothing_more(self):
        public = a_tournament(self.organiser, visibility='public')
        self.give()
        for suffix in READS:
            shown = self.read(suffix, self.key).json()['data']
            open_one = self.read(suffix, self.key, ref=public.tournament_id).json()['data']
            self.assertEqual(set(shown) - set(open_one), {'show_on'}, suffix)
            self.assertNotIn('show_on', open_one, suffix)

    def test_another_partners_key_gets_nothing(self):
        self.give()
        for suffix in READS:
            real = self.read(suffix, self.other_key)
            self.assertEqual(real.status_code, 404, suffix)
            self.assertEqual(real.content, self.read(suffix, self.other_key, ref=999999).content)
        self.assertNotIn(self.tournament.tournament_id, self.listed_ids(self.other_key))

    def test_a_key_without_the_scope_is_still_refused(self):
        self.give()
        _k, secret = PartnerApiKey.issue(self.partner, scopes=['players:read'])
        narrow = {'HTTP_AUTHORIZATION': f'Bearer {secret}'}
        for suffix in READS:
            res = self.read(suffix, narrow)
            self.assertEqual((res.status_code, res.json()['code']), (403, 'SCOPE_REQUIRED'), suffix)

    def test_taking_back_stops_the_very_next_read(self):
        ref = self.give().json()['data']['grants'][0]['ref']
        self.assertEqual(self.read('bracket/', self.key).status_code, 200)
        self.assertEqual(self.take_back(ref).status_code, 200)
        for suffix in READS:
            self.assertEqual(self.read(suffix, self.key).status_code, 404, suffix)
        self.assertNotIn(self.tournament.tournament_id, self.listed_ids(self.key))
        grant = PartnerShowGrant.objects.get()
        self.assertIsNotNone(grant.taken_back_at)
        self.assertEqual(grant.taken_back_by_id, self.organiser.user_id)
        # Taking it back twice is not an error that says anything new.
        self.assertEqual(self.take_back(ref).status_code, 200)
        # And it can be given again, as a new row.
        self.assertEqual(self.give().status_code, 201)
        self.assertEqual(PartnerShowGrant.objects.count(), 2)

    def test_a_draft_is_never_served_even_with_a_grant(self):
        draft = a_tournament(self.organiser, draft=True)
        self.doors = f'/partners/shows/tournament/{draft.slug}/'
        self.assertEqual(self.give().status_code, 201)
        self.assertEqual(self.read('', self.key, ref=draft.tournament_id).status_code, 404)

    def test_public_ones_are_unchanged(self):
        public = a_tournament(self.organiser, visibility='public')
        for key in (self.key, self.other_key):
            res = self.read('', key, ref=public.tournament_id)
            self.assertEqual(res.status_code, 200)
            self.assertNotIn('show_on', res.json()['data'])


class GivingTests(TournamentBase):
    def test_signed_out_is_refused(self):
        self.assertEqual(self.client.get(self.doors).status_code, 401)
        self.assertEqual(self.client.post(self.doors, {}).status_code, 401)
        self.assertEqual(self.client.post(self.doors + 'sg_x/take-back/', {}).status_code, 401)

    def test_somebody_elses_private_tournament_answers_like_missing(self):
        real = self.client.get(self.doors, **session(self.stranger))
        missing = self.client.get('/partners/shows/tournament/no-such-cup/',
                                  **session(self.stranger))
        self.assertEqual(real.status_code, 404)
        self.assertEqual(real.content, missing.content)
        # The check comes before validation: a bad body says nothing more.
        res = self.client.post(self.doors, {'show_on': 'moon'},
                               content_type='application/json', **session(self.stranger))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(self.give(who=self.stranger).status_code, 404)
        ref = self.give().json()['data']['grants'][0]['ref']
        self.assertEqual(self.take_back(ref, who=self.stranger).status_code, 404)
        self.assertEqual(self.read('', self.key).status_code, 200)

    def test_a_grant_cannot_be_taken_back_through_another_tournament(self):
        ref = self.give().json()['data']['grants'][0]['ref']
        mine = a_tournament(self.stranger)
        res = self.client.post(f'/partners/shows/tournament/{mine.slug}/{ref}/take-back/', {},
                               content_type='application/json', **session(self.stranger))
        self.assertEqual((res.status_code, res.json()['code']), (404, 'SHOW_NOT_FOUND'))
        self.assertIsNone(PartnerShowGrant.objects.get().taken_back_at)

    def test_the_picker_offers_approved_partners_with_the_scope_by_name_only(self):
        venue('Pending Place', TOURNAMENT_SCOPES, status='pending')
        venue('Events Only', ['events:read'])
        data = self.client.get(self.doors, **session(self.organiser)).json()['data']
        self.assertEqual([p['name'] for p in data['partners']], ['Gemini Arena', 'Other Venue'])
        for row in data['partners']:
            self.assertEqual(set(row), {'slug', 'name'})
        self.assertTrue(data['private'])
        self.assertEqual(data['grants'], [])
        self.assertEqual(data['show_on_choices'], ['screens', 'site'])

    def test_what_the_card_reads_back(self):
        res = self.give(show_on='site')
        self.assertEqual(res.status_code, 201)
        grant = res.json()['data']['grants'][0]
        self.assertEqual(set(grant), {'ref', 'partner', 'show_on', 'given_by', 'given_at'})
        self.assertEqual(grant['partner'], {'slug': self.partner.slug, 'name': 'Gemini Arena'})
        self.assertEqual(grant['given_by'], self.organiser.username)
        self.assertNotIn('partner@vent.test', res.content.decode())

    def test_one_live_grant_for_each_pair(self):
        self.give()
        res = self.give(show_on='site')
        self.assertEqual((res.status_code, res.json()['code']), (409, 'SHOW_ALREADY_GIVEN'))
        self.assertEqual(PartnerShowGrant.objects.count(), 1)
        self.assertEqual(self.give(partner=self.other).status_code, 201)

    def test_refusals_carry_codes(self):
        unscoped, _ = venue('Events Only', ['events:read'])
        pending, _ = venue('Pending Place', TOURNAMENT_SCOPES, status='pending')
        for partner in (unscoped, pending):
            res = self.give(partner=partner)
            self.assertEqual((res.status_code, res.json()['code']), (400, 'PARTNER_NOT_ALLOWED'))
        res = self.give(show_on='moon')
        self.assertEqual(res.status_code, 400)
        self.assertTrue(res.json()['code'])
        public = a_tournament(self.organiser, visibility='public')
        self.doors = f'/partners/shows/tournament/{public.slug}/'
        res = self.give()
        self.assertEqual((res.status_code, res.json()['code']), (400, 'SHOW_NOT_PRIVATE'))
        self.assertEqual(PartnerShowGrant.objects.count(), 0)


class EventShowTests(TestCase):
    def setUp(self):
        self.organiser = person('org')
        self.stranger = person('other')
        self.event = an_event(self.organiser)
        self.partner, self.key = venue('Gemini Arena', ['events:read'])
        _other, self.other_key = venue('Other Venue', ['events:read'])
        self.doors = f'/partners/shows/event/{self.event.slug}/'

    def read(self, key, ref=None):
        return self.client.get(f'/api/v1/events/{ref or self.event.event_id}/', **key)

    def give(self, who=None):
        return self.client.post(self.doors, {'partner': self.partner.slug, 'show_on': 'screens'},
                                content_type='application/json',
                                **session(who or self.organiser))

    def listed_ids(self, key):
        return [r['id'] for r in
                self.client.get('/api/v1/events/', **key).json()['data']['results']]

    def test_an_unlisted_event_without_a_grant_is_missing(self):
        real = self.read(self.key)
        self.assertEqual(real.status_code, 404)
        self.assertEqual(real.content, self.read(self.key, ref=999999).content)
        self.assertNotIn(self.event.event_id, self.listed_ids(self.key))

    def test_granted_then_taken_back(self):
        res = self.give()
        self.assertEqual(res.status_code, 201, res.content)
        ref = res.json()['data']['grants'][0]['ref']
        shown = self.read(self.key)
        self.assertEqual(shown.status_code, 200)
        self.assertEqual(shown.json()['data']['show_on'], 'screens')
        self.assertIn(self.event.event_id, self.listed_ids(self.key))
        self.assertEqual(self.read(self.other_key).status_code, 404)
        self.assertNotIn(self.event.event_id, self.listed_ids(self.other_key))
        res = self.client.post(f'{self.doors}{ref}/take-back/', {},
                               content_type='application/json', **session(self.organiser))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.read(self.key).status_code, 404)
        self.assertNotIn(self.event.event_id, self.listed_ids(self.key))

    def test_a_list_holding_an_unlisted_one_is_not_kept(self):
        self.assertNotIn('no-store', self.client.get(
            '/api/v1/events/', **self.key).get('Cache-Control', ''))
        self.give()
        self.assertIn('no-store', self.client.get(
            '/api/v1/events/', **self.key).get('Cache-Control', ''))

    def edit(self, body):
        res = self.client.put(f'/event/edit-event/{self.event.slug}/', body,
                              content_type='application/json', **session(self.organiser))
        self.assertEqual(res.status_code, 200, res.content[:300])

    def test_listing_it_ends_the_grant_for_good(self):
        self.give()
        self.edit({'min_age': '18'})
        self.assertEqual(self.read(self.key).status_code, 200)
        self.edit({'is_listed': 'true'})
        self.assertIsNotNone(PartnerShowGrant.objects.get().taken_back_at)
        self.edit({'is_listed': 'false'})
        self.assertEqual(self.read(self.key).status_code, 404)

    def test_a_stranger_cannot_take_back_with_the_real_ref(self):
        ref = self.give().json()['data']['grants'][0]['ref']
        res = self.client.post(f'{self.doors}{ref}/take-back/', {},
                               content_type='application/json', **session(self.stranger))
        self.assertEqual(res.status_code, 404)
        self.assertIsNone(PartnerShowGrant.objects.get().taken_back_at)
        self.assertEqual(self.read(self.key).status_code, 200)

    def test_a_listed_event_is_unchanged(self):
        public = an_event(self.organiser, listed=True)
        res = self.read(self.other_key, ref=public.event_id)
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('show_on', res.json()['data'])

    def test_a_grant_does_not_revive_a_deleted_event(self):
        self.give()
        Event.objects.filter(pk=self.event.pk).update(is_active=False)
        self.assertEqual(self.read(self.key).status_code, 404)

    def test_only_who_runs_the_event(self):
        self.assertEqual(self.client.get(self.doors).status_code, 401)
        real = self.client.get(self.doors, **session(self.stranger))
        missing = self.client.get('/partners/shows/event/no-such-night/', **session(self.stranger))
        self.assertEqual((real.status_code, real.content), (404, missing.content))
        self.assertEqual(self.give(who=self.stranger).status_code, 404)
        self.assertEqual(PartnerShowGrant.objects.count(), 0)


class DocumentedTests(TestCase):
    def test_the_index_and_the_document_say_it(self):
        import pathlib

        from django.conf import settings

        text = (pathlib.Path(settings.BASE_DIR) / 'docs' / 'PARTNER-API.md').read_text('utf-8')
        self.assertIn('show_on', text)
        self.assertIn('show_on', self.client.get('/api/v1/').json()['data']['private_shows'])
