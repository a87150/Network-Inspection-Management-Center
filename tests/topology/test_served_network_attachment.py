"""终端归属用设备「服务网段」，不是设备管理地址网段。

管理地址只说明设备自己在哪里；真实网络的管理 VLAN 与业务 VLAN 不重合，所以
终端 IP 从来落不进管理段。路由表的直连路由才是「这台设备有接口在这个网段」。
"""
from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase

from net.devices.network.observations import served_networks
from net.models import Computer, Network_Device, Network_Device_Inspection
from topology.operations import _build_topology
from topology.presentation import _network_node, build_enterprise_topology


ROUTE = {
    'destination': '10.15.103.0/24', 'protocol': 'Direct', 'preference': '0',
    'cost': '0', 'next_hop': '10.15.103.1', 'interface': 'Vlanif103',
}


def inspection(device, records):
    return Network_Device_Inspection.objects.create(
        device=device, status='success',
        details={'routing_table': {'records': records, 'count': len(records)}},
    )


def node_of(topology, computer):
    return next(
        node for node in topology['nodes'] if node['id'] == f'computers:{computer.pk}')


class ServedNetworkAttachmentTests(TestCase):
    def setUp(self):
        self.switch = Network_Device.objects.create(
            device_name='业务交换机', ip='172.16.9.1',
            device_type='switch', vendor='huawei',
        )
        inspection(self.switch, [ROUTE])
        self.computer = Computer.objects.create(
            computer_name='PC-业务', ip_addresses='10.15.103.50')

    def test_terminal_attaches_to_the_device_serving_its_business_network(self):
        topology = _build_topology()
        node = node_of(topology, self.computer)

        self.assertEqual(node['attachment_source'], 'inferred_subnet')
        self.assertEqual(node['parent_id'], f'networks:{self.switch.pk}')
        self.assertEqual(node['attachment_evidence'], [{
            'kind': 'subnet', 'ip': '10.15.103.50', 'network': '10.15.103.0/24',
        }])

    def test_management_network_is_not_used_once_route_evidence_exists(self):
        # 终端地址和交换机管理地址同段：服务网段是唯一来源时它不该被认领。
        same_as_management = Computer.objects.create(
            computer_name='PC-管理', ip_addresses='172.16.9.50')

        topology = _build_topology()
        node = node_of(topology, same_as_management)

        self.assertEqual(node['attachment_source'], 'unplaced')
        self.assertIsNone(node['parent_id'])
        self.assertEqual(node['parent_ids'], [])

    def test_site_label_still_comes_from_the_management_address(self):
        node = _network_node(self.switch, served_networks=served_networks())

        self.assertEqual(node['site'], '172.16')
        self.assertEqual(node['_subnet'], '172.16')
        self.assertEqual(
            {str(network) for network in node['_networks']}, {'10.15.103.0/24'})

    def test_device_without_route_evidence_keeps_the_management_fallback(self):
        network = Network_Device.objects.create(
            device_name='SW-管理', ip='10.30.0.1',
            device_type='switch', vendor='huawei',
        )
        computer = Computer.objects.create(
            computer_name='PC-管理', ip_addresses='10.30.0.90')

        topology = build_enterprise_topology(
            network_devices=[network], computers=[computer], servers=[],
            weak_current=[], physical={'links': []}, with_details=False,
            served_networks=served_networks(),
        )
        node = node_of(topology, computer)

        self.assertEqual(node['attachment_source'], 'inferred_subnet')
        self.assertEqual(node['parent_id'], f'networks:{network.pk}')

    def test_served_networks_failure_degrades_to_the_management_subnet(self):
        network = Network_Device.objects.create(
            device_name='SW-降级', ip='10.30.0.1',
            device_type='switch', vendor='huawei',
        )
        inspection(network, [ROUTE])
        computer = Computer.objects.create(
            computer_name='PC-降级', ip_addresses='10.30.0.90')

        with patch(
            'topology.operations.observations.served_networks',
            side_effect=DatabaseError('connection refused'),
        ):
            topology = _build_topology()

        self.assertNotIn('error', topology, '路由表区域挂了不该把整张拓扑换成 error')
        node = node_of(topology, computer)
        self.assertEqual(node['attachment_source'], 'inferred_subnet')
        self.assertEqual(node['parent_id'], f'networks:{network.pk}')
