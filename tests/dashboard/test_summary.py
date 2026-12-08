from datetime import timedelta
import hashlib
from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse
from tests.auth import login_admin
from tests.payloads import payload_text
from django.utils import timezone

from net.models import (
    Computer,
    ComputerAnalysis,
    Error_Monitor,
    Error_Network_Device,
    Error_Server,
    WeakCurrentDevice,
    Monitor_Inspection,
    Network_Device,
    Network_Device_Inspection,
    RecordStatus,
    Server,
    Server_Inspection,
)
from net.dashboard.assets import DASHBOARD_SUMMARY_ERROR_MESSAGE, build_asset_card_summaries
from tests.devices.pc.helpers import add_analysis_issue, create_log_file


class DashboardSummaryTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def _analysis(self, computer, name, *, status=RecordStatus.SUCCESS, created_at):
        log_file = create_log_file(
            computer=computer,
            source_path=f'C:/logs/{name}.json',
            modified_at=created_at,
            content_hash=hashlib.sha256(name.encode()).hexdigest(),
            import_status='imported',
            payload={'computer_name': computer.computer_name},
        )
        analysis = ComputerAnalysis.objects.create(
            computer=computer,
            log_file=log_file,
            status=status,
            summary=f'{name} analysis',
        )
        ComputerAnalysis.objects.filter(pk=analysis.pk).update(created_at=created_at)
        analysis.refresh_from_db()
        return analysis

    def _network_inspection(
        self, device, *, status=RecordStatus.SUCCESS, is_reachable=True,
    ):
        return Network_Device_Inspection.objects.create(
            device=device,
            status=status,
            is_reachable=is_reachable,
            summary='network inspection',
        )

    def test_pc_status_uses_each_devices_latest_analysis_not_today(self):
        """Changing the newest analysis must change only that PC's card status."""
        yesterday = timezone.now() - timedelta(days=1)
        old_normal = Computer.objects.create(computer_name='PC-OLD-NORMAL')
        abnormal = Computer.objects.create(computer_name='PC-ABNORMAL')
        Computer.objects.create(computer_name='PC-UNCHECKED')
        self._analysis(old_normal, 'old-normal', created_at=yesterday)
        self._analysis(abnormal, 'older-normal', created_at=yesterday)
        self.abnormal = self._analysis(
            abnormal,
            'latest-abnormal',
            status=RecordStatus.FAILED,
            created_at=timezone.now(),
        )

        summary = next(
            item for item in build_asset_card_summaries()
            if item['key'] == 'computers'
        )

        self.assertEqual(summary['normal'], 1)
        self.assertEqual(summary['abnormal'], 1)
        self.assertEqual(summary['unchecked'], 1)
        self.assertEqual(summary['last_run_at'], self.abnormal.created_at)

    def test_pc_analysis_with_errors_is_abnormal(self):
        """Removing the error check would incorrectly classify this PC as normal."""
        computer = Computer.objects.create(computer_name='PC-WITH-ERROR')
        analysis = self._analysis(
            computer, 'analysis-error', created_at=timezone.now(),
        )
        add_analysis_issue(analysis, 'software', 'Unsupported software found')

        summary = next(
            item for item in build_asset_card_summaries()
            if item['key'] == 'computers'
        )

        self.assertEqual(summary['normal'], 0)
        self.assertEqual(summary['abnormal'], 1)
        self.assertEqual(summary['unchecked'], 0)

    def test_infrastructure_partial_or_unreachable_is_abnormal(self):
        """Dropping status or reachability from the condition would hide an outage."""
        normal = Network_Device.objects.create(device_name='SW-NORMAL', ip='192.0.2.11')
        partial = Network_Device.objects.create(device_name='SW-PARTIAL', ip='192.0.2.12')
        unreachable = Network_Device.objects.create(
            device_name='SW-UNREACHABLE', ip='192.0.2.13',
        )
        self._network_inspection(normal)
        self._network_inspection(partial, status=RecordStatus.PARTIAL)
        self._network_inspection(unreachable, is_reachable=False)

        summary = next(
            item for item in build_asset_card_summaries()
            if item['key'] == 'networks'
        )

        self.assertEqual(summary['normal'], 1)
        self.assertEqual(summary['abnormal'], 2)

    def test_linked_inspection_error_makes_an_asset_abnormal(self):
        """巡检成功但挂着错误记录不算健康：网络设备／服务器／安全设备同一套口径。"""
        device = Network_Device.objects.create(device_name='SW-ERROR', ip='192.0.2.14')
        Error_Network_Device.objects.create(
            inspection=self._network_inspection(device),
            error_message={'interface': 'down'},
        )
        server = Server.objects.create(name='SERVER-ERROR', ip='192.0.2.15')
        Error_Server.objects.create(
            inspection=Server_Inspection.objects.create(
                server=server, status=RecordStatus.SUCCESS, is_reachable=True,
            ),
            error_message={'disk': 'low'},
        )
        monitor = WeakCurrentDevice.objects.create(
            device_name='CAMERA-ERROR', ip='192.0.2.16',
        )
        Error_Monitor.objects.create(
            inspection=Monitor_Inspection.objects.create(
                monitor=monitor, status=RecordStatus.SUCCESS, is_reachable=True,
            ),
            error_message={'storage': 'degraded'},
        )

        summaries = {item['key']: item for item in build_asset_card_summaries()}

        for key in ('networks', 'servers', 'weakcurrent'):
            with self.subTest(key=key):
                self.assertEqual(summaries[key]['normal'], 0)
                self.assertEqual(summaries[key]['abnormal'], 1)

    def test_domain_card_degrades_alone_when_one_of_its_queries_fails(self):
        """域卡由三个查询合成：任一失败只让这张卡报错，其它卡照常给数，异常原文不外泄。"""
        with patch(
            'net.dashboard.assets._domain_group_summary',
            side_effect=DatabaseError('dsn=postgres://user:hunter2@db-host/net'),
        ), self.assertLogs('net.dashboard.assets', level='ERROR') as captured:
            response = self.client.get(reverse('index'))

        self.assertEqual(response.status_code, 200)
        items = {item['key']: item for item in response.context['items']}
        self.assertEqual(items['domain']['error'], DASHBOARD_SUMMARY_ERROR_MESSAGE)
        # 域卡退回错误态后不再有半套数字：缺的字段不能凭空补 0。
        self.assertNotIn('security_group_total', items['domain'])
        self.assertNotIn('account_total', items['domain'])
        # 其余卡片必须照常，尤其不能被清零。
        self.assertIn('total', items['computers'])
        self.assertIn('total', items['networks'])
        # 失败得留下哪一类查询坏了，且只写分类名。
        self.assertIn('domain_groups', captured.output[0])
        self.assertNotIn('hunter2', payload_text(response, 'dashboard-index-bootstrap'))

    def test_summary_query_count_does_not_grow_with_asset_count(self):
        """Per-asset queries would make dashboard loading slow as inventory grows."""
        for number in range(20):
            Computer.objects.create(computer_name=f'PC-QUERY-{number}')
            Network_Device.objects.create(
                device_name=f'SW-QUERY-{number}', ip=f'192.0.2.{number + 20}',
            )

        # 人员、域账户、域计算机、域分组及四类设备各使用一条固定汇总查询。
        with self.assertNumQueries(8):
            build_asset_card_summaries()
