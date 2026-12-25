from django.urls import path, include
from .views import *
from .views_standings import (
    record_fixture, set_league_rules, standings, tie_detail,
)
from .views_checkin import check_in, check_in_status, close_check_in, extend_check_in
from .views_bracket import (
    generate_bracket, report_match_score, confirm_match_score, raise_dispute,
    match_detail, distribute_prizes, cancel_tournament, my_disputes,
)
from django.conf import settings
from django.conf.urls.static import static

from . import views_formats
from . import views_intake
from . import views_venue
from . import views_houses
from . import views_stations
from . import views_game_settings
from . import views_br
from . import views_delete
from . import views_standings as standings_views
from vent_event import views_short_links as short_link_views
from . import views_running_order
from . import views_access
from . import views_invitations
from . import views_overlay_feed
from . import views_overlays
from . import views_stats
from . import views_squads
from vent_cards import views_lineups, views_review
from . import views_studio
from . import views_layers
from . import views_runsheet
from . import views_staff
from . import views_duplicate
from . import views_library
from . import views_blueprints
from . import views_registration_draft
from . import views_assets
from . import views_export
from . import views_mvp
from . import views_reminders
from . import views_scheduled
from . import views_requirements
from . import views_stages
from . import views_next
from . import views_feeds
from . import views_bracket_edit
from . import views_match_day
from . import views_prizes
from . import views_money
from . import views_rules

# Every tournament route takes `<str:tournament_id>` and resolves a slug or an
# id through `lookup.find`. Twenty-six of them used to take `<int:>`, which does
# not match a slug, and the console addresses tournaments by slug because the
# slug rule says no numeric id appears in an address a person can see.
#
# Django answered 404, and the frontend reads a 404 as "the backend has not
# shipped this endpoint yet", so the organiser was shown "Pending BE deploy" for
# Cancel & Refund on a feature that had worked for months.
#
# Slug or id, everywhere. A route that takes only one of the two is a route half
# the product cannot call.
urlpatterns = [
    # Blueprints and recurring tournaments (P7). Fixed words first, so
    # "blueprints" is never read as a tournament reference.
    # The library of ready overlays, public: names and descriptions only.
    path("overlay-library/", views_library.library, name="overlay_library"),
    path("overlay-library/<str:kind>/sample-feed/", views_library.library_sample,
         name="overlay_library_sample"),
    path("overlay-library/<str:kind>/<str:key>/", views_library.library_preview,
         name="overlay_library_preview"),
    path("blueprints/", views_blueprints.blueprint_list, name="tournament_blueprints"),
    path("blueprints/<str:blueprint_ref>/", views_blueprints.blueprint_detail,
         name="tournament_blueprint"),
    path("blueprints/<str:blueprint_ref>/make/", views_blueprints.blueprint_make,
         name="tournament_blueprint_make"),
    # Registrations from another list (inbox 608-8, B3). Saved mappings are
    # fixed words first; the three steps hang off the tournament.
    path("intake/mappings/", views_intake.mappings, name="intake_mappings"),
    path("intake/mappings/<int:mapping_id>/", views_intake.mapping_detail,
         name="intake_mapping"),
    path("<str:tournament_id>/game-settings/", views_game_settings.tournament_settings,
         name="game_settings"),
    path("<str:tournament_id>/stages/<int:stage_id>/game-settings/",
         views_game_settings.stage_settings, name="stage_game_settings"),
    path("<str:tournament_id>/matches/<int:match_id>/game-settings/",
         views_game_settings.match_settings, name="match_game_settings"),
    # A game house the tournament is played at, and the floor where its people
    # set each match's station (inbox 753).
    path("<str:tournament_id>/houses/", views_houses.tournament_houses, name="tournament_houses"),
    path("<str:tournament_id>/houses/<str:row_ref>/take-back/", views_houses.house_take_back,
         name="house_take_back"),
    path("<str:tournament_id>/houses/<str:row_ref>/stations/", views_houses.house_stations_add,
         name="house_stations_add"),
    path("<str:tournament_id>/floor/", views_houses.floor, name="floor"),
    path("<str:tournament_id>/floor/<int:match_id>/station/", views_houses.floor_station,
         name="floor_station"),
    path("<str:tournament_id>/floor/<int:match_id>/start/", views_houses.floor_start,
         name="floor_start"),
    path("<str:tournament_id>/floor/<int:match_id>/start/undo/", views_houses.floor_start_undo,
         name="floor_start_undo"),
    path("<str:tournament_id>/stations/", views_stations.station_list, name="stations"),
    path("<str:tournament_id>/stations/<str:station_slug>/", views_stations.station_detail,
         name="station_detail"),
    path("<str:tournament_id>/stations/<str:station_slug>/delete/", views_stations.station_delete,
         name="station_delete"),
    path("<str:tournament_id>/stations/<str:station_slug>/board/", views_stations.station_board,
         name="station_board"),
    path("<str:tournament_id>/intake/read/", views_intake.read, name="intake_read"),
    path("<str:tournament_id>/intake/preview/", views_intake.preview, name="intake_preview"),
    path("<str:tournament_id>/intake/import/", views_intake.run_import, name="intake_import"),
    # The venue fallback (build list B15): the copy down and the send back.
    path("<str:tournament_id>/venue/snapshot/", views_venue.snapshot, name="venue_snapshot"),
    path("<str:tournament_id>/venue/results/", views_venue.send_back, name="venue_results"),
    # From an address, on a press or a timer (build list B4).
    path("<str:tournament_id>/intake/fetch/", views_intake.fetch, name="intake_fetch"),
    path("<str:tournament_id>/intake/sources/", views_intake.sources, name="intake_sources"),
    path("<str:tournament_id>/intake/sources/<int:source_id>/", views_intake.source_detail,
         name="intake_source"),
    path("<str:tournament_id>/intake/sources/<int:source_id>/pull/", views_intake.source_pull,
         name="intake_source_pull"),
    # A registration saved as it goes (inbox 436). The list is first, so its
    # fixed words are never read as a tournament reference.
    path("registration-drafts/mine/", views_registration_draft.my_registration_drafts,
         name="tournament_registration_drafts_mine"),
    path("<str:tournament_id>/registration-draft/", views_registration_draft.registration_draft,
         name="tournament_registration_draft"),
    # The production studio. Operator side is tournament-scoped and signed in;
    # the browser-source side is token-scoped and public, mounted at the root.
    # Who may enter results, and what this viewer may do. See access.py.
    path("<str:tournament_id>/access/", views_staff.access, name="tournament_access"),
    path("<str:tournament_id>/staff/", views_staff.staff, name="tournament_staff"),
    # Inbox 446: an owner copies their tournament into a new draft.
    path("<str:tournament_id>/duplicate/", views_duplicate.duplicate_tournament,
         name="tournament_duplicate"),
    path("<str:tournament_id>/staff/<int:user_id>/", views_staff.staff_remove,
         name="tournament_staff_remove"),
    # The studio's media library: clips and pictures uploaded once and
    # called on whenever. See views_assets.
    # The run of show. The same six routes an event has, from the same
    # module: a document built for one of the two things V-ENT runs is a
    # feature half the platform does not have.
    path("<str:tournament_id>/run-of-show/", views_runsheet.tournament_run_sheet,
         name="tournament_run_sheet"),
    path("<str:tournament_id>/run-of-show/import/", views_runsheet.tournament_import,
         name="tournament_run_sheet_import"),
    path("<str:tournament_id>/run-of-show/days/", views_runsheet.tournament_days,
         name="tournament_run_sheet_days"),
    path("<str:tournament_id>/run-of-show/days/<int:day_id>/",
         views_runsheet.tournament_day_detail, name="tournament_run_sheet_day"),
    path("<str:tournament_id>/run-of-show/items/", views_runsheet.tournament_items,
         name="tournament_run_sheet_items"),
    path("<str:tournament_id>/run-of-show/items/<int:item_id>/",
         views_runsheet.tournament_item_detail, name="tournament_run_sheet_item"),
    path("<str:tournament_id>/studio/player-picture/", views_assets.player_picture,
         name="studio_player_picture"),
    path("<str:tournament_id>/studio/assets/", views_assets.assets,
         name="studio_assets"),
    path("<str:tournament_id>/studio/assets/<int:asset_id>/",
         views_assets.asset_detail, name="studio_asset_detail"),
    path("<str:tournament_id>/studio/matches/", views_studio.matches,
         name="studio_matches"),
    # The studio links that never change, and new ones on purpose.
    path("<str:tournament_id>/studio/links/", views_studio.links,
         name="studio_links"),
    path("<str:tournament_id>/studio/links/rotate/", views_studio.rotate_links,
         name="studio_links_rotate"),
    path("<str:tournament_id>/studio/sessions/", views_studio.sessions,
         name="studio_sessions"),
    path("<str:tournament_id>/studio/sessions/<int:session_id>/",
         views_studio.session_detail, name="studio_session_detail"),
    path("<str:tournament_id>/studio/sessions/<int:session_id>/on-air/",
         views_studio.on_air, name="studio_on_air"),
    path("<str:tournament_id>/studio/sessions/<int:session_id>/clock/",
         views_studio.clock, name="studio_clock"),
    # Who the broadcast names MVP (B8). Not /mvp/: that is the player-stats
    # MVP table, which Django matched second and so never reached.
    path("<str:tournament_id>/studio/mvp/", views_studio.mvp, name="tournament_mvp"),
    path("<str:tournament_id>/studio/sessions/<int:session_id>/element/<str:kind>/",
         views_studio.element, name="studio_element"),
    # The four layers an operator pastes into OBS once. See BroadcastSlot.
    path("<str:tournament_id>/studio/sessions/<int:session_id>/slot/<str:role>/",
         views_studio.slot, name="studio_slot"),
    # Text an operator put on top of a graphic. The same four addresses exist
    # for an uploaded file below and under /event/ for both, because "on any
    # overlay" is the whole of what was asked for.
    path("<str:tournament_id>/studio/sessions/<int:session_id>/element/"
         "<str:element_kind>/layers/",
         views_layers.tournament_element_layers, name="studio_element_layers"),
    path("<str:tournament_id>/studio/sessions/<int:session_id>/element/"
         "<str:element_kind>/layers/<int:layer_id>/",
         views_layers.tournament_element_layer_detail,
         name="studio_element_layer_detail"),

    # The catalogue the wizard asks its questions from. Public: somebody
    # deciding whether to run a tournament here should see what is
    # supported before they have an account.
    path('formats/', views_formats.format_catalogue, name='tournament_formats'),
    path('rule-presets/', views_rules.rule_presets, name='rule_presets'),
    # The organiser's own rules: read them, change them, put them back.
    path('<str:tournament_id>/rules/', views_rules.tournament_rules, name='tournament_rules'),
    # Who may enter, what they still owe, and the queue of what a person checks.
    path('<str:tournament_id>/stages/', views_stages.tournament_stages, name='tournament_stages'),
    path('<str:tournament_id>/feeds/', views_feeds.tournament_feeds, name='tournament_feeds'),
    path('<str:tournament_id>/feeds/<int:feed_id>/', views_feeds.delete_feed, name='tournament_feed_delete'),
    path('<str:tournament_id>/feeds/<int:feed_id>/pick/', views_feeds.pick_place, name='tournament_feed_pick'),
    path('<str:tournament_id>/feeds/<int:feed_id>/pull/', views_feeds.pull_feed, name='tournament_feed_pull'),
    path('<str:tournament_id>/qualifiers/<int:registration_id>/decline/', views_feeds.decline_place, name='tournament_qualifier_decline'),
    path('<str:tournament_id>/qualifiers/<int:registration_id>/recall/', views_feeds.recall_place, name='tournament_qualifier_recall'),
    path('<str:tournament_id>/stages/set/', views_stages.set_stages, name='set_stages'),
    path('<str:tournament_id>/stages/preset/', views_stages.stage_preset, name='stage_preset'),
    path('<str:tournament_id>/stages/<int:stage_id>/advance/', views_stages.advance_stage, name='advance_stage'),
    path('<str:tournament_id>/stages/<int:stage_id>/advance/preview/', views_stages.advance_preview, name='advance_preview'),
    path('<str:tournament_id>/stages/<int:stage_id>/draw/', views_stages.draw_stage, name='draw_stage'),
    path('<str:tournament_id>/stages/<int:stage_id>/format/', views_stages.stage_format, name='stage_format'),
    path('<str:tournament_id>/stages/<int:stage_id>/format/vote/', views_stages.vote_format, name='stage_format_vote'),
    path('<str:tournament_id>/stages/<int:stage_id>/format/settle/', views_stages.settle_format, name='stage_format_settle'),
    path('<str:tournament_id>/stages/<int:stage_id>/challenge/', views_stages.ladder_challenge, name='ladder_challenge'),
    path('<str:tournament_id>/stages/<int:stage_id>/finish/', views_stages.finish_stage, name='stage_finish'),
    path('<str:tournament_id>/stages/<int:stage_id>/lines/<int:line_id>/pull/', views_stages.pull_line, name='stage_line_pull'),
    # Editing a started tournament and the brackets inside it (inbox 450, 452).
    path('<str:tournament_id>/stages/adopt/', views_bracket_edit.adopt, name='stages_adopt'),
    path('<str:tournament_id>/stages/<int:stage_id>/undraw/', views_bracket_edit.undraw, name='stage_undraw'),
    path('<str:tournament_id>/stages/<int:stage_id>/reopen/', views_bracket_edit.reopen_stage, name='stage_reopen'),
    path('<str:tournament_id>/stages/<int:stage_id>/reformat/', views_bracket_edit.reformat, name='stage_reformat'),
    path('<str:tournament_id>/stages/<int:stage_id>/groups/<int:group>/reopen/', views_bracket_edit.reopen_group, name='stage_group_reopen'),
    path('<str:tournament_id>/stages/<int:stage_id>/rounds/<int:round_number>/delete/', views_bracket_edit.delete_round, name='stage_round_delete'),
    path('<str:tournament_id>/stages/<int:stage_id>/rounds/<int:round_number>/regenerate/', views_bracket_edit.regenerate_round, name='stage_round_regenerate'),
    path('<str:tournament_id>/bracket/swap/', views_bracket_edit.swap, name='bracket_swap'),
    path('<str:tournament_id>/bracket/replace/', views_bracket_edit.replace, name='bracket_replace'),
    path('<str:tournament_id>/bracket/edits/', views_bracket_edit.edits, name='bracket_edits'),
    path('<str:tournament_id>/matches/<int:match_id>/reopen/', views_bracket_edit.reopen_match, name='match_reopen'),
    path('<str:tournament_id>/matches/<int:match_id>/rules/', views_bracket_edit.match_rules, name='match_rules'),
    # Battle royale: lobbies, matches, results by hand and by screenshot.
    path('<str:tournament_id>/br/', views_br.battle_royale, name='br'),
    path('<str:tournament_id>/br/ensure/', views_br.ensure_stage, name='br_ensure'),
    path('<str:tournament_id>/br/<int:stage_id>/settings/', views_br.set_settings, name='br_settings'),
    path('<str:tournament_id>/br/<int:stage_id>/seats/move/', views_br.move_seat, name='br_move_seat'),
    path('<str:tournament_id>/br/<int:stage_id>/lobbies/<int:lobby_id>/', views_br.rename_lobby, name='br_lobby'),
    path('<str:tournament_id>/br/<int:stage_id>/lobbies/<int:lobby_id>/matches/', views_br.add_match, name='br_add_match'),
    path('<str:tournament_id>/br/<int:stage_id>/finish/', views_br.finish, name='br_finish'),
    path('<str:tournament_id>/br/matches/<int:map_id>/', views_br.match_detail, name='br_match'),
    path('<str:tournament_id>/br/matches/<int:map_id>/results/', views_br.match_results, name='br_results'),
    path('<str:tournament_id>/br/matches/<int:map_id>/read/', views_br.ocr_upload, name='br_read'),
    path('<str:tournament_id>/br/reads/<int:job_id>/', views_br.ocr_job, name='br_read_job'),
    path('<str:tournament_id>/br/reads/<int:job_id>/images/<int:index>/', views_br.ocr_image, name='br_read_image'),
    path('<str:tournament_id>/br/reads/<int:job_id>/commit/', views_br.ocr_commit, name='br_read_commit'),
    # Short addresses for a tournament, the same mechanism the events side
    # uses. By slug as well as id, because this is reached from the share
    # dialog on a page addressed by name.
    # How this league is scored, and corrections to it. The table itself is
    # already served by the existing standings endpoint, now carrying the rest
    # of the columns rather than a second endpoint beside it.
    path('<str:tournament_id>/stat-settings/', standings_views.stat_settings,
         name='tournament_stat_settings'),
    path('<str:tournament_id>/league-adjustment/', standings_views.league_adjustment,
         name='tournament_league_adjustment'),
    path('<str:tournament_id>/head-to-head/', standings_views.head_to_head,
         name='tournament_head_to_head'),
    path('<str:tournament_id>/short-links/', short_link_views.tournament_short_links,
         name='tournament_short_links'),
    path('<str:tournament_id>/short-links/<int:link_id>/',
         short_link_views.delete_tournament_short_link,
         name='delete_tournament_short_link'),
    path('<str:tournament_id>/requirements/', views_requirements.entry_requirements, name='entry_requirements'),
    path('<str:tournament_id>/requirements/set/', views_requirements.set_entry_requirements, name='set_entry_requirements'),
    path('<str:tournament_id>/requirements/mine/', views_requirements.my_entry_status, name='my_entry_status'),
    path('<str:tournament_id>/requirements/<int:requirement_id>/submit/', views_requirements.submit_requirement, name='submit_requirement'),
    path('<str:tournament_id>/requirements/queue/', views_requirements.review_queue, name='requirement_queue'),
    path('<str:tournament_id>/requirements/queue/<int:submission_id>/', views_requirements.review_submission, name='review_submission'),
    path('<str:tournament_id>/rules/set/', views_rules.set_tournament_rules, name='set_tournament_rules'),
    path('<str:tournament_id>/rules/reset/', views_rules.reset_tournament_rules, name='reset_tournament_rules'),
    path('games/<int:game_id>/modes/', views_formats.game_modes, name='game_modes'),
    path('prize-rates/', prize_rates, name='prize_rates'),
    path("create-tournament/", create_tournament, name="create_tournament"),
    path("search-tournament/", search_tournament, name="search_tournament"),
    path("join-tournament/", join_tournament, name="join_tournament"),
    path("register-tournament/", join_tournament, name="register_tournament"),  # alias
    path("get-all-tournaments/", get_all_tournaments, name="get_all_tournaments"),
    path("view-tournament/<str:tournament_id>/", view_tournament, name="view_tournament"),
    path("view-user-drafted-tournaments/", view_user_drafted_tournaments, name="view_user_drafted_tournaments"),
    path("get-tournament-brackets/<str:tournament_id>/", get_tournament_brackets, name="get_tournament_brackets"),
    path("get-tournament-participants/<str:tournament_id>/", get_tournament_participants, name="get_tournament_participants"),
    path("update-bracket/<str:tournament_id>/", update_bracket, name="update_bracket"),
    path("get-organizer-tournaments/", get_organizer_tournaments, name="get_organizer_tournaments"),
    path("get-helping-tournaments/", get_helping_tournaments, name="get_helping_tournaments"),
    path("delete-draft/<str:tournament_id>/", delete_draft, name="delete_draft"),
    # Deleting a published tournament, which nothing could do: the only path
    # was `delete-draft/`, which refuses anything published and destroyed the
    # row outright. This one is reversible and an admin can restore it.
    path("<str:tournament_id>/delete/", views_delete.delete_tournament,
         name="delete_tournament"),
    path("<str:tournament_id>/restore/", views_delete.restore_tournament,
         name="restore_tournament"),
    path("edit-tournament/<str:tournament_id>/", edit_tournament, name="edit_tournament"),

    # --- M1 lifecycle endpoints ------------------------------------------
    path("<str:tournament_id>/generate-bracket/", generate_bracket, name="generate_bracket"),
    path("<str:tournament_id>/distribute-prizes/", distribute_prizes, name="distribute_prizes"),
    # Who would be paid what, before anybody is, and paying it on a timer.
    path("<str:tournament_id>/prizes/plan/", views_prizes.prize_plan,
         name="prize_plan"),
    path("<str:tournament_id>/prizes/schedule/", views_prizes.prize_schedule,
         name="prize_schedule"),
    # What the entries earn and paying it out: the same ledger as an event.
    path("<str:tournament_id>/entry-quote/", views_money.entry_quote, name="entry_quote"),
    path("<str:tournament_id>/earnings/", views_money.earnings, name="tournament_earnings"),
    path("<str:tournament_id>/settle/", views_money.settle, name="tournament_settle"),
    path("<str:tournament_id>/cancel/", cancel_tournament, name="cancel_tournament"),
    path("match/<int:match_id>/", match_detail, name="match_detail"),
    path("match/<int:match_id>/report-score/", report_match_score, name="report_match_score"),
    path("match/<int:match_id>/check-in/", views_match_day.check_in, name="match_check_in"),
    path("match/<int:match_id>/room/", views_match_day.set_room, name="match_room"),
    path("match/<int:match_id>/half-time/", views_match_day.set_half_time, name="match_half_time"),
    path("match/<int:match_id>/time/", views_match_day.set_time, name="match_time"),
    path("match/<int:match_id>/place/", views_match_day.set_place, name="match_place"),
    path("match/<int:match_id>/live/", views_match_day.live_score, name="match_live_score"),
    path("match/<int:match_id>/start/", views_match_day.start_match, name="match_start"),
    path("match/<int:match_id>/start/undo/", views_match_day.undo_start, name="match_start_undo"),
    path("match/<int:match_id>/neither/", views_match_day.neither_turned_up, name="match_neither"),
    path("<str:tournament_id>/matches/<int:match_id>/disputes/<int:dispute_id>/rule/",
         views_match_day.rule_on_dispute, name="match_dispute_rule"),
    path("match/<int:match_id>/confirm-score/", confirm_match_score, name="confirm_match_score"),
    path("match/<int:match_id>/raise-dispute/", raise_dispute, name="raise_dispute"),
    path("match/<int:match_id>/dispute/", raise_dispute, name="raise_dispute_alias"),  # contract-table alias
    path("my-disputes/", my_disputes, name="my_disputes"),

    # --- check-in ---------------------------------------------------------
    path("<str:tournament_id>/check-in/", check_in, name="check_in"),
    path("<str:tournament_id>/check-in/status/", check_in_status, name="check_in_status"),
    path("<str:tournament_id>/close-check-in/", close_check_in, name="close_check_in"),
    # Leaders, every entrant's record and head to head, derived from the results (inbox 306).
    path("<str:tournament_id>/stats/", views_stats.tournament_stats, name="tournament_stats"),
    path("<str:tournament_id>/stats/head-to-head/", views_stats.tournament_head_to_head, name="tournament_head_to_head"),
    path("<str:tournament_id>/extend-check-in/", extend_check_in, name="extend_check_in"),

    # --- league: both tables, and the games inside a tie ------------------
    # Public, because a league table is the most shareable thing a tournament
    # produces and putting it behind a sign-in keeps the competition invisible.
    path("<str:tournament_id>/standings/", standings, name="tournament_standings"),
    path("<str:tournament_id>/export/", views_export.export_tournament,
         name="tournament_export"),
    # Telling entrants what they have to do, before they miss it.
    path("<str:tournament_id>/remind/", views_reminders.send_reminder,
         name="send_reminder"),
    path("<str:tournament_id>/remind/audience/",
         views_reminders.reminder_audience, name="reminder_audience"),
    # Reminders set now, for the platform to send later.
    path("<str:tournament_id>/remind/scheduled/",
         views_scheduled.scheduled_reminders, name="scheduled_reminders"),
    path("<str:tournament_id>/remind/scheduled/<int:reminder_id>/",
         views_scheduled.cancel_scheduled_reminder,
         name="cancel_scheduled_reminder"),
    # What counts as a good game here, the stat lines, and the award.
    path("<str:tournament_id>/metrics/", views_mvp.tournament_metrics,
         name="tournament_metrics"),
    path("<str:tournament_id>/matches/<int:match_id>/stats/",
         views_mvp.match_stats, name="match_stats"),
    path("<str:tournament_id>/mvp/", views_mvp.mvp_table, name="mvp_table"),
    path("<str:tournament_id>/mvp/award/", views_mvp.award_mvp,
         name="award_mvp"),
    # Codes anybody holding one can spend.
    path("<str:tournament_id>/invites/", views_access.invites, name="tournament_invites"),
    # Invitations addressed to a named player or a named team.
    path("<str:tournament_id>/invitations/", views_invitations.invitations,
         name="tournament_invitations"),
    # What the person who was invited can see. The organiser's list is theirs
    # alone, so without this a recipient has no way to reach their own.
    path("<str:tournament_id>/invitations/mine/", views_invitations.my_invitation,
         name="tournament_my_invitation"),
    path("<str:tournament_id>/invitations/<int:invitation_id>/",
         views_invitations.invitation_detail, name="tournament_invitation_detail"),
    path("<str:tournament_id>/invitations/<int:invitation_id>/respond/",
         views_invitations.respond, name="tournament_invitation_respond"),
    path("<str:tournament_id>/invites/download/", views_access.invites_download,
         name="tournament_invites_download"),
    # One code, the join link built on it, and claiming a typed name (inbox 742,
    # 743). `invites/download/` is listed above, so it is not read as a code.
    path("<str:tournament_id>/invites/<str:code>/", views_access.invite_detail,
         name="tournament_invite_detail"),
    path("<str:tournament_id>/join/<str:code>/", views_access.join_link,
         name="tournament_join_link"),
    path("<str:tournament_id>/join/<str:code>/claim/", views_access.join_claim,
         name="tournament_join_claim"),
    path("<str:tournament_id>/claims/", views_access.claims,
         name="tournament_claims"),
    path("<str:tournament_id>/claims/<str:token>/", views_access.claim_answer,
         name="tournament_claim_answer"),
    path("<str:tournament_id>/claims/<str:token>/withdraw/", views_access.claim_withdraw,
         name="tournament_claim_withdraw"),
    path("<str:tournament_id>/registrations/", views_access.registrations,
         name="tournament_registrations_manage"),
    path("<str:tournament_id>/running-order/", views_running_order.running_order,
         name="tournament_running_order"),
    path("<str:tournament_id>/running-order/set/", views_running_order.set_running_order,
         name="set_tournament_running_order"),
    # A tournament in the shape a stream overlay consumes. Public and
    # cheap: it is polled by OBS at a venue for hours, and carries
    # nothing that is not already on the public tournament page.
    path("<str:tournament_id>/overlay-feed/", views_overlay_feed.overlay_feed,
         name="tournament_overlay_feed"),
    # A player's EAFC lineup for this tournament, and the deadline the
    # organiser sets for it.
    path("<str:tournament_id>/lineup/", views_lineups.my_lineup,
         name="tournament_my_lineup"),
    # BEFORE the `<str:username>` route below, which would otherwise swallow
    # it and look for a player called "submit". Django takes the first match,
    # so a literal segment must be declared above a parameter in the same
    # position or it is unreachable.
    path("<str:tournament_id>/lineup/submit/", views_review.submit_lineup,
         name="tournament_submit_lineup"),
    path("<str:tournament_id>/lineup/<str:username>/", views_lineups.player_lineup,
         name="tournament_player_lineup"),
    path("<str:tournament_id>/lineups/", views_lineups.tournament_lineups,
         name="tournament_lineups"),
    path("<str:tournament_id>/lineup-rules/", views_lineups.lineup_rules,
         name="tournament_lineup_rules"),
    # Checking a submitted squad, and the rules it has to satisfy.
    path("<str:tournament_id>/squad-rules/", views_review.squad_rules_view,
         name="tournament_squad_rules"),
    path("<str:tournament_id>/lineups/<str:username>/review/",
         views_review.review_lineup, name="tournament_review_lineup"),
    # Sides assembled for one tournament out of people from anywhere, and
    # entrants an organiser puts in directly rather than by invitation.
    path("<str:tournament_id>/squads/", views_squads.squads,
         name="tournament_squads"),
    path("<str:tournament_id>/squads/<int:squad_id>/", views_squads.squad_detail,
         name="tournament_squad_detail"),
    path("<str:tournament_id>/squads/<int:squad_id>/members/",
         views_squads.squad_members, name="tournament_squad_members"),
    path("<str:tournament_id>/squads/<int:squad_id>/members/<str:username>/",
         views_squads.squad_member_detail, name="tournament_squad_member_detail"),
    path("<str:tournament_id>/squads/<int:squad_id>/enter/",
         views_squads.squad_enter, name="tournament_squad_enter"),
    path("<str:tournament_id>/entrants/", views_squads.entrants,
         name="tournament_entrants"),
    # Uploading an overlay and getting the URL that goes into OBS.
    path("<str:tournament_id>/overlays/", views_overlays.overlays,
         name="tournament_overlays"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/",
         views_overlays.overlay_detail, name="tournament_overlay_detail"),
    # A whole pack at once, and a new revision behind the same address.
    path("<str:tournament_id>/overlays/plan/",
         views_overlays.overlay_plan, name="tournament_overlay_plan"),
    # Ready overlays, one overlay's looks and the show's production kit.
    path("<str:tournament_id>/overlays/library/",
         views_library.tournament_library, name="tournament_overlay_library"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/looks/",
         views_library.tournament_looks, name="tournament_overlay_looks"),
    path("<str:tournament_id>/kit/", views_library.tournament_kit,
         name="tournament_kit"),
    path("<str:tournament_id>/kit/apply/", views_library.tournament_kit_apply,
         name="tournament_kit_apply"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/file/",
         views_overlays.overlay_file, name="tournament_overlay_file"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/file/undo/",
         views_overlays.overlay_file_undo, name="tournament_overlay_file_undo"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/elements/",
         views_overlays.design_elements, name="overlay_design_elements"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/bindings/",
         views_overlays.design_bindings, name="overlay_design_bindings"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/suggest/",
         views_overlays.design_suggest, name="overlay_design_suggest"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/on-air/",
         views_overlays.overlay_on_air, name="tournament_overlay_on_air"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/animation/",
         views_overlays.design_animation, name="overlay_design_animation"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/layers/",
         views_layers.tournament_overlay_layers,
         name="tournament_overlay_layers"),
    path("<str:tournament_id>/overlays/<int:overlay_id>/layers/<int:layer_id>/",
         views_layers.tournament_overlay_layer_detail,
         name="tournament_overlay_layer_detail"),
    path("<str:tournament_id>/next-actions/", views_next.next_actions_for_viewer,
         name="tournament_next_actions"),
    path("<str:tournament_id>/actions-list/", views_next.tournament_actions_list,
         name="tournament_actions_list"),
    path("tie/<int:tie_id>/", tie_detail, name="tie_detail"),
    path("tie/<int:tie_id>/record/", record_fixture, name="record_tie_fixture"),
    path("<str:tournament_id>/league-rules/", set_league_rules, name="set_league_rules"),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)