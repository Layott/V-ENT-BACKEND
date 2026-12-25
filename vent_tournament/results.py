"""Whether a result is a result, and who won it. One answer for every door.

Three doors record a match: the player who confirms the opponent's score, the
organiser or scorekeeper, and an admin overriding. Each had its own idea:

  * confirming refused ANY level score, so a group-stage football draw, which
    is the most ordinary result in the game, could not be confirmed at all
  * the organiser's door and the admin's both demanded a winner, so a draw
    could not be recorded there either
  * the admin's door took any registration id as the winner, including one
    from a different match

So the decision lives here and the doors call it. It reads how the match is
played (fixed on the match when it was drawn, see `stage_settings`) and says:
the winner, or a draw, or a refusal carrying a code and the field it is about.

A level score in a knockout needs a decider. In football that is a penalty
shoot-out, recorded as its own score beside the goals, because "2-2, won 4-3 on
penalties" is two facts and writing 3-2 would be a lie about the goals.
"""
import json
from dataclasses import dataclass


class ResultError(ValueError):
    def __init__(self, code, field=None, message=None, **extra):
        super().__init__(code)
        self.code = code
        self.field = field
        self.message = message
        self.extra = extra


@dataclass
class Decision:
    winner: object            # a TournamentRegistration, or None for a draw
    score_p1: int
    score_p2: int
    penalties_p1: object      # int or None
    penalties_p2: object
    games: list


def _count(value, field):
    if value in (None, ''):
        raise ResultError('SCORE_REQUIRED', field)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ResultError('NOT_A_NUMBER', field)
    if number < 0:
        raise ResultError('NEGATIVE_SCORE', field)
    if number > 999:
        raise ResultError('OUT_OF_RANGE', field)
    return number


def draw_allowed(match):
    """Whether this match may end level.

    Fixed on the match when it was drawn. A match drawn before that column
    existed carries False, so a table format is read from the tournament: a
    round robin has always allowed a draw in principle, and only the door
    refused it.
    """
    if match.draw_allowed:
        return True
    if match.stage_id is None:
        from .services.bracket import decided_by_table, normalize_bracket_type
        return decided_by_table(normalize_bracket_type(match.tournament.bracket_type))
    return False


def _clean_games(raw, best_of, legs):
    """Per-game or per-leg scores, or [] when only the headline was sent."""
    if raw in (None, '', []):
        return []
    if isinstance(raw, str):
        # A result sent with a picture is a form, and a form holds only text.
        try:
            raw = json.loads(raw[:4000])
        except ValueError:
            raise ResultError('NOT_A_LIST', 'games')
        if raw == []:
            return []
    if not isinstance(raw, list):
        raise ResultError('NOT_A_LIST', 'games')
    ceiling = max(best_of or 1, legs or 1)
    if len(raw) > ceiling:
        raise ResultError('TOO_MANY_GAMES', 'games')
    out = []
    for index, game in enumerate(raw):
        if not isinstance(game, dict):
            raise ResultError('NOT_A_GAME', 'games')
        out.append({
            'p1': _count(game.get('p1'), 'games.%s.p1' % index),
            'p2': _count(game.get('p2'), 'games.%s.p2' % index),
        })
    return out


def decide(match, score_p1, score_p2, *, penalties_p1=None, penalties_p2=None,
           games=None, winner_id=None):
    """Check a proposed result for `match` and return the Decision.

    `winner_id` is only for the one case nothing on the scoreboard can settle:
    a knockout the organiser has set to 'winner_named' (a coin toss, a golden
    goal the game does not record). Anywhere else it must agree with the
    score, and it must be one of the two sides.
    """
    from . import stage_settings

    if neither_recorded(match):
        # A result over it would leave the walkovers it caused standing.
        raise ResultError('NEITHER_RECORDED', message=(
            'This match is recorded as neither side turned up. Take that off first.'))
    if match.participant_1_id is None or match.participant_2_id is None:
        raise ResultError('PARTICIPANTS_NOT_SET')

    s1 = _count(score_p1, 'score_p1')
    s2 = _count(score_p2, 'score_p2')
    legs = getattr(match, 'legs', 1) or 1
    best_of = getattr(match, 'best_of', 1) or 1
    game_rows = _clean_games(games, best_of, legs)

    # When the games were sent, the headline must be what they add up to:
    # games won in a best-of series, goals on aggregate over two legs.
    if game_rows:
        if legs > 1 or best_of == 1:
            sum1 = sum(g['p1'] for g in game_rows)
            sum2 = sum(g['p2'] for g in game_rows)
        else:
            sum1 = sum(1 for g in game_rows if g['p1'] > g['p2'])
            sum2 = sum(1 for g in game_rows if g['p2'] > g['p1'])
        if (sum1, sum2) != (s1, s2):
            raise ResultError('GAMES_DO_NOT_ADD_UP', 'games')

    # A two-game match holds two games: 2-0, 1-1, 1-0 with a draw in the
    # other. Three games won in it is a typing mistake, and it was accepted
    # (found on the walk, 27 September 2026).
    if best_of == 2 and legs == 1 and s1 + s2 > 2:
        raise ResultError('SERIES_OVER_ITS_LENGTH', 'score_p1')

    # A best-of series (not a two-game group match, which may end 1-1) cannot
    # go past the number of wins that ends it.
    if best_of > 2 and legs == 1:
        needed = best_of // 2 + 1
        if s1 > needed or s2 > needed or (s1 == needed and s2 == needed):
            raise ResultError('SERIES_OVER_ITS_LENGTH', 'score_p1')
        if max(s1, s2) < needed and not draw_allowed(match):
            raise ResultError('SERIES_NOT_FINISHED', 'score_p1')

    has_pens = penalties_p1 not in (None, '') or penalties_p2 not in (None, '')
    p1 = p2 = None
    if has_pens:
        p1 = _count(penalties_p1, 'penalties_p1')
        p2 = _count(penalties_p2, 'penalties_p2')

    winner = None
    if s1 != s2:
        if has_pens:
            # Penalties only settle a level match. A shoot-out beside a score
            # that already had a winner is a typing mistake, not a result.
            raise ResultError('PENALTIES_ONLY_WHEN_LEVEL', 'penalties_p1')
        winner = match.participant_1 if s1 > s2 else match.participant_2
    else:
        rule = stage_settings.of_match(match).get('draws')
        if draw_allowed(match) and not has_pens:
            winner = None
        elif has_pens:
            if p1 == p2:
                raise ResultError('PENALTIES_LEVEL', 'penalties_p1')
            winner = match.participant_1 if p1 > p2 else match.participant_2
        elif rule == 'winner_named' and winner_id:
            winner = None   # decided below from winner_id
        else:
            raise ResultError('LEVEL_NEEDS_A_DECIDER', 'penalties_p1')

    if winner_id not in (None, ''):
        try:
            wanted = int(winner_id)
        except (TypeError, ValueError):
            raise ResultError('NOT_A_NUMBER', 'winner_registration_id')
        if wanted not in (match.participant_1_id, match.participant_2_id):
            raise ResultError('WINNER_NOT_IN_MATCH', 'winner_registration_id')
        named = match.participant_1 if wanted == match.participant_1_id else match.participant_2
        if winner is None and s1 == s2 and not has_pens:
            if draw_allowed(match):
                # A draw with a winner named is the organiser contradicting
                # the score. Say so rather than pick one.
                raise ResultError('WINNER_ON_A_DRAW', 'winner_registration_id')
            winner = named
        elif winner is not None and winner.id != wanted:
            raise ResultError('WINNER_DISAGREES_WITH_SCORE', 'winner_registration_id')

    if below_half_time(match.half_time, game_rows, s1, s2, legs, best_of):
        raise ResultError('BELOW_HALF_TIME', 'score_p1', message=(
            'The full-time score cannot be lower than the half-time score.'))

    _still_free_to_change(match, winner)

    return Decision(winner=winner, score_p1=s1, score_p2=s2,
                    penalties_p1=p1, penalties_p2=p2, games=game_rows)


PLAYED_STATUSES = ('completed', 'walkover_p1', 'walkover_p2', 'in_progress',
                   'pending_opponent_confirm', 'disputed')


def _still_free_to_change(match, winner):
    """Refuse changing a finished result that something later was built on.

    Found on the second bracket walk, 28 September 2026: a round-one result
    changed after the final was played put the new winner into a semi-final
    the old winner had already won, and left the old winner recorded as that
    semi's winner. A Swiss result changed after the next round was paired
    from it did the same to the pairing. The organiser corrects the later
    match first, then this one; nothing is rewritten underneath a result
    somebody has already played.

    A new result for an unfinished match, or a corrected score that keeps
    the same outcome, is always free.
    """
    if match.status not in ('completed', 'walkover_p1', 'walkover_p2'):
        return
    from . import bracket_edit, stage_settings
    from .models import BracketMatch
    # After the tournament has ended a result can still change (inbox 521),
    # unless prizes have been paid on the old places.
    bracket_edit.results_editable(match.tournament, error=ResultError)
    stage = match.stage if match.stage_id else None
    # A closed stage that sent nobody on (the last stage of a finished
    # tournament) can still change: its final places follow (`apply`).
    closed = stage is not None and stage.status == 'complete' and bracket_edit.sent_on(stage)
    new_winner_id = winner.id if winner is not None else None
    def refuse_closed():
        code, message, data = bracket_edit.closed_stage(stage)
        raise ResultError(code, message=message, **data)

    if (match.winner_id or None) == new_winner_id:
        # A corrected score, same outcome. Harmless in a knockout; in a table
        # the goals ARE the standings, and a closed stage's table has been
        # read and its qualifiers or final places set from it.
        if closed and (stage_settings.is_table(stage.format)
                       or stage.format in ('swiss', 'gsl', 'bracket_groups')):
            refuse_closed()
        return
    # Through the walkovers too: a match settled by one passed the old winner on.
    if bracket_edit.built_on(match, lock=False):
        raise ResultError('NEXT_MATCH_ALREADY_PLAYED')
    if (stage is not None and stage.format == 'swiss'
            and stage.matches.filter(round_number__gt=match.round_number).exists()):
        raise ResultError('NEXT_ROUND_ALREADY_DRAWN')
    if stage is not None and stage.format == 'custom_bracket':
        from . import match_slots
        if match_slots.repechage_built_on(match):
            # A repechage seat was filled from this result and played (P3 W2b).
            raise ResultError('NEXT_MATCH_ALREADY_PLAYED')
    if (stage is not None and (stage.settings or {}).get('reseed')
            and stage.matches.filter(round_number=match.round_number + 1, slots__kind='reseed',
                                     status__in=PLAYED_STATUSES).exists()):
        # A reseeded round is paired from the whole round before (P3 W1).
        raise ResultError('NEXT_MATCH_ALREADY_PLAYED')
    if closed:
        refuse_closed()


# ---------------------------------------------------------------------------
# Half time (inbox 653)
#
# A second report with its own period on the same MatchScore, confirmed like a
# full-time one (by the opponent, or by the same timer), and held on the match
# in `half_time`. It never ends a match, moves nobody on and counts in no
# table: tables read the full-time score and nothing reads this one.
# ---------------------------------------------------------------------------

def half_time_on(match):
    """Whether half-time scores are kept on this match: a football game, with
    the organiser's option on, and not a team tie (its score is the sum of its
    seats, so a half time of the whole means nothing). Every door and every
    screen asks this."""
    from vent_auth.game_modes import is_football
    from . import options as tournament_options
    tournament = match.tournament
    if match.fixtures.exists():
        return False
    if not tournament_options.clean(tournament.options)['half_time_scores']:
        return False
    game = getattr(tournament, 'tournament_game', None)
    return is_football(getattr(game, 'game_title', ''))


def require_half_time(match):
    if not half_time_on(match):
        raise ResultError('HALF_TIME_OFF', message='Half-time scores are not kept here.')


def games_of(match):
    """How many games or legs the match has, each with its own half time."""
    return max(getattr(match, 'legs', 1) or 1, getattr(match, 'best_of', 1) or 1)


def _game(match, value):
    if value in (None, ''):
        return 1
    number = _count(value, 'game')
    if not 1 <= number <= games_of(match):
        raise ResultError('GAME_OUT_OF_RANGE', 'game',
                          message='This match has no such game.')
    return number


def below_half_time(half, games, s1, s2, legs, best_of):
    """Whether a full-time score (the headline and its games) is lower than the
    half time already recorded, for either side. A best-of series sent without
    its games has only games won in the headline, so nothing to compare."""
    half = half or []
    if not half:
        return False
    if games:
        return any(row['game'] <= len(games)
                   and (games[row['game'] - 1]['p1'] < row['p1']
                        or games[row['game'] - 1]['p2'] < row['p2']) for row in half)
    if (best_of or 1) > 1 and (legs or 1) == 1:
        return False
    return (s1 < sum(row['p1'] for row in half)
            or s2 < sum(row['p2'] for row in half))


def _full_score(match):
    """(games, s1, s2) of the full-time score on the match, or None while
    there is none to hold a half time under."""
    if match.status in ('completed', 'pending_opponent_confirm'):
        return match.games or [], match.score_p1, match.score_p2
    if match.status == 'disputed':
        # Only a disputed REPORT has a score to hold it under.
        report = (match.score_submissions
                  .filter(period='full', confirmed=False, superseded_by__isnull=True)
                  .order_by('-submitted_at', '-id').first())
        if report is not None:
            return report.games or [], report.score_p1, report.score_p2
    return None


def _fits_full(match, half):
    full = _full_score(match)
    if full is not None and below_half_time(half, *full, match.legs, match.best_of):
        raise ResultError('HALF_ABOVE_FULL_TIME', 'score_p1', message=(
            'The half-time score cannot be higher than the full-time score.'))


def _with(half, game, p1, p2):
    rows = [row for row in (half or []) if row['game'] != game]
    rows.append({'game': game, 'p1': p1, 'p2': p2})
    return sorted(rows, key=lambda row: row['game'])


def _playing(match, fields):
    """An agreed half time means the match is under way: its check-in is over."""
    if match.status == 'scheduled':
        match.status = 'in_progress'
        match.check_in_deadline = None
        fields += ['status', 'check_in_deadline']


def pending_half_reports(match):
    """Half-time reports still waiting, newest first."""
    return (match.score_submissions
            .filter(period='half', confirmed=False, rejected=False, superseded_by__isnull=True)
            .order_by('-submitted_at', '-id'))


def disputed_half(match, report):
    return match.disputes.filter(status__in=OPEN_DISPUTE, period='half',
                                 report__game=report.game).exists()


def report_half(match, user, score_p1, score_p2, game=None, evidence_url=''):
    """A side's half-time report, waiting for the other side."""
    from django.db import transaction
    from .models import MatchScore

    require_half_time(match)
    if match.participant_1_id is None or match.participant_2_id is None:
        raise ResultError('PARTICIPANTS_NOT_SET')
    if match.status == 'pending_opponent_confirm':
        raise ResultError('FULL_TIME_ALREADY_REPORTED', message=(
            'The full-time score has already been sent.'))
    if match.status not in ('scheduled', 'in_progress'):
        raise ResultError('STATE_CONFLICT', message='This match is not open.')
    number = _game(match, game)
    s1, s2 = _count(score_p1, 'score_p1'), _count(score_p2, 'score_p2')
    if any(row['game'] == number for row in (match.half_time or [])):
        raise ResultError('HALF_TIME_ALREADY_SET', message=(
            'Half time is already agreed. Ask the organiser to change it.'))
    with transaction.atomic():
        locked = type(match).objects.select_for_update().get(pk=match.pk)
        if locked.disputes.filter(status__in=OPEN_DISPUTE, period='half',
                                  report__game=number).exists():
            raise ResultError('HALF_TIME_DISPUTED', message=(
                'The organiser is deciding the half-time score.'))
        report = MatchScore.objects.create(
            match=locked, submitted_by=user, score_p1=s1, score_p2=s2,
            period='half', game=number, evidence_url=evidence_url)
        (pending_half_reports(locked).filter(game=number)
            .exclude(pk=report.pk).update(superseded_by=report))
    return report


def confirm_half(match, report, *, confirmed_by=None, automatic=False, ruling=False):
    """Agree a half-time report: the opponent's agreement and the timer both.
    A `ruling` on one reported earlier stands even once the setting is off."""
    from django.db import transaction
    from django.utils import timezone
    from .models import BracketEdit

    with transaction.atomic():
        locked = type(match).objects.select_for_update().get(pk=match.pk)
        if not ruling:
            require_half_time(locked)
        report = _still_waiting(locked, report)
        if locked.status in ('bye', 'cancelled', 'walkover_p1', 'walkover_p2') \
                or locked.forfeit_reason:
            raise ResultError('STATE_CONFLICT', message='This match is not open.')
        half = _with(locked.half_time, report.game, report.score_p1, report.score_p2)
        _fits_full(locked, half)
        locked.half_time = half
        fields = ['half_time']
        _playing(locked, fields)
        locked.save(update_fields=fields)
        report.confirmed = True
        report.confirmed_by = confirmed_by
        report.confirmed_at = timezone.now()
        report.save(update_fields=['confirmed', 'confirmed_by', 'confirmed_at'])
        if automatic:
            from . import options as tournament_options
            BracketEdit.objects.create(
                tournament=locked.tournament, stage=locked.stage if locked.stage_id else None,
                user=None, kind='auto_confirm',
                detail={'match': locked.id, 'submission': report.id, 'period': 'half',
                        'minutes': tournament_options.auto_confirm_window(locked)})
    return locked


def _still_waiting(locked, report):
    """The report read again under the match's lock: between the first read
    and here the organiser may have written over it, or somebody disputed it."""
    current = pending_half_reports(locked).filter(pk=report.pk).first()
    if current is None or disputed_half(locked, current):
        raise ResultError('STATE_CONFLICT', message='That half-time score is no longer waiting.')
    return current


def reject_half(match, report, user, description):
    """The other side says a half-time report is wrong: a dispute that names
    it and stops nothing else."""
    from django.db import transaction
    from .models import TournamentDispute

    with transaction.atomic():
        locked = type(match).objects.select_for_update().get(pk=match.pk)
        report = _still_waiting(locked, report)
        return TournamentDispute.objects.create(
            tournament=locked.tournament, match=locked, raised_by=user,
            description=description[:500], period='half', report=report,
            evidence=[report.evidence_url] if report.evidence_url else [], status='open')


def ever_disputed(match, report):
    """A report somebody said was wrong never confirms on its own, even once
    its dispute is closed."""
    return match.disputes.filter(report=report).exists()


def half_time_shown(match):
    """The one half time a stream may print: the game being played, or the
    last one played when none is on. None when there is none, and when it is
    not known which game of several is on."""
    half = {row['game']: row for row in (match.half_time or [])}
    if not half:
        return None
    count = games_of(match)
    if count == 1:
        return half.get(1)
    entered = len(match.games or [])
    if match.status in ('scheduled', 'in_progress', 'disputed'):
        # A half time of the last game says it is that one being played.
        return half.get(entered + 1) if entered else half.get(count)
    if not entered:
        # A series' headline is games won; two legs were both played.
        entered = (match.score_p1 + match.score_p2) if (match.best_of or 1) > 1 else count
    return half.get(entered)


def half_text(half):
    """'1-0' or '1-0, 0-2', '' when there is none."""
    return ', '.join('%s-%s' % (row['p1'], row['p2']) for row in (half or []))


def check_live_score(match, score_p1, score_p2):
    """A running score may not drop below the half time already agreed."""
    if below_half_time(match.half_time, [], score_p1, score_p2, match.legs, match.best_of):
        raise ResultError('BELOW_HALF_TIME', 'score_p1', message=(
            'The score cannot be lower than the half-time score.'))


def disputed_figures(dispute):
    """{game, p1, p2} of the report a dispute is about, or None."""
    report = dispute.report
    if report is None and dispute.period == 'full' and dispute.match is not None:
        report = (dispute.match.score_submissions
                  .filter(period='full', superseded_by__isnull=True)
                  .order_by('-submitted_at', '-id').first())
    if report is None:
        return None
    return {'game': report.game, 'p1': report.score_p1, 'p2': report.score_p2}


def gating_disputes(disputes):
    """The open disputes that hold something up. Only full-time ones: a
    half-time dispute stops nothing. Every gate calls this."""
    return disputes.filter(status__in=OPEN_DISPUTE, period='full')


def clean_half_times(match, raw):
    """The organiser's list, [{"game": 1, "p1": 1, "p2": 0}], checked."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw[:4000])
        except ValueError:
            raise ResultError('NOT_A_LIST', 'half_time')
    if not isinstance(raw, list):
        raise ResultError('NOT_A_LIST', 'half_time')
    if len(raw) > games_of(match):
        raise ResultError('TOO_MANY_GAMES', 'half_time')
    out = {}
    for row in raw:
        if not isinstance(row, dict):
            raise ResultError('NOT_A_GAME', 'half_time')
        number = _game(match, row.get('game'))
        out[number] = {'game': number, 'p1': _count(row.get('p1'), 'half_time'),
                       'p2': _count(row.get('p2'), 'half_time')}
    return [out[number] for number in sorted(out)]


def set_half_times(match, raw, user, *, beside_result=False):
    """Whoever records results writes the half time on a locked match: the
    whole list, [] taking it off. The list is the answer for every game, so it
    throws out every half-time report still waiting and closes every half-time
    dispute. With `beside_result` the full-time score is being written in the
    same press, so `decide` compares the two."""
    from django.utils import timezone

    half = clean_half_times(match, raw)
    if only_reads(match, user) and match.disputes.filter(
            status__in=OPEN_DISPUTE, period='half').exists():
        raise ResultError('OWN_DISPUTE', message=(
            'You play in this match, so somebody else has to settle it.'))
    if half:
        # One already on the match may be corrected with the option since off.
        if not match.half_time:
            require_half_time(match)
        if match.participant_1_id is None or match.participant_2_id is None:
            raise ResultError('PARTICIPANTS_NOT_SET')
    if match.status in ('bye', 'cancelled', 'walkover_p1', 'walkover_p2') and half:
        raise ResultError('STATE_CONFLICT', message='This match was not played.')
    if not beside_result:
        _fits_full(match, half)
    match.half_time = half or None
    fields = ['half_time']
    if half and not beside_result:
        _playing(match, fields)
    match.save(update_fields=fields)

    now = timezone.now()
    settled = list(match.disputes.filter(status__in=OPEN_DISPUTE, period='half'))
    pending_half_reports(match).update(rejected=True)
    if settled:
        note = 'Settled by the half-time score %s recorded.' % user.username
        match.disputes.filter(pk__in=[d.pk for d in settled]).update(
            status='resolved', resolved_at=now, resolution_note=note)
        announce_ruling(match, settled, 'upheld', user, note)
    return match


def _settle_half_disputes(match, recorded_by, now):
    """A recorded full-time result closes the half-time disputes on its match.
    A report that cannot stand beside the result is thrown out; one that can is
    kept, and never confirms on its own (`ever_disputed`)."""
    gone = []
    for dispute in match.disputes.filter(status__in=OPEN_DISPUTE, period='half').select_related('report'):
        report = dispute.report
        fits = report is not None and not match.forfeit_reason and match.status == 'completed' \
            and not below_half_time(
                _with(match.half_time, report.game, report.score_p1, report.score_p2),
                match.games or [], match.score_p1, match.score_p2, match.legs, match.best_of)
        dispute.status = 'resolved'
        dispute.resolved_at = now
        dispute.resolution_note = 'Closed by the full-time result.'
        dispute.save(update_fields=['status', 'resolved_at', 'resolution_note'])
        if report is not None and not fits:
            report.rejected = True
            report.save(update_fields=['rejected'])
            gone.append(dispute)
    if gone:
        announce_ruling(match, gone, 'upheld', recorded_by, 'Closed by the full-time result.')


def _rule_on_half(match, dispute, status, user):
    """Thrown out, the report stands as the half time. Upheld, it goes."""
    report = dispute.report
    if report is None or report.superseded_by_id or report.confirmed or report.rejected:
        return
    if status == 'dismissed':
        # One that cannot stand is said to the person ruling, not thrown out
        # against their ruling.
        confirm_half(match, report, confirmed_by=user, ruling=True)
        return
    report.rejected = True
    report.save(update_fields=['rejected'])


# ---------------------------------------------------------------------------
# Who records a result
# ---------------------------------------------------------------------------

def players_report(tournament):
    """Whether the two sides report and confirm results themselves. Every door
    and every screen asks this: the report and confirm endpoints, the next
    actions and the match detail."""
    return tournament.score_confirmation_mode != 'organizer_only'


def screenshot_required(tournament):
    """The tournament's mode, or the `require_screenshot` option the wizard
    saves, which nothing read before 27 September 2026."""
    if tournament.score_confirmation_mode == 'screenshot_required':
        return True
    from . import options as tournament_options
    return bool(tournament_options.clean(tournament.options).get('require_screenshot'))


# ---------------------------------------------------------------------------
# Neither side turned up
# ---------------------------------------------------------------------------

#: `BracketMatch.forfeit_reason` of a match neither side came to. The match is
#: a 'bye' with no winner: nobody goes through, and whoever was waiting for
#: its winner gets a walkover.
BOTH_NO_SHOW = 'both_no_show'


def neither_recorded(match):
    return match.status == 'bye' and match.forfeit_reason == BOTH_NO_SHOW


def recorded(match):
    """Whether somebody's result or decision stands on `match`. A walkover the
    bracket settled by itself is not one: it is undone with what caused it."""
    from .match_slots import PLAYED
    return match.status in PLAYED or neither_recorded(match)


def _by_table(match):
    from . import stage_settings
    from .services.bracket import decided_by_table, normalize_bracket_type
    if match.stage_id:
        return stage_settings.is_table(match.stage.format) or match.stage.format == 'swiss'
    key = normalize_bracket_type(match.tournament.bracket_type)
    return decided_by_table(key) or key == 'swiss'


def decides_first(match):
    """Whether winning `match` is winning first place: the final (the last
    stepladder or page playoff match, a custom bracket's deciding match), or a
    grand final that only its own replay can come after."""
    from .services import advance
    if _by_table(match):
        return False
    if match.is_final or match.winner_place == 1:
        return True
    if match.bracket_side != 'grand_final' or not match.winner_to_match_id:
        return False
    after = match.winner_to_match
    return (after.bracket_side == 'grand_final' and advance._is_replay(match, after)
            and decides_first(after))


def reaches_from_neither(matches):
    """Ids of the matches somebody "neither" emptied: the neither matches and
    everything their winner and loser would have gone on into."""
    by_id = {m.id: m for m in matches}
    queue = [m for m in matches if neither_recorded(m)]
    out = {m.id for m in queue}
    while queue:
        here = queue.pop()
        for target in (here.winner_to_match_id, here.loser_to_match_id):
            if target in by_id and target not in out:
                out.add(target)
                queue.append(by_id[target])
    return out


def never_came(matches):
    """Registration ids of the sides of a knockout's neither matches: they
    finish with no place. A table counts such a match for nobody instead."""
    return {pid for m in matches if neither_recorded(m) and not _by_table(m)
            for pid in (m.participant_1_id, m.participant_2_id) if pid}


def only_reads(match, user):
    """Whether `user` plays for a side of `match` and does not own the
    tournament: they never settle that side's dispute, captain or not. Running
    it for an organisation is not enough, whoever in it is playing."""
    from .access import may_own
    return match.side_of(user) is not None and not may_own(user, match.tournament)


def neither_refusal(match, now=None):
    """(code, sentence) when "neither turned up" cannot be recorded on `match`,
    else None."""
    from django.utils import timezone
    from . import bracket_edit, stage_engine

    lifecycle = bracket_edit.lifecycle_refusal(match.tournament)
    if lifecycle:
        return lifecycle, bracket_edit.SENTENCES[lifecycle]
    if match.status != 'scheduled':
        return 'MATCH_NOT_OPEN', 'This match already has a result or one is waiting.'
    if not (match.participant_1_id and match.participant_2_id):
        return 'SIDES_NOT_KNOWN', 'Both sides must be known first.'
    if decides_first(match):
        return ('NEITHER_ON_FINAL',
                'This match decides first place, and nobody can be placed by a match nobody '
                'played. Record who won, or disqualify a side.')
    fmt = match.stage.format if match.stage_id else match.tournament.bracket_type
    from .services.bracket import normalize_bracket_type
    if normalize_bracket_type(fmt) == 'winner_stays_on':
        return ('NEITHER_NOT_FOR_THIS_FORMAT',
                'Winner stays on needs a winner to go on. Record who stays.')
    now = now or timezone.now()
    if match.check_in_deadline and match.check_in_deadline > now:
        return 'CHECK_IN_STILL_OPEN', 'Check-in is still open. Wait for it to close.'
    if stage_engine.on_time(match, 1) or stage_engine.on_time(match, 2):
        return ('SIDE_CHECKED_IN',
                'One side checked in. Record the result for the side that turned up.')
    return None


def record_neither(match, user):
    """Close a locked match neither side came to, without inventing a score."""
    from django.utils import timezone

    refusal = neither_refusal(match)
    if refusal:
        raise ResultError(refusal[0], message=refusal[1])
    now = timezone.now()
    match.status = 'bye'
    match.winner = None
    match.forfeit_reason = BOTH_NO_SHOW
    match.completed_at = now
    match.recorded_by = user
    match.recorded_at = now
    # Saving to a terminal status fires the cascade.
    match.save(update_fields=['status', 'winner', 'forfeit_reason', 'completed_at',
                              'recorded_by', 'recorded_at'])
    _settle_open_disputes(match, user, now)
    return match


# ---------------------------------------------------------------------------
# Disputes
# ---------------------------------------------------------------------------

OPEN_DISPUTE = ('open', 'under_review')
RULINGS = {'upheld': 'resolved', 'dismissed': 'dismissed'}


def _safe_link(value):
    from django.conf import settings
    return isinstance(value, str) and value.startswith(
        ('http://', 'https://', settings.MEDIA_URL))


def dispute_row(dispute):
    """One dispute as the people who may read it see it: the organiser's side
    and the two sides of the match. The door decides who that is."""
    match = dispute.match
    return {
        'dispute_id': dispute.id,
        'status': dispute.status,
        # 'half' is a dispute about a half-time report (inbox 653).
        'period': dispute.period,
        'raised_by': dispute.raised_by.username,
        'side': match.side_of(dispute.raised_by) if match is not None else None,
        'description': dispute.description,
        'evidence': [v for v in (dispute.evidence or []) if _safe_link(v)],
        'created_at': dispute.created_at,
        'resolution_note': dispute.resolution_note,
        'resolved_at': dispute.resolved_at,
    }


def rule_on_dispute(dispute, status, note, user):
    """Close a dispute ('resolved' upholds it, 'dismissed' throws it out) and
    move a match it was holding. A match that is 'disputed' and has no other
    open dispute goes on: thrown out, the reported score stands; upheld, or
    with no report to stand, it goes back to be played or entered again. A
    completed match keeps its result: correcting it is the result door.

    ResultError DISPUTE_SETTLED when somebody else settled it first."""
    from django.db import transaction
    from django.utils import timezone
    from . import bracket_edit
    from .models import BracketMatch

    with transaction.atomic():
        # Read again under a lock: two people ruling at once settle it once.
        held = type(dispute).objects.select_for_update().get(pk=dispute.pk)
        if held.status not in OPEN_DISPUTE:
            raise ResultError('DISPUTE_SETTLED', message='This dispute is already settled.')
        dispute.status = status
        dispute.resolution_note = note
        dispute.resolved_at = timezone.now()
        dispute.save(update_fields=['status', 'resolution_note', 'resolved_at'])
        if dispute.match_id is None:
            return dispute
        match = BracketMatch.objects.select_for_update().get(pk=dispute.match_id)
        # Said only once nothing can refuse the ruling: an email or a Discord
        # message cannot be rolled back.
        def announce():
            announce_ruling(match, [dispute], 'upheld' if status == 'resolved' else 'dismissed',
                            user, note)
        if dispute.period == 'half':
            _rule_on_half(match, dispute, status, user)
            announce()
            return dispute
        if match.status != 'disputed' or match.disputes.filter(
                status__in=OPEN_DISPUTE, period='full').exists():
            announce()
            return dispute
        submission = (match.score_submissions
                      .filter(confirmed=False, superseded_by__isnull=True, period='full')
                      .order_by('-submitted_at').first())
        # A report under the agreed half time is said to the person ruling,
        # never answered by wiping the result they are upholding.
        if status == 'dismissed' and submission is not None and below_half_time(
                match.half_time, submission.games or [], submission.score_p1,
                submission.score_p2, match.legs, match.best_of):
            raise ResultError('BELOW_HALF_TIME', 'score_p1', message=(
                'The reported score is lower than the half-time score. '
                'Correct the half time, then rule again.'))
        announce()
        if status == 'dismissed' and submission is not None:
            try:
                decision = decide(
                    match, submission.score_p1, submission.score_p2,
                    penalties_p1=submission.penalties_p1,
                    penalties_p2=submission.penalties_p2, games=submission.games)
            except ResultError:
                pass                       # the report cannot stand: play it again
            else:
                apply(match, decision, recorded_by=user)
                submission.confirmed = True
                submission.confirmed_by = user
                submission.confirmed_at = timezone.now()
                submission.save(update_fields=['confirmed', 'confirmed_by', 'confirmed_at'])
                return dispute
        if status == 'dismissed' and submission is None:
            # Thrown out with nothing reported: the match stands as it was, its
            # check-ins, its deadline and its live score with it. Clearing them
            # let the side that never came dispute its way out of the forfeit.
            match.status = 'in_progress' if match.score_p1 or match.score_p2 else 'scheduled'
            match.save(update_fields=['status'])
            return dispute
        try:
            bracket_edit.reopen(match, user)
        except bracket_edit.EditError:
            # Something is built on it: it stays for the result door.
            pass
    return dispute


def announce_ruling(match, disputes, ruling, user, note=''):
    """Tell both sides how a dispute on their match ended, and keep in the
    bracket's history who ruled. Every way of ruling calls it."""
    from vent_auth.views_notifications import create_notification
    from .models import BracketEdit

    BracketEdit.objects.create(
        tournament=match.tournament, stage=match.stage if match.stage_id else None,
        user=user, kind='dispute',
        detail={'match': match.id, 'ruling': ruling, 'disputes': [d.id for d in disputes],
                'note': note or ''})
    raisers = {d.raised_by_id for d in disputes}
    people = set(raisers)
    for side in (match.participant_1, match.participant_2):
        person = side.acting_user if side is not None else None
        if person is not None:
            people.add(person.user_id)
    people.discard(getattr(user, 'user_id', None))
    for person in sorted(people):
        create_notification(
            person, 'dispute',
            ('Your dispute was %s' if person in raisers
             else 'A dispute on your match was %s') % ruling,
            body=match.tournament.tournament_title, link='/disputes',
            metadata={'dispute_id': disputes[0].id, 'match_id': match.id})


def standing_against(match, decision, half_before=None):
    """The result already on `match` when `decision` says something else, else
    None: what somebody about to write over it has to be shown first."""
    if match.status != 'completed':
        return None
    winner = decision.winner.id if decision.winner is not None else None
    now = (match.score_p1, match.score_p2, match.penalties_p1, match.penalties_p2,
           match.winner_id, match.games or [])
    # A half time somebody already recorded is part of the result too.
    other_half = bool(half_before) and (match.half_time or []) != half_before
    if not other_half and now == (decision.score_p1, decision.score_p2, decision.penalties_p1,
                                  decision.penalties_p2, winner, decision.games or []):
        return None
    from .match_shape import names
    return {
        'result': describe(match),
        'score': [match.score_p1, match.score_p2],
        'penalties': [match.penalties_p1, match.penalties_p2],
        'winner': names(match.winner)[0] if match.winner_id else '',
        'half_time': half_before or [],
        # Nobody running it entered it: the two sides agreed it.
        'by_players': match.recorded_by_id is None,
    }


def apply(match, decision, *, recorded_by=None, forfeit_reason=''):
    """Write a Decision onto a (locked) match and save it.

    Saving to a terminal status fires the advance cascade.
    """
    from django.utils import timezone

    now = timezone.now()
    was_finished = match.tournament.completed_at is not None
    was_open = _open_ids(match.tournament) if was_finished else set()
    new_winner = decision.winner.id if decision.winner is not None else None
    if match.winner_id and match.winner_id != new_winner:
        # The old winner comes back out of everything after this match, the
        # walkovers too; saving sends the new one on.
        from . import bracket_edit
        bracket_edit.withdraw(match)
    match.score_p1 = decision.score_p1
    match.score_p2 = decision.score_p2
    match.penalties_p1 = decision.penalties_p1
    match.penalties_p2 = decision.penalties_p2
    match.games = decision.games
    match.winner = decision.winner
    match.status = 'completed'
    match.completed_at = now
    match.forfeit_reason = forfeit_reason or ''
    fields = ['score_p1', 'score_p2', 'penalties_p1', 'penalties_p2', 'games',
              'winner', 'status', 'completed_at', 'forfeit_reason']
    if forfeit_reason:
        # A match given away has no half time: the score is the walkover's own.
        match.half_time = None
        fields.append('half_time')
    if recorded_by is not None:
        match.recorded_by = recorded_by
        match.recorded_at = now
        fields += ['recorded_by', 'recorded_at']
    # Listed before the save: saving to a terminal status fires the cascade,
    # which can close the stage and start the next, and the result that
    # closed a stage must come before "finished" in the list (walk, 17 Oct).
    from . import happenings
    happenings.result(match)
    match.save(update_fields=fields)
    _settle_open_disputes(match, recorded_by, now)
    if was_finished:
        if _open_ids(match.tournament) - was_open:
            # The correction put a match back to be played (a grand final's
            # reset): nothing is decided until it is, so nobody holds a place.
            from . import bracket_edit
            match.tournament.refresh_from_db(fields=['completed_at', 'status'])
            bracket_edit.reopen_finished(match.tournament, match.stage if match.stage_id else None)
        else:
            _refresh_final_places(match.tournament)
    return match


def _open_ids(tournament):
    """Ids of the matches still to be settled."""
    from .services.advance import NON_TERMINAL_STATUSES
    return set(tournament.bracket_matches.filter(status__in=NON_TERMINAL_STATUSES)
               .values_list('id', flat=True))


def confirm_report(match, submission, *, confirmed_by=None, automatic=False):
    """Confirm a reported score: the one path the opponent's agreement and the
    auto-approval timer (`auto_confirm_minutes`, P4b) both take.

    The report is checked by `decide` like any result (a ResultError goes to
    the caller), written with `apply`, and its submission marked confirmed. An
    automatic confirmation has no `confirmed_by` and says so in the bracket's
    history. Returns the locked match and the Decision.
    """
    from django.db import transaction
    from django.utils import timezone

    with transaction.atomic():
        locked = type(match).objects.select_for_update().get(pk=match.pk)
        # Checked under the lock, against the half time as it stands now.
        decision = decide(
            locked, submission.score_p1, submission.score_p2,
            penalties_p1=submission.penalties_p1,
            penalties_p2=submission.penalties_p2, games=submission.games)
        # Saving to 'completed' fires the post_save signal -> auto-advance cascade.
        apply(locked, decision)

        submission.confirmed = True
        submission.confirmed_by = confirmed_by
        submission.confirmed_at = timezone.now()
        submission.save(update_fields=['confirmed', 'confirmed_by', 'confirmed_at'])
        if automatic:
            from . import options as tournament_options
            from .models import BracketEdit
            # The window this match actually waited, in minutes, and the
            # halves it was counted in when it was (inbox 652).
            minutes = tournament_options.auto_confirm_window(locked)
            halves = tournament_options.clean(locked.tournament.options)['auto_confirm_halves']
            detail = {'match': locked.id, 'submission': submission.id, 'minutes': minutes}
            if halves:
                detail['halves'] = halves
            BracketEdit.objects.create(
                tournament=locked.tournament, stage=locked.stage if locked.stage_id else None,
                user=None, kind='auto_confirm', detail=detail)
    return locked, decision


def _refresh_final_places(tournament):
    """A result changed after the tournament ended (inbox 521): the final
    places follow it. They were written when it finished and nothing wrote
    them again, so a corrected final left the old champion in first place,
    which is the place the prize goes by."""
    tournament.refresh_from_db(fields=['completed_at', 'status'])
    if tournament.completed_at is None:
        return
    if tournament.stages.exists():
        from . import stage_engine
        stage_engine.assign_final_positions(tournament)
    else:
        from .services.advance import assign_final_positions
        assign_final_positions(tournament)


def _settle_open_disputes(match, recorded_by, now):
    """A result recorded by somebody running the tournament settles the open
    disputes on that match. Recording over a dispute IS the organiser's
    decision; leaving the dispute open kept it in the admin queue for good
    (second bracket walk, 28 September 2026). A player confirming their own
    match settles nothing here: that is not a ruling on anybody's dispute."""
    _settle_half_disputes(match, recorded_by, now)
    if recorded_by is None or only_reads(match, recorded_by):
        return
    from .models import TournamentDispute
    TournamentDispute.objects.filter(match=match, status__in=OPEN_DISPUTE,
                                     period='full').update(
        status='resolved', resolved_at=now,
        resolution_note='Settled by the result %s recorded: %s.' % (
            recorded_by.username, describe(match)))


def describe(match):
    """The result in words-free parts for a screen: '2-2 (4-3 pens)'."""
    text = '%s-%s' % (match.score_p1, match.score_p2)
    if match.penalties_p1 is not None and match.penalties_p2 is not None:
        text += ' (%s-%s p)' % (match.penalties_p1, match.penalties_p2)
    return text
