"""就绪端点，给部署探活用。

登录页不查库，所以数据库挂了 /login/ 仍然 200，探活照样「通过」——这是部署
脚本原来只请求 /login/ 与静态文件的盲区。这里只回答一件事：Web 进程还能不能
用数据库。回 200 时没有额外内容；回 503 时给出原因，方便运维一眼看出该查哪里。

匿名可访问（探活脚本不登录），所以响应里不放任何配置、版本或错误细节。
"""
import logging

from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_safe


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
    return JsonResponse({'status': 'ok'})
