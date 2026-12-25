"""Tables and brackets (F3): rows of separate plates on a paper ground, left
aligned, the deciding number largest; the row that goes through is told by its
plate and by a word or its place."""
from ..catalogue import row

_OFL = 'Noto Sans Condensed, SIL OFL 1.1'


def _row(key, name, says, moments, needs, rows=None, games=('any',)):
    return row(key, name, says, moments, games=games, needs=needs, rows=rows,
               full_screen=True, font_licence=_OFL)


FORMATS = [
    _row('group_table', 'Group table',
         'One group with every number, the qualifying places marked. Add ?g=B to the link for another group.',
         ['tables', 'between'], ['groups'], rows=[0, 16]),
    _row('all_groups', 'All groups',
         'Every group side by side with matches played, goal difference and points.',
         ['tables', 'between'], ['groups'], rows=[0, 16]),
    _row('group_fixtures', 'Fixtures and results board',
         'The matches playing now, the ones next and the ones just finished.',
         ['tables', 'between'], ['live'], rows=[0, 8]),
    _row('stage_scores', "Today's results",
         'Every match that ended today with penalties, and the champion once there is one.',
         ['between', 'finish'], ['knockout'], rows=[0, 16]),
    _row('bracket_8', 'Bracket of 8',
         'Quarter-finals to the final with the third place match and connecting lines.',
         ['tables'], ['knockout'], rows=[0, 4]),
    _row('bracket_16', 'Bracket of 16',
         'The last sixteen to the final, left to right.',
         ['tables'], ['knockout'], rows=[0, 8]),
    _row('bracket_32', 'Bracket of 32',
         'The last thirty two, closing in from both sides on the final.',
         ['tables'], ['knockout'], rows=[0, 16]),
    _row('bracket_lower', 'Losers bracket',
         'The losers side of a double elimination with the grand final at the end.',
         ['tables'], ['knockout'], rows=[0, 16]),
    _row('ranking_table', 'Ranking table',
         'Everybody entered, most wins first; with one group or a league, its own table.',
         ['tables'], ['standings'], rows=[0, 20]),
    _row('qualifiers', 'Qualifying places',
         'Who holds a place in the next stage, group by group.',
         ['tables', 'finish'], ['groups'], rows=[0, 32]),
    _row('format_explainer', 'How it works',
         'Three steps in your own words, beside your groups, rounds and prize pool.',
         ['before', 'extras'], [], rows=[0, 16]),
    _row('prize_pool', 'Prize pool',
         'The whole pool and what each place pays, with names once the places are decided.',
         ['before', 'finish'], ['tournament'], rows=[0, 16]),
    _row('champion', 'Champion',
         'The winner, the prize, the runner up and the most valuable player.',
         ['finish'], ['knockout']),
    _row('placement', 'Prize giving, one place',
         'One finishing place and everybody on it. Second by default; add ?p=3 to the link for third.',
         ['finish'], ['knockout'], rows=[0, 6]),
    _row('final_standings', 'Final standings',
         'The top three large and the rest under them, with prizes.',
         ['finish', 'tables'], ['knockout'], rows=[0, 16]),
    _row('match_winner', 'Match winner',
         'Who won the match on this link, against whom and by what score.',
         ['finish', 'between'], ['match']),
]
