"""Game settings the organiser writes, and where each value comes from (build list B5).

Layo, 3 December 2026 (inbox 608-4): half length and match settings are
"something the organizers can set on the site and decide if they want
participants to be able to see it". So the organiser writes the list (half
length, team rating, difficulty, anything the game has), says of each whether
players see it, and may change a value for a stage, a round or one match.

The same order the match rules resolver uses (match_rules.py): the match, then
its round, then its stage, then the tournament. The list of settings is the
tournament's; a stage, round or match only changes the value of one that is on
the list, so a name never reads two ways.
"""
MAX_SETTINGS = 30
MAX_LABEL = 40
MAX_VALUE = 80


class SettingsError(ValueError):
    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code, self.detail = code, detail


def clean_list(raw):
    """The tournament's list: [{label, value, shown}], labels unique."""
    if not isinstance(raw, list):
        raise SettingsError('SETTINGS_NOT_A_LIST')
    if len(raw) > MAX_SETTINGS:
        raise SettingsError('TOO_MANY_SETTINGS')
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise SettingsError('SETTING_NOT_AN_OBJECT')
        label = str(item.get('label') or '').strip()[:MAX_LABEL]
        value = str(item.get('value') if item.get('value') is not None else '').strip()[:MAX_VALUE]
        if not label:
            raise SettingsError('SETTING_NEEDS_A_NAME')
        if label.lower() in seen:
            raise SettingsError('SETTING_NAMED_TWICE', label)
        seen.add(label.lower())
        out.append({'label': label, 'value': value, 'shown': bool(item.get('shown', True))})
    return out


def clean_values(tournament, raw):
    """{label: value or None} for labels on the tournament's list. None (a
    blank value) clears that one setting here, so it falls back to the next
    level; see merge()."""
    if not isinstance(raw, dict):
        raise SettingsError('VALUES_NOT_AN_OBJECT')
    known = {s['label'] for s in (tournament.game_settings or [])}
    out = {}
    for label, value in raw.items():
        label = str(label).strip()
        if label not in known:
            raise SettingsError('UNKNOWN_SETTING', label)
        value = str(value if value is not None else '').strip()[:MAX_VALUE]
        out[label] = value or None
    return out


def merge(current, values):
    """`current` with `values` laid over it: a value sets that setting, None
    clears it. Settings not mentioned are kept, so somebody who cannot see a
    staff-only setting never wipes it by saving the ones they can."""
    out = dict(current or {})
    for label, value in values.items():
        if value is None:
            out.pop(label, None)
        else:
            out[label] = value
    return out


def for_match(match, *, everyone=True):
    """[{label, value, shown, from}] for one match, nearest setting first.
    `everyone` leaves out what the organiser keeps from players."""
    tournament = match.tournament
    stage = match.stage if match.stage_id else None
    stage_store = (getattr(stage, 'game_settings', None) or {}) if stage is not None else {}
    stage_all = stage_store.get('all') or {}
    round_values = (stage_store.get('rounds') or {}).get(str(match.round_number)) or {}
    own = getattr(match, 'game_settings', None) or {}
    out = []
    for s in tournament.game_settings or []:
        if everyone and not s.get('shown', True):
            continue
        label = s['label']
        if label in own:
            value, source = own[label], 'match'
        elif label in round_values:
            value, source = round_values[label], 'round'
        elif label in stage_all:
            value, source = stage_all[label], 'stage'
        else:
            value, source = s.get('value', ''), 'tournament'
        out.append({'label': label, 'value': value, 'shown': s.get('shown', True), 'from': source})
    return out


def stage_values(stage, *, everyone=True):
    """{'all': {label: value}, 'rounds': {n: {label: value}}} for a stage,
    leaving out settings kept to the staff when `everyone` reads it."""
    store = getattr(stage, 'game_settings', None) or {}
    hidden = set() if not everyone else {
        s['label'] for s in (stage.tournament.game_settings or []) if not s.get('shown', True)}

    def keep(values):
        return {k: v for k, v in (values or {}).items() if k not in hidden}

    return {'all': keep(store.get('all')),
            'rounds': {n: keep(v) for n, v in (store.get('rounds') or {}).items()}}


def for_tournament(tournament, *, everyone=True):
    return [dict(s) for s in (tournament.game_settings or []) if not everyone or s.get('shown', True)]
