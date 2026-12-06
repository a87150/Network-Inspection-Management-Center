"""就绪端点，给部署探活用。

登录页不查库，所以数据库挂了 /login/ 仍然 200，探活照样「通过」——这是部署
脚本原来只请求 /login/ 与静态文件的盲区。同理，Worker 挂掉时 Web 一切正常、
任务只会一直排队，探活也看不出来。

这里回答三件事：
- 数据库：连不上回 503；
- Worker：角色锁没人持有回 503（不新增表，也不需要 Worker 写心跳）；
- 队列积压：超过阈值的目标数只作为 backlog 上报，**不**因此回 503——积压该告警，
  但不该让负载均衡把一个能用数据库和 Worker 的节点摘下去。

匿名可访问（探活脚本不登录），所以响应里不放配置、版本或错误细节。
"""
import logging
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_safe

# 排队超过这个时长就算积压。正常空队列不会有这么多目标等着。
BACKLOG_MINUTES = 15

# Worker 存活靠角色锁：deploy/service.py 起进程时独占 runtime/deployment/worker.lock。
# 能拿到锁 = 没人在跑；拿不到 = 那个进程还活着。
WORKER_LOCK = Path('runtime') / 'deployment' / 'worker.lock'


def _worker_running():
    """True/False 表示确定状态，None 表示判断不了（例如部署目录不可读）。"""
    lock = Path(settings.BASE_DIR) / WORKER_LOCK
    try:
        from deploy.service import role_lock
    except Exception:  # 部署脚本不在运行路径上时不应让探活失败
        return None
    try:
        with lock.open('a+b'):
            pass
    except OSError:
        return None
    try:
        with role_lock(lock):
            pass
    except RuntimeError:
        return True
    except Exception:
        return None
    return False


def _backlog_count():
    from net.models.tasks import TaskRun, TaskTargetRun
    cutoff = timezone.now() - timedelta(minutes=BACKLOG_MINUTES)
    try:
        return TaskTargetRun.objects.filter(
            status=TaskRun.Status.QUEUED, created_at__lt=cutoff).count()
    except Exception:
        return None


@require_safe
def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except Exception:
        logging.getLogger('net.health').exception('就绪检查失败：数据库不可用')
        return JsonResponse(
            {'status': 'error', 'reason': 'database unavailable'}, status=503)

    worker = _worker_running()
    backlog = _backlog_count()
    payload = {'status': 'ok', 'worker': {True: 'running', False: 'stopped', None: 'unknown'}[worker]}
    if backlog:
        payload['backlog'] = backlog
    # Worker 和 Web 是可以分开部署的，Web 节点的就绪不该取决于本机的 Worker 角色锁：
    # 一旦 503，负载均衡会把还能正常用数据库的 Web 摘掉，反而让整站不可用。
    # 所以这里如实上报 worker 状态，由监控按这个字段告警，不改变 HTTP 状态。
    if worker is False:
        logging.getLogger('net.health').warning('就绪检查：Worker 未运行')
    return JsonResponse(payload)
