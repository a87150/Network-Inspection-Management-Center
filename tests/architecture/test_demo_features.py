"""演示种子契约：离线、幂等、所有权安全、凭据不外泄。"""
from contextlib import ExitStack
from io import BytesIO, StringIO
from unittest.mock import patch
from zipfile import ZipFile

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from net.data_exchange.configuration import build_configuration_zip
from net.management.commands.seed_demo_data import _demo_uuid
from net.models import (
    DeviceConfigurationBackup, DomainOperation, InspectionProfile, Network_Device,
    People, PeopleSyncSource, Schedule, TaskRun, TaskTargetRun,
)
from net.models.domain import DomainOperationSecret


@override_settings(DEVICE_BACKUP_ENCRYPTION_KEY='ZGVtby1maXh0dXJlLWtleS1ub3QtcmVhbC0wMDAwMDA=')
class FinalDemoTests(TestCase):
    def seed(self, **kwargs):
        output = StringIO()
        with ExitStack() as stack:
            guards = [stack.enter_context(patch(target, side_effect=AssertionError('outbound I/O')))
                      for target in ('requests.sessions.Session.request', 'aiohttp.ClientSession._request',
                                     'smtplib.SMTP', 'smtplib.SMTP_SSL', 'paramiko.SSHClient.connect',
                                     'ldap3.Connection.bind')]
            call_command('seed_demo_data', stdout=output, **kwargs)
            for guard in guards:
                guard.assert_not_called()
        return output.getvalue()

    def test_seed_is_idempotent_offline_and_leaves_external_sources_disabled(self):
        self.seed()
        first = (People.objects.count(), TaskRun.objects.count(), TaskTargetRun.objects.count())
        for reset in (False, True):
            with self.subTest(reset=reset):
                self.seed(reset=reset)
        self.assertEqual(
            (People.objects.count(), TaskRun.objects.count(), TaskTargetRun.objects.count()),
            first,
        )
        self.assertFalse(Schedule.objects.filter(is_enabled=True).exists())
        self.assertFalse(PeopleSyncSource.objects.filter(is_enabled=True).exists())
        for source in PeopleSyncSource.objects.all():
            self.assertTrue(all(
                value.startswith('DEMO-ONLY-') for value in source.credentials.values()))

    def test_domain_operation_history_is_terminal_non_sensitive_and_idempotent(self):
        self.seed()
        self.seed()
        operations = list(DomainOperation.objects.all())
        self.assertTrue(operations)
        self.assertTrue(all(
            operation.status in TaskRun.TERMINAL_STATUSES
            and operation.task.status in TaskRun.TERMINAL_STATUSES
            for operation in operations
        ))
        self.assertTrue(all(operation.parameter_summary for operation in operations))
        self.assertFalse(any(
            any('password' in key.casefold() or 'secret' in key.casefold()
                for key in operation.parameter_summary)
            for operation in operations
        ))
        self.assertFalse(DomainOperationSecret.objects.exists())

    def test_saved_configurations_are_encrypted_and_unsupported_stays_explicit(self):
        self.seed()
        backups = DeviceConfigurationBackup.objects.all()
        self.assertTrue(backups.exists())
        for backup in backups:
            self.assertNotIn(b'hostname', bytes(backup.ciphertext))
            self.assertNotIn(b'sysname', bytes(backup.ciphertext))
        self.seed()
        with ZipFile(BytesIO(build_configuration_zip(Network_Device.objects.all()))) as archive:
            self.assertIn(b'missing', archive.read('manifest.csv'))

    def test_reset_preserves_unrelated_source_people_and_schedule(self):
        self.seed()
        source = PeopleSyncSource.objects.create(
            name='User source', source_key='user', source_type='feishu',
            credentials={'app_id': 'user', 'app_secret': 'user'},
        )
        person = People.objects.create(employee_id='USER', sync_source=source)
        profile = InspectionProfile.objects.create(name='User profile', device_type='server')
        schedule = Schedule.objects.create(
            inspection_profile=profile, kind='interval',
            interval_value=10, interval_unit='minutes',
        )
        self.seed(reset=True)
        self.assertTrue(PeopleSyncSource.objects.filter(pk=source.pk).exists())
        self.assertTrue(People.objects.filter(pk=person.pk, sync_source=source).exists())
        self.assertTrue(Schedule.objects.filter(pk=schedule.pk, inspection_profile=profile).exists())

    def test_new_source_uuid_collision_aborts_atomically(self):
        source = PeopleSyncSource.objects.create(
            id=_demo_uuid('people-source-feishu'), name='User source', source_key='user',
            source_type='feishu', credentials={'app_id': 'user', 'app_secret': 'user'},
        )
        with self.assertRaises(CommandError):
            self.seed(reset=True)
        self.assertEqual(People.objects.count(), 0)
        source.refresh_from_db()
        self.assertEqual(source.source_key, 'user')

    def test_reset_does_not_cascade_user_targets_on_demo_task(self):
        self.seed()
        task = TaskRun.objects.get(pk=_demo_uuid('demo-task-success'))
        extra = TaskTargetRun.objects.create(
            task=task, target_type='network_device', target_id='user-target',
        )
        # 所有权不再独占时，重置必须拒绝执行，而不是连带删掉用户的行。
        with self.assertRaises(CommandError):
            self.seed(reset=True)
        self.assertTrue(TaskTargetRun.objects.filter(pk=extra.pk).exists())
