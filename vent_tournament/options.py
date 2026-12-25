"""The settings a real tournament needs, beyond a name and a date.

Drawn from what organisers on Battlefy, Toornament, start.gg and Challengermode
actually configure, and from the tournament module spec. Everything here either
changes how the bracket is built, decides who may enter, or decides who forfeits
- nothing is stored for decoration.

Kept in one JSON column rather than fifteen new columns: these are read together,
written together, and the set grows. The ones that need to be queried across
tournaments stay as real columns on the model.
"""

# The same four words the bracket service already speaks, so the choice an
# organiser makes at creation can be handed to generate() unchanged.
SEEDING_METHODS = {
    'registration': 'In the order people registered',
    'random': 'Drawn at random',
    'ranked': 'By platform ranking, strongest first',
    'rating': 'By rating (Elo), from every match played on V-ENT in this game',
    'manual_order': 'Set by the organiser before the bracket is generated',
}

CHECK_IN_WINDOWS = [0, 10, 15, 30, 60]      # minutes before start; 0 means none

BEST_OF_ROUNDS = {
    'fixed': 'The same for every round',
    'escalating': 'Longer as the bracket progresses',
    'custom': 'Set per round',
}

DEFAULTS = {
    # Who may enter
    'restrict_region': '',            # empty means anywhere
    'restrict_country': '',
    'min_age': 0,
    'require_verified_email': True,
    'require_kyc': False,

    # Rosters
    'roster_lock': 'start',           # 'none' | 'registration_close' | 'start'
    'max_substitutes': 0,
    'allow_roster_changes_between_rounds': True,

    # Check-in
    'check_in_minutes': 15,
    'forfeit_without_check_in': True,
    # Whether an entrant taken out for not checking in gets their entry fee
    # back. Off by default: a paid no-show keeps no refund (CEO decision D-1,
    # 28 September 2026). The organiser may choose to refund (CEO, 29 September
    # 2026). Once anybody has paid it can be switched on, never back off: see
    # keep_refund_promise.
    'refund_no_shows': False,

    # Bracket shape
    'seeding_method': 'registration',
    'third_place_match': False,
    # Losers keep playing for every place below first (single elimination).
    'every_place': False,
    # Winner stays on: wins in a row that end it. 0 is one pass.
    'streak_target': 0,
    # A table format: how many times each pair meets. 0 is the format's own
    # answer (a League is home and away, a round robin once); 1 once, 2 home
    # and away (inbox 440, 12 October 2026).
    'legs': 0,
    'group_stage': False,
    'group_size': 4,
    'advance_per_group': 2,

    # Matches
    'best_of_mode': 'fixed',
    'best_of': 1,
    'best_of_final': 3,
    'match_interval_minutes': 30,

    # Conduct
    'require_screenshot': False,
    # Football only: the two sides and the organiser may record the half-time
    # score as well as the full-time one (inbox 653). See results.half_time_on.
    'half_time_scores': False,
    # 24 hours, which is what players have always had (the views hard-coded
    # it). The wizard saved 30 here with no control, so reading it would have
    # cut every window to half an hour without anybody choosing that. The
    # CEO chose 24 hours as the default on 27 September 2026, with a control.
    'dispute_window_minutes': 1440,
    # A score one side reported and nobody contested is confirmed after this
    # many minutes, as if the other side had agreed (P4b). 0 is off: the
    # opponent confirms, or the organiser records it.
    'auto_confirm_minutes': 0,
    # The same timer counted in halves, for football (inbox 652, CEO 10
    # December 2026: "it should be per half anytime its football game"). 0 is
    # not counted in halves; 1 is one half, 2 a whole match. How long a half
    # is comes from the "Half length" game setting; see auto_confirm_window.
    'auto_confirm_halves': 0,
    'rules_acknowledgement': True,
}

BOOLEANS = {
    'require_verified_email', 'require_kyc', 'allow_roster_changes_between_rounds',
    'forfeit_without_check_in', 'refund_no_shows', 'third_place_match', 'every_place', 'group_stage',
    'require_screenshot', 'rules_acknowledgement', 'half_time_scores',
}

#: Integers whose 0 means "off", so 0 is kept and not clamped up to the floor.
OFF_AT_ZERO = {'auto_confirm_minutes', 'auto_confirm_halves'}

INTEGERS = {
    'min_age': (0, 99),
    'max_substitutes': (0, 10),
    'check_in_minutes': (0, 240),
    'group_size': (2, 16),
    'advance_per_group': (1, 8),
    'best_of': (1, 9),
    'best_of_final': (1, 9),
    'match_interval_minutes': (5, 600),
    'dispute_window_minutes': (30, 2880),
    # Any whole number of minutes up to a day: the presets plus a custom time
    # (inbox 652, CEO 10 December 2026). One minute is the floor, because at
    # a venue the next match is waiting on the station.
    'auto_confirm_minutes': (1, 1440),
    'auto_confirm_halves': (1, 4),
    'streak_target': (0, 20),
    'legs': (0, 2),
}


def clean(raw):
    """Take what the wizard sent and return something safe to store.

    Anything unrecognised is dropped, anything out of range is clamped, and the
    result always carries every key - so a reader never has to guess whether a
    missing value means "off" or "not asked".
    """
    incoming = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)

    for key, value in incoming.items():
        if key not in DEFAULTS:
            continue

        if key in BOOLEANS:
            out[key] = bool(value)
        elif key in INTEGERS:
            low, high = INTEGERS[key]
            try:
                number = int(value)
                out[key] = 0 if (key in OFF_AT_ZERO and number <= 0) else max(low, min(high, number))
            except (TypeError, ValueError):
                pass
        elif key == 'seeding_method':
            out[key] = value if value in SEEDING_METHODS else DEFAULTS[key]
        elif key == 'best_of_mode':
            out[key] = value if value in BEST_OF_ROUNDS else DEFAULTS[key]
        elif key == 'roster_lock':
            out[key] = value if value in ('none', 'registration_close', 'start') else DEFAULTS[key]
        else:
            out[key] = str(value or '')[:80]

    # A group stage that advances more players than it holds is not a group
    # stage. Clamp rather than refuse: the organiser meant "everybody goes
    # through", which is a legitimate, if unusual, shape.
    if out['advance_per_group'] > out['group_size']:
        out['advance_per_group'] = out['group_size']

    # An escalating bracket that ends shorter than it starts is a typo.
    if out['best_of_mode'] == 'escalating' and out['best_of_final'] < out['best_of']:
        out['best_of_final'] = out['best_of']

    return out


def merge(tournament, incoming):
    """What to store when an organiser edits their settings.

    The one writer for `Tournament.options` on an edit. Three things it holds:

    * the organiser settings are merged, never replaced, so a screen that only
      sends the check-in window cannot wipe the region restriction;
    * anything else already stored is kept. `league_stats` and
      `league_adjustments` live in the same dict and are written by their own
      screens; clean() alone keeps only the organiser settings and threw them
      away on every edit (found 29 September 2026);
    * nothing the request invents is stored: an unknown key from the request is
      dropped, as clean() always did.
    """
    stored = tournament.options if isinstance(tournament.options, dict) else {}
    incoming = incoming if isinstance(incoming, dict) else {}
    before = clean(stored)
    after = clean({**before, **{k: v for k, v in incoming.items() if k in DEFAULTS}})
    after = keep_refund_promise(tournament, before, after)
    extras = {k: v for k, v in stored.items() if k not in DEFAULTS}
    return {**extras, **after}


def keep_refund_promise(tournament, before, after):
    """An organiser may start refunding no-shows at any time, but may not stop
    once somebody has paid on the promise of it.

    `before` and `after` are cleaned option dicts. Returns `after`, with
    `refund_no_shows` held on when switching it off would take back what paid
    entrants were told when they paid.
    """
    if before.get('refund_no_shows') and not after.get('refund_no_shows'):
        if tournament.registrations.filter(entry_fee_paid=True).exists():
            after = dict(after, refund_no_shows=True)
    return after


def check_in_state(tournament, now):
    """Whether check-in is open, and when it closes.

    Returns None when the tournament does not use check-in at all, so callers
    can tell "not required" from "required and closed".
    """
    from datetime import timedelta

    options = clean(getattr(tournament, 'options', None))
    minutes = options['check_in_minutes']
    if not minutes or not tournament.start_date_and_time:
        return None

    opens = tournament.start_date_and_time - timedelta(minutes=minutes)
    closes = tournament.start_date_and_time

    # An organiser who has closed check-in has closed it. The clock does not
    # get to reopen a window somebody already drew a line under.
    closed_by_organiser = getattr(tournament, 'check_in_closed_at', None)
    if closed_by_organiser:
        closes = min(closes, closed_by_organiser)

    return {
        'required': True,
        'opens_at': opens,
        'closes_at': closes,
        'open_now': opens <= now <= closes and not closed_by_organiser,
        'closed': bool(closed_by_organiser) or now > closes,
        'closed_by_organiser': bool(closed_by_organiser),
        'forfeit_without_check_in': options['forfeit_without_check_in'],
        'refund_no_shows': options['refund_no_shows'],
    }


def auto_confirm_window(match):
    """How many minutes a reported score on this match waits for the other
    side before it stands on its own, or 0 for never. The one answer the timer
    and the bracket's history both read (P4b, inbox 652).

    Counted in halves (football), it is that many halves of this match's half
    length, read through the game settings so a stage or round played with
    longer halves waits longer. With no half length written there is nothing
    to count, so nothing is confirmed on its own; the settings screen says so.
    Halves count only on a football game: a tournament moved to another game
    falls back to its minutes rather than keeping a timer it cannot show.
    """
    from vent_auth.game_modes import is_football
    options = clean(getattr(match.tournament, 'options', None))
    halves = options['auto_confirm_halves']
    game = getattr(match.tournament, 'tournament_game', None)
    if halves and is_football(getattr(game, 'game_title', '')):
        from . import game_settings
        half = game_settings.half_minutes(match)
        return halves * half if half else 0
    return options['auto_confirm_minutes']


def entry_refusal(tournament, user):
    """Why this person may not enter, or None if they may.

    Reads the restrictions an organiser set. Returning the sentence rather than
    a code because every caller ends up showing it to somebody.
    """
    options = clean(getattr(tournament, 'options', None))

    if options['require_verified_email'] and not getattr(user, 'is_active', False):
        return 'This tournament is only open to accounts with a verified email address.'

    if options['require_kyc']:
        wallet = getattr(user, 'wallet', None)
        if not getattr(wallet, 'kyc_verified', False):
            return 'This tournament requires a verified identity before you can enter.'

    country = (options['restrict_country'] or '').strip().lower()
    if country and (user.country or '').strip().lower() != country:
        return f'This tournament is open to players in {options["restrict_country"]} only.'

    if options['min_age']:
        # UserProfile is a plain FK rather than a one-to-one, so there is no
        # `user.userprofile` accessor - reading one would quietly return None
        # and refuse every entrant for want of a birthday they had filled in.
        profile = user.userprofile_set.order_by('profile_id').first()
        birthday = getattr(profile, 'date_of_birth', None)
        if birthday is None:
            return (
                f'This tournament is {options["min_age"]}+, so it needs your date of birth '
                'on your profile first.'
            )
        from datetime import date
        today = date.today()
        age = today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))
        if age < options['min_age']:
            return f'This tournament is open to players aged {options["min_age"]} and over.'

    return None


def best_of_for_round(tournament, round_number, total_rounds):
    """How many maps this round is played over."""
    options = clean(getattr(tournament, 'options', None))
    if options['best_of_mode'] == 'fixed':
        return options['best_of']
    if options['best_of_mode'] == 'escalating':
        if total_rounds <= 1 or round_number >= total_rounds:
            return options['best_of_final']
        # Step from best_of up to best_of_final across the rounds, in odd
        # numbers, because a best-of has to be able to end.
        span = options['best_of_final'] - options['best_of']
        step = span * (round_number - 1) / max(1, total_rounds - 1)
        value = int(options['best_of'] + step)
        return value if value % 2 else value + 1
    return options['best_of']
