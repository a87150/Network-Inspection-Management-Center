"""部署探活用的就绪端点。

背景：探活原来只请求 /login/ 与静态文件，而登录页不查库，所以数据库挂了
仍然 200。这个端点只回答「Web 进程还能不能用数据库」，匿名可达。
"""
from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase


class HealthzEndpointTests(TestCase):
    def test_anonymous_readiness_is_ok(self):
        response = self.client.get('/healthz/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')
        # Worker 状态只上报、不改变 HTTP 状态：Web 与 Worker 可以分开部署，
        # 把 Web 的就绪绑在 Worker 上会让负载均衡摘掉还能用的节点。
        self.assertIn(response.json()['worker'], ('running', 'stopped', 'unknown'))

    def test_database_outage_is_a_503_with_a_reason(self):
        failing = patch('index.views.health.connection')
        with failing as connection:
            connection.cursor.side_effect = OperationalError('database is down')
            response = self.client.get('/healthz/')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['status'], 'error')
        self.assertIn('database', response.json()['reason'])

    def test_a_stopped_worker_is_reported_without_failing_readiness(self):
        with patch('index.views.health._worker_running', return_value=False):
            response = self.client.get('/healthz/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['worker'], 'stopped')

    def test_a_running_worker_is_reported(self):
        with patch('index.views.health._worker_running', return_value=True):
            response = self.client.get('/healthz/')

        self.assertEqual(response.json()['worker'], 'running')

    def test_queue_backlog_is_reported(self):
        with patch('index.views.health._backlog_count', return_value=7):
            response = self.client.get('/healthz/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['backlog'], 7)

    def test_readiness_is_read_only(self):
        self.assertEqual(self.client.post('/healthz/').status_code, 405)

    def test_readiness_reveals_no_configuration(self):
        body = self.client.get('/healthz/').content.decode('utf-8')

        self.assertNotIn('DB_', body)
        self.assertNotIn('localhost', body)
