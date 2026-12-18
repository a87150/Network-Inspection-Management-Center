"""Failed-login throttling.

django-axes is not a dependency, and these counters only have to outlive a burst of
attempts, so the cache is the right store. Every cache call is guarded: a cache outage
must fail open (nobody gets locked out), never closed.

计数落共享缓存（settings.CACHES['pages']，和 AI 配额同一个 Redis），因为
默认的 LocMemCache 是进程内的：waitress 现在是单进程 4 线程，所以它也够用，
但一旦改成多进程/多实例，每个进程各计一份，上限就乘以进程数，锁定也会漏。
共享缓存不可用时回落进程内缓存，本地 demo 没起 Redis 仍有连续爆破保护。
"""
import hashlib

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import LoginView
from django.core.cache import caches
from django.shortcuts import redirect

from . import audit
import contextlib


def _key(kind, value):
    digest = hashlib.sha256(value.encode('utf-8', 'replace')).hexdigest()[:24]
    return 'net-login-fail:%s:%s' % (kind, digest)


def _stores():
    """共享缓存优先，取不到再退回默认缓存。顺序即优先级。"""
    stores = []
    with contextlib.suppress(Exception):
        stores.append(caches['pages'])
    stores.append(caches['default'])
    return stores


def _get(key):
    for store in _stores():
        try:
            return store.get(key)
        except Exception:
            continue
    return None


def _set(key, value, timeout):
    for store in _stores():
        try:
            store.set(key, value, timeout)
            return
        except Exception:
            continue


def _incr(key, timeout):
    """计数加一；键不存在时从 1 建起。所有缓存都不可用返回 None（调用方放行）。"""
    for store in _stores():
        try:
            value = store.incr(key)
        except ValueError:
            # 缓存后端对不存在的键抛 ValueError，而不是先 get 再 set 的竞态。
            try:
                store.set(key, 1, timeout)
                return 1
            except Exception:
                continue
        except Exception:
            continue
        # 缓存里这个键可能被别的东西写成了非计数值（它和 AI 配额、页面缓存共用
        # 同一个 Redis 实例）。拿它去和上限比较会直接 TypeError，把登录页打成
        # 500——缓存故障必须 fail open，所以这里当这一路不可用，继续试下一个。
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _pairs(username, address):
    return (('user', username), ('ip', address))


def is_locked(username, address):
    if settings.NET_LOGIN_LOCK_SECONDS <= 0:
        return False
    return any(_get(_key('lock-' + kind, value)) for kind, value in _pairs(username, address))


def record_failure(username, address):
    if settings.NET_LOGIN_MAX_FAILURES <= 0:
        return
    limits = {'user': settings.NET_LOGIN_MAX_FAILURES,
              'ip': settings.NET_LOGIN_IP_MAX_FAILURES}
    for kind, value in _pairs(username, address):
        if not value:
            continue
        # 0 表示「这一路关掉」。只对用户名上限做过早退，IP 上限漏了：
        # 照抄「设 0 关掉」的写法会让 count >= 0 恒真，任何一次输错口令
        # 就把整个出口 IP 锁住，共用 NAT 的办公室全员登不进来。
        if not limits[kind]:
            continue
        count = _incr(_key('fail-' + kind, value), settings.NET_LOGIN_WINDOW_SECONDS)
        if count is None:
            continue
        if count >= limits[kind] and settings.NET_LOGIN_LOCK_SECONDS > 0:
            _set(_key('lock-' + kind, value), 1, settings.NET_LOGIN_LOCK_SECONDS)


def clear(username, address):
    """A successful login lifts the counters for **this account** only.

    IP 计数不能一起清：只要手里有一个有效账号，猜几次成功登录一次就能把
    出口 IP 的失败次数抹平，撞库上限形同不存在。IP 侧交给窗口自然过期。
    """
    for kind, value in _pairs(username, address):
        if value and kind == 'user':
            _set(_key('fail-' + kind, value), 0, 1)
            _set(_key('lock-' + kind, value), 0, 1)


def _address(request):
    return request.META.get('REMOTE_ADDR', '')[:64]


def _username(request):
    return (request.POST.get('username') or '').strip()[:150]


class ThrottledLoginView(LoginView):
    """LoginView plus a per-account and per-source failure counter."""

    def dispatch(self, request, *args, **kwargs):
        if is_locked(_username(request), _address(request)):
            audit.record(
                category='login', action='login_locked', request=request,
                username=_username(request), succeeded=False,
                note='账号或来源已锁定，未进入认证',
            )
            messages.error(request, '登录失败次数过多，请稍后再试。')
            return redirect(settings.LOGIN_URL)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        clear(_username(self.request), _address(self.request))
        audit.record(
            category='login', action='login_success', request=self.request,
            user=form.get_user(), username=_username(self.request),
        )
        return super().form_valid(form)

    def form_invalid(self, form):
        record_failure(_username(self.request), _address(self.request))
        audit.record(
            category='login', action='login_failed', request=self.request,
            username=_username(self.request), succeeded=False,
            note='账号密码不匹配',
        )
        return super().form_invalid(form)