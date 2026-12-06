"""拓扑快照的缓存与失效。

运维总览的 /operations/data 每次请求都重建整张拓扑（实测 18 条 SQL、42 KB、
0.3 秒）。加缓存的前提是「资产变了必须立刻反映」——现有用例就是建完资产马上
build 再断言能看到，靠 TTL 等过期会让那些用例和真实使用都拿到旧图。
"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase

from net.models import Computer, Network_Device


class OperationsSnapshotCacheTests(TestCase):
    def setUp(self):
        # 缓存是进程级的，TestCase 只回滚数据库；不清掉会把上一个用例的图带过来。
        from topology import snapshot_cache

        snapshot_cache.invalidate()

    def test_repeated_snapshot_reuses_the_built_topology(self):
        from topology.operations import build_operations_snapshot

        with patch('topology.operations._build_topology', return_value={'nodes': []}) as build:
            build_operations_snapshot()
            build_operations_snapshot()

        self.assertEqual(build.call_count, 1, '两次请求之间没有数据变化，不该重建拓扑')

    def test_new_asset_invalidates_the_cached_topology(self):
        from topology.operations import build_operations_snapshot

        first = build_operations_snapshot()['topology']
        self.assertEqual(first['nodes'], [])

        Network_Device.objects.create(device_name='NEW-SW-01', ip='10.20.0.1', device_type='core switch')

        second = build_operations_snapshot()['topology']
        self.assertTrue(
            any(node.get('label', '').startswith('NEW-SW-01') for node in second['nodes']),
            '新增设备后快照必须反映，不能返回缓存里的旧图',
        )

    def test_edited_asset_invalidates_the_cached_topology(self):
        from topology.operations import build_operations_snapshot

        device = Network_Device.objects.create(device_name='OLD-NAME', ip='10.20.0.2', device_type='core switch')
        build_operations_snapshot()

        device.device_name = 'NEW-NAME'
        device.save()

        second = build_operations_snapshot()['topology']
        labels = [node.get('label', '') for node in second['nodes']]
        self.assertTrue(any(label.startswith('NEW-NAME') for label in labels))
        self.assertFalse(any(label.startswith('OLD-NAME') for label in labels))

    def test_deleted_asset_invalidates_the_cached_topology(self):
        from topology.operations import build_operations_snapshot

        device = Network_Device.objects.create(device_name='DOOMED-SW', ip='10.20.0.3', device_type='core switch')
        self.assertTrue(build_operations_snapshot()['topology']['nodes'])

        device.delete()

        self.assertEqual(build_operations_snapshot()['topology']['nodes'], [])

    def test_a_failed_build_is_not_cached(self):
        """降级快照会被前端当成刷新失败——它绝不能被缓存住 15 秒。"""
        from topology.operations import build_operations_snapshot

        with patch('topology.operations._build_topology', side_effect=DatabaseError('db down')):
            degraded = build_operations_snapshot()['topology']
        self.assertIn('error', degraded)

        recovered = build_operations_snapshot()['topology']
        self.assertNotIn('error', recovered, '失败的结果进了缓存，恢复后还在返回降级快照')

    def test_the_cached_topology_is_shared_between_both_entry_points(self):
        """页面和数据接口必须看到同一张图，否则刷新页面和数据不一致。"""
        from topology.operations import build_operations_snapshot

        Network_Device.objects.create(device_name='SHARED-SW', ip='10.20.0.4', device_type='core switch')
        user = get_user_model().objects.create_superuser('cache-admin', 'a@example.com', 'pass-12345')
        self.client.force_login(user)

        from_api = self.client.get('/operations/overview/data/').json()['topology']
        from_page = self.client.get('/operations/overview/').context['snapshot']['topology']

        self.assertEqual(from_api['nodes'], from_page['nodes'])
