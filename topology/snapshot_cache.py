"""拓扑快照的缓存与失效。

运维总览每次请求都重建整张拓扑（实测 18 条 SQL、42 KB、0.3 秒）。资产表没有
updated_at 之类的版本列，所以失效不能靠「查最大的更新时间」：改成在资产写入的
post_save/post_delete 上直接清缓存，再留一个短 TTL 兜底（覆盖 bulk 操作、
进程外写入，以及信号漏接的情况）。

缓存故意不做成「按数据签名分 key」：签名要逐表 aggregate，每次请求仍是几条查询，
而且改字段改不出来。清 key 是 O(1)。
"""
import contextlib
import logging

from django.core.cache import caches

logger = logging.getLogger('topology.snapshot')

# 兜底 TTL。正常路径靠 post_save/post_delete 立刻失效，这个值只决定「信号漏掉时
# 最长多久能看到新数据」。取 15 秒：前端轮询就是这个量级，再长会让刚加的资产
# 在总览上「消失」一整个刷新周期。
SNAPSHOT_SECONDS = 15
KEY = 'net-operations-topology:v3'


# 探测失败过的后端在本进程内不再尝试。invalidate() 挂在每个资产 save/delete 上，
# Redis 不可用时每次调用都要吃满 socket_connect_timeout（0.2s），几万次保存就
# 把请求/测试拖死；这里失败一次就跳过，靠 TTL 承担兜底。
_unavailable = set()


def _stores():
    """共享缓存优先，取不到再退回默认缓存。顺序即优先级。"""
    stores = []
    for name in ('pages', 'default'):
        if name in _unavailable:
            continue
        with contextlib.suppress(Exception):
            stores.append((name, caches[name]))
    return stores


def _drop_backend(name):
    _unavailable.add(name)


def get():
    for name, store in _stores():
        try:
            value = store.get(KEY)
        except Exception:
            _drop_backend(name)
            continue
        if value is not None:
            return value
    return None


def put(value):
    for name, store in _stores():
        try:
            store.set(KEY, value, SNAPSHOT_SECONDS)
            return
        except Exception:
            _drop_backend(name)
            continue


def invalidate():
    for name, store in _stores():
        try:
            store.delete(KEY)
        except Exception:
            _drop_backend(name)
            continue


def connect(models):
    """资产写入即失效。bulk_create/bulk_update 不触发信号——由 TTL 兜底。"""
    from django.db.models.signals import post_delete, post_save

    def drop(sender, **kwargs):
        invalidate()

    for model in models:
        name = model.__name__
        # weak=False 是必须的：drop 是局部函数，Django 默认弱引用 receiver，
        # connect() 返回后它会被 GC 掉，信号静默失效（has_listeners 仍是 False）。
        post_save.connect(drop, sender=model, weak=False,
                          dispatch_uid='topology-snapshot-save-' + name)
        post_delete.connect(drop, sender=model, weak=False,
                            dispatch_uid='topology-snapshot-delete-' + name)
