"""The clock of the place, for a time a design prints (inbox 719).

A feed publishes a start as the raw instant (`2026-12-24T18:30:00Z`), which is
right for a script and wrong on a stream. Beside it goes `19:30` and
`Thu 24 Dec`, read on one clock: the run sheet's zone when the tournament or
event has one (that is the venue's wall clock), else the organiser's own zone
from their settings, else Africa/Lagos. A tournament and an event carry no zone
of their own.
"""
import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

DEFAULT_ZONE = 'Africa/Lagos'


def _zone(name):
    if not name or not isinstance(name, str):
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError, OSError):
        return None


def zone_of(owner):
    """The zone one tournament or event is read in."""
    from vent_auth.models import UserSetting

    from .production_access import kind_of
    from .views_overlay_feed import _sheet_for_event, _sheet_for_tournament

    event = kind_of(owner) == 'event'
    sheet = _sheet_for_event(owner) if event else _sheet_for_tournament(owner)
    found = _zone(sheet.time_zone if sheet else '')
    if found:
        return found
    organiser = owner.creator if event else owner.tournament_creator
    saved = UserSetting.objects.filter(user=organiser).first() if organiser else None
    data = saved.data if saved and isinstance(saved.data, dict) else {}
    return _zone(data.get('timezone')) or ZoneInfo(DEFAULT_ZONE)


def date_words(day):
    """`Thu 24 Dec`."""
    return '%s %d %s' % (day.strftime('%a'), day.day, day.strftime('%b'))


def parts(value, zone):
    """`('19:30', 'Thu 24 Dec')` for an instant, `('', '')` for none."""
    if not isinstance(value, datetime.datetime):
        return '', ''
    if timezone.is_naive(value):
        value = value.replace(tzinfo=datetime.timezone.utc)
    local = value.astimezone(zone)
    return local.strftime('%H:%M'), date_words(local)
