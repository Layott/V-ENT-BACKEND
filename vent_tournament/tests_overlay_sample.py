"""The sample match the overlay editor shows before there is a real one.

An overlay is set up before the first match, when the feed has no match, no
table and no bracket, so the editor's picture was an empty box with nothing in
it to press. `overlay_library/sample_feed.json` holds one of everything in the
feed's own shape. It is written by this file from the real feed, never by hand:

    VENT_WRITE_SAMPLE=1 python manage.py test vent_tournament.tests_overlay_sample

and the test fails when the feed or the vocabulary moves on without it.
"""
import json
import os
import re
from datetime import date, time, timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APIClient

from vent_auth.models import Users

from . import overlay_vocabulary as vocabulary
from .models import BracketMatch, BRMap, Sponsors
from .overlay_library import SAMPLE_FILE, sample_feed
from .tests import client_for
from .tests_battle_royale import br_stage, enter
from .tests_overlay_match_rule import Base, resolve, rows_of
from .tests_stage_engine import add_stage, draw, field, play, play_out

PEOPLE = ('Amara Nwosu', 'Tunde Bello', 'Chidi Okeke', 'Zainab Musa', 'Kofi Mensah', 'Ife Adeyemi',
          'Sade Cole', 'Emeka Obi', 'Bisi Ajayi', 'Yaw Boateng', 'Ngozi Eze', 'Femi Ojo')
SPONSORS = ('Lagoon Mobile', 'Palm Bank', 'Harmattan Foods', 'Eko Transit')


def named(regs):
    for i, reg in enumerate(regs):
        first, last = PEOPLE[i % len(PEOPLE)].split()
        # The same twelve people play every cup here, and a username is one person's.
        for before in Users.objects.filter(username=first + last):
            Users.objects.filter(pk=before.pk).update(username='was%s' % before.pk)
        Users.objects.filter(pk=reg.user_id).update(
            username='%s%s' % (first, last), full_name='%s %s' % (first, last))


def clean(value):
    """No address of the machine it was made on, and no picture that is not there."""
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return '' if isinstance(value, str) and '://' in value else value


#: Keys whose value a page prints as it stands.
PRINTED = {'stage', 'stage_label', 'label', 'round_label', 'group_name', 'name', 'title', 'state',
           'room', 'next_room', 'station', 'lobby', 'note', 'prize_label', 'speaker', 'now_on', 'next_on'}


def code_words(value, key=''):
    """The words of a feed a page would print that are a code name (`battle_royale`)."""
    if isinstance(value, dict):
        return [hit for k, v in value.items() for hit in code_words(v, k)]
    if isinstance(value, list):
        return [hit for v in value for hit in code_words(v, key)]
    if key in PRINTED and isinstance(value, str) and re.fullmatch(r'[a-z0-9]+(_[a-z0-9]+)*', value):
        return [(key, value)]
    return []


class SampleFeedTests(Base):
    maxDiff = None

    def tournament(self):
        t, organiser, regs, groups, knockout = self.cup()
        named(regs)
        t.sponsors.add(*[Sponsors.objects.create(name=n, website='https://vt.example') for n in SPONSORS])
        play_out(groups)
        self.advance(groups, organiser)
        knockout.refresh_from_db()
        self.station(t, 'Station 1', 1)
        self.station(t, 'Station 2', 2)
        semis = list(knockout.matches.filter(round_number=1).order_by('match_number'))
        play(semis[0], 2, 1)
        BracketMatch.objects.filter(pk=semis[1].pk).update(
            status='in_progress', station='Station 1', score_p1=1, score_p2=0, best_of=3)
        BracketMatch.objects.filter(pk=semis[1].pk).update(half_time=[{'game': 1, 'p1': 1, 'p2': 0}])
        final = knockout.matches.get(round_number=2, match_number=1)
        BracketMatch.objects.filter(pk=final.pk).update(station='Station 1',
                                                        half_time=[{'game': 1, 'p1': 1, 'p2': 1}])
        from vent_cards.models import GameCard, Lineup, LineupSlot
        lineup = Lineup.objects.create(tournament=t, user=regs[0].user, formation='4-3-3')
        for i, place in enumerate(('GK', 'LB', 'CB', 'CB', 'RB', 'CM', 'CM', 'CM', 'LW', 'ST', 'RW')):
            card = GameCard.objects.create(
                source='futbin', source_id='sample%d' % i, name=PEOPLE[i].split()[1],
                slug='sample_%d' % i, rating=90 - i, position=place, item_type='gold',
                club='Lagos', nation='Nigeria')
            LineupSlot.objects.create(lineup=lineup, card=card, slot_index=i, position=place)

        session = self.session(t, organiser)
        me = client_for(organiser)
        url = '/tournament/%s/studio/sessions/%s/' % (self.ref(t), session['id'])
        for path, body in ((url + 'clock/', {'action': 'start', 'label': 'Second half'}),
                           (url + 'on-air/', {'match_id': semis[1].id}),
                           ('/tournament/%s/studio/mvp/' % self.ref(t),
                            {'registration_id': regs[0].id, 'note': 'Six goals in three matches'})):
            self.assertEqual(me.post(path, body, format='json').status_code, 200, path)
        playing = self.studio(session)

        # The knockout as it reads once it is over, so a champion has a name.
        play(semis[1], 2, 0)
        play(final, 3, 1)
        play(knockout.matches.get(round_number=2, match_number=2), 2, 0)
        over = self.studio(session)
        out = {k: playing[k] for k in ('match', 'next', 'live', 'clock', 'groups', 'teams', 'lineups',
                                       'sponsors')}
        out.update(last=over['last'], knockout=over['knockout'])
        out['knockout']['stations'] = playing['knockout']['stations']
        for row, prize in zip(out['knockout']['places'], ('300,000', '150,000', '50,000')):
            row.update(prize=prize, prize_label='₦' + prize)

        double, someone, regs = field(8)
        named(regs)
        stage = add_stage(double, 0, 'double_elimination', label='Main bracket')
        draw(stage, someone)
        play_out(stage)
        out['knockout']['lower_rounds'] = self.public(double)['knockout']['lower_rounds']

        royale, someone, regs, stage = br_stage(12, {'lobby_size': 12, 'maps': 3})
        stage.label = 'Finals'
        stage.save(update_fields=['label'])
        named(regs)
        draw(stage, someone)
        for turn, br_map in enumerate(BRMap.objects.filter(lobby__stage=stage).order_by('id')[:2]):
            enter(br_map, {r: ((i + turn * 3) % 12 + 1, (i * 5 + turn) % 9)
                           for i, r in enumerate(regs)}, someone)
        out['battle_royale'] = self.public(royale)['battle_royale']
        return clean(out)

    def event(self):
        from vent_event.models import Event, EventSession, Sponsor
        owner = field(1)[1]
        now = timezone.now().replace(minute=0, second=0, microsecond=0)
        event = Event.objects.create(
            name='Lagos Anime Con', creator=owner, event_type='physical', desc='x', entry_fee=Decimal('0'),
            reg_start_date=now, reg_end_date=now, event_date=now.date(), start_time=time(10, 0),
            end_time=time(18, 0))
        for i, (title, room, who) in enumerate((
                ('Opening panel', 'Main hall', 'Sade Cole'), ('Cosplay judging', 'Studio 2', 'Kofi Mensah'),
                ('Drawing class', 'Room 4', 'Zainab Musa'), ('Closing show', 'Main hall', 'Tunde Bello'))):
            EventSession.objects.create(event=event, title=title, stage=room, description=who,
                                        starts_at=now + timedelta(hours=i), ends_at=now + timedelta(hours=i + 1))
        for name in SPONSORS:
            Sponsor.objects.create(event=event, name=name)
        data = APIClient().get('/event/%s/overlay-feed/' % event.slug).json()['data']
        for i, row in enumerate(data['programme']):         # a day, whatever the hour it was made
            row.update(starts_time='%d:00' % (10 + i), ends_time='%d:00' % (11 + i))
        said = {k: data['event'][k] for k in ('now_on', 'room', 'next_on', 'next_room')}
        return clean({'programme': data['programme'], 'sponsors': data['sponsors'], 'event': said})

    def test_the_sample_is_the_shape_the_feed_sends_today(self):
        made = {'tournament': self.tournament(), 'event': self.event()}
        if os.environ.get('VENT_WRITE_SAMPLE'):
            with open(SAMPLE_FILE, 'w', encoding='utf-8', newline='\n') as f:
                json.dump(made, f, ensure_ascii=False, indent=1, sort_keys=True)
            sample_feed.cache_clear()

        def shape(value):
            if isinstance(value, dict):
                return {k: shape(v) for k, v in value.items()}
            return [shape(value[0])] if isinstance(value, list) and value else None
        kept = {kind: sample_feed(kind) for kind in made}
        self.assertEqual(shape(kept), shape(made), 'write the sample again (see the top of this file)')

    def test_no_printed_word_is_a_code_name(self):
        for kind in ('tournament', 'event'):
            self.assertEqual(code_words(sample_feed(kind)), [], kind)
        self.assertEqual(code_words({'battle_royale': {'stage': 'battle_royale'}}),
                         [('stage', 'battle_royale')])

    def test_every_name_offered_has_something_to_show(self):
        own = ('tournament.', 'event.', 'asset.')       # the show's own words are always real
        data = sample_feed('tournament')
        bare = [n for n in vocabulary.names('tournament')
                if not n.startswith(own) and resolve(n.replace('<n>', '0'), data) is KeyError]
        self.assertEqual(bare, [])
        for entry in vocabulary.lists('tournament'):
            if entry['key'] not in ('assets', 'pictures'):
                self.assertTrue(rows_of(entry['key'].replace('<n>', '0'), data), entry['key'])

    def test_the_editor_gets_it_and_nothing_else_is_there(self):
        for kind in ('tournament', 'event'):
            res = APIClient().get('/tournament/overlay-library/%s/sample-feed/' % kind)
            self.assertEqual((res.status_code, res.json()['data']), (200, sample_feed(kind)))
            self.assertNotIn('://', json.dumps(sample_feed(kind)))
        self.assertEqual(APIClient().get('/tournament/overlay-library/shop/sample-feed/').status_code, 404)
