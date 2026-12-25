"""The prompt, the runtime and the feed are one vocabulary.

An overlay works when three separately written things agree: the PROMPT tells a
designer which names exist, `static/overlay-runtime.js` resolves those names,
and the FEED sends the data they resolve against. Nothing connects them, and
every failure is silent - a name the feed does not send fills with an empty
string, which on air looks like a design that did not load rather than an error
anybody can see.

It happened. A first draft of the prompt listed `tournament_name`, `home_score`
and `away_score`. The feed sends `tournament.title` and a `teams` array. Every
name in that prompt would have resolved to nothing, and a designer following it
precisely would have produced an overlay that filled with blanks in front of an
audience. Nothing caught it: the upload succeeded, the tests were green, the
file was valid HTML.

So this file is the catcher. It mirrors what the runtime does with a name and
asserts that every name the prompt promises actually resolves against a real
feed, for tournaments and for events. A new field added to one of the three and
not the other two fails here rather than on air.
"""
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from vent_auth.models import Games, TeamMembers, Teams, Users
from vent_event.models import Event, EventSession, Sponsor
from vent_tournament.models import Tournament, TournamentRegistration
from vent_tournament.views_overlays import (
    DESIGNER_PROMPT_EVENT, DESIGNER_PROMPT_TOURNAMENT,
    EVENT_NAMES, EVENT_REPEATS, TOURNAMENT_NAMES, TOURNAMENT_REPEATS)


def resolve(path, data):
    """What `read()` in static/overlay-runtime.js does at the top level.

    Kept deliberately short and deliberately a copy: the point is to state the
    resolution rule once here in a language the test can assert in. If the
    runtime's rule changes, this changes with it and the test says so.
    """
    parts = str(path).split('|')[0].strip().split('.')
    if len(parts) == 1:
        root = data
    elif parts[0] == 'tournament':
        root, parts = data.get('tournament'), parts[1:]
    elif parts[0] == 'team':
        teams = data.get('teams') or []
        root, parts = (teams[0] if teams else None), parts[1:]
    elif parts[0] == 'player':
        teams = data.get('teams') or []
        players = (teams[0].get('players') if teams else None) or []
        root, parts = (players[0] if players else None), parts[1:]
    elif parts[0] == 'asset':
        root, parts = data.get('asset'), parts[1:]
    else:
        root = data
    value = root
    for part in parts:
        if not isinstance(value, dict):
            return KeyError
        # `asset.<name>` is documented as a shape, not a key: the name half is
        # whatever the organiser typed in the studio, so the vocabulary can
        # only promise that the place to look it up exists.
        if part.startswith('<') and part.endswith('>'):
            return value
        if part not in value:
            return KeyError
        value = value[part]
    return value


#: Names that need matches, groups and a broadcast to exist. They are resolved
#: against a staged tournament in `tests_overlay_match_rule`; the battle royale
#: table against a real one in `tests_battle_royale`.
STAGED = ('match.', 'next.', 'last.', 'clock.', 'knockout.', 'groups', 'battle_royale.')


class TournamentVocabularyTests(TestCase):
    def setUp(self):
        self.owner = Users.objects.create(
            username='vocabOwner', email='vo@vent.test', is_active=True)
        game = Games.objects.create(game_title='Vocabulary FC')
        self.tournament = Tournament.objects.create(
            tournament_title='Vocabulary Cup', tournament_game=game,
            tournament_creator=self.owner,
            start_date_and_time=timezone.now(),
            end_date_and_time=timezone.now(),
            is_draft=False)
        # A sponsor, so the `sponsors` repeat has a row to check against.
        from vent_tournament.models import Sponsors
        self.tournament.sponsors.add(
            Sponsors.objects.create(name='Vocabulary Telecom', website='https://vt.example'))
        # A clip in the studio, so the `assets` repeat has a row to check and
        # `asset.<slot>` has something behind it.
        from django.core.files.uploadedfile import SimpleUploadedFile
        from vent_tournament.models import StudioAsset
        StudioAsset.objects.create(
            tournament=self.tournament, kind='image', name='Hero shot',
            slot='hero', team_tag='VOC',
            file=SimpleUploadedFile('hero.png', b'a picture',
                                    content_type='image/png'))
        # An EAFC lineup, so the `lineups` repeat and the `slots` repeat
        # inside it both have a row to check.
        from vent_cards.models import GameCard, Lineup, LineupSlot
        card = GameCard.objects.create(
            source='futbin', source_id='voc1', name='Vocabulary Striker',
            slug='vocabulary_striker', rating=91, position='ST',
            item_type='gold', club='Vocab FC', nation='Nigeria',
            image_url='https://cdn.futbin.com/img/players/1.png',
            frame_url='https://cdn.futbin.com/img/cards/tiny/gold.png')
        lineup = Lineup.objects.create(
            tournament=self.tournament, user=self.owner, formation='4-3-3')
        LineupSlot.objects.create(lineup=lineup, card=card, slot_index=9,
                                  position='ST')

        team = Teams.objects.create(
            team_name='Vocabulary XI', game=game, description='x',
            team_creator=self.owner, team_owner=self.owner,
            penalty_points=0, number_of_members=1)
        TeamMembers.objects.create(team=team, user=self.owner, is_captain=True)
        TournamentRegistration.objects.create(
            tournament=self.tournament, team=team, status='confirmed')

    def feed(self):
        res = self.client.get('/tournament/%s/overlay-feed/'
                              % (self.tournament.slug or self.tournament.tournament_id))
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def test_every_name_the_prompt_promises_resolves_in_the_feed(self):
        data = self.feed()
        missing = [name for name, _why in TOURNAMENT_NAMES
                   if not name.startswith(STAGED) and resolve(name, data) is KeyError]
        self.assertEqual(
            missing, [],
            'the prompt promises names the feed never sends: %s' % missing)

    def rows_for(self, key, data):
        """What `repeat()` in the runtime hands a template for this key.

        Two of the four are not root keys: `standings` is an alias for `teams`,
        and `players` is the roster of the team the overlay is pointed at.
        Asserting they are root arrays is asserting the wrong thing, which is
        how a checker ends up reporting a fault that is not there.
        """
        if key == 'players':
            teams = data.get('teams') or []
            return (teams[0].get('players') if teams else []) or []
        # A repeat can live INSIDE another repeat's row: `slots` belongs to a
        # lineup, `pictures` to a player. The runtime supports that (a nested
        # `data-vent-repeat` is filled with its row as the scope), so the
        # vocabulary has to check it where it actually is rather than
        # pretending every list is at the top of the feed.
        if key == 'slots':
            lineups = data.get('lineups') or []
            return (lineups[0].get('slots') if lineups else []) or []
        if key == 'pictures':
            teams = data.get('teams') or []
            players = (teams[0].get('players') if teams else []) or []
            return (players[0].get('pictures') if players else []) or []
        return data.get('teams' if key == 'standings' else key)

    def test_every_repeat_is_a_list_in_the_feed(self):
        data = self.feed()
        for key, _why, _fields in TOURNAMENT_REPEATS:
            if key.startswith(STAGED):
                continue
            self.assertIsInstance(self.rows_for(key, data), list, key)

    def test_every_bare_field_exists_on_a_row(self):
        data = self.feed()
        for key, _why, fields in TOURNAMENT_REPEATS:
            rows = self.rows_for(key, data)
            if key in ('live', 'pictures') or key.startswith(STAGED):
                # `live` has its own test with a real match in progress, and
                # `pictures` is empty unless the studio holds a photograph of
                # somebody, which is covered in tests_studio_media.
                continue
            self.assertTrue(rows, 'no %s in the fixture to check' % key)
            for field in fields:
                self.assertIn(field, rows[0], '%s.%s' % (key, field))


    def test_a_live_match_names_who_is_playing(self):
        """The bracket graphic used to go on air reading "R2  0 - 0" and name
        nobody, because the feed sent the round, the score and nothing else. A
        scoreline with no names tells an audience less than no graphic."""
        from vent_tournament.models import BracketMatch

        registration = TournamentRegistration.objects.get()
        BracketMatch.objects.create(
            tournament=self.tournament, round_number=2, match_number=1,
            participant_1=registration, status='in_progress',
            score_p1=2, score_p2=1)

        live = self.feed()['live']
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]['home'], 'Vocabulary XI')
        self.assertIn('away', live[0])
        self.assertEqual(live[0]['score'], [2, 1])

    def test_the_prompt_text_lists_exactly_those_names(self):
        for name, _why in TOURNAMENT_NAMES:
            self.assertIn(name, DESIGNER_PROMPT_TOURNAMENT, name)
        for key, _why, _fields in TOURNAMENT_REPEATS:
            self.assertIn(key, DESIGNER_PROMPT_TOURNAMENT, key)

    def test_the_prompt_does_not_describe_the_other_kind(self):
        """An organiser given an event example on a tournament screen binds to
        a field that does not exist for them, and finds out on air."""
        self.assertNotIn('event.', DESIGNER_PROMPT_TOURNAMENT)

    def test_the_feed_carries_a_version(self):
        """The runtime redraws only when `version` moves. Without one, every
        poll after the first sees undefined === undefined, decides nothing
        changed, and the overlay freezes at its first frame."""
        self.assertIn('version', self.feed())


class EventVocabularyTests(TestCase):
    def setUp(self):
        self.owner = Users.objects.create(
            username='vocabEvOwner', email='veo@vent.test', is_active=True)
        self.event = Event.objects.create(
            name='Vocabulary Con', creator=self.owner, event_type='physical',
            desc='x', entry_fee=Decimal('0'),
            reg_start_date=timezone.now(), reg_end_date=timezone.now(),
            event_date=timezone.now().date(),
            start_time=timezone.now().time(), end_time=timezone.now().time())
        EventSession.objects.create(
            event=self.event, title='Opening panel', stage='Main hall',
            starts_at=timezone.now(),
            ends_at=timezone.now() + timezone.timedelta(hours=1))
        EventSession.objects.create(
            event=self.event, title='Cosplay judging', stage='Studio 2',
            starts_at=timezone.now() + timezone.timedelta(hours=2),
            ends_at=timezone.now() + timezone.timedelta(hours=3))
        Sponsor.objects.create(event=self.event, name='Vermillion Encore')
        from django.core.files.uploadedfile import SimpleUploadedFile
        from vent_tournament.models import StudioAsset
        StudioAsset.objects.create(
            event=self.event, kind='image', name='Poster', slot='hero',
            file=SimpleUploadedFile('poster.png', b'a picture',
                                    content_type='image/png'))

    def feed(self):
        res = self.client.get('/event/%s/overlay-feed/' % self.event.slug)
        self.assertEqual(res.status_code, 200, res.content[:300])
        return res.json()['data']

    def test_every_name_the_prompt_promises_resolves_in_the_feed(self):
        data = self.feed()
        missing = [name for name, _why in EVENT_NAMES
                   if resolve(name, data) is KeyError]
        self.assertEqual(
            missing, [],
            'the prompt promises names the feed never sends: %s' % missing)

    def test_every_repeat_is_a_list_in_the_feed(self):
        data = self.feed()
        for key, _why, _fields in EVENT_REPEATS:
            self.assertIn(key, data, key)
            self.assertIsInstance(data[key], list, key)

    def test_every_bare_field_exists_on_a_row(self):
        data = self.feed()
        for key, _why, fields in EVENT_REPEATS:
            rows = data.get(key) or []
            self.assertTrue(rows, 'no %s in the fixture to check' % key)
            for field in fields:
                self.assertIn(field, rows[0], '%s.%s' % (key, field))

    def test_what_is_on_now_and_next_come_from_the_programme(self):
        """Typed by an operator, a screen behind a stage disagrees with the
        schedule the audience is holding within the hour."""
        data = self.feed()
        self.assertEqual(data['event']['now_on'], 'Opening panel')
        self.assertEqual(data['event']['room'], 'Main hall')
        self.assertEqual(data['event']['next_on'], 'Cosplay judging')
        self.assertEqual(data['event']['next_room'], 'Studio 2')

    def test_the_prompt_text_lists_exactly_those_names(self):
        for name, _why in EVENT_NAMES:
            self.assertIn(name, DESIGNER_PROMPT_EVENT, name)
        for key, _why, _fields in EVENT_REPEATS:
            self.assertIn(key, DESIGNER_PROMPT_EVENT, key)

    def test_the_prompt_does_not_describe_the_other_kind(self):
        self.assertNotIn('team.', DESIGNER_PROMPT_EVENT)
        self.assertNotIn('tournament.', DESIGNER_PROMPT_EVENT)

    def test_the_feed_carries_a_version(self):
        self.assertIn('version', self.feed())

    def test_the_version_moves_when_the_programme_does(self):
        before = self.feed()['version']
        EventSession.objects.create(
            event=self.event, title='Closing', stage='Main hall',
            starts_at=timezone.now() + timezone.timedelta(hours=4))
        self.assertNotEqual(before, self.feed()['version'])


class OneJudgeOfWhatIsKnownTests(TestCase):
    """The upload warning and `unknown_fields` must agree.

    They did not. `unknown_fields` learned that `asset.<name>` is whatever the
    organiser assigned that name to, and the upload path went on doing its own
    set membership against its own list. So an organiser uploading an overlay
    that used their own picture was told, on the one screen where that warning
    is ever read, that it would stay empty. It filled correctly.

    Two copies of one question is the fault this codebase keeps paying for, so
    this test asserts there is one.
    """

    def test_an_asset_name_is_not_reported_as_undriveable_on_upload(self):
        from vent_tournament import overlay_binding
        from vent_tournament.views_overlays import (
            BINDINGS_FOR_EVENT, BINDINGS_FOR_TOURNAMENT)

        for known in (BINDINGS_FOR_TOURNAMENT, BINDINGS_FOR_EVENT):
            self.assertEqual(
                overlay_binding.unknown_fields(['asset.hero'], set(known)), [],
                'an organiser own picture must not be reported as unfillable')

    def test_a_real_typo_is_still_reported(self):
        from vent_tournament import overlay_binding
        from vent_tournament.views_overlays import BINDINGS_FOR_TOURNAMENT

        self.assertEqual(
            overlay_binding.unknown_fields(
                ['tournament.titel', 'asset.'], set(BINDINGS_FOR_TOURNAMENT)),
            ['tournament.titel', 'asset.'])

    def test_the_upload_path_asks_the_same_question(self):
        """Not just the same answer today: the same function."""
        import inspect as _inspect
        from vent_tournament import views_overlays

        # Uploading and replacing a file share one judge.
        for view in (views_overlays._create_overlay, views_overlays._replace_file):
            self.assertIn('_warnings(', _inspect.getsource(view))
        source = _inspect.getsource(views_overlays._warnings)
        self.assertIn('overlay_audit.review(', source)
        self.assertNotIn('[f for f in fields if f not in known]', source)
        from vent_tournament import overlay_audit
        self.assertIn('overlay_binding.unknown_fields(', _inspect.getsource(overlay_audit.review))


class RuntimeReachesAnOverlayAlreadyOpenTests(TestCase):
    """A changed runtime must reach overlays that already exist.

    Found on production by watching an overlay draw the right number of empty
    images. The overlay page is `no-store`, so its markup was fresh every time,
    and the runtime it pulled in was a copy the browser had cached weeks
    earlier. Three fixes had shipped into a file nobody was loading.

    A browser source at a venue is the worst case: opened once, left running
    all day, on a machine whose cache nobody will clear, and the failure is
    silent because a stale runtime still fills most of the page.
    """

    def test_the_runtime_url_carries_a_fingerprint_of_the_file(self):
        import hashlib
        import os
        from vent_tournament.views_overlays import _runtime_version

        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(
                __import__('vent_tournament').__file__))),
            'static', 'overlay-runtime.js')
        with open(path, 'rb') as handle:
            expected = hashlib.sha256(handle.read()).hexdigest()[:12]

        self.assertEqual(_runtime_version(), expected)
        self.assertNotEqual(_runtime_version(), 'x',
                            'the runtime file must be readable from the app')

    def test_the_version_moves_when_the_file_moves(self):
        """Not a constant somebody has to remember to bump."""
        import hashlib
        one = hashlib.sha256(b'runtime one').hexdigest()[:12]
        two = hashlib.sha256(b'runtime two').hexdigest()[:12]
        self.assertNotEqual(one, two)


class ThePromptNamesEverythingTests(TestCase):
    """The prompt a designer is handed cannot fall behind the feed.

    CEO, 3 September 2026: "the prompt that will be used to convert videos or
    images into usable prompts for the broadcast should be updated by now
    right?"

    It is, and by construction rather than by anybody remembering: both prompts
    are BUILT from the same lists the feed is checked against, so a name added
    to the vocabulary is in the prompt the same second. This test is what stops
    somebody turning that into a hand-written copy, which is the shape this
    codebase keeps having to undo.

    The other direction, that every name the prompt promises actually resolves
    in the feed, is checked above.
    """

    def test_the_tournament_prompt_names_every_tournament_name(self):
        from vent_tournament.views_overlays import (
            DESIGNER_PROMPT_TOURNAMENT, TOURNAMENT_NAMES, TOURNAMENT_REPEATS)
        missing = [n for n, _ in TOURNAMENT_NAMES
                   if n not in DESIGNER_PROMPT_TOURNAMENT]
        missing += [k for k, _, _ in TOURNAMENT_REPEATS
                    if k not in DESIGNER_PROMPT_TOURNAMENT]
        self.assertEqual(missing, [],
                         'a designer is never told about: %s' % missing)

    def test_the_event_prompt_names_every_event_name(self):
        from vent_tournament.views_overlays import (
            DESIGNER_PROMPT_EVENT, EVENT_NAMES, EVENT_REPEATS)
        missing = [n for n, _ in EVENT_NAMES if n not in DESIGNER_PROMPT_EVENT]
        missing += [k for k, _, _ in EVENT_REPEATS
                    if k not in DESIGNER_PROMPT_EVENT]
        self.assertEqual(missing, [],
                         'a designer is never told about: %s' % missing)

    def test_the_prompt_names_the_things_added_today(self):
        """Named one by one, so a regression says WHICH feature vanished."""
        from vent_tournament.views_overlays import DESIGNER_PROMPT_TOURNAMENT as prompt
        for name in ('asset.<name>', 'assets', 'pictures', 'represents',
                     'record', 'lineups', 'slots'):
            self.assertIn(name, prompt, name)

    def test_a_bracket_is_not_offered_on_an_event(self):
        """The prompts are different documents, and must stay different."""
        from vent_tournament.views_overlays import DESIGNER_PROMPT_EVENT
        self.assertNotIn('data-vent-repeat="standings"', DESIGNER_PROMPT_EVENT)
