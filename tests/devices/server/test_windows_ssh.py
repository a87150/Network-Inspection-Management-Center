"""Windows OpenSSH collector transport tests, with only SSH I/O mocked."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from net.infrastructure.windows_ssh import collect_windows_ssh


def encoded(payload):
    return base64.b64encode(json.dumps(payload).encode('utf-8'))


class WindowsSshCollectorTests(SimpleTestCase):
    def setUp(self):
        self.server = SimpleNamespace(
            ip='192.0.2.60', port=22, username='inspect', password='ssh-fixture-secret',
            api_token='agent-fixture-secret',
        )
        self.payload = {
            'computer_name': 'WIN-SRV',
            'cpu': {'usage_percent': 12, 'logical_processors': 8},
            'services': [{'Name': 'Spooler', 'DisplayName': 'Print Spooler', 'Status': 1, 'StartType': 2}],
            'logs': [{'id': 7031, 'level': 'Error', 'message': 'service crashed'}],
        }

    def fake_client(self, payload, *, code=0, stderr=b'', output=None):
        stdin = Mock()
        stdin.channel = Mock()
        stdout = Mock()
        stdout.read.return_value = encoded(payload) if output is None else output
        stdout.channel.recv_exit_status.return_value = code
        error = Mock()
        error.read.return_value = stderr
        client = Mock()
        client.exec_command.return_value = (stdin, stdout, error)
        return client, stdin

    def collect(self, payload, selected_items=('cpu',), **options):
        client, stdin = self.fake_client(payload, **options)
        with patch('net.infrastructure.windows_ssh._connect', return_value=client) as connect:
            result = collect_windows_ssh(self.server, selected_items=list(selected_items), timeout=7)
        return result, client, stdin, connect

    def test_ssh_runs_one_shot_powershell_through_stdin_and_returns_selected_evidence(self):
        result, client, stdin, connect = self.collect(self.payload, ['cpu', 'services'])

        self.assertEqual(result.status, 'success')
        self.assertEqual(result.data, {'cpu': self.payload['cpu'], 'services': self.payload['services']})
        self.assertEqual(set(result.raw), {'cpu', 'services'})
        connect.assert_called_once_with(self.server, 7)
        client.exec_command.assert_called_once_with(
            'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command -', timeout=7,
        )
        script = stdin.write.call_args.args[0].decode('ascii')
        self.assertIn("$Fields = @('cpu','services')", script)
        self.assertNotIn('ssh-fixture-secret', script)
        stdin.channel.shutdown_write.assert_called_once_with()
        client.close.assert_called_once_with()

    def test_ssh_validation_error_is_sanitized_and_preserves_valid_cpu(self):
        payload = {
            **self.payload,
            'collection_errors': {'services': ['PermissionDenied ssh-fixture-secret']},
        }
        result, _client, _stdin, _connect = self.collect(payload, ['cpu', 'services'])

        self.assertEqual(result.status, 'partial')
        self.assertEqual(result.data, {'cpu': self.payload['cpu'], 'services': self.payload['services']})
        self.assertIn('采集错误', result.message)
        self.assertNotIn('ssh-fixture-secret', result.message + str(result.raw))

    def test_nonzero_exit_reports_stderr_without_leaking_password(self):
        result, _client, _stdin, _connect = self.collect(
            self.payload, ['cpu'], code=1, stderr=b'Get-CimInstance failed password=ssh-fixture-secret',
        )

        self.assertFalse(result.reachable)
        self.assertEqual(result.status, 'failed')
        self.assertIn('Windows SSH 采集失败', result.message)
        self.assertIn('Get-CimInstance failed', result.message)
        self.assertNotIn('ssh-fixture-secret', result.message)

    def test_nonzero_exit_without_stderr_reports_the_exit_code(self):
        result, _client, _stdin, _connect = self.collect(self.payload, ['cpu'], code=2, stderr=b'')

        self.assertEqual(result.status, 'failed')
        self.assertIn('退出码 2', result.message)

    def test_invalid_output_and_missing_output_fail_closed(self):
        for output in (b'', b'not base64 !!!', base64.b64encode(b'{"cpu":'), base64.b64encode(b'[]')):
            with self.subTest(output=output):
                result, _client, _stdin, _connect = self.collect(self.payload, ['cpu'], output=output)
                self.assertEqual(result.status, 'failed')
                self.assertEqual(result.data, {})

    def test_connection_failure_is_reported_without_leaking_password(self):
        with patch('net.infrastructure.windows_ssh._connect', side_effect=RuntimeError('auth failed ssh-fixture-secret')):
            result = collect_windows_ssh(self.server, selected_items=['cpu'])

        self.assertEqual(result.status, 'failed')
        self.assertIn('Windows SSH 采集失败', result.message)
        self.assertNotIn('ssh-fixture-secret', result.message)

    def test_ssh_payload_with_missing_selected_field_is_a_failed_collection_not_transport_error(self):
        result, _client, _stdin, _connect = self.collect({'cpu': {'usage_percent': 12}}, ['memory'])

        self.assertTrue(result.reachable)
        self.assertEqual(result.status, 'failed')
        self.assertEqual(result.data, {})
        self.assertIn('缺少有效采集证据', result.message)
