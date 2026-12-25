"""
URL configuration for vent project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.views.generic.base import RedirectView

from vent_partners import urls as partner_urls
from vent_tournament import views_overlays as overlay_views
from vent_event import views_short_links as short_link_views
from vent_tournament import views_studio as studio_views
from vent_tournament import views_runsheet as runsheet_views
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    # Browsers and OBS ask every origin for /favicon.ico, and the overlays are
    # served from this one, so it was a 404 in every log (inbox 697, 11 December
    # 2026). The site's own icon answers for it.
    path("favicon.ico", RedirectView.as_view(
        url=settings.FRONTEND_URL.rstrip('/') + '/favicon.ico', permanent=True)),
    # The URL an organiser pastes into OBS or vMix. Root-mounted and short,
    # because it is typed into a machine at a venue, and public by token,
    # because a browser source cannot sign in.
    # The named address: the tournament or event, then the overlay's own name,
    # then the token. The names are a label and the token is the credential, so
    # a stale name still opens the right overlay rather than 404ing somebody
    # mid-broadcast. Listed first because it is the more specific pattern.
    # The EAFC card catalogue: scraped from Futbin, shared by every tournament.
    path("cards/", include("vent_cards.urls")),
    path("overlay/<str:owner>/<str:label>/<str:token>/",
         overlay_views.serve_overlay, name="serve_overlay_named"),
    # The bare address. Every URL ever handed out keeps working: this one is
    # pasted into an OBS scene collection that may not be opened for months.
    path("overlay/<str:token>/state/", overlay_views.overlay_state, name="overlay_state"),
    # The short permanent address: owner slug and the overlay's own name
    # (inbox 679). Two segments, so it cannot shadow the token/state routes.
    path("overlay/<str:owner>/<str:name>/",
         overlay_views.serve_overlay_named, name="serve_overlay_short"),
    path("overlay/<str:token>/", overlay_views.serve_overlay, name="serve_overlay"),
    # A shortened ticket link. Root-mounted and two characters long because the
    # length of the address is the entire feature: it is read aloud on a
    # livestream and printed on a flyer.
    path("s/<str:token>/", short_link_views.resolve_short_link,
         name="resolve_short_link"),
    # What a browser source reads. Public by token: OBS cannot sign in.
    path("studio/kinds/", studio_views.catalogue, name="studio_kinds"),
    path("studio/<str:token>/feed/", studio_views.feed, name="studio_feed"),
    # The run of show, at its share address. Root-mounted and short because
    # it is sent to a crew in a message and read on a phone, and public by
    # token because the person opening it has no account here.
    path("run-of-show/<str:token>/", runsheet_views.by_token,
         name="run_sheet_by_token"),

    path("auth/", include('vent_auth.urls')),
    path("tournament/", include('vent_tournament.urls')),
    path("event/", include('vent_event.urls')),
    # Tournaments and events on the organiser's own website (P8).
    path("sites/", include('vent_sites.urls')),
    # Circuits: seasons of tournaments ranked as one competition (P5).
    path("circuits/", include('vent_circuits.urls')),
    path("team/", include('vent_team.urls')),
    # Reviews of everything, one model (inbox 721).
    path("reviews/", include('vent_reviews.urls')),
    # Subscriptions and memberships an organiser sells.
    path("billing/", include('vent_billing.urls')),
    # Vermillion City. Every route inside is wrapped by `switch.gated`, and the
    # switch is OFF unless MARKETPLACE_ENABLED says otherwise, so mounting it
    # here opens nothing.
    path("marketplace/", include('vent_marketplace.urls')),
    path("anime/", include('vent_anime.urls')),
    # Root-mounted /setting/, /device/, /user/<id>/update/ for the settings page.
    # The partner API is versioned and mounted separately, because it is the one
    # surface outside developers build against and its URLs must stay put.
    path("api/v1/", include((partner_urls.api_urlpatterns, 'partner_api'))),
    path("partners/", include((partner_urls.partner_urlpatterns, 'partners'))),
    path("", include('vent_auth.urls_settings')),
]

# Serve uploaded media at the canonical MEDIA_URL (/media/) in dev. The per-app
# urls.py also append static() but those only serve under their mount prefix
# (/auth/media/, ...), so Django-generated `.url` / build_absolute_uri paths
# (which are /media/...) 404 without this root-level serve. Admin KYC review is
# the first surface to render a /media/ image directly, which exposed the gap.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Django's own admin is not mounted in production (CEO, 30 September 2026,
# inbox 400). Uploaded overlay HTML runs its script on this origin by design,
# and a staff member signed in here would have lent it their session. It had
# never been used: 0 log entries, 0 sessions, 0 superusers. The platform's
# admin is the console on the frontend. DJANGO_ADMIN_ENABLED=1 in .env mounts
# it again when a developer needs it.
if settings.DJANGO_ADMIN_ENABLED:
    urlpatterns.insert(0, path("admin/", admin.site.urls))
