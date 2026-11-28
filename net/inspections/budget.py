"""Process-local cap on simultaneous device CLI sessions.

A profile's ``concurrent_workers`` bounds one task only. Two inspection tasks
running together — or one profile set to a large value — can exhaust every VTY
line on the devices being polled, and the symptom is mass authentication
failures rather than an obvious concurrency problem.

ponytail: the semaphore is process-local, so N worker processes allow N times
the configured budget. That ceiling is deliberate; a Redis counter is the
upgrade path once multi-process deployments need a true global limit.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

from django.conf import settings
from django.db import DatabaseError

DEFAULT_CONCURRENCY = 10
# 页面输入框的上限。再大就只是把交换机 VTY 占满，出了问题更难排队。
MAX_CONCURRENCY = 200
DEFAULT_WAIT_SECONDS = 300
# Weak-current devices reach SNMP/HTTP but never open an interactive CLI session.
CLI_TARGET_TYPES = frozenset({'network_device', 'server'})

_lock = threading.Lock()
_semaphore = None


class BudgetTimeout(RuntimeError):
    """A target waited too long for a free CLI session slot."""


def parse_limit(value):
    """表单值 → 1..MAX_CONCURRENCY 的整数；留空或越界返回 None（视为没填）。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= MAX_CONCURRENCY else None


def limit():
    """Effective session cap: 页面保存值 → NET_SSH_CONCURRENCY → 默认 10.

    弹窗回显和信号量都走这里，避免「页面显示一个数、实际按另一个数限流」。
    数据库暂时不可用时按环境变量跑，而不是让每个会话都失败。
    """
    from net.models import TaskHistoryConfig

    try:
        saved = parse_limit(getattr(TaskHistoryConfig.load(), 'ssh_concurrency', None))
    except DatabaseError:
        saved = None
    if saved is not None:
        return saved
    raw = getattr(settings, 'NET_SSH_CONCURRENCY', DEFAULT_CONCURRENCY)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_CONCURRENCY
    return max(1, value)


def reset():
    """Drop the cached semaphore so a changed setting takes effect (tests)."""
    global _semaphore
    with _lock:
        _semaphore = None


def _current():
    global _semaphore
    if _semaphore is None:
        with _lock:
            if _semaphore is None:
                _semaphore = threading.BoundedSemaphore(limit())
    return _semaphore


@contextmanager
def cli_budget(*, timeout=DEFAULT_WAIT_SECONDS):
    """Hold one session slot for the duration of a target execution."""
    semaphore = _current()
    if not semaphore.acquire(timeout=timeout):
        raise BudgetTimeout(
            f'等待设备命令行并发配额超过 {timeout:g} 秒（上限 {limit()}）。'
            '可调低巡检并发，或在「巡检配置」里调高全局会话上限。'
        )
    try:
        yield
    finally:
        semaphore.release()
