"""A vertical output beside the usual one (build list B14, inbox 608-7).

Layo, 3 December 2026: "TikTok might or might not." So it is an organiser
setting, per broadcast: switched on, the console hands out the same four layers
at 1080 x 1920 and every portrait page draws; switched off, every portrait page
draws nothing, so the whole vertical output leaves air with one switch.

The version assertion matters on air for the same reason it does for the look:
a page skips its redraw when the version has not moved.
"""
from django.test import TestCase, override_settings

from .tests_studio_theme import BroadcastLookTests


@override_settings(FRONTEND_URL='https://v-ent.co')
class PortraitTests(TestCase):
    # The look tests' tournament and session, without running those tests again.
    setUp = BroadcastLookTests.setUp
    a_session = BroadcastLookTests.a_session

    def set_portrait(self, session, on):
        return self.client.post(
            '/tournament/%s/studio/sessions/%s/' % (self.ref, session['id']),
            data={'portrait': on}, content_type='application/json', **self.auth)

    def feed(self, session):
        return self.client.get('/studio/%s/feed/' % session['token']).json()['data']

    def test_off_by_default_and_the_feed_says_so(self):
        session = self.a_session()
        self.assertFalse(session['portrait'])
        self.assertFalse(self.feed(session)['session']['portrait'])

    def test_switched_on_the_console_gets_the_vertical_layers(self):
        session = self.a_session()
        res = self.set_portrait(session, True)
        self.assertEqual(res.status_code, 200, res.content[:300])
        payload = res.json()['data']['session']
        self.assertTrue(payload['portrait'])
        urls = payload['portrait_slot_urls']
        self.assertEqual(sorted(urls), sorted(payload['slot_urls']))
        for role, url in urls.items():
            self.assertTrue(url.startswith(payload['slot_urls'][role]), role)
            self.assertTrue(url.endswith('?shape=portrait'), role)
        self.assertTrue(self.feed(session)['session']['portrait'])

    def test_the_switch_moves_the_version(self):
        session = self.a_session()
        before = self.feed(session)['version']
        self.set_portrait(session, True)
        on = self.feed(session)['version']
        self.assertNotEqual(before, on)
        self.set_portrait(session, False)
        self.assertNotEqual(on, self.feed(session)['version'])
        self.assertFalse(self.feed(session)['session']['portrait'])

    def test_a_stranger_cannot_switch_it(self):
        session = self.a_session()
        from .tests_studio_theme import an_organiser
        _other, other_auth = an_organiser('portrait_stranger')
        res = self.client.post(
            '/tournament/%s/studio/sessions/%s/' % (self.ref, session['id']),
            data={'portrait': True}, content_type='application/json', **other_auth)
        self.assertIn(res.status_code, (401, 403, 404))
        self.assertFalse(self.feed(session)['session']['portrait'])
