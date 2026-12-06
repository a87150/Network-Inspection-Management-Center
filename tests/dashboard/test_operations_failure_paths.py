"""Failure paths for the /operations/ overview endpoints.

每条用例都钉住一条真实的降级分支：把实现里对应的 except / 兜底判断删掉，
这里就会红。成功路径不重复覆盖，那些在 test_operations_overview.py。
"""
import logging
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import caches
from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse

from net.models import (
    Computer,
    Network_Device,
    Network_Device_Inspection,
    RecordStatus,
)
from tests.auth import login_reader
from topology import snapshot_cache
from topology.operations import build_operations_snapshot


MAC = 'aa:bb:cc:dd:ee:ff'
SECRET = 'redis://:s3cr3t-p4ssword@10.0.0.9:6379/1'


def _nodes(topology):
    return {node['id']: node for node in topology['nodes']}


class _LogCollector(logging.Handler):
    """收日志内容而不是断言「有日志」：降级允许留痕，但不许把 DSN 写进去。"""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.messages = []

    def emit(self, record):
        self.messages.append(self.format(record))


class OperationsRegionDegradationTests(TestCase):
    """_safe_region 三个调用点：一个区域挂了，另外两个和整张图都得照常。"""

    def setUp(self):
        # 快照是进程级缓存，TestCase 只回滚数据库；清掉免得把上一个用例的图带过来。
        snapshot_cache._unavailable.clear()
        snapshot_cache.invalidate()
        self.switch_a = Network_Device.objects.create(
            device_name='SWA', ip='10.10.0.2', device_type='access switch',
        )
        self.switch_b = Network_Device.objects.create(
            device_name='SWB', ip='10.20.0.2', device_type='access switch',
        )
        # A 连不上；同时 A 的 MAC 表学到这台 PC —— 两个可选区域各有独立证据。
        Network_Device_Inspection.objects.create(
            device=self.switch_a,
            status=RecordStatus.SUCCESS,
            is_reachable=False,
            details={
                'mac_table': {
                    'records': [{'mac_address': MAC, 'interface': 'GE0/0/1'}],
                    'count': 1,
                },
            },
        )
        self.pc = Computer.objects.create(
            computer_name='PC1', ip_addresses='10.20.0.50', mac_addresses=MAC,
        )

    def build(self):
        """绕过快照缓存：同一个用例要看健康图和降级图两张。"""
        with patch('topology.operations.snapshot_cache.get', return_value=None), \
                patch('topology.operations.snapshot_cache.put'):
            return build_operations_snapshot()['topology']

    def test_healthy_snapshot_uses_both_optional_regions(self):
        """基线：两个区域都正常时才有的值，降级用例要能看到它们变了。"""
        nodes = _nodes(self.build())

        self.assertEqual(nodes[f'networks:{self.switch_a.pk}']['status'], 'abnormal')
        pc = nodes[f'computers:{self.pc.pk}']
        self.assertEqual(pc['attachment_source'], 'mac_learned')
        self.assertEqual(pc['parent_id'], f'networks:{self.switch_a.pk}')

    def test_reachability_failure_keeps_the_map_and_only_loses_live_status(self):
        with patch(
            'topology.operations._reachability',
            side_effect=DatabaseError('connection refused'),
        ):
            topology = self.build()

        self.assertNotIn('error', topology, '巡检区域挂了不该把整张拓扑换成 error')
        nodes = _nodes(topology)
        self.assertEqual(len(nodes), 3)
        # 区域降级：巡检记录还在库里，但状态退回「未知」，不能炸也不能假装连得上。
        self.assertEqual(nodes[f'networks:{self.switch_a.pk}']['status'], 'unknown')
        # 另一个可选区域照常工作：MAC 定位仍然把 PC 挂在 A 下面。
        pc = nodes[f'computers:{self.pc.pk}']
        self.assertEqual(pc['attachment_source'], 'mac_learned')
        self.assertEqual(pc['parent_id'], f'networks:{self.switch_a.pk}')

    def test_mac_locations_failure_keeps_the_map_and_only_loses_mac_attachment(self):
        with patch(
            'topology.operations.observations.mac_locations',
            side_effect=DatabaseError('connection refused'),
        ):
            topology = self.build()

        self.assertNotIn('error', topology, 'MAC 区域挂了不该把整张拓扑换成 error')
        nodes = _nodes(topology)
        # 另一个可选区域照常工作：A 的巡检状态仍然是「异常」而不是「未知」。
        self.assertEqual(nodes[f'networks:{self.switch_a.pk}']['status'], 'abnormal')
        # 区域降级：MAC 证据没了，PC 退回按网段猜测，挂到同段的 B 下面。
        pc = nodes[f'computers:{self.pc.pk}']
        self.assertEqual(pc['attachment_source'], 'inferred_subnet')
        self.assertEqual(pc['parent_id'], f'networks:{self.switch_b.pk}')


class OperationsOverviewFailureTests(TestCase):
    """数据库整片故障时，页面和数据接口都必须是 200 + 降级载荷，不是 500。"""

    def setUp(self):
        snapshot_cache._unavailable.clear()
        snapshot_cache.invalidate()
        login_reader(self.client)

    def test_data_endpoint_reports_a_degraded_topology_with_200(self):
        with patch(
            'topology.operations._build_topology',
            side_effect=DatabaseError('host=10.0.0.9 password=s3cr3t'),
        ):
            response = self.client.get(reverse('operations_overview_data'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()['topology'], {'error': 'topology_unavailable'},
        )
        self.assertNotIn(b's3cr3t', response.content)

    def test_page_still_renders_when_the_topology_is_degraded(self):
        with patch(
            'topology.operations._build_topology',
            side_effect=DatabaseError('host=10.0.0.9 password=s3cr3t'),
        ):
            response = self.client.get(reverse('operations_overview'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['snapshot']['topology'], {'error': 'topology_unavailable'},
        )
        self.assertContains(response, 'id="operations-overview-app"')
        self.assertContains(response, 'topology_unavailable')
        self.assertNotContains(response, 's3cr3t')


class SnapshotCacheFailureTests(TestCase):
    """缓存后端是不可靠依赖：get/set/delete 任何一步抛异常都必须 fail open。"""

    def setUp(self):
        Network_Device.objects.create(
            device_name='CACHE-SW', ip='10.30.0.2', device_type='access switch',
        )
        snapshot_cache.invalidate()
        # 上面的建库和 invalidate 都会把不可用的后端拉黑，这会让测试里的 patch
        # 永远不被调用——必须在准备动作之后才清，否则用例是空转的。
        snapshot_cache._unavailable.clear()
        self.addCleanup(snapshot_cache._unavailable.clear)
        login_reader(self.client)

    def test_a_cache_read_failure_fails_open_without_leaking_the_dsn(self):
        collector = _LogCollector()
        cache_logger = logging.getLogger('topology.snapshot')
        cache_logger.addHandler(collector)
        self.addCleanup(cache_logger.removeHandler, collector)

        with patch.object(caches['pages'], 'get', side_effect=RuntimeError(SECRET)):
            response = self.client.get(reverse('operations_overview_data'))

        self.assertEqual(response.status_code, 200)
        topology = response.json()['topology']
        self.assertNotIn('error', topology, '缓存读失败不该降级拓扑')
        self.assertTrue(topology['nodes'], '缓存读失败后没有重建快照')
        self.assertNotIn(SECRET, '\n'.join(collector.messages))
        self.assertNotIn(SECRET, response.content.decode())

    def test_a_cache_write_failure_still_returns_the_built_snapshot(self):
        with patch.object(
            caches['pages'], 'set', side_effect=RuntimeError(SECRET),
        ), patch.object(
            caches['default'], 'set', side_effect=RuntimeError(SECRET),
        ) as default_set:
            topology = build_operations_snapshot()['topology']

        self.assertNotIn('error', topology, '缓存写失败不该降级拓扑')
        self.assertTrue(topology['nodes'])
        # 真走到了写缓存这一步：否则这条用例只是从缓存里读回了旧图。
        self.assertEqual(default_set.call_count, 1)

    def test_a_cache_delete_failure_is_swallowed_and_the_dead_backend_is_not_retried(self):
        with patch.object(
            caches['pages'], 'delete', side_effect=RuntimeError(SECRET),
        ) as pages_delete:
            snapshot_cache.invalidate()
            snapshot_cache.invalidate()

        # 第一次失败就够把后端拉黑：invalidate 挂在每个资产 save/delete 上，
        # 每次重试都要吃满连接超时。第二次不该再碰它。
        self.assertEqual(pages_delete.call_count, 1)
        self.assertIn('pages', snapshot_cache._unavailable)


class OperationsIpLookupBoundaryTests(TestCase):
    def setUp(self):
        login_reader(self.client)
        Network_Device.objects.create(device_name='LOOKUP-SW', ip='10.40.0.2')

    def test_blank_query_returns_nothing_instead_of_scanning_everything(self):
        for query in ('', '   ', '\t'):
            with self.subTest(query=repr(query)):
                response = self.client.get(
                    reverse('operations_ip_lookup'), {'q': query},
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {'query': '', 'results': []})

    def test_missing_query_parameter_is_treated_as_empty(self):
        response = self.client.get(reverse('operations_ip_lookup'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'query': '', 'results': []})

    def test_unknown_address_returns_no_results(self):
        for query in ('203.0.113.9', '  203.0.113.9  '):
            with self.subTest(query=repr(query)):
                response = self.client.get(
                    reverse('operations_ip_lookup'), {'q': query},
                )

                self.assertEqual(response.status_code, 200)
                payload = response.json()
                self.assertEqual(payload['query'], '203.0.113.9')
                self.assertEqual(payload['results'], [])


class MalformedNodeIdTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser('uuid-admin', 'u@example.com', 'pass-12345')
        self.client.force_login(user)

    def test_a_non_uuid_id_is_a_404_not_a_server_error(self):
        """pk 来自 URL，模型主键是 UUIDField；非法值曾让查询求值抛 ValidationError。"""
        response = self.client.get('/operations/overview/node/networks:not-a-uuid/')

        self.assertEqual(response.status_code, 404)


class OperationsNodeDetailErrorTests(TestCase):
    """抽屉按 id 取详情：坏 id / 不存在的资产是 404，不是 500。"""

    def setUp(self):
        login_reader(self.client)

    def test_unknown_node_kind_is_404(self):
        response = self.client.get(
            reverse('operations_overview_node', args=['printers:1']),
        )

        self.assertEqual(response.status_code, 404)

    def test_node_id_without_a_primary_key_is_404(self):
        response = self.client.get(
            reverse('operations_overview_node', args=['networks:']),
        )

        self.assertEqual(response.status_code, 404)

    def test_missing_asset_is_404(self):
        response = self.client.get(
            reverse('operations_overview_node', args=[f'networks:{uuid.uuid4()}']),
        )

        self.assertEqual(response.status_code, 404)
