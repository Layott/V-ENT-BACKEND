"""No address is mounted twice (4 December 2026).

Build list B8 mounted the broadcast MVP door at /tournament/<ref>/mvp/, which
was already the player-stats MVP table. Django answers with the first pattern
that matches, so the table stopped being reachable from every screen that
read it, and nothing failed: both views exist, both have tests, and the tests
of the second one call it through the address the first one now owns. It
surfaced only when the whole suite ran.

So: walk the whole URL configuration, and fail when two patterns read the same
(the same text with the converter names dropped, since `<str:a>` and
`<str:b>` match exactly the same requests).
"""
import re

from django.test import SimpleTestCase
from django.urls import URLPattern, URLResolver, get_resolver

_NAME = re.compile(r'<(\w+):\w+>')


def _shape(route):
    return _NAME.sub(r'<\1>', route)


def mounted(patterns, prefix=''):
    """(address shape, view label) for every pattern under `patterns`."""
    out = []
    for p in patterns:
        text = prefix + _shape(str(p.pattern))
        if isinstance(p, URLResolver):
            out.extend(mounted(p.url_patterns, text))
        elif isinstance(p, URLPattern):
            view = getattr(p.callback, '__name__', repr(p.callback))
            out.append((text, '%s.%s' % (getattr(p.callback, '__module__', '?'), view)))
    return out


def shadowed(pairs):
    """Addresses mounted more than once, each with the views that share it."""
    seen = {}
    for address, view in pairs:
        seen.setdefault(address, []).append(view)
    return {a: v for a, v in seen.items() if len(v) > 1}


class UrlShadowingTests(SimpleTestCase):
    def test_the_checker_sees_the_mvp_collision_and_lets_a_lone_route_be(self):
        from django.urls import path

        def a(request):
            return None

        def b(request):
            return None

        clash = [path('<str:tournament_id>/mvp/', a), path('<str:t>/mvp/', b),
                 path('<str:tournament_id>/mvp/award/', b)]
        self.assertEqual(list(shadowed(mounted(clash))), ['<str>/mvp/'])
        alone = [path('<str:tournament_id>/studio/mvp/', a), path('<str:tournament_id>/mvp/', b)]
        self.assertEqual(shadowed(mounted(alone)), {})

    def test_no_address_on_the_site_is_mounted_twice(self):
        found = shadowed(mounted(get_resolver().url_patterns))
        # Static and media serving is appended by several apps' urls.py and
        # answers the same files either way.
        found = {a: v for a, v in found.items() if 'django.views.static' not in ' '.join(v)}
        self.assertEqual(found, {}, 'Mounted twice; the second never answers: %s' % found)
