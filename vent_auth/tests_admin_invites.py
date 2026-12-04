"""Inviting somebody into the admin console by email (CEO, 4 December 2026, inbox 626).

"No admin-invite flow exists - create it." The admins console granted roles to
accounts that already existed and refused an email nobody had used yet. Now an
email with no account becomes an invitation in the same RoleInvite table event
and tournament seats use, and the role applies only when the owner of that
address has signed up, verified it, and pressed Accept.

The order of what these prove is the order of what would hurt:
* nobody becomes an admin by typing somebody else's address at sign-up;
* the role applied on Accept is exactly the one a Grant applies, audit row too;
* only a console role that may manage admins can send or take one back.
"""
from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from vent_auth.invites import claim_pending
from vent_auth.models import AdminAction, RoleInvite, Users
from vent_auth.tests_admin_dashboard import a_user


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class AdminInvitationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.super_admin, self.as_super = a_user('inv_super', is_staff=True,
                                                 admin_role='super_admin')
        self.moderator, self.as_mod = a_user('inv_mod', is_staff=True, admin_role='mod_admin')

    def invite(self, email, role='mod_admin', auth=None):
        return self.client.post('/auth/admin/administrators/grant/',
                                {'username': email, 'admin_role': role},
                                format='json', **(auth or self.as_super))

    def sign_up(self, email, verified=True):
        user, auth = a_user('inv_new')
        user.email = email
        user.is_active = verified
        user.save(update_fields=['email', 'is_active'])
        if verified:
            claim_pending(user)
        return user, auth

    def answer(self, token, auth, accept=True):
        return self.client.post('/auth/invitations/%s/respond/' % token, {'accept': accept},
                                format='json', **auth)

    def test_an_email_with_no_account_becomes_an_invitation_and_a_mail(self):
        res = self.invite('new.admin@vent.test')
        self.assertEqual(res.status_code, 200, res.content)
        invite = RoleInvite.objects.get(kind=RoleInvite.KIND_ADMIN, email='new.admin@vent.test')
        self.assertEqual(invite.role, 'mod_admin')
        self.assertEqual(invite.status, 'pending')
        self.assertIsNone(invite.user_id)
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        whole = sent.body + ''.join(part for part, _kind in getattr(sent, 'alternatives', []))
        self.assertIn('/invitations/%s' % invite.token, whole)
        self.assertNotIn('new.admin%40vent.test', whole)
        self.assertTrue(AdminAction.objects.filter(action_type='invite_admin',
                                                   target_id=invite.token).exists())
        listed = self.client.get('/auth/admin/administrators/', **self.as_super).json()
        self.assertEqual([i['email'] for i in listed['data']['invitations']], ['new.admin@vent.test'])

    def test_accepting_applies_exactly_what_a_grant_applies(self):
        self.invite('new.admin@vent.test', role='finance_admin')
        token = RoleInvite.objects.get(email='new.admin@vent.test').token
        user, auth = self.sign_up('new.admin@vent.test')
        res = self.answer(token, auth)
        self.assertEqual(res.status_code, 200, res.content)
        user.refresh_from_db()
        self.assertTrue(user.is_staff)
        self.assertEqual(user.admin_role, 'finance_admin')
        self.assertEqual(user.role, 'admin')
        row = AdminAction.objects.get(action_type='grant_admin_role', target_id=str(user.user_id))
        self.assertEqual(row.admin, self.super_admin)
        self.assertEqual(row.metadata['invitation'], token)

    def test_an_unverified_sign_up_with_that_address_gets_nothing(self):
        self.invite('new.admin@vent.test')
        token = RoleInvite.objects.get(email='new.admin@vent.test').token
        squatter, auth = self.sign_up('new.admin@vent.test', verified=False)
        res = self.answer(token, auth)
        self.assertNotEqual(res.status_code, 200)
        squatter.refresh_from_db()
        self.assertFalse(squatter.is_staff)
        self.assertIsNone(squatter.admin_role)

    def test_somebody_else_cannot_accept_it(self):
        self.invite('new.admin@vent.test')
        token = RoleInvite.objects.get(email='new.admin@vent.test').token
        self.sign_up('new.admin@vent.test')
        stranger, auth = a_user('inv_stranger')
        res = self.answer(token, auth)
        self.assertNotEqual(res.status_code, 200)
        stranger.refresh_from_db()
        self.assertIsNone(stranger.admin_role)

    def test_declining_grants_nothing(self):
        self.invite('new.admin@vent.test')
        token = RoleInvite.objects.get(email='new.admin@vent.test').token
        user, auth = self.sign_up('new.admin@vent.test')
        self.assertEqual(self.answer(token, auth, accept=False).status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_staff)

    def test_an_existing_account_found_by_email_is_still_granted_directly(self):
        member, _ = a_user('inv_member')
        res = self.invite(member.email)
        self.assertEqual(res.status_code, 200)
        member.refresh_from_db()
        self.assertEqual(member.admin_role, 'mod_admin')
        self.assertFalse(RoleInvite.objects.filter(kind=RoleInvite.KIND_ADMIN).exists())

    def test_a_second_send_changes_the_role_offered_not_the_count(self):
        self.invite('new.admin@vent.test', role='mod_admin')
        self.invite('new.admin@vent.test', role='support_admin')
        rows = RoleInvite.objects.filter(kind=RoleInvite.KIND_ADMIN, email='new.admin@vent.test')
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.get().role, 'support_admin')

    def test_a_role_that_may_not_manage_admins_cannot_invite(self):
        res = self.invite('new.admin@vent.test', auth=self.as_mod)
        self.assertIn(res.status_code, (401, 403))
        self.assertFalse(RoleInvite.objects.filter(kind=RoleInvite.KIND_ADMIN).exists())

    def test_a_made_up_role_or_address_is_refused(self):
        self.assertEqual(self.invite('new.admin@vent.test', role='emperor').status_code, 400)
        self.assertEqual(self.invite('not-an-address@', role='mod_admin').status_code, 404)
        self.assertFalse(RoleInvite.objects.filter(kind=RoleInvite.KIND_ADMIN).exists())

    def test_cancelling_takes_it_back_and_it_can_no_longer_be_accepted(self):
        self.invite('new.admin@vent.test')
        token = RoleInvite.objects.get(email='new.admin@vent.test').token
        res = self.client.post('/auth/admin/administrators/invitations/%s/cancel/' % token,
                               {}, format='json', **self.as_super)
        self.assertEqual(res.status_code, 200)
        user, auth = self.sign_up('new.admin@vent.test')
        self.assertNotEqual(self.answer(token, auth).status_code, 200)
        user.refresh_from_db()
        self.assertIsNone(user.admin_role)

    def test_the_invitee_sees_it_as_an_admin_console_invitation(self):
        self.invite('new.admin@vent.test')
        user, auth = self.sign_up('new.admin@vent.test')
        mine = self.client.get('/auth/invitations/mine/', **auth).json()['data']['invitations']
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]['kind'], 'admin')
        self.assertEqual(mine[0]['role_label'], 'Moderator')
