"""人工介入判断只做存在性查询，不把失败目标的结果快照整片读出来。

任务详情原来用 values_list('result_snapshot') 拉全部失败目标再 any()：任务失败
目标越多，这次请求反序列化的 JSON 越多。判断本身只需要「有没有」。
"""
import re

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from net.domain.tasks import enqueue_domain_operation
from net.models import Domain_Controller_Config, Domain_Computer
from tests.payloads import payload_text


class ManualInterventionQueryShapeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('query-shape', is_staff=True)
        self.computer = Domain_Computer.objects.create(
            computer_name='SHAPE-PC-01',
            distinguished_name='CN=SHAPE-PC-01,DC=example,DC=test',
            is_active=True,
        )
        Domain_Controller_Config.objects.create(
            pk=1, name='Test Domain', host='ldap.example.test', port=389,
            base_dn='DC=example,DC=test', bind_username='svc-domain',
        )
        self.operation = enqueue_domain_operation(
            requested_by=self.user,
            object_type='computer',
            action='move_ou',
            target_ids=[self.computer.pk],
            parameters={'destination_dn': 'OU=Managed,DC=example,DC=test'},
        )
        task = self.operation.task
        completed_at = timezone.now()
        target = task.target_runs.get()
        target.status = 'failed'
        target.started_at = completed_at
        target.finished_at = completed_at
        target.error_message = '新增用户结果不确定，需要人工核查。'
        target.result_snapshot = {'stage': 'manual_intervention_required'}
        target.save(update_fields=[
            'status', 'started_at', 'finished_at', 'error_message', 'result_snapshot',
        ])
        task.status = 'failed'
        task.started_at = completed_at
        task.finished_at = completed_at
        task.progress = 100
        task.completed_targets = 1
        task.failed_targets = 1
        task.save(update_fields=[
            'status', 'started_at', 'finished_at', 'progress',
            'completed_targets', 'failed_targets',
        ])
        self.operation.status = 'failed'
        self.operation.started_at = completed_at
        self.operation.finished_at = completed_at
        self.operation.save(update_fields=['status', 'started_at', 'finished_at'])

    def test_detail_reads_no_failed_target_snapshot_bulk(self):
        self.client.force_login(self.user)
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(reverse('task_detail', args=[self.operation.task.pk]))
        self.assertEqual(response.status_code, 200)
        # 详情以注水 JSON 下发，正文里的中文是 \uXXXX 转义，按 payload 读。
        self.assertIn('人工检查目录对象', payload_text(response, 'detail-bootstrap'))

        statements = [item['sql'] for item in captured.captured_queries]

        def bulk_reads_failed_snapshots(sql):
            """选出 result_snapshot 列、又按 status 过滤 —— 正是旧写法。

            只看 SELECT 列表会把「按 status 过滤存在性」的新写法也算进来，
            所以 status 必须出现在 WHERE 里才算。
            """
            head, tail = re.split(r'\s+FROM\s+', sql, maxsplit=1, flags=re.I)
            predicate = re.split(r'\s+WHERE\s+', tail, maxsplit=1, flags=re.I)
            return (
                'result_snapshot' in head
                and len(predicate) > 1
                and 'status' in predicate[1]
            )

        bulk = [sql for sql in statements if bulk_reads_failed_snapshots(sql)]
        self.assertEqual(bulk, [], '任务详情仍在批量读取失败目标的 result_snapshot')
        bounded = [
            sql for sql in statements
            if 'net_tasktargetrun' in sql and 'LIMIT 1' in sql
        ]
        self.assertTrue(bounded, '人工介入判断没有走带 LIMIT 1 的存在性查询')
