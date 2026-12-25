"""Studio links that never change (production audit 715, P5).

The CEO, 11 December 2026 (inbox 679): "I hope those urls for each of the
overlays don't change and it's permanent ... so that the urls never change no
matter what". V-ENT's own graphics still carried the broadcast's token, so a
new broadcast meant pasting about 45 links into OBS again.

A studio key belongs to the owner (a tournament or an event), not to one
broadcast. The studio feed answers it with whatever that owner's newest live
broadcast is showing, and with `waiting` when none is live.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from vent_auth.models import Games, Users
from vent_event.models import Event
from vent_tournament.models import BroadcastSession, StudioKey, Tournament


def _user(name):
    user = Users.objects.create(
        username=name, email='%s@vent.test' % name,
        login_session_token=('k-%s' % name)[:16], is_active=True)
    user.login_session_created_at = timezone.now()
    user.login_session_2fa_at = timezone.now()
    user.save()
    return user, {'HTTP_AUTHORIZATION': 'Bearer %s' % user.login_session_token}


class _Studio:
    """The same questions asked of a tournament and of an event."""

    kind = 'tournament'

    def make_owner(self, title):
        raise NotImplementedError

    def setUp(self):
        self.organiser, self.auth = _user('keyA%s' % self.kind[:4])
        self.other, self.other_auth = _user('keyB%s' % self.kind[:4])
        self.owner = self.make_owner('Key Cup')
        self.ref = self.owner.slug
        self.base = '/%s/%s/studio/' % (self.kind, self.ref)

    # -- helpers

    def start(self, base=None, name='Walk'):
        res = self.client.post('%ssessions/' % (base or self.base), data={'name': name},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']['session']

    def end(self, session_id):
        res = self.client.post('%ssessions/%d/' % (self.base, session_id), data={'end': True},
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])

    def links(self, base=None, auth=None):
        return self.client.get('%slinks/' % (base or self.base),
                               **(self.auth if auth is None else auth))

    def key_of(self, base=None):
        url = self.links(base).json()['data']['program_url']
        return url.rsplit('/', 1)[1]

    def feed(self, token):
        return self.client.get('/studio/%s/feed/' % token)

    # -- the key

    def test_the_key_is_the_same_across_two_broadcasts(self):
        first = self.start()
        self.end(first['id'])
        second = self.start()
        self.assertNotEqual(first['token'], second['token'])
        self.assertEqual(first['program_url'], second['program_url'])
        self.assertEqual(first['permanent_urls'], second['permanent_urls'])
        self.assertEqual(first['permanent_slot_urls'], second['permanent_slot_urls'])
        self.assertEqual(StudioKey.objects.count(), 1)

    def test_two_owners_have_two_keys(self):
        other = self.make_owner('Second Cup')
        self.assertNotEqual(
            self.key_of(), self.key_of('/%s/%s/studio/' % (self.kind, other.slug)))

    def test_the_key_is_long_and_opaque(self):
        key = self.key_of()
        self.assertGreaterEqual(len(key), 30)
        self.assertNotIn(self.ref, key)

    def test_rotate_changes_it_and_the_old_one_is_unknown(self):
        old = self.key_of()
        res = self.client.post('%slinks/rotate/' % self.base,
                               content_type='application/json', **self.auth)
        self.assertEqual(res.status_code, 200, res.content[:300])
        new = res.json()['data']['program_url'].rsplit('/', 1)[1]
        self.assertNotEqual(old, new)
        self.assertEqual(new, self.key_of())
        gone = self.feed(old)
        unknown = self.feed('no-such-token')
        self.assertEqual(gone.status_code, 404)
        self.assertEqual(gone.json(), unknown.json())
        self.assertEqual(self.feed(new).status_code, 200)

    def test_only_the_organiser_rotates(self):
        old = self.key_of()
        for auth in (self.other_auth, {}):
            res = self.client.post('%slinks/rotate/' % self.base,
                                   content_type='application/json', **auth)
            self.assertEqual(res.status_code, 403, res.content[:300])
        self.assertEqual(old, self.key_of())

    def test_links_are_refused_to_a_stranger_and_signed_out(self):
        for auth in (self.other_auth, {}):
            res = self.links(auth=auth)
            self.assertEqual(res.status_code, 403, res.content[:300])
            self.assertIn('code', res.json())
            self.assertNotIn('program_url', res.content.decode())
        self.assertFalse(StudioKey.objects.exists())

    # -- the feed by key

    def test_none_live_answers_waiting_and_never_404(self):
        key = self.key_of()
        res = self.feed(key)
        self.assertEqual(res.status_code, 200, res.content[:300])
        body = res.json()
        self.assertEqual(body['status'], 'success')
        self.assertTrue(body['data']['waiting'])
        self.assertTrue(body['data']['via_key'])
        self.assertEqual(body['data']['kind'], self.kind)
        self.assertEqual(body['data']['elements'], {})
        self.assertTrue(body['data']['version'])

    def test_an_ended_broadcast_answers_waiting(self):
        session = self.start()
        key = session['program_url'].rsplit('/', 1)[1]
        live = self.feed(key).json()['data']
        self.assertNotIn('waiting', live)
        self.end(session['id'])
        ended = self.feed(key).json()['data']
        self.assertTrue(ended['waiting'])
        self.assertNotEqual(ended['version'], live['version'])
        # The broadcast's own token still says it has ended, as it always did.
        self.assertTrue(self.feed(session['token']).json()['data']['retired'])

    def test_a_live_broadcast_answers_the_same_document_as_its_own_token(self):
        session = self.start()
        by_token = self.feed(session['token']).json()['data']
        by_key = self.feed(session['program_url'].rsplit('/', 1)[1]).json()['data']
        self.assertTrue(by_key.pop('via_key'))
        self.assertEqual(sorted(by_key), sorted(by_token))
        self.assertEqual(by_key['version'], by_token['version'])
        self.assertEqual(by_key['session']['id'], session['id'])
        self.assertNotIn('via_key', by_token)

    def test_the_newest_of_two_live_broadcasts_wins(self):
        first = self.start()
        second = self.start()
        BroadcastSession.objects.filter(pk=first['id']).update(status='live', ended_at=None)
        data = self.feed(second['program_url'].rsplit('/', 1)[1]).json()['data']
        self.assertEqual(data['session']['id'], second['id'])

    def test_a_key_outlives_a_rename(self):
        session = self.start()
        key = session['program_url'].rsplit('/', 1)[1]
        self.rename('A New Name')
        self.assertEqual(self.feed(key).json()['data']['session']['id'], session['id'])

    def test_the_session_list_reads_the_key_once(self):
        for _ in range(3):
            self.start()
        with CaptureQueriesContext(connection) as seen:
            res = self.client.get('%ssessions/' % self.base, **self.auth)
        self.assertEqual(len(res.json()['data']['sessions']), 3)
        reads = [q['sql'] for q in seen.captured_queries
                 if 'vent_tournament_studiokey' in q['sql']]
        self.assertEqual(len(reads), 1, reads)

    # -- the links

    def test_links_work_with_no_broadcast(self):
        res = self.links()
        self.assertEqual(res.status_code, 200, res.content[:300])
        data = res.json()['data']
        key = data['program_url'].rsplit('/', 1)[1]
        self.assertEqual(data['program_url'],
                         'https://v-ent.co/studio/%s/program/%s' % (self.ref, key))
        self.assertTrue(data['permanent_urls'])
        self.assertEqual(sorted(data['permanent_slot_urls']), ['bg', 'bug', 'full', 'lower'])
        self.assertEqual([row['role'] for row in data['slots']], ['bg', 'full', 'lower', 'bug'])
        self.assertEqual(sorted(k['kind'] for k in data['kinds']), sorted(data['permanent_urls']))

    def test_permanent_links_carry_the_key_and_no_broadcast_token(self):
        session = self.start()
        key = session['program_url'].rsplit('/', 1)[1]
        self.assertEqual(sorted(session['permanent_urls']), sorted(session['urls']))
        self.assertEqual(sorted(session['permanent_slot_urls']), sorted(session['slot_urls']))
        self.assertEqual(sorted(session['permanent_portrait_slot_urls']),
                         sorted(session['portrait_slot_urls']))
        every = [session['program_url']]
        for name in ('permanent_urls', 'permanent_slot_urls', 'permanent_portrait_slot_urls'):
            every += list(session[name].values())
        for url in every:
            self.assertIn(key, url)
            self.assertNotIn(session['token'], url)
        # The same shapes as the broadcast's own, so one builder makes both.
        for name in ('urls', 'slot_urls', 'portrait_slot_urls'):
            for k, url in session[name].items():
                self.assertEqual(url.replace(session['token'], key),
                                 session['permanent_%s' % name][k])


@override_settings(FRONTEND_URL='https://v-ent.co')
class TournamentStudioKeyTests(_Studio, TestCase):
    kind = 'tournament'

    def make_owner(self, title):
        game, _ = Games.objects.get_or_create(game_title='Key FC')
        return Tournament.objects.create(
            tournament_title=title, tournament_game=game,
            tournament_creator=self.organiser,
            start_date_and_time=timezone.now(),
            end_date_and_time=timezone.now(), is_draft=False)

    def rename(self, title):
        self.owner.tournament_title = title
        self.owner.save()

    def test_the_public_feed_carries_neither_key_nor_token(self):
        session = self.start()
        key = session['program_url'].rsplit('/', 1)[1]
        body = self.client.get('/tournament/%s/overlay-feed/' % self.ref).content.decode()
        self.assertNotIn(key, body)
        self.assertNotIn(session['token'], body)


@override_settings(FRONTEND_URL='https://v-ent.co')
class EventStudioKeyTests(_Studio, TestCase):
    kind = 'event'

    def make_owner(self, title):
        now = timezone.now()
        return Event.objects.create(
            name=title, creator=self.organiser, event_type='physical',
            desc='x', entry_fee=Decimal('0'),
            reg_start_date=now, reg_end_date=now,
            event_date=now.date(), start_time=now.time(), end_time=now.time(),
            start_date=now - timedelta(hours=1), end_date=now + timedelta(hours=8),
            venue_name='Landmark Centre')

    def rename(self, title):
        self.owner.name = title
        self.owner.save()
