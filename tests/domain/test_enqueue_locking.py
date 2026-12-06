from unittest.mock import patch
import sqlite3

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from net.domain.tasks import enqueue_domain_operation
from net.models import Domain_Account, Domain_Controller_Config, DomainOperation, TaskRun, TaskTargetRun

from tests.support.lock_errors import non_lock_error, transient_lock_error


class DomainEnqueueLockingTests(TransactionTestCase):
    def setUp(self):
        # 只有「先拿写锁」和「真实 sqlite3 并发」这两条是 SQLite 专属，跳过判断
        # 放在具体方法里；注入式重试用例在 MySQL/PostgreSQL 上同样要跑。
        self.user = get_user_model().objects.create_user(username='lock-admin', is_staff=True)
        Domain_Controller_Config.objects.create(base_dn='DC=example,DC=test')
        self.account = Domain_Account.objects.create(login_name='fixture', is_active=False,
            distinguished_name='CN=Fixture,OU=Users,DC=example,DC=test')

    def enqueue(self):
        return enqueue_domain_operation(requested_by=self.user, object_type='account', action='enable',
            target_ids=[str(self.account.pk)], parameters={})

    def test_acquires_sqlite_write_lock_before_reading_task_state(self):
        if connection.vendor != 'sqlite':
            self.skipTest('先拿写锁是 SQLite 才有的步骤')
        sql = []
        def capture(execute, statement, params, many, context):
            sql.append(statement)
            return execute(statement, params, many, context)
        with connection.execute_wrapper(capture):
            operation = self.enqueue()
        statements = [item for item in sql if item.lstrip().upper().startswith(('SELECT', 'UPDATE', 'INSERT'))]
        self.assertTrue(statements[0].lstrip().upper().startswith('UPDATE'), statements[0])
        self.assertEqual(operation.task.status, 'queued')

    def test_transient_busy_rolls_back_and_recreates_one_complete_task(self):
        original = TaskTargetRun.save
        attempts = []
        def fail_after_insert(target, *args, **kwargs):
            original(target, *args, **kwargs)
            attempts.append(target.pk)
            if len(attempts) == 1:
                raise transient_lock_error()
        with patch.object(TaskTargetRun, 'save', fail_after_insert):
            operation = self.enqueue()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(TaskRun.objects.count(), 1)
        self.assertEqual(DomainOperation.objects.count(), 1)
        self.assertEqual(TaskTargetRun.objects.count(), 1)
        self.assertEqual(operation.task.target_runs.get().target_id, str(self.account.pk))

    def test_independent_sqlite_writer_cannot_interleave_after_first_read(self):
        if connection.vendor != 'sqlite':
            self.skipTest('需要真实 sqlite3 第二连接')
        other = sqlite3.connect(connection.settings_dict['NAME'], uri=True, timeout=0)
        attempted = []
        def contend(execute, statement, params, many, context):
            if not attempted and statement.lstrip().upper().startswith('SELECT'):
                try:
                    other.execute('BEGIN IMMEDIATE')
                except sqlite3.OperationalError as exc:
                    self.assertIn(exc.sqlite_errorcode & 255, (5, 6))
                    attempted.append('blocked')
                else:
                    attempted.append('acquired')
            return execute(statement, params, many, context)
        try:
            with connection.execute_wrapper(contend):
                operation = self.enqueue()
            self.assertEqual(attempted, ['blocked'])
            self.assertEqual(operation.task.target_runs.count(), 1)
        finally:
            other.rollback()
            other.close()

    def test_persistent_busy_is_bounded_and_leaves_no_partial_task(self):
        with (
            patch.object(TaskRun, 'save', side_effect=transient_lock_error()) as save,
            self.assertRaises(OperationalError),
        ):
            self.enqueue()
        self.assertEqual(save.call_count, 3)
        self.assertEqual(TaskRun.objects.count(), 0)
        self.assertEqual(DomainOperation.objects.count(), 0)

    def test_other_errors_and_outer_transactions_are_not_replayed(self):
        # 两种情况都不该重试：不是锁冲突，以及锁冲突但事务由调用方掌管。
        for error, label in ((non_lock_error(), '非锁错误'),
                             (transient_lock_error(), '调用方事务内')):
            with self.subTest(label), patch.object(
                    TaskRun, 'save', side_effect=error) as save:
                with self.assertRaises(OperationalError), transaction.atomic():
                    self.enqueue()
                self.assertEqual(save.call_count, 1)

    def test_busy_post_shows_actionable_message_instead_of_http_500(self):
        self.client.force_login(self.user)
        with patch('domain.operations.enqueue_domain_operation', side_effect=transient_lock_error()):
            response = self.client.post(reverse('domain_operation_create'), {
                'object_type': 'account', 'action': 'enable', 'target_ids': [str(self.account.pk)],
            }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '数据库正忙')
        self.assertContains(response, '未创建')
        self.assertEqual(TaskRun.objects.count(), 0)
