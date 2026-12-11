"""Editing a tournament's dates (inbox 675).

The Challengers Cup's registration close would not change: the edit page set
the date field to the picker's event object, sent it as JSON, and the server
raised BadInput inside the edit view, which answered 500 with no reason. The
page now sends a zoned instant; the server answers an unreadable value with a
coded 400.
"""
from django.test import TestCase

from .tests import client_for
from .tests_stage_engine import field


class EditDatesTests(TestCase):
    def setUp(self):
        self.t, self.creator, _regs = field(2)

    def put(self, body):
        return client_for(self.creator).put(
            '/tournament/edit-tournament/%s/' % self.t.tournament_id, body, format='json')

    def test_a_zoned_registration_close_saves(self):
        res = self.put({'reg_end_date_and_time': '2026-12-11T08:30:00.000Z'})
        self.assertEqual(res.status_code, 200, res.content[:300])
        self.t.refresh_from_db()
        self.assertEqual(self.t.registration_closes_at.isoformat(), '2026-12-11T08:30:00+00:00')

    def test_an_unreadable_date_is_a_coded_400_not_a_500(self):
        res = self.put({'reg_end_date_and_time': {'target': {'value': '2026-12-11T09:30'}}})
        self.assertEqual(res.status_code, 400, res.content[:300])
        self.assertEqual(res.json()['code'], 'INVALID_INPUT')
