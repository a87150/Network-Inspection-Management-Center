"""操作审计与登录日志。

这几条守的是三件容易悄悄退化的事：开关真的能关、审计表里永远没有机密值、
审计写不进去时业务照常。
"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from net.inspections.retention import cleanup_audit_log
from net.models import AuditLog
from tests.auth import login_admin, login_reader

User = get_user_model()


@override_settings(NET_AUDIT_LOG_ENABLED=True, NET_LOGIN_LOCK_SECONDS=0)
class LoginAuditTests(TestCase):
    def test_failed_login_is_recorded_without_leaking_the_password(self):
        response = self.client.post(reverse('login'), {
            'username': 'ghost', 'password': 'hunter2-should-never-be-stored',
        })
        self.assertEqual(response.status_code, 200)
        entry = AuditLog.objects.get(action='login_failed')
        self.assertEqual(entry.category, 'login')
        self.assertEqual(entry.username, 'ghost')
        self.assertFalse(entry.succeeded)
        # 整个行对象序列化一遍，确认密码没有以任何形式落库。
        dumped = str(AuditLog.objects.values().get(pk=entry.pk))
        self.assertNotIn('hunter2', dumped)

    def test_successful_login_binds_the_user(self):
        User.objects.create_user('audit-user', password='pw-for-test')
        response = self.client.post(reverse('login'), {
            'username': 'audit-user', 'password': 'pw-for-test',
        })
        self.assertEqual(response.status_code, 302)
        entry = AuditLog.objects.get(action='login_success')
        self.assertEqual(entry.user.username, 'audit-user')
        self.assertEqual(entry.category, 'login')
        self.assertTrue(entry.succeeded)

    @override_settings(NET_LOGIN_LOCK_SECONDS=900)
    def test_a_locked_account_produces_its_own_record(self):
        for _ in range(3):
            with override_settings(NET_LOGIN_MAX_FAILURES=1):
                self.client.post(reverse('login'), {'username': 'lockee', 'password': 'x'})
        actions = list(AuditLog.objects.filter(username='lockee').values_list('action', flat=True))
        self.assertIn('login_locked', actions)


@override_settings(NET_AUDIT_LOG_ENABLED=True)
class OperationAuditTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_a_post_to_a_setting_view_is_recorded(self):
        self.client.post(reverse('inspection_profile_configure'),
                         {'name': '审计用配置', 'concurrent_workers': '2'})
        entry = AuditLog.objects.filter(category='operation').latest('created_at')
        self.assertEqual(entry.action, 'http_post')
        self.assertEqual(entry.view_name, 'inspection_profile_configure')
        self.assertEqual(entry.username, 'view-test-admin')
        self.assertIsNotNone(entry.status)

    def test_only_the_field_names_are_kept(self):
        self.client.post(reverse('inspection_profile_configure'), {
            'name': '规则名', 'concurrent_workers': '2', 'api_key': 'sk-live-should-not-be-stored',
        })
        entry = AuditLog.objects.filter(category='operation').latest('created_at')
        self.assertIn('name', entry.fields)
        self.assertNotIn('api_key', entry.fields, '看起来是机密的字段名不该进审计')
        self.assertNotIn('sk-live', str(entry.fields))

    def test_a_get_is_not_an_operation(self):
        before = AuditLog.objects.filter(category='operation').count()
        self.client.get(reverse('inspection_records'))
        self.assertEqual(AuditLog.objects.filter(category='operation').count(), before)

    def test_a_rejected_post_is_recorded_as_failed(self):
        reader = Client()
        login_reader(reader)
        response = reader.post(reverse('inspection_profile_configure'), {'ssh_concurrency': '1'})
        self.assertEqual(response.status_code, 403)
        entry = AuditLog.objects.filter(category='operation').latest('created_at')
        self.assertEqual(entry.status, 403)
        self.assertFalse(entry.succeeded)


@override_settings(NET_AUDIT_LOG_ENABLED=False)
class AuditDisabledTests(TestCase):
    def test_nothing_is_written_when_the_switch_is_off(self):
        self.client.post(reverse('login'), {'username': 'ghost', 'password': 'x'})
        login_admin(self.client)
        self.client.post(reverse('inspection_profile_configure'), {'name': 'x'})
        self.assertFalse(AuditLog.objects.exists())


@override_settings(NET_AUDIT_LOG_ENABLED=True)
class AuditRobustnessTests(TestCase):
    def test_a_broken_audit_table_does_not_break_the_login(self):
        # 取证手段坏掉，不能连累业务。这里直接让 ORM 写入抛异常。
        User.objects.create_user('resilient', password='pw-for-test')
        with patch.object(AuditLog.objects, 'create', side_effect=RuntimeError('disk full')):
            response = self.client.post(reverse('login'), {
                'username': 'resilient', 'password': 'pw-for-test',
            })
        self.assertEqual(response.status_code, 302, '审计写失败不该挡住登录')


class AuditAdminTests(TestCase):
    """审计日志能改就等于没有审计。"""

    def setUp(self):
        login_admin(self.client)
        AuditLog.objects.create(category='operation', action='http_post', username='someone')

    def test_the_changelist_is_readable(self):
        response = self.client.get(reverse('admin:net_auditlog_changelist'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'someone')

    def test_editing_is_not_offered(self):
        from django.contrib import admin as django_admin
        from net.admin.audit import AuditLogAdmin
        from django.contrib.auth.models import AnonymousUser

        model_admin = AuditLogAdmin(AuditLog, django_admin.site)
        request = type('R', (), {'user': AnonymousUser()})()
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.assertTrue(model_admin.has_view_permission(request))


@override_settings(NET_AUDIT_LOG_ENABLED=True)
class AuditRetentionTests(TestCase):
    def test_old_entries_are_removed(self):
        fresh = AuditLog.objects.create(category='login', action='login_success', username='new')
        stale = AuditLog.objects.create(category='login', action='login_success', username='old')
        AuditLog.objects.filter(pk=stale.pk).update(
            created_at=timezone.now() - timedelta(days=400))
        removed = cleanup_audit_log(180)
        self.assertEqual(removed, 1)
        self.assertTrue(AuditLog.objects.filter(pk=fresh.pk).exists())

    def test_zero_days_clears_nothing(self):
        AuditLog.objects.create(category='login', action='login_success', username='x')
        AuditLog.objects.update(created_at=timezone.now() - timedelta(days=9999))
        self.assertEqual(cleanup_audit_log(0), 0)
        self.assertTrue(AuditLog.objects.exists())
