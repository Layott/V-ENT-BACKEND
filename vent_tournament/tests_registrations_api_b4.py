"""Registrations through an API: pulled from another app's address, or sent in
by a partner key (build list B4, inbox 608-8).

CEO, 3 December 2026: "why cant both options be available? including APIs,
and in both options it being very flexible enough to be able to woek with all
types of APIs or even anytype of export, arranged in any manner."
"""
import json
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from vent_partners.models import PartnerApiKey
from vent_partners.tests_api import make_partner

from . import intake_sources
from .models import RegistrationIntakeMapping, RegistrationSource, TournamentRegistration
from .tests import client_for, make_tournament, make_user

# What a CADE-style app might answer: the list two levels down, its own headings.
ANSWER = {'ok': True, 'data': {'event': 'Challengers', 'players': [
    {'PSN ID': 'KojoFC', 'Full Name': 'Kojo Mensah', 'Mobile': '0801', 'Email': 'kojo@cade.test'},
    {'PSN ID': 'LolaPlays', 'Full Name': 'Lola Ade', 'Mobile': '0802', 'Email': 'lola@cade.test'},
    {'PSN ID': 'ZaraX', 'Full Name': 'Zara Obi', 'Mobile': '0803', 'Email': ''},
]}}
COLUMNS = {'PSN ID': 'gamer_tag', 'Full Name': 'full_name', 'Mobile': 'phone', 'Email': 'email'}


class _Answer:
    """A stand-in for requests' response to the outside address."""

    def __init__(self, body, status=200, kind='application/json'):
        self.status_code = status
        self.headers = {'Content-Type': kind}
        self.encoding = 'utf-8'
        self._raw = body if isinstance(body, bytes) else json.dumps(body).encode()

    def iter_content(self, size):
        yield self._raw

    def close(self):
        pass


def answering(body=ANSWER, status=200, kind='application/json'):
    """Patch the outside world: a public address that answers `body`."""
    return [mock.patch('vent_partners.studio_urls.resolves_public', return_value=True),
            mock.patch('requests.get', return_value=_Answer(body, status, kind))]


class _Base(TestCase):
    def setUp(self):
        self.organiser = make_user(4001)
        self.tournament = make_tournament(self.organiser)
        self.client = client_for(self.organiser)
        self.base = '/tournament/%s/intake/' % self.tournament.tournament_id

    def outside(self, *patches):
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def entrants(self):
        return TournamentRegistration.objects.filter(tournament=self.tournament).count()


class FetchTests(_Base):
    def test_a_list_anywhere_in_an_answer_is_read_and_guessed(self):
        self.outside(*answering())
        res = self.client.post(self.base + 'fetch/', {'url': 'https://cade.example/api/players',
                                                       'headers': [{'name': 'X-Api-Key', 'value': 'k1'}]},
                               format='json')
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()['data']
        self.assertEqual(data['row_count'], 3)
        self.assertIn('PSN ID', data['headings'])
        self.assertEqual(data['columns']['Email'], 'email')
        self.assertEqual(self.entrants(), 0)

    def test_the_headers_are_sent_to_the_other_app(self):
        patches = answering()
        self.outside(*patches)
        self.client.post(self.base + 'fetch/', {'url': 'https://cade.example/api/players',
                                                'headers': [{'name': 'Authorization', 'value': 'Bearer abc'}]},
                         format='json')
        import requests
        args, kwargs = requests.get.call_args
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer abc')
        self.assertFalse(kwargs['allow_redirects'])

    def test_plain_http_and_private_hosts_are_refused_before_any_call(self):
        with mock.patch('requests.get') as get:
            for url, code in (('http://cade.example/x', 'URL_NOT_HTTPS'),
                              ('https://127.0.0.1/x', 'URL_PRIVATE_HOST'),
                              ('https://user:pw@cade.example/x', 'URL_HAS_CREDENTIALS')):
                res = self.client.post(self.base + 'fetch/', {'url': url}, format='json')
                self.assertEqual(res.json()['code'], code, url)
            get.assert_not_called()

    def test_a_name_that_resolves_inside_a_private_network_is_refused(self):
        with mock.patch('vent_partners.studio_urls.resolves_public', return_value=False), \
                mock.patch('vent_partners.studio_urls.resolves', return_value=True), \
                mock.patch('requests.get') as get:
            res = self.client.post(self.base + 'fetch/', {'url': 'https://inside.example/x'}, format='json')
        self.assertEqual(res.json()['code'], 'URL_PRIVATE_HOST')
        get.assert_not_called()

    def test_a_redirect_is_not_followed(self):
        self.outside(*answering(status=302))
        res = self.client.post(self.base + 'fetch/', {'url': 'https://cade.example/x'}, format='json')
        self.assertEqual(res.json()['code'], 'REDIRECT_NOT_FOLLOWED')

    def test_a_refusal_points_at_the_headers(self):
        self.outside(*answering(status=401))
        res = self.client.post(self.base + 'fetch/', {'url': 'https://cade.example/x'}, format='json')
        self.assertEqual((res.json()['code'], res.json()['data'].get('field')), ('SOURCE_REFUSED', 'headers'))

    def test_a_csv_export_link_reads_too(self):
        self.outside(*answering(b'Gamertag,Email\nKojoFC,kojo@cade.test\n', kind='text/csv'))
        res = self.client.post(self.base + 'fetch/', {'url': 'https://cade.example/export.csv'}, format='json')
        self.assertEqual(res.json()['data']['row_count'], 1)

    def test_a_stranger_cannot_use_the_door(self):
        stranger = client_for(make_user(4002))
        with mock.patch('requests.get') as get:
            res = stranger.post(self.base + 'fetch/', {'url': 'https://cade.example/x'}, format='json')
        self.assertEqual(res.status_code, 403)
        get.assert_not_called()


class SourceTests(_Base):
    def save(self, **extra):
        body = {'name': 'CADE app', 'url': 'https://cade.example/api/players', 'path': 'data.players',
                'headers': [{'name': 'X-Api-Key', 'value': 'secret-key-123'}], 'columns': COLUMNS,
                'every_minutes': 15}
        body.update(extra)
        return self.client.post(self.base + 'sources/', body, format='json')

    def test_the_key_is_kept_locked_and_never_shown(self):
        res = self.save()
        self.assertEqual(res.status_code, 200, res.content)
        source = RegistrationSource.objects.get()
        self.assertNotIn('secret-key-123', source.headers_locked)
        self.assertEqual(intake_sources.open_headers(source.headers_locked), {'X-Api-Key': 'secret-key-123'})
        listed = self.client.get(self.base + 'sources/')
        self.assertNotIn('secret-key-123', listed.content.decode())
        self.assertEqual(listed.json()['data']['sources'][0]['header_names'], ['X-Api-Key'])

    def test_pulling_imports_and_a_second_pull_adds_nobody_twice(self):
        self.save()
        source = RegistrationSource.objects.get()
        self.outside(*answering())
        first = self.client.post(self.base + 'sources/%d/pull/' % source.id, {}, format='json')
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(self.entrants(), 3)
        again = self.client.post(self.base + 'sources/%d/pull/' % source.id, {}, format='json')
        self.assertEqual(self.entrants(), 3)
        self.assertTrue(all(r['code'] == 'ALREADY_IN' for r in again.json()['data']['rows']))
        source.refresh_from_db()
        self.assertIsNotNone(source.last_pulled_at)
        self.assertIn('counts', source.last_result)

    def test_a_preview_pull_writes_nothing(self):
        self.save()
        source = RegistrationSource.objects.get()
        self.outside(*answering())
        res = self.client.post(self.base + 'sources/%d/pull/' % source.id, {'preview': True}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.entrants(), 0)
        source.refresh_from_db()
        self.assertIsNone(source.last_pulled_at)

    def test_the_timer_pulls_when_due_and_never_into_a_finished_tournament(self):
        self.save(every_minutes=5)
        source = RegistrationSource.objects.get()
        self.outside(*answering())
        now = timezone.now()
        self.assertEqual(intake_sources.run_due(now), (1, 0))
        self.assertEqual(self.entrants(), 3)
        self.assertEqual(intake_sources.run_due(now + timedelta(minutes=2)), (0, 0))
        self.assertEqual(intake_sources.run_due(now + timedelta(minutes=6)), (1, 0))
        self.tournament.status = 'completed'
        self.tournament.save(update_fields=['status'])
        self.assertEqual(intake_sources.run_due(now + timedelta(minutes=20)), (0, 0))

    def test_only_when_pressed_is_never_on_the_timer(self):
        self.save(every_minutes=0)
        self.outside(*answering())
        self.assertEqual(intake_sources.run_due(timezone.now() + timedelta(days=1)), (0, 0))

    def test_odd_timers_and_bad_addresses_are_refused(self):
        self.assertEqual(self.save(every_minutes=7).json()['code'], 'EVERY_INVALID')
        self.assertEqual(self.save(url='http://cade.example/x').json()['code'], 'URL_NOT_HTTPS')
        self.assertEqual(RegistrationSource.objects.count(), 0)

    def test_another_tournaments_source_is_not_found(self):
        self.save()
        source = RegistrationSource.objects.get()
        other = make_tournament(self.organiser)
        res = self.client.post('/tournament/%s/intake/sources/%d/pull/' % (other.tournament_id, source.id),
                               {}, format='json')
        self.assertEqual(res.status_code, 404)

    def test_a_stranger_sees_no_sources(self):
        self.save()
        stranger = client_for(make_user(4003))
        self.assertEqual(stranger.get(self.base + 'sources/').status_code, 403)
        self.assertEqual(stranger.delete(self.base + 'sources/%d/' % RegistrationSource.objects.get().id)
                         .status_code, 403)


class PartnerInboundTests(_Base):
    def key(self, scopes=('tournaments:registrations:write',), owner=None):
        partner = make_partner(owner=owner or self.organiser, approved_scopes=list(scopes))
        _key, secret = PartnerApiKey.issue(partner, scopes=list(scopes))
        return {'HTTP_AUTHORIZATION': 'Bearer %s' % secret}

    def post(self, body, auth):
        # A client with no session on it: the key is the only credential.
        from django.test import Client
        return Client().generic('POST', '/api/v1/tournaments/%s/registrations/' % self.tournament.slug,
                                   json.dumps(body), content_type='application/json', **auth)

    def test_any_shape_with_columns_registers_the_players(self):
        res = self.post(dict(ANSWER, columns=COLUMNS), self.key())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.entrants(), 3)

    def test_a_saved_mapping_is_used_by_name(self):
        RegistrationIntakeMapping.objects.create(owner=self.organiser, name='CADE', columns=COLUMNS)
        res = self.post({'records': ANSWER, 'mapping': 'CADE'}, self.key())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.entrants(), 3)

    def test_a_preview_writes_nothing(self):
        res = self.post(dict(ANSWER, columns=COLUMNS, preview=True), self.key())
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['data']['committed'])
        self.assertEqual(self.entrants(), 0)

    def test_a_key_without_the_scope_is_refused(self):
        res = self.post(dict(ANSWER, columns=COLUMNS), self.key(scopes=('tournaments:read',)))
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json()['code'], 'SCOPE_REQUIRED')
        self.assertEqual(self.entrants(), 0)

    def test_a_key_whose_owner_does_not_run_the_tournament_is_refused(self):
        res = self.post(dict(ANSWER, columns=COLUMNS), self.key(owner=make_user(4004)))
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json()['code'], 'FORBIDDEN')
        self.assertEqual(self.entrants(), 0)

    def test_no_key_at_all(self):
        res = self.post(dict(ANSWER, columns=COLUMNS), {})
        self.assertEqual(res.status_code, 401)

    def test_a_list_it_cannot_find_says_so(self):
        res = self.post({'nothing': 'here', 'columns': COLUMNS}, self.key())
        self.assertEqual(res.json()['code'], 'LIST_NOT_FOUND')
