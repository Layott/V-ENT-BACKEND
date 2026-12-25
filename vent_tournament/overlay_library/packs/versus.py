"""Football and one against one.

One family: two mirrored sides, plates as wide as their words with a round
outer end and a tight inner end, Fira Sans, and a score that pulses once when
it changes.
"""
from ..catalogue import row

_LICENCE = 'Fira Sans, SIL OFL 1.1'
_GAMES = ('football', 'one_v_one')


def _row(key, name, says, moments, needs, games=_GAMES, rows=None, full_screen=False):
    return row(key, name, says, moments, games=games, needs=needs, rows=rows,
               full_screen=full_screen, font_licence=_LICENCE)


FORMATS = [
    _row('versus', 'Versus card',
         'Both sides face to face before a match, with the round and the station.',
         ['before', 'match'], ['match', 'tournament'], full_screen=True),
    _row('head_to_head', 'Head to head',
         'The two sides and their group stage numbers, the better one filled in.',
         ['before', 'match'], ['match'], rows=[0, 8], full_screen=True),
    _row('score_top', 'Score bug, top centre',
         'Names and score along the top, with the round, match number and clock.',
         ['match'], ['match'], games=('football', 'one_v_one', 'fighting')),
    _row('score_corner', 'Score bug, top left',
         'A two line score in the corner, for play that needs the top centre clear.',
         ['match'], ['match'], games=('football', 'one_v_one', 'fighting')),
    _row('score_bottom', 'Score bug, bottom',
         'Names and score along the foot, with the round and clock between them.',
         ['match'], ['match'], games=('football', 'one_v_one', 'fighting')),
    _row('player_cams', 'Player cameras with names',
         'Two camera windows in the bottom corners, each with its name and score.',
         ['match', 'players'], ['match'], games=('one_v_one', 'fighting', 'football')),
    _row('l_shape', 'L shape around the game',
         'The game in a large window, with the score under it, what is next and the other matches.',
         ['match', 'between'], ['match', 'next', 'live'], rows=[0, 8]),
    _row('now_next_bar', 'Now and next bar',
         'Who is playing now and who is next, along the foot.',
         ['between', 'match'], ['match', 'next']),
    _row('up_next', 'Up next board',
         'The next pairing large, with the other matches under it.',
         ['between'], ['next', 'live'], rows=[0, 8], full_screen=True),
    _row('formation', 'Formation and line up',
         'A picked squad on the pitch. Add ?player=username to the link to choose whose.',
         ['players'], ['lineups'], games=('football',), rows=[0, 23], full_screen=True),
    _row('result_card', 'Result card',
         'The last match finished, with penalties and the next match. With none finished it shows nothing.',
         ['finish', 'between'], ['last', 'next'], full_screen=True),
    _row('goal_title', 'Goal title',
         'A goal call before the clip. ?t=TAG names the side that scored, when it is one of the two playing.',
         ['match', 'extras'], ['team', 'match'], games=('football',)),
]
