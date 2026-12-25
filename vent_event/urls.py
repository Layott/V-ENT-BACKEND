from django.urls import path
from django.conf import settings
from django.conf.urls.static import static

from . import views_delete
from . import views_guest, views_recovery
from vent_tournament import views_overlays as overlay_views
from vent_tournament import views_overlay_feed as overlay_feed_views
from vent_tournament import views_studio as studio_views
from vent_tournament import views_library as library_views
from vent_tournament import views_layers as layer_views
from vent_tournament import views_runsheet as runsheet_views
from vent_tournament import views_assets as asset_views
from . import views_sponsors
from . import views_holds
from . import views_announce
from . import views_together
from . import views_location_history
from . import views_vendor_review
from . import views_metrics
from . import views_track
from . import views_ledger
from . import views_transfer
from . import views_comp
from . import views_referrals
from . import views_map
from . import views_polls
from . import views_games
from . import views_self_check_in
from . import views_door
from . import views_sessions
from . import views_waitlist
from . import views_tiers
from . import views_site
from . import views_limits
from . import views_short_links
from .views import create_event, get_all_events, view_event, edit_event, price_currencies
from .views_tickets import (
    ticket_types, ticket_quote, buy_ticket, my_tickets, check_in_ticket,
    event_attendees,
)
from .views_vendor_shop import (
    my_stalls, my_stall_detail, my_product, my_stall_orders,
    my_order_status, my_stall_staff, my_stall_staff_member,
)
from .views_event_shop import event_shop
from .views_vendor_slots import event_slots, event_slot_detail, buy_slot
from .views_slot_pictures import slot_pictures, slot_picture_detail, slot_pictures_order, venue_layout
from .views_vendors import (
    event_vendors, vendor_detail, create_vendor, create_product,
    create_order, my_vendor_orders, vendor_orders, collect_order, contact_vendor, quote_order,
    cancel_my_order,
)
from .views_promos import (
    event_referrals, event_referral_detail, event_promos, event_promo_detail,
    event_managers, event_manager_detail, my_events, event_access,
)
from .views_linking import (
    event_tournaments, linkable_tournaments, link_tournament, unlink_tournament,
    set_shared_ticketing,
)


urlpatterns = [
    path("create-event/", create_event, name="create_event"),
    # Which currencies an event's ticket prices may be set in (inbox 642).
    # A literal segment, so it sits above every <event_id> pattern.
    path("price-currencies/", price_currencies, name="price_currencies"),
    path("get-all-events/", get_all_events, name="get_all_events"),
    path("view-event/<str:event_id>/", view_event, name="view_event"),
    path("edit-event/<str:event_id>/", edit_event, name="edit_event"),
    # Party games (inbox 434, 435, 439). The catalogue first: its literal
    # segments must not be read as an event called "party-games".
    path("party-games/catalogue/", views_games.catalogue, name="party_games_catalogue"),
    path("<str:event_id>/games/", views_games.games, name="event_games"),
    path("<str:event_id>/games/mine/", views_games.my_games, name="event_games_mine"),
    path("<str:event_id>/games/vote/", views_games.games_vote, name="event_games_vote"),
    path("<str:event_id>/games/vote/<int:poll_id>/run/", views_games.games_vote_run,
         name="event_games_vote_run"),
    path("<str:event_id>/games/<int:game_id>/", views_games.game_detail, name="event_game_detail"),
    path("<str:event_id>/games/<int:game_id>/entries/", views_games.game_entries_list,
         name="event_game_entries"),
    path("<str:event_id>/games/<int:game_id>/join/", views_games.join_game, name="event_game_join"),
    path("<str:event_id>/games/<int:game_id>/leave/", views_games.leave_game, name="event_game_leave"),
    # Vendor shops
    # Pitches an organiser is SELLING. Literal segments first so the buy
    # route cannot be swallowed by the detail one.
    path("<str:event_id>/slots/", event_slots, name="event_slots"),
    path("<str:event_id>/slots/<int:slot_id>/buy/", buy_slot, name="buy_slot"),
    path("<str:event_id>/slots/<int:slot_id>/pictures/", slot_pictures, name="slot_pictures"),
    path("<str:event_id>/slots/<int:slot_id>/pictures/order/", slot_pictures_order, name="slot_pictures_order"),
    path("<str:event_id>/slots/<int:slot_id>/pictures/<int:picture_id>/", slot_picture_detail, name="slot_picture_detail"),
    path("<str:event_id>/venue-layout/", venue_layout, name="venue_layout"),
    path("<str:event_id>/slots/<int:slot_id>/", event_slot_detail, name="event_slot_detail"),
    path("<str:event_id>/vendors/", event_vendors, name="event_vendors"),
    # The event's own shop (inbox 550).
    path("<str:event_id>/shop/", event_shop, name="event_shop"),
    path("<str:event_id>/vendors/create/", create_vendor, name="create_vendor"),
    path("<str:event_id>/vendor/<str:vendor_id>/", vendor_detail, name="vendor_detail"),
    path("vendor/<str:vendor_id>/products/", create_product, name="create_vendor_product"),
    path("vendor/<str:vendor_id>/order/", create_order, name="create_vendor_order"),
    path("vendor/<str:vendor_id>/contact/", contact_vendor, name="contact_vendor"),
    path("vendor/<str:vendor_id>/quote/", quote_order, name="quote_vendor_order"),
    path("vendor/<str:vendor_id>/orders/", vendor_orders, name="vendor_orders"),
    path("vendor/order/<str:code>/collect/", collect_order, name="collect_vendor_order"),
    # The buyer cancels within the shop's refund policy (inbox 554).
    path("vendor/order/<str:code>/cancel/", cancel_my_order, name="cancel_my_vendor_order"),
    path("vendor-orders/", my_vendor_orders, name="my_vendor_orders"),
    # The organiser's side: every stall at the event and the yes or no on
    # each. "Approve each stall before it opens" had no door until now.
    path("<str:event_id>/stalls/manage/", views_vendor_review.event_stalls_manage,
         name="event_stalls_manage"),
    path("<str:event_id>/stall/<str:vendor_id>/decide/", views_vendor_review.decide_stall,
         name="decide_stall"),

    # Deleting an event, which had no path at all, and putting it back. Same
    # rules and the same refusals as the tournament twin.
    path("<str:event_id>/delete/", views_delete.delete_event, name="delete_event"),
    path("<str:event_id>/cancel/", views_delete.cancel_event, name="cancel_event"),
    path("<str:event_id>/restore/", views_delete.restore_event, name="restore_event"),

    # Running a stall. Nothing on the site called ANY of the vendor endpoints
    # until now: somebody who bought a pitch got a stall they could not stock.
    # Literal segments before the parameterised ones.
    path("my-stalls/", my_stalls, name="my_stalls"),
    path("my-stalls/<str:vendor_id>/", my_stall_detail, name="my_stall_detail"),
    path("my-stalls/<str:vendor_id>/orders/", my_stall_orders, name="my_stall_orders"),
    path("my-stalls/<str:vendor_id>/orders/<str:code>/status/", my_order_status,
         name="my_order_status"),
    path("my-stalls/<str:vendor_id>/products/<int:product_id>/", my_product,
         name="my_product"),
    # The people running a stall with its owner (inbox 553).
    path("my-stalls/<str:vendor_id>/staff/", my_stall_staff, name="my_stall_staff"),
    path("my-stalls/<str:vendor_id>/staff/<str:username>/", my_stall_staff_member,
         name="my_stall_staff_member"),

    # Ticketing
    path("my-tickets/", my_tickets, name="my_tickets"),
    path("my-events/", my_events, name="my_events"),
    path("ticket/<str:code>/check-in/", check_in_ticket, name="check_in_ticket"),
    path("door/seal-key/", views_door.seal_key, name="door_seal_key"),
    # Admitting yourself, where the organiser allows it. No Bearer token
    # required: a guest has no account, and the code plus the address it was
    # sent to is what stands in for a steward.
    path("ticket/<str:code>/self-check-in/", views_self_check_in.self_check_in,
         name="self_check_in"),
    path("<str:event_id>/self-check-in/settings/",
         views_self_check_in.self_check_in_settings,
         name="self_check_in_settings"),
    path("<str:event_id>/ticket-types/", ticket_types, name="ticket_types"),
    # What a purchase costs, from the same function that charges for it. The
    # panel used to multiply the price by the quantity and disagreed with the
    # checkout on every tier carrying a group or early bird rate.
    path("<str:event_id>/quote/", ticket_quote, name="ticket_quote"),
    path("<str:event_id>/sessions/", views_sessions.sessions, name="event_sessions"),
    path("<str:event_id>/sessions/manage/", views_sessions.manage_sessions, name="manage_sessions"),
    path("<str:event_id>/sessions/<int:session_id>/", views_sessions.session_detail, name="session_detail"),
    path("<str:event_id>/waitlist/", views_waitlist.join_waitlist, name="join_waitlist"),
    path("<str:event_id>/waitlist/mine/", views_waitlist.my_waitlist_place, name="my_waitlist_place"),
    path("<str:event_id>/waitlist/all/", views_waitlist.event_waitlist, name="event_waitlist"),
    path("<str:event_id>/holds/", views_holds.holds, name="event_holds"),
    path("<str:event_id>/holds/<int:hold_id>/release/", views_holds.release_hold, name="release_hold"),
    path("<str:event_id>/holds/<int:hold_id>/issue/", views_holds.issue_hold, name="issue_hold"),
    path("<str:event_id>/money/", views_holds.event_money, name="event_money"),
    path("<str:event_id>/tiers/", views_tiers.create_tier, name="create_tier"),
    # The event's own website and embeds (inbox 360). Read in the event payload.
    path("<str:event_id>/site/", views_site.event_site, name="event_site"),
    # How many tickets one address may hold, per type, per day, or across the
    # whole event. One endpoint for all three scopes, because a screen that
    # edits them together should not have to write them one request at a time.
    path("<str:event_id>/email-limits/", views_limits.email_limits,
         name="email_limits"),
    # Stream overlays for an event, the same mechanism tournaments have.
    # What an event overlay fills itself from. Public by design: a browser
    # source in OBS has no session and cannot sign in.
    path("<str:event_id>/overlay-feed/", overlay_feed_views.event_overlay_feed,
         name="event_overlay_feed"),
    path("<str:event_id>/overlays/", overlay_views.event_overlays,
         name="event_overlays"),
    path("<str:event_id>/overlays/<int:overlay_id>/", overlay_views.event_overlay_detail,
         name="event_overlay_detail"),
    path("<str:event_id>/overlays/plan/", overlay_views.event_overlay_plan,
         name="event_overlay_plan"),
    path("<str:event_id>/overlays/library/", library_views.event_library,
         name="event_overlay_library"),
    path("<str:event_id>/overlays/<int:overlay_id>/looks/", library_views.event_looks,
         name="event_overlay_looks"),
    path("<str:event_id>/kit/", library_views.event_kit, name="event_kit"),
    path("<str:event_id>/kit/apply/", library_views.event_kit_apply,
         name="event_kit_apply"),
    path("<str:event_id>/overlays/<int:overlay_id>/file/", overlay_views.event_overlay_file,
         name="event_overlay_file"),
    path("<str:event_id>/overlays/<int:overlay_id>/file/undo/",
         overlay_views.event_overlay_file_undo, name="event_overlay_file_undo"),
    path("<str:event_id>/overlays/<int:overlay_id>/on-air/",
         overlay_views.event_overlay_on_air, name="event_overlay_on_air"),
    path("<str:event_id>/overlays/<int:overlay_id>/animation/",
         overlay_views.event_overlay_animation, name="event_overlay_animation"),
    # Wiring a design to the event's data, as a tournament's is wired.
    path("<str:event_id>/overlays/<int:overlay_id>/elements/",
         overlay_views.event_design_elements, name="event_design_elements"),
    path("<str:event_id>/overlays/<int:overlay_id>/bindings/",
         overlay_views.event_design_bindings, name="event_design_bindings"),
    path("<str:event_id>/overlays/<int:overlay_id>/suggest/",
         overlay_views.event_design_suggest, name="event_design_suggest"),
    # Text on top of an uploaded overlay, the same four addresses a tournament
    # has. An event broadcast has captions exactly as a tournament does.
    path("<str:event_id>/overlays/<int:overlay_id>/layers/",
         layer_views.event_overlay_layers, name="event_overlay_layers"),
    path("<str:event_id>/overlays/<int:overlay_id>/layers/<int:layer_id>/",
         layer_views.event_overlay_layer_detail,
         name="event_overlay_layer_detail"),
    # The production studio for an event: the same three routes a tournament
    # has, the same console, the same feed. The graphics differ (a programme
    # rather than a bracket); see BroadcastElement.kinds_for.
    path("<str:event_id>/studio/assets/", asset_views.event_assets,
         name="event_studio_assets"),
    path("<str:event_id>/studio/assets/<int:asset_id>/",
         asset_views.event_asset_detail, name="event_studio_asset_detail"),
    path("<str:event_id>/studio/links/", studio_views.event_links,
         name="event_studio_links"),
    path("<str:event_id>/studio/links/rotate/", studio_views.event_rotate_links,
         name="event_studio_links_rotate"),
    path("<str:event_id>/studio/sessions/", studio_views.event_sessions,
         name="event_studio_sessions"),
    path("<str:event_id>/studio/sessions/<int:session_id>/",
         studio_views.event_session_detail, name="event_studio_session_detail"),
    path("<str:event_id>/studio/sessions/<int:session_id>/element/<str:kind>/",
         studio_views.event_element, name="event_studio_element"),
    # The four layers, the same four an event broadcast gets.
    path("<str:event_id>/studio/sessions/<int:session_id>/slot/<str:role>/",
         studio_views.event_slot, name="event_studio_slot"),
    path("<str:event_id>/studio/sessions/<int:session_id>/element/"
         "<str:element_kind>/layers/",
         layer_views.event_element_layers, name="event_studio_element_layers"),
    path("<str:event_id>/studio/sessions/<int:session_id>/element/"
         "<str:element_kind>/layers/<int:layer_id>/",
         layer_views.event_element_layer_detail,
         name="event_studio_element_layer_detail"),
    # The run of show. Minute by minute, who owns each cue, and a share
    # address the organiser decides the visibility of. Same routes on a
    # tournament; see vent_tournament/urls.py.
    path("<str:event_id>/run-of-show/", runsheet_views.event_run_sheet,
         name="event_run_sheet"),
    path("<str:event_id>/run-of-show/import/", runsheet_views.event_import,
         name="event_run_sheet_import"),
    path("<str:event_id>/run-of-show/days/", runsheet_views.event_days,
         name="event_run_sheet_days"),
    path("<str:event_id>/run-of-show/days/<int:day_id>/",
         runsheet_views.event_day_detail, name="event_run_sheet_day"),
    path("<str:event_id>/run-of-show/items/", runsheet_views.event_items,
         name="event_run_sheet_items"),
    path("<str:event_id>/run-of-show/items/<int:item_id>/",
         runsheet_views.event_item_detail, name="event_run_sheet_item"),
    path("<str:event_id>/short-links/", views_short_links.short_links,
         name="event_short_links"),
    path("<str:event_id>/short-links/<int:link_id>/",
         views_short_links.delete_short_link, name="delete_short_link"),
    path("<str:event_id>/checkout-fields/", views_guest.checkout_fields, name="checkout_fields"),
    path("<str:event_id>/sponsors/manage/", views_sponsors.event_sponsors,
         name="event_sponsors"),
    path("<str:event_id>/sponsors/<int:sponsor_id>/", views_sponsors.event_sponsor,
         name="event_sponsor"),
    path("<str:event_id>/checkout-fields/manage/", views_tiers.manage_checkout_fields, name="manage_checkout_fields"),
    path("<str:event_id>/guest-buy/", views_guest.guest_buy, name="guest_buy"),
    path("guest-verify/", views_guest.guest_verify, name="guest_verify"),
    path("guest-lookup/", views_guest.guest_lookup, name="guest_lookup"),
    path("<str:event_id>/tiers/<int:tier_id>/", views_tiers.update_tier, name="update_tier"),
    path("<str:event_id>/tiers/<int:tier_id>/delete/", views_tiers.delete_tier, name="delete_tier"),
    path("<str:event_id>/buy-ticket/", buy_ticket, name="buy_ticket"),
    path("<str:event_id>/attendees/", event_attendees, name="event_attendees"),
    # Asking about a ticket WITHOUT admitting anybody. Before these, the only
    # way to put a code to the server was `check-in/`, which admits as a side
    # effect, so Search could not use it and the door filtered a snapshot in
    # the browser instead. See views_door.
    path("<str:event_id>/door-search/", views_door.door_search,
         name="door_search"),
    path("ticket/<str:code>/lookup/", views_door.ticket_lookup,
         name="ticket_lookup"),
    # Taking a check-in back. A steward scans the wrong phone constantly, and
    # without this the number is simply wrong afterwards.
    path("ticket/<str:code>/undo-check-in/", views_door.undo_check_in,
         name="undo_check_in"),
    path("<str:event_id>/door-summary/", views_door.door_summary,
         name="door_summary"),
    path("<str:event_id>/door-lookups/", views_door.door_lookups,
         name="door_lookups"),
    # What the event did: sold, turned up, and what is left.
    path("<str:event_id>/metrics/", views_metrics.event_metrics,
         name="event_metrics"),
    # Public and unauthenticated: the people being counted are the ones who
    # have not signed in, which is the whole point of counting them.
    path("<str:event_id>/track/", views_track.track, name="event_track"),
    # What the event earned, who bears the platform fee, and paying everybody
    # in one pass rather than one at a time.
    path("<str:event_id>/earnings/", views_ledger.earnings,
         name="event_earnings"),
    path("<str:event_id>/fee-bearer/", views_ledger.set_fee_bearer,
         name="event_fee_bearer"),
    path("<str:event_id>/settle/", views_ledger.settle, name="event_settle"),
    # Giving a ticket to somebody else. Addressed by CODE rather than by event,
    # because the person doing it is holding the code and nothing else.
    path("ticket/<str:code>/transfer/", views_transfer.transfer_ticket,
         name="ticket_transfer"),
    path("ticket/<str:code>/transfers/", views_transfer.transfer_history,
         name="ticket_transfer_history"),
    path("<str:event_id>/metrics/export/", views_metrics.export_metrics,
         name="export_event_metrics"),
    # Going together: attendance, the area people leave from, meet-up pings
    # (inbox 305). Rules in together.py.
    # The admin location-history doors (305b, 305c, 596): search, one
    # person's whole history, and who has looked.
    path("admin/location-history/", views_location_history.location_history,
         name="location_history"),
    path("admin/location-history/person/<str:username>/", views_location_history.person_history,
         name="location_history_person"),
    path("admin/location-history/log/", views_location_history.lookup_log,
         name="location_history_log"),
    path("<str:event_id>/together/", views_together.together_state, name="together_state"),
    path("<str:event_id>/together/me/", views_together.together_me, name="together_me"),
    path("<str:event_id>/together/approve/", views_together.together_approve, name="together_approve"),
    path("<str:event_id>/together/ping/", views_together.together_ping, name="together_ping"),
    path("<str:event_id>/together/ping/<int:ping_id>/answer/", views_together.together_ping_answer,
         name="together_ping_answer"),
    # A message from the organiser to everybody holding a ticket.
    path("<str:event_id>/announcements/", views_announce.announcements,
         name="event_announcements"),
    path("<str:event_id>/announcements/audience/",
         views_announce.announcement_audience, name="announcement_audience"),
    # Asking the room. A vote belongs to a ticket, not to an account.
    path("<str:event_id>/polls/", views_polls.polls, name="event_polls"),
    path("<str:event_id>/polls/<int:poll_id>/", views_polls.poll_detail,
         name="event_poll_detail"),
    # Where people are coming from, as cells rather than as people.
    path("<str:event_id>/origins/", views_map.event_origins, name="event_origins"),
    # Tickets an organiser hands out by typing an address.
    path("<str:event_id>/comp-tickets/", views_comp.comp_tickets,
         name="comp_tickets"),
    path("<str:event_id>/polls/<int:poll_id>/vote/", views_polls.vote,
         name="event_poll_vote"),

    # Influencer links, promo codes, and who else may run the event
    # An arrival through an influencer's link. Public and unauthenticated,
    # because somebody arriving through an influencer's link is by definition
    # somebody who has never been here.
    path("referrals/mine/", views_referrals.my_referrals, name="my_referrals"),
    path("<str:event_id>/ref/<str:code>/visit/", views_referrals.referral_visit,
         name="referral_visit"),
    path("<str:event_id>/referrals/", event_referrals, name="event_referrals"),
    path("<str:event_id>/referrals/<int:referral_id>/", event_referral_detail, name="event_referral_detail"),
    path("<str:event_id>/promos/", event_promos, name="event_promos"),
    path("<str:event_id>/promos/<int:promo_id>/", event_promo_detail, name="event_promo_detail"),
    path("<str:event_id>/managers/", event_managers, name="event_managers"),
    # What the viewer may do here (inbox 692): 200 to everybody, flags false
    # for a stranger, so the event page shows a helper their way in.
    path("<str:event_id>/access/", event_access, name="event_access"),
    path("<str:event_id>/managers/<int:manager_id>/", event_manager_detail, name="event_manager_detail"),

    # Who reached the payment page and never paid, and the one reminder
    path("<str:event_id>/abandoned/", views_recovery.abandoned_checkouts,
         name="abandoned_checkouts"),
    path("<str:event_id>/abandoned/remind/", views_recovery.remind_abandoned,
         name="remind_abandoned"),

    # Tournament linking
    path("<str:event_id>/tournaments/", event_tournaments, name="event_tournaments"),
    path("<str:event_id>/linkable-tournaments/", linkable_tournaments, name="linkable_tournaments"),
    path("<str:event_id>/link-tournament/", link_tournament, name="link_tournament"),
    path("<str:event_id>/unlink-tournament/", unlink_tournament, name="unlink_tournament"),
    path("<str:event_id>/tournament/<str:tournament_id>/ticketing/", set_shared_ticketing,
         name="set_shared_ticketing"),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
