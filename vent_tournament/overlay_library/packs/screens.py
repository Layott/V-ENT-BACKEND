"""Holding screens (F1): big condensed capitals and one flat disc, which does a
different job on each screen (rising, pausing, setting, a moon, a dial)."""
from ..catalogue import row

_OFL = 'Anton and Montserrat, SIL OFL 1.1'


def _screen(key, name, says, moments, needs=('tournament',), rows=None):
    return row(key, name, says, moments, needs=needs, rows=rows, full_screen=True,
               font_licence=_OFL)


FORMATS = [
    _screen('hold_starting', 'Starting soon, rising disc',
            'The holding screen before the show, with the start date, time and venue.',
            ['before'], rows=[0, 6]),
    _screen('hold_countdown', 'Countdown dial',
            'The clock you run from the studio, counting down to the next match.',
            ['before', 'between'], needs=['clock'], rows=[0, 6]),
    _screen('hold_brb', 'Be right back, pause disc',
            'For a technical break, with the match that is coming back.',
            ['between'], rows=[0, 6]),
    _screen('hold_break_video', 'Short break with video window',
            'A see through window for an ad or a clip, beside the matches playing, next and just played.',
            ['between', 'sponsors'], needs=['tournament', 'live'], rows=[0, 4]),
    _screen('hold_ending', 'Ending soon, setting disc',
            'The last minutes of the broadcast, naming the round on screen.',
            ['finish'], rows=[0, 6]),
    _screen('hold_next_day', 'Back tomorrow',
            'The close of one day of a tournament that runs over several.',
            ['between', 'finish'], rows=[0, 6]),
    _screen('hold_thanks', 'Thanks for watching, full disc',
            'The closing card, with the tournament, the venue and the sponsors.',
            ['finish', 'sponsors'], rows=[0, 6]),
    _screen('hold_background', 'Background loop',
            'Slow moving discs with no words, to sit behind cameras or talk.',
            ['extras'], needs=[]),
    _screen('hold_thumbnail', 'Video thumbnail',
            'A cover for the video: the name, the date and your banner picture.',
            ['extras'], rows=[0, 3]),
    _screen('hold_banner', 'Event banner',
            'For a venue screen or a page header: the date, the name, the game and the sponsors.',
            ['before', 'extras', 'sponsors'], rows=[0, 6]),
]
