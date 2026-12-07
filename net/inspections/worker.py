"""Cross-platform, lease-aware Worker for infrastructure task runs."""

from __future__ import annotations

import os
import logging
import traceback
import socket
import threading
import time
import uuid
from collections import deque
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from itertools import chain

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, connections
from django.db.models import Q

from net.models import TaskHistoryConfig, TaskRun, TaskTargetRun

from net.devices.pc.executor import execute_computer_target, persist_computer_execution_failure
from net.domain.executor import (
    aggregate_domain_operation,
    abort_password_domain_task,
    execute_domain_target,
    mark_domain_operation_running,
    persist_domain_execution_failure,
    prepare_domain_task_context,
)
from net.inspections.executor import _database_guard, execute_target, persist_execution_failure
from net.people.executor import execute_people_target, persist_people_failure
from net.access.executor import execute_access_target, persist_access_failure
from net.domain.sync_tasks import execute_domain_sync_target, persist_domain_sync_failure
from .budget import CLI_TARGET_TYPES, BudgetTimeout, cli_budget
from .queue import (
    claim_next_task,
    finish_task,
    recover_expired_tasks,
    renew_lease,
    is_transient_lock_error,
)
from .retention import (cleanup_audit_log, cleanup_inspection_records,
                        cleanup_task_history)
from .schedules import enqueue_due_schedules
from net.devices.pc.retention import cleanup_retained_logs
import contextlib


def close_stale_connections():
    """Drop idle pooled connections, but never one an open transaction is using.

    Django's close_old_connections() also closes whenever the live connection's
    autocommit differs from the setting, which is exactly the state inside an
    atomic block. Closing there silently discards the open transaction, so the next
    query fails with TransactionManagementError instead of doing its job.
    """
    for alias in connections:
        connection = connections[alias]
        if connection.in_atomic_block:
            continue
        connection.close_if_unusable_or_obsolete()


def default_worker_id():
    return f'{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:12]}'


# 每批取多少目标。远大于默认并发（threads 默认 4），把分页查询次数压到目标数的
# 1/TARGET_BATCH；同时批内快照最多 200 份驻留，峰值是 O(批大小 + 并发数)，不再是
# O(目标数)。不做成配置项：这是内存/查询次数的取舍，不是部署差异。
TARGET_BATCH = 200


def _queued_targets(task):
    """按 (created_at, pk) 顺序分批产出待执行目标，每批查完即释放。

    list() 一次会把每个目标的 target_snapshot/result_snapshot 全部反序列化并整轮
    驻留内存；几百个目标的巡检任务峰值就是 O(目标数)。这里用键集分页，每批最多
    TARGET_BATCH 行。

    不用 QuerySet.iterator()：SQLite 上未消费完的 SELECT 语句会一直持着共享锁，
    跨批次留在心跳和目标提交之间会挡住采集线程的写入；键集分页每批都走到空结果，
    语句立刻归还，也避免长事务/长游标。
    """
    last_created = last_pk = None
    while True:
        queryset = task.target_runs.filter(status=TaskRun.Status.QUEUED)
        if last_created is not None:
            # 键集分页而不是 offset：中途有目标改状态时 offset 会跳过行。
            queryset = queryset.filter(
                Q(created_at__gt=last_created)
                | Q(created_at=last_created, pk__gt=last_pk)
            )
        # SQLite 上这条读语句和采集线程的写会抢同一把库锁；执行循环里其它 DB 操作
        # 都走 _database_guard()，这里保持一致，别成为唯一一个裸读。
        with _database_guard():
            batch = list(queryset.order_by('created_at', 'pk')[:TARGET_BATCH])
        if not batch:
            return
        for target in batch:
            target.task = task  # Retain this claim generation for executor failure fencing.
            yield target
        last_created = batch[-1].created_at
        last_pk = batch[-1].pk


class _Cancellation:
    """Combine service stop with local lease loss without clearing either signal."""

    def __init__(self, stop_event):
        self.stop_event = stop_event
        self.lost_lease = threading.Event()

    def is_set(self):
        return self.lost_lease.is_set() or self.stop_event.is_set()

    def set(self):
        self.lost_lease.set()


class TaskWorker:
    """Claim one task at a time and isolate its targets in bounded threads."""

    def __init__(self, *, worker_id=None, threads=4, lease_seconds=60, poll_seconds=5):
        if not isinstance(threads, int) or isinstance(threads, bool) or threads <= 0:
            raise ValueError('threads 必须是正整数。')
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds <= 0:
            raise ValueError('lease_seconds 必须是正整数。')
        if not isinstance(poll_seconds, (int, float)) or poll_seconds <= 0:
            raise ValueError('poll_seconds 必须大于零。')
        self.worker_id = worker_id or default_worker_id()
        self.threads = threads
        self.lease_seconds = lease_seconds
        self.poll_seconds = float(poll_seconds)

    def _max_workers(self, task):
        parameters = task.parameters_snapshot if isinstance(task.parameters_snapshot, dict) else {}
        profile_limit = parameters.get(
            'concurrent_workers',
            (task.profile_snapshot or {}).get('concurrent_workers', 1),
        )
        try:
            profile_limit = int(profile_limit)
        except (TypeError, ValueError):
            profile_limit = 1
        return max(1, min(self.threads, max(1, profile_limit)))

    def _heartbeat_interval(self):
        return max(0.05, min(float(self.lease_seconds) / 3, 10.0))

    @staticmethod
    def _executor_for(task_type):
        if task_type == TaskRun.TaskType.DOMAIN_SYNC:
            return execute_domain_sync_target
        if task_type == TaskRun.TaskType.ACCESS_SYNC:
            return execute_access_target
        if task_type in TaskRun.PEOPLE_TASK_TYPES:
            return execute_people_target
        if task_type == TaskRun.TaskType.COMPUTER_ANALYSIS:
            return execute_computer_target
        return execute_target

    @staticmethod
    def _failure_persister(task_type):
        if task_type == TaskRun.TaskType.DOMAIN_SYNC:
            return persist_domain_sync_failure
        if task_type == TaskRun.TaskType.ACCESS_SYNC:
            return persist_access_failure
        if task_type in TaskRun.PEOPLE_TASK_TYPES:
            return persist_people_failure
        if task_type == TaskRun.TaskType.COMPUTER_ANALYSIS:
            return persist_computer_execution_failure
        return persist_execution_failure

    def _invoke_executor(self, target, task_type, lease_guard, domain_context):
        if task_type == TaskRun.TaskType.DOMAIN_OPERATION:
            return execute_domain_target(
                target, worker_id=self.worker_id, lease_guard=lease_guard,
                domain_context=domain_context,
            )
        executor = self._executor_for(task_type)
        if (task_type == TaskRun.TaskType.INSPECTION
                and getattr(target, 'target_type', '') in CLI_TARGET_TYPES):
            with cli_budget():
                return executor(
                    target, worker_id=self.worker_id, lease_guard=lease_guard,
                )
        return executor(target, worker_id=self.worker_id, lease_guard=lease_guard)

    def _record_budget_timeout(self, target, lease_guard):
        # 配额等不到不等于设备采集失败：这台设备根本没连过。
        # 记成 failed 会污染异常率，而且不会自动重试。保持 RUNNING
        # 不落失败态，租约到期后由 recover_expired_tasks 重新排队。
        # ponytail: 重排要等一个租约周期（默认几十秒）；如果这个等待
        # 变得显眼，再给 TaskTargetRun 加显式的 defer（改回 QUEUED +
        # available_at 退避），现在不值得为它加一层状态。
        if lease_guard.is_set():
            return
        logging.getLogger(__name__).warning(
            'task=%s target=%s: 等待命令行并发配额超时，本次未执行，等租约重排',
            target.task_id, target.pk,
        )
        # 只写日志的话，DB 里完全看不出这台设备是「没排上队」而不是
        # 「连不上」——最终会被记成「租约过期」。把这句落到 error_message，
        # 至少界面上能看出真实原因。
        try:
            # 直接 update：这里不该触发 full_clean，也不能因为校验失败
            # 把「没排上队」变成另一个异常。
            TaskTargetRun.objects.filter(pk=target.pk).update(
                error_message='等待命令行并发配额超时，本次未执行；'
                              '租约到期后会自动重排。')
        except Exception:
            logging.getLogger(__name__).exception(
                '记录配额超时原因失败 target=%s', target.pk)

    @staticmethod
    def _log_execution_failure(target, exc):
        """Report the failure here and return the message that is safe to persist."""
        database_message = ''
        if isinstance(exc, OperationalError):
            if is_transient_lock_error(exc):
                database_message = 'SQLite 数据库被占用，请稍后重试。'
            elif any(text in str(exc).lower() for text in ('no such table', 'no such column')):
                database_message = '数据库结构与代码不一致，请对当前运行数据库执行迁移。'
            else:
                database_message = '数据库操作失败，请查看 Worker 控制台定位信息。'
            # Preserve call sites, but never log SQL parameters or raw DB errors
            # which may contain imported personal data or credentials.
            logging.getLogger(__name__).error(
                'task=%s target=%s: %s\n%s', target.task_id, target.pk,
                database_message, ''.join(traceback.format_tb(exc.__traceback__)),
            )
        else:
            # A non-database failure here is a code defect (TypeError, KeyError, ...).
            # It used to be persisted as a task message and never logged, so one
            # mistyped field silently failed every target with no traceback.
            logging.getLogger(__name__).exception(
                'task=%s target=%s raised %s while executing', target.task_id,
                target.pk, type(exc).__name__,
            )
        return database_message

    def _persist_execution_failure(
        self, target, task_type, lease_guard, domain_context, database_message, exc,
    ):
        try:
            if task_type == TaskRun.TaskType.DOMAIN_OPERATION:
                return persist_domain_execution_failure(
                    target, worker_id=self.worker_id,
                    error='域控目标执行失败。', lease_guard=lease_guard,
                    domain_context=domain_context,
                )
            persist_failure = self._failure_persister(task_type)
            return persist_failure(
                target, worker_id=self.worker_id,
                error=database_message or f'目标执行或结果保存失败（{type(exc).__name__}）',
                lease_guard=lease_guard,
            )
        except Exception:
            # 失败状态本身写不进去时最不能静默：target 会停在 RUNNING，
            # 三次租约过期后被标成「租约过期」，真实原因彻底丢失。
            logging.getLogger(__name__).exception(
                'task=%s target=%s: 写入失败状态时出错',
                target.task_id, target.pk,
            )
            return None

    def _run_target(self, target, task_type, lease_guard, domain_context=None):
        """Each pool invocation owns and closes only its thread-local connections."""
        try:
            close_stale_connections()
            if lease_guard.is_set():
                return
            try:
                return self._invoke_executor(target, task_type, lease_guard, domain_context)
            except BudgetTimeout:
                self._record_budget_timeout(target, lease_guard)
                return None
            except Exception as exc:
                database_message = self._log_execution_failure(target, exc)
                if lease_guard.is_set():
                    return None
                return self._persist_execution_failure(
                    target, task_type, lease_guard, domain_context, database_message, exc,
                )
        finally:
            try:
                close_stale_connections()
            finally:
                if not connection.in_atomic_block:
                    connections.close_all()

    def _prepare_claim(self, task, stop_event):
        """Materialise this claim generation's targets and domain context, or None when aborted."""
        domain_task = task.task_type == TaskRun.TaskType.DOMAIN_OPERATION
        # 域控目标提交时要跨候选扫描“同一个 DN 不能并发”，DN 约束的正确性依赖看得
        # 到后面所有候选；一个域的目标数通常很小，所以域控保留一次性物化，不把 DN
        # 语义和分批混在一起。非域控任务没有这个约束，按批取目标。
        remaining = deque()
        target_source = None
        if domain_task:
            remaining = deque(
                task.target_runs.filter(status=TaskRun.Status.QUEUED)
                .order_by('created_at', 'pk')
            )
            for target in remaining:
                target.task = task  # Retain this claim generation for executor failure fencing.
        else:
            target_source = _queued_targets(task)
        lease_guard = _Cancellation(stop_event)
        domain_context = None
        if domain_task and not lease_guard.is_set():
            try:
                domain_context = prepare_domain_task_context(
                    task,
                    worker_id=self.worker_id,
                    claim_generation=task.attempt_count,
                )
            except ValidationError:
                # All targets become terminal through the normal, lease-fenced
                # failure path; password text/ciphertext is never retained.
                domain_context = None
            if lease_guard.is_set():
                self._abort_domain_password(task, domain_context)
                return None
            if not mark_domain_operation_running(
                task,
                worker_id=self.worker_id,
                claim_generation=task.attempt_count,
            ):
                return None
        return remaining, target_source, lease_guard, domain_context, domain_task

    def _abort_domain_password(self, task, domain_context):
        if domain_context is not None and domain_context.password:
            abort_password_domain_task(
                task,
                worker_id=self.worker_id,
                claim_generation=domain_context.task_attempt,
            )

    @staticmethod
    def _first_target_state(domain_task, remaining, target_source):
        """Only the first batch coming up empty means "nothing to do"; a drained stream means done."""
        if domain_task:
            return not remaining, target_source
        first_target = next(target_source, None)
        if first_target is None:
            return True, target_source
        # 只有「第一批就取不到目标」才等于原来的 not target_runs。中途批次取空
        # 只说明目标流走完了，不能拿来提前 finish——已提交但未完成的 future
        # 还会被 executor.shutdown 等回来。
        return False, chain((first_target,), target_source)

    def _finish_claimed_task(self, task):
        try:
            with _database_guard():
                finished = finish_task(task.pk, self.worker_id)
            if task.task_type == TaskRun.TaskType.DOMAIN_OPERATION:
                aggregate_domain_operation(finished)
        except ValidationError:
            # A lost or expired lease cannot aggregate or overwrite this task.
            pass

    def _drain_pending(self, task, pending, active_domain_dns, lease_guard, submit_available):
        heartbeat_at = time.monotonic() + self._heartbeat_interval()
        try:
            submit_available()
            while pending:
                if lease_guard.is_set():
                    for future in pending:
                        future.cancel()
                timeout = (0.1 if lease_guard.is_set() else
                           min(0.1, max(0, heartbeat_at - time.monotonic())))
                completed, _ignored = wait(
                    pending,
                    timeout=timeout,
                    return_when=FIRST_COMPLETED,
                )
                for future in completed:
                    _target, target_dn = pending.pop(future)
                    if target_dn:
                        active_domain_dns.discard(target_dn)
                    with contextlib.suppress(CancelledError):
                        future.result()
                if not lease_guard.is_set() and time.monotonic() >= heartbeat_at:
                    with _database_guard():
                        renewed = renew_lease(task.pk, self.worker_id, self.lease_seconds)
                    if not renewed:
                        lease_guard.set()
                    heartbeat_at = time.monotonic() + self._heartbeat_interval()
                submit_available()
            if not lease_guard.is_set():
                self._finish_claimed_task(task)
        except BaseException:
            lease_guard.set()
            raise

    def _execute_claimed_task(self, task, stop_event):
        claim = self._prepare_claim(task, stop_event)
        if claim is None:
            return
        remaining, target_source, lease_guard, domain_context, domain_task = claim
        empty, target_source = self._first_target_state(domain_task, remaining, target_source)
        if empty and not stop_event.is_set():
            self._finish_claimed_task(task)
            return

        limit = self._max_workers(task)
        executor = ThreadPoolExecutor(max_workers=limit)
        pending = {}
        active_domain_dns = set()

        def domain_dn(target):
            if task.task_type != TaskRun.TaskType.DOMAIN_OPERATION:
                return ''
            snapshot = target.target_snapshot if isinstance(target.target_snapshot, dict) else {}
            value = snapshot.get('distinguished_name')
            return value.casefold() if isinstance(value, str) else ''

        def submit_available():
            # Do not put the entire task into the executor's unbounded pending queue.
            while len(pending) < limit and not lease_guard.is_set():
                if domain_task:
                    # 域控任务同一个 DN 不能并发两个目标，只能线性找一个可提交的。
                    # 目标数通常很小，这里保持原来的扫描语义。
                    target_index = next((
                        index for index, candidate in enumerate(remaining)
                        if not domain_dn(candidate)
                        or domain_dn(candidate) not in active_domain_dns
                    ), None)
                    if target_index is None:
                        break
                    target = remaining[target_index]
                    del remaining[target_index]
                else:
                    # 其余任务没有任何 DN 约束：下一个可提交的就是目标流里的下一个，
                    # 顺序由 _queued_targets 的 (created_at, pk) 保证。已提交的目标
                    # 已经离开目标流，future 完成后再调这里不会重复提交。
                    target = next(target_source, None)
                    # 取目标现在是一次 DB 查询，租约可能在查询期间丢失；循环顶部的
                    # 检查不足以覆盖这段窗口，取回后再确认一次再提交。
                    if target is None or lease_guard.is_set():
                        break
                target_dn = domain_dn(target)
                if target_dn:
                    active_domain_dns.add(target_dn)
                future = executor.submit(
                    self._run_target, target, task.task_type, lease_guard, domain_context,
                )
                pending[future] = (target, target_dn)

        try:
            self._drain_pending(task, pending, active_domain_dns, lease_guard, submit_available)
        finally:
            # Python cannot kill a running thread. Stop writes/renewals, cancel
            # pending work, and wait for bounded protocol calls to actually end.
            executor.shutdown(wait=True, cancel_futures=True)
            if domain_task and lease_guard.is_set():
                self._abort_domain_password(task, domain_context)
            domain_context = None

    @staticmethod
    def _stopped(stop_event, maintenance_stop=None):
        return stop_event.is_set() or (maintenance_stop is not None and maintenance_stop.is_set())

    def _maintenance_cycle(self, stop_event, maintenance_stop=None, *, schedule=True):
        """Run one maintenance pass without blocking target lease heartbeats."""
        if self._stopped(stop_event, maintenance_stop):
            return False
        if schedule:
            with _database_guard():
                cleanup_retained_logs(limit=self.threads * 4)
                cleanup_inspection_records(limit=self.threads * 10)
                cleanup_task_history(TaskHistoryConfig.current_days(),
                                     limit=self.threads * 10)
                cleanup_audit_log(settings.NET_AUDIT_LOG_RETENTION_DAYS,
                                  limit=self.threads * 25)
                if self._stopped(stop_event, maintenance_stop):
                    return False
                enqueue_due_schedules()
        if self._stopped(stop_event, maintenance_stop):
            return False
        from net.alerts.service import deliver_due_alerts, reconcile_terminal_targets
        from net.alerts.task_summaries import reconcile_terminal_tasks
        reconcile_terminal_targets(limit=max(1, self.threads * 8))
        if self._stopped(stop_event, maintenance_stop):
            return False
        reconcile_terminal_tasks(limit=max(1, self.threads * 8))
        if self._stopped(stop_event, maintenance_stop):
            return False
        return bool(deliver_due_alerts(limit=self.threads))

    def _maintenance_loop(self, stop_event, maintenance_stop):
        """Own and close one thread-local DB connection during a long task."""
        try:
            while not self._stopped(stop_event, maintenance_stop):
                try:
                    close_stale_connections()
                    self._maintenance_cycle(stop_event, maintenance_stop)
                except OperationalError as exc:
                    if not is_transient_lock_error(exc):
                        logging.getLogger(__name__).exception('Worker maintenance database operation failed.')
                except Exception:
                    logging.getLogger(__name__).exception('Worker maintenance operation failed.')
                finally:
                    if not connection.in_atomic_block:
                        connections.close_all()
                if maintenance_stop.wait(self.poll_seconds):
                    break
        finally:
            if not connection.in_atomic_block:
                connections.close_all()

    def run_once(self, stop_event=None):
        """Claim at most one task while servicing schedules and alerts."""
        stop_event = stop_event if stop_event is not None else threading.Event()
        maintenance_stop = threading.Event()
        maintenance_thread = None
        handoffs = []
        task = None
        try:
            close_stale_connections()
            if stop_event.is_set():
                return False
            handoffs = 0
            task = None
            with _database_guard():
                # 维护作业是尽力而为：清理/对账/排计划里任何一条抛错都不能连累
                # 认领任务。以前这里没有边界，一条 ValidationError 或 IntegrityError
                # 就会冒到 run_forever 之外把整个 worker 打死，队列和告警一起停。
                try:
                    recover_expired_tasks()
                    handoffs = cleanup_retained_logs(limit=self.threads * 4)
                    cleanup_inspection_records(limit=self.threads * 10)
                    cleanup_task_history(TaskHistoryConfig.current_days(),
                                         limit=self.threads * 10)
                    cleanup_audit_log(settings.NET_AUDIT_LOG_RETENTION_DAYS,
                                      limit=self.threads * 25)
                except Exception:
                    logging.getLogger(__name__).exception('后台清理失败，本轮跳过')
                if stop_event.is_set():
                    return False
                try:
                    enqueue_due_schedules()
                except Exception:
                    logging.getLogger(__name__).exception('到期计划入队失败，本轮跳过')
                if stop_event.is_set():
                    return False
                task = claim_next_task(self.worker_id, self.lease_seconds)
            if task is None:
                return self._maintenance_cycle(stop_event, schedule=False) or bool(handoffs)
            maintenance_thread = threading.Thread(
                target=self._maintenance_loop,
                args=(stop_event, maintenance_stop),
                name=f'task-maintenance-{self.worker_id}', daemon=True,
            )
            maintenance_thread.start()
            self._execute_claimed_task(task, stop_event)
            return True
        finally:
            try:
                maintenance_stop.set()
                if maintenance_thread is not None:
                    maintenance_thread.join()
                if task is not None and not stop_event.is_set():
                    # Preserve --once's final alert reconciliation without another
                    # schedule scan or a second task claim.
                    self._maintenance_cycle(stop_event, schedule=False)
            finally:
                try:
                    close_stale_connections()
                finally:
                    # 同 close_stale_connections：事务进行中关连接会丢保存点，
                    # 之后每条查询都会变成 TransactionManagementError。
                    if not connection.in_atomic_block:
                        connections.close_all()

    def run_forever(self, stop_event=None):
        """Poll until the optional event is set; portable to Windows and Linux."""
        stop_event = stop_event if stop_event is not None else threading.Event()
        while not stop_event.is_set():
            try:
                handled = self.run_once(stop_event)
            except Exception as exc:
                logger = logging.getLogger(__name__)
                if isinstance(exc, OperationalError) and is_transient_lock_error(exc):
                    # _execute_claimed_task fences targets before propagating;
                    # run_once closes connections. Expired work is recovered later.
                    logger.warning(
                        '数据库正忙（锁冲突），Worker 将稍后重试；未完成任务按租约机制恢复。')
                else:
                    # 单轮失败不该带走整个进程：记录后按 poll 间隔继续。
                    # 只有 KeyboardInterrupt/SystemExit 这类 BaseException 会穿出去。
                    logger.exception('Worker 单轮执行失败，稍后重试')
                handled = False
            if not handled:
                stop_event.wait(self.poll_seconds)
