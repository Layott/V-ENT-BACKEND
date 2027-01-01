"""Whether crowd games are open, decided by three switches on the admin dashboard.

CEO, 1 January 2027: "Build it down so we can turn it on on the vent admin
dashboard once we are sure" (inbox 769). All three start off.

While a switch is off nobody new starts anything behind it. An admin who may
manage events still can, so it can be tested on the live site. A show that is
already running is never cut: the doors that end, pay and refund do not ask.
"""
from .kinds import CrowdError

GAMES, PAID, DRAWS = 'crowd_games_enabled', 'crowd_paid_enabled', 'crowd_draws_enabled'


def is_on(flag=GAMES):
    from vent_auth.models import AdminSetting
    flags = AdminSetting.load().merged().get('feature_flags') or {}
    return bool(flags.get(GAMES)) and bool(flags.get(flag))


def require(user, flag=GAMES):
    from vent_auth.actors import may_override
    if is_on(flag) or (user is not None and may_override(user, 'manage_events')):
        return
    raise CrowdError('This is not open yet.', 'CROWD_OFF', 503)
