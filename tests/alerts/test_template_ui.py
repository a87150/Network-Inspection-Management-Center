"""多模板的界面流程：列表、切换、新建、删除、渠道绑定。"""
from django.test import TestCase
from django.urls import reverse

from net.models import (
    AlertChannel,
    AlertNotificationTemplate,
    AlertPolicy,
    AlertPolicyRoute,
)


class TemplateSettingsUITests(TestCase):
    def setUp(self):
        from tests.auth import login_admin
        login_admin(self.client)
        self.url = '/alerts/template/'

    def test_lists_every_template_grouped_by_trigger(self):
        AlertNotificationTemplate.objects.create(name='设备告警', trigger='device')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '告警通知模板')
        self.assertContains(response, '选择模板')
        self.assertContains(response, '默认任务汇总')
        self.assertContains(response, '设备告警')

    def test_switch_to_a_named_template_edits_that_row(self):
        row = AlertNotificationTemplate.objects.create(
            name='夜间汇总', trigger='summary', title_template='夜间 {task_name}')

        response = self.client.get(self.url, {'template': str(row.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current_template_id'], str(row.pk))
        self.assertContains(response, '夜间 {task_name}')

    def test_new_opens_an_empty_form_instead_of_the_default(self):
        response = self.client.get(self.url, {'new': '1'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current_template_id'], '')
        self.assertTrue(response.context['template_is_new'])
        self.assertEqual(response.context['template_form']['name'].value(), '')

    def test_saving_a_new_device_template_creates_a_second_row(self):
        before = AlertNotificationTemplate.objects.count()

        response = self.client.post(self.url, {
            'name': '设备-详细', 'trigger': 'device', 'mode': 'detailed',
            'title_template': '{device_name} 异常', 'body_template': '{issues}',
            'action': 'save',
        })

        self.assertEqual(AlertNotificationTemplate.objects.count(), before + 1)
        row = AlertNotificationTemplate.objects.get(name='设备-详细')
        self.assertEqual(row.trigger, 'device')
        self.assertTrue(row.is_default, '第一个 device 模板自动成为该时机的默认')
        self.assertEqual(response.status_code, 200)

    def test_device_template_rejects_summary_variables(self):
        response = self.client.post(self.url, {
            'name': '设备-错误', 'trigger': 'device', 'mode': 'compact',
            'title_template': '{task_name}', 'action': 'save',
        })

        self.assertEqual(response.status_code, 400)
        self.assertFalse(AlertNotificationTemplate.objects.filter(name='设备-错误').exists())

    def test_preview_renders_submitted_values_without_saving(self):
        """预览必须用刚填的值：以前走 GET，读的是库里的旧正文，用户输入被整页刷掉。"""
        row = AlertNotificationTemplate.objects.get(trigger='summary', is_default=True)
        row.body_template = '{task_name}（库里已有的正文）'
        row.save()

        response = self.client.post(self.url, {
            'template_id': str(row.pk), 'name': row.name, 'trigger': 'summary',
            'mode': 'compact', 'title_template': '临时标题',
            'body_template': '{task_status}', 'action': 'preview',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['template_form']['body_template'].value(), '{task_status}')
        self.assertContains(response, '临时标题')
        row.refresh_from_db()
        self.assertEqual(row.body_template, '{task_name}（库里已有的正文）', '预览不能写库')

    def test_preview_works_for_a_template_that_was_never_saved(self):
        response = self.client.post(self.url, {
            'name': '还没保存', 'trigger': 'summary', 'mode': 'compact',
            'title_template': '草稿标题', 'body_template': '{task_status}',
            'action': 'preview',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(AlertNotificationTemplate.objects.filter(name='还没保存').exists())
        self.assertContains(response, '草稿标题')
        self.assertEqual(response.context['template_form']['name'].value(), '还没保存')

    def test_delete_asks_first_and_keeps_the_modal_open(self):
        """删除要先确认，删完留在弹窗里。

        确认靠 data-confirm-message（form_ajax 见到它就退出，交给确认框）；
        删除成功回 JSON 带 keepOpen，前端换成剩下的模板而不是关窗。
        """
        tpl = AlertNotificationTemplate.objects.create(
            name='待删模板', trigger='summary', title_template='{task_name}')
        body = self.client.get(reverse('alert_template_settings') + f'?template={tpl.pk}').content.decode()
        self.assertIn('data-confirm-message=', body)
        self.assertIn('data-keep-open', body)

        response = self.client.post(
            reverse('alert_template_settings'),
            {'template_id': str(tpl.pk), 'action': 'delete'},
            headers={'X-Form-Ajax': '1'})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertTrue(payload['keepOpen'])
        self.assertTrue(payload['reload'])
        self.assertFalse(AlertNotificationTemplate.objects.filter(pk=tpl.pk).exists())

    def test_variable_menu_has_one_dropdown_with_both_sets(self):
        """两套变量必须共用一个 dropdown-menu。

        Bootstrap 只认某个 .dropdown 里的第一个 .dropdown-menu，放两个的话第二个
        永远打不开——单设备模板点「插入变量」就是一片空白，还会提示「请使用下方
        列出的变量」却没有变量可选。
        """
        body = self.client.get(reverse('alert_template_settings')).content.decode()
        for trigger in ('summary', 'device'):
            self.assertIn(f'data-variable-trigger="{trigger}"', body)
        # 旧结构把 data-variable-trigger 挂在 <ul class="dropdown-menu"> 上，
        # 两个菜单叠在同一个 .dropdown 里，第二个永远打不开。
        self.assertNotRegex(
            body, r'<ul[^>]*class="[^"]*dropdown-menu[^"]*"[^>]*data-variable-trigger')

    def test_default_template_cannot_be_deleted(self):
        row = AlertNotificationTemplate.objects.get(trigger='summary', is_default=True)

        response = self.client.post(self.url, {'action': 'delete', 'template_id': str(row.pk)})

        self.assertEqual(response.status_code, 400)
        self.assertTrue(AlertNotificationTemplate.objects.filter(pk=row.pk).exists())

    def test_non_default_template_can_be_deleted(self):
        row = AlertNotificationTemplate.objects.create(name='临时', trigger='summary')

        response = self.client.post(self.url, {'action': 'delete', 'template_id': str(row.pk)})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(AlertNotificationTemplate.objects.filter(pk=row.pk).exists())


class PolicyRouteUITests(TestCase):
    """策略弹窗：一条策略可绑多个通知方式，每个渠道配汇总模板和单设备模板。"""

    def setUp(self):
        from tests.auth import login_admin
        self.admin = login_admin(self.client)
        self.channel = AlertChannel.objects.create(
            name='设备通知', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.summary_template = AlertNotificationTemplate.objects.get(
            trigger='summary', is_default=True)
        self.device_template = AlertNotificationTemplate.objects.create(
            name='设备告警', trigger='device')
        # 策略归属人必须是登录的这个管理员，否则新权限规则下他改不了。
        self.policy = AlertPolicy.objects.create(
            name='设备告警策略', created_by=self.admin)
        self.policy.channels.add(self.channel)

    def _edit_url(self):
        return {'alert_policy': str(self.policy.pk), 'alert_modal': 'policy'}

    def _save(self, **data):
        payload = {'policy_id': str(self.policy.pk), 'name': '设备告警策略',
                   'channels': [str(self.channel.pk)]}
        payload.update(data)
        return self.client.post('/alerts/policies/save/', payload, follow=False)

    def test_policy_modal_offers_a_template_pick_per_channel(self):
        response = self.client.get('/alerts/', self._edit_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '任务汇总模板')
        self.assertContains(response, '单设备告警模板')
        self.assertContains(response, '不发单设备告警')
        self.assertNotContains(response, '继承默认模板')
        self.assertContains(
            response, 'name="template_device_%s"' % self.channel.pk, html=False)

    def test_saving_the_policy_writes_the_route(self):
        self._save(**{
            'template_summary_%s' % self.channel.pk: str(self.summary_template.pk),
            'template_device_%s' % self.channel.pk: str(self.device_template.pk),
        })

        route = AlertPolicyRoute.objects.get(
            policy=self.policy, channel=self.channel, trigger='device')
        self.assertEqual(route.template_id, self.device_template.pk)
        self.assertTrue(AlertPolicyRoute.objects.filter(
            policy=self.policy, channel=self.channel, trigger='summary').exists())

    def test_clearing_the_device_slot_drops_only_that_route(self):
        AlertPolicyRoute.objects.create(
            policy=self.policy, channel=self.channel, template=self.device_template,
            trigger='device')
        AlertPolicyRoute.objects.create(
            policy=self.policy, channel=self.channel, template=self.summary_template,
            trigger='summary')

        self._save(**{
            'template_summary_%s' % self.channel.pk: str(self.summary_template.pk),
            'template_device_%s' % self.channel.pk: '',
        })

        # 留空 = 这一类通知不发，所以这条路由被删掉；汇总那条不受影响。
        self.assertFalse(AlertPolicyRoute.objects.filter(
            policy=self.policy, trigger='device').exists())
        self.assertTrue(AlertPolicyRoute.objects.filter(
            policy=self.policy, trigger='summary').exists())

    def test_a_policy_must_keep_its_channel(self):
        """策略至少要有一个通知方式，清空渠道应当被拒绝，而不是悄悄变成空策略。"""
        AlertPolicyRoute.objects.create(
            policy=self.policy, channel=self.channel, template=self.device_template,
            trigger='device')

        self._save(channels='')

        self.assertTrue(AlertPolicyRoute.objects.filter(
            policy=self.policy, trigger='device').exists())
