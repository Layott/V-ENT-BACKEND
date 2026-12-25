"""Every overlay type found in the kits, and the default that answers it.

CEO, 24 December 2026 (inbox 725): every overlay type we ever made should be a
ready default. Three lists were read: the video kits (71 types), the other
shows (70) and a register of 64. Each number here names the defaults that
serve it, or says in words why there is none. `tests_overlay_library` fails on
a number left out and on a key that does not exist, so the answer to "did we
cover that one" is read rather than remembered.

A key is a catalogue row's, or one of V-ENT's own graphics
(`BroadcastElement.DESIGNED_KINDS`).
"""

HOLD = ('On hold for the CEO: needs live game data V-ENT does not receive (who is alive, who shot whom, '
        'where the camera is).')
VOTES = 'No votes on V-ENT for a broadcast question, so there is no number to show.'
STATS = 'Needs a figure the feed does not hold: '

VIDEO_KITS = {
    1: 'hold_starting starting_soon', 2: 'hold_brb brb', 3: 'hold_break_video', 4: 'hold_ending', 5: 'hold_thanks stream_ended',
    6: 'hold_next_day', 7: 'hold_countdown', 8: 'hold_countdown score_top', 9: 'hold_banner intro', 10: 'hold_background',
    11: 'hold_thumbnail', 12: 'hold_banner', 13: 'versus versus_card', 14: 'head_to_head', 15: 'score_top score_corner score_bottom',
    16: 'result_card shooter_map_score', 17: 'match_bug', 18: 'player_cams', 19: 'streamer_gameplay', 20: 'l_shape',
    21: 'camera_frame event_camera_frame', 22: 'name_strap name_tag', 23: 'casters_pair', 24: 'info_strap match_lower_third',
    25: 'roster_strap', 26: 'arrival event_arrival', 27: 'now_next_bar', 28: 'up_next', 29: 'event_day_programme programme',
    30: 'group_table', 31: 'all_groups', 32: 'group_fixtures', 33: 'stage_scores', 34: 'bracket_8 bracket_16 bracket_32 bracket_lower',
    35: 'br_standings_12 br_standings_16 br_standings_20', 36: 'ranking_table', 37: 'br_lobbies', 38: 'br_lineup roster_strap',
    39: 'formation', 40: 'player_spotlight player_card', 41: 'result_card', 42: 'match_winner', 43: 'every_winner',
    44: 'player_of_the_day', 45: 'category_leaders', 46: 'goal_title goal_of_the_day', 47: 'champion champions', 48: 'placement',
    49: 'qualifiers', 50: 'format_explainer',
    51: ('A typed table of points beside the scoring V-ENT already holds could disagree with it on air. '
         'It waits for the scoring rules to be in the feed.'),
    52: 'prize_pool', 53: 'br_next_map', 54: 'map_draw', 55: 'info_strap', 56: VOTES,
    57: 'Odds need a legal check first.', 58: 'show_match', 59: 'segment_bumper', 60: 'area_card event_area_card', 61: 'end_credits',
    62: 'stinger transition', 63: 'sponsor_strip', 64: 'sponsors sponsor_strip', 65: 'corner_bug hold_background', 66: 'news_ticker ticker',
    67: "A game's own art, which is not ours to hand out.", 68: 'station_board', 69: "One venue's own prices, not a tournament's.",
    70: 'event_door_count', 71: 'Needs a feed of uploaded pictures, which V-ENT does not send to an overlay.',
}

OTHER_SHOWS = {
    1: 'hold_starting starting_soon', 2: 'hold_brb brb', 3: 'hold_break_video', 4: 'l_shape', 5: 'hold_thanks stream_ended', 6: 'hold_ending',
    7: 'hold_countdown', 8: 'hold_background', 9: 'stinger transition', 10: 'score_top score_corner score_bottom', 11: 'fight_bug',
    12: 'goal_title info_strap', 13: 'show_frame split_screen', 14: 'player_cams', 15: 'casters_desk', 16: 'split_screen',
    17: 'shooter_map_score result_card', 18: 'group_table', 19: 'now_next_bar', 20: 'name_strap', 21: 'casters_pair name_tag lower_third',
    22: 'info_strap', 23: 'fight_tape', 24: 'info_strap player_spotlight', 25: 'sponsor_strip', 26: 'corner_bug', 27: 'corner_bug social_post',
    28: 'info_strap corner_bug', 29: 'versus versus_card', 30: 'match_lower_third score_bottom', 31: 'head_to_head fight_tape',
    32: 'score_high category_leaders', 33: 'end_credits br_lobbies', 34: 'formation', 35: 'all_groups', 36: 'group_table', 37: 'all_groups',
    38: 'ranking_table', 39: 'ranking_table', 40: 'group_fixtures', 41: 'stage_scores', 42: 'bracket_8 bracket_16 bracket_32',
    43: 'road_to_final', 44: 'format_explainer', 45: 'result_card', 46: 'match_winner', 47: 'stage_scores', 48: 'group_fixtures',
    49: 'group_fixtures', 50: 'every_winner', 51: 'prize_pool', 52: 'champion champions', 53: 'qualifiers', 54: 'category_leaders',
    55: STATS + 'how many matches in a row a player has won.', 56: 'An opinion about each player, not a result. No screen to type it in yet.',
    57: STATS + 'the widest score of the tournament.', 58: STATS + 'the match with the most scored.', 59: 'season_numbers',
    60: 'rule_card stat_counter', 61: 'rule_card', 62: STATS + 'which cards or characters are picked.', 63: 'rule_card',
    64: 'br_lobbies end_credits', 65: 'arrival name_strap', 66: 'category_leaders', 67: 'player_of_the_day award_card',
    68: 'casters_pair roster_strap champion', 69: 'social_post hold_banner hold_thumbnail',
    70: 'event_on_now event_day_programme event_timed_crawl intro',
}

REGISTER = {
    1: 'hold_starting', 2: 'hold_brb', 3: 'hold_thanks', 4: 'hold_countdown', 5: 'hold_background', 6: 'area_card', 7: 'segment_bumper',
    8: 'stinger transition', 9: 'corner_bug', 10: 'results_rail', 11: 'camera_frame streamer_single', 12: HOLD, 13: HOLD, 14: HOLD, 15: HOLD,
    16: HOLD, 17: HOLD, 18: HOLD, 19: HOLD, 20: 'category_leaders', 21: STATS + 'how many players come from each country.', 22: HOLD,
    23: 'score_top', 24: 'Files a game loads into itself, not something drawn over the picture.', 25: 'name_strap', 26: 'casters_pair',
    27: 'info_strap', 28: 'now_next_bar', 29: 'info_strap goal_title', 30: 'player_spotlight', 31: 'br_lobbies', 32: 'br_lineup',
    33: 'roster_strap shooter_lineups', 34: 'br_next_map', 35: 'map_draw shooter_map_list', 36: 'drop_spots', 37: VIDEO_KITS[51],
    38: 'prize_pool', 39: 'casters_desk', 40: 'every_winner', 41: 'br_standings_12 br_standings_16 br_standings_20',
    42: 'final_standings', 43: 'player_of_the_day', 44: 'category_leaders', 45: 'champion', 46: 'head_to_head', 47: 'head_to_head',
    48: 'category_leaders', 49: 'every_winner', 50: 'target_card', 51: 'target_card', 52: 'season_numbers', 53: 'event_day_programme group_fixtures',
    54: 'format_explainer', 55: 'title_card hold_thumbnail', 56: 'all_groups', 57: 'bracket_8 bracket_16 bracket_32', 58: 'group_fixtures group_table',
    59: 'stage_scores', 60: 'score_top score_corner score_bottom', 61: 'player_cams', 62: 'versus', 63: 'sponsor_strip news_ticker',
    64: 'corner_bug hold_banner hold_ending',
}

LISTS = {'video kits': (VIDEO_KITS, 71), 'other shows': (OTHER_SHOWS, 70), 'register': (REGISTER, 64)}


def keys_of(answer):
    """The defaults an answer names, or [] when it is a reason in words."""
    words = answer.split()
    return words if all(w == w.lower() and w.replace('_', '').isalnum() for w in words) else []
