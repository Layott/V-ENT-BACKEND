"""Which game house a tournament is played at, and what its people may do there.

CEO, 25 December 2026 (inbox 753), after a partner could set a match's station
through its key: "VENT should have that option available for game houses also,
so a feature built for game houses". A game house is an organisation of that
type. The organiser says a tournament is played there; from then on the people
who run the house's tournaments set the station of each match inside V-ENT,
with no partner key. They get nothing else: no result, no entry, no setting.

The one owner of `TournamentHouse`. Setting the station itself is
`stations.place`, the same as the console and the partner API.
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


def hosts(user, tournament):
    """Whether this person runs a game house the tournament is played at now."""
    ids = orgs_run_by(user)
    return bool(ids) and live(
        tournament=tournament, organization_id__in=ids,
        organization__org_type=Organization.GAME_HOUSE).exists()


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


def add(tournament, organization, user):
    """IntegrityError when the tournament is already played there."""
    with transaction.atomic():
        # Locked against `Organization.change_type`, which ends what it hosts.
        if not eligible().select_for_update().filter(pk=organization.pk).exists():
            raise NotAGameHouse
        row = TournamentHouse.objects.create(
            tournament=tournament, organization=organization, added_by=user,
            live_key='%s:%s' % (tournament.pk, organization.pk))
    _tell(org_people(organization) - {user.user_id}, tournament,
          '%s is played at %s' % (tournament.tournament_title, organization.org_name),
          'You can now set which station each match is played on.', _floor(tournament))
    return row


def _end(row, user):
    """End one live row. Two presses at once end it once."""
    return TournamentHouse.objects.filter(pk=row.pk, ended_at__isnull=True).update(
        ended_at=timezone.now(), ended_by=user, live_key=None)


def take_back(tournament, ref, user):
    """The organiser takes a tournament away from a house. None when it is not there."""
    row = live(tournament=tournament, ref=ref).first()
    if row is None or not _end(row, user):
        return None
    _tell(org_people(row.organization) - {user.user_id}, tournament,
          '%s is no longer played at %s' % (tournament.tournament_title, row.organization.org_name),
          'You can no longer set its stations.',
          '/organizations/%s/manage?tab=stations' % row.organization.slug)
    return row


def leave(organization, ref, user):
    """The house says it does not host this one. None when it is not there."""
    row = live(organization=organization, ref=ref).select_related(
        'organization', 'tournament').first()
    if row is None or not _end(row, user):
        return None
    tournament = row.tournament
    _tell({tournament.tournament_creator_id} - {user.user_id}, tournament,
          '%s is no longer hosting %s' % (organization.org_name, tournament.tournament_title),
          'Its people can no longer set the stations.',
          '/tournaments/%s/manage' % (tournament.slug or tournament.tournament_id))
    return row


def end_for(organization, user):
    """An organisation that stops being a game house hosts nothing any more."""
    for row in live(organization=organization):
        leave(organization, row.ref, user)
