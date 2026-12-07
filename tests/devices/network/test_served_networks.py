"""服务网段来自路由表的直连路由，不是设备的管理地址。

四厂商真实回显经 ``collect_network_ssh`` 落库后，``served_networks()`` 要能读出
每台设备有接口所在的网段；主机路由（/32、/128）不是它服务的网段。
"""
from ipaddress import ip_network
from unittest.mock import Mock, patch

from django.test import TestCase

from net.devices.collection_profiles import resolve_collection_settings
from net.devices.network.default_profiles import (
    BRANDS,
    create_default_network_templates,
    function_rules,
)
from net.devices.network.observations import served_networks
from net.infrastructure.ssh_collectors import PAGING_COMMANDS, collect_network_ssh
from net.models import Network_Device, Network_Device_Inspection


# 华为/华三 display ip routing-table：直连路由的 next_hop 是自己的 SVI 地址，
# /32 是接口主机路由；静态默认路由不是直连，不能算服务网段。
ROUTE_EAST = """Route Flags: R - relay, D - download to fib
------------------------------------------------------------------------------
Routing Tables: Public
         Destinations : 6        Routes : 6

Destination/Mask    Proto   Pre  Cost      Flags NextHop         Interface

        0.0.0.0/0   Static  60   0          RD   192.0.2.1      Vlanif10
       10.15.0.0/24  Direct  0    0           D   10.15.0.254    Vlanif10
     10.15.103.0/24  Direct  0    0           D   10.15.103.1    Vlanif103
     10.15.104.0/24  Direct  0    0           D   10.15.104.1    Vlanif104
     10.15.103.1/32  Direct  0    0           D   127.0.0.1      Vlanif103
      10.15.0.254/32  Direct  0    0           D   127.0.0.1      Vlanif10
"""

# 思科 IOS / 锐捷 RGOS show ip route：直连路由协议是 C，L 是接口本机路由。
ROUTE_IOS = """Codes: L - local, C - connected, S - static, R - RIP, M - mobile, B - BGP
       D - EIGRP, EX - EIGRP external, O - OSPF, IA - OSPF inter area
       i - IS-IS, su - IS-IS summary, L1 - IS-IS level-1, L2 - IS-IS level-2
       ia - IS-IS inter area, * - candidate default, U - per-user static route
       o - ODR, P - periodic downloaded static route, H - NHRP, l - LISP
       a - application route, + - replicated route, % - next hop override

Gateway of last resort is 192.0.2.1 to network 0.0.0.0

S*    0.0.0.0/0 [1/0] via 192.0.2.1
      10.0.0.0/8 is variably subnetted, 4 subnets, 2 masks
C       10.15.0.0/24 is directly connected, Vlan10
L       10.15.0.254/32 is directly connected, Vlan10
C       10.15.103.0/24 is directly connected, Vlan103
L       10.15.103.1/32 is directly connected, Vlan103
"""

EXPECTED = {
    'huawei': {'10.15.0.0/24', '10.15.103.0/24', '10.15.104.0/24'},
    'h3c': {'10.15.0.0/24', '10.15.103.0/24', '10.15.104.0/24'},
    'cisco': {'10.15.0.0/24', '10.15.103.0/24'},
    'ruijie': {'10.15.0.0/24', '10.15.103.0/24'},
}

# 二层接入交换机没有 IP 路由表：华为/华三明确回零条，思科/锐捷是 L2 网关表或
# 没有默认路由的空路由表。两者都是「设备确实没有路由条目」，不是采集失败。
EMPTY_TABLE = {
    'huawei': 'Route Flags: R - relay, D - download to fib\n'
              '------------------------------------------------------------------------------\n'
              'Routing Tables: Public\n'
              '         Destinations : 0        Routes : 0\n',
    'h3c': 'Destinations : 0        Routes : 0\n',
    'cisco': 'Codes: L - local, C - connected, S - static, R - RIP\n'
             'Gateway of last resort is not set\n',
    'ruijie': 'Codes: L - local, C - connected, S - static, R - RIP\n'
              'Gateway of last resort is not set\n',
}

# 有路由、但没有默认路由：empty_pattern 明明命中回显里的那句，但解析结果非空，
# 不能被当成空表吞掉。
ROUTE_IOS_NO_DEFAULT = """Codes: L - local, C - connected, S - static, R - RIP, M - mobile, B - BGP
       D - EIGRP, EX - EIGRP external, O - OSPF, IA - OSPF inter area

Gateway of last resort is not set

      10.0.0.0/8 is variably subnetted, 2 subnets, 2 masks
C       10.15.103.0/24 is directly connected, Vlan103
L       10.15.103.1/32 is directly connected, Vlan103
"""


def collect(device, vendor, output, *, selected_items=('routing_table',)):
    """用真实模板 + 解析器跑一遍采集，返回 CollectionResult。"""
    responses = {PAGING_COMMANDS[vendor]: '',
                 function_rules(vendor)['commands']['routing_table'][0]: output}
    client = Mock()
    client.find_prompt.return_value = '<SW>'
    client.send_command.side_effect = (
        lambda command, _responses=responses, **kwargs: _responses[command])
    with patch('net.infrastructure.ssh_collectors._connect_network', return_value=client):
        return collect_network_ssh(device, selected_items=list(selected_items))


def inspection(device, details):
    return Network_Device_Inspection.objects.create(
        device=device, status='success', details=details)


class ServedNetworkEvidenceTests(TestCase):
    def setUp(self):
        create_default_network_templates()

    def device(self, vendor, device_type='router', ip='192.0.2.1'):
        network = Network_Device.objects.create(
            ip=ip, device_name='%s-%s' % (vendor, device_type),
            vendor=vendor, device_type=device_type,
        )
        network.collection_settings = resolve_collection_settings('networks', network)
        return network

    def test_all_four_vendors_real_route_tables_yield_their_direct_networks(self):
        for index, vendor in enumerate(BRANDS, start=1):
            with self.subTest(vendor=vendor):
                network = self.device(vendor, ip='192.0.2.%d' % index)
                output = ROUTE_EAST if vendor in {'huawei', 'h3c'} else ROUTE_IOS
                result = collect(network, vendor, output)
                self.assertEqual(result.status, 'success', result.message)
                inspection(network, result.data)

        networks = served_networks()
        for vendor, expected in EXPECTED.items():
            with self.subTest(vendor=vendor):
                network = Network_Device.objects.get(vendor=vendor)
                self.assertEqual(
                    {str(network_row) for network_row in networks[network.pk]},
                    expected,
                )
                # /32 主机路由不能当成设备服务 /24 网段。
                self.assertFalse(
                    any(row.prefixlen == 32 for row in networks[network.pk]))

    def test_empty_route_table_leaves_the_device_out_of_the_result(self):
        network = self.device('huawei')
        inspection(network, {'routing_table': {'records': [], 'count': 0}})

        self.assertNotIn(network.pk, served_networks())

    def test_broken_records_are_skipped_one_by_one(self):
        network = self.device('huawei')
        inspection(network, {'routing_table': {'records': [
            {'destination': '10.15.103.0/24', 'protocol': 'Direct',
             'next_hop': '10.15.103.1', 'interface': 'Vlanif103'},
            {'destination': '10.15.103.1/32', 'protocol': 'Direct',
             'next_hop': '127.0.0.1', 'interface': 'Vlanif103'},
            {'destination': '2001:db8:1::1/128', 'protocol': 'Direct',
             'next_hop': '::1', 'interface': 'Vlanif1'},
            {'destination': 'garbage', 'protocol': 'Direct'},
            {'destination': None, 'protocol': 'Direct'},
            {'protocol': 'Direct'},
            'not-a-record',
            None,
            # 大小写与厂商写法：direct / Connected；思科那条掩码是独立字段。
            {'destination': '10.15.104.0/24', 'protocol': 'direct'},
            {'destination': '10.15.105.0/24', 'protocol': 'Connected'},
            {'network': '10.15.106.0', 'prefix_length': '24', 'protocol': 'C'},
            {'destination': '10.15.107.0/24', 'protocol': 'Static'},
        ], 'count': 12}})

        self.assertEqual(
            {str(row) for row in served_networks()[network.pk]},
            {'10.15.103.0/24', '10.15.104.0/24', '10.15.105.0/24', '10.15.106.0/24'},
        )


class SwitchRouteTableCollectionTests(TestCase):
    """交换机默认也采路由表；空表必须是 count=0 的成功结果，不是 partial。"""

    def setUp(self):
        create_default_network_templates()

    def switch(self, vendor, ip='192.0.2.10'):
        network = Network_Device.objects.create(
            ip=ip, device_name='%s-接入交换机' % vendor,
            vendor=vendor, device_type='switch',
        )
        network.collection_settings = resolve_collection_settings('networks', network)
        return network

    def test_switch_type_collects_the_routing_table_by_default(self):
        for index, vendor in enumerate(BRANDS, start=1):
            with self.subTest(vendor=vendor):
                network = self.switch(vendor, ip='192.0.2.%d' % (10 + index))
                self.assertIn(
                    'routing_table',
                    network.collection_settings['selected_items'],
                )

    def test_two_layer_switch_empty_table_stays_success_with_zero_records(self):
        for index, vendor in enumerate(BRANDS, start=1):
            with self.subTest(vendor=vendor):
                network = self.switch(vendor, ip='192.0.2.%d' % (20 + index))
                result = collect(network, vendor, EMPTY_TABLE[vendor])

                self.assertEqual(result.status, 'success', result.message)
                self.assertEqual(
                    result.data['routing_table'], {'records': [], 'count': 0})

    def test_routes_without_a_default_route_are_not_treated_as_empty(self):
        # empty_pattern 命中的是「没有默认路由」那句话，不是「没有路由」：解析
        # 结果非空时必须走解析结果，不能被空表分支吞掉。
        for index, vendor in enumerate(('cisco', 'ruijie'), start=1):
            with self.subTest(vendor=vendor):
                network = self.switch(vendor, ip='192.0.2.%d' % (40 + index))
                result = collect(network, vendor, ROUTE_IOS_NO_DEFAULT)

                self.assertEqual(result.status, 'success', result.message)
                self.assertEqual(result.data['routing_table']['count'], 2)
                inspection(network, result.data)
                self.assertEqual(
                    served_networks()[network.pk],
                    {ip_network('10.15.103.0/24')},
                )
