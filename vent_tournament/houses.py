"""Which game house a tournament is played at, and what its people may do there.

CEO, 25 December 2026 (inbox 753), after a partner could set a match's station
through its key: "VENT should have that option available for game houses also,
so a feature built for game houses". A game house is an organisation of that
type. The organiser says a tournament is played there, which only asks
(inbox 757); once the house accepts, the people who run its tournaments set the
station of each match inside V-ENT, with no partner key. They get nothing else:
no result, no entry, no setting.

The one owner of `TournamentHouse`: asked, accepted, ended. Setting the station
itself is `stations.place`, the same as the console and the partner API.
"""
import logging

from django.db import transaction
from django.utils import timezone

from vent_auth.models import Organization
from vent_auth.views_notifications import create_notification

from .access import may_record_results, org_people, orgs_run_by
from .models import TournamentHouse

logger = logging.getLogger(__name__)


class NotAGameHouse(Exception):
    """The organisation stopped being one before the tournament was added."""


def eligible():
    """The organisations an organiser can pick from."""
    return Organization.objects.filter(org_type=Organization.GAME_HOUSE).order_by('org_name')


def live(**filters):
    return (TournamentHouse.objects.filter(ended_at__isnull=True, **filters)
            .select_related('organization', 'added_by'))


def accepted(**filters):
    return live(accepted_at__isnull=False, organization__org_type=Organization.GAME_HOUSE, **filters)


def hosts(user, tournament):
    """Whether this person runs a game house that has taken the tournament on."""
    ids = orgs_run_by(user)
    return bool(ids) and accepted(tournament=tournament, organization_id__in=ids).exists()


def may_set_stations(user, tournament):
    """Whoever records its results, and the people of a house it is played at."""
    return may_record_results(user, tournament) or hosts(user, tournament)


def _tell(user_ids, tournament, title, body, link):
    for user_id in user_ids:
        create_notification(
            user_id, 'tournament', title, body=body, link=link,
            metadata={'tournament_id': tournament.tournament_id, 'kind': 'game_house'})


def _floor(tournament):
    return '/tournaments/%s/floor' % (tournament.slug or tournament.tournament_id)


def _manage(tournament):
    return '/tournaments/%s/manage' % (tournament.slug or tournament.tournament_id)


def _house_page(organization):
    return '/organizations/%s/manage?tab=stations' % organization.slug


def _others(ids, user):
    return {i for i in ids if i} - ({user.user_id} if user else set())


def _lock(organization):
    """Against `Organization.change_type` and against the other answers."""
    return Organization.objects.select_for_update().get(pk=organization.pk)


def _system_hears(row, event, **more):
    from vent_partners import house_links
    house_links.tournament_event(row.organization, event, row.tournament, **more)


def _start_stamp(row):
    """What the house's system would read now, so only a later change is news."""
    from vent_partners import house_links
    house_links.stamp(row)


def add(tournament, organization, user):
    """Ask a house to host. Accepted at once when the one asking runs it too.
    IntegrityError when the tournament is already there."""
    with transaction.atomic():
        if not eligible().select_for_update().filter(pk=organization.pk).exists():
            raise NotAGameHouse
        runs = organization.pk in orgs_run_by(user)
        row = TournamentHouse.objects.create(
            tournament=tournament, organization=organization, added_by=user,
            accepted_at=timezone.now() if runs else None, accepted_by=user if runs else None,
            live_key='%s:%s' % (tournament.pk, organization.pk))
        _start_stamp(row)
        _system_hears(row, 'tournament_accepted' if runs else 'tournament_asked')
    if runs:
        _tell(_others(org_people(organization), user), tournament,
              '%s is played at %s' % (tournament.tournament_title, organization.org_name),
              'You can now set which station each match is played on.', _floor(tournament))
    else:
        _tell(_others(org_people(organization), user), tournament,
              '%s asks to be played at %s' % (tournament.tournament_title, organization.org_name),
              'Accept or decline it on your organisation\'s page.', _house_page(organization))
    return row


def accept(organization, ref, user=None):
    """The house says yes. None when it is not asked or hosted here; saying it
    twice changes nothing."""
    with transaction.atomic():
        _lock(organization)
        row = live(organization=organization, ref=ref, organization__org_type=Organization.GAME_HOUSE,
                   tournament__deleted_at__isnull=True).select_related('tournament').first()
        if row is None:
            return None
        if row.accepted_at is not None:
            return row
        row.accepted_at, row.accepted_by = timezone.now(), user
        row.save(update_fields=['accepted_at', 'accepted_by'])
        _start_stamp(row)
        _system_hears(row, 'tournament_accepted')
    tournament = row.tournament
    _tell(_others({tournament.tournament_creator_id, row.added_by_id}, user), tournament,
          '%s accepted %s' % (organization.org_name, tournament.tournament_title),
          'You can now use its stations.', _manage(tournament))
    return row


def _end(row, user, reason):
    """End one live row. Two presses at once end it once."""
    from . import house_stations

    with transaction.atomic():
        _lock(row.organization)
        done = TournamentHouse.objects.filter(pk=row.pk, ended_at__isnull=True).update(
            ended_at=timezone.now(), ended_by=user, live_key=None)
        if done:
            house_stations.untie(row.tournament, row.organization)
            _system_hears(row, 'tournament_ended', reason=reason)
    return done


def take_back(tournament, ref, user):
    """The organiser takes a tournament away from a house. None when it is not there."""
    row = live(tournament=tournament, ref=ref).select_related('tournament').first()
    if row is None or not _end(row, user, 'taken_back'):
        return None
    _tell(_others(org_people(row.organization), user), tournament,
          '%s is no longer played at %s' % (tournament.tournament_title, row.organization.org_name),
          'You can no longer set its stations.', _house_page(row.organization))
    return row


def leave(organization, ref, user=None, reason=None):
    """The house says it does not host this one, asked or accepted. None when it
    is not there."""
    row = live(organization=organization, ref=ref).select_related(
        'organization', 'tournament').first()
    if row is None:
        return None
    reason = reason or ('declined' if row.accepted_at is None else 'left')
    if not _end(row, user, reason):
        return None
    tournament = row.tournament
    if reason == 'declined':
        title = '%s declined %s' % (organization.org_name, tournament.tournament_title)
        body = 'It is not played there.'
    else:
        title = '%s is no longer hosting %s' % (organization.org_name, tournament.tournament_title)
        body = 'Its people can no longer set the stations.'
    _tell(_others({tournament.tournament_creator_id}, user), tournament, title, body,
          _manage(tournament))
    return row


def end_for(organization, user):
    """An organisation that stops being a game house hosts nothing any more, and
    no system stays connected to it."""
    from vent_partners import house_links

    for row in live(organization=organization):
        leave(organization, row.ref, user, reason='not_a_game_house')
    house_links.disconnect(organization, user)
