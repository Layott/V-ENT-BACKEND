"""Making somebody an administrator, in one place.

Two doors reach it: the admins console, granting a role to an account that
already exists, and an accepted admin invitation, for somebody who was invited
by email before they had an account (CEO, 4 December 2026, inbox 626: "No
admin-invite flow exists - create it"). Both must leave the account in exactly
the same state and the same line in the audit log, so the write lives here and
both call it.
"""
from .decorators import ADMIN_ROLES
from .models import AdminAction


def grant_admin_role(target, wanted, granted_by, reason='', via=None):
    """Give `target` the console role `wanted`. Returns the role it had before.

    `via` names how it arrived (an invitation token), so the audit row says
    whether a person pressed Grant or accepted an invitation somebody sent.
    """
    if wanted not in ADMIN_ROLES:
        raise ValueError('not an admin role: %r' % (wanted,))
    before = target.admin_role
    target.admin_role = wanted
    target.is_staff = True
    target.role = 'admin'
    target.save(update_fields=['admin_role', 'is_staff', 'role'])
    metadata = {'username': target.username, 'was': before, 'now': wanted}
    if via:
        metadata['invitation'] = via
    AdminAction.objects.create(
        admin=granted_by if granted_by is not None else target,
        action_type='grant_admin_role', target_model='User',
        target_id=str(target.user_id), reason=reason or '', metadata=metadata)
    return before
