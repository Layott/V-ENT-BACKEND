"""Partner routes.

Two mounts, on purpose:

- `/api/v1/...` is the partner-facing read API, authenticated by an API key.
- `/partners/...` is everything else: applying, managing keys, the admin queue,
  the SSO endpoints, and inbound sign-in. Those are authenticated the way the
  rest of the platform is, by a session bearer token.
"""
from django.urls import path

from . import views_api as api
from . import views_api_houses as houses
from . import views_manage as manage
from . import views_shows as shows
from . import views_sso as sso
from . import views_studios as studios
from . import views_studio_api as studio_api

api_urlpatterns = [
    path('', api.api_index),
    path('whoami/', api.whoami),

    path('events/', api.events_list),
    path('events/<int:event_id>/', api.event_detail),

    path('tournaments/', api.tournaments_list),
    path('tournaments/<int:tournament_id>/', api.tournament_detail),
    path('tournaments/<int:tournament_id>/participants/', api.tournament_participants),
    path('tournaments/<int:tournament_id>/bracket/', api.tournament_bracket),
    path('tournaments/<int:tournament_id>/stats/', api.tournament_stats),
    path('tournaments/<str:tournament_ref>/structure/', api.tournament_structure),
    path('tournaments/<str:tournament_ref>/standings/', api.tournament_standings),
    path('tournaments/<str:tournament_ref>/registrations/', api.tournament_registrations_write),
    path('tournaments/<str:tournament_ref>/registrations/<str:reference>/',
         api.tournament_registration_remove),
    path('tournaments/<str:tournament_ref>/stations/', api.tournament_stations),
    path('tournaments/<str:tournament_ref>/matches/<int:match_id>/station/',
         api.match_station_write),

    # A game house's own system (inbox 757).
    path('houses/', houses.house_list),
    path('houses/webhook/', houses.webhook),
    path('houses/webhook/ping/', houses.webhook_ping),
    path('houses/<str:slug>/structure/', houses.structure),
    path('houses/<str:slug>/tournaments/', houses.tournament_list),
    path('houses/<str:slug>/tournaments/<str:tournament_ref>/', houses.tournament_read),
    path('houses/<str:slug>/tournaments/<str:tournament_ref>/accept/', houses.tournament_accept),
    path('houses/<str:slug>/tournaments/<str:tournament_ref>/decline/', houses.tournament_decline),
    path('houses/<str:slug>/tournaments/<str:tournament_ref>/matches/<int:match_id>/start/',
         houses.match_start_press),
    path('houses/<str:slug>/tournaments/<str:tournament_ref>/matches/<int:match_id>/start/undo/',
         houses.match_start_undo),
    path('houses/<str:slug>/tournaments/<str:tournament_ref>/matches/<int:match_id>/station/',
         houses.match_station),

    path('teams/', api.teams_list),
    path('teams/<int:team_id>/', api.team_detail),

    path('players/<str:username>/', api.player_detail),
    path('rankings/', api.rankings),

    # Game studios, by key (design section 14)
    path('studio/', studio_api.studio_index),
    path('studio/games/<str:slug>/deliveries/', studio_api.game_deliveries),
    path('studio/games/<str:slug>/link-codes/', studio_api.create_link_code),
    path('studio/games/<str:slug>/link-codes/<str:code_ref>/', studio_api.link_code_status),
    path('studio/games/<str:slug>/links/', studio_api.links),
    path('studio/games/<str:slug>/links/<str:link_ref>/unlink/', studio_api.unlink),
    path('studio/sessions/<str:session_ref>/', studio_api.session_view),
    path('studio/games/<str:slug>/accounts/<str:account_id>/next-match/', studio_api.next_match),
]

partner_urlpatterns = [
    # Applying and self-management
    path('scopes/', manage.scope_catalogue),
    path('apply/', manage.apply_partner),
    path('mine/', manage.my_partners),
    path('<int:partner_id>/update/', manage.update_partner),
    path('<int:partner_id>/keys/', manage.create_key),
    path('<int:partner_id>/keys/<int:key_id>/revoke/', manage.revoke_key),

    # Game studios (design section 14). The fixed words come before the slug,
    # and a game cannot take one of them as its address (STUDIO_RESERVED_SLUGS).
    path('studios/', studios.studios_home),
    path('studios/register/', studios.register_game),
    path('studios/sandbox-key/', studios.sandbox_key),
    path('studios/link/preview/', studios.link_preview),
    path('studios/link/confirm/', studios.link_confirm),
    path('studios/my-links/', studios.my_links),
    path('studios/my-links/<str:link_ref>/unlink/', studios.my_link_unlink),
    path('studios/tournament/<str:tournament_ref>/', studios.tournament_studio),
    path('studios/tournament/<str:tournament_ref>/connect/', studios.tournament_connect),
    path('studios/tournament/<str:tournament_ref>/disconnect/', studios.tournament_disconnect),
    path('studios/<str:slug>/', studios.game_detail),
    path('studios/<str:slug>/update/', studios.update_game),
    path('studios/<str:slug>/rotate-secret/', studios.rotate_secret),
    path('studios/<str:slug>/request-live/', studios.request_live),
    path('studios/<str:slug>/try-scoring/', studios.try_scoring),
    path('studios/<str:slug>/deliveries/', studios.game_deliveries),
    path('studios/<str:slug>/deliveries/<str:delivery_ref>/resend/', studios.resend_delivery),
    path('studios/<str:slug>/ping/', studios.ping_game),
    path('studios/<str:slug>/usage/', studios.game_usage),
    path('admin/studios/', studios.admin_studios),
    path('admin/studios/<str:slug>/review/', studios.admin_review_game),

    # Private shows: which partner may show a private tournament or event
    # (inbox 651). The organiser's own session, never an API key.
    path('shows/tournament/<str:ref>/', shows.show_grants, {'kind': 'tournament'}),
    path('shows/tournament/<str:ref>/<str:grant_ref>/take-back/', shows.show_take_back,
         {'kind': 'tournament'}),
    path('shows/event/<str:ref>/', shows.show_grants, {'kind': 'event'}),
    path('shows/event/<str:ref>/<str:grant_ref>/take-back/', shows.show_take_back,
         {'kind': 'event'}),

    # Which partner may set a tournament's stations (inbox 744).
    path('stations/tournament/<str:ref>/', shows.station_grants),
    path('stations/tournament/<str:ref>/<str:grant_ref>/take-back/', shows.station_take_back),

    # Admin review
    path('admin/list/', manage.admin_list),
    path('admin/<int:partner_id>/review/', manage.admin_review),
    path('admin/<int:partner_id>/sso-review/', manage.admin_sso_review),
    path('admin/<int:partner_id>/scopes/', manage.admin_set_scopes),
    path('admin/<int:partner_id>/redirects/', manage.admin_set_redirects),
    path('admin/<int:partner_id>/verification/', manage.admin_set_verification),
    path('admin/<int:partner_id>/keys/', manage.admin_issue_key),
    path('admin/<int:partner_id>/keys/<int:key_id>/rotate/', manage.admin_rotate_key),

    # V-ENT as a sign-in provider
    path('sso/metadata/', sso.sso_metadata),
    path('sso/authorize-info/', sso.sso_authorize_info),
    path('sso/approve/', sso.sso_approve),
    path('sso/token/', sso.sso_token),
    path('sso/userinfo/', sso.sso_userinfo),

    # Signing in to V-ENT with an outside account
    path('inbound/providers/', sso.inbound_providers),
    path('inbound/<str:provider>/disconnect/', sso.inbound_disconnect),
    path('inbound/<str:provider>/start/', sso.inbound_start),
    path('inbound/<str:provider>/callback/', sso.inbound_callback),
]
