import threading
from unittest.mock import patch

from django.db import OperationalError, connection
from django.test import TransactionTestCase

from net.models import Domain_Controller_Config, TaskRun
from net.domain.sync_tasks import enqueue_domain_sync
from net.inspections.queue import claim_next_task, renew_lease
from net.inspections.worker import TaskWorker

from tests.support.lock_errors import non_lock_error, transient_lock_error


class WorkerLockRecoveryTests(TransactionTestCase):
    """锁冲突要能重试过去，三个后端都验。

    这些用例原本只在 SQLite 跑，而生产是 MariaDB：MySQL 的 1205/1213 与
    PostgreSQL 的 40001/40P01 走的是同一条重试路径，却从来没被跑过。
    """


    def test_heartbeat_retries_transient_write_lock_and_renews(self):
        Domain_Controller_Config.objects.create(host='dc.test', base_dn='DC=test', bind_username='reader')
        enqueue_domain_sync()
        task = claim_next_task('busy-test', 60)
        before = task.lease_expires_at
        busy = True

        def locked_once(execute, sql, params, many, context):
            nonlocal busy
            if busy and sql.lstrip().upper().startswith('UPDATE'):
                busy = False
                raise transient_lock_error()
            return execute(sql, params, many, context)

        with connection.execute_wrapper(locked_once):
            self.assertTrue(renew_lease(task.pk, 'busy-test', 60))
        task.refresh_from_db()
        self.assertGreater(task.lease_expires_at, before)
        self.assertEqual(task.status, TaskRun.Status.RUNNING)

    def test_constant_lock_is_bounded(self):
        Domain_Controller_Config.objects.create(host='dc.test', base_dn='DC=test', bind_username='reader')
        task = enqueue_domain_sync()
        claim_next_task('busy-test', 60)
        with (
            connection.execute_wrapper(lambda *args: (_ for _ in ()).throw(transient_lock_error())),
            self.assertRaises(OperationalError),
        ):
            renew_lease(task.pk, 'busy-test', 60)

    def test_service_continues_after_lock_and_observes_stop(self):
        worker = TaskWorker(poll_seconds=0.01)
        stop = threading.Event()
        calls = []

        def poll(event):
            calls.append(True)
            if len(calls) == 1:
                raise transient_lock_error()
            event.set()
            return False

        with patch.object(worker, 'run_once', side_effect=poll):
            worker.run_forever(stop)
        self.assertTrue(stop.is_set())

    def test_service_does_not_hide_other_database_errors(self):
        # run_forever 本来就是「单轮失败继续轮询」，不会把异常抛给调用方。
        # 这条要验的是「非锁错误按 ERROR 记完整堆栈」，不是「会抛出」。
        # 旧写法不给 stop_event 让它无限抛，日志能瞬间涨到几百 MB。
        worker = TaskWorker(poll_seconds=0.01)
        stop = threading.Event()
        calls = []

        def broken(event):
            calls.append(True)
            if len(calls) >= 2:
                event.set()
            raise non_lock_error()

        with (
            patch.object(worker, 'run_once', side_effect=broken),
            self.assertLogs('net.inspections.worker', level='ERROR') as captured,
        ):
            worker.run_forever(stop)
        self.assertEqual(len(calls), 2)
        self.assertTrue(any('单轮执行失败' in line for line in captured.output))
