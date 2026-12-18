"""任务与目标的行锁顺序：先任务、后目标，避免和 finish_task 互相等待。"""
import threading
import time

from django.db import OperationalError, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from net.alerts.service import process_target_findings
from net.inspections.queue import enqueue_task
from net.models import InspectionProfile, Server, TaskRun, TaskTargetRun


class TargetLockOrderTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('需要 PostgreSQL 的行锁与死锁检测')
        profile = InspectionProfile.objects.create(
            name='锁顺序', device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['cpu'],
        )
        server = Server.objects.create(name='LOCK-SRV', ip='192.0.2.232')
        task = enqueue_task(profile, [server.pk], TaskRun.Source.MANUAL)
        self.target = task.target_runs.get()
        now = timezone.now()
        TaskRun.objects.filter(pk=task.pk).update(
            status=TaskRun.Status.FAILED, active_scope_key=None, progress=100,
            completed_targets=1, successful_targets=0, failed_targets=1, finished_at=now,
        )
        TaskTargetRun.objects.filter(pk=self.target.pk).update(
            status=TaskRun.Status.FAILED, started_at=now, finished_at=now,
        )
        self.target.refresh_from_db()
        self.task = TaskRun.objects.get(pk=task.pk)

    def test_target_processing_locks_the_task_row_before_the_target_row(self):
        finding = {
            'key': 'inspection.cpu', 'severity': 'warning',
            'title': 'CPU 使用率过高', 'detail': '连续 5 分钟超过 90%', 'state': 'abnormal',
        }
        outcome = {}

        def process():
            try:
                process_target_findings(self.target, [finding])
            except Exception as exc:
                outcome['error'] = exc
            finally:
                connections.close_all()

        with transaction.atomic():
            # 模拟 finish_task：先锁任务行，再锁目标行。
            TaskRun.objects.select_for_update().get(pk=self.task.pk)
            thread = threading.Thread(target=process)
            thread.start()
            time.sleep(0.3)
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1s'")
            try:
                TaskTargetRun.objects.select_for_update().get(pk=self.target.pk)
            except OperationalError as exc:
                thread.join(5)
                self.fail('目标处理没有先锁任务行，和 finish_task 形成死锁：%r' % exc)
        thread.join(5)
        self.assertFalse(thread.is_alive(), '目标处理线程未在 5 秒内结束')
        self.assertNotIn('error', outcome)