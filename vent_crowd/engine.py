"""How a crowd game is played. Every change to a game goes through here.

The server owns the clock: an answer counts by when it arrives. The right
answer leaves the server only once its step has been shown (`public_game`).
"""
import random
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Q, Sum
from django.utils import timezone

from . import kinds
from .kinds import CrowdError
from .models import (CrowdAnswer, CrowdGame, CrowdPlayer, CrowdSeat, CrowdShow,
                     secret_hash)

#: Phones are told of a step this long before it opens, so they start together.
LEAD = timedelta(seconds=3)
#: An answer sent in time may still be travelling when the step closes.
GRACE = timedelta(milliseconds=700)
#: More than a thumb can do; anything above it is a script.
MAX_TAPS_A_SECOND = 15
RIGHT_POINTS, SPEED_POINTS = 500, 500
#: Higher or lower pays by the run of right calls, up to five in a row.
RUN_POINTS, LONGEST_RUN = 200, 5
#: Somebody who has not tapped for this long is standing still.
STILL = timedelta(seconds=2)
#: How many pullers a side, and runners, the stream shows.
PULLERS, RUNNERS = 5, 6
#: A level shoot-out goes on two kicks at a time, for at most this many more.
EXTRA_KICKS = 10
LEFT, MIDDLE, RIGHT = 0, 1, 2
HIGHER, LOWER = 0, 1

_picker = random.SystemRandom()


def phase_of(game, now=None):
    """waiting, ready, open, closed, revealed or done."""
    if game.stage != CrowdGame.STEP:
        return game.stage
    now = now or timezone.now()
    if now < game.opens_at:
        return 'ready'
    return 'open' if now <= game.closes_at else 'closed'


def join(show, nickname, *, team=None, user=None, ticket=None):
    """Put somebody in the show. Returns (player, secret); the secret is given once."""
    if show.status != CrowdShow.LIVE:
        raise CrowdError('This show is not open.', 'CROWD_NOT_LIVE', 409)
    if show.access == CrowdShow.ACCOUNT and user is None:
        raise CrowdError('Sign in to play this one.', 'CROWD_NEEDS_ACCOUNT', 403)
    if show.access == CrowdShow.TICKET and ticket is None:
        raise CrowdError('Only ticket holders can play this one.', 'CROWD_NEEDS_TICKET', 403)
    name = ' '.join(str(nickname or '').split())
    if not 2 <= len(name) <= 20 or not name.isprintable():
        raise CrowdError('Choose a name of 2 to 20 characters.', 'CROWD_NICKNAME')
    taken = show.players.filter(
        Q(nickname_key=name.casefold()[:20])
        | (Q(user=user) if user else Q(pk__in=[]))
        | (Q(ticket=ticket) if ticket else Q(pk__in=[])))
    for row in taken:
        if (user and row.user_id == user.pk) or (ticket and row.ticket_id == ticket.pk):
            raise CrowdError('You are already in this show.', 'CROWD_ALREADY_IN', 409)
        raise CrowdError('Somebody has that name. Try another.', 'CROWD_NAME_TAKEN', 409)
    secret = secrets.token_urlsafe(24)
    try:
        with transaction.atomic():
            # One join at a time, so two people cannot take the same number or
            # both be sent to the side that was short by one.
            CrowdShow.objects.select_for_update().get(pk=show.pk)
            last = show.players.order_by('-number').values_list('number', flat=True).first()
            player = CrowdPlayer.objects.create(
                number=(last or 0) + 1, show=show, nickname=name, team=_side_for(show, team), user=user, ticket=ticket,
                secret_hash=secret_hash(secret))
    except IntegrityError:
        raise CrowdError('Somebody has that name. Try another.', 'CROWD_NAME_TAKEN', 409) from None
    return player, secret


def side_sizes(show):
    sizes = [0] * len(show.teams)
    for row in (show.players.filter(removed_at__isnull=True, team__isnull=False)
                .values('team').annotate(n=Count('id'))):
        if row['team'] < len(sizes):
            sizes[row['team']] = row['n']
    return sizes


def _a_side(show, team):
    if isinstance(team, bool) or not isinstance(team, int) or not 0 <= team < len(show.teams):
        raise CrowdError('Pick a side first.', 'CROWD_PICK_TEAM')
    return team


def _side_for(show, wanted):
    """The side somebody joining goes to, by the organiser's rule."""
    if not show.teams or show.grouping == CrowdShow.PLACED:
        return None
    sizes = side_sizes(show)
    if show.grouping == CrowdShow.RANDOM:
        return _picker.choice([i for i, n in enumerate(sizes) if n == min(sizes)])
    side = _a_side(show, wanted)
    if sizes[side] - min(sizes) >= max(3, sum(sizes) // 10):
        raise CrowdError('That side is full for now. Take another.', 'CROWD_SIDE_FULL', 409)
    return side


def place(show, player, team):
    """The host puts somebody on a side, whatever the rule for joining is."""
    if show.games.filter(stage__in=(CrowdGame.STEP, CrowdGame.REVEALED)).exists():
        raise CrowdError('Wait until this game ends.', 'CROWD_OTHER_RUNNING', 409)
    player.team = _a_side(show, team)
    player.save(update_fields=['team', 'nickname_key'])
    return player


def _place_the_rest(show):
    """Nobody is left without a side when a team game starts."""
    waiting = list(show.players.filter(team__isnull=True, removed_at__isnull=True))
    sizes = side_sizes(show)
    _picker.shuffle(waiting)
    for player in waiting:
        player.team = sizes.index(min(sizes))
        sizes[player.team] += 1
    CrowdPlayer.objects.bulk_update(waiting, ['team'], batch_size=500)


def player_for(show, secret):
    if not secret:
        return None
    return show.players.filter(secret_hash=secret_hash(secret), removed_at__isnull=True).first()


def _locked(game):
    row = CrowdGame.objects.select_for_update().select_related('show').get(pk=game.pk)
    if row.show.status != CrowdShow.LIVE:
        raise CrowdError('This show is not open.', 'CROWD_NOT_LIVE', 409)
    return row


def steps_in(game):
    if game.kind == 'penalty':
        kicks, total = game.hidden.get('kicks', []), game.config['kicks']
        while len(kicks) >= total and total < game.config['kicks'] + EXTRA_KICKS \
                and len(set(goals(kicks[:total]))) == 1:
            total += 2
        return total
    if game.kind == 'higher_lower':
        return game.config['cards']
    return len(game.config['questions']) if kinds.get(game.kind)['asks'] else 1


def choices(game):
    """How many answers the current round has."""
    if game.kind == 'penalty':
        return 3
    if game.kind == 'higher_lower':
        return 2
    return len(game.config['questions'][game.step - 1]['options'])


# ---- higher or lower ------------------------------------------------------------

def _deal(count):
    """`count` cards off one shuffled pack, no two neighbours of the same rank, so
    every call has a right answer."""
    while True:
        pack = [{'r': r, 's': s} for r in range(2, 15) for s in 'SHDC']
        _picker.shuffle(pack)
        dealt = [pack.pop()]
        while len(dealt) < count:
            at = next((i for i, c in enumerate(pack) if c['r'] != dealt[-1]['r']), None)
            if at is None:
                break
            dealt.append(pack.pop(at))
        else:
            return dealt


def _call(game, step):
    deck = game.hidden['deck']
    return HIGHER if deck[step]['r'] > deck[step - 1]['r'] else LOWER


def _run_before(game, player, step):
    right = set(game.answers.filter(player=player, correct=True, step__lt=step)
                .values_list('step', flat=True))
    run = 0
    while step - 1 - run in right:
        run += 1
    return run


# ---- the shoot-out --------------------------------------------------------------

def shooter(step):
    """Which side kicks: they take turns, the first side first."""
    return (step - 1) % 2


def goals(kicks):
    return [sum(1 for k in kicks if k['side'] == side and k['goal']) for side in (0, 1)]


def _take_kick(game):
    """The ball goes where most shooters aimed and the keeper where most of the
    other side dived. A tie, or nobody answering, is settled by chance."""
    side, votes = shooter(game.step), [[0, 0, 0], [0, 0, 0]]
    for row in (game.answers.filter(step=game.step).values('player__team', 'value')
                .annotate(n=Count('id'))):
        votes[0 if row['player__team'] == side else 1][row['value']] += row['n']
    shot, dive = (_picker.choice([i for i, n in enumerate(v) if n == max(v)]) for v in votes)
    kick = {'side': side, 'aim': votes[0], 'dives': votes[1], 'shot': shot, 'dive': dive,
            'goal': shot != dive}
    game.hidden = dict(game.hidden, kicks=game.hidden.get('kicks', []) + [kick])
    game.save(update_fields=['hidden', 'updated_at'])
    answers = game.answers.filter(step=game.step)
    right = (answers.filter(player__team=side).exclude(value=dive)
             | answers.filter(player__team=1 - side, value=shot))
    ids = list(right.values_list('player_id', flat=True))
    answers.filter(player_id__in=ids).update(correct=True, points=RIGHT_POINTS)
    game.seats.filter(player_id__in=ids).update(points=F('points') + RIGHT_POINTS)


def _alive(game):
    return game.seats.filter(out_step__isnull=True, player__removed_at__isnull=True)


def open_step(game, now=None):
    """Start the game, or go to its next question."""
    now = now or timezone.now()
    with transaction.atomic():
        game = _locked(game)
        kind = kinds.get(game.kind)
        if game.stage == CrowdGame.DONE:
            raise CrowdError('This game has finished.', 'CROWD_GAME_DONE', 409)
        if game.stage == CrowdGame.STEP:
            raise CrowdError('Finish this step first.', 'CROWD_STEP_RUNNING', 409)
        if game.step >= steps_in(game):
            raise CrowdError('There are no more questions.', 'CROWD_NO_MORE', 409)
        if kind.get('teams') and len(game.show.teams) != 2:
            raise CrowdError('This game needs two sides.', 'CROWD_TWO_TEAMS', 409)
        if game.show.games.filter(stage__in=(CrowdGame.STEP, CrowdGame.REVEALED)
                                  ).exclude(pk=game.pk).exists():
            raise CrowdError('Another game is still running.', 'CROWD_OTHER_RUNNING', 409)
        if game.kind == 'wheel':
            return _spin(game, now)
        if kind.get('teams') and not game.step:
            _place_the_rest(game.show)
        if game.kind == 'higher_lower' and not game.step:
            game.hidden = {'deck': _deal(game.config['cards'] + 1)}
        if game.kind == 'last_standing' and game.step:
            _settle_outs(game)
        game.step += 1
        game.stage = CrowdGame.STEP
        game.opens_at = now + LEAD
        game.closes_at = (game.opens_at + timedelta(seconds=game.config['seconds'])
                          + timedelta(milliseconds=game.show.delay_ms))
        game.save()
        return game


def _spin(game, now):
    source = game.config['source']
    if source == 'players':
        entries = [p.shown_name for p in game.show.players.filter(removed_at__isnull=True)
                   .select_related('show')]
    elif source == 'teams':
        entries = list(game.show.teams)
    else:
        entries = list(game.config['entries'])
    picks = game.config['picks']
    if len(entries) < picks or not entries:
        raise CrowdError('There are not enough names to pick from.', 'CROWD_WHEEL_SHORT', 409)
    chosen = _picker.sample(range(len(entries)), picks)
    game.step, game.stage, game.opens_at = 1, CrowdGame.DONE, now
    game.result = {'entries': entries, 'picked': chosen,
                   'winners': [entries[i] for i in chosen]}
    game.save()
    return game


def answer(game, player, step, value, now=None):
    """Take one answer. Sending a second one for the same step is refused."""
    now = now or timezone.now()
    if player.removed_at or player.show_id != game.show_id:
        raise CrowdError('You are not in this show.', 'CROWD_NOT_IN', 403)
    if not kinds.get(game.kind)['asks'] or game.stage != CrowdGame.STEP or step != game.step:
        raise CrowdError('That question has closed.', 'CROWD_CLOSED', 409)
    if now < game.opens_at:
        raise CrowdError('Wait for the question to open.', 'CROWD_TOO_EARLY', 409)
    if now > game.closes_at + GRACE:
        raise CrowdError('Time is up.', 'CROWD_CLOSED', 409)
    if isinstance(value, bool) or not isinstance(value, int) \
            or not 0 <= value < choices(game):
        raise CrowdError('Pick one of the answers.', 'CROWD_ANSWER')
    if game.kind == 'last_standing' and step > 1 \
            and not _alive(game).filter(player=player).exists():
        raise CrowdError('You are out of this one. Watch the rest and play the next.',
                         'CROWD_OUT', 409)
    window = (game.closes_at - game.opens_at).total_seconds()
    took = max(0.0, (now - game.opens_at).total_seconds())
    points, right = 0, False
    if game.kind == 'higher_lower':
        right = value == _call(game, step)
        if right:
            points = RUN_POINTS * min(LONGEST_RUN, 1 + _run_before(game, player, step))
    elif game.kind == 'penalty':
        if player.team not in (0, 1):
            raise CrowdError('Pick a side first.', 'CROWD_PICK_TEAM')
        # Right or wrong depends on everybody, so it is worked out when it is shown.
    else:
        right = value == game.config['questions'][step - 1]['answer']
        if right:
            points = RIGHT_POINTS + round(SPEED_POINTS * max(0.0, 1 - took / window))
    try:
        with transaction.atomic():
            row = CrowdAnswer.objects.create(
                game=game, player=player, step=step, value=value,
                took_ms=int(took * 1000), correct=right, points=points)
            seat, _ = CrowdSeat.objects.get_or_create(game=game, player=player)
            if points:
                CrowdSeat.objects.filter(pk=seat.pk).update(points=F('points') + points)
    except IntegrityError:
        raise CrowdError('You have answered this one.', 'CROWD_ANSWERED', 409) from None
    return row


def _settle_outs(game):
    """Who the current step knocked out. Safe to run again: an answer that
    landed as the step closed is counted the second time."""
    step = game.step
    standing = game.seats.filter(Q(out_step__isnull=True) | Q(out_step=step),
                                 player__removed_at__isnull=True)
    standing.filter(out_step=step).update(out_step=None)
    right = set(game.answers.filter(step=step, correct=True).values_list('player_id', flat=True))
    ids = set(standing.values_list('player_id', flat=True))
    # When everybody left misses, nobody goes out: a game needs a winner.
    if ids & right:
        game.seats.filter(player_id__in=ids - right).update(out_step=step)


def reveal(game, now=None):
    """Show the answer. Pressed early, it closes the step first."""
    now = now or timezone.now()
    with transaction.atomic():
        game = _locked(game)
        if not kinds.get(game.kind)['asks'] or game.stage != CrowdGame.STEP:
            raise CrowdError('There is no question open.', 'CROWD_NOTHING_OPEN', 409)
        game.closes_at = min(game.closes_at, max(now, game.opens_at))
        game.stage = CrowdGame.REVEALED
        game.save()
        if game.kind == 'last_standing':
            _settle_outs(game)
        elif game.kind == 'penalty':
            _take_kick(game)
        return game


def taps(game, player, count, now=None):
    """The player's running total. It only goes up, so a repeat costs nothing."""
    now = now or timezone.now()
    if player.removed_at or player.show_id != game.show_id:
        raise CrowdError('You are not in this show.', 'CROWD_NOT_IN', 403)
    if not kinds.get(game.kind).get('taps') or game.stage != CrowdGame.STEP \
            or not game.opens_at <= now <= game.closes_at + GRACE:
        raise CrowdError('That has not started, or it is over.', 'CROWD_CLOSED', 409)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise CrowdError('That count cannot be read.', 'CROWD_NUMBER')
    ran = (min(now, game.closes_at) - game.opens_at).total_seconds()
    count = min(count, int((ran + 1) * MAX_TAPS_A_SECOND))
    goal = game.config.get('goal')
    if goal:
        count = min(count, goal)
    seat, _ = CrowdSeat.objects.get_or_create(game=game, player=player)
    if count <= seat.taps:
        return seat.taps
    since = max(0.25, (now - (seat.tapped_at or game.opens_at)).total_seconds())
    change = {'taps': count, 'tapped_at': now,
              'tap_rate': round(min(MAX_TAPS_A_SECOND, (count - seat.taps) / since), 2)}
    if count == goal:
        change['home_at'] = now
    if CrowdSeat.objects.filter(pk=seat.pk, taps__lt=count).update(**change) and count == goal:
        # Somebody is over the line: the race stops for everybody.
        CrowdGame.objects.filter(pk=game.pk, closes_at__gt=now).update(closes_at=now)
    return count


def _going(seat, now):
    return seat.tap_rate if seat.tapped_at and now - seat.tapped_at < STILL else 0


def _tappers(game, now, team=None):
    """Everybody tapping, hardest first. Level counts keep the order they got there."""
    seats = game.seats.filter(player__removed_at__isnull=True)
    if team is not None:
        seats = seats.filter(player__team=team)
    seats = seats.select_related('player').order_by(
        F('home_at').asc(nulls_last=True), '-taps', 'tapped_at', 'player_id')
    for seat in seats:
        seat.player.show = game.show
    return [{'player': s.player.public_id, 'name': s.player.shown_name, 'taps': s.taps,
             'rate': _going(s, now)} for s in seats]


def _least(game, rows, shown):
    return rows[-1] if game.show.show_last and len(rows) > shown else None


def live(game, now=None):
    """What the stream moves by while a game is open (inbox 773): who is ahead, who
    is behind and how hard each is going. Never what anybody answered."""
    now = now or timezone.now()
    if game.kind == 'tug_of_war':
        sides = []
        for i, name in enumerate(game.show.teams[:2]):
            rows = _tappers(game, now, i)
            people = game.show.players.filter(team=i, removed_at__isnull=True).count()
            sides.append({'name': name, 'players': people,
                          'rate': round(sum(r['rate'] for r in rows) / people, 1) if people else 0,
                          'top': rows[:PULLERS], 'least': _least(game, rows, PULLERS)})
        return {'sides': sides}
    if game.kind == 'sprint':
        rows = _tappers(game, now)
        return {'goal': game.config['goal'], 'players': len(rows), 'top': rows[:RUNNERS],
                'least': _least(game, rows, RUNNERS)}
    if kinds.get(game.kind)['asks']:
        rows = game.answers.filter(step=game.step, player__removed_at__isnull=True)
        last = rows.select_related('player__show').order_by('-id').first()
        return {'answered': rows.count(),
                'players': (_alive(game).count() if game.kind == 'last_standing' and game.step > 1
                            else game.show.players.filter(removed_at__isnull=True).count()),
                'latest': last.player.shown_name if last else None}
    return None


def rope(game):
    """Each side's pull per person, and where the rope is from -100 to 100.
    Per person, so the side with more phones does not win by turning up."""
    sides = []
    for team in (0, 1):
        people = game.show.players.filter(team=team, removed_at__isnull=True).count()
        total = game.seats.filter(player__team=team, player__removed_at__isnull=True
                                  ).aggregate(n=Sum('taps'))['n'] or 0
        sides.append({'players': people, 'pull': round(total / people, 2) if people else 0})
    left, right = sides[0]['pull'], sides[1]['pull']
    place = round(100 * (right - left) / (left + right)) if left + right else 0
    return {'sides': sides, 'place': place}


def standings(game, limit=10):
    rows = game.seats.filter(player__removed_at__isnull=True).select_related('player__show')
    if game.kind == 'last_standing':
        rows = rows.order_by(F('out_step').desc(nulls_first=True), '-points', 'player_id')
    elif game.kind == 'sprint':
        rows = rows.order_by(F('home_at').asc(nulls_last=True), '-taps', 'tapped_at', 'player_id')
    else:
        rows = rows.order_by('-points', 'player_id')
    return [{'player': s.player.public_id, 'name': s.player.shown_name, 'team': s.player.team,
             'points': s.taps if game.kind == 'sprint' else s.points, 'out': s.out_step is not None}
            for s in rows[:limit]]


def team_scores(game):
    """Average points for each side, over everybody who played this game."""
    got = {r['player__team']: r for r in game.seats
           .filter(player__removed_at__isnull=True).values('player__team')
           .annotate(points=Avg('points'), people=Count('id'))}
    return [{'name': name, 'points': round(got[i]['points']) if i in got else 0,
             'players': got[i]['people'] if i in got else 0}
            for i, name in enumerate(game.show.teams)]


def finish(game, now=None):
    """End the game and keep its result. Ending a finished game changes nothing."""
    now = now or timezone.now()
    with transaction.atomic():
        game = _locked(game)
        if game.stage == CrowdGame.DONE:
            return game
        if game.stage == CrowdGame.WAITING:
            raise CrowdError('This game has not started.', 'CROWD_NOT_STARTED', 409)
        if game.stage == CrowdGame.STEP and kinds.get(game.kind)['asks']:
            raise CrowdError('Show the answer first.', 'CROWD_STEP_RUNNING', 409)
        if game.kind == 'tug_of_war':
            pull = rope(game)
            winner = None if pull['place'] == 0 else int(pull['place'] > 0)
            game.result = dict(pull, winner=winner,
                               winner_name=None if winner is None else game.show.teams[winner])
        else:
            if game.kind == 'last_standing':
                _settle_outs(game)
            game.result = {'standings': standings(game, 50), 'teams': team_scores(game)}
            if game.kind == 'penalty':
                score = goals(game.hidden.get('kicks', []))
                winner = None if score[0] == score[1] else int(score[1] > score[0])
                game.result.update(goals=score, winner=winner, winner_name=None
                                   if winner is None else game.show.teams[winner])
        game.closes_at = min(game.closes_at, now)
        game.stage = CrowdGame.DONE
        game.save()
        return game


def _public_round(game, out, shown):
    """The round being played. What is right is added only once it has been shown."""
    if game.kind == 'penalty':
        kicks = game.hidden.get('kicks', [])
        taken = kicks[:game.step] if shown else kicks[:game.step - 1]
        out['kick'] = {'side': shooter(game.step), 'goals': goals(taken),
                       'before': goals(kicks[:game.step - 1]),
                       'result': taken[-1] if shown else None}
    elif game.kind == 'higher_lower':
        deck = game.hidden['deck']
        out['cards'] = {'seen': deck[:game.step - 1], 'card': deck[game.step - 1],
                        'next': deck[game.step] if shown else None,
                        'answer': _call(game, game.step) if shown else None}
    else:
        question = game.config['questions'][game.step - 1]
        out['question'] = {'text': question['text'], 'options': question['options']}
        if shown:
            out['question']['answer'] = question['answer']


def public_game(game, now=None):
    """What anybody may see of a game: phones, the stream and the host alike."""
    now = now or timezone.now()
    phase = phase_of(game, now)
    out = {'kind': game.kind, 'title': game.title or kinds.get(game.kind)['name'],
           'phase': phase, 'step': game.step, 'steps': steps_in(game),
           'opens_at': game.opens_at, 'closes_at': game.closes_at, 'question': None,
           'rope': None, 'kick': None, 'cards': None, 'live': None, 'standings': [],
           'teams': [], 'result': None}
    if phase == 'waiting':
        return out
    if kinds.get(game.kind)['asks']:
        shown = game.stage in (CrowdGame.REVEALED, CrowdGame.DONE)
        _public_round(game, out, shown)
        if shown:
            counts = dict(game.answers.filter(step=game.step).values_list('value')
                          .annotate(n=Count('id')).values_list('value', 'n'))
            out['counts'] = [counts.get(i, 0) for i in range(choices(game))]
            out['standings'] = standings(game)
            out['teams'] = team_scores(game)
        if game.kind == 'last_standing':
            out['left'] = _alive(game).count()
    elif game.kind == 'tug_of_war':
        out['rope'] = rope(game)
    if phase != 'done':
        out['live'] = live(game, now)
    if phase == 'done':
        out['result'] = game.result
    return out
