"""Everything a game house's system reads about one tournament, in one call
(inbox 757), and the fingerprint of it.

Nothing here may change just because time passed: the fingerprint is how V-ENT
knows there is something new to tell.
"""
import hashlib
import json
from itertools import groupby

from vent_tournament import stage_engine, stations
from vent_tournament.match_shape import names
from vent_tournament.models import BracketMatch, TournamentRegistration


def summary(tournament):
    """What a house may know while it is only asked: never the bracket."""
    organisation = tournament.tournament_organization
    creator = tournament.tournament_creator
    return {
        'slug': tournament.slug, 'title': tournament.tournament_title,
        'game': tournament.tournament_game.game_title if tournament.tournament_game_id else None,
        'start_date': tournament.start_date_and_time,
        'end_date': tournament.end_date_and_time,
        'status': tournament.status,
        'organiser': (organisation.org_name if organisation is not None
                      else (creator.full_name or creator.username) if creator is not None else None),
        'entrants': TournamentRegistration.objects.filter(
            tournament=tournament, status='confirmed').count(),
    }


def show_on(partner, tournament):
    """'site' when the system may put it on its website, else 'screens'."""
    from . import shows

    if tournament.tournament_visibility != 'private' and not tournament.is_draft:
        return 'site'
    return shows.granted(partner, shows.TOURNAMENT).get(tournament.pk) or 'screens'


def _settled(rows):
    """Rows level on group and rank come in whatever order the database gave;
    here they always come in the same one, so the same table is not news."""
    return [row for _level, run in groupby(rows, key=lambda r: (r.get('group'), r.get('rank')))
            for row in sorted(run, key=lambda r: r['registration_id'])]


def _station_rows(org, tournament):
    out = []
    for s in stations.defined(tournament):
        ours = s.house_station
        out.append({
            'slug': s.slug, 'name': s.name, 'consoles': s.consoles, 'streamed': s.streamed,
            **stations.house_fields(s),
            'house_station_id': (ours.external_id or None
                                 if ours and ours.branch.organization_id == org.pk else None),
        })
    return out


def view(link, tournament):
    rows = _station_rows(link.organization, tournament)
    at = {r['name']: {'slug': r['slug'], 'name': r['name'],
                      'house_station_id': r['house_station_id']} for r in rows}
    stages = list(tournament.stages.order_by('order', 'id'))
    order_of = {s.pk: s.order for s in stages}
    matches = []
    for m in (BracketMatch.objects.filter(tournament=tournament)
              .select_related('stage', 'participant_1__team', 'participant_1__user',
                              'participant_1__squad', 'participant_2__team',
                              'participant_2__user', 'participant_2__squad')
              .order_by(*BracketMatch.SCHEDULE_ORDER, 'id')):
        row = {'match_id': m.id, 'stage': order_of.get(m.stage_id), 'group': m.group_number,
               'round': m.round_number, 'label': stations.match_label(m)}
        handles = {}
        for side, reg in (('participant_1', m.participant_1), ('participant_2', m.participant_2)):
            name, username = names(reg)
            row[side], row[side + '_name'] = username or name, name
            if reg is not None:
                handles[reg.id] = username or name
        row.update({
            'score_1': m.score_p1, 'score_2': m.score_p2, 'winner': handles.get(m.winner_id),
            'status': m.status, 'scheduled_at': m.scheduled_at, 'started_at': m.started_at,
            'station': at.get(m.station) if m.station else None,
        })
        matches.append(row)
    return {
        'tournament': summary(tournament),
        'show_on': show_on(link.partner, tournament),
        'stages': [{'label': s.label, 'order': s.order, 'format': s.format, 'status': s.status,
                    'groups': s.groups} for s in stages],
        'matches': matches,
        'standings': [{'stage': s.order, 'label': s.label,
                       'rows': _settled(stage_engine.standings(s))}
                      for s in stages],
        'stations': rows,
    }


def stamp(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
