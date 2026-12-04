"""Game settings and helpers sent with the creation wizard (build list B5).

Layo, 3 December 2026 (inbox 608-4): the staff and moderators are added in the
creation, and the organiser writes the game settings there too. The wizard
sends both with the create (and with every save of a draft), so they are
checked before the tournament is written: a mistyped username is refused on
the wizard's own step, never discovered after publishing.

Each list keeps its own owner: the settings are game_settings.py's, the helpers
staff_add.py's. This only reads them off the request and applies them.
"""
import json

from rest_framework import status
from rest_framework.response import Response

from . import game_settings, staff_add


class ExtrasError(ValueError):
    def __init__(self, code, message, field, who=''):
        super().__init__(code)
        self.code, self.message, self.field, self.who = code, message, field, who

    def response(self):
        return Response({'status': 'error', 'code': self.code, 'message': self.message,
                         'field': self.field, 'data': {'who': self.who}},
                        status=status.HTTP_400_BAD_REQUEST)


_SETTINGS_SAY = {
    'SETTINGS_NOT_A_LIST': 'Send the game settings as a list.',
    'TOO_MANY_SETTINGS': 'A tournament can have at most %d game settings.' % game_settings.MAX_SETTINGS,
    'SETTING_NOT_AN_OBJECT': 'Each game setting needs a name and a value.',
    'SETTING_NEEDS_A_NAME': 'Every game setting needs a name.',
    'SETTING_NAMED_TWICE': 'Two game settings have the same name.',
}


def read(data, *, organiser_id):
    """{'game_settings': [...], 'staff': [(person, email, permissions)]} for
    what the request mentions, or ExtrasError. Absent keys are left alone, so a
    save that does not mention them changes nothing."""
    out = {}
    if 'game_settings' in data:
        raw = data.get('game_settings')
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else []
            except ValueError:
                raise ExtrasError('SETTINGS_NOT_A_LIST', _SETTINGS_SAY['SETTINGS_NOT_A_LIST'], 'game_settings')
        try:
            out['game_settings'] = game_settings.clean_list(raw or [])
        except game_settings.SettingsError as err:
            raise ExtrasError(err.code, _SETTINGS_SAY.get(err.code, 'Those game settings could not be saved.'),
                              'game_settings', err.detail)
    if 'staff' in data:
        try:
            out['staff'] = staff_add.check_wizard_list(data.get('staff'), organiser_id=organiser_id)
        except staff_add.StaffError as err:
            raise ExtrasError(err.code, err.message, 'staff', err.who)
    return out


def apply(tournament, actor, extras):
    """Write what `read` accepted, once the tournament exists."""
    if 'game_settings' in extras:
        tournament.game_settings = extras['game_settings']
        tournament.save(update_fields=['game_settings'])
    for person, email, permissions in extras.get('staff', []):
        staff_add.add(tournament, actor, person, email, permissions)
