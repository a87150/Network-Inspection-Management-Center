"""AI 提问配额。

外部模型按量计费，而 READER_VIEWS 里包含 ai_page / ai_chat，普通账号本来就能用这个
页面。功能让人用是对的，缺的是天花板。

计数必须放 Redis（settings.CACHES['pages']）：默认的 LocMemCache 是进程内的，
部署几个 worker 就各自计一份，实际额度会翻成 N 倍，等于没限。

缓存不可用时一律放行。配额是为了控成本，不是授权手段——Redis 抖一下不该让整个
问答页瘫掉；登录限流那边也是同样的取舍。
"""
from datetime import timedelta

from django.conf import settings
from django.core.cache import caches
from django.utils import timezone


def _store():
    try:
        return caches['pages']
    except Exception:
        return None


def _seconds_left_today():
    now = timezone.localtime()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


def _daily_key(user_id):
    return "net-ai-quota:%s:%s" % (user_id, timezone.localdate().isoformat())


def _gap_key(user_id):
    return "net-ai-gap:%s" % user_id


class Verdict:
    """allowed=False 时 retry_after 是秒数，message 直接可以回给前端。"""

    __slots__ = ('allowed', 'remaining', 'retry_after', 'message')

    def __init__(self, allowed, remaining=-1, retry_after=0, message=''):
        self.allowed = allowed
        self.remaining = remaining
        self.retry_after = retry_after
        self.message = message


def consume(user_id):
    """记一次提问并判断能不能放行；超限时不消耗额度。"""
    daily = int(getattr(settings, 'NET_AI_DAILY_QUESTIONS', 100) or 0)
    gap = int(getattr(settings, 'NET_AI_MIN_INTERVAL_SECONDS', 0) or 0)
    if daily <= 0 and gap <= 0:
        return Verdict(True)
    store = _store()
    if store is None:
        return Verdict(True)

    if gap > 0:
        try:
            key = _gap_key(user_id)
            if not store.add(key, 1, gap):
                return Verdict(False, retry_after=gap, message=
                               '提问太频繁了，请等 %d 秒再问。' % gap)
        except Exception:
            return Verdict(True)

    if daily <= 0:
        return Verdict(True)

    try:
        key = _daily_key(user_id)
        ttl = _seconds_left_today()
        if store.add(key, 1, ttl):
            used = 1
        else:
            used = store.incr(key)
    except Exception:
        return Verdict(True)

    if used > daily:
        try:
            # 超额那次不该留在计数里，否则第二天之前一直虚高。
            store.decr(key)
        except Exception:
            pass
        return Verdict(False, remaining=0, retry_after=_seconds_left_today(),
                       message='今天的 AI 提问次数已用完（上限 %d 次），明天再试。' % daily)

    return Verdict(True, remaining=max(0, daily - used))
