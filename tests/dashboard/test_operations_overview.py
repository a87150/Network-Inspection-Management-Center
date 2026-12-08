from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from net.models import (
    Computer,
    InspectionProfile,
    Network_Device,
    NetworkTopologyInterface,
    NetworkTopologyLink,
    WeakCurrentDevice,
    TaskRun,
    TaskTargetRun,
    TopologyDiscoveryBatch,
)
from tests.auth import login_reader


class OperationsSnapshotTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        # 快照在进程级缓存里，TestCase 只回滚数据库；不清掉会把上一个用例的图带过来。
        from topology import snapshot_cache

        snapshot_cache.invalidate()

    def inspection_task(self, target_id):
        profile = InspectionProfile.objects.create(
            name='overview-network',
            device_type=InspectionProfile.DeviceType.NETWORK_DEVICE,
            selected_items=['lldp_neighbors'],
        )
        task = TaskRun.objects.create(
            task_type=TaskRun.TaskType.INSPECTION,
            inspection_profile=profile,
            source=TaskRun.Source.MANUAL,
            status=TaskRun.Status.SUCCESS,
            total_targets=1,
            target_scope_snapshot={},
            selected_items_snapshot=['lldp_neighbors'],
            started_at=self.now,
            finished_at=self.now,
            progress=100,
            completed_targets=1,
            successful_targets=1,
        )
        target = TaskTargetRun.objects.create(
            task=task,
            target_type=TaskTargetRun.TargetType.NETWORK_DEVICE,
            target_id=target_id,
            target_snapshot={},
        )
        return task, target

    def discovered_link(
        self, device, *, link_key, interface_name='Gi1', remote_device=None,
        remote_system_name=None, resolution_status=None, confidence='0.60',
    ):
        """给设备造一条已发现的物理链路（巡检批次 + 接口 + 链路）。"""
        task, target = self.inspection_task(str(device.pk))
        batch = TopologyDiscoveryBatch.objects.create(
            source_task=task, source_target=target, device=device,
            protocol=TopologyDiscoveryBatch.Protocol.SNMP_LLDP,
            status=TopologyDiscoveryBatch.Status.SUCCESS,
            started_at=self.now, collected_at=self.now, finished_at=self.now,
        )
        interface = NetworkTopologyInterface.objects.create(
            device=device, stable_key=f'ifindex:{interface_name}', name=interface_name,
            first_seen_at=self.now, last_seen_at=self.now, last_batch=batch,
        )
        link = {
            'stable_link_key': link_key, 'local_interface': interface,
            'protocols': ['snmp_lldp'], 'status': 'stale', 'confidence': confidence,
            'first_seen_at': self.now, 'last_seen_at': self.now, 'last_batch': batch,
        }
        if remote_device is not None:
            link['remote_device'] = remote_device
            link['remote_interface'] = NetworkTopologyInterface.objects.create(
                device=remote_device, stable_key='ifindex:Eth0', name='Eth0',
                first_seen_at=self.now, last_seen_at=self.now,
            )
        if remote_system_name is not None:
            link['remote_system_name'] = remote_system_name
        if resolution_status is not None:
            link['resolution_status'] = resolution_status
        NetworkTopologyLink.objects.create(**link)
        return interface

    def test_network_roles_accept_chinese_english_and_keep_unknown_devices(self):
        from topology.operations import build_operations_snapshot

        cases = (
            ('防火墙', 'firewall', 0),
            ('汇聚交换机', 'distribution_switch', 2),
            ('', 'network_other', None),
        )
        devices = {}
        for index, (device_type, _role, _tier) in enumerate(cases):
            devices[device_type] = Network_Device.objects.create(
                device_name=f'NET-{index}', ip=f'10.0.0.{index + 1}',
                device_type=device_type,
            )
        ap = Network_Device.objects.create(
            device_name='AP-01', ip='10.0.0.9', device_type='AP',
        )
        topology = build_operations_snapshot(now=self.now)['topology']
        nodes = {node['id']: node for node in topology['nodes']}

        for device_type, role, tier in cases:
            with self.subTest(device_type=device_type):
                node = nodes[f'networks:{devices[device_type].pk}']
                self.assertEqual(node['role'], role)
                if tier is not None:
                    self.assertEqual(node['tier'], tier)
        self.assertEqual(
            (nodes[f'networks:{ap.pk}']['kind'], nodes[f'networks:{ap.pk}']['role']),
            ('endpoint', 'access_point'),
        )

    def test_invalid_endpoint_address_is_unplaced(self):
        """解析不出地址的终端不猜父节点，标 unplaced 而不是挂到出口设备。"""
        from topology.operations import build_operations_snapshot

        access = Network_Device.objects.create(
            device_name='ACCESS', ip='10.30.0.3', device_type='access switch',
        )
        camera = WeakCurrentDevice.objects.create(
            device_name='CAM-01', ip='not-an-ip', device_type='摄像机',
        )

        topology = build_operations_snapshot(now=self.now)['topology']
        camera_node = next(
            node for node in topology['nodes'] if node['id'] == f'weakcurrent:{camera.pk}'
        )
        access_node = next(
            node for node in topology['nodes'] if node['id'] == f'networks:{access.pk}'
        )

        self.assertIsNone(camera_node['parent_id'])
        self.assertEqual(camera_node['parent_ids'], [])
        self.assertEqual(camera_node['attachment_source'], 'unplaced')
        self.assertEqual(camera_node['attachment_evidence'], [])
        self.assertEqual(topology['attachment_edges'], [])
        self.assertEqual(access_node['child_count'], 0)

    def test_ap_physical_relationship_beats_subnet_inference_and_stays_physical(self):
        from topology.operations import build_operations_snapshot

        switch = Network_Device.objects.create(
            device_name='ACCESS', ip='10.40.0.2', device_type='access switch',
        )
        ap = Network_Device.objects.create(
            device_name='AP-01', ip='10.40.0.3', device_type='ap',
        )
        self.discovered_link(
            switch, link_key='a' * 64, remote_device=ap,
            resolution_status='resolved', confidence='0.90',
        )

        topology = build_operations_snapshot(now=self.now)['topology']
        ap_node = next(node for node in topology['nodes'] if node['id'] == f'networks:{ap.pk}')

        self.assertEqual(ap_node['parent_id'], f'networks:{switch.pk}')
        self.assertEqual(ap_node['attachment_source'], 'physical_discovered')
        self.assertEqual(topology['attachment_edges'][0]['attachment_source'], 'physical_discovered')
        self.assertEqual(topology['physical_edges'][0]['status'], 'stale')

    def test_snapshot_includes_allowlisted_physical_topology(self):
        from topology.operations import build_operations_snapshot

        device = Network_Device.objects.create(
            device_name='core', ip='192.0.2.80', vendor='cisco',
            password='never-export-password', snmp_community='private-community',
        )
        self.discovered_link(
            device, link_key='f' * 64, remote_system_name='edge-unresolved',
        )

        topology = build_operations_snapshot(now=self.now)['topology']

        self.assertEqual(topology['mode'], 'hybrid')
        self.assertEqual(topology['interfaces'][0]['name'], 'Gi1')
        self.assertEqual(topology['physical_edges'][0]['kind'], 'physical_discovered')
        self.assertNotIn('password', str(topology))
        self.assertNotIn('community', str(topology))

    def test_topology_database_failure_is_isolated_and_sanitized(self):
        from topology.operations import build_operations_snapshot

        with patch(
            'topology.operations._build_topology',
            side_effect=DatabaseError('secret database coordinates'),
        ):
            snapshot = build_operations_snapshot(now=self.now)

        self.assertEqual(snapshot['topology'], {'error': 'topology_unavailable'})
        self.assertNotIn('secret database coordinates', str(snapshot))



