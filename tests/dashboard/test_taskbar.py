from django.test import TestCase
from django.urls import reverse
from tests.auth import login_admin

from net.models import (
    ComputerAnalysisProfile,
    InspectionProfile,
    PeopleSyncSource,
    TaskRun,
    TaskTargetRun,
)
from net.inspections.task_summary import inspection_task_queryset, summarize_task, summarize_tasks

COUNT_KEYS = ('normal', 'abnormal', 'pending', 'cancelled')


class HomeTaskbarTests(TestCase):
    def setUp(self):
        login_admin(self.client)
        self.profile = InspectionProfile.objects.create(
            name='首页巡检配置',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['cpu'],
        )

    def make_tasks(self, count, *, task_type):
        for number in range(count):
            TaskRun.objects.create(
                task_type=task_type,
                source=TaskRun.Source.MANUAL,
                inspection_profile=self.profile,
                total_targets=1,
                target_scope_snapshot={
                    'targets': [{'target_type': 'server', 'target_id': str(number)}],
                },
            )

    def make_people_task(self):
        source = PeopleSyncSource.objects.create(
            name='人员目录同步预览',
            source_type=PeopleSyncSource.SourceType.FEISHU,
            source_key='home-taskbar-people',
        )
        TaskRun.objects.create(
            task_type=TaskRun.TaskType.PEOPLE_PREVIEW,
            source=TaskRun.Source.MANUAL,
            people_source=source,
            total_targets=1,
            target_scope_snapshot={
                'targets': [{'target_type': 'people_source', 'target_id': str(source.pk)}],
            },
        )

    def test_home_lists_ten_execution_tasks_and_paginates(self):
        """Dropping independent task pagination would hide inspection history."""
        self.make_tasks(12, task_type=TaskRun.TaskType.INSPECTION)

        response = self.client.get(reverse('index'))

        # 任务栏是岛渲染的，翻页走 tasks.json，这里看 bootstrap。
        bar = response.context['index_bootstrap']['taskbar']
        self.assertEqual(len(bar['rows']), 10)
        self.assertEqual((bar['page'], bar['pages']), (1, 2))

    def test_task_summary_reports_analysis_health(self):
        profile = ComputerAnalysisProfile.objects.create(
            name='首页分析配置',
            analysis_items=['activation'],
        )
        analysis_task = TaskRun.objects.create(
            task_type=TaskRun.TaskType.COMPUTER_ANALYSIS,
            source=TaskRun.Source.MANUAL,
            analysis_profile=profile,
            total_targets=4,
            target_scope_snapshot={
                'targets': [
                    {'target_type': 'computer_log', 'target_id': str(number)}
                    for number in range(4)
                ],
            },
        )
        for target_id, status, result in (
            ('0', TaskRun.Status.SUCCESS, TaskRun.Status.SUCCESS),
            ('1', TaskRun.Status.SUCCESS, TaskRun.Status.FAILED),
            ('2', TaskRun.Status.QUEUED, None),
            ('3', TaskRun.Status.CANCELLED, None),
        ):
            TaskTargetRun.objects.create(
                task=analysis_task,
                target_type=TaskTargetRun.TargetType.COMPUTER_LOG,
                target_id=target_id,
                status=status,
                result_snapshot={'status': result} if result else {},
            )

        with self.assertNumQueries(2):
            summaries = {
                summary['task'].pk: summary
                for summary in summarize_tasks(inspection_task_queryset())
            }

        analysis = summaries[analysis_task.pk]
        self.assertEqual(
            {key: analysis[key] for key in ('total',) + COUNT_KEYS},
            {'total': 4, 'normal': 1, 'abnormal': 1, 'pending': 1, 'cancelled': 1},
        )

    def test_task_summary_marks_unmaterialized_targets_as_pending(self):
        """Using loaded rows as the total would silently lose queued task targets."""
        task = TaskRun.objects.create(
            task_type=TaskRun.TaskType.INSPECTION,
            source=TaskRun.Source.MANUAL,
            inspection_profile=self.profile,
            total_targets=3,
            target_scope_snapshot={
                'targets': [
                    {'target_type': 'server', 'target_id': str(number)}
                    for number in range(3)
                ],
            },
        )
        TaskTargetRun.objects.create(
            task=task,
            target_type=TaskTargetRun.TargetType.SERVER,
            target_id='0',
            status=TaskRun.Status.SUCCESS,
            result_snapshot={'status': TaskRun.Status.SUCCESS},
        )

        summary = summarize_task(inspection_task_queryset().get(pk=task.pk))

        self.assertEqual(summary['total'], 3)
        self.assertEqual(summary['normal'], 1)
        self.assertEqual(summary['pending'], 2)
        self.assertTrue(summary['integrity_warning'])
        self.assertEqual(sum(summary[key] for key in COUNT_KEYS), summary['total'])

        response = self.client.get(reverse('index'))
        rows = response.context['index_bootstrap']['taskbar']['rows']
        self.assertIn(summary['integrity_warning'], [row['integrity_warning'] for row in rows])

