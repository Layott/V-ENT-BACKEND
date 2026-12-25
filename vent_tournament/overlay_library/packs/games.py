"""Fighting games, battle royale, shooters and score attack (F5). Each family has
a look of its own: slanted strips (fighting), cut corner field plates (battle
royale), square slate blocks (shooters), arcade cabinet blocks (score attack).

Battle royale rows are read from the feed's `battle_royale` block. Map names are
the organiser's own words: the feed has no map data."""
from ..catalogue import row

_FIGHT = 'Big Shoulders Display and Noto Sans, SIL OFL 1.1'
_ROYALE = 'Chakra Petch and Noto Sans, SIL OFL 1.1'
_SHOOT = 'Saira Condensed and Noto Sans, SIL OFL 1.1'
_SCORE = 'Bungee and Noto Sans, SIL OFL 1.1'


def _game(key, name, says, moments, games, licence, needs, rows=None, full_screen=True):
    return row(key, name, says, moments, games=games, needs=needs, rows=rows,
               full_screen=full_screen, font_licence=licence)


def _fight(key, name, says, moments, **kw):
    return _game(key, name, says, moments, ['fighting', 'one_v_one'], _FIGHT, ['tournament'], **kw)


def _royale(key, name, says, moments, needs=('battle_royale',), rows=None):
    return _game(key, name, says, moments, ['battle_royale'], _ROYALE, list(needs), rows=rows)


def _shooter(key, name, says, moments, needs=('tournament',), **kw):
    return _game(key, name, says, moments, ['shooter'], _SHOOT, list(needs), **kw)


def _score(key, name, says, moments, rows):
    return _game(key, name, says, moments, ['score_attack'], _SCORE, ['teams'], rows=rows)


FORMATS = [
    _fight('fight_tape', 'Tale of the tape',
           'Both fighters with their record in this tournament side by side.', ['match', 'players'],
           rows=[0, 5]),
    _fight('fight_bug', 'Fight score bar',
           'Names, the score and the round along the top, with a mark for every game taken.',
           ['match'], full_screen=False),
    _fight('fight_round', 'Round score',
           'The score, big, for the break between rounds.', ['match', 'between'],
           full_screen=False),
    _royale('br_standings_12', 'Battle royale standings, 12 squads',
            'One column with maps, wins, placement points, kills and total. Longer tables take turns.',
            ['tables', 'between'], rows=[0, 100]),
    _royale('br_standings_16', 'Battle royale standings, 16 squads',
            'Two columns of eight with placing points, kills and total. Longer tables take turns.',
            ['tables', 'between'], rows=[0, 100]),
    _royale('br_standings_20', 'Battle royale standings, 20 squads',
            'Two columns of ten with placing points, kills and total. Longer tables take turns.',
            ['tables', 'between'], rows=[0, 100]),
    _royale('br_next_map', 'Battle royale next map',
            'The map coming up, in your own words, with your picture of it and the three leading squads.',
            ['between'], needs=['tournament'], rows=[0, 3]),
    _royale('br_lobbies', 'Battle royale lobby list',
            'Every lobby and the squads in it, three at a time.', ['before', 'players'], rows=[0, 100]),
    _royale('br_lineup', 'Battle royale squad line up',
            'One squad, its players and where it stands. The link says which squad with ?t=TAG.',
            ['players'], needs=['team'], rows=[0, 20]),
    _shooter('shooter_map_score', 'Shooter map score',
             'The score of the match along the bottom, with the name of the map being played.',
             ['match'], full_screen=False),
    _shooter('shooter_map_list', 'Shooter map list',
             'Five maps of the series in your own words, with a picture for each.', ['before', 'between']),
    _shooter('shooter_lineups', 'Shooter line ups',
             'Both sides of the match with their players.', ['before', 'players'], needs=['team'],
             rows=[0, 24]),
    _score('score_high', 'High score', 'The leading score, very large, with second and third under it.',
           ['tables', 'finish'], rows=[0, 3]),
    _score('score_leaderboard', 'Score attack leaderboard',
           'Every score in order with a bar against the leader, ten at a time.', ['tables', 'between'],
           rows=[0, 100]),
]
