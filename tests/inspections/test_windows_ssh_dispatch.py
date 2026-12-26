"""Windows SSH mode must split cleanly from the existing Agent pull path."""

from unittest.mock import patch

from django.test import TestCase

from net.infrastructure.collection import CollectionResult
from net.inspections.executor import execute_target
from net.inspections.queue import claim_next_task, enqueue_task
from net.models import InspectionProfile, Server, Server_Inspection, TaskRun


class WindowsSshDispatchTests(TestCase):
    def setUp(self):
        self.profile = InspectionProfile.objects.create(
            name='Windows SSH 分流', device_type='server', selected_items=['cpu'],
        )

    def claim(self, server):
        task = enqueue_task(self.profile, [server.pk], 'manual')
        claim_next_task('ssh-dispatch', 30)
        return task.target_runs.get()

    def success(self):
        return CollectionResult(True, 'success', data={'cpu': {'usage_percent': 21}}, raw={'cpu': {'usage_percent': 21}})

    @patch('net.inspections.executor.collect_windows_http')
    @patch('net.inspections.executor.collect_windows_ssh')
    def test_windows_ssh_dispatches_to_ssh_and_freezes_the_mode(self, ssh_collect, http_collect):
        server = Server.objects.create(
            ip='192.0.2.61', server_type='windows', connection_type='ssh',
            username='inspect', password='secret', api_token='old-agent-token',
        )
        target = self.claim(server)
        ssh_collect.return_value = self.success()

        outcome = execute_target(target, worker_id='ssh-dispatch')

        self.assertEqual(outcome.status, TaskRun.Status.SUCCESS)
        self.assertEqual(target.target_snapshot['connection_type'], 'ssh')
        ssh_collect.assert_called_once()
        http_collect.assert_not_called()
        self.assertEqual(Server_Inspection.objects.get().details['cpu'], {'usage_percent': 21})

    @patch('net.inspections.executor.collect_windows_http')
    @patch('net.inspections.executor.collect_windows_ssh')
    def test_windows_default_keeps_the_agent_http_path(self, ssh_collect, http_collect):
        server = Server.objects.create(ip='192.0.2.62', server_type='windows')
        target = self.claim(server)
        http_collect.return_value = self.success()

        outcome = execute_target(target, worker_id='ssh-dispatch')

        self.assertEqual(outcome.status, TaskRun.Status.SUCCESS)
        self.assertEqual(target.target_snapshot['connection_type'], 'http_agent')
        http_collect.assert_called_once()
        ssh_collect.assert_not_called()

    @patch('net.inspections.executor.collect_windows_http')
    @patch('net.inspections.executor.collect_windows_ssh')
    def test_windows_ssh_requires_credentials_before_connecting(self, ssh_collect, http_collect):
        server = Server.objects.create(
            ip='192.0.2.63', server_type='windows', connection_type='ssh',
        )
        target = self.claim(server)

        outcome = execute_target(target, worker_id='ssh-dispatch')

        self.assertEqual(outcome.status, TaskRun.Status.FAILED)
        self.assertIn('未配置 Windows SSH 账号和密码', outcome.error_message)
        ssh_collect.assert_not_called()
        http_collect.assert_not_called()

    @patch('net.inspections.executor._collect')
    def test_connection_mode_change_after_enqueue_blocks_collection(self, collect):
        server = Server.objects.create(
            ip='192.0.2.64', server_type='windows', connection_type='ssh',
            username='inspect', password='secret',
        )
        target = self.claim(server)
        server.connection_type = 'http_agent'
        server.save(update_fields=['connection_type'])

        outcome = execute_target(target, worker_id='ssh-dispatch')

        self.assertEqual(outcome.status, TaskRun.Status.FAILED)
        self.assertIn('连接配置', outcome.error_message)
        collect.assert_not_called()

    @patch('net.inspections.executor.collect_windows_ssh')
    def test_missing_credentials_failure_message_is_recorded_once(self, ssh_collect):
        server = Server.objects.create(
            ip='192.0.2.65', server_type='windows', connection_type='ssh',
            username='inspect', password='',
        )
        target = self.claim(server)

        outcome = execute_target(target, worker_id='ssh-dispatch')

        self.assertEqual(outcome.status, TaskRun.Status.FAILED)
        self.assertIn('未配置 Windows SSH 账号和密码', outcome.error_message)
        ssh_collect.assert_not_called()
