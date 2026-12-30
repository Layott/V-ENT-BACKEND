"""Admin dashboard - extension endpoints (contract §4, §5, §10, §14, §17, §21).

Split out of views_admin.py to keep the file that already shipped focused. All
endpoints reuse the same RBAC decorator, Response envelope, AdminAction audit
log, and _log_action helper as views_admin.py.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import Users, Transaction, AdminAction
from .decorators import ROLE_PERMISSIONS, admin_role_required
from .views_admin import _log_action, _approve_payout_core, _paginate
from vent_auth.text import count as _count
from . import inputs


# ---------------------------------------------------------------------------
# §4 - GET /auth/admin/charts/   (all admins)
# ---------------------------------------------------------------------------

@api_view(['GET'])
@admin_role_required(ROLE_PERMISSIONS['view_dashboard'])
def admin_charts(request):
    """Last-14-days timeline, oldest→newest, zero-filled (contract §4)."""
    from vent_tournament.models import TournamentRegistration

    today = timezone.now().date()
    start = today - timedelta(days=13)
    days = [start + timedelta(days=i) for i in range(14)]

    signup_map = dict(
        Users.objects.filter(date_joined__date__gte=start)
        .annotate(d=TruncDate('date_joined')).values('d')
        .annotate(c=Count('user_id')).values_list('d', 'c')
    )
    vc_map = dict(
        Transaction.objects.filter(
            created_at__date__gte=start, status='completed',
            type__in=['top_up', 'prize', 'receive'], amount__gt=0,
        ).annotate(d=TruncDate('created_at')).values('d')
        .annotate(s=Sum('amount')).values_list('d', 's')
    )
    join_map = dict(
        TournamentRegistration.objects.filter(registered_at__date__gte=start)
        .annotate(d=TruncDate('registered_at')).values('d')
        .annotate(c=Count('id')).values_list('d', 'c')
    )

    timeline = [
        {
            'label': f"{day.strftime('%b')} {day.day}",
            'signups': signup_map.get(day, 0),
            'vc_issued': int(vc_map.get(day, 0) or 0),
            'tournament_joins': join_map.get(day, 0),
        }
        for day in days
    ]

    return Response({
        'status': 'success',
        'data': {'timeline': timeline},
    }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# §5 - GET /auth/admin/recent-activity/   (all admins, role-scoped)
# ---------------------------------------------------------------------------

def _activity_description(a):
    """Human string for an AdminAction (mirrors the audit-log description)."""
    if a.reason:
        return a.reason
    target = a.target_model or 'record'
    return f"{a.action_type} on {target} #{a.target_id}"


@api_view(['GET'])
@admin_role_required(ROLE_PERMISSIONS['view_dashboard'])
def admin_recent_activity(request):
    """Latest 15 AdminAction rows (contract §5). super_admin sees all; every
    other admin sees only their own actions (mirrors audit-log scoping)."""
    qs = AdminAction.objects.select_related('admin').order_by('-performed_at')
    if request.admin_role != 'super_admin':
        qs = qs.filter(admin=request.admin_user)

    activity = [
        {
            'id': a.id,
            'action': a.action_type,
            'description': _activity_description(a),
            'created_at': a.performed_at,
            'admin_username': a.admin.username if a.admin else None,
            'target_type': a.target_model,
        }
        for a in qs[:15]
    ]

    return Response({
        'status': 'success',
        'data': {'activity': activity},
    }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# §10 - POST /auth/admin/users/bulk/   (super_admin, mod_admin)
# ---------------------------------------------------------------------------

@api_view(['POST'])
@admin_role_required(ROLE_PERMISSIONS['ban_users'])
def admin_bulk_user_action(request):
    """Bulk ban/unban (contract §10). Body {action:"ban"|"unban", ids:[...]}."""
    admin = request.admin_user
    action = inputs.read_text(request.data, 'action', max_length=10)
    ids = inputs.read_ids(request.data, 'ids', max_items=500)

    if action not in ('ban', 'unban'):
        return Response(
            { 'code': 'ACTION_MUST_BAN_UNBAN','status': 'error', 'message': 'action must be "ban" or "unban"'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not isinstance(ids, list) or not ids:
        return Response(
            { 'code': 'IDS_MUST_NON_EMPTY','status': 'error', 'message': 'ids must be a non-empty list'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    new_active = (action == 'unban')
    count = 0
    for uid in ids:
        try:
            user = Users.objects.get(user_id=uid)
        except Users.DoesNotExist:
            continue
        if user.user_id == admin.user_id:
            continue  # never ban yourself
        if user.is_active == new_active:
            # still count as applied? no - only count actual changes
            continue
        user.is_active = new_active
        user.save(update_fields=['is_active'])
        _log_action(admin, 'ban_user' if action == 'ban' else 'unban_user',
                    'User', uid, reason='bulk action')
        count += 1

    return Response({
        'status': 'success',
        'message': f'{_count(count, "user")} {action}ned',
        'data': {'count': count},
    }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# §14 - POST /auth/admin/tournaments/<id>/disqualify/   (super_admin, mod_admin)
# ---------------------------------------------------------------------------

@api_view(['POST'])
@admin_role_required(ROLE_PERMISSIONS['manage_tournaments'])
def admin_disqualify_registration(request, tournament_id):
    """Disqualify a registration (contract §14). Body {team_name} OR
    {registration_id}."""
    from vent_tournament.models import Tournament, TournamentRegistration

    tournament = get_object_or_404(Tournament, tournament_id=tournament_id)
    registration_id = inputs.read_int(request.data, 'registration_id', minimum=1)
    team_name = inputs.read_text(request.data, 'team_name', max_length=60)

    reg = None
    if registration_id:
        reg = TournamentRegistration.objects.filter(
            id=registration_id, tournament=tournament).first()
    elif team_name:
        reg = TournamentRegistration.objects.filter(
            tournament=tournament, team__team_name=team_name).first()
    else:
        return Response(
            { 'code': 'REGISTRATION_ID_TEAM_NAME','status': 'error', 'message': 'registration_id or team_name is required'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if reg is None:
        return Response(
            { 'code': 'REGISTRATION_NOT_FOUND_TOURNAMENT','status': 'error', 'message': 'Registration not found for this tournament'},
            status=status.HTTP_404_NOT_FOUND,
        )

    from django.db.models import Q
    from django.utils import timezone as tz
    from vent_tournament.models import BracketMatch

    reg.status = 'disqualified'
    reg.save(update_fields=['status'])

    # Disqualifying only flipped a status, so the team stayed in the bracket and
    # its opponents were left waiting on a match that would never be played.
    # Every match still to come is forfeited to whoever was going to face them.
    #
    # Completed matches are left exactly as they were: they happened, and
    # rewriting a result somebody won is not what disqualifying is for.
    forfeited = []
    upcoming = BracketMatch.objects.filter(
        tournament=tournament, status__in=('scheduled', 'in_progress'),
    ).filter(Q(participant_1=reg) | Q(participant_2=reg))

    for match in upcoming:
        opponent = (match.participant_2 if match.participant_1_id == reg.id
                    else match.participant_1)
        match.winner = opponent
        match.status = 'completed'
        match.completed_at = tz.now()
        if match.participant_1_id == reg.id:
            match.score_p1, match.score_p2 = 0, (1 if opponent else 0)
        else:
            match.score_p1, match.score_p2 = (1 if opponent else 0), 0
        match.save(update_fields=['winner', 'status', 'completed_at',
                                  'score_p1', 'score_p2'])
        forfeited.append(match.id)

    _log_action(admin=request.admin_user, action_type='disqualify',
                target_model='TournamentRegistration', target_id=reg.id,
                reason=inputs.read_text(request.data, 'reason', max_length=inputs.LONGEST_TEXT),
                metadata={'tournament_id': tournament_id, 'team_name': team_name,
                          'forfeited_matches': forfeited})

    return Response({'status': 'success',
                     'data': {'forfeited_matches': forfeited,
                              'registration_id': reg.id},
                     'message': ('Disqualified. %s forfeited to their opponents.'
                                 % _count(len(forfeited), 'upcoming match', 'upcoming matches'))},
                    status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# §17 - POST /auth/admin/payouts/bulk-approve/   (super_admin, finance_admin)
# ---------------------------------------------------------------------------

@api_view(['POST'])
@admin_role_required(ROLE_PERMISSIONS['approve_payouts'])
def admin_bulk_approve_payouts(request):
    """Bulk-approve payouts (contract §17). Body {ids:[...]}. Reuses the single
    approve core incl. the KYC gate; skips + doesn't count any that fail."""
    admin = request.admin_user
    ids = inputs.read_ids(request.data, 'ids', max_items=500)

    if not isinstance(ids, list) or not ids:
        return Response(
            { 'code': 'IDS_MUST_NON_EMPTY','status': 'error', 'message': 'ids must be a non-empty list'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    note = inputs.read_text(request.data, 'note', max_length=inputs.LONGEST_TEXT, default='bulk approve')
    count = 0
    for wid in ids:
        ok, _reason = _approve_payout_core(admin, wid, note)
        if ok:
            count += 1

    return Response({
        'status': 'success',
        'message': f'{_count(count, "payout")} approved',
        'data': {'count': count},
    }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# §21 - GET/POST /auth/admin/settings/   (super_admin)
# ---------------------------------------------------------------------------

#: The settings sections that hold money. A number in either is a price or a
#: rate somebody is charged, which is why they are validated and the others
#: (flags, banner, maintenance) are not.
MONEY_SECTIONS = ('platform_fees', 'premium')


def _check_money(body):
    """None when every money value in `body` is a number at or above zero
    and every key is one the platform reads; else {code, message, ...}."""
    from .models import DEFAULT_ADMIN_SETTINGS
    for section in MONEY_SECTIONS:
        given = body.get(section)
        if given is None:
            continue
        if not isinstance(given, dict):
            return {'code': 'BAD_SECTION', 'section': section,
                    'message': '%s must be an object of numbers.' % section}
        known = DEFAULT_ADMIN_SETTINGS[section]
        for key, value in given.items():
            if key not in known:
                return {'code': 'UNKNOWN_PRICE', 'section': section, 'key': key,
                        'message': 'Nothing on the platform reads %s.%s.' % (section, key)}
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return {'code': 'PRICE_NOT_A_NUMBER', 'section': section, 'key': key,
                        'message': '%s must be a number.' % key}
            if value < 0 or value != value:
                return {'code': 'PRICE_NEGATIVE', 'section': section, 'key': key,
                        'message': '%s cannot be below zero.' % key}
    return None


@api_view(['GET', 'POST'])
@admin_role_required(ROLE_PERMISSIONS['manage_settings'])
def admin_settings(request):
    """Platform-wide admin settings (contract §21). GET returns the merged blob;
    POST deep-merges the request body into the stored blob."""
    from .models import AdminSetting, _deep_merge_settings

    obj = AdminSetting.load()

    if request.method == 'GET':
        return Response({
            'status': 'success',
            'data': obj.merged(),
        }, status=status.HTTP_200_OK)

    # POST - deep-merge incoming body over the stored blob, then persist.
    body = request.data if isinstance(request.data, dict) else {}

    # Money is checked before it is stored. Every key in `platform_fees` and
    # `premium` is read at the moment of a sale, and a stray string or a
    # negative number there would break every ticket, stall order and
    # payout on the platform until somebody noticed. A key nobody reads is
    # refused too: it would be a control that changes nothing.
    problem = _check_money(body)
    if problem is not None:
        return Response(dict({'status': 'error'}, **problem),
                        status=status.HTTP_400_BAD_REQUEST)

    # The settings page posts back everything it was given. The exchange rate
    # margin is set on its own page, so an old settings tab must not undo it.
    body = {k: v for k, v in body.items() if k != 'exchange_rates'}

    obj.data = _deep_merge_settings(obj.data or {}, body)
    obj.save()

    _log_action(request.admin_user, 'update_settings', 'AdminSetting', 1,
                reason='platform settings updated')

    return Response({
        'status': 'success',
        'message': 'Settings updated',
    }, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# §2.3 - Dispute center (admin queue across all tournaments)
# ---------------------------------------------------------------------------

_DISPUTE_STATUSES = ('open', 'under_review', 'resolved', 'dismissed')


def _dispute_row(d):
    from vent_tournament.results import disputed_figures
    return {
        'id': d.id,
        # 'half': about the half-time score, where upholding throws it out.
        'period': d.period,
        'reported': disputed_figures(d),
        'tournament_id': d.tournament_id,
        'tournament_title': d.tournament.tournament_title if d.tournament else None,
        'match_id': d.match_id,
        'round_number': d.match.round_number if d.match else None,
        'match_number': d.match.match_number if d.match else None,
        'stage_label': d.match.stage.label if d.match and d.match.stage_id else None,
        'group_number': d.match.group_number if d.match else None,
        'bracket_side': d.match.bracket_side if d.match else None,
        'raised_by': d.raised_by.username if d.raised_by else None,
        'raised_by_id': d.raised_by_id,
        'description': d.description,
        'evidence': d.evidence,
        'status': d.status,
        'resolution_note': d.resolution_note,
        'created_at': d.created_at,
        'resolved_at': d.resolved_at,
    }


@api_view(['GET'])
@admin_role_required(ROLE_PERMISSIONS['resolve_dispute'])
def admin_disputes_list(request):
    """GET /auth/admin/disputes/ - every dispute across tournaments (contract §2.3).

    Params: status (default open; open|under_review|resolved|dismissed|all),
    page, page_size (20). Response data = {results:[DROW], count, page, page_size}.
    """
    from vent_tournament.models import TournamentDispute

    qs = (
        TournamentDispute.objects
        .select_related('tournament', 'match__stage', 'raised_by')
        .order_by('-created_at')
    )

    status_filter = inputs.read_text(request.GET, 'status', max_length=20, default='open')
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)

    page, page_size, offset = _paginate(request, default_size=20)
    total = qs.count()
    rows = [_dispute_row(d) for d in qs[offset: offset + page_size]]

    return Response({
        'status': 'success',
        'data': {'results': rows, 'count': total, 'page': page, 'page_size': page_size},
    }, status=status.HTTP_200_OK)


@api_view(['POST'])
@admin_role_required(ROLE_PERMISSIONS['resolve_dispute'])
def admin_resolve_dispute_by_id(request, dispute_id):
    """POST /auth/admin/disputes/{id}/resolve/ - resolve/dismiss any dispute by id
    (contract §2.3). Logs the action and notifies the user who raised it."""
    from vent_tournament.models import TournamentDispute

    resolution = inputs.read_text(request.data, 'resolution', max_length=20)  # 'resolved' or 'dismissed'
    note = inputs.read_text(request.data, 'note', max_length=inputs.LONGEST_TEXT)

    if resolution not in ('resolved', 'dismissed'):
        return Response(
            { 'code': 'RESOLUTION_MUST_RESOLVED_DISMISSED','status': 'error', 'message': 'resolution must be "resolved" or "dismissed"'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    dispute = get_object_or_404(TournamentDispute, id=dispute_id)
    # The organiser's door and this one close a dispute the same way, so a
    # match the dispute was holding does not stay 'disputed' for ever.
    from vent_tournament.results import ResultError, rule_on_dispute
    try:
        rule_on_dispute(dispute, resolution, note, request.admin_user)
    except ResultError as exc:
        return Response({'status': 'error', 'code': exc.code, 'message': exc.message},
                        status=status.HTTP_409_CONFLICT)

    _log_action(request.admin_user, 'resolve_dispute', 'TournamentDispute', dispute_id,
                reason=note, metadata={'resolution': resolution})

    # Notify the dispute author of the outcome - fire-and-forget.
    try:
        from vent_auth.views_notifications import create_notification
        create_notification(
            dispute.raised_by_id, 'dispute', f'Your dispute was {resolution}',
            link='/disputes', metadata={'dispute_id': dispute.id, 'resolution': resolution},
        )
    except Exception:
        pass

    return Response({
        'status': 'success',
        'data': {'dispute_id': dispute.id, 'status': dispute.status},
        'message': f'Dispute {resolution}',
    }, status=status.HTTP_200_OK)

@api_view(['GET'])
def public_platform_modules(request):
    """GET /auth/platform/modules/ - what is switched on, for anybody.

    No authentication: a signed-out visitor's page depends on this too, and
    there is nothing private in whether the shop is open. Only the switches and
    the notices are published, never the fee percentages or anything else on the
    settings record.
    """
    from .models import AdminSetting

    settings_blob = AdminSetting.load().merged()
    flags = settings_blob.get('feature_flags', {}) or {}
    banner = settings_blob.get('banner', {}) or {}
    maintenance = settings_blob.get('maintenance', {}) or {}

    published = {k: bool(v) for k, v in flags.items()}

    # The marketplace has TWO switches and they are not equals. The console
    # flag is an admin's day-to-day decision; `MARKETPLACE_ENABLED` on the
    # server is the platform one, it defaults to OFF, and every marketplace
    # endpoint refuses while it says so. Publishing the console flag alone
    # would put a live-looking Marketplace in the navigation above endpoints
    # that answer 503, which is the "control that renders live and fails on
    # press" fault written into the project rules.
    #
    # So the answer published here is the AND of the two. The server switch can
    # keep it shut whatever the console says; the console can shut it while the
    # server is open. Neither can open it alone.
    try:
        from vent_marketplace.switch import marketplace_is_on
        published['marketplace_enabled'] = bool(
            published.get('marketplace_enabled')) and marketplace_is_on()
    except Exception:
        published['marketplace_enabled'] = False

    # The anime module, the same way and for the same reason. Its own server
    # switch rather than a shared one, so neither module can open the other.
    try:
        from vent_anime.switch import anime_is_on
        published['anime_enabled'] = bool(
            published.get('anime_enabled')) and anime_is_on()
    except Exception:
        published['anime_enabled'] = False

    # Whether V-ENT verifies people and organisations at all: the site hides
    # every banner, badge, filter and form about it on this answer.
    from . import kyc, payouts
    published['verification_enabled'] = kyc.is_on()
    published['usdt_payouts_enabled'] = payouts.usdt_enabled()

    return Response({
        'status': 'success',
        'message': 'OK',
        'data': {
            'feature_flags': published,
            # The banner and the maintenance notice are shown to visitors, so
            # they travel with the flags rather than needing a second request.
            'banner': {
                'enabled': bool(banner.get('enabled')),
                'title': banner.get('title') or '',
                'message': banner.get('message') or '',
                'type': banner.get('type') or 'info',
            },
            'maintenance': {
                'enabled': bool(maintenance.get('enabled')),
                'message': maintenance.get('message') or '',
            },
        },
    }, status=status.HTTP_200_OK)

@api_view(['GET'])
def my_admin_capabilities(request):
    """GET /auth/me/admin/ - what the caller may administer, for the website.

    Answers for whichever session the request carries. A visitor who is not
    staff gets `is_admin: false` and an empty permission set rather than a 401,
    because every page asks this and a page is not an error for being read by an
    ordinary person.
    """
    from .actors import actor_from_request
    from .decorators import ROLE_PERMISSIONS, effective_admin_role

    user, _auth_error = actor_from_request(request)

    if user is None or not getattr(user, 'is_staff', False):
        return Response({
            'status': 'success',
            'message': 'OK',
            'data': {'is_admin': False, 'role': None, 'permissions': {}},
        }, status=status.HTTP_200_OK)

    role = effective_admin_role(user)
    permissions = {
        name: (role in roles) for name, roles in ROLE_PERMISSIONS.items()
    }

    return Response({
        'status': 'success',
        'message': 'OK',
        'data': {
            'is_admin': True,
            'role': role,
            'permissions': permissions,
        },
    }, status=status.HTTP_200_OK)

@api_view(['GET'])
def public_currencies(request):
    """GET /auth/currencies/ - the currencies prices can be read in.

    Public, because a signed-out visitor reads prices too. Each row carries the
    rate and when it was set, so a page can say how fresh the conversion is
    rather than presenting a stale number as fact.

    These are for reading. Money moves in naira through Paystack, and a VENT
    COIN is a naira amount; nothing here bills anybody in another currency.
    """
    from . import rates
    from .models import Currency

    rows = Currency.objects.filter(is_active=True)
    return Response({
        'status': 'success',
        'message': 'OK',
        'data': {
            'results': [
                {
                    'code': c.code,
                    'name': c.name,
                    'symbol': c.symbol,
                    'rate_from_ngn': str(c.rate_from_ngn),
                    'rate_updated': c.rate_updated,
                }
                for c in rows
            ],
            'base': 'NGN',
            # Whose dollar the rates are worked out from, and its day, so a
            # page can name the source beside a converted price.
            'dollar': rates.dollar_now(),
        },
    }, status=status.HTTP_200_OK)
