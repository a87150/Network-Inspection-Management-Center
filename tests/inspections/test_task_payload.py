"""任务详情 payload 的分支：目标表、域控同步、告警处理与人工介入提示。

`inspections/task_payload.py` 原来只被 task_detail 视图间接跑到：这些分支
（域控同步消息、告警处理待重试、不适用目标、人工介入）改坏时，页面只是少一行字，
没有断言会红。
"""
from types import SimpleNamespace
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from inspections.task_payload import (
    _cell_text, _filter_controls, _page_links, _result_export_href, _sort_columns,
    _target_row, task_detail_payload,
)
from net.models import TaskRun, TaskTargetRun


class Field:
    def __init__(self, key, label, *, kind='text', filterable=True, default_filter=True,
                 choices=(), sortable=True, default_visible=True):
        self.key = key
        self.label = label
        self.kind = kind
        self.filterable = filterable
        self.default_filter = default_filter
        self.choices = choices
        self.sortable = sortable
        self.default_visible = default_visible


def definition(*fields):
    return SimpleNamespace(fields=list(fields))


class PageLinkTests(SimpleTestCase):
    def test_no_paginator_and_a_single_page_render_nothing(self):
        request = RequestFactory().get('/tasks/1/')
        self.assertIsNone(_page_links(None, request))
        self.assertIsNone(_page_links(Paginator(range(5), 20).get_page(1), request))

    def test_middle_page_carries_prev_next_and_page_template(self):
        request = RequestFactory().get('/tasks/1/', {'page': '2', 'sort': 'target_id'})
        links = _page_links(Paginator(range(45), 20).get_page(2), request)
        self.assertEqual(links['page'], 2)
        self.assertEqual(links['pages'], 3)
        self.assertEqual(links['label'], '2 / 3')
        self.assertIn('page=1', links['prev_url'])
        self.assertIn('page=3', links['next_url'])
        self.assertTrue(links['page_url'].startswith('/tasks/1/?sort=target_id&page='))

    def test_alternate_key_is_used_for_nested_pagination(self):
        request = RequestFactory().get('/tasks/1/', {'execution_page': '1'})
        links = _page_links(Paginator(range(45), 20).get_page(1), request, key='execution_page')
        self.assertIn('execution_page=2', links['next_url'])


class ExportHrefTests(SimpleTestCase):
    def test_missing_path_disables_the_export_link(self):
        self.assertEqual(_result_export_href(RequestFactory().get('/'), {}), '')

    def test_current_filters_are_carried_to_the_export(self):
        context = {'table_export_path': '/export/', 'pagination_query': 'sort=target_id'}
        self.assertEqual(
            _result_export_href(RequestFactory().get('/'), context), '/export/?sort=target_id',
        )
        self.assertEqual(
            _result_export_href(RequestFactory().get('/'), {'table_export_path': '/export/'}),
            '/export/',
        )


class FilterControlTests(SimpleTestCase):
    def test_choices_are_normalised_for_the_widget(self):
        request = RequestFactory().get('/', {'filter_status': 'failed'})
        controls = _filter_controls(definition(
            Field('status', '状态', kind='select', choices=(('', '全部'), ('failed', '失败'))),
            Field('note', '说明', filterable=False),
            Field('other', '其他', default_filter=False),
        ), request)
        self.assertEqual(len(controls), 1)
        self.assertEqual(controls[0]['key'], 'status')
        self.assertEqual(controls[0]['value'], 'failed')
        self.assertEqual(controls[0]['options'], [
            {'value': '', 'label': '全部'}, {'value': 'failed', 'label': '失败'},
        ])

    def test_string_choices_stay_plain(self):
        controls = _filter_controls(definition(Field('status', '状态', choices=('a',))),
                                    RequestFactory().get('/'))
        self.assertEqual(controls[0]['options'], ['a'])


class SortColumnTests(SimpleTestCase):
    def test_clicking_the_current_sort_flips_the_direction_and_drops_the_page(self):
        request = RequestFactory().get('/', {'sort': 'target_id', 'order': 'desc', 'page': '3'})
        columns = _sort_columns(definition(Field('target_id', '目标')), 
                                {'sort': 'target_id', 'order': 'desc'}, request)
        self.assertEqual(columns[0]['aria_sort'], 'descending')
        self.assertIn('order=asc', columns[0]['sort_url'])
        self.assertNotIn('page=', columns[0]['sort_url'])

    def test_unsorted_columns_get_neither_state_nor_link(self):
        columns = _sort_columns(definition(Field('note', '说明', sortable=False)),
                                {}, RequestFactory().get('/'))
        self.assertEqual(columns, [{'label': '说明'}])


class CellTextTests(SimpleTestCase):
    def test_empty_values_render_a_dash(self):
        self.assertEqual(_cell_text(None), '—')
        self.assertEqual(_cell_text('   '), '—')
        self.assertEqual(_cell_text(' 主机 '), '主机')


class TargetRowTests(TestCase):
    def setUp(self):
        self.task = TaskRun.objects.create(task_type='access_sync', source='manual', total_targets=1)
        self.target = TaskTargetRun.objects.create(
            task=self.task, target_type='access_source', target_id='门禁平台', status='queued',
        )

    def row(self, task=None, domain_operation=None, **attributes):
        # 同一个 target 实例跨断言复用：先清掉上一轮设置的展示字段。
        self.target.alert_processing_error = ''
        self.target.alert_processed_at = None
        self.target.alert_attempted_at = None
        self.target.people_sync_counts = None
        for key, value in attributes.items():
            setattr(self.target, key, value)
        return _target_row(self.target, task or self.task, domain_operation)

    def test_queued_target_shows_placeholders(self):
        row = self.row()
        self.assertEqual(row[0], '门禁平台来源')
        self.assertEqual(row[1], '门禁平台')
        self.assertEqual(row[3], '-')
        self.assertEqual(row[4], {'text': '等待执行或生成结果'})
        self.assertEqual(row[5]['badge']['label'], '等待处理')
        self.assertEqual(row[6], '—')

    def test_alert_retry_error_and_success_are_distinguishable(self):
        failed = self.row(alert_processing_error='渠道超时')
        self.assertEqual(failed[5]['text'], '渠道超时')
        self.assertIn('重试', failed[5]['badge']['label'])
        done = self.row(alert_processed_at=timezone.now())
        self.assertEqual(done[5]['badge']['label'], '告警已处理')

    def test_result_link_and_people_counts_are_mutually_exclusive(self):
        self.assertEqual(self.row(result_url='/records/1/')[6], {'url': '/records/1/', 'label': '查看结果'})
        counts = self.row(people_sync_counts={
            'created': 1, 'updated': 2, 'unchanged': 3, 'deactivated': 4, 'skipped': 5,
        })
        self.assertIn('新增 1', counts[6]['text'])
        self.assertIn('跳过 5', counts[6]['text'])

    def test_domain_sync_targets_do_not_participate_in_alerts(self):
        domain_task = TaskRun.objects.create(task_type='domain_sync', source='scheduled', total_targets=1)
        target = TaskTargetRun.objects.create(
            task=domain_task, target_type='domain_config', target_id='1', status='success',
        )
        row = _target_row(target, domain_task, None)
        self.assertEqual(row[5], {'text': '不参与设备告警'})

    def test_domain_operation_targets_show_the_directory_name(self):
        target = TaskTargetRun.objects.create(
            task=self.task, target_type='access_source', target_id='门禁平台-2', status='queued',
        )
        target.domain_name = '张三'
        target.domain_dn = 'CN=张三,DC=example,DC=test'
        row = _target_row(target, self.task, domain_operation=SimpleNamespace())
        self.assertEqual(row[1], {'text': '张三', 'note': 'CN=张三,DC=example,DC=test'})


class TaskDetailPayloadTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(
            'payload-admin', is_staff=True, is_superuser=True,
        )
        self.request = RequestFactory().get('/tasks/', {'sort': 'target_id', 'order': 'asc'})
        self.request.user = self.admin
        self.task = TaskRun.objects.create(task_type='access_sync', source='manual', total_targets=1)
        self.target = TaskTargetRun.objects.create(
            task=self.task, target_type='access_source', target_id='门禁平台', status='queued',
        )
        self.paginator = Paginator(self.task.target_runs.all(), 20)

    def payload(self, **overrides):
        arguments = dict(
            task=self.task, request=self.request, page_obj=self.paginator.get_page(1),
            table_definition=definition(Field('target_id', '目标')),
            table_state={'sort': 'target_id', 'order': 'asc'},
            target_page_obj=self.paginator.get_page(1),
            domain_operation=None, domain_retry_available=False,
            domain_retry_requires_password=False, domain_manual_intervention=False,
            can_administer=True, result_context=None, csrf='token',
        )
        arguments.update(overrides)
        if arguments.get('domain_operation') is not None:
            # 真实视图在调用前把目录名称/ DN 挂到目标上（inspections/tasks.py）。
            for target in arguments['target_page_obj']:
                target.domain_name = '张三'
                target.domain_dn = 'CN=张三,DC=example,DC=test'
        return task_detail_payload(**arguments)

    def headings(self, payload):
        return [section['heading'] for section in payload['sections']]

    def test_target_list_is_rendered_when_no_result_table_is_ready(self):
        payload = self.payload()
        self.assertEqual(payload['title'], '任务详情')
        self.assertIn('执行进度', self.headings(payload))
        self.assertIn('目标执行详情', self.headings(payload))
        self.assertEqual(payload['csrf'], 'token')
        target_section = payload['sections'][-1]
        self.assertEqual(target_section['workspace'], 'task-targets')
        self.assertEqual(len(target_section['rows']), 1)

    def test_an_active_task_offers_the_cancel_action(self):
        action = self.payload()['actions'][0]
        self.assertEqual(action['label'], '结束任务')
        self.assertEqual(action['url'], reverse('task_cancel', args=[self.task.pk]))
        self.assertIn('尚未开始的目标', action['confirm'])

    def test_a_reader_gets_no_cancel_action(self):
        reader = get_user_model().objects.create_user('payload-reader')
        self.request.user = reader
        self.assertEqual(self.payload(can_administer=False)['actions'], [])

    def test_error_summary_and_inapplicable_targets_become_alerts(self):
        # parameters_snapshot 入队后不可改，只能在创建时给。
        task = TaskRun.objects.create(
            task_type='access_sync', source='manual', total_targets=1,
            error_summary='两台设备连不上',
            parameters_snapshot={'inapplicable_target_ids': ['a', 'b']},
            target_scope_snapshot={'targets': [{'target_id': '门禁平台-2'}]},
        )
        TaskTargetRun.objects.create(
            task=task, target_type='access_source', target_id='门禁平台-2', status='queued',
        )
        pager = Paginator(task.target_runs.all(), 20)
        texts = [section['text'] for section in self.payload(
            task=task, page_obj=pager.get_page(1), target_page_obj=pager.get_page(1),
        )['sections'] if section['kind'] == 'alert']
        self.assertEqual(texts[0], '两台设备连不上')
        self.assertIn('2 台设备不适用', texts[1])

    def test_domain_sync_messages_are_listed(self):
        domain_task = TaskRun.objects.create(task_type='domain_sync', source='scheduled', total_targets=1)
        TaskTargetRun.objects.create(
            task=domain_task, target_type='domain_config', target_id='1', status='success',
            result_snapshot={'message': '同步 3 个账户'},
        )
        pager = Paginator(domain_task.target_runs.all(), 20)
        payload = self.payload(task=domain_task, page_obj=pager.get_page(1), target_page_obj=pager.get_page(1))
        sync_section = next(section for section in payload['sections']
                            if section['heading'] == '域控同步结果')
        self.assertEqual(sync_section['items'], [{'label': '同步 3 个账户', 'detail': ''}])

    def test_domain_operation_offers_retry_to_admins_and_warns_on_manual_intervention(self):
        operation = SimpleNamespace(
            pk=uuid4(), target_count=2, parameter_summary={'部门': '运维'},
            action='create_user',
            get_action_display=lambda: '新建用户',
            get_object_type_display=lambda: '域账户',
        )
        payload = self.payload(
            domain_operation=operation, domain_retry_available=True,
            domain_retry_requires_password=True, domain_manual_intervention=True,
        )
        section = next(item for item in payload['sections']
                       if item['heading'].startswith('域控操作'))
        self.assertEqual(section['kind'], 'form')
        self.assertEqual(section['inputs'][0]['name'], 'password')
        self.assertEqual(section['note'], '参数已脱敏')
        warning = [item for item in payload['sections'] if item['kind'] == 'alert']
        self.assertIn('人工检查目录对象', warning[0]['text'])

    def test_domain_operation_without_retry_is_read_only(self):
        operation = SimpleNamespace(
            pk=uuid4(), target_count=2, parameter_summary={}, action='create_user',
            get_action_display=lambda: '新建用户',
            get_object_type_display=lambda: '域账户',
        )
        payload = self.payload(domain_operation=operation, can_administer=False)
        section = next(item for item in payload['sections']
                       if item['heading'].startswith('域控操作'))
        self.assertEqual(section['kind'], 'fields')
