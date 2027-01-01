"""The games a show can hold, and what each one's settings may be.

Adding a game is adding an entry to KINDS. `clean` is the only way settings get
in, so a game that is stored can always be played.
"""
MAX_QUESTIONS = 50
MAX_ENTRIES = 500


class CrowdError(Exception):
    """A refusal carrying the code the screen translates."""

    def __init__(self, message, code, status=400, **params):
        super().__init__(message)
        self.code, self.status, self.params = code, status, params


def _text(value, limit, what):
    text = ' '.join(str(value if value is not None else '').split())
    if not text:
        raise CrowdError('%s is missing.' % what, 'CROWD_TEXT_MISSING', what=what)
    if len(text) > limit:
        raise CrowdError('%s is too long. The most is %d characters.' % (what, limit),
                         'CROWD_TEXT_TOO_LONG', what=what, limit=limit)
    return text


def _whole(value, low, high, default, what):
    if value in (None, ''):
        return default
    if isinstance(value, bool) or not str(value).strip().lstrip('-').isdigit():
        raise CrowdError('%s must be a whole number.' % what, 'CROWD_NUMBER', what=what)
    number = int(value)
    if not low <= number <= high:
        raise CrowdError('%s must be from %d to %d.' % (what, low, high),
                         'CROWD_NUMBER_RANGE', what=what, low=low, high=high)
    return number


def _question(raw, number):
    if not isinstance(raw, dict):
        raise CrowdError('Question %d cannot be read.' % number, 'CROWD_QUESTION', number=number)
    options = raw.get('options')
    if not isinstance(options, list) or not 2 <= len(options) <= 6:
        raise CrowdError('Question %d needs 2 to 6 answers.' % number,
                         'CROWD_QUESTION_OPTIONS', number=number)
    options = [_text(o, 80, 'An answer') for o in options]
    if len({o.casefold() for o in options}) != len(options):
        raise CrowdError('Question %d has the same answer twice.' % number,
                         'CROWD_QUESTION_REPEAT', number=number)
    answer = raw.get('answer')
    if isinstance(answer, bool) or not isinstance(answer, int) or not 0 <= answer < len(options):
        raise CrowdError('Question %d has no right answer marked.' % number,
                         'CROWD_QUESTION_ANSWER', number=number)
    return {'text': _text(raw.get('text'), 200, 'The question'),
            'options': options, 'answer': answer}


def _questions(config):
    rows = config.get('questions')
    if not isinstance(rows, list) or not rows:
        raise CrowdError('Add at least one question.', 'CROWD_NO_QUESTIONS')
    if len(rows) > MAX_QUESTIONS:
        raise CrowdError('The most is %d questions.' % MAX_QUESTIONS,
                         'CROWD_TOO_MANY_QUESTIONS', limit=MAX_QUESTIONS)
    return {'questions': [_question(q, i) for i, q in enumerate(rows, 1)],
            'seconds': _whole(config.get('seconds'), 5, 120, 15, 'Seconds to answer')}


def _tug(config):
    return {'seconds': _whole(config.get('seconds'), 10, 120, 30, 'Seconds to pull')}


def _penalty(config):
    kicks = _whole(config.get('kicks'), 2, 20, 6, 'Kicks')
    if kicks % 2:
        raise CrowdError('Both sides need the same number of kicks.', 'CROWD_KICKS_EVEN')
    return {'kicks': kicks, 'seconds': _whole(config.get('seconds'), 5, 60, 8, 'Seconds to choose')}


def _higher_lower(config):
    return {'cards': _whole(config.get('cards'), 1, 20, 6, 'Cards to call'),
            'seconds': _whole(config.get('seconds'), 5, 60, 8, 'Seconds to choose')}


def _sprint(config):
    return {'goal': _whole(config.get('goal'), 50, 1000, 150, 'Steps to the line'),
            'seconds': _whole(config.get('seconds'), 10, 120, 30, 'Seconds to run')}


def _wheel(config):
    source = config.get('source') or 'list'
    if source not in ('list', 'players', 'teams'):
        raise CrowdError('Choose what the wheel picks from.', 'CROWD_WHEEL_SOURCE')
    clean = {'source': source, 'picks': _whole(config.get('picks'), 1, 20, 1, 'How many to pick')}
    if source == 'list':
        rows = config.get('entries')
        if not isinstance(rows, list) or not 2 <= len(rows) <= MAX_ENTRIES:
            raise CrowdError('The wheel needs 2 to %d names.' % MAX_ENTRIES,
                             'CROWD_WHEEL_ENTRIES', limit=MAX_ENTRIES)
        clean['entries'] = [_text(e, 60, 'A name') for e in rows]
    return clean


#: `asks` kinds run round by round, everybody choosing one answer a round. `taps`
#: kinds count taps against the clock. `teams` kinds need two sides. `chance` is what the prize rules read.
KINDS = {
    'trivia': {'name': 'Live trivia', 'clean': _questions, 'asks': True, 'chance': False},
    'last_standing': {'name': 'Last one standing', 'clean': _questions, 'asks': True,
                      'chance': False},
    'tug_of_war': {'name': 'Tug of war', 'clean': _tug, 'asks': False, 'chance': False,
                   'teams': True, 'taps': True},
    'sprint': {'name': 'Sprint', 'clean': _sprint, 'asks': False, 'chance': False, 'taps': True},
    'penalty': {'name': 'Penalty shoot-out', 'clean': _penalty, 'asks': True, 'chance': False,
                'teams': True},
    'higher_lower': {'name': 'Higher or lower', 'clean': _higher_lower, 'asks': True,
                     'chance': True},
    'wheel': {'name': 'Picker wheel', 'clean': _wheel, 'asks': False, 'chance': True},
}


def get(kind):
    if kind not in KINDS:
        raise CrowdError('V-ENT does not have that game.', 'CROWD_KIND')
    return KINDS[kind]


def clean(kind, config):
    return get(kind)['clean'](config if isinstance(config, dict) else {})
