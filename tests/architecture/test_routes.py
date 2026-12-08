import uuid

from django.test import TestCase
from django.urls import reverse

from tests.auth import login_reader
from tests.payloads import bootstrap

from net.models import (
    Computer, Domain_Account, Domain_Computer, Monitor_Inspection, Network_Device,
    Network_Device_Inspection, People, Server, Server_Inspection, WeakCurrentDevice,
)


class DetailRouteTests(TestCase):
    def setUp(self):
        login_reader(self.client)
        self.person = People.objects.create(
            name='张三', employee_id='EMP-001', department='运维部')
        self.computer = Computer.objects.create(
            computer_name='PC-ROUTE-01', ip_addresses='192.0.2.11')
        self.network = Network_Device.objects.create(
            device_name='SW-ROUTE-01', ip='192.0.2.21', vendor='Cisco')
        self.server = Server.objects.create(
            name='SRV-ROUTE-01', ip='192.0.2.31', server_type='linux')
        self.monitor = WeakCurrentDevice.objects.create(
            device_name='CAM-ROUTE-01', ip='192.0.2.41', vendor='Hikvision')
        self.domain_account = Domain_Account.objects.create(
            account_name='域用户', login_name='EXAMPLE\\domain-user')
        self.domain_computer = Domain_Computer.objects.create(
            computer_name='DOMAIN-PC-01', os='Windows 11')
        self.network_record = Network_Device_Inspection.objects.create(
            device=self.network, summary='CPU 使用率异常')
        self.server_record = Server_Inspection.objects.create(
            server=self.server, summary='服务器巡检完成')
        self.monitor_record = Monitor_Inspection.objects.create(
            monitor=self.monitor, summary='弱电设备巡检完成')

    def get(self, name, args=None):
        response = self.client.get(reverse(name, args=args))
        self.assertEqual(response.status_code, 200)
        return response

    def test_every_object_kind_has_list_and_detail(self):
        assets = {
            'people': self.person.pk, 'computers': self.computer.pk,
            'networks': self.network.pk, 'servers': self.server.pk,
            'weakcurrent': self.monitor.pk,
        }
        for kind, pk in assets.items():
            with self.subTest(kind=kind):
                self.get('asset_list', args=[kind])
                self.get('asset_detail', args=[kind, pk])
        for kind, record in (('networks', self.network_record),
                             ('servers', self.server_record),
                             ('weakcurrent', self.monitor_record)):
            with self.subTest(kind=kind):
                self.get('record_list', args=[kind])
                self.get('record_detail', args=[kind, record.pk])
        self.get('person_detail', args=[self.person.pk])
        self.get('domain_account_list')
        self.get('domain_account_detail', args=[self.domain_account.pk])
        self.get('domain_computer_list')
        self.get('domain_computer_detail', args=[self.domain_computer.pk])

    def test_unknown_asset_kinds_and_missing_assets_return_404(self):
        self.assertEqual(
            self.client.get(reverse('asset_list', args=['unknown'])).status_code, 404)
        self.assertEqual(
            self.client.get(reverse('asset_detail', args=['people', uuid.uuid4()])).status_code,
            404)

    def test_history_filter_keeps_the_asset_scope(self):
        other = Network_Device.objects.create(device_name='SW-ROUTE-OTHER', ip='192.0.2.22')
        Network_Device_Inspection.objects.create(device=other, summary='另一台设备巡检完成')

        response = self.client.get(reverse('asset_list', args=['networks']), {
            'object': 'records', 'target': str(self.network.pk),
            'filter_asset': 'SW-ROUTE', 'page_size': '50',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual([record['asset'] for record in response.context['page_obj']],
                         [str(self.network)])
        # 面板自己的筛选走 bootstrap 声明的表格端点：filter_category 钉住本页设备类别。
        endpoint = bootstrap(response, 'network-workspace-bootstrap')['logs']['endpoint']
        self.assertIn('filter_category=', endpoint)
        rows = self.client.get(endpoint, {
            'filter_asset': str(self.network), 'page_size': '50'}).json()['results']
        self.assertEqual([row['cells']['asset']['text'] for row in rows], [str(self.network)])

    def test_old_computer_statistics_route_is_deleted(self):
        self.assertEqual(self.client.get('/detail/computers/').status_code, 404)
