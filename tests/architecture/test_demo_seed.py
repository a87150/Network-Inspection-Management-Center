"""演示种子的数据保护边界：幂等、UUID 冲突回滚、不误删非演示数据。

演示设备名、数量、页面展示是演示内容本身，改一版演示就要跟着改一次断言，
这些不再覆盖。
"""
import uuid
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from net.models import (
    Computer, ComputerAnalysis, ComputerLogFile, Domain_Account, Domain_Computer,
    Domain_Controller_Config, Domain_Group, Error_Monitor, Error_Network_Device,
    Error_Server, Monitor_Inspection, Network_Device, Network_Device_Inspection,
    People, PeopleSyncSource, Server, Server_Inspection, WeakCurrentDevice,
)

BUSINESS_MODELS = (
    People, Computer, ComputerLogFile, ComputerAnalysis, Network_Device,
    Network_Device_Inspection, Server, Server_Inspection, WeakCurrentDevice,
    Monitor_Inspection, Domain_Account, Domain_Computer, Domain_Controller_Config,
    Domain_Group, Error_Network_Device, Error_Server, Error_Monitor,
)

# 演示固定 UUID 命名空间里的日志身份；重置只认这一条精确身份。
DEMO_LOG_HASH = '5a6d844f48ecb09223016b93d251e8863f3767c6c9e756efcfc655ac7f9b76e5'


class DeterministicDemoSeedTests(TestCase):
    @staticmethod
    def _snapshot():
        """按模型计数 + 资产自然键取样：重跑后行不多不少，内容也没被换掉。"""
        return (
            {model._meta.label: model.objects.count() for model in BUSINESS_MODELS},
            tuple(People.objects.order_by('employee_id').values_list('employee_id', flat=True)),
            tuple(Computer.objects.order_by('computer_name').values_list('computer_name', flat=True)),
            tuple(Network_Device.objects.order_by('ip').values_list('ip', flat=True)),
            tuple(Server.objects.order_by('ip').values_list('ip', flat=True)),
            tuple(WeakCurrentDevice.objects.order_by('ip').values_list('ip', flat=True)),
            tuple(ComputerAnalysis.objects.order_by('summary').values_list('summary', flat=True)),
            # 记录行的固定 UUID 是任务结果和详情链接的引用目标，重跑后必须不变。
            tuple(Network_Device_Inspection.objects.order_by('pk').values_list('pk', flat=True)),
            tuple(Server_Inspection.objects.order_by('pk').values_list('pk', flat=True)),
            tuple(Monitor_Inspection.objects.order_by('pk').values_list('pk', flat=True)),
            tuple(ComputerAnalysis.objects.order_by('pk').values_list('pk', flat=True)),
        )

    @patch('requests.sessions.Session.request')
    def test_demo_seed_reset_is_repeatable_and_offline(self, request_mock):
        call_command('seed_demo_data', reset=True, stdout=StringIO())
        first = self._snapshot()

        call_command('seed_demo_data', reset=True, stdout=StringIO())

        self.assertEqual(self._snapshot(), first)
        request_mock.assert_not_called()

    def test_seed_adopts_a_sync_source_predating_the_fixed_uuids(self):
        legacy_pk = uuid.uuid4()
        legacy = PeopleSyncSource.objects.create(
            pk=legacy_pk, name='飞书', source_key='people-provider-feishu',
            source_type='feishu', is_enabled=True,
            credentials={'app_id': 'OLD', 'app_secret': 'OLD'},
        )
        person = People.objects.create(
            name='真实人员', employee_id='REAL-LEGACY-001', sync_source=legacy,
        )

        call_command('seed_demo_data', reset=True, stdout=StringIO())

        legacy.refresh_from_db()
        person.refresh_from_db()
        # 沿用的行保留主键，现有外键不会断。
        self.assertEqual(legacy.pk, legacy_pk)
        self.assertEqual(person.sync_source_id, legacy_pk)
        self.assertFalse(legacy.is_enabled)
        self.assertEqual(
            PeopleSyncSource.objects.filter(
                source_key='people-provider-feishu').count(), 1,
        )

    def test_reset_preserves_rows_outside_the_named_demo_scope(self):
        person = People.objects.create(name='真实人员', employee_id='REAL-001')
        device = Network_Device.objects.create(
            device_name='真实交换机', ip='203.0.113.200',
        )
        config = Domain_Controller_Config.objects.create(
            name='生产域控', host='dc.corp.internal', bind_username='svc-reader',
        )

        call_command('seed_demo_data', reset=True, stdout=StringIO())

        self.assertTrue(People.objects.filter(pk=person.pk).exists())
        self.assertTrue(Network_Device.objects.filter(pk=device.pk).exists())
        config.refresh_from_db()
        self.assertEqual(config.host, 'dc.corp.internal')

    def test_reset_preserves_non_demo_dependents_on_demo_assets_and_logs(self):
        call_command('seed_demo_data', reset=True, stdout=StringIO())
        demo_device = Network_Device.objects.get(ip='192.0.2.11')
        demo_computer = Computer.objects.get(computer_name='DEMO-PC-OPS-01')
        owned_inspection = Network_Device_Inspection.objects.get(
            device=demo_device, status='partial',
        )
        user_inspection = Network_Device_Inspection.objects.create(
            device=demo_device, status='success', summary='用户创建的巡检记录',
        )
        user_error = Error_Network_Device.objects.create(
            inspection=owned_inspection, error_message={'用户标记': '必须保留'},
        )
        owned_log = ComputerLogFile.objects.get(content_hash=DEMO_LOG_HASH)
        shared_log_analysis = ComputerAnalysis.objects.create(
            computer=demo_computer, log_file=owned_log, summary='共享演示日志的用户分析',
        )
        user_log = ComputerLogFile.objects.create(
            computer=demo_computer, collected_at=timezone.now(),
            collected_date=timezone.localdate(), platform='windows',
            content_hash='a' * 64,
        )
        user_log_analysis = ComputerAnalysis.objects.create(
            computer=demo_computer, log_file=user_log, summary='demo 协议下的用户分析',
        )

        call_command('seed_demo_data', reset=True, stdout=StringIO())

        for model, pk in (
            (Network_Device, demo_device.pk),
            (Network_Device_Inspection, user_inspection.pk),
            (Error_Network_Device, user_error.pk),
            (ComputerAnalysis, shared_log_analysis.pk),
            (ComputerLogFile, owned_log.pk),
            (ComputerLogFile, user_log.pk),
            (ComputerAnalysis, user_log_analysis.pk),
        ):
            with self.subTest(model=model.__name__, pk=str(pk)):
                self.assertTrue(model.objects.filter(pk=pk).exists())

    def test_asset_uuid_collision_is_controlled_and_rolls_back_every_write(self):
        conflict = Network_Device.objects.create(
            id=uuid.UUID('92f5508e-a97a-5a1a-8762-22b735e2826f'),
            device_name='用户设备', ip='203.0.113.201',
        )

        with self.assertRaisesMessage(CommandError, '演示数据 UUID 冲突'):
            call_command('seed_demo_data', reset=True, stdout=StringIO())

        conflict.refresh_from_db()
        self.assertEqual(conflict.ip, '203.0.113.201')
        self.assertFalse(People.objects.filter(employee_id='DEMO-P001').exists())
        self.assertFalse(Network_Device.objects.filter(ip='192.0.2.11').exists())

    def test_record_uuid_collision_is_not_deleted_or_overwritten(self):
        device = Network_Device.objects.create(
            device_name='用户交换机', ip='203.0.113.202',
        )
        conflict = Network_Device_Inspection.objects.create(
            id=uuid.UUID('d69ccd6f-def8-5c0f-b9d8-23b3c50c9ecc'),
            device=device, status='failed', summary='用户固定 UUID 巡检',
        )

        with self.assertRaisesMessage(CommandError, '演示数据 UUID 冲突'):
            call_command('seed_demo_data', reset=True, stdout=StringIO())

        conflict.refresh_from_db()
        self.assertEqual(conflict.device_id, device.pk)
        self.assertEqual(conflict.summary, '用户固定 UUID 巡检')
        self.assertFalse(People.objects.filter(employee_id='DEMO-P001').exists())

    def test_error_uuid_collision_is_not_deleted_or_overwritten(self):
        device = Network_Device.objects.create(
            device_name='用户交换机', ip='203.0.113.203',
        )
        inspection = Network_Device_Inspection.objects.create(
            device=device, status='failed', summary='用户巡检',
        )
        conflict = Error_Network_Device.objects.create(
            id=uuid.UUID('7e56bfd0-4a48-5497-a339-d8275db97799'),
            inspection=inspection, error_message={'用户异常': '不可覆盖'},
        )

        with self.assertRaisesMessage(CommandError, '演示数据 UUID 冲突'):
            call_command('seed_demo_data', reset=True, stdout=StringIO())

        conflict.refresh_from_db()
        self.assertEqual(conflict.inspection_id, inspection.pk)
        self.assertEqual(conflict.error_message, {'用户异常': '不可覆盖'})
        self.assertFalse(People.objects.filter(employee_id='DEMO-P001').exists())

    def test_reserved_log_hash_owned_by_other_computer_rolls_back_without_mutation(self):
        computer = Computer.objects.create(
            computer_name='USER-PC-LOG-01', os='Windows 11 Pro', user_name='用户-林工',
        )
        original_collected_at = timezone.now()
        conflict = ComputerLogFile.objects.create(
            computer=computer,
            collected_at=original_collected_at,
            collected_date=timezone.localdate(original_collected_at),
            platform='windows', content_hash=DEMO_LOG_HASH,
            payload={'owner': 'user', 'value': 17},
        )
        analysis = ComputerAnalysis.objects.create(
            computer=computer, log_file=conflict, status='failed',
            summary='用户日志分析', details={'owner': 'user'},
        )

        with self.assertRaisesMessage(CommandError, '演示日志身份冲突'):
            call_command('seed_demo_data', reset=True, stdout=StringIO())

        conflict.refresh_from_db()
        analysis.refresh_from_db()
        self.assertEqual(conflict.collected_at, original_collected_at)
        self.assertEqual(conflict.extra_fields, {'owner': 'user', 'value': 17})
        self.assertEqual(analysis.summary, '用户日志分析')
        self.assertEqual(analysis.details, {'owner': 'user'})
        self.assertFalse(People.objects.filter(employee_id='DEMO-P001').exists())
        self.assertFalse(Network_Device.objects.filter(ip='192.0.2.11').exists())

    def test_reset_preserves_non_owned_rows_using_a_legacy_demo_namespace(self):
        legacy_computer = Computer.objects.create(
            computer_name='DEMO-PC-01', os='Windows 11',
        )
        legacy_log = ComputerLogFile.objects.create(
            computer=legacy_computer, collected_at=timezone.now(),
            collected_date=timezone.localdate(), platform='windows',
            content_hash='f' * 64,
        )
        ComputerAnalysis.objects.create(
            computer=legacy_computer, log_file=legacy_log, summary='旧版演示记录',
        )

        call_command('seed_demo_data', reset=True, stdout=StringIO())

        self.assertTrue(Computer.objects.filter(computer_name='DEMO-PC-01').exists())
        self.assertTrue(ComputerLogFile.objects.filter(content_hash='f' * 64).exists())
        self.assertTrue(ComputerAnalysis.objects.filter(summary='旧版演示记录').exists())

    def test_reset_deletes_only_exact_orphan_legacy_computer_and_log_identity(self):
        legacy_computer = Computer.objects.create(
            computer_name='DEMO-PC-01', os='Windows 11', user_name='演示-张工',
        )
        exact_log = ComputerLogFile.objects.create(
            computer=legacy_computer, collected_at=timezone.now(),
            collected_date=timezone.localdate(), platform='windows',
            content_hash='03ce1696b1f9d7cf58632e13a534acba94ae49da32689ebf03cc5b93583baafc',
        )
        same_path_other_hash = ComputerLogFile.objects.create(
            computer=legacy_computer, collected_at=timezone.now(),
            collected_date=timezone.localdate(), platform='windows',
            content_hash='b' * 64,
        )

        call_command('seed_demo_data', reset=True, stdout=StringIO())

        self.assertTrue(Computer.objects.filter(pk=legacy_computer.pk).exists())
        self.assertFalse(ComputerLogFile.objects.filter(pk=exact_log.pk).exists())
        self.assertTrue(
            ComputerLogFile.objects.filter(pk=same_path_other_hash.pk).exists(),
        )
