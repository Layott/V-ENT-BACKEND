"""What a tournament is set up with, read one way (inbox 720, package B2).

Create and Edit both come through here, so a word, a place count or a linked
event cannot mean one thing at one door and another at the other:

- the model's choices are the only spellings stored;
- "Total places", "Most" and `player_size` are one capacity with one setter;
- the fewest is the organiser's, or the least the format needs;
- what the create wizard asked that has no column of its own is kept in
  `wizard_answers`, and the linked event among them is made on publish.
"""
import json
from decimal import Decimal

from rest_framework import status
from rest_framework.response import Response

from vent_auth import inputs

from . import formats
from .bracket_edit import FINISHED

#: Words clients have sent, mapped to the model's own.
SPELLINGS = {
    'tournament_access': {'teams': 'team', 'individuals': 'individual',
                          'both': 'team_and_individual'},
    'tournament_type': {'virtual': 'online'},
}

_UNKNOWN = {
    'tournament_access': ('INVALID_ENTRY_KIND',
                          'Choose who can enter: teams, players or both.'),
    'tournament_type': ('INVALID_PLAY_TYPE',
                        'Choose where it is played: online, physical or hybrid.'),
}

#: The wizard's answers that have no column, and the longest each may be.
ANSWER_TEXT = {'scheduleType': 20, 'recurrenceFrequency': 20, 'endCriteria': 20,
               'number_cycle': 6, 'linked_event': 200}


class Refused(Exception):
    """A coded refusal. Raised inside the save so the whole request rolls back."""

    def __init__(self, code, message, field=None, data=None, http=status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.code, self.message, self.field = code, message, field
        self.data, self.http = data or {}, http

    def response(self):
        body = {'status': 'error', 'code': self.code, 'message': self.message,
                'data': dict(self.data)}
        if self.field:
            # Named in `data` too, which is what the screen's error carries.
            body['field'] = body['data']['field'] = self.field
        return Response(body, status=self.http)


def spelled(field, value):
    """`value` in the model's spelling; unknown words come back unchanged."""
    word = str(value or '').strip().lower()
    return SPELLINGS[field].get(word, word)


def read_choice(data, field):
    """The model's value for what was sent, '' when nothing was."""
    value = spelled(field, inputs.read_text(data, field, max_length=40))
    if not value:
        return ''
    from .models import Tournament

    if value not in [c[0] for c in Tournament._meta.get_field(field).choices]:
        code, message = _UNKNOWN[field]
        raise Refused(code, message, field=field)
    return value


def takes_teams(access):
    return (access or '') in ('team', 'team_and_individual')


# What a draft must have before it is public, in the order a person is told:
# (name on the drafts pages, code, sentence, field, is it there).
_TO_PUBLISH = (
    ('tournament_title', 'TITLE_REQUIRED', 'Give the tournament a name.', 'tournament_title',
     lambda t: t.tournament_title),
    ('dates', 'DATES_REQUIRED', 'Set when the tournament starts and ends before publishing.',
     'start_date_and_time', lambda t: t.start_date_and_time and t.end_date_and_time),
    ('game', 'GAME_REQUIRED', 'Choose the game this tournament is played on.', 'game',
     lambda t: t.tournament_game_id is not None),
    ('tournament_type', 'PLAY_TYPE_REQUIRED', 'Choose where it is played before publishing.',
     'tournament_type', lambda t: t.tournament_type),
    ('tournament_access', 'ENTRY_TYPE_REQUIRED', 'Choose who can enter before publishing.',
     'tournament_access', lambda t: t.tournament_access),
    ('entry_fee', 'ENTRY_FEE_CHOICE_REQUIRED', 'Choose whether entry is free or paid.',
     'entry_type', lambda t: t.entry_fee),
    ('team_size', 'TEAM_SIZE_REQUIRED', 'Choose how many players are on a team.', 'team_size',
     lambda t: t.team_size or not takes_teams(t.tournament_access)),
)


def missing_to_publish(tournament):
    """The names of what a draft still needs. The drafts pages show these and
    publishing refuses on them, so a page cannot offer what is then refused."""
    return [name for name, _c, _m, _f, there in _TO_PUBLISH if not there(tournament)]


def check_can_publish(tournament):
    for _name, code, message, field, there in _TO_PUBLISH:
        if not there(tournament):
            raise Refused(code, message, field=field)


def read_places(data, name):
    """A count of places or entrants: a whole number, or None when blank or 0."""
    try:
        return inputs.read_int(data, name, minimum=0, maximum=2_000_000_000,
                               default=None) or None
    except (TypeError, ValueError):
        raise Refused('INVALID_NUMBER', '%s has to be a whole number.' % name, field=name)


def read_team_size(data, *, publishing):
    """Players on one side. A word is an error on the field, never a 1.

    Absent gives 1. Sent blank is refused at publish when teams enter, and kept
    as 0 (not chosen yet) on a draft.
    """
    if 'team_size' not in data:
        return 1
    if str(data.get('team_size') or '').strip() == '':
        if publishing:
            raise Refused('TEAM_SIZE_REQUIRED',
                          'Choose how many players are on a team.', field='team_size')
        return 0
    return read_places(data, 'team_size') or 0


def set_capacity(tournament, places):
    """One capacity, held in both columns. Returns the columns written."""
    tournament.max_number_of_teams = places
    tournament.player_size = places
    return ['max_number_of_teams', 'player_size']


def capacity_sent(data, tournament):
    """(was one sent, the places). The screen may send the same number under
    three names; the one that differs from what is stored is the change. Sent
    blank and nothing else, the places are cleared: no limit."""
    stored = tournament.max_number_of_teams or tournament.player_size
    named = [name for name in ('max_number_of_participants', 'max_number_of_teams', 'player_size')
             if data.get(name) is not None]
    if not named:
        return False, stored
    sent = [read_places(data, name) for name in named if str(data.get(name)).strip() != '']
    if not sent:
        return True, None
    changed = [value for value in sent if value != stored]
    return True, (changed[0] if changed else stored)


def format_minimum(bracket_type):
    """(fewest entrants the format can be drawn with, its name)."""
    fmt = formats.get(bracket_type) if bracket_type else None
    if fmt is None:
        return 2, ''
    return fmt.min_participants, fmt.label


def check_capacity(tournament):
    """Refusals for a tournament that could never be drawn."""
    places = tournament.max_number_of_teams
    needed, label = format_minimum(tournament.bracket_type)
    if places and places < needed:
        raise Refused('PLACES_TOO_FEW',
                      '%s needs at least %d places. Add places or choose another format.'
                      % (label or 'This format', needed),
                      field='max_number_of_participants',
                      data={'needed': needed, 'format': label})
    if places and tournament.min_number_of_teams and tournament.min_number_of_teams > places:
        raise Refused('MIN_ABOVE_MAX', 'The fewest entrants cannot be more than the most.',
                      field='min_number_of_participants')


def entry_terms(tournament):
    """The format, who enters, how many and what it costs: what a finished one keeps."""
    return (tournament.bracket_type or '',
            tournament.tournament_access or '',
            tournament.team_size or 0,
            tournament.entry_fee or '',
            Decimal(str(tournament.entry_fee_price or 0)),
            tournament.max_number_of_teams or tournament.player_size or 0,
            tournament.min_number_of_teams or 0)


def check_still_open(tournament, before):
    """Refuse a change to `entry_terms` once the tournament is over."""
    if tournament.status in FINISHED and entry_terms(tournament) != before:
        raise Refused('TOURNAMENT_FINISHED',
                      'This tournament is over, so its format, who enters, team size, entry '
                      'fee and places can no longer change.',
                      http=status.HTTP_409_CONFLICT)


def sent_answers(data):
    """The wizard answers as sent, keys and all, after `read_answers` has
    accepted them."""
    raw = data.get('wizard_answers')
    if isinstance(raw, str):
        raw = json.loads(raw) if raw.strip() else {}
    return raw if isinstance(raw, dict) else {}


def read_answers(data):
    """The wizard's own answers, or None when none were sent."""
    raw = data.get('wizard_answers')
    if raw is None:
        return None
    if isinstance(raw, str):
        inputs.read_text(data, 'wizard_answers', max_length=inputs.LONGEST_TEXT)
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            raise Refused('INVALID_INPUT', 'Some of the details could not be read.',
                          field='wizard_answers')
    if not isinstance(raw, dict):
        return {}
    clean = {}
    for key, most in ANSWER_TEXT.items():
        value = raw.get(key)
        if value not in (None, '') and not isinstance(value, (dict, list, bool)):
            clean[key] = str(value)[:most]
    if raw.get('hide_location') in (True, 'true', '1'):
        clean['hide_location'] = True
    return clean


def link_chosen_event(tournament, user):
    """Publishing links the event chosen in the wizard, through the link rule.

    Only for an organiser who also runs that event. There is no way to ask
    another organiser for a link, so anything else is refused."""
    ref = (tournament.wizard_answers or {}).get('linked_event')
    if not ref or tournament.is_draft:
        return
    from vent_event.views_linking import link_on_publish

    refused = link_on_publish(tournament, user, ref)
    if refused == 'EVENT_NOT_FOUND':
        raise Refused('LINKED_EVENT_NOT_FOUND', 'That event no longer exists. Choose No for linked event.',
                      field='linked_event')
    if refused == 'EVENT_NOT_YOURS':
        raise Refused(refused, 'You do not run that event. Choose No for linked event, or '
                               'ask its organizer to link this tournament after you publish.',
                      field='linked_event', http=status.HTTP_403_FORBIDDEN)
