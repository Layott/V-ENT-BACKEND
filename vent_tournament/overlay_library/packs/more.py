"""The rest of the structure list (F6). Three families: field (pennant ended
blocks, coral on petrol), record (paper cards, marigold on navy) and show
(arched windows and a book serif, jade on green black).

Map names, rules, award names and rewards are the organiser's own words: the
feed has no data for them."""
from ..catalogue import row

_FIELD = 'Unbounded and Noto Sans, SIL OFL 1.1'
_RECORD = 'Fira Sans, SIL OFL 1.1'
_SHOW = 'Gentium Book Plus and Noto Sans, SIL OFL 1.1'
_SHOOTING = ('battle_royale', 'shooter')


def _more(key, name, says, moments, licence, games=('any',), needs=('tournament',), rows=None,
          full_screen=True):
    return row(key, name, says, moments, games=games, needs=needs, rows=rows,
               full_screen=full_screen, font_licence=licence)


FORMATS = [
    _more('match_bug', 'Match bug',
          'The match number where there is one, else the maps played or the stage, with your map name and the squads.',
          ['match'], _FIELD, games=_SHOOTING, full_screen=False),
    _more('results_rail', 'Game frame with results rail',
          'A see through game window with the stage above and the next matches and results below, or the top four of a battle royale.',
          ['match'], _FIELD, games=['any', 'battle_royale', 'shooter'], rows=[0, 4],
          full_screen=False),
    _more('map_draw', 'Live map draw',
          'A reel of your map names that stops on the one you picked, up to six maps.',
          ['between'], _FIELD, games=_SHOOTING, rows=[0, 6]),
    _more('map_gameplay', 'Map and gameplay frame',
          'Two see through windows, one for the map and one for the game, under the tournament name.',
          ['between', 'match'], _FIELD, games=['battle_royale']),
    _more('drop_spots', 'Drop spots key',
          'A see through window for your drop map beside the squads, twelve at a time.',
          ['before'], _FIELD, games=['battle_royale'], needs=['teams'], rows=[0, 100]),
    _more('target_card', 'Target card',
          'One player in a ring with a reward in your own words. The link says which squad with ?t=TAG.',
          ['players'], _FIELD, games=['battle_royale', 'score_attack'], needs=['player']),
    _more('roster_strap', 'Team strap with roster',
          'A team name and its players along the bottom left. The link says which team with ?t=TAG.',
          ['players'], _RECORD, games=['battle_royale', 'shooter', 'football'], needs=['team'],
          rows=[0, 20], full_screen=False),
    _more('rule_card', 'Rule card',
          'One rule in your own words, large, with two sentences and your picture.',
          ['between', 'extras'], _RECORD),
    _more('every_winner', 'Winners of every match',
          'A tile for each match with its winner, the newest 64, eight at a time.',
          ['between', 'finish'], _RECORD, games=['any', 'football', 'fighting', 'one_v_one'],
          needs=['knockout'], rows=[0, 64]),
    _more('category_leaders', 'One leader per category',
          'Who has the most in each figure: wins, points scored and matches played, or kills, wins, placement and points.',
          ['tables', 'finish'], _RECORD, needs=['teams'], rows=[0, 4]),
    _more('road_to_final', 'Road to the final',
          'Every knockout match one side has played. The link says which side with ?t=TAG.',
          ['players'], _RECORD, games=['any', 'football', 'fighting', 'one_v_one'],
          needs=['knockout'], rows=[0, 20]),
    _more('season_numbers', 'The tournament in numbers',
          'Entries, matches and points (or kills and match wins), and the prize pool when there is one, in large figures.',
          ['between', 'finish'], _RECORD, needs=['teams'], rows=[0, 4]),
    _more('now_watching', 'Now watching banner',
          'Who is on screen now, next or just finished, in a short banner at the top.',
          ['match'], _SHOW, needs=['match'], full_screen=False),
    _more('show_frame', 'Show frame corners',
          'The tournament, the game and the round in three corners, the rest see through.',
          ['extras'], _SHOW, games=['any'], full_screen=False),
    _more('split_screen', 'Split screen',
          'Two see through windows with both names under them.',
          ['between', 'extras'], _SHOW, games=['any']),
    _more('award_category', 'Award category card',
          'The award, what it is for and a trophy, in your own words.',
          ['finish'], _SHOW, games=['any']),
    _more('award_nominee', 'Award nominee card',
          'One nominee with your picture, their name and the award, in your own words.',
          ['finish'], _SHOW, games=['any']),
    _more('award_winner', 'Award winner card',
          'Your award, its winner and why, in your own words with your picture.',
          ['finish', 'players'], _SHOW),
]
