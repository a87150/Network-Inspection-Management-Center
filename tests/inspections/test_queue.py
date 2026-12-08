import json
from datetime import datetime, timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from tests.devices.pc.helpers import create_log_file

from net.inspections.queue import (
    MAX_TARGETS_PER_TASK,
    cancel_task,
    claim_next_task,
    enqueue_task,
    finish_task,
    recover_expired_tasks,
    renew_lease,
)
from net.models import (
    ComputerAnalysisProfile,
    InspectionProfile,
    Network_Device,
    Server,
    TaskRun,
)


class EnqueueTaskTests(TestCase):
    def setUp(self):
        self.profile = InspectionProfile.objects.create(
            name='服务器日常巡检',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['reachability', 'cpu'],
        )
        self.server = Server.objects.create(
            name='应用服务器', ip='192.0.2.41', server_type='linux', os='Ubuntu 24.04',
        )

    def test_enqueue_snapshots_server_target_and_profile_items(self):
        task = enqueue_task(self.profile, [self.server.pk], TaskRun.Source.MANUAL)

        self.assertEqual(task.task_type, TaskRun.TaskType.INSPECTION)
        self.assertEqual(task.status, TaskRun.Status.QUEUED)
        self.assertEqual(task.total_targets, 1)
        self.assertEqual(task.selected_items_snapshot, ['reachability', 'cpu'])
        self.assertEqual(task.target_scope_snapshot, {
            'targets': [{'target_id': str(self.server.pk), 'target_type': 'server'}],
        })
        target = task.target_runs.get()
        self.assertEqual((target.target_type, target.target_id),
                         ('server', str(self.server.pk)))
        self.assertEqual(target.target_snapshot['ip'], '192.0.2.41')
        self.assertNotIn('password', target.target_snapshot)

    def test_enqueue_accepts_over_a_thousand_targets_in_one_task(self):
        Server.objects.bulk_create(
            [Server(name='批量服务器 %d' % index, ip='198.51.100.%d' % (index + 1),
                    server_type='linux') for index in range(1200)],
            batch_size=200,
        )
        target_ids = list(Server.objects.order_by('pk').values_list('pk', flat=True))

        task = enqueue_task(self.profile, target_ids, TaskRun.Source.MANUAL)

        self.assertEqual(task.total_targets, len(target_ids))
        self.assertEqual(task.target_runs.count(), len(target_ids))
        self.assertTrue(all(task.target_runs.values_list('execution_scope_key', flat=True)))

    def test_enqueue_rejects_a_target_list_beyond_the_hard_ceiling(self):
        self.assertGreaterEqual(MAX_TARGETS_PER_TASK, 5000)
        with self.assertRaises(ValidationError) as caught:
            enqueue_task(self.profile,
                         [str(index) for index in range(MAX_TARGETS_PER_TASK + 1)],
                         TaskRun.Source.MANUAL)
        self.assertIn('一次最多添加', '；'.join(caught.exception.messages))

    def test_enqueue_snapshots_public_snmp_settings_and_excludes_all_secrets(self):
        profile = InspectionProfile.objects.create(
            name='网络混合巡检',
            device_type=InspectionProfile.DeviceType.NETWORK_DEVICE,
            selected_items=['device_info'],
        )
        device = Network_Device.objects.create(
            device_name='边界路由器', ip='192.0.2.88', connection_type='hybrid',
            username='ssh-user', password='ssh-secret',
            snmp_version='v3', snmp_port=1161,
            snmp_security_level='authPriv', snmp_username='snmp-user',
            snmp_auth_protocol='sha256', snmp_auth_password='auth-secret',
            snmp_priv_protocol='aes128', snmp_priv_password='priv-secret',
            snmp_context_name='tenant-a', snmp_retries=5,
        )

        snapshot = enqueue_task(profile, [device.pk], TaskRun.Source.MANUAL
                                ).target_runs.get().target_snapshot
        rendered = json.dumps(snapshot, ensure_ascii=False)

        self.assertEqual(snapshot['snmp_username'], 'snmp-user')
        self.assertEqual((snapshot['snmp_port'], snapshot['snmp_retries']), (1161, 5))
        self.assertEqual(snapshot['connection_type'], 'hybrid')
        self.assertIsNone(snapshot['port'])
        for secret in ('ssh-secret', 'auth-secret', 'priv-secret', 'ssh-user'):
            self.assertNotIn(secret, rendered)

    def test_enqueue_snapshots_profile_and_asset_state_before_later_edits(self):
        from net.models import AlertChannel, AlertPolicy
        self.profile.target_selector = {'mode': 'filtered', 'vendor': 'Ubuntu'}
        self.profile.alert_policy_mode = 'override'
        self.profile.save(update_fields=['target_selector', 'alert_policy_mode'])
        policy = AlertPolicy.objects.create(name='排队的告警策略', mode='override')
        policy.channels.add(AlertChannel.objects.create(
            name='queued route', channel_type='feishu'))
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        task = enqueue_task(self.profile, [self.server.pk], TaskRun.Source.MANUAL)
        self.server.name = '已改名服务器'
        self.server.save(update_fields=['name'])
        self.profile.timeout_seconds = 300
        self.profile.target_selector = {'mode': 'all'}
        self.profile.save(update_fields=['timeout_seconds', 'target_selector'])

        self.assertEqual(task.profile_snapshot['timeout_seconds'], 60)
        self.assertEqual(task.profile_snapshot['target_selector'],
                         {'mode': 'filtered', 'vendor': 'Ubuntu'})
        self.assertEqual(task.profile_snapshot['alert_policy_mode'], 'override')
        self.assertEqual(task.target_runs.get().target_snapshot['name'], '应用服务器')

    def test_enqueue_detaches_caller_owned_parameter_structures(self):
        parameters = {'window': {'minutes': 15}}
        task = enqueue_task(
            self.profile,
            [{'target_type': 'server', 'target_id': self.server.pk,
              'target_snapshot': {'name': 'untrusted caller value'}}],
            TaskRun.Source.MANUAL,
            overrides={'parameters': parameters},
        )
        parameters['window']['minutes'] = 99

        self.assertEqual(task.parameters_snapshot, {'window': {'minutes': 15}})
        self.assertEqual(task.target_runs.get().target_snapshot['name'], '应用服务器')

    def test_enqueue_rejects_invalid_input_before_writing_anything(self):
        cases = (
            # 项目必须由配置启用
            (self.profile, [self.server.pk],
             {'overrides': {'selected_items': ['disk_usage']}}),
            # 声明类型必须落在配置适用范围内
            (self.profile, [{'target_type': 'monitor', 'target_id': self.server.pk}], {}),
            # 不可序列化的调用方快照
            (self.profile, [{'target_type': 'server', 'target_id': self.server.pk,
                             'target_snapshot': {'bad': {1, 2, 3}}}], {}),
            # 非有限数会在 JSON 解析期才炸
            (self.profile, [self.server.pk],
             {'overrides': {'parameters': {'threshold': float('nan')}}}),
            # 畸形队列控制
            (self.profile, [self.server.pk], {'overrides': ['selected_items']}),
            (self.profile, [self.server.pk],
             {'overrides': {'available_at': datetime(2026, 1, 1, 9, 0)}}),
            # 不是任何已知配置对象
            (object(), [self.server.pk], {}),
        )
        for profile, targets, kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    enqueue_task(profile, targets, TaskRun.Source.MANUAL, **kwargs)
                self.assertEqual(TaskRun.objects.count(), 0)

    def test_enqueue_rejects_duplicate_active_normalized_scope(self):
        enqueue_task(self.profile, [self.server.pk], TaskRun.Source.MANUAL)

        with self.assertRaises(ValidationError):
            enqueue_task(self.profile, [str(self.server.pk)], TaskRun.Source.MANUAL)

        self.assertEqual(TaskRun.objects.count(), 1)


class ComputerAnalysisEnqueueTests(TestCase):
    def test_enqueue_analysis_uses_only_log_targets_and_excludes_raw_payload(self):
        profile = ComputerAnalysisProfile.objects.create(
            name='计算机日志分析',
            analysis_items=['patches', 'defender'],
            software_policy_path='config/software-policy.ini',
            minimum_windows_release='24H2',
            defender_update_max_days=3,
            defender_scan_max_days=5,
            patch_max_days=14,
            uptime_max_hours=72,
            cpu_max_percent=85,
            memory_max_percent=80,
            kms_servers=['kms1.example.test', '192.0.2.10'],
        )
        log = create_log_file(
            source_path='C:/inspection-logs/PC-01.json',
            modified_at=timezone.now(),
            content_hash='a' * 64,
            import_status='imported',
            payload={'host': 'PC-01', 'secret_like_value': 'never snapshot raw payload'},
        )

        task = enqueue_task(profile, [log.pk], TaskRun.Source.MANUAL)

        target = task.target_runs.get()
        self.assertEqual(task.task_type, TaskRun.TaskType.COMPUTER_ANALYSIS)
        self.assertEqual((target.target_type, target.target_id),
                         ('computer_log', str(log.pk)))
        self.assertEqual(target.target_snapshot['content_hash'], 'a' * 64)
        self.assertNotIn('payload', target.target_snapshot)
        self.assertEqual(task.profile_snapshot['minimum_windows_release'], '24H2')
        self.assertEqual(task.profile_snapshot['kms_servers'],
                         ['kms1.example.test', '192.0.2.10'])


class LeaseQueueTests(TestCase):
    def setUp(self):
        self.profile = InspectionProfile.objects.create(
            name='服务器租约巡检',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['reachability'],
        )
        self.first_server = Server.objects.create(
            name='最早服务器', ip='192.0.2.42', server_type='linux')
        self.second_server = Server.objects.create(
            name='较晚服务器', ip='192.0.2.43', server_type='linux')
        self.now = timezone.now().replace(microsecond=0)

    def _enqueue(self, *, servers=None, profile=None, **kwargs):
        servers = servers or [self.first_server]
        overrides = {'available_at': self.now, **kwargs.pop('overrides', {})}
        return enqueue_task(profile or self.profile, [server.pk for server in servers],
                            TaskRun.Source.MANUAL, overrides=overrides, **kwargs)

    def _target(self, task, *, status, at=None):
        at = at or self.now
        target = task.target_runs.first()
        target.status = status
        target.started_at = at
        target.finished_at = at
        target.save()
        return target

    def test_claims_oldest_available_task_once(self):
        first = self._enqueue(overrides={'available_at': self.now - timedelta(minutes=2)})
        second = self._enqueue(servers=[self.second_server],
                               overrides={'available_at': self.now - timedelta(minutes=1)})

        claimed = claim_next_task('worker-a', lease_seconds=30, now=self.now)

        self.assertEqual(claimed.pk, first.pk)
        self.assertEqual(claimed.status, TaskRun.Status.RUNNING)
        self.assertEqual(claimed.worker_id, 'worker-a')
        self.assertEqual(claimed.attempt_count, 1)
        self.assertEqual(claimed.lease_expires_at, self.now + timedelta(seconds=30))
        self.assertEqual(claim_next_task('worker-b', lease_seconds=30, now=self.now).pk,
                         second.pk)
        self.assertIsNone(claim_next_task('worker-c', lease_seconds=30, now=self.now))

    def test_cancel_task_atomically_finishes_every_unfinished_target(self):
        task = self._enqueue(servers=[self.first_server, self.second_server])
        claim_next_task('worker-a', lease_seconds=30, now=self.now)

        cancelled = cancel_task(task.pk, now=self.now)

        self.assertEqual(cancelled.status, TaskRun.Status.CANCELLED)
        self.assertEqual((cancelled.progress, cancelled.completed_targets), (100, 2))
        self.assertEqual((cancelled.successful_targets, cancelled.failed_targets), (0, 0))
        self.assertEqual(cancelled.finished_at, self.now)
        self.assertIsNone(cancelled.lease_expires_at)
        self.assertIsNone(cancelled.active_scope_key)
        self.assertFalse(renew_lease(cancelled.pk, 'worker-a', lease_seconds=30))
        self.assertEqual(set(cancelled.target_runs.values_list('status', flat=True)),
                         {TaskRun.Status.CANCELLED})
        self.assertTrue(all(value == self.now for value in
                            cancelled.target_runs.values_list('finished_at', flat=True)))

    def test_cancel_task_rejects_an_already_finished_task_without_changes(self):
        task = self._enqueue()
        first_cancel = cancel_task(task.pk, now=self.now)

        with self.assertRaisesMessage(ValidationError, '任务已经结束'):
            cancel_task(task.pk, now=self.now + timedelta(seconds=1))

        task.refresh_from_db()
        self.assertEqual(task.finished_at, first_cancel.finished_at)

    def test_renewal_requires_current_lease_owner_and_stays_in_one_window(self):
        self._enqueue()
        claimed = claim_next_task('worker-a', lease_seconds=60, now=self.now)

        self.assertFalse(renew_lease(claimed.pk, 'worker-b', lease_seconds=60))
        for elapsed_seconds in (10, 20, 30):
            with patch('net.inspections.queue.timezone.now',
                       return_value=self.now + timedelta(seconds=elapsed_seconds)):
                self.assertTrue(renew_lease(claimed.pk, 'worker-a', lease_seconds=60))

        claimed.refresh_from_db()
        self.assertEqual(claimed.lease_expires_at, self.now + timedelta(seconds=90))

    def test_expired_lease_cannot_be_renewed_by_its_old_owner(self):
        task = self._enqueue(overrides={'available_at': self.now - timedelta(minutes=2)})
        claim_next_task('worker-a', lease_seconds=30, now=self.now - timedelta(minutes=1))

        self.assertFalse(renew_lease(task.pk, 'worker-a', lease_seconds=30))
        self.assertFalse(renew_lease('not-a-uuid', 'worker-a', lease_seconds=30))

    def test_expired_running_task_is_requeued_for_one_later_owner(self):
        self._enqueue()
        claimed = claim_next_task('worker-a', lease_seconds=30, now=self.now)
        recovery_time = self.now + timedelta(seconds=31)

        self.assertEqual(recover_expired_tasks(now=recovery_time), 1)
        claimed.refresh_from_db()
        self.assertEqual(claimed.status, TaskRun.Status.QUEUED)
        self.assertEqual(claimed.worker_id, '')
        self.assertIsNone(claimed.lease_expires_at)
        reclaimed = claim_next_task('worker-b', lease_seconds=30, now=recovery_time)
        self.assertEqual((reclaimed.pk, reclaimed.worker_id, reclaimed.attempt_count),
                         (claimed.pk, 'worker-b', 2))

    def test_recovery_and_finish_use_immutable_target_type_after_profile_change(self):
        task = self._enqueue()
        claimed = claim_next_task('worker-a', lease_seconds=30, now=self.now)
        target = claimed.target_runs.get()
        target.status = TaskRun.Status.RUNNING
        target.started_at = self.now
        target.save()
        self.profile.device_type = InspectionProfile.DeviceType.NETWORK_DEVICE
        self.profile.save(update_fields=['device_type'])
        recovery_at = self.now + timedelta(seconds=31)

        self.assertEqual(recover_expired_tasks(now=recovery_at), 1)
        claim_next_task('worker-b', lease_seconds=30, now=recovery_at)
        target.refresh_from_db()
        target.status = TaskRun.Status.SUCCESS
        target.started_at = recovery_at
        target.finished_at = recovery_at
        target.save()
        with patch('net.inspections.queue.timezone.now',
                   return_value=recovery_at + timedelta(seconds=1)):
            finished = finish_task(task.pk, 'worker-b')

        self.assertEqual(finished.status, TaskRun.Status.SUCCESS)

    def test_finish_aggregates_target_outcomes_and_preserves_full_error(self):
        task = self._enqueue(servers=[self.first_server, self.second_server])
        claimed = claim_next_task('worker-a', lease_seconds=30, now=self.now)
        targets = list(claimed.target_runs.order_by('target_id'))
        targets[0].status = TaskRun.Status.SUCCESS
        targets[0].started_at = self.now
        targets[0].finished_at = self.now
        targets[0].save()
        full_error = 'connection refused: ' + ('x' * 3000)
        targets[1].status = TaskRun.Status.FAILED
        targets[1].started_at = self.now
        targets[1].finished_at = self.now
        targets[1].error_message = full_error
        targets[1].save()

        finished = finish_task(task.pk, 'worker-a')

        self.assertEqual(finished.status, TaskRun.Status.PARTIAL)
        self.assertEqual((finished.progress, finished.completed_targets), (100, 2))
        self.assertEqual((finished.successful_targets, finished.failed_targets), (1, 1))
        self.assertIsNone(finished.active_scope_key)
        self.assertLess(len(finished.error_summary), len(full_error))
        self.assertEqual(finished.target_runs.get(pk=targets[1].pk).error_message,
                         full_error)

    def test_finish_keeps_one_partial_target_as_parent_partial_with_zero_successes(self):
        task = self._enqueue()
        claim_next_task('worker-a', lease_seconds=30, now=self.now)
        self._target(task, status=TaskRun.Status.PARTIAL)

        finished = finish_task(task.pk, 'worker-a')

        self.assertEqual(finished.status, TaskRun.Status.PARTIAL)
        self.assertEqual((finished.successful_targets, finished.failed_targets), (0, 1))

    def test_finish_rejects_a_target_terminal_state_that_bypassed_its_audit_contract(self):
        task = self._enqueue()
        claim_next_task('worker-a', lease_seconds=30, now=self.now)
        task.target_runs.update(status=TaskRun.Status.FAILED)

        with self.assertRaises(ValidationError):
            finish_task(task.pk, 'worker-a')

        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.RUNNING)

    def test_stale_worker_cannot_finish_or_release_a_reclaimed_task(self):
        task = self._enqueue()
        claim_next_task('worker-a', lease_seconds=30, now=self.now)
        reclaimed_at = self.now + timedelta(seconds=31)
        self.assertEqual(recover_expired_tasks(now=reclaimed_at), 1)
        reclaimed = claim_next_task('worker-b', lease_seconds=30, now=reclaimed_at)
        self._target(task, status=TaskRun.Status.SUCCESS, at=reclaimed_at)
        worker_b_lease = reclaimed.lease_expires_at

        with patch('net.inspections.queue.timezone.now',
                   return_value=reclaimed_at + timedelta(seconds=1)), \
                self.assertRaises(ValidationError):
            finish_task(task.pk, 'worker-a')

        task.refresh_from_db()
        self.assertEqual((task.status, task.worker_id, task.lease_expires_at),
                         (TaskRun.Status.RUNNING, 'worker-b', worker_b_lease))
        self.assertEqual(task.active_scope_key, task.scope_key)
        with patch('net.inspections.queue.timezone.now',
                   return_value=reclaimed_at + timedelta(seconds=2)):
            finished = finish_task(task.pk, 'worker-b')
        self.assertEqual(finished.status, TaskRun.Status.SUCCESS)

    def test_current_worker_cannot_finish_after_its_lease_expires(self):
        task = self._enqueue()
        claimed = claim_next_task('worker-a', lease_seconds=30, now=self.now)
        self._target(task, status=TaskRun.Status.SUCCESS)
        original_lease = claimed.lease_expires_at

        with patch('net.inspections.queue.timezone.now',
                   return_value=self.now + timedelta(seconds=31)), \
                self.assertRaises(ValidationError):
            finish_task(task.pk, 'worker-a')

        task.refresh_from_db()
        self.assertEqual((task.status, task.lease_expires_at, task.active_scope_key),
                         (TaskRun.Status.RUNNING, original_lease, task.scope_key))

    def test_recovery_marks_task_failed_after_bounded_lease_attempts(self):
        task = self._enqueue()
        attempt_now = self.now
        for attempt in range(3):
            claimed = claim_next_task(f'worker-{attempt}', lease_seconds=30, now=attempt_now)
            self.assertEqual(claimed.pk, task.pk)
            attempt_now += timedelta(seconds=31)
            self.assertEqual(recover_expired_tasks(now=attempt_now), 1)

        task.refresh_from_db()
        target = task.target_runs.get()
        self.assertEqual((task.status, task.attempt_count, task.active_scope_key),
                         (TaskRun.Status.FAILED, 3, None))
        self.assertEqual(target.status, TaskRun.Status.FAILED)
        self.assertIn('最大重试次数', target.error_message)

    def test_expired_task_with_terminal_targets_aggregates_without_retry(self):
        for servers, statuses, expected in (
            ([self.first_server], (TaskRun.Status.SUCCESS,), TaskRun.Status.SUCCESS),
            ([self.first_server, self.second_server],
             (TaskRun.Status.SUCCESS, TaskRun.Status.FAILED), TaskRun.Status.PARTIAL),
        ):
            with self.subTest(statuses=statuses):
                task = self._enqueue(servers=servers)
                claimed = claim_next_task('worker-a', lease_seconds=30, now=self.now)
                targets = list(claimed.target_runs.order_by('target_id'))[:len(statuses)]
                for target, status in zip(targets, statuses, strict=False):
                    target.status = status
                    target.started_at = self.now
                    target.finished_at = self.now
                    target.save()

                self.assertEqual(
                    recover_expired_tasks(now=self.now + timedelta(seconds=31)), 1)

                task.refresh_from_db()
                self.assertEqual(task.status, expected)
                self.assertEqual(task.attempt_count, 1)
                self.assertIsNone(task.active_scope_key)

    def test_finish_rejects_queued_or_incomplete_task_without_releasing_scope(self):
        queued = self._enqueue()

        with self.assertRaises(ValidationError):
            finish_task(queued.pk, 'worker-a')

        queued.refresh_from_db()
        self.assertEqual(queued.status, TaskRun.Status.QUEUED)
        self.assertEqual(queued.active_scope_key, queued.scope_key)

    def test_terminal_completion_releases_scope_for_a_later_run(self):
        task = self._enqueue()
        claim_next_task('worker-a', lease_seconds=30, now=self.now)
        self._target(task, status=TaskRun.Status.SUCCESS)
        finish_task(task.pk, 'worker-a')

        later = self._enqueue()
        self.assertNotEqual(later.pk, task.pk)


class QueueSerializationTests(TransactionTestCase):
    def test_serialized_claimers_never_receive_the_same_task(self):
        profile = InspectionProfile.objects.create(
            name='串行抢占巡检',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['reachability'],
        )
        server = Server.objects.create(name='串行服务器', ip='192.0.2.44',
                                       server_type='linux')
        now = timezone.now()
        queued = enqueue_task(profile, [server.pk], TaskRun.Source.MANUAL,
                              overrides={'available_at': now})

        first = claim_next_task('worker-one', lease_seconds=30, now=now)
        second = claim_next_task('worker-two', lease_seconds=30, now=now)

        self.assertEqual(first.pk, queued.pk)
        self.assertIsNone(second)
        queued.refresh_from_db()
        self.assertEqual(queued.worker_id, 'worker-one')


class RecoveryBatchTests(TransactionTestCase):
    """过期租约恢复：每批独立提交，认领不再持有恢复的锁。"""

    def setUp(self):
        self.profile = InspectionProfile.objects.create(
            name='批量恢复巡检',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['reachability'],
        )
        self.now = timezone.now().replace(microsecond=0)
        self.servers = Server.objects.bulk_create([
            Server(name=f'批量服务器{index:03d}', ip=f'192.0.2.{100 + index}',
                   server_type='linux') for index in range(25)
        ])

    def test_recovery_commits_one_batch_at_a_time(self):
        from net.inspections import queue as queue_module

        for index, server in enumerate(self.servers):
            task = enqueue_task(self.profile, [server.pk], TaskRun.Source.MANUAL,
                                overrides={'available_at': self.now})
            self.assertEqual(claim_next_task(
                f'worker-{index}', lease_seconds=30, now=self.now).pk, task.pk)

        real = queue_module._recover_expired_batch
        calls = []

        def crash_after_first_batch(now):
            calls.append(now)
            if len(calls) == 2:
                raise OperationalError('simulated crash between recovery batches')
            return real(now)

        with patch('net.inspections.queue._recover_expired_batch',
                   side_effect=crash_after_first_batch), \
                self.assertRaises(OperationalError):
            recover_expired_tasks(now=self.now + timedelta(seconds=31))

        # 第一批 20 条已提交；若整份恢复共用一个事务，这里会仍是 25 条 running。
        self.assertEqual(TaskRun.objects.filter(status=TaskRun.Status.QUEUED).count(), 20)
        self.assertEqual(TaskRun.objects.filter(status=TaskRun.Status.RUNNING).count(), 5)
