"""HTTP contracts for configuring and following Phase 2 background tasks."""

import csv

from tests import response_body
from tests.payloads import payload_text
from datetime import time
from io import StringIO
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from tests.auth import login_admin, login_reader
from django.utils import timezone

from net.models import (
    ComputerAnalysisProfile,
    InspectionProfile,
    Schedule,
    Server,
    TaskRun,
    TaskTargetRun,
)
from net.inspections.queue import enqueue_task


class TaskUiTestCase(TestCase):
    def setUp(self):
        self.admin = login_admin(self.client)
        self.linux = Server.objects.create(
            name='Linux 应用服务器', ip='192.0.2.210', server_type='linux',
        )
        self.windows = Server.objects.create(
            name='Windows 文件服务器', ip='192.0.2.211', server_type='windows',
        )
        self.server_profile = InspectionProfile.objects.create(
            name='服务器默认巡检',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['cpu', 'memory'],
            timeout_seconds=90,
            concurrent_workers=3,
            created_by=self.admin,
        )
        self.log_profile = ComputerAnalysisProfile.objects.create(
            name='计算机默认分析',
            analysis_items=['activation', 'resource'],
            concurrent_workers=2,
            created_by=self.admin,
        )

    def post_manual(self, data, *, follow=False):
        return self.client.post('/tasks/manual/', data, follow=follow)

    def test_manual_selected_enqueue_snapshots_filtered_targets_items_and_concurrency(self):
        response = self.post_manual({
            'profile_id': str(self.server_profile.pk),
            'target_mode': 'selected',
            'target_ids': [str(self.linux.pk)],
            'selected_items': ['cpu'],
            'concurrent_workers': '2',
            'next': reverse('asset_list', args=['servers']),
            'filter_server_type': 'linux',
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            urlsplit(response['Location']).path,
            reverse('task_detail', args=[TaskRun.objects.get().pk]),
        )
        task = TaskRun.objects.get()
        self.assertEqual((task.task_type, task.source), (TaskRun.TaskType.INSPECTION, TaskRun.Source.MANUAL))
        self.assertEqual(task.selected_items_snapshot, ['cpu'])
        self.assertEqual(task.parameters_snapshot['concurrent_workers'], 2)
        self.assertEqual(task.target_scope_snapshot['targets'],
                         [{'target_type': 'server', 'target_id': str(self.linux.pk)}])

    def test_manual_all_and_filtered_enqueue_snapshot_the_requested_server_scope(self):
        all_response = self.post_manual({
            'profile_id': str(self.server_profile.pk),
            'target_mode': 'all',
            'selected_items': ['cpu'],
            'next': reverse('asset_list', args=['servers']),
        })
        # 目标级互斥：同一台设备同一时刻只能有一个活动任务在采它。
        finished = timezone.now()
        TaskRun.objects.update(status=TaskRun.Status.CANCELLED, active_scope_key=None,
                               finished_at=finished, lease_expires_at=None)
        TaskTargetRun.objects.update(status=TaskRun.Status.CANCELLED,
                                     execution_scope_key=None, finished_at=finished)
        filtered_response = self.post_manual({
            'profile_id': str(self.server_profile.pk),
            'target_mode': 'filtered',
            'selected_items': ['memory'],
            'next': reverse('asset_list', args=['servers']),
            'filter_server_type': 'linux',
        })

        self.assertEqual(all_response.status_code, 302)
        self.assertEqual(filtered_response.status_code, 302)
        tasks = list(TaskRun.objects.order_by('created_at', 'pk'))
        self.assertEqual(len(tasks), 2)
        self.assertEqual(set(tasks[0].target_runs.values_list('target_id', flat=True)),
                         {str(self.linux.pk), str(self.windows.pk)})
        self.assertEqual(list(tasks[1].target_runs.values_list('target_id', flat=True)),
                         [str(self.linux.pk)])

    def test_manual_run_without_a_target_scope_uses_the_whole_profile_scope(self):
        response = self.post_manual({
            'profile_id': str(self.server_profile.pk),
            'next': reverse('asset_list', args=['servers']),
        })

        self.assertEqual(response.status_code, 302)
        task = TaskRun.objects.get()
        self.assertEqual(task.selected_items_snapshot, ['cpu', 'memory'])
        self.assertEqual(set(task.target_runs.values_list('target_id', flat=True)),
                         {str(self.linux.pk), str(self.windows.pk)})

    def test_manual_post_rejects_invalid_scopes_and_duplicates_without_writing(self):
        from uuid import uuid4
        from net.models import Network_Device
        network = Network_Device.objects.create(ip='192.0.2.250')
        base = {
            'profile_id': str(self.server_profile.pk),
            'next': reverse('asset_list', args=['servers']),
        }
        rejected = (
            {'target_mode': 'selected', 'target_ids': [str(network.pk)]},
            {'target_mode': 'selected', 'single_target_id': str(self.linux.pk),
             'target_ids': [str(uuid4())]},
            {'target_mode': 'selected', 'single_target_id': str(self.linux.pk),
             'target_ids': [str(self.linux.pk), str(self.windows.pk)]},
            {'target_mode': 'all', 'single_target_id': str(self.linux.pk),
             'target_ids': [str(self.linux.pk)]},
            {'target_mode': 'selected', 'single_target_id': str(network.pk),
             'target_ids': [str(network.pk)]},
            {'target_mode': 'selected', 'target_ids': [str(self.windows.pk)],
             'filter_server_type': 'linux'},
        )
        for data in rejected:
            with self.subTest(data=data):
                TaskRun.objects.all().delete()
                response = self.post_manual({**base, **data}, follow=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(TaskRun.objects.count(), 0)

        enqueue_task(self.server_profile, [self.linux.pk], TaskRun.Source.MANUAL,
                     overrides={'selected_items': ['cpu']})
        self.post_manual({**base, 'target_mode': 'selected',
                          'target_ids': [str(self.linux.pk)],
                          'selected_items': ['cpu']}, follow=True)
        self.assertEqual(TaskRun.objects.count(), 1)

    def test_invalid_profile_item_key_does_not_change_the_profile(self):
        response = self.client.post('/tasks/profiles/inspection/', {
            'profile_id': str(self.server_profile.pk),
            'name': self.server_profile.name,
            'device_type': 'server',
            'selected_items': ['not-registered'],
            'timeout_seconds': '60',
            'concurrent_workers': '4',
            'next': reverse('asset_list', args=['servers']),
        }, follow=True)

        self.assertEqual(response.status_code, 200)
        self.server_profile.refresh_from_db()
        self.assertEqual(self.server_profile.selected_items, ['cpu', 'memory'])

    def test_profile_schedule_form_updates_only_requested_profile(self):
        other = InspectionProfile.objects.create(
            name='其他服务器配置',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['cpu'],
        )
        response = self.client.post('/tasks/profiles/inspection/', {
            'profile_id': str(self.server_profile.pk),
            'name': self.server_profile.name,
            'device_type': 'server',
            'selected_items': ['cpu', 'memory'],
            'timeout_seconds': '120',
            'concurrent_workers': '5',
            'schedule_enabled': 'on',
            'schedule_kind': 'daily',
            'daily_time': '03:15',
            'next': reverse('asset_list', args=['servers']),
        })

        self.assertEqual(response.status_code, 302)
        schedule = Schedule.objects.get(inspection_profile=self.server_profile)
        self.assertEqual((schedule.kind, schedule.daily_time, schedule.is_enabled),
                         (Schedule.Kind.DAILY, time(3, 15), True))
        self.assertFalse(Schedule.objects.filter(inspection_profile=other).exists())
        self.server_profile.refresh_from_db()
        self.assertEqual((self.server_profile.timeout_seconds,
                          self.server_profile.concurrent_workers), (120, 5))

    def test_task_list_detail_and_export_follow_the_current_filter(self):
        login_reader(self.client)
        task = enqueue_task(self.server_profile, [self.linux.pk], TaskRun.Source.MANUAL)
        target = task.target_runs.get()
        target.status = TaskRun.Status.FAILED
        target.started_at = timezone.now()
        target.finished_at = timezone.now()
        target.error_message = 'SSH 连接超时'
        target.save()

        listing = self.client.get('/tasks/', {'filter_status': 'queued'})
        detail = self.client.get(f'/tasks/{task.pk}/')

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual([row.pk for row in listing.context['page_obj']], [task.pk])
        self.assertEqual([row.pk for row in detail.context['execution_page']], [target.pk])
        detail_body = payload_text(detail, 'detail-bootstrap')
        self.assertIn('SSH 连接超时', detail_body)
        export_url = listing.context['table_export_path']
        exported = self.client.get(export_url, {'filter_status': 'queued'})
        excluded = self.client.get(export_url, {'filter_status': 'success'})
        exported_rows = list(csv.DictReader(StringIO(response_body(exported).decode('utf-8-sig'))))
        self.assertEqual(len(exported_rows), 1)
        self.assertEqual(exported_rows[0]['状态'], '等待')
        self.assertEqual(list(csv.DictReader(StringIO(response_body(excluded).decode('utf-8-sig')))), [])

    def test_task_statistics_follow_the_current_filtered_result_set(self):
        success = enqueue_task(self.server_profile, [self.linux.pk], TaskRun.Source.MANUAL)
        TaskRun.objects.filter(pk=success.pk).update(
            status=TaskRun.Status.SUCCESS, active_scope_key=None, progress=100,
            completed_targets=1, successful_targets=1, finished_at=timezone.now(),
        )
        failed = enqueue_task(self.server_profile, [self.windows.pk], TaskRun.Source.MANUAL)
        TaskRun.objects.filter(pk=failed.pk).update(
            status=TaskRun.Status.FAILED, active_scope_key=None, progress=100,
            completed_targets=1, failed_targets=1, finished_at=timezone.now(),
        )

        response = self.client.get(reverse('task_list'), {'filter_status': 'success'})

        self.assertEqual(response.context['task_metrics'], {
            'total': 1, 'queued': 0, 'running': 0, 'success': 1,
            'attention': 0, 'cancelled': 0,
        })

    def test_manual_stop_requires_login_and_cancels_the_task(self):
        operator = get_user_model().objects.create_user('operator', password='secret', is_staff=True)
        task = enqueue_task(self.server_profile, [self.linux.pk], TaskRun.Source.MANUAL,
                            overrides={'requested_by': operator})
        stop_url = reverse('task_cancel', args=[task.pk])

        self.client.logout()
        anonymous = self.client.post(stop_url)
        task.refresh_from_db()
        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(task.status, TaskRun.Status.QUEUED)

        other = get_user_model().objects.create_user('other-operator', password='secret', is_staff=True)
        self.client.force_login(other)
        self.assertEqual(self.client.get(stop_url).status_code, 405)
        self.assertEqual(self.client.post(stop_url).status_code, 403)
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.QUEUED)

        self.client.force_login(operator)
        response = self.client.post(stop_url)

        self.assertRedirects(response, reverse('task_detail', args=[task.pk]))
        task.refresh_from_db()
        self.assertEqual(task.status, TaskRun.Status.CANCELLED)
