"""The owner's profile counts what they played, not what they ran (design review, inbox 629).

The owner's page read its tournaments from get-organizer-tournaments, so a player
who had entered two tournaments and lost a match saw "Tournaments played 0"
beside "Losses 1". The owner payload now carries the same list as the public
profile, each row with the part the person had.
"""
from django.test import TestCase

from vent_tournament.models import Tournament, TournamentRegistration
from vent_tournament.tests import client_for, make_tournament, make_user


class OwnerProfileTournamentsTests(TestCase):
    def test_the_owner_payload_lists_what_they_played_and_ran(self):
        organiser = make_user(4995001)
        player = make_user(4995002)
        entered = make_tournament(organiser)
        Tournament.objects.filter(pk=entered.pk).update(is_draft=False)
        TournamentRegistration.objects.create(tournament=entered, user=player, status='confirmed')
        own = make_tournament(player)
        Tournament.objects.filter(pk=own.pk).update(is_draft=False)

        res = client_for(player).get('/auth/get-user-informations/')
        self.assertEqual(res.status_code, 200, res.content[:300])
        rows = {r['tournament_id']: r['role'] for r in res.json()['data']['tournaments']}
        self.assertEqual(rows[entered.tournament_id], 'player')
        self.assertEqual(rows[own.tournament_id], 'organizer')
