"""拓扑快照的缓存与失效。

运维总览的 /operations/data 每次请求都重建整张拓扑（实测 18 条 SQL、42 KB、
0.3 秒）。加缓存的前提是「资产变了必须立刻反映」——现有用例就是建完资产马上
build 再断言能看到，靠 TTL 等过期会让那些用例和真实使用都拿到旧图。
"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase

from net.models import Network_Device


class OperationsSnapshotCacheTests(TestCase):
    def setUp(self):
        # 缓存是进程级的，TestCase 只回滚数据库；不清掉会把上一个用例的图带过来。
        from topology import snapshot_cache

        snapshot_cache.invalidate()

    def labels(self):
        from topology.operations import build_operations_snapshot

        return [
            node.get('label', '')
            for node in build_operations_snapshot()['topology']['nodes']
        ]

    def test_asset_changes_invalidate_the_cached_topology(self):
        """新增／改名／删除都必须立刻反映，不能返回缓存里的旧图。"""
        device = Network_Device.objects.create(
            device_name='OLD-NAME', ip='10.20.0.2', device_type='core switch',
        )
        self.assertTrue(any(label.startswith('OLD-NAME') for label in self.labels()))

        device.device_name = 'NEW-NAME'
        device.save()
        labels = self.labels()
        self.assertTrue(any(label.startswith('NEW-NAME') for label in labels))
        self.assertFalse(any(label.startswith('OLD-NAME') for label in labels))

        device.delete()
        self.assertEqual(self.labels(), [])

    def test_a_failed_build_is_not_cached(self):
        """降级快照会被前端当成刷新失败——它绝不能被缓存住 15 秒。"""
        from topology.operations import build_operations_snapshot

        with patch('topology.operations._build_topology', side_effect=DatabaseError('db down')):
            degraded = build_operations_snapshot()['topology']
        self.assertIn('error', degraded)

        recovered = build_operations_snapshot()['topology']
        self.assertNotIn('error', recovered, '失败的结果进了缓存，恢复后还在返回降级快照')

