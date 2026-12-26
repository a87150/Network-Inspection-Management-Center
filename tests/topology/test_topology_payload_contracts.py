"""拓扑快照的口径契约。

五个容易静默退化的地方：PC 的在线状态、跨场地网段挂载、首屏详情裁剪、
「另有 N 个未绘制」的差额、每台资产的最新巡检结果。
"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from net.models import Computer, Network_Device, Network_Device_Inspection
from topology.operations import _build_topology, _reachability
from topology.presentation import (
    _endpoint_nodes,
    _network_node,
    _site_hint,
    _subnet_parents,
    address_hosts,
    address_networks,
    attach_endpoints,
    build_enterprise_topology,
)


def backbone(pk, site, ip, *, role='access_switch', tier=3):
    return {
        'id': 'networks:%s' % pk,
        'kind': 'backbone',
        'role': role,
        'tier': tier,
        'site': site,
        'site_id': 0,
        'label': str(pk).upper(),
        'child_count': 0,
        '_networks': address_networks(ip),
    }


def endpoint(site, ip):
    return {
        'id': 'computers:1',
        'role': 'computer',
        'site': site,
        '_addresses': address_hosts(ip),
    }


class ComputerStatusTests(TestCase):
    """Computer 没有巡检记录，状态不能永远停在 unknown。"""

    def test_active_computer_is_not_unknown(self):
        computer = Computer.objects.create(
            computer_name='PC-001', ip_addresses='192.0.2.31', is_active=True,
        )

        node = _endpoint_nodes([computer], [], [], with_details=False)[0]

        self.assertNotEqual(node['status'], 'unknown')

    def test_inactive_computer_is_disabled(self):
        computer = Computer.objects.create(
            computer_name='PC-002', ip_addresses='192.0.2.32', is_active=False,
        )

        node = _endpoint_nodes([computer], [], [], with_details=False)[0]

        self.assertEqual(node['status'], 'disabled')


class SubnetParentSiteTests(SimpleTestCase):
    """分支 VPN 复用同一个 /24 时，终端必须挂回自己场地的交换机。"""

    def test_same_site_candidate_wins_over_foreign(self):
        foreign = backbone('a-remote', '分部', '192.168.7.1')
        local = backbone('z-local', '总部', '192.168.7.2')

        attachments, ambiguous = _subnet_parents(
            endpoint('总部', '192.168.7.60'), [foreign, local])

        self.assertEqual([node['id'] for node, _evidence in attachments],
                         ['networks:z-local'])
        self.assertFalse(ambiguous)
        self.assertEqual(attachments[0][1], {
            'kind': 'subnet', 'ip': '192.168.7.60', 'network': '192.168.7.0/24',
        })

    def test_attaches_to_the_switch_sharing_its_subnet_not_to_the_router(self):
        router = backbone('router', '总部', '10.0.0.1', role='router', tier=0)
        access = backbone('access', '总部', '10.30.0.1')

        attachments, _ambiguous = _subnet_parents(
            endpoint('总部', '10.30.0.90'), [router, access])

        self.assertEqual([node['id'] for node, _evidence in attachments],
                         ['networks:access'])

    def test_host_address_outside_the_switch_subnet_is_not_attached(self):
        # 10.200.1.5/8 的网段是 10.0.0.0/8，和 10.8.0.0/16 重叠；但终端自己的
        # 地址 10.200.1.5 不在那台交换机的 /16 里，不能因为网段重叠就挂上去。
        switch = backbone('far', '总部', '10.8.0.1')

        attachments, ambiguous = _subnet_parents(
            endpoint('总部', '10.200.1.5/8'), [switch])

        self.assertEqual(attachments, [])
        self.assertFalse(ambiguous)


    def test_two_addresses_in_one_switch_subnets_are_deduplicated(self):
        # 同一台交换机服务两个网段都命中，仍然只有一条边。
        switch = backbone('only', '总部', '10.30.0.1, 10.30.1.1')

        attachments, ambiguous = _subnet_parents(
            endpoint('总部', '10.30.0.90, 10.30.1.90'), [switch])

        self.assertEqual([node['id'] for node, _evidence in attachments],
                         ['networks:only'])
        self.assertFalse(ambiguous)

    def test_unique_foreign_candidate_is_still_used(self):
        only = backbone('only', '分部', '192.168.9.1')

        attachments, ambiguous = _subnet_parents(
            endpoint('总部', '192.168.9.60'), [only])

        self.assertEqual([node['id'] for node, _evidence in attachments],
                         ['networks:only'])
        self.assertFalse(ambiguous)

    def test_ambiguous_foreign_candidates_are_not_guessed(self):
        first = backbone('a', '分部', '192.168.11.1')
        second = backbone('b', '分部', '192.168.11.2')

        attachments, ambiguous = _subnet_parents(
            endpoint('总部', '192.168.11.60'), [first, second])

        self.assertEqual(attachments, [])
        self.assertTrue(ambiguous)


class ComputerSiteHintTests(TestCase):
    """PC 的场地提示按 Computer 的字段名取，不再恒为空。"""

    def test_ip_addresses_give_a_computer_its_site_hint(self):
        computer = Computer.objects.create(
            computer_name='PC001', ip_addresses='10.30.0.90',
        )

        self.assertEqual(_site_hint(computer), '10.30')
        self.assertEqual(
            _endpoint_nodes([computer], [], [], with_details=False)[0]['site'],
            '10.30',
        )

    def test_name_prefix_still_wins_over_the_address(self):
        computer = Computer.objects.create(
            computer_name='麓谷-PC-01', ip_addresses='10.30.0.91',
        )

        self.assertEqual(_site_hint(computer), '麓谷')


def terminal(pk='1', *, site='', macs=(), ips=()):
    return {
        'id': 'computers:%s' % pk,
        'kind': 'endpoint',
        'role': 'computer',
        'site': site,
        '_macs': set(macs),
        '_addresses': address_hosts(ips),
        'child_count': 0,
    }


def link(local, remote):
    return {
        'local_device_id': local, 'remote_device_id': remote,
        'resolution_status': 'resolved', 'status': 'current',
    }


def access_point(pk, site, ip):
    return {
        'id': 'networks:%s' % pk,
        'kind': 'endpoint',
        'role': 'access_point',
        'tier': None,
        'site': site,
        'site_id': None,
        'label': str(pk).upper(),
        'child_count': 0,
        '_networks': address_networks(ip),
    }


class AttachmentMatrixTests(SimpleTestCase):
    """终端归属判定矩阵：MAC 优先，IP 只补 MAC 没覆盖到的线。

    一个 MAC = 一块网卡 = 一根线。同一个 MAC 被多台设备学到是级联穿透，不是
    多根线；多个 MAC 才是双网卡，各画一条。
    """

    def setUp(self):
        self.now = datetime(2026, 12, 6, 20, 16, tzinfo=UTC)
        self.access = backbone('access', '总部', '10.30.0.1')
        self.other = backbone('other', '总部', '10.40.0.1')

    def location(self, device, interface='GE0/0/1', *, hours_ago=0):
        return (device, interface, self.now - timedelta(hours=hours_ago))

    def attach(self, pc, switches, *, physical=(), mac_locations=None, endpoints=()):
        return attach_endpoints(
            switches, [pc, *endpoints], list(physical), mac_locations or {})

    def test_one_mac_on_one_device_makes_one_edge(self):
        pc = terminal(macs={'aabbccddee01'})

        edges = self.attach(
            pc, [self.access],
            mac_locations={'aabbccddee01': [self.location('access')]})

        self.assertEqual([edge['source'] for edge in edges], ['networks:access'])
        self.assertEqual(pc['attachment_source'], 'mac_learned')
        self.assertEqual(edges[0]['evidence'], {
            'kind': 'mac', 'mac': 'aa:bb:cc:dd:ee:01', 'interface': 'GE0/0/1',
            'observed_at': '2026-12-06T20:16:00Z',
        })

    def test_cascade_keeps_only_the_leaf_edge_for_one_mac(self):
        # 终端只接一根线，但级联时核心也会从下联口学到同一个 MAC。
        core = backbone('core', '总部', '10.8.0.1', role='core_switch', tier=1)
        link = {
            'local_device_id': 'core', 'remote_device_id': 'access',
            'resolution_status': 'resolved',
        }
        pc = terminal(macs={'aabbccddee01'})

        edges = self.attach(
            pc, [core, self.access], physical=[link],
            mac_locations={'aabbccddee01': [
                # 上游学到的时刻反而更新：时间不能推翻叶子判定。
                self.location('core', 'GE0/0/24'),
                self.location('access', 'GE0/0/2', hours_ago=5),
            ]})

        self.assertEqual([edge['source'] for edge in edges], ['networks:access'])
        self.assertEqual(pc['parent_ids'], ['networks:access'])
        self.assertEqual(core['child_count'], 0)
        self.assertEqual(self.access['child_count'], 1)

    def test_two_macs_on_two_switches_make_two_edges(self):
        pc = terminal(macs={'aabbccddee01', 'aabbccddee02'})

        edges = self.attach(pc, [self.access, self.other], mac_locations={
            'aabbccddee01': [self.location('access', 'GE0/0/1', hours_ago=1)],
            'aabbccddee02': [self.location('other', 'GE0/0/2')],
        })

        self.assertEqual(
            {edge['source'] for edge in edges},
            {'networks:access', 'networks:other'},
        )
        self.assertEqual(len(edges), 2)
        self.assertEqual(
            {edge['evidence']['mac'] for edge in edges},
            {'aa:bb:cc:dd:ee:01', 'aa:bb:cc:dd:ee:02'},
        )
        # 主父取排序第一：同层候选取观测时间更新的那块网卡。
        self.assertEqual(pc['parent_id'], 'networks:other')

    def test_one_address_in_one_subnet_makes_one_edge(self):
        pc = terminal(ips='10.30.0.90')

        edges = self.attach(pc, [self.access])

        self.assertEqual([edge['source'] for edge in edges], ['networks:access'])
        self.assertEqual(pc['attachment_source'], 'inferred_subnet')
        self.assertEqual(edges[0]['evidence'], {
            'kind': 'subnet', 'ip': '10.30.0.90', 'network': '10.30.0.0/24',
        })

    def test_multiple_addresses_make_edges_per_parent(self):
        pc = terminal(ips='10.30.0.90, 10.40.0.90')

        edges = self.attach(pc, [self.access, self.other])

        self.assertEqual(
            {edge['source'] for edge in edges},
            {'networks:access', 'networks:other'},
        )
        self.assertEqual(len(edges), 2)
        self.assertEqual(pc['attachment_source'], 'inferred_subnet')

    def test_address_only_supplements_parents_mac_did_not_cover(self):
        pc = terminal(macs={'aabbccddee01'}, ips='10.30.0.90, 10.40.0.90')

        edges = self.attach(
            pc, [self.access, self.other],
            mac_locations={'aabbccddee01': [self.location('access')]})

        by_source = {edge['source']: edge for edge in edges}
        self.assertEqual(set(by_source), {'networks:access', 'networks:other'})
        self.assertEqual(
            by_source['networks:access']['attachment_source'], 'mac_learned')
        self.assertEqual(
            by_source['networks:other']['attachment_source'], 'inferred_subnet')
        self.assertEqual(pc['parent_id'], 'networks:access')
        self.assertEqual(pc['attachment_source'], 'mac_learned')
        self.assertEqual(
            {evidence['kind'] for evidence in pc['attachment_evidence']},
            {'mac', 'subnet'},
        )


    def test_mac_learned_on_ap_points_the_edge_at_the_ap(self):
        # 无线客户端：MAC 在 AP 和 AP 的上联交换机都出现，边要指向 AP。
        ap = access_point('ap', '总部', '10.30.0.5')
        # 地址落在 AP 上联交换机的管理段里：同一根线，不能补出第二条边。
        pc = terminal(macs={'aabbccddee01'}, ips='10.30.0.91')

        edges = self.attach(
            pc, [self.access], physical=[link('access', 'ap')], endpoints=[ap],
            mac_locations={'aabbccddee01': [
                self.location('access', 'GE0/0/5'),
                self.location('ap', 'WLAN1', hours_ago=1),
            ]})

        self.assertEqual(
            [edge['source'] for edge in edges if edge['target'] == 'computers:1'],
            ['networks:ap'],
        )
        self.assertEqual(pc['parent_id'], 'networks:ap')
        self.assertEqual(ap['child_count'], 1)

    def test_three_level_tree_attaches_to_the_access_switch_only(self):
        # 真实环境可能有汇聚层：核心 → 汇聚 → 接入，层级深度由物理链路决定。
        core = backbone('core', '总部', '10.0.0.1', role='core_switch', tier=1)
        distribution = backbone(
            'dist', '总部', '10.1.0.1', role='distribution_switch', tier=2)
        access = backbone('access', '总部', '10.2.0.1')
        pc = terminal(macs={'aabbccddee01'})

        edges = self.attach(
            pc, [core, distribution, access],
            physical=[link('core', 'dist'), link('dist', 'access')],
            mac_locations={'aabbccddee01': [
                self.location('core', 'GE0/0/1'),
                self.location('dist', 'GE0/0/2', hours_ago=1),
                self.location('access', 'GE0/0/3', hours_ago=2),
            ]})

        self.assertEqual([edge['source'] for edge in edges], ['networks:access'])
        self.assertEqual(pc['parent_ids'], ['networks:access'])

    def test_mixed_depths_pick_the_right_leaf_in_each_branch(self):
        # 一台接入直接连核心、另一台接入绕汇聚：不能假设所有接入都在同一层。
        core = backbone('core', '总部', '10.0.0.1', role='core_switch', tier=1)
        dist = backbone('dist', '总部', '10.1.0.1', role='distribution_switch', tier=2)
        direct_access = backbone('access-direct', '总部', '10.2.0.1')
        deep_access = backbone('access-deep', '总部', '10.3.0.1')
        direct_pc = terminal('1', macs={'aabbccddee01'})
        deep_pc = terminal('2', macs={'aabbccddee02'})

        edges = attach_endpoints(
            [core, dist, direct_access, deep_access],
            [direct_pc, deep_pc],
            [link('core', 'dist'), link('core', 'access-direct'),
             link('dist', 'access-deep')],
            {
                'aabbccddee01': [
                    self.location('core', 'GE0/0/1'),
                    self.location('access-direct', 'GE0/0/2', hours_ago=1),
                ],
                'aabbccddee02': [
                    self.location('core', 'GE0/0/3'),
                    self.location('dist', 'GE0/0/4', hours_ago=1),
                    self.location('access-deep', 'GE0/0/5', hours_ago=2),
                ],
            },
        )

        by_target = {edge['target']: edge['source'] for edge in edges}
        self.assertEqual(by_target, {
            'computers:1': 'networks:access-direct',
            'computers:2': 'networks:access-deep',
        })

    def test_subnet_prefers_the_link_leaf_even_with_a_shorter_prefix(self):
        # 终端地址同时落在核心 /24 和接入 /16 里：链路树说接入是叶子，取接入。
        core = backbone('core', '总部', '10.0.1.1/24', role='core_switch', tier=1)
        dist = backbone('dist', '总部', '10.0.0.1/16', role='distribution_switch', tier=2)
        access = backbone('access', '总部', '10.0.0.2/16')
        pc = terminal(ips='10.0.1.90')

        edges = self.attach(
            pc, [core, dist, access],
            physical=[link('core', 'dist'), link('dist', 'access')])

        self.assertEqual([edge['source'] for edge in edges], ['networks:access'])

    def test_subnet_falls_back_to_prefix_when_links_are_unknown(self):
        # 没有链路数据时按网段前缀降序：/24 比 /16 具体，取核心。
        core = backbone('core', '总部', '10.0.1.1/24', role='core_switch', tier=1)
        dist = backbone('dist', '总部', '10.0.0.1/16', role='distribution_switch', tier=2)
        access = backbone('access', '总部', '10.0.0.2/16')
        pc = terminal(ips='10.0.1.90')

        edges = self.attach(pc, [core, dist, access])

        self.assertEqual([edge['source'] for edge in edges], ['networks:core'])

    def test_exit_device_never_becomes_a_parent(self):
        router = backbone('router', '总部', '10.0.0.1', role='router', tier=0)
        pc = terminal(macs={'aabbccddee01'}, ips='10.0.0.90')

        edges = self.attach(
            pc, [router],
            mac_locations={'aabbccddee01': [self.location('router')]})

        self.assertEqual(edges, [])
        self.assertEqual(pc['parent_ids'], [])
        self.assertEqual(pc['attachment_source'], 'unplaced')

    def test_access_point_does_not_attach_to_exit_device(self):
        router = backbone('router', '总部', '10.0.0.1', role='router', tier=0)
        ap = access_point('ap', '总部', '10.30.0.5')

        edges = attach_endpoints([router], [ap], [link('ap', 'router')], {})

        self.assertEqual(edges, [])
        self.assertIsNone(ap['parent_id'])
        self.assertEqual(ap['parent_ids'], [])
        self.assertEqual(ap['attachment_source'], 'unplaced')
        self.assertEqual(router['child_count'], 0)

    def test_access_point_skips_exit_uplink_to_use_next_parent(self):
        router = backbone('router', '总部', '10.0.0.1', role='router', tier=0)
        access = backbone('access', '总部', '10.30.0.1')
        ap = access_point('ap', '总部', '10.30.0.5')

        edges = attach_endpoints(
            [router, access], [ap],
            [link('ap', 'router'), link('ap', 'access')], {})

        self.assertEqual([edge['source'] for edge in edges], ['networks:access'])
        self.assertEqual(ap['parent_id'], 'networks:access')
        self.assertEqual(ap['attachment_source'], 'physical_discovered')
        self.assertEqual(router['child_count'], 0)
        self.assertEqual(access['child_count'], 1)


class UnplacedEndpointTests(TestCase):
    """没有证据的终端进未定位，不再挂到 tier 最小的出口设备。"""

    def test_endpoint_without_any_evidence_is_unplaced(self):
        router = Network_Device.objects.create(
            device_name='出口路由器', ip='10.0.0.1', device_type='路由器',
        )
        computer = Computer.objects.create(computer_name='PC-无地址')

        topology = build_enterprise_topology(
            network_devices=[router], computers=[computer], servers=[], weak_current=[],
            physical={'links': []}, with_details=False,
        )
        node = next(
            node for node in topology['nodes'] if node['id'] == f'computers:{computer.pk}'
        )
        router_node = next(
            node for node in topology['nodes'] if node['id'] == f'networks:{router.pk}'
        )

        self.assertIsNone(node['parent_id'])
        self.assertEqual(node['parent_ids'], [])
        self.assertEqual(node['attachment_source'], 'unplaced')
        self.assertEqual(node['attachment_evidence'], [])
        self.assertEqual(topology['attachment_edges'], [])
        self.assertEqual(router_node['child_count'], 0)

    def test_same_subnet_switches_are_ambiguous_instead_of_uuid_picked(self):
        switches = [
            Network_Device.objects.create(
                device_name='SW1', ip='10.8.0.1', device_type='switch',
            ),
            Network_Device.objects.create(
                device_name='SW2', ip='10.8.0.2', device_type='switch',
            ),
        ]
        computer = Computer.objects.create(
            computer_name='PC001', ip_addresses='10.8.0.50',
        )

        topology = build_enterprise_topology(
            network_devices=switches,
            computers=[computer], servers=[], weak_current=[],
            physical={'links': []}, with_details=False,
        )
        node = next(
            node for node in topology['nodes'] if node['id'] == f'computers:{computer.pk}'
        )

        self.assertIsNone(node['parent_id'])
        self.assertEqual(node['parent_ids'], [])
        self.assertEqual(node['attachment_source'], 'ambiguous')
        self.assertEqual(topology['attachment_edges'], [])


class NetworkNodeDetailsTests(TestCase):
    """with_details=False 时不该为每个网络设备算 17 个详情字段再看都不看。"""

    def device(self, name, ip, **kwargs):
        return Network_Device.objects.create(
            device_name=name, ip=ip, device_type='switch', vendor='h3c', **kwargs,
        )

    def test_network_node_returns_empty_details_without_computing_them(self):
        """首屏不算详情：键仍在、值是空数组，且真的没有去算那十几个字段。

        键不能省——接口形状不该随请求方式变，dashboard 侧断言 details 恒为列表。
        """
        device = self.device('交换机', '192.0.2.20')
        with patch('topology.presentation._details') as details:
            node = _network_node(device, with_details=False)

        details.assert_not_called()
        self.assertEqual(node['details'], [])

    def test_network_node_keeps_details_by_default(self):
        node = _network_node(self.device('交换机2', '192.0.2.21'))

        self.assertIn('details', node)

    def test_topology_payload_keeps_empty_details_when_trimmed(self):
        device = self.device('交换机3', '192.0.2.22')
        computer = Computer.objects.create(
            computer_name='PC-003', ip_addresses='192.0.2.33', is_active=True,
        )

        topology = build_enterprise_topology(
            network_devices=[device], computers=[computer], servers=[], weak_current=[],
            physical={'links': []}, with_details=False,
        )

        for node in topology['nodes']:
            self.assertEqual(node['details'], [], node['id'])


class AssetTruncationTests(TestCase):
    """「另有 N 个设备未绘制」必须等于总数减真实画出来的数量。"""

    def setUp(self):
        self.devices = [
            Network_Device.objects.create(
                device_name='SW-%03d' % index,
                ip='198.51.%d.%d' % (index // 200, index % 200 + 1),
                device_type='switch',
                vendor='h3c',
            )
            for index in range(100)
        ]

    def disable(self, indexes):
        Network_Device.objects.filter(
            pk__in=[self.devices[index].pk for index in indexes],
        ).update(is_enabled=False)

    def links(self, pairs):
        return [
            {
                'local_device_id': str(self.devices[left].pk),
                'remote_device_id': str(self.devices[right].pk),
                'resolution_status': 'resolved',
                'status': 'current',
            }
            for left, right in pairs
        ]

    def drawn(self, topology):
        return sum(
            1 for node in topology['nodes'] if node['id'].startswith('networks:')
        )

    def test_truncation_matches_undrawn_count(self):
        # 90 台设备是链路端点，全部保留；剩下 10 台被截断。
        pairs = [(index * 2, index * 2 + 1) for index in range(45)]

        topology = _build_topology(physical={'links': self.links(pairs)})

        self.assertEqual(self.drawn(topology), 90)
        self.assertEqual(topology['asset_truncation']['networks'], 100 - self.drawn(topology))

    def test_truncation_counts_devices_dropped_after_selection(self):
        # 70 台是链路端点；剩下 30 台停用且没连线。配额只剩 10 台，选中的都是
        # 停用设备，presentation 一台都不画。差额要按画出来的 70 台算，不是 80 台。
        self.disable(range(70, 100))
        pairs = [(index * 2, index * 2 + 1) for index in range(35)]

        topology = _build_topology(physical={'links': self.links(pairs)})

        self.assertEqual(self.drawn(topology), 70)
        self.assertEqual(topology['asset_truncation']['networks'], 30)

    def test_retained_endpoints_reason_is_reported(self):
        # 端点数量超过每类上限时，差额的原因要能和普通截断分开。
        pairs = [(index * 2, index * 2 + 1) for index in range(45)]

        topology = _build_topology(physical={'links': self.links(pairs)})

        self.assertIn('networks_retained', topology['asset_truncation'])


class ReachabilitySnapshotTests(TestCase):
    """每台资产只认最后一条巡检记录，同一时刻取主键更大的那条。"""

    def test_latest_inspection_wins(self):
        device = Network_Device.objects.create(
            device_name='巡检机', ip='192.0.2.40', device_type='switch', vendor='h3c',
        )
        Network_Device_Inspection.objects.create(
            id=uuid.UUID(int=1), device=device, is_reachable=True,
        )
        Network_Device_Inspection.objects.create(
            id=uuid.UUID(int=2), device=device, is_reachable=False,
        )
        # created_at 是 auto_now_add，只能绕过 save 把两次巡检压到同一时刻。
        Network_Device_Inspection.objects.update(created_at=datetime(2026, 1, 1, tzinfo=UTC))

        self.assertIs(_reachability()['networks:%s' % device.pk], False)
