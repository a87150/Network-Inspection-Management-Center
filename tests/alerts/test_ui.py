"""Phase 3 Task 4 alert UI contracts.

Each test names the user-visible regression it prevents.  Transport is left
real for disabled channels so the view cannot accidentally initiate a request.
"""

from unittest.mock import patch
import csv
from pathlib import Path
import json
import re

from tests import response_body
from tests.payloads import unhashed, payload_text
from urllib.parse import parse_qs, urlsplit

from django.test import Client, TestCase
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from io import StringIO
from django.urls import reverse
from django.utils import timezone

def alert_bootstrap(response):
    """The list rows are hydrated as JSON now; assertions read the payload."""
    html = response.content.decode()
    match = re.search(r'id="alert-bootstrap"[^>]*>(.*?)</script>', html, re.S)
    return json.loads(match.group(1)) if match else {"rows": []}


from net.models import (
    AlertChannel,
    AlertDelivery,
    AlertEvent,
    AlertNotificationTemplate,
    AlertPolicy,
    AlertPolicyRoute,
    InspectionProfile,
    Server,
    TaskRun,
)
from net.alerts.routing import snapshot_routing
from net.inspections.queue import enqueue_task


class AlertUiTests(TestCase):
    def setUp(self):
        from tests.auth import login_admin
        self.admin = login_admin(self.client)
        self.profile = InspectionProfile.objects.create(
            name='UI server profile',
            device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['cpu'],
            created_by=self.admin,
        )
        self.server = Server.objects.create(name='UI-ALERT-SRV', ip='192.0.2.251')
        self.primary = AlertChannel.objects.create(
            name='primary disabled channel',
            channel_type=AlertChannel.ChannelType.FEISHU,
            is_enabled=False,
            settings={'webhook_url': 'https://open.feishu.test/hook/private-token'},
        )
        self.secondary = AlertChannel.objects.create(
            name='secondary email channel',
            channel_type=AlertChannel.ChannelType.EMAIL,
            is_enabled=False,
            settings={
                'smtp_host': 'smtp.example.test', 'smtp_port': 25,
                'use_tls': False, 'use_ssl': False,
                'from_email': 'ops@example.test', 'recipients': ['ops@example.test'],
                'password': 'mail-password-value',
            },
        )
        self.default_policy = AlertPolicy.objects.create(
            name='default UI policy', is_default=True,
            mode=AlertPolicy.Mode.OVERRIDE,
        )
        self.default_policy.channels.add(self.primary, self.secondary)

    def test_unsaved_project_policy_displays_default_source_and_channels(self):
        # 项目策略的入口已经并进巡检配置弹窗，资产页不再有告警配置按钮；
        # 告警页这里只剩默认策略，所以不再断言「继承来源」那一块。
        response = self.client.get(reverse('alert_list'))
        self.assertEqual(response.context['alert_default_source_name'], self.default_policy.name)
        self.assertContains(response, 'id="alertPolicyModal"')
        self.assertEqual({c.pk for c in response.context['alert_inherited_channels']},
                         {self.primary.pk, self.secondary.pk})

    def target(self):
        task = enqueue_task(self.profile, [self.server.pk], TaskRun.Source.MANUAL)
        target = task.target_runs.get()
        now = timezone.now()
        TaskRun.objects.filter(pk=task.pk).update(
            status=TaskRun.Status.SUCCESS, active_scope_key=None,
            progress=100, completed_targets=1, successful_targets=1,
            finished_at=now,
        )
        target.__class__.objects.filter(pk=target.pk).update(
            status=TaskRun.Status.SUCCESS, started_at=now, finished_at=now,
        )
        target.refresh_from_db()
        return target

    def event(self, *, state='abnormal'):
        from net.alerts.service import process_target_findings

        target = self.target()
        event = process_target_findings(target, [{
            'key': f'ui.{target.pk}', 'severity': 'critical',
            'title': 'UI alert finding', 'detail': 'test-only detail',
            'state': state,
        }])[0]
        return event

    def login_superuser(self):
        """策略删除只给超管，涉及删除的用例要用超管身份。"""
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser(
            'ui-superuser', 'su@example.test', 'x')
        self.client.force_login(user)
        return user

    def test_the_strategy_library_lists_policies_with_edit_and_delete(self):
        """策略库要能在告警页直接看到每条策略，并带编辑/删除入口。"""
        self.login_superuser()
        policy = AlertPolicy.objects.create(name='飞书告警策略')
        policy.channels.add(self.primary)
        AlertPolicyRoute.objects.create(
            policy=policy, channel=self.primary, trigger='summary',
            template=AlertNotificationTemplate.objects.get(
                trigger='summary', is_default=True))

        response = self.client.get(reverse('alert_list'))

        self.assertContains(response, '告警策略')
        self.assertContains(response, '新建策略')
        self.assertContains(response, '飞书告警策略')
        self.assertContains(response, '?alert_policy=%s' % policy.pk, html=False)
        self.assertContains(response, reverse('alert_policy_delete'), html=False)

    def test_deleting_a_strategy_from_the_library_removes_it(self):
        self.login_superuser()
        policy = AlertPolicy.objects.create(name='要删掉的策略')

        response = self.client.post(
            reverse('alert_policy_delete'), {'policy_id': str(policy.pk)}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(AlertPolicy.objects.filter(pk=policy.pk).exists())
        self.assertContains(response, '已删除策略')

    def test_alert_configuration_exposes_multichannel_default_and_safe_secret_forms(self):
        """Rendering stored credentials would expose write-only channel secrets."""
        response = self.client.get(reverse('alert_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '告警配置')
        self.assertIn('app/js/inspections/task_ui.js', unhashed(response.content.decode(response.charset)))
        self.assertContains(response, 'primary disabled channel')
        # 默认策略是「全局通用模板」：它自己不绑渠道，只给两套可继承的模板。
        self.assertContains(response, 'name="default_summary_template"')
        self.assertContains(response, 'name="default_device_template"')
        self.assertContains(response, 'name="default_device_min_severity"')
        content = response.content.decode()
        self.assertNotIn('private-token', content)
        self.assertNotIn('mail-password-value', content)

    def test_project_policy_selection_drives_routing_and_back_to_default(self):
        """配置里选了哪条策略，路由快照就必须用哪条；清空则回到默认策略。"""
        # 项目策略只能从巡检配置弹窗进（资产页的告警配置按钮已删），
        # 这里直接验选择语义，不再依赖页面上有没有那个弹窗。
        page = self.client.get(reverse('record_list', args=['servers']))
        self.assertContains(page, '巡检配置')
        self.assertNotContains(page, '告警配置')

        self.primary.is_enabled = True
        self.primary.save(update_fields=['is_enabled'])
        policy = AlertPolicy.objects.create(
            name='巡检专用策略', is_default=False, mode=AlertPolicy.Mode.OVERRIDE)
        policy.channels.add(self.primary)

        saved = self.client.post(reverse('inspection_profile_configure'), {
            'profile_id': str(self.profile.pk), 'name': self.profile.name,
            'device_type': InspectionProfile.DeviceType.SERVER,
            'selected_items': ['cpu'], 'timeout_seconds': '60',
            'concurrent_workers': '2', 'target_rule_mode': 'all',
            'alert_policy': str(policy.pk),
            'next': reverse('asset_list', args=['servers']),
        })
        self.assertEqual(saved.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.alert_policy_id, policy.pk)
        routing = snapshot_routing(self.profile)
        self.assertEqual(routing['mode'], AlertPolicy.Mode.OVERRIDE)
        self.assertEqual(routing['policy_id'], str(policy.pk))
        self.assertEqual(routing['effective_policy_id'], str(policy.pk))
        self.assertEqual(routing['channel_ids'], [str(self.primary.pk)])

        cleared = self.client.post(reverse('inspection_profile_configure'), {
            'profile_id': str(self.profile.pk), 'name': self.profile.name,
            'device_type': InspectionProfile.DeviceType.SERVER,
            'selected_items': ['cpu'], 'timeout_seconds': '60',
            'concurrent_workers': '2', 'target_rule_mode': 'all',
            'alert_policy': '',
            'next': reverse('asset_list', args=['servers']),
        })
        self.assertEqual(cleared.status_code, 302)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.alert_policy_id)
        routing = snapshot_routing(self.profile)
        self.assertEqual(routing['mode'], 'inherit')
        self.assertIsNone(routing['policy_id'])
        self.assertEqual(routing['effective_policy_id'], str(self.default_policy.pk))
        self.assertEqual(
            set(self.default_policy.channels.values_list('pk', flat=True)),
            {self.primary.pk, self.secondary.pk},
        )

    def test_test_send_requires_csrf_uses_saved_channel_and_audits_disabled_result(self):
        """Accepting endpoint fields here would let the browser supply a secret-bearing target."""
        csrf_client = Client(enforce_csrf_checks=True)
        from tests.auth import login_admin
        login_admin(csrf_client)
        config = csrf_client.get(reverse('alert_list'))
        token = config.cookies['csrftoken'].value

        forbidden = csrf_client.post(reverse('alert_test_send'), {
            'channel_id': str(self.primary.pk),
            'webhook_url': 'https://attacker.invalid/secret',
        })
        self.assertEqual(forbidden.status_code, 403)

        with patch('net.alerts.feishu.requests.post') as outbound:
            response = csrf_client.post(
                reverse('alert_test_send'),
                {'channel_id': str(self.primary.pk), 'webhook_url': 'https://attacker.invalid/secret'},
                HTTP_X_CSRFTOKEN=token,
            )
        self.assertEqual(response.status_code, 302)
        outbound.assert_not_called()
        audit = self.primary.test_send_audits.get()
        self.assertEqual(audit.status, 'failed')
        self.assertIn('已停用', audit.response_summary)
        self.assertNotIn('attacker.invalid', audit.response_summary)

    def test_invalid_channel_save_reopens_create_and_edit_without_retaining_secrets(self):
        """A failed save must retain safe fields and reopen the correct channel editor."""
        for data, channel_type, channel_id in [
            ({'channel_type': 'dingtalk', 'name': 'New disabled robot',
              'webhook_url': 'http://invalid.test/submitted-token', 'secret': 'submitted-signature'},
             'dingtalk', ''),
            ({'channel_id': str(self.secondary.pk), 'channel_type': 'feishu',
              'name': 'Edited email', 'smtp_host': 'smtp.example.test', 'smtp_port': '70000',
              'from_email': 'ops@example.test', 'recipients': 'ops@example.test',
              'password': 'submitted-password'}, 'email', str(self.secondary.pk)),
        ]:
            with self.subTest(channel_type=channel_type):
                response = self.client.post(reverse('alert_channel_save'), {
                    **data, 'next': '/alerts/?password=next-secret',
                })
                query = parse_qs(urlsplit(response.url).query)
                self.assertEqual(query.get('alert_modal'), ['channel'])
                self.assertEqual(query.get('alert_channel_type'), [channel_type])
                self.assertEqual(query.get('alert_channel_id', ['']), [channel_id])
                session_text = str(dict(self.client.session))
                reopened = self.client.get(response.url)
                self.assertTrue(reopened.context['alert_channel_modal_auto_open'])
                self.assertEqual(reopened.context['alert_channel_form']['name'].value(), data['name'])
                self.assertContains(reopened, '渠道未保存')
                self.assertTrue(reopened.context['alert_channel_errors'])
                for secret in ('submitted-token', 'submitted-signature', 'submitted-password',
                               'private-token', 'mail-password-value', 'next-secret'):
                    self.assertNotIn(secret, response.url + session_text + reopened.content.decode())
                self.assertNotIn('alert_form_failure', self.client.session)
        self.secondary.refresh_from_db()
        self.assertEqual(self.secondary.name, 'secondary email channel')
        self.assertEqual(AlertChannel.objects.count(), 2)

    def test_invalid_policy_save_reopens_editor_with_safe_selection_and_errors(self):
        """A failed save must reopen the policy editor with safe state and no secrets."""
        cases = [
            ({'name': 'x' * 256, 'channels': [str(self.primary.pk)]},
             '/alerts/', 'default', {self.primary.pk}),
            ({'name': '', 'channels': [str(self.primary.pk)]},
             reverse('asset_list', args=['servers']), 'inspection', {self.primary.pk}),
            ({'name': '新策略', 'channels': ['invalid-secret-id']},
             'https://attacker.invalid/', 'default', set()),
        ]
        for data, next_url, expected_scope, expected_channels in cases:
            with self.subTest(name=data['name'][:8], next_url=next_url):
                response = self.client.post(reverse('alert_policy_save'), {
                    **data, 'next': next_url, 'password': 'discard-policy-password',
                })
                self.assertEqual(response.status_code, 302)
                self.assertEqual(urlsplit(response.url).netloc, '')
                query = parse_qs(urlsplit(response.url).query)
                self.assertEqual(query.get('alert_modal'), ['policy'])
                session_text = str(dict(self.client.session))
                reopened = self.client.get(response.url)
                self.assertEqual(reopened.status_code, 200)
                self.assertTrue(reopened.context['alert_policy_modal_auto_open'])
                self.assertEqual(reopened.context['alert_policy_scope'], expected_scope)
                self.assertEqual(reopened.context['alert_policy_channel_ids'],
                                 expected_channels)
                self.assertTrue(reopened.context['alert_policy_errors'])
                self.assertContains(reopened, '告警策略未保存')
                for secret in ('discard-policy-password', 'invalid-secret-id'):
                    self.assertNotIn(secret, response.url + session_text + reopened.content.decode())
        self.assertEqual(AlertPolicy.objects.count(), 1)
        self.default_policy.refresh_from_db()
        self.assertEqual(self.default_policy.name, 'default UI policy')

    def test_invalid_save_return_path_must_have_the_requested_modal(self):
        """A same-host URL without that editor must fall back to the alert page."""
        for path in ('/assets/people/', '/assets/servers/', '/records/unknown/'):
            with self.subTest(path=path):
                response = self.client.post(reverse('alert_channel_save'), {
                    'channel_type': 'feishu', 'name': 'Invalid new channel', 'next': path,
                })
                self.assertEqual(urlsplit(response.url).path, '/alerts/')
                reopened = self.client.get(response.url)
                self.assertTrue(reopened.context['alert_channel_modal_auto_open'])

    def test_alert_list_detail_and_filtered_export_show_one_event_with_delivery_outcome(self):
        """Joining delivery rows without distinct events would duplicate alert records."""
        tertiary = AlertChannel.objects.create(
            name='tertiary dingtalk channel',
            channel_type=AlertChannel.ChannelType.DINGTALK,
            is_enabled=False,
            settings={},
        )
        AlertChannel.objects.filter(pk__in=[self.primary.pk, self.secondary.pk]).update(
            is_enabled=True,
        )
        event = self.event()
        now = timezone.now()
        from net.alerts.service import process_persisted_target
        from net.alerts.task_summaries import process_task_summary
        process_persisted_target(event.target_run)
        event = process_task_summary(event.task)
        AlertDelivery.objects.filter(event=event, channel=self.primary).update(
            status=AlertDelivery.Status.SENT, delivered_at=now,
        )
        AlertDelivery.objects.filter(event=event, channel=self.secondary).update(
            status=AlertDelivery.Status.FAILED,
        )
        AlertDelivery.objects.create(
            event=event,
            channel=tertiary,
            status=AlertDelivery.Status.SENT,
            delivered_at=now,
        )
        AlertEvent.objects.filter(pk=event.pk).update(status=AlertEvent.Status.PARTIAL)

        listing = self.client.get(reverse('alert_list'), {
            'filter_event_type': AlertEvent.EventType.SUMMARY,
            'filter_delivery_outcome': 'sent',
        })
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, '任务总结')
        self.assertEqual(list(listing.context['page_obj'].object_list), [event])
        self.assertContains(listing, '导出筛选结果')
        labels = [item['label'] for item in alert_bootstrap(listing)['rows'][0]['deliveries']]
        self.assertIn('primary disabled channel、tertiary dingtalk channel：发送成功', labels)
        self.assertIn('secondary email channel：发送失败', labels)
        self.assertNotContains(listing, '查看送达结果')

        detail = self.client.get(reverse('alert_detail', args=[event.pk]))
        self.assertEqual(detail.status_code, 200)
        body = payload_text(detail, 'detail-bootstrap')
        self.assertIn('primary disabled channel', body)
        self.assertIn('secondary email channel', body)
        self.assertIn('任务详情', body)
        self.assertNotIn('目标执行详情', body)
        self.assertNotIn('private-token', body)
        self.assertNotIn('mail-password-value', body)

        exported = self.client.get(reverse('table_export', args=['alert_events']), {
            'filter_event_type': AlertEvent.EventType.SUMMARY,
            'filter_delivery_outcome': 'sent',
        })
        self.assertEqual(exported.status_code, 200)
        self.assertIn('任务总结', response_body(exported).decode('utf-8-sig'))

    def test_delivery_outcome_filter_deduplicates_by_primary_key(self):
        """related 筛选按主键子查询去重，不再对含 JSON 列的整行 DISTINCT。"""
        event = self.event()
        for channel in (self.primary, self.secondary):
            AlertDelivery.objects.create(
                event=event, channel=channel,
                status=AlertDelivery.Status.SENT, delivered_at=timezone.now(),
            )

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('alert_list'), {
                'filter_delivery_outcome': 'sent',
            })

        self.assertEqual(list(response.context['page_obj'].object_list), [event])
        delivery_sql = [
            query['sql'] for query in queries
            if 'net_alertdelivery' in query['sql'].lower()
        ]
        self.assertTrue(delivery_sql, '筛选没有落到 deliveries 关联上')
        self.assertFalse([sql for sql in delivery_sql if 'DISTINCT' in sql.upper()])

    def test_alert_statistics_follow_the_current_filtered_result_set(self):
        partial = self.event()
        AlertEvent.objects.filter(pk=partial.pk).update(status=AlertEvent.Status.PARTIAL)
        delivered = self.event()
        AlertEvent.objects.filter(pk=delivered.pk).update(status=AlertEvent.Status.DELIVERED)

        response = self.client.get(reverse('alert_list'), {'filter_status': 'partial'})

        self.assertEqual(response.context['alert_metrics'], {
            'total': 1, 'pending': 0, 'delivered': 0,
            'partial': 1, 'failed': 0, 'recorded': 0,
        })
        # 统计已并进顶部大方块，不再单独一排小卡。
        self.assertContains(response, '告警记录')
        self.assertContains(response, '待发送')
        self.assertContains(response, '部分送达')
        self.assertNotContains(response, 'page-metric-grid')

    def test_delivery_filter_and_csv_use_channel_rows_independent_of_event_status(self):
        """Aggregate status or a non-distinct delivery join must not change event membership."""
        events = []
        for outcome in ('sent', 'failed', 'retry'):
            event = self.event()
            # All aggregates are identical; each event has two matching deliveries.
            AlertEvent.objects.filter(pk=event.pk).update(status=AlertEvent.Status.PENDING)
            for channel in (self.primary, self.secondary):
                AlertDelivery.objects.create(
                    event=event, channel=channel, status=outcome,
                    delivered_at=timezone.now() if outcome == 'sent' else None,
                    next_attempt_at=timezone.now() if outcome == 'retry' else None,
                )
            events.append(event)
        for outcome, event, label in zip(('sent', 'failed', 'retry'), events,
                                         ('发送成功', '发送失败', '等待重试'), strict=False):
            with self.subTest(outcome=outcome):
                params = {'filter_delivery_outcome': outcome, 'page_size': 20}
                response = self.client.get(reverse('alert_list'), params)
                self.assertEqual(list(response.context['page_obj'].object_list), [event])
                labels = [
                    item['label'] for item in alert_bootstrap(response)['rows'][0]['deliveries']
                ]
                self.assertIn(
                    f'primary disabled channel、secondary email channel：{label}', labels,
                )
                exported = self.client.get(reverse('table_export', args=['alert_events']), params)
                rows = list(csv.reader(StringIO(response_body(exported).decode('utf-8-sig'))))
                self.assertEqual(len(rows), 2)
                outcomes = rows[1][rows[0].index('渠道结果')]
                self.assertIn(f'primary disabled channel: {label}', outcomes)
                self.assertIn(f'secondary email channel: {label}', outcomes)

    def test_task_detail_exposes_pre_event_alert_processing_error_without_fake_event(self):
        """Hiding retryable processing diagnostics would make a failed alert pass invisible."""
        target = self.target()
        target.__class__.objects.filter(pk=target.pk).update(
            alert_processing_error='ValueError: alert processor test failure',
            alert_attempted_at=timezone.now(),
            alert_processed_at=None,
        )

        response = self.client.get(reverse('task_detail', args=[target.task_id]))
        self.assertEqual(response.status_code, 200)
        body = payload_text(response, 'detail-bootstrap')
        self.assertIn('告警处理待重试', body)
        self.assertIn('alert processor test failure', body)
        self.assertEqual(target.alert_events.count(), 0)

    @patch('net.alerts.feishu.requests.post')
    def test_demo_seed_creates_repeatable_disabled_alert_history_without_outbound_calls(self, outbound):
        """Demo setup must never turn saved webhook examples into live transport attempts."""
        call_command('seed_demo_data', reset=True, stdout=StringIO())
        first = list(AlertEvent.objects.order_by('pk').values_list('id', 'event_type', 'status'))
        channels = AlertChannel.objects.filter(name__startswith='演示告警渠道')

        self.assertEqual(channels.count(), 3)
        self.assertFalse(channels.filter(is_enabled=True).exists())
        self.assertTrue(AlertPolicy.objects.filter(is_default=True).exists())
        self.assertTrue(
            InspectionProfile.objects.filter(
                name='演示告警巡检配置', alert_policy__isnull=False).exists())
        self.assertEqual({event_type for _, event_type, _ in first}, {'abnormal', 'recovery'})
        self.assertTrue(AlertDelivery.objects.filter(status=AlertDelivery.Status.SENT).exists())
        self.assertTrue(AlertDelivery.objects.filter(status=AlertDelivery.Status.FAILED).exists())
        outbound.assert_not_called()

        call_command('seed_demo_data', reset=True, stdout=StringIO())
        self.assertEqual(
            list(AlertEvent.objects.order_by('pk').values_list('id', 'event_type', 'status')),
            first,
        )


class AlertDetailNavigationTests(TestCase):
    """告警详情是独立页，不是弹窗：三个导航入口必须真的在 actions 里。

    detail_payload 默认按弹窗规则过滤掉 kind='link'，而告警详情用 link_action
    组了「返回告警记录 / 任务详情 / 目标执行详情」。以前那条测试断言的是正文
    散文里出现了「任务详情」，命中的是任务摘要文字，按钮其实一个都没渲染。
    """

    def setUp(self):
        from tests.auth import login_admin
        login_admin(self.client)

    def test_alert_detail_payload_opts_into_navigation_links(self):
        """告警详情是独立页，必须显式要求保留 link，否则三个导航入口全没。

        这一层用静态契约验：payload 本体要真实 TaskRun/profile 才能构造，
        而这条 bug 的位置就在「调用方有没有传开关」这一行上。
        """
        source = Path('alerts/payloads.py').read_text(encoding='utf-8')
        self.assertIn('allow_links=True', source,
                      'alert_detail_payload 要传 allow_links=True，否则导航按钮被过滤掉')

    def test_modal_payloads_still_drop_links(self):
        """弹窗里照样不放跳转按钮：这条开关不能把它放宽。"""
        from index.common.detail_payload import detail_payload, link_action

        payload = detail_payload(title='t', actions=[link_action('跳走', '/somewhere/')])
        self.assertEqual(payload['actions'], [])
        relaxed = detail_payload(title='t', actions=[link_action('跳走', '/somewhere/')],
                                 allow_links=True)
        self.assertEqual([item['label'] for item in relaxed['actions']], ['跳走'])
