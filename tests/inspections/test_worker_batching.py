"""Lease and submission-order regressions for a task's target stream.

These pin down the invariants that a batched target fetch must preserve:

1. every queued target is submitted exactly once, even across many
   `submit_available()` rounds triggered by completed futures;
2. a lost lease stops new submissions at once and cancels already-submitted,
   not-yet-started futures;
3. submission follows `(created_at, pk)`;
4. every submitted target carries the claim generation (`target.task`) used for
   executor failure fencing, and still does when the fetch is paginated.

Transport executors are faked; the pool, deque/paging and lease logic are real.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.test import TransactionTestCase
from django.utils import timezone

from net.models import InspectionProfile, Server
from net.inspections.queue import claim_next_task, enqueue_task
from net.inspections.worker import TaskWorker


def _wait_for(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        threading.Event().wait(0.01)
    return predicate()


class TargetSubmissionTests(TransactionTestCase):
    """Behavior of _execute_claimed_task's target stream, independent of its storage."""

    def make_task(self, count=2, concurrency=1):
        profile = InspectionProfile.objects.create(
            name='batching', device_type='server', selected_items=['cpu'],
            concurrent_workers=concurrency,
        )
        assets = [Server.objects.create(ip=f'198.51.100.{10 + number}', username='reader',
                                        password='password')
                  for number in range(count)]
        return enqueue_task(profile, [asset.pk for asset in assets], 'manual')

    def expected_targets(self, task):
        return list(task.target_runs.order_by('created_at', 'pk')
                    .values_list('pk', flat=True))

    def run_task(self, task, worker):
        with patch('net.inspections.worker.renew_lease', return_value=True), \
                patch('net.alerts.service.reconcile_terminal_targets'), \
                patch('net.alerts.task_summaries.reconcile_terminal_tasks'):
            worker._execute_claimed_task(task, threading.Event())

    def test_each_target_is_submitted_exactly_once(self):
        """同一批目标，future 完成后再调 submit_available() 不能重复提交。

        concurrency=3 让每轮 submit_available() 一次提交多个，一个任务要走完多轮；
        如果已提交的目标还留在待取队列里，这里会看到重复 pk。
        """
        task = self.make_task(count=10, concurrency=3)
        claimed = claim_next_task('exactly-once', 1)
        submitted = []
        worker = TaskWorker(worker_id='exactly-once', threads=3, poll_seconds=0.01)

        def record(target, *_args, **_kwargs):
            submitted.append(target.pk)

        with patch('net.inspections.worker.execute_target', side_effect=record):
            self.run_task(claimed, worker)

        expected = self.expected_targets(task)
        self.assertEqual(sorted(submitted), sorted(expected))
        self.assertEqual(len(submitted), len(set(submitted)), '同一个目标被提交了多次')
        self.assertEqual(len(submitted), len(expected))

    def test_lease_lost_stops_submissions_and_cancels_queued_futures(self):
        """租约中途丢失后不能再提交新目标，已入池但未开跑的 future 要被取消。

        真实 1 线程池 + 任务并发度 2：Worker 会往池里放 2 个 future，只有第一个
        真正开跑，第二个一直未启动。续租返回 False 之后，第二个必须被 cancel，
        且剩下 6 个目标一个都不能再提交。
        """
        task = self.make_task(count=8, concurrency=2)
        expected = self.expected_targets(task)
        # 认领和执行必须同一线程（和生产 run_once 一致）：跨线程时新连接看不到
        # 主线程刚入队的目标，会把空目标误解成「没事可做」。
        claimed = []
        stop = threading.Event()
        entered, release = threading.Event(), threading.Event()
        renewals, submitted, futures = [], [], []
        worker = TaskWorker(worker_id='lease-lost', threads=2, lease_seconds=1, poll_seconds=0.01)

        def blocking_target(target, *_args, **_kwargs):
            entered.set()
            release.wait(10)

        def constrained_pool(**_kwargs):
            pool = ThreadPoolExecutor(max_workers=1)
            submit = pool.submit

            def capture(*args, **options):
                future = submit(*args, **options)
                futures.append(future)
                submitted.append(args[1].pk)
                return future

            pool.submit = capture
            return pool

        def renewal(*_args, **_kwargs):
            renewals.append(1)
            return False

        errors = []

        def run():
            try:
                task_run = claim_next_task('lease-lost', 1)
                claimed.append(task_run)
                worker._execute_claimed_task(task_run, stop)
            except BaseException as exc:  # surfaced in the assertions below
                errors.append(exc)
                raise

        runner = threading.Thread(target=run, daemon=True)
        try:
            with patch('net.inspections.worker.ThreadPoolExecutor', side_effect=constrained_pool), \
                    patch('net.inspections.worker.execute_target', side_effect=blocking_target), \
                    patch('net.inspections.worker.renew_lease', side_effect=renewal), \
                    patch('net.alerts.service.reconcile_terminal_targets'), \
                    patch('net.alerts.task_summaries.reconcile_terminal_tasks'):
                runner.start()
                self.assertTrue(entered.wait(5),
                                f'第一个目标没有开始执行: errors={errors!r} submitted={submitted!r}')
                self.assertTrue(_wait_for(lambda: bool(renewals), 5), '续租没有被调用')
                # 失败续租把 lease_guard 置位后，未启动的 future 必须被取消。
                self.assertTrue(
                    _wait_for(lambda: len(futures) == 2 and futures[1].cancelled(), 5),
                    '租约丢失后未启动的 future 没有被取消',
                )
                self.assertEqual(len(submitted), 2, '租约丢失后仍然提交了新目标')
                self.assertEqual(submitted[0], expected[0])
        finally:
            release.set()
            runner.join(10)

        self.assertFalse(runner.is_alive(), '目标执行没有被放行结束')
        self.assertEqual(len(submitted), 2, '租约丢失后仍然提交了新目标')
        self.assertTrue(futures[1].cancelled())
        self.assertEqual(len(claimed), 1)
        claimed[0].refresh_from_db()
        self.assertEqual(claimed[0].status, 'running', '租约丢失的任务不能被 finish_task 收尾')

    def test_queued_targets_are_submitted_in_created_at_pk_order(self):
        """非域控任务没有 DN 约束，提交必须严格按 created_at, pk 顺序。"""
        task = self.make_task(count=12)
        expected = self.expected_targets(task)
        claimed = claim_next_task('submit-order', 1)
        submitted = []
        worker = TaskWorker(worker_id='submit-order', threads=2, poll_seconds=0.01)

        def record(target, *_args, **_kwargs):
            submitted.append(target.pk)

        with patch('net.inspections.worker.execute_target', side_effect=record):
            self.run_task(claimed, worker)

        self.assertEqual(submitted, expected)

    def test_every_submitted_target_carries_the_claim_generation(self):
        """执行失败围栏依赖 target.task 指回本次认领代际；分批取也不能丢。"""
        task = self.make_task(count=6)
        claimed = claim_next_task('fencing', 1)
        observed = []
        worker = TaskWorker(worker_id='fencing', threads=2, poll_seconds=0.01)

        def record(target, *_args, **_kwargs):
            observed.append(target)

        with patch('net.inspections.worker.execute_target', side_effect=record):
            self.run_task(claimed, worker)

        self.assertEqual(len(observed), 6)
        for target in observed:
            self.assertIs(target.task, claimed, '提交的目标没有挂上本次认领的 task')
            self.assertEqual(target.task_id, claimed.pk)
            self.assertEqual(target.task.attempt_count, claimed.attempt_count)

    def test_equal_created_at_targets_paginate_by_pk_without_gaps(self):
        """created_at 相同（批量入队同一微秒）时只能靠 pk 续页，最容易漏目标或重复。

        键集分页的第二段条件 `created_at=上次最后一条 AND pk > 上次最后一条 pk`
        只有在这里才会生效：目标全部压到同一个 created_at，每批 3 条取 7 条。
        """
        task = self.make_task(count=7)
        stamp = timezone.now()
        task.target_runs.update(created_at=stamp)
        expected = list(task.target_runs.order_by('created_at', 'pk')
                        .values_list('pk', flat=True))
        claimed = claim_next_task('equal-created-at', 1)
        submitted = []
        worker = TaskWorker(worker_id='equal-created-at', threads=2, poll_seconds=0.01)

        def record(target, *_args, **_kwargs):
            submitted.append(target.pk)

        with patch('net.inspections.worker.TARGET_BATCH', 3), \
                patch('net.inspections.worker.execute_target', side_effect=record):
            self.run_task(claimed, worker)

        self.assertEqual(submitted, expected)

    def test_order_and_uniqueness_survive_batch_boundaries(self):
        """跨批次边界时不能漏目标、不能重复、不能乱序。

        TARGET_BATCH 收成 4 才需要一批以上；实现一次性物化时这个 patch 无处生效，
        用例仍然通过——它固定的是行为，不是实现。
        """
        task = self.make_task(count=11)
        expected = self.expected_targets(task)
        claimed = claim_next_task('batch-boundary', 1)
        submitted = []
        worker = TaskWorker(worker_id='batch-boundary', threads=2, poll_seconds=0.01)

        def record(target, *_args, **_kwargs):
            submitted.append(target.pk)

        with patch('net.inspections.worker.TARGET_BATCH', 4, create=True), \
                patch('net.inspections.worker.execute_target', side_effect=record):
            self.run_task(claimed, worker)

        self.assertEqual(submitted, expected)
