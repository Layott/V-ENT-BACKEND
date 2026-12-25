"""api.v-ent.co/favicon.ico answers with the site's icon (inbox 697).

Browsers and OBS browser sources ask every origin for /favicon.ico. The overlays
are served from the API's origin, so the request 404ed in every log.
"""
from django.conf import settings
from django.test import SimpleTestCase


class FaviconTests(SimpleTestCase):
    def test_the_api_origin_points_at_the_site_icon(self):
        res = self.client.get('/favicon.ico')
        self.assertEqual(res.status_code, 301)
        self.assertEqual(res['Location'], settings.FRONTEND_URL.rstrip('/') + '/favicon.ico')
