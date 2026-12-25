"""Influencer links, promo codes, and who else may run an event.

All three are the organiser's to create, change and remove. An admin holding
`manage_events` may act too, through the same endpoints, so the console and the
organiser's own screen cannot drift apart about what these things are.

Managers are the one gated case: an event may only be handed to somebody else
when it belongs to an organisation. A personal event is one person's, and the
door list, the attendee data and the promo codes go with management of it.
"""
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from vent_auth.actors import actor_from_request, may_override
from vent_auth.models import Organization, OrgMember, Users

from .models import Event, EventManager, EventPromo, EventReferral, TicketTier, Vendor
from .permissions import may_run_event
from vent_auth import inputs
from vent_reviews import service as reviews


def event_by_ref(ref):
    """An event by slug or by id, so an organiser URL can carry either.

    Numbers are still accepted because `?id=` links were shared before the slug
    rule, and the rule is that every address an event ever had keeps working.
    """
    from django.http import Http404

    from .refs import event_by_ref as _by_ref

    # One resolver for the whole app, in refs.py: it reads the slug
    # history, which this copy did not (18 September 2026).
    event = _by_ref(ref)
    if event:
        return event
    raise Http404('No event matches %s' % ref)


def _ok(data, message='OK', http_status=status.HTTP_200_OK):
    return Response({'status': 'success', 'data': data, 'message': message},
                    status=http_status)


def _err(message, code, http_status=status.HTTP_400_BAD_REQUEST):
    return Response({'status': 'error', 'data': {}, 'message': message, 'code': code},
                    status=http_status)


def _actor_for_event(request, event):
    """(user, error). The organiser, anybody who runs it, or an admin override.

    "Anybody who runs it" is `permissions.may_run_event`, which now includes
    the organisation's own people: an owner, an admin, or a manager whose
    scopes include events reaches every event that organisation holds, with no
    per event row. See `vent_event/permissions.py`.
    """
    user, auth_error = actor_from_request(request)
    if auth_error is not None:
        return None, auth_error

    if may_run_event(user, event):
        return user, None
    if may_override(user, 'manage_events'):
        return user, None

    return None, _err('Only the event organizer can do this.',
                      'ONLY_EVENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)


def _commission_or_error(raw):
    """(pct, None) or (None, error). Capped at 100 for a reason.

    Paying an affiliate more than the ticket cost means the organiser loses
    money on every sale that link makes, and it would surface at settlement
    rather than at the moment somebody typed 1000 by mistake.
    """
    try:
        pct = inputs.finite_float(raw or 0, 'commission')
    except (TypeError, ValueError):
        return None, _err('The commission must be a number.', 'VALIDATION_FAILED')
    if pct < 0:
        return None, _err('The commission cannot be negative.', 'VALIDATION_FAILED')
    if pct > 100:
        return None, _err('A commission cannot be more than the whole ticket '
                          'price.', 'VALIDATION_FAILED')
    return pct, None


def _payee_or_error(raw):
    """((user or None, email), None) or (None, error).

    Three answers, and only the last is a refusal:

        (person, email)   they are on V-ENT, pay them
        (None, email)     a real address, nobody here yet - the commission
                          accrues against the link and is paid the day they
                          make an account
        refusal           not usable as either

    The middle case used to be refused with NO_ACCOUNT, which made the
    earnings screen's "it is paid the day they make an account" a promise with
    nothing behind it: a payee could only ever be somebody who already had an
    account, so nobody could arrive later to claim. Same rule as every other
    invite on the platform - an organiser knows the streamer's email, not
    their username.
    """
    text = str(raw or '').strip()
    if not text:
        return (None, ''), None
    from vent_auth.invites import invitee_for
    user, email, problem = invitee_for(text)
    if problem:
        return None, _err(problem, 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    return (user, email), None


def _referral_row(r):
    return {
        'id': r.id,
        'name': r.name,
        'code': r.code,
        'url': r.url,
        'sponsor_id': r.sponsor_id,
        'allocation': r.allocation,
        'sold': r.sold,
        'remaining': r.remaining,
        'is_active': r.is_active,
        # What the link EARNS per sale. 0 is the ordinary case and means the
        # link only tracks, which is what every link did before this.
        'commission_pct': r.commission_pct,
        'payee': r.payee.username if r.payee_id else r.payee_email,
        # Whether there is anybody to pay. A commission with no payee accrues
        # and is settled the day somebody claims it, and saying so beats an
        # organiser wondering why a settlement paid less than the balance.
        'has_payee': bool(r.payee_id),
    }


def _promo_row(p):
    return {
        'id': p.id,
        'code': p.code,
        'kind': p.kind,
        'value': str(p.value),
        'referral_id': p.referral_id,
        'referral_name': p.referral.name if p.referral_id else None,
        'tier_id': p.tier_id,
        'max_tickets': p.max_tickets,
        'used_tickets': p.used_tickets,
        'remaining': p.remaining,
        'starts_at': p.starts_at,
        'ends_at': p.ends_at,
        'is_active': p.is_active,
        # Tickets or the shop (inbox 550); a shop code may name one stall.
        'scope': p.scope,
        'vendor': p.vendor.slug if p.vendor_id else None,
        'vendor_name': p.vendor.name if p.vendor_id else None,
    }


def _invite_row(invite):
    """An invitation still waiting, as the organiser sees it: the address they
    typed, the role, and the token to withdraw it with."""
    return {'token': invite.token, 'email': invite.email, 'role': invite.role,
            'created_at': invite.created_at, 'claimed': invite.user_id is not None}


def _manager_row(request, m):
    """One person helping run this event.

    Was a username and a role. A screen listing people needs their face and
    their founder mark, and the one person builder is where those come from -
    a hand-made dict here is how the same fault reached four screens.
    """
    from vent_auth.views_community import _person

    row = {'id': m.id, 'role': m.role}
    row.update(_person(request, m.user))
    return row


# --------------------------------------------------------------------- referrals

@api_view(['GET', 'POST'])
def event_referrals(request, event_id):
    """GET / POST /event/{id}/referrals/ - the influencer links on this event."""
    event = event_by_ref(event_id)
    user, err = _actor_for_event(request, event)
    if err:
        return err

    if request.method == 'GET':
        # Counted from the tickets that carry each link, plus the daily visit
        # rows. `EventReferral.sold` is not what is reported: it is a counter,
        # and a counter drifts the first time a payment fails half way through
        # or a ticket is refunded.
        from . import referrals as _refs
        rows = _refs.stats_for(event)
        for row in rows:
            row['share_url'] = _refs.share_url(event, row['code'])
        return _ok({
            'results': rows,
            'count': len(rows),
            'daily': _refs.daily_for(event),
        })

    name = (request.data.get('name') or '').strip()
    code = (request.data.get('code') or '').strip()
    if not name:
        return _err('The influencer needs a name.', 'VALIDATION_FAILED')
    if not code:
        return _err('The link needs a code.', 'VALIDATION_FAILED')
    if EventReferral.objects.filter(event=event, code__iexact=code).exists():
        return _err('That code is already used on this event.', 'REFERRAL_EXISTS',
                    status.HTTP_409_CONFLICT)

    try:
        allocation = inputs.read_int(request.data, 'allocation', default=0)
    except (TypeError, ValueError):
        return _err('The allocation must be a number.', 'VALIDATION_FAILED')
    if allocation < 0:
        return _err('The allocation cannot be negative.', 'VALIDATION_FAILED')

    commission, err = _commission_or_error(request.data.get('commission_pct'))
    if err:
        return err
    payee, err = _payee_or_error(request.data.get('payee'))
    if err:
        return err
    payee_user, payee_email = payee

    referral = EventReferral.objects.create(
        event=event, name=name, code=code,
        url=(request.data.get('url') or '').strip(),
        sponsor_id=request.data.get('sponsor_id') or None,
        allocation=allocation,
        commission_pct=commission,
        payee=payee_user,
        payee_email=payee_email,
    )
    from . import referrals as _refs
    row = _referral_row(referral)
    row.update({'visits': 0, 'visitors': 0, 'tickets_sold': 0, 'revenue_vc': 0,
                'conversion': None,
                'share_url': _refs.share_url(event, referral.code)})
    return _ok(row, 'Link added.', status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
def event_referral_detail(request, event_id, referral_id):
    """PATCH / DELETE /event/{id}/referrals/{rid}/"""
    event = event_by_ref(event_id)
    user, err = _actor_for_event(request, event)
    if err:
        return err
    referral = get_object_or_404(EventReferral, id=referral_id, event=event)

    if request.method == 'DELETE':
        # Deleting a link that already sold tickets would erase the record of
        # who is owed for them, so it is retired instead.
        if referral.sold:
            referral.is_active = False
            referral.save(update_fields=['is_active'])
            return _ok(_referral_row(referral),
                       'That link already sold tickets, so it was switched off rather than deleted.')
        referral.delete()
        return _ok({}, 'Link removed.')

    updated = []
    for field in ('name', 'url'):
        if field in request.data:
            setattr(referral, field, (request.data.get(field) or '').strip())
            updated.append(field)

    if 'code' in request.data:
        code = (request.data.get('code') or '').strip()
        if not code:
            return _err('The link needs a code.', 'VALIDATION_FAILED')
        if (EventReferral.objects.filter(event=event, code__iexact=code)
                .exclude(pk=referral.pk).exists()):
            return _err('That code is already used on this event.', 'REFERRAL_EXISTS',
                        status.HTTP_409_CONFLICT)
        referral.code = code
        updated.append('code')

    if 'allocation' in request.data:
        try:
            allocation = inputs.read_int(request.data, 'allocation', default=0)
        except (TypeError, ValueError):
            return _err('The allocation must be a number.', 'VALIDATION_FAILED')
        if allocation and allocation < referral.sold:
            return _err('That is fewer tickets than this link has already sold.',
                        'ALLOCATION_BELOW_SOLD')
        referral.allocation = allocation
        updated.append('allocation')

    if 'commission_pct' in request.data:
        commission, err = _commission_or_error(request.data.get('commission_pct'))
        if err:
            return err
        # Changing this affects sales from now on and nothing already sold: the
        # rate is stamped on each ledger line when the ticket is bought, so
        # last week's commission is not rewritten by this week's decision.
        referral.commission_pct = commission
        updated.append('commission_pct')

    if 'payee' in request.data:
        payee, err = _payee_or_error(request.data.get('payee'))
        if err:
            return err
        referral.payee, referral.payee_email = payee
        updated.extend(['payee', 'payee_email'])

    if 'is_active' in request.data:
        referral.is_active = str(request.data.get('is_active')).lower() in ('1', 'true', 'yes')
        updated.append('is_active')

    if not updated:
        return _err('Nothing to change.', 'NO_FIELDS_TO_UPDATE')

    referral.save(update_fields=updated)
    return _ok(_referral_row(referral), 'Link updated.')


# ------------------------------------------------------------------------ promos

@api_view(['GET', 'POST'])
def event_promos(request, event_id):
    """GET / POST /event/{id}/promos/ - the discount codes on this event."""
    event = event_by_ref(event_id)
    user, err = _actor_for_event(request, event)
    if err:
        return err

    if request.method == 'GET':
        rows = event.promos.select_related('referral', 'vendor')
        return _ok({'results': [_promo_row(p) for p in rows], 'count': rows.count()})

    code = (request.data.get('code') or '').strip()
    if not code:
        return _err('The promo needs a code.', 'VALIDATION_FAILED')
    if EventPromo.objects.filter(event=event, code__iexact=code).exists():
        return _err('That code is already used on this event.', 'PROMO_EXISTS',
                    status.HTTP_409_CONFLICT)

    kind = request.data.get('kind') or EventPromo.PERCENT
    if kind not in (EventPromo.PERCENT, EventPromo.AMOUNT):
        return _err('A promo is either a percentage or an amount.', 'VALIDATION_FAILED')

    try:
        value = inputs.read_float(request.data, 'value', default=0)
    except (TypeError, ValueError):
        return _err('The discount must be a number.', 'VALIDATION_FAILED')
    if value <= 0:
        return _err('The discount has to be more than zero.', 'VALIDATION_FAILED')
    if kind == EventPromo.PERCENT and value > 100:
        return _err('A percentage discount cannot be more than 100.', 'VALIDATION_FAILED')

    try:
        max_tickets = inputs.read_int(request.data, 'max_tickets', default=0)
    except (TypeError, ValueError):
        return _err('The ticket limit must be a number.', 'VALIDATION_FAILED')

    referral_id = request.data.get('referral_id') or None
    if referral_id and not EventReferral.objects.filter(event=event, id=referral_id).exists():
        return _err('That influencer is not on this event.', 'REFERRAL_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    tier_id = request.data.get('tier_id') or None
    if tier_id and not TicketTier.objects.filter(event=event, id=tier_id).exists():
        return _err('That ticket tier is not on this event.', 'TIER_NOT_FOUND',
                    status.HTTP_404_NOT_FOUND)

    # A shop code (inbox 550) is spent at a stall rather than on tickets, so a
    # tier means nothing to it; it may name one stall of this event.
    scope = inputs.read_text(request.data, 'scope', max_length=10) or EventPromo.SCOPE_TICKETS
    if scope not in (EventPromo.SCOPE_TICKETS, EventPromo.SCOPE_SHOP):
        return _err('A promo is for tickets or for the shop.', 'VALIDATION_FAILED')
    vendor = None
    if scope == EventPromo.SCOPE_SHOP:
        tier_id = None
        vendor_ref = inputs.read_text(request.data, 'vendor', max_length=160)
        if vendor_ref:
            vendor = Vendor.objects.filter(event=event, slug=vendor_ref).first()
            if vendor is None:
                return _err('That shop is not at this event.', 'VENDOR_NOT_FOUND',
                            status.HTTP_404_NOT_FOUND)

    promo = EventPromo.objects.create(
        event=event, code=code, kind=kind, value=value,
        referral_id=referral_id, tier_id=tier_id, scope=scope, vendor=vendor,
        max_tickets=max(max_tickets, 0),
        starts_at=request.data.get('starts_at') or None,
        ends_at=request.data.get('ends_at') or None,
    )
    return _ok(_promo_row(promo), 'Promo created.', status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
def event_promo_detail(request, event_id, promo_id):
    """PATCH / DELETE /event/{id}/promos/{pid}/"""
    event = event_by_ref(event_id)
    user, err = _actor_for_event(request, event)
    if err:
        return err
    promo = get_object_or_404(EventPromo, id=promo_id, event=event)

    if request.method == 'DELETE':
        # A code somebody already used stays, switched off: the orders that
        # carry it still need it to explain what they paid.
        if promo.used_tickets:
            promo.is_active = False
            promo.save(update_fields=['is_active'])
            return _ok(_promo_row(promo),
                       'That code has already been used, so it was switched off rather than deleted.')
        promo.delete()
        return _ok({}, 'Promo removed.')

    updated = []

    if 'code' in request.data:
        code = (request.data.get('code') or '').strip()
        if not code:
            return _err('The promo needs a code.', 'VALIDATION_FAILED')
        if (EventPromo.objects.filter(event=event, code__iexact=code)
                .exclude(pk=promo.pk).exists()):
            return _err('That code is already used on this event.', 'PROMO_EXISTS',
                        status.HTTP_409_CONFLICT)
        promo.code = code
        updated.append('code')

    if 'value' in request.data:
        try:
            value = inputs.read_float(request.data, 'value', default=0)
        except (TypeError, ValueError):
            return _err('The discount must be a number.', 'VALIDATION_FAILED')
        if value <= 0:
            return _err('The discount has to be more than zero.', 'VALIDATION_FAILED')
        kind = request.data.get('kind') or promo.kind
        if kind == EventPromo.PERCENT and value > 100:
            return _err('A percentage discount cannot be more than 100.', 'VALIDATION_FAILED')
        promo.value = value
        updated.append('value')

    if 'kind' in request.data:
        kind = request.data.get('kind')
        if kind not in (EventPromo.PERCENT, EventPromo.AMOUNT):
            return _err('A promo is either a percentage or an amount.', 'VALIDATION_FAILED')
        promo.kind = kind
        updated.append('kind')

    if 'max_tickets' in request.data:
        try:
            max_tickets = inputs.read_int(request.data, 'max_tickets', default=0)
        except (TypeError, ValueError):
            return _err('The ticket limit must be a number.', 'VALIDATION_FAILED')
        if max_tickets and max_tickets < promo.used_tickets:
            return _err('That is fewer tickets than this code has already been used on.',
                        'LIMIT_BELOW_USED')
        promo.max_tickets = max(max_tickets, 0)
        updated.append('max_tickets')

    if 'referral_id' in request.data:
        referral_id = request.data.get('referral_id') or None
        if referral_id and not EventReferral.objects.filter(event=event, id=referral_id).exists():
            return _err('That influencer is not on this event.', 'REFERRAL_NOT_FOUND',
                        status.HTTP_404_NOT_FOUND)
        promo.referral_id = referral_id
        updated.append('referral')

    for field in ('starts_at', 'ends_at'):
        if field in request.data:
            setattr(promo, field, request.data.get(field) or None)
            updated.append(field)

    if 'is_active' in request.data:
        promo.is_active = str(request.data.get('is_active')).lower() in ('1', 'true', 'yes')
        updated.append('is_active')

    if not updated:
        return _err('Nothing to change.', 'NO_FIELDS_TO_UPDATE')

    promo.save(update_fields=updated)
    return _ok(_promo_row(promo), 'Promo updated.')


# ---------------------------------------------------------------------- managers

@api_view(['GET', 'POST'])
def event_managers(request, event_id):
    """GET / POST /event/{id}/managers/ - who else may run this event.

    The organiser adds anybody, organisation or not (CEO, 7 September
    2026). A manager may not add more managers.
    """
    event = event_by_ref(event_id)
    user, err = _actor_for_event(request, event)
    if err:
        return err

    if request.method == 'GET':
        rows = event.managers.select_related('user')
        from vent_auth.models import RoleInvite
        return _ok({
            'results': [_manager_row(request, m) for m in rows],
            'count': rows.count(),
            # Invited by email and not answered yet, so the organiser can see
            # who is still to arrive and withdraw an invitation (inbox 455).
            'invites': [_invite_row(i) for i in RoleInvite.objects.filter(
                event=event, status=RoleInvite.STATUS_PENDING).order_by('-created_at')],
            # The screen needs to know whether to offer the control at all,
            # rather than offering it and having the save refused. The SAME
            # rule as the POST below: until 18 September 2026 this still
            # said "only in an organisation" eleven days after the POST
            # stopped requiring one, so the form was hidden from everybody.
            'can_add': (event.creator_id == user.user_id
                        or may_override(user, 'manage_events')),
            # And which organisation it is in, so the control that moves it
            # there can show what it is set to. Sent from here rather than
            # fetched separately: the screen is already asking this endpoint
            # the question "who runs this", and the answer starts with the
            # organisation.
            'organization': ({
                'id': event.organization_id,
                'name': event.organization.org_name,
                'slug': event.organization.slug or '',
            } if event.organization_id else None),
        })

    # An event has to belong to an organisation before anybody else can help
    # run it: the door list, the attendee data and the promo codes go with
    # management, and that is not something to hand over by accident on a
    # personal event.
    #
    # This was a trap until 4 September, because there was no way to move an
    # event into an organisation either, so an owner who needed help had no
    # route at all. The route exists now. CEO: "dont ulock it, instead do a way
    # to add events to an oganizatio and the whe ou add people to your
    # organization you can then have them manage events ad they will see
    # everyrthing".
    # The organisation requirement is GONE, by a later instruction that
    # supersedes the one above.
    #
    # CEO, 7 September 2026: "Users should now be able to invite people to
    # manage their events and tournaments, withouth creating an organizatioon,
    # it'll just mean that uner an organization those people you have added
    # will always have acces to all your events/tournaments, without you having
    # to always add them."
    #
    # So the two routes now differ in REACH rather than in permission: a person
    # added here runs THIS event, and a person in an organisation runs
    # everything that organisation holds without being added to each one. That
    # difference is the whole reason to have an organisation, and it is a
    # better reason than "otherwise you cannot share at all".

    # Only the creator hands out management. A manager adding more managers is
    # how an event quietly acquires people nobody chose.
    if event.creator_id != user.user_id and not may_override(user, 'manage_events'):
        return _err('Only the event organizer can add managers.',
                    'ONLY_EVENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)

    # An email address or a username, and the address may belong to nobody
    # yet: then the role waits for them behind an emailed link (inbox 455).
    # The rule is manager_add's, shared with the creation wizard (B5).
    from . import manager_add
    raw = (request.data.get('username') or request.data.get('email') or '').strip()
    try:
        target, email, role = manager_add.check(raw, request.data.get('role') or 'manager',
                                                organiser_id=event.creator_id)
    except manager_add.ManagerError as err:
        http = status.HTTP_404_NOT_FOUND if err.code in ('USER_NOT_FOUND', 'USERNAME_REQUIRED') \
            else status.HTTP_400_BAD_REQUEST
        return _err(err.message, err.code, http)
    done = manager_add.add(event, user, target, email, role)
    if 'invite' in done:
        return _ok({'invited': email, 'awaiting_signup': True, 'invite': _invite_row(done['invite'])},
                   'Invitation sent to %s.' % email, status.HTTP_201_CREATED)
    return _ok(_manager_row(request, done['manager']), 'Added.',
               status.HTTP_201_CREATED if done['made'] else status.HTTP_200_OK)


@api_view(['DELETE'])
def event_manager_detail(request, event_id, manager_id):
    """DELETE /event/{id}/managers/{mid}/ - take management back."""
    event = event_by_ref(event_id)
    user, err = _actor_for_event(request, event)
    if err:
        return err

    if event.creator_id != user.user_id and not may_override(user, 'manage_events'):
        return _err('Only the event organizer can remove managers.',
                    'ONLY_EVENT_ORGANIZER_CAN', status.HTTP_403_FORBIDDEN)

    manager = get_object_or_404(EventManager, id=manager_id, event=event)
    manager.delete()
    return _ok({}, 'Removed.')

@api_view(['GET'])
def event_access(request, event_id):
    """GET /event/{id}/access/ - what this viewer may do with the event.

    Inbox 692 (11 December 2026, parity of 685 on tournaments): the page offered
    its organiser links to the creator alone. 200 to everybody, every flag false
    for a stranger or a signed-out caller; `permissions.access_payload` decides.
    """
    from .permissions import access_payload
    from .refs import event_by_ref

    event = event_by_ref(event_id)
    if event is None:
        return _err('Event not found.', 'NOT_FOUND', status.HTTP_404_NOT_FOUND)
    user = None
    if request.headers.get('Authorization'):
        user, _refused = actor_from_request(request)
    return _ok(access_payload(user, event), 'Access')


@api_view(['GET'])
def my_events(request):
    """GET /event/my-events/ - the events this person runs.

    Yours first, then the ones you were added to. Drafts and retired events are
    included on purpose: this is the only screen that can show them, and an
    event nobody can find again is an event nobody can fix.
    """
    from django.db.models import Q

    user, auth_error = actor_from_request(request)
    if auth_error is not None:
        return auth_error

    # The role this person was given on each event. A door steward and a
    # manager are different things, and until 12 September both came back as
    # "manager", so the screen offered the steward Edit and the console and
    # both refused them.
    managed_role = dict(
        EventManager.objects.filter(user=user).values_list('event_id', 'role'))
    managed_ids = list(managed_role)

    # And every event held by an organisation this person runs events for.
    # CEO, 4 September 2026: "when you add people to your organization you can
    # then have them manage events and they will see everything". Seeing them
    # listed here is the first half of "everything": an event somebody may run
    # and cannot find is an event they cannot run.
    org_ids = []
    for row in OrgMember.objects.filter(user=user).only('org_id', 'role', 'scopes'):
        if row.role in (OrgMember.ROLE_OWNER, OrgMember.ROLE_ADMIN):
            org_ids.append(row.org_id)
        elif (row.role == OrgMember.ROLE_MANAGER
              and OrgMember.SCOPE_EVENTS in (row.scopes or [])):
            org_ids.append(row.org_id)
    org_ids += list(Organization.objects.filter(org_owner=user)
                    .values_list('org_id', flat=True))

    events = run_queryset(Q(creator=user)
                          | Q(event_id__in=managed_ids)
                          | Q(organization_id__in=org_ids))
    rows = run_rows(events, user, managed_role)

    return _ok({'results': rows, 'count': len(rows)})


def run_queryset(where):
    """Events matching `where`, read the way every "events somebody runs" list
    reads them. Retired and unlisted rows are kept: those lists are the only
    screens that can show them."""
    from django.db.models import Count, Q

    return (Event.objects
            .filter(where)
            .select_related('game', 'series', 'organization', 'creator')
            # Live tickets only. A transferred or refunded row is not a sale,
            # and the number here read 42 while the console read 41.
            .annotate(tickets_sold=Count(
                'tickets', distinct=True,
                filter=Q(tickets__status__in=['valid', 'checked_in'])))
            .order_by('-start_date', '-event_id')
            .distinct())


def run_rows(events, user, managed_role=None):
    """The rows of a list of events somebody runs: My events, and an
    organisation's console (inbox 643, 10 December 2026). One shape for both."""
    from vent_tournament.production_access import may_run_production
    if managed_role is None:
        managed_role = dict(
            EventManager.objects.filter(user=user).values_list('event_id', 'role'))
    rows = []
    for e in reviews.attach('event', events):
        rows.append({
            'rating': reviews.rating_of('event', e),
            'id': e.event_id,
            'slug': e.slug,
            'name': e.name,
            'game': e.game.game_title if e.game else None,
            'series': e.series.name if e.series_id else None,
            'event_type': e.event_type,
            'location': e.location,
            'start_date': e.start_date,
            'end_date': e.end_date,
            'capacity': e.capacity,
            'tickets_sold': e.tickets_sold,
            'is_active': e.is_active,
            'is_listed': e.is_listed,
            'banner': e.banner.url if e.banner else (e.banner_url or None),
            'organization': e.organization.org_name if e.organization_id else None,
            # Who made it: an organisation with several managers asks that
            # before anything else.
            'created_by': e.creator.username if e.creator_id else None,
            # What this person may do with it, so the screen does not have to
            # guess and then be refused.
            'is_owner': e.creator_id == user.user_id,
            'role': ('owner' if e.creator_id == user.user_id
                     else managed_role.get(e.event_id, 'org')),
            # Said here so no screen repeats the rule (production_access).
            'may_run_production': may_run_production(user, e),
        })
    return rows
