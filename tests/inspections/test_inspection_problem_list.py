"""设备巡检问题明细：分页在 SQL 层，导出覆盖整个结果集。

对应 PROJECT_HEALTH_REPORT P1-01 验收：该视图的 SQL 行数不随任务记录数变化，
明细查询带 LIMIT。
"""
import csv
from io import StringIO

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from net.inspections.queue import enqueue_task
from net.models import (
    InspectionProfile,
    Network_Device,
    Network_Device_Inspection,
    TaskRun,
)
from tests.auth import login_reader


class InspectionProblemListTests(TestCase):
    def setUp(self):
        login_reader(self.client)
        self.profile = InspectionProfile.objects.create(
            name='问题明细巡检',
            device_type=InspectionProfile.DeviceType.NETWORK_DEVICE,
            selected_items=['cpu'],
        )
        self.devices = Network_Device.objects.bulk_create([
            Network_Device(device_name=f'SW-{index:03d}', ip=f'192.0.2.{index + 1}')
            for index in range(25)
        ])
        self.task = enqueue_task(
            self.profile, [device.pk for device in self.devices],
            TaskRun.Source.MANUAL,
        )
        targets = {target.target_id: target for target in self.task.target_runs.all()}
        Network_Device_Inspection.objects.bulk_create([
            Network_Device_Inspection(
                device=device,
                task_target=targets[str(device.pk)],
                status='success',
                is_reachable=True,
                summary=f'ROW-{index:02d}',
            )
            for index, device in enumerate(self.devices)
        ])
        # bulk_create 会按 details 重算报告投影；空 details 下类别为空，
        # 这里直接把「CPU 属硬件组」的投影补上。
        Network_Device_Inspection.objects.update(
            report_problem_types='CPU', report_severity='warning',
        )
        self.url = f'/inspections/tasks/{self.task.pk}/problems/'

    def bootstrap(self, response):
        self.assertEqual(response.status_code, 200)
        return response.context['problems_bootstrap']

    def test_page_reads_only_the_current_page_in_sql(self):
        with CaptureQueriesContext(connection) as queries:
            data = self.bootstrap(self.client.get(self.url, {'category': '硬件', 'page': 2}))

        self.assertEqual(data['count'], 25)
        self.assertEqual(len(data['rows']), 5)
        quoted = connection.ops.quote_name
        # 明细列（summary/report_metrics）只该出现在当页那条 SELECT 里。
        body_queries = [
            query['sql'] for query in queries
            if quoted('summary') in query['sql']
            and quoted('report_metrics') in query['sql']
        ]
        self.assertEqual(len(body_queries), 1)
        self.assertIn('LIMIT 5 OFFSET 20', body_queries[0])
        # 明细大字段（raw_output/details）不参与分页查询。
        self.assertNotIn(quoted('details'), body_queries[0])
        self.assertNotIn(quoted('raw_output'), body_queries[0])

    def test_sort_and_filter_reach_the_query(self):
        descending = self.bootstrap(self.client.get(self.url, {
            'category': '硬件', 'sort': 'asset', 'order': 'desc',
        }))
        self.assertEqual(
            [row['cells']['asset']['text'] for row in descending['rows'][:2]],
            ['SW-024 (192.0.2.25)', 'SW-023 (192.0.2.24)'],
        )

        filtered = self.bootstrap(self.client.get(self.url, {
            'category': '硬件', 'filter_asset': 'SW-007',
        }))
        self.assertEqual(filtered['count'], 1)
        self.assertEqual(filtered['rows'][0]['cells']['asset']['text'], 'SW-007 (192.0.2.8)')

    def test_csv_export_covers_every_page_not_just_the_first(self):
        response = self.client.get(self.url, {'category': '硬件', 'format': 'csv'})

        self.assertEqual(response.status_code, 200)
        rows = list(csv.DictReader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows), 25)
        self.assertIn('ROW-24', rows[-1]['具体问题'])
