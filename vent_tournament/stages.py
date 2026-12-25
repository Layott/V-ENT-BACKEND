"""Tournaments that run in stages, because that is what real events do.

A major is not one format. It is groups and then a playoff, or Swiss and then a
top cut, or four battle-royale lobbies and then a final. The catalogue already
recorded which formats can feed which - `can_feed_into` on each `Format` - and
nothing read it, so every tournament on the platform was one format from start
to finish and anybody running a real event had to make two tournaments and copy
the names across by hand.

Three ideas here, and only three:

**A stage is a format plus how many leave it.** Everything else about a stage -
its points, its placement table, the order of its tie-breakers - is the existing
ruleset, per stage, because a group phase and a playoff are frequently scored
differently and an organiser who cannot say so has to pick one and be wrong for
half the event.

**A plan is checked before anybody plays.** Whether each stage can feed the next
is knowable at the moment it is composed, and finding out halfway through a group
phase that a round robin cannot feed a battle royale is the version of this that
ends up on a screenshot.

**Advancing is a decision somebody makes, not a thing that happens.** The
organiser presses it when the last match is in. Nothing here watches for a stage
to complete and moves on by itself, because a bracket that reseeds while a
dispute is open is far worse than one that waits.
"""
from . import format_later, formats, ranking, stage_settings


class StageError(ValueError):
    """Why a plan cannot be saved.

    `message` is the English sentence; `code` is what the screen translates,
    with `params` filling the numbers and names the sentence carries. The
    sentences went out with no code until 16 October 2026 (inbox 452 walk), so
    an organiser editing a plan in French was told why in English.
    """

    def __init__(self, message, field=None, index=None, *, code=None, **params):
        super().__init__(message)
        self.field = field
        self.index = index
        self.code = code
        self.params = params


def _when(value, field):
    """An instant, or None. Sent as ISO by the browser, which is the only side
    that knows which zone the organiser typed in."""
    if value in ('', None):
        return None
    from django.utils.dateparse import parse_datetime
    from django.utils import timezone as tz

    parsed = parse_datetime(str(value))
    if parsed is None:
        raise StageError('That is not a date and time.', field, code='NOT_A_DATE')
    if tz.is_naive(parsed):
        # A naive value would be read as the SERVER's zone, which is how an
        # organiser in Lagos typing 10:00 creates a stage that starts at 11:00
        # their time. The browser converts before sending; anything that gets
        # here without a zone is treated as UTC and said so in the comment
        # rather than guessed at silently.
        parsed = tz.make_aware(parsed, tz.utc)
    return parsed


def clean(raw):
    """Check one proposed stage and return the stored form."""
    if not isinstance(raw, dict):
        raise StageError('A stage is a set of named settings.', code='STAGE_NOT_AN_OBJECT')

    key = str(raw.get('format') or '').strip()
    # A stage may be saved with its format still to be decided (P4c). That is
    # a state of the stage, not a format, so there is no catalogue entry.
    undecided = key.lower() == format_later.UNDECIDED
    fmt = None if undecided else formats.get(key)
    if fmt is None and not undecided:
        raise StageError('There is no format called %r.' % key, 'format', code='STAGE_FORMAT_UNKNOWN')
    fmt_key = format_later.UNDECIDED if undecided else fmt.key

    label = str(raw.get('label') or (fmt.label if fmt else format_later.DEFAULT_LABEL)).strip()[:60]

    advances = raw.get('advances')
    if advances in ('', None):
        advances = 0
    try:
        advances = int(advances)
    except (TypeError, ValueError):
        raise StageError('How many advance has to be a number.', 'advances', code='ADVANCES_NOT_A_NUMBER')
    if advances < 0:
        raise StageError('How many advance cannot be negative.', 'advances', code='ADVANCES_NEGATIVE')

    groups = raw.get('groups')
    if groups in ('', None):
        groups = 0
    try:
        groups = int(groups)
    except (TypeError, ValueError):
        raise StageError('How many groups has to be a number.', 'groups', code='GROUPS_NOT_A_NUMBER')
    if groups < 0 or groups > 64:
        raise StageError('Between 0 and 64 groups. Zero means one field.', 'groups', code='GROUPS_OUT_OF_RANGE')

    place = str(raw.get('place_type') or '').strip().lower()
    if place not in ('', 'online', 'physical', 'hybrid'):
        raise StageError('A stage is online, at a venue, or both.', 'place_type', code='UNKNOWN_PLACE_TYPE')

    starts_at = _when(raw.get('starts_at'), 'starts_at')
    ends_at = _when(raw.get('ends_at'), 'ends_at')
    if starts_at and ends_at and ends_at < starts_at:
        raise StageError('A stage cannot end before it starts.', 'ends_at', code='ENDS_BEFORE_START')

    # How the format is played and how its matches run. Cleaned by the one
    # module that owns the shape; its codes travel up as the message so the
    # screen can translate them.
    try:
        settings = stage_settings.clean(fmt_key, raw.get('settings'))
    except stage_settings.SettingsError as exc:
        # With its code, so the screen translates it, and with where in a
        # written schema it is ({'match': 'C'}, {'line': 3}) for it to say.
        raise StageError(exc.message or 'That stage setting cannot be saved.',
                         'settings.%s' % exc.field, code=exc.code, **exc.detail)

    # The stage's own scoring, checked by the module that ranks with it.
    try:
        rules = None if undecided else ranking.clean_rules(fmt.key, raw.get('rules'))
    except ranking.RulesError as exc:
        raise StageError('That scoring cannot be saved.', 'rules.%s' % exc.field, code=exc.code)

    placement = str(raw.get('placement') or 'cross').strip().lower()
    if placement not in ('cross', 'by_record', 'random', 'manual'):
        raise StageError('UNKNOWN_PLACEMENT', 'placement')

    direct = raw.get('direct_entrants') or []
    if not isinstance(direct, list):
        raise StageError('NOT_A_LIST', 'direct_entrants')
    try:
        direct = [int(i) for i in direct]
    except (TypeError, ValueError):
        raise StageError('NOT_A_NUMBER', 'direct_entrants')

    return {
        'format': fmt_key,
        'label': label,
        'advances': advances,
        'groups': groups,
        # Blank means the tournament's own, which is what most stages want.
        'starts_at': starts_at,
        'ends_at': ends_at,
        'place_type': place,
        'location': str(raw.get('location') or '').strip()[:255],
        'virtual_link': str(raw.get('virtual_link') or '').strip()[:400],
        # The stage's own scoring. Absent means the organiser's tournament
        # rules, else the standard ones, which is what most stages want.
        'rules': rules,
        'settings': settings,
        'placement': placement,
        'direct_entrants': direct,
    }


def _could_become(stage):
    """The formats an undecided stage may end as, or the one it is."""
    return format_later.could_become(stage['format'], stage['settings'])


def _undecided_neighbours(stage, nxt, index):
    """Every format `stage` could become must be able to feed every format `nxt`
    could become."""
    followers = _could_become(nxt)
    for key in _could_become(stage):
        fmt = formats.get(key)
        feeds = stage_settings.feeds_into(key, stage['settings'] if stage['format'] == key
                                          else stage_settings.clean(key, {}))
        if not feeds:
            raise StageError(
                '%s decides a tournament on its own, so nothing can follow it.' % fmt.label,
                'format', index, code='FORMAT_FEEDS_NOTHING', stage=stage['label'])
        for follower in followers:
            if follower not in feeds:
                raise StageError(
                    '%s cannot feed into %s.' % (fmt.label, formats.get(follower).label),
                    'format', index + 1, code='FORMAT_CANNOT_FOLLOW', previous=stage['label'])


def plan(raw_stages, *, participants=None, lines=False):
    """Check a whole plan, in order, and say what is wrong with it.

    Raises `StageError` carrying the index of the offending stage, so the wizard
    can point at the row rather than saying the plan is invalid.

    `lines` True means the plan comes with its own progression lines (P1b), so
    the checks below that assume a straight chain (each stage feeds the next by
    order, the last advances nobody) are the lines' to make instead
    (`progressions.clean`).
    """
    if not isinstance(raw_stages, list):
        raise StageError('Send the stages as a list, in the order they are played.', code='STAGES_NOT_A_LIST')
    if not raw_stages:
        return []

    cleaned = []
    for index, item in enumerate(raw_stages):
        try:
            cleaned.append(clean(item))
        except StageError as exc:
            exc.index = index
            raise

    for index, stage in enumerate(cleaned if not lines else []):
        fmt = formats.get(stage['format'])      # None while the format is undecided
        last = index == len(cleaned) - 1

        if last:
            # The final stage decides the tournament, so it has nobody to send
            # anywhere. An organiser who set a number here has misunderstood
            # what it means, and silently ignoring it is how they find out at
            # the wrong moment.
            if stage['advances']:
                raise StageError(
                    'The last stage decides the tournament, so nobody advances '
                    'out of it.', 'advances', index, code='LAST_STAGE_ADVANCES')
            continue

        if not stage['advances']:
            raise StageError(
                'Say how many come out of "%s" and into the next stage.'
                % stage['label'], 'advances', index, code='ADVANCES_REQUIRED',
                stage=stage['label'])
        if fmt is not None and fmt.key == 'gsl' and stage['advances'] != 2:
            # Two leave every GSL group; the format fixes it.
            raise StageError('GSL_SENDS_TWO_PER_GROUP', 'advances', index)
        if fmt is not None and fmt.key == 'bracket_groups' and stage['advances'] > max(
                stage_settings.threshold_of(stage['settings']), 1):
            # A group's places below the ones that go through are shared, so
            # it can send at most the number its bracket stops at (P3 W1).
            raise StageError('BRACKET_GROUPS_SEND_QUALIFIERS', 'advances', index,
                             code='BRACKET_GROUPS_SEND_QUALIFIERS')

        nxt = cleaned[index + 1]
        if fmt is None or nxt['format'] == format_later.UNDECIDED:
            # A stage whose format is still to be decided is held to every
            # format it could become (P4c), so no choice can break the plan.
            _undecided_neighbours(stage, nxt, index)
        else:
            feeds = stage_settings.feeds_into(fmt.key, stage['settings'])
            if feeds and nxt['format'] not in feeds:
                allowed = ', '.join(formats.get(k).label for k in feeds if formats.get(k))
                raise StageError(
                    '%s cannot feed into %s. It can feed into: %s.'
                    % (fmt.label, formats.get(nxt['format']).label, allowed),
                    'format', index + 1, code='FORMAT_CANNOT_FOLLOW',
                    previous=stage['label'])
            if not feeds:
                raise StageError(
                    '%s decides a tournament on its own, so nothing can follow it.'
                    % fmt.label, 'format', index, code='FORMAT_FEEDS_NOTHING',
                    stage=stage['label'])

        # A stage cannot send more people on than it will hold, and the stage
        # after it cannot run on fewer than its own minimum.
        nxt_fmt = formats.get(nxt['format'])
        # With groups the number is per group, so what reaches the next stage
        # is that times the number of groups, plus anybody seeded straight in.
        per = stage['advances']
        field = participants if index == 0 else None
        if field is not None and fmt is not None:
            field = max(field, fmt.min_participants)
        covered = stage_settings.group_count(stage['format'], stage['settings'],
                                             stage['groups'], field)
        reaching = None if covered is None else (
            per * covered + len(nxt.get('direct_entrants') or []))
        if nxt_fmt is not None and reaching is not None and reaching < nxt_fmt.min_participants:
            raise StageError(
                '%s needs at least %s, and only %s come out of "%s".'
                % (nxt_fmt.label, nxt_fmt.min_participants,
                   reaching, stage['label']),
                'advances', index, code='NEXT_STAGE_TOO_FEW',
                min=nxt_fmt.min_participants, reaching=reaching, stage=stage['label'],
                have=reaching, need=nxt_fmt.min_participants)

    first = formats.get(cleaned[0]['format'])
    if first is not None and participants is not None and participants < first.min_participants:
        raise StageError(
            '%s needs at least %s entrants and there are %s.'
            % (first.label, first.min_participants, participants),
            'participants', 0, code='TOO_FEW_ENTRANTS',
            min=first.min_participants, count=participants,
            have=participants, need=first.min_participants)

    return cleaned


def advancing(rows, advances, *, groups=0):
    """Who comes out of a finished stage, in order.

    `rows` is what `tiebreak.standings()` produced. With groups, `advances` is
    read as how many come out of EACH group rather than out of the stage, which
    is what an organiser means when they say "top two from each group" - and
    reading it the other way round produces a playoff of the wrong size without
    anything looking wrong.
    """
    if advances <= 0:
        return []

    if not groups or groups <= 1:
        return list(rows)[:advances]

    by_group = {}
    for row in rows:
        by_group.setdefault(row.get('group') or 0, []).append(row)

    out = []
    for group in sorted(by_group):
        out.extend(by_group[group][:advances])
    return out


class _Announced:
    label = format_later.DEFAULT_LABEL


def summary(cleaned):
    """A plain sentence per stage, for the wizard and for the guides."""
    lines = []
    for index, stage in enumerate(cleaned):
        fmt = formats.get(stage['format']) or _Announced
        last = index == len(cleaned) - 1
        where = ('%s groups' % stage['groups']) if stage['groups'] > 1 else 'one field'
        if last:
            lines.append('%s: %s in %s. This decides it.'
                         % (stage['label'], fmt.label, where))
        elif stage['groups'] > 1:
            lines.append('%s: %s in %s, top %s from each group go through.'
                         % (stage['label'], fmt.label, where, stage['advances']))
        else:
            lines.append('%s: %s in %s, top %s go through.'
                         % (stage['label'], fmt.label, where, stage['advances']))
    return lines
