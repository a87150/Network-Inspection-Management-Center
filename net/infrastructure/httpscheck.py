"""启动检查：站点对外宣称走 HTTPS 时，加固开关不能还全关着。

为什么默认值是关的（对，是故意的）：把 SECURE_SSL_REDIRECT 打开在一个
HTTP 站点上，它会把自己重定向到一个它服务不了的地址；Secure Cookie 会被浏览器
直接丢弃而不是降级，等于把所有人锁在门外。所以默认值不能动，本地 demo 跑在
http://127.0.0.1:8000 上也不会因为这条检查变红。

能做的是把「配了 HTTPS 对外地址却没开加固」报出来。NET_PUBLIC_BASE_URL 是
部署方自己声明对外入口的地方，它写了 https:// 就说明该站点确实走 HTTPS。
另外「只开了一部分」也算问题：只开重定向不开 Secure Cookie，会话照样能走明文。
"""
from django.conf import settings
from django.core.checks import Warning as CheckWarning
from django.core.checks import register


HTTPS_FLAGS = (
    # (环境变量名, 判据, 说明)
    ('NET_SECURE_COOKIES',
     lambda: bool(settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE),
     '会话与 CSRF Cookie 不是 Secure，浏览器会在明文连接上发送它们'),
    ('NET_SECURE_SSL_REDIRECT',
     lambda: bool(settings.SECURE_SSL_REDIRECT),
     'HTTP 请求不会被重定向到 HTTPS'),
    ('NET_SECURE_HSTS_SECONDS',
     lambda: bool(settings.SECURE_HSTS_SECONDS),
     '没有 HSTS，首次访问仍可能被降级'),
)


@register('net')
def check_https_hardening(app_configs, **kwargs):
    missing = [(name, why) for name, enabled, why in HTTPS_FLAGS if not enabled()]
    if not missing:
        return []
    base = (getattr(settings, 'NET_PUBLIC_BASE_URL', '') or '').strip()
    if base.lower().startswith('https://'):
        reason = (f'NET_PUBLIC_BASE_URL is {base!r}, so this site is served over HTTPS, '
                  'but these hardening switches are off: '
                  + ', '.join(name for name, _why in missing))
    elif len(missing) < len(HTTPS_FLAGS):
        # 半开比全关更危险：看起来已经加固，实际还留着明文路径。
        reason = ('HTTPS hardening is only partially enabled; still off: '
                  + ', '.join(name for name, _why in missing))
    else:
        # 全关且没有声明 HTTPS：本地 demo 与纯内网 HTTP 部署，按设计不告警。
        return []
    return [CheckWarning(
        reason,
        hint='; '.join(f'{name}: {why}' for name, why in missing)
             + '. Turn them on together, and only behind a proxy that sets '
               'X-Forwarded-Proto.',
        id='net.W002',
    )]
