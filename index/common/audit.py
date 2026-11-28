"""操作审计与登录日志的落库入口。

三条规则，都是踩过才知道要写下来的：

1. **审计失败不许影响业务。** 表写不进去就当没记：日志是取证手段，不是登录
   或保存的前提。这里所有异常一律吞掉，包括数据库不可用。
2. **不记提交的值，只记字段名。** 表单里有账号密码、AI API 密钥、设备凭据、
   域控口令。审计表比业务表更容易被翻，抄一份等于扩大泄露面。
3. **登录由视图自己记，中间件跳过。** 否则一次登录成功会落两条重复记录。
"""
import logging

from django.conf import settings
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger('index.audit')

# 这些视图的 POST 不进制通用审计：
# login/logout 由 ThrottledLoginView 单独记；ai_chat 是高频问答且问题内容属于
# 对话，不是"操作"；pc_log_upload 用独立的上传令牌，没有会话用户。
SKIP_VIEWS = frozenset({'login', 'logout', 'ai_chat', 'ai_reset', 'pc_log_upload'})

# 请求头里这些字段名照样可能是机密（比如把密钥塞进隐藏域），一律不记。
SECRET_FIELD_HINTS = ('password', 'passwd', 'secret', 'token', 'api_key', 'apikey', 'cipher')


def enabled():
    return bool(getattr(settings, 'NET_AUDIT_LOG_ENABLED', True))


def client_ip(request):
    if request is None:
        return None
    raw = request.META.get('REMOTE_ADDR', '')[:64]
    return raw or None


def _safe_fields(request):
    """只留字段名，且滤掉看起来是机密的那些。"""
    if request is None:
        return []
    names = []
    for name in request.POST.keys():
        lowered = name.lower()
        if any(hint in lowered for hint in SECRET_FIELD_HINTS):
            continue
        names.append(name[:64])
    return sorted(set(names))


def record(*, category, action, request=None, user=None, username='', succeeded=True,
           note='', status=None, view_name='', method='', path='', fields=None):
    """写一条审计。调用方不需要 try——这里的失败一律不抛出。"""
    if not enabled():
        return None
    from net.models import AuditLog

    if request is not None:
        if user is None and getattr(request, 'user', None) is not None:
            candidate = request.user
            if getattr(candidate, 'is_authenticated', False):
                user = candidate
        method = method or request.method[:8]
        if not path:
            path = (request.get_full_path() or '')[:512]
        if not username and user is not None:
            username = (getattr(user, 'get_username', lambda: '')() or '')[:150]

    try:
        return AuditLog.objects.create(
            category=category,
            action=action[:64],
            user=user if getattr(user, 'pk', None) else None,
            username=(username or '')[:150],
            ip=client_ip(request),
            view_name=(view_name or '')[:128],
            method=(method or '')[:8],
            path=(path or '')[:512],
            status=status,
            succeeded=bool(succeeded),
            fields=_safe_fields(request) if fields is None else list(fields),
            note=(note or '')[:255],
        )
    except Exception:
        # 取证失败不能把正在做的事弄坏。留一行日志便于发现审计本身坏了。
        logger.exception('审计日志写入失败，本条丢弃：%s %s', category, action)
        return None


class AuditMiddleware(MiddlewareMixin):
    """记录所有有副作用的请求：谁、从哪、对哪个视图、结果如何。

    用 MiddlewareMixin 而不是裸 __call__：只有前者会调 process_response。
    写成裸类但留着 process_response，那个方法一次都不会执行，审计会静默
    全空（tests/security/test_audit_log.py 就是这么把它抓出来的）。
    """

    def process_response(self, request, response):
        if not enabled():
            return response
        if request.method in ('GET', 'HEAD', 'OPTIONS', 'TRACE'):
            return response
        match = getattr(request, 'resolver_match', None)
        name = getattr(match, 'url_name', '') or ''
        if name in SKIP_VIEWS:
            return response
        if request.path.startswith('/api/ai/'):
            return response
        record(
            category='operation',
            action='http_' + request.method.lower(),
            request=request,
            view_name=name,
            status=getattr(response, 'status_code', None),
            succeeded=getattr(response, 'status_code', 500) < 400,
        )
        return response
