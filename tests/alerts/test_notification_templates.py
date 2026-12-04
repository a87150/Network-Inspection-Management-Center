"""Offline contracts for summary rendering and the isolated settings dialog."""
from types import SimpleNamespace

from django.test import Client, SimpleTestCase, TestCase

from net.alerts.messages import build_alert_message


class FrozenSummaryTests(SimpleTestCase):
    def test_summary_uses_frozen_message_and_task_link_without_database(self):
        event = SimpleNamespace(event_type='summary', task_id='task-123', findings=[],
            profile_type='server', profile_id='1', target_type='', target_id='',
            occurred_at='2026-09-09', id='event-1', summary='', summary_data={
            'message_title': '固定标题', 'message_text': '固定正文',
            'details_url': '/tasks/task-123/',
        })
        message = build_alert_message(event)
        self.assertEqual(message.title, '固定标题')
        self.assertEqual(message.text, '固定正文')
        self.assertEqual(message.detail_url, '/tasks/task-123/')

    def test_missing_frozen_message_uses_defaults_without_database(self):
        event = SimpleNamespace(event_type='summary', task_id='task-123', findings=[],
            profile_type='server', profile_id='1', target_type='', target_id='',
            occurred_at='2026-09-09', id='event-1', summary='', summary_data={
                'task_name': '服务器巡检', 'total': 7, 'details_url': '/tasks/task-123/'})
        self.assertIn('服务器巡检', build_alert_message(event).title)


class RenderingTests(SimpleTestCase):
    def test_summary_detail_shows_frozen_text_without_target_link(self):
        from uuid import UUID
        from alerts.payloads import alert_detail_payload
        empty = SimpleNamespace(all=lambda: [])
        event = SimpleNamespace(event_type='summary', task_id=UUID(int=1), profile_type='server',
            get_event_type_display='任务总结', get_status_display='待发送', summary='',
            deliveries=SimpleNamespace(select_related=lambda *related: empty),
            summary_data={'message_title': '固定总结', 'message_text': '<script>unsafe</script>\n正常 7',
                          'total': 10, 'normal': 7, 'abnormal': 2})
        payload = alert_detail_payload(event)
        text = payload['sections'][1]['text']
        self.assertEqual(payload['title'], '固定总结')
        # 正文原样交给前端插值，转义由 Vue 的文本绑定负责，不再手工拼 HTML。
        self.assertEqual(text, '<script>unsafe</script>\n正常 7')
        self.assertNotIn('filter_target_id', str(payload))

    def test_custom_fields_and_empty_fields_use_selected_mode(self):
        from net.alerts.templates import render_task_summary
        data = {'task_name': '夜间巡检', 'total': 7, 'issues': ['磁盘满'],
                'details_url': '/tasks/123/'}
        result = render_task_summary(data, {'mode': 'detailed', 'title_template': '{task_name} {total}'})
        self.assertEqual(result['title'], '夜间巡检 7')
        self.assertIn('磁盘满', result['text'])
        self.assertIn('/tasks/123/', result['text'])
        self.assertNotIn('磁盘满', render_task_summary(data, {})['text'])

    def test_templates_reject_anything_except_simple_known_variables(self):
        from alerts.templates import AlertNotificationTemplateForm
        for value in ('{unknown}', '{task_name.__class__}', '{issues[0]}',
                      '{total:03}', '{total:}', '{total!r}', '{}', '{', '{{task_name}}'):
            with self.subTest(value=value):
                form = AlertNotificationTemplateForm({'title_template': value})
                self.assertFalse(form.is_valid())
                self.assertIn('title_template', form.errors)
        # 展示模式已经不是一个字段，换 trigger 的非法值验证同一层校验仍在。
        form = AlertNotificationTemplateForm({'trigger': 'invalid'})
        self.assertFalse(form.is_valid())
        self.assertIn('trigger', form.errors)

    def test_bounded_unicode_output_preserves_details_link_and_redacts_secrets(self):
        from net.alerts.templates import render_task_summary
        result = render_task_summary({'task_name': '长' * 5000,
            'issues': [{'title': '错误', 'detail': 'password=secret ' + '长' * 10000}] * 100,
            'details_url': '/tasks/123/'},
            {'mode': 'detailed', 'body_template': '{issues}' * 100})
        self.assertLessEqual(len(result['title']), 255)
        self.assertLessEqual(len(result['text'].encode('utf-8')), 12000)
        self.assertIn('/tasks/123/', result['text'])
        self.assertNotIn('password=secret', result['text'])

    def test_variable_values_are_not_evaluated_recursively(self):
        from net.alerts.templates import render_task_summary
        result = render_task_summary({'task_name': '{unknown}'}, {'title_template': '{task_name}'})
        self.assertEqual(result['title'], '{unknown}')

    def test_long_details_url_is_preserved(self):
        from net.alerts.templates import render_task_summary
        url = '/tasks/' + 'a' * 1800 + '/'
        result = render_task_summary({'details_url': url}, {})
        self.assertTrue(result['text'].endswith(url))

    def test_wire_json_also_bounded_for_unicode_and_control_characters(self):
        import json
        from net.alerts.templates import render_task_summary
        for value in ('😀' * 4000, '\x01' * 4000, '长' * 4000):
            result = render_task_summary({'details_url': '/tasks/123/'}, {'body_template': value})
            self.assertLess(len(json.dumps({'text': result['text']}).encode()), 18000)

    def test_multiline_examples_are_limited_to_five_items(self):
        from net.alerts.templates import render_task_summary
        result = render_task_summary({'issues': '\n'.join(f'issue-{i}' for i in range(10)),
                                     'details_url': '/tasks/123/'}, {'mode': 'detailed'})
        self.assertIn('issue-4', result['text'])
        self.assertNotIn('issue-5', result['text'])
        self.assertIn('任务详情', result['text'])


class TemplateSettingsTests(TestCase):
    def setUp(self):
        from tests.auth import login_admin
        self.admin = login_admin(self.client)
        self.url = '/alerts/template/'

    def test_get_and_default_render_do_not_create_singleton(self):
        from net.models import AlertNotificationTemplate
        from net.alerts.templates import render_task_summary
        response = self.client.get(self.url)
        # 预览按钮现在是表单提交（POST），弹窗内导航只剩切换模板这个下拉。
        self.assertContains(response, 'data-template-switch')
        self.assertContains(response, 'csrfmiddlewaretoken')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('巡检', render_task_summary({'task_name': '巡检'})['title'])
        # 迁移已经建了一行默认汇总模板；GET 不该再新增。
        self.assertEqual(AlertNotificationTemplate.objects.count(), 1)

    def test_preview_neither_saves_nor_sends_and_save_stays_in_modal(self):
        from unittest.mock import patch
        from net.models import AlertNotificationTemplate
        # POST 不带 template_id 现在是「新建」，会撞 name 唯一约束；这里要改现有那条。
        existing = AlertNotificationTemplate.objects.get(trigger='summary', is_default=True)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden')), \
                patch('smtplib.SMTP', side_effect=AssertionError('External SMTP forbidden')):
            response = self.client.post(self.url, {
                'template_id': str(existing.pk),
                'name': '默认任务汇总', 'trigger': 'summary',
                'mode': 'detailed', 'action': 'preview',
                'title_template': '预览 {task_name}'})
            self.assertContains(response, '预览 示例服务器巡检')
            self.assertEqual(AlertNotificationTemplate.objects.count(), 1)
            response = self.client.post(self.url, {
                'template_id': str(existing.pk),
                'name': '默认任务汇总', 'trigger': 'summary',
                'mode': 'compact', 'action': 'save',
                'title_template': '已保存 {task_name}'})
            self.assertContains(response, '已保存')
            self.assertContains(response, 'id="alertTemplateModal"')
            self.assertNotIn('Location', response)
        saved = AlertNotificationTemplate.objects.get(trigger='summary', is_default=True)
        self.assertEqual(saved.title_template, '已保存 {task_name}')
        self.assertEqual(saved.name, '默认任务汇总')

    def test_invalid_input_visible_without_write(self):
        from net.models import AlertNotificationTemplate
        # 展示模式已从表单移除，改成超长名称 / 非法变量 / 未知操作三种真实错误。
        for data in ({'name': '过' * 80},
                     {'name': 'x', 'body_template': '{not_allowed}'},
                     {'name': 'x', 'action': 'send'}):
            response = self.client.post(self.url, data)
            self.assertEqual(response.status_code, 400)
            self.assertContains(response, 'errorlist', status_code=400)
        self.assertEqual(AlertNotificationTemplate.objects.count(), 1)

    def test_permissions_methods_and_csrf(self):
        from tests.auth import login_reader
        self.assertEqual(self.client.put(self.url).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.admin)
        self.assertEqual(strict.post(self.url, {'mode': 'compact'}).status_code, 403)
        login_reader(self.client)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'mode': 'compact'}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_live_configuration_only_affects_new_render(self):
        from net.models import AlertNotificationTemplate
        from net.alerts.templates import render_task_summary
        template = AlertNotificationTemplate.objects.get(trigger='summary', is_default=True)
        template.mode = 'compact'
        template.title_template = '第一版 {task_name}'
        template.save()
        frozen = render_task_summary({'task_name': '巡检'})
        template.title_template = '第二版 {task_name}'
        template.save()
        event = SimpleNamespace(event_type='summary', task_id='123', summary_data={
            'task_name': '巡检', 'message_title': frozen['title'], 'message_text': frozen['text']})
        with self.assertNumQueries(0):
            message = build_alert_message(event)
        self.assertEqual(message.title, '第一版 巡检')
        self.assertEqual(render_task_summary({'task_name': '巡检'})['title'], '第二版 巡检')
