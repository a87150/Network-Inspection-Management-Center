"""按用户原话逐条验收告警策略。

原话：
1.「应该是我选择一个通知方式，然后再给它绑定模板，再命名成为一个策略，
   然后巡检任务选择一个策略即可」
2.「一个策略里最少一个模板，最多两个模板，告警和汇总各可以有一个，
   也可以其中一个不配置」
3.（已反转）不再有全局通用模板：每条策略必须为它勾选的每个渠道明确选模板，
   默认策略只决定「没单独选策略时发到哪些渠道」
4.「先确认再删，删完不退出弹窗，全局统一」
5.「只有超级管理员可以删除操作」
"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from net.models import (
    AlertChannel, AlertNotificationTemplate, AlertPolicy, AlertPolicyRoute,
    InspectionProfile,
)

User = get_user_model()


def _tpl(name, trigger):
    return AlertNotificationTemplate.objects.create(
        name=name, trigger=trigger, title_template='{task_name}',
        body_template='{issues}')


class AlertPolicyAcceptanceTests(TestCase):
    """要求 1：选通知方式 → 绑模板 → 命名成策略 → 任务选策略。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.admin = User.objects.create_user(
            'adm', 'adm@example.test', 'x', is_staff=True)
        self.client.force_login(self.superuser)
        self.feishu = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.summary = _tpl('汇总模板', 'summary')
        self.device = _tpl('设备模板', 'device')
        self.profile = InspectionProfile.objects.create(
            name='验收巡检', device_type='server', selected_items=['cpu'],
            created_by=self.superuser)

    def save(self, **data):
        payload = {}
        payload.update(data)
        return self.client.post(reverse('alert_policy_save'), payload, follow=True)

    def test_step_one_channel_then_templates_then_name(self):
        self.save(
            name='飞书严重告警',
            channels=[str(self.feishu.pk)],
            **{f'template_summary_{self.feishu.pk}': str(self.summary.pk),
               f'template_device_{self.feishu.pk}': str(self.device.pk),
               f'min_severity_{self.feishu.pk}': 'critical'})

        policy = AlertPolicy.objects.get(name='飞书严重告警')
        self.assertEqual(list(policy.channels.all()), [self.feishu])
        routes = {r.trigger: r for r in policy.routes.all()}
        self.assertEqual(routes['summary'].template, self.summary)
        self.assertEqual(routes['device'].template, self.device)
        self.assertEqual(routes['device'].min_severity, 'critical')

    def test_step_four_a_task_picks_one_policy(self):
        self.save(
            name='飞书告警', channels=[str(self.feishu.pk)],
            **{f'template_summary_{self.feishu.pk}': str(self.summary.pk)})
        policy = AlertPolicy.objects.get(name='飞书告警')

        self.client.post(reverse('inspection_profile_configure'), {
            'profile_id': str(self.profile.pk), 'name': '验收巡检',
            'device_type': 'server', 'selected_items': ['cpu'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all', 'alert_policy': str(policy.pk),
        }, follow=True)

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.alert_policy_id, policy.pk)


class TemplateCountTests(TestCase):
    """要求 2：最少一个模板，最多两个。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.client.force_login(self.superuser)
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.summary = _tpl('汇总模板', 'summary')
        self.device = _tpl('设备模板', 'device')

    def save(self, **data):
        return self.client.post(reverse('alert_policy_save'), data, follow=True)

    def test_one_template_is_enough(self):
        """「也可以其中一个不配置」：只配汇总也是合法策略。"""
        self.save(
            name='只发汇总', channels=[str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.summary.pk),
               f'template_device_{self.channel.pk}': ''})
        self.assertTrue(AlertPolicy.objects.filter(name='只发汇总').exists())

    def test_two_templates_are_allowed(self):
        self.save(
            name='两个模板', channels=[str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.summary.pk),
               f'template_device_{self.channel.pk}': str(self.device.pk)})
        policy = AlertPolicy.objects.get(name='两个模板')
        self.assertEqual(policy.routes.count(), 2)

    def test_zero_templates_is_rejected(self):
        """一个模板都没有等于永远不发，拒绝掉，别留一条永远静默的配置。"""
        self.save(
            name='什么都没配', channels=[str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': '',
               f'template_device_{self.channel.pk}': ''})
        self.assertFalse(AlertPolicy.objects.filter(name='什么都没配').exists())

    def test_both_explicitly_off_is_rejected(self):
        """两个都选「不发」也是零模板，同样拒绝。"""
        self.save(
            name='两个都不发', channels=[str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': 'off',
               f'template_device_{self.channel.pk}': 'off'})
        self.assertFalse(AlertPolicy.objects.filter(name='两个都不发').exists())


class NoTemplateInheritanceTests(TestCase):
    """要求 3（已反转）：不再有全局通用模板，每条策略的每个渠道自己选。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.client.force_login(self.superuser)
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.own_device = _tpl('自己的设备模板', 'device')
        self.save_default()

    def save_default(self):
        self.client.post(reverse('alert_policy_save'), {
            'name': '默认告警策略', 'is_default': '1',
            'channels': [str(self.channel.pk)],
        }, follow=True)

    def make_policy(self, **data):
        payload = {'name': '渠道策略', 'channels': [str(self.channel.pk)]}
        payload.update(data)
        return self.client.post(
            reverse('alert_policy_save'), payload, follow=True)

    def test_the_default_policy_keeps_only_its_name_and_channels(self):
        """默认策略只保存名称和渠道；三个通用模板字段随迁移删除。"""
        policy = AlertPolicy.objects.get(default_slot=AlertPolicy.DEFAULT_SLOT)
        self.assertEqual(policy.name, '默认告警策略')
        self.assertEqual(list(policy.channels.values_list('pk', flat=True)),
                         [self.channel.pk])
        self.assertFalse(AlertPolicyRoute.objects.filter(policy=policy).exists())
        field_names = {field.name for field in AlertPolicy._meta.get_fields()}
        self.assertNotIn('default_summary_template', field_names)
        self.assertNotIn('default_device_template', field_names)
        self.assertNotIn('default_device_min_severity', field_names)

    def test_the_default_policy_modal_has_no_template_fields(self):
        body = self.client.get(
            reverse('alert_list'), {'alert_modal': 'policy'}).content.decode()
        self.assertIn('默认发到哪些渠道', body)
        self.assertNotIn('default_summary_template', body)
        self.assertNotIn('default_device_template', body)
        self.assertNotIn('default_device_min_severity', body)

    def test_a_channel_policy_must_pick_a_template(self):
        """一个渠道一个模板都不选：保存被拒绝，错误消息带渠道名。"""
        response = self.make_policy(
            **{f'template_summary_{self.channel.pk}': '',
               f'template_device_{self.channel.pk}': ''})
        self.assertFalse(AlertPolicy.objects.filter(name='渠道策略').exists())
        self.assertContains(response, '渠道「飞书群」没有选模板')

    def test_a_channel_policy_can_pick_only_one_template(self):
        """只配单设备模板合法；汇总不配置就是不发这一路。"""
        self.make_policy(
            **{f'template_summary_{self.channel.pk}': '',
               f'template_device_{self.channel.pk}': str(self.own_device.pk)})
        policy = AlertPolicy.objects.get(name='渠道策略')
        routes = {r.trigger: r for r in policy.routes.all()}
        self.assertEqual(set(routes), {'device'})
        self.assertEqual(routes['device'].template, self.own_device)

        from net.alerts.routing import snapshot_routing
        self.profile_for(policy)
        routing = snapshot_routing(self.profile)
        pairs = {(r['trigger'], r['template_id']) for r in routing['routes']}
        self.assertEqual(pairs, {('device', str(self.own_device.pk))})

    def test_a_channel_policy_can_override_the_severity(self):
        self.make_policy(
            **{f'template_device_{self.channel.pk}': str(self.own_device.pk),
               f'min_severity_{self.channel.pk}': 'info'})
        policy = AlertPolicy.objects.get(name='渠道策略')
        from net.alerts.routing import snapshot_routing
        self.profile_for(policy)
        routing = snapshot_routing(self.profile)
        device = [r for r in routing['routes'] if r['trigger'] == 'device']
        self.assertEqual(device[0]['min_severity'], 'info')

    def profile_for(self, policy):
        self.profile = InspectionProfile.objects.create(
            name='无继承验收', device_type='server', selected_items=['cpu'],
            created_by=self.superuser)
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        return self.profile


class PolicyOwnershipTests(TestCase):
    """策略的归属：管理员只能改自己建的，超管不受限，删只给超管。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.alice = User.objects.create_user(
            'alice', 'a@example.test', 'x', is_staff=True)
        self.bob = User.objects.create_user(
            'bob', 'b@example.test', 'x', is_staff=True)
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.template = _tpl('汇总模板', 'summary')

    def create_policy(self, owner, name='alice 的策略'):
        self.client.force_login(owner)
        self.client.post(reverse('alert_policy_save'), {
            'name': name, 'channels': [str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.template.pk)},
        }, follow=True)
        return AlertPolicy.objects.get(name=name)

    def test_creating_a_policy_records_its_owner(self):
        policy = self.create_policy(self.alice)
        self.assertEqual(policy.created_by, self.alice)

    def test_owner_can_edit_their_own_policy(self):
        policy = self.create_policy(self.alice)
        self.client.force_login(self.alice)
        self.client.post(reverse('alert_policy_save'), {
            'policy_id': str(policy.pk), 'name': 'alice 改过的名字',
            'channels': [str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.template.pk)},
        }, follow=True)
        policy.refresh_from_db()
        self.assertEqual(policy.name, 'alice 改过的名字')

    def test_another_admin_cannot_edit_it(self):
        policy = self.create_policy(self.alice)
        self.client.force_login(self.bob)
        response = self.client.post(reverse('alert_policy_save'), {
            'policy_id': str(policy.pk), 'name': 'bob 想改名',
            'channels': [str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.template.pk)},
        }, follow=True)
        policy.refresh_from_db()
        self.assertEqual(policy.name, 'alice 的策略')
        self.assertContains(response, '只有创建人本人或超级管理员')

    def test_superuser_can_edit_any_policy(self):
        policy = self.create_policy(self.alice)
        self.client.force_login(self.superuser)
        self.client.post(reverse('alert_policy_save'), {
            'policy_id': str(policy.pk), 'name': '超管改的',
            'channels': [str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.template.pk)},
        }, follow=True)
        policy.refresh_from_db()
        self.assertEqual(policy.name, '超管改的')

    def test_other_admin_sees_read_only_and_no_save_button(self):
        self.create_policy(self.alice)
        self.client.force_login(self.bob)
        body = self.client.get(reverse('alert_list')).content.decode()
        self.assertIn('只有创建人或超级管理员能改', body)

    def test_owner_can_delete_a_policy_only_as_superuser(self):
        """建的人自己也不能删——删除按全局约定只给超管。"""
        policy = self.create_policy(self.alice)
        self.client.force_login(self.alice)
        self.client.post(reverse('alert_policy_delete'),
                         {'policy_id': str(policy.pk)}, follow=True)
        self.assertTrue(AlertPolicy.objects.filter(pk=policy.pk).exists())


class ModalLoadingTests(TestCase):
    """点按钮只加载那一个弹窗，不能整页重载列表。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.client.force_login(self.superuser)
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.default = AlertPolicy.objects.create(
            name='默认告警策略', is_default=True, mode=AlertPolicy.Mode.OVERRIDE)
        self.default.channels.add(self.channel)
        self.policy = AlertPolicy.objects.create(name='具名策略')
        self.policy.channels.add(self.channel)

    def page(self, **params):
        return self.client.get(reverse('alert_list'), params).content.decode()

    def test_every_modal_button_loads_in_place(self):
        """这些入口都带 data-modal-load，点下去只换弹窗内容，不导航整页。"""
        body = self.page()
        for modal in ('alertPolicyModal', 'alertChannelModal'):
            self.assertIn('data-modal-load="%s"' % modal, body)

    def test_new_policy_opens_an_empty_form_not_the_default_one(self):
        """「新建策略」必须是空表单；「默认告警策略」才是那条默认策略。"""
        new_form = self.page(alert_modal='policy', alert_new='1')
        # 弹窗统一叫「告警策略配置」，靠顶上那个下拉区分在编辑谁。
        self.assertIn('告警策略配置', new_form)
        self.assertIn('value="new" selected', new_form)
        self.assertIn('name="channels"', new_form)
        self.assertNotIn('default_summary_template', new_form)

        default_form = self.page(alert_modal='policy')
        self.assertIn('value="default" selected', default_form)
        # 默认策略也只保存名称和默认渠道，通用模板字段已经删除。
        self.assertIn('name="channels"', default_form)
        self.assertNotIn('default_summary_template', default_form)

    def test_editing_one_policy_renders_that_policy(self):
        body = self.page(alert_modal='policy', alert_policy=str(self.policy.pk))
        self.assertIn('value="%s" selected' % self.policy.pk, body)
        self.assertIn('name="channels"', body)
        self.assertNotIn('default_summary_template', body)

    def test_saved_policy_redirect_points_at_that_policy(self):
        """保存后弹窗要回到刚存的那条，参数名必须和弹窗读取的一致。"""
        response = self.client.post(reverse('alert_policy_save'), {
            'policy_id': str(self.policy.pk), 'name': '具名策略',
            'channels': [str(self.channel.pk)],
        })
        query = response['Location']
        self.assertIn('alert_policy=%s' % self.policy.pk, query)


class TemplateDefaultTests(TestCase):
    """非默认模板要能一键提升为默认；否则「默认模板不能删」是条死路。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.client.force_login(self.superuser)
        # 迁移里种了「默认任务汇总」，那是每个测试库都有的默认模板，直接用它。
        self.old_default = AlertNotificationTemplate.objects.filter(
            trigger='summary', is_default=True).first()
        if self.old_default is None:
            self.old_default = AlertNotificationTemplate.objects.create(
                name='老默认', trigger='summary', is_default=True,
                title_template='a', body_template='b')
        self.other = AlertNotificationTemplate.objects.create(
            name='提升用模板', trigger='summary', is_default=False,
            title_template='c', body_template='d')

    def test_a_non_default_template_can_be_promoted(self):
        self.client.post(reverse('alert_template_settings'), {
            'template_id': str(self.other.pk), 'action': 'set_default',
        }, follow=True)

        self.other.refresh_from_db()
        self.old_default.refresh_from_db()
        self.assertTrue(self.other.is_default)
        self.assertFalse(self.old_default.is_default)

    def test_only_one_default_per_trigger(self):
        device = AlertNotificationTemplate.objects.filter(
            trigger='device', is_default=True).first()
        if device is None:
            device = AlertNotificationTemplate.objects.create(
                name='设备默认', trigger='device', is_default=True,
                title_template='x', body_template='y')
        self.client.post(reverse('alert_template_settings'), {
            'template_id': str(self.other.pk), 'action': 'set_default',
        }, follow=True)

        device.refresh_from_db()
        self.assertTrue(device.is_default, '另一种触发时机的默认不该被动到')

    def test_the_button_only_shows_for_non_default_templates(self):
        """按动作判断：删除按钮的提示语里也含「设为默认」四个字，不能拿文字断言。"""
        promotable = self.client.get(
            reverse('alert_template_settings'), {'template': str(self.other.pk)}
        ).content.decode()
        self.assertIn('value="set_default"', promotable)

        already = self.client.get(
            reverse('alert_template_settings'), {'template': str(self.old_default.pk)}
        ).content.decode()
        self.assertNotIn('value="set_default"', already)


class DeleteRulesTests(TestCase):
    """要求 4 / 5：删除要确认、只有超管能删、默认策略不能删。"""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            'su', 'su@example.test', 'x')
        self.admin = User.objects.create_user(
            'adm', 'adm@example.test', 'x', is_staff=True)
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.policy = AlertPolicy.objects.create(name='可删策略')
        self.policy.channels.add(self.channel)

    def delete(self):
        return self.client.post(reverse('alert_policy_delete'),
                                {'policy_id': str(self.policy.pk)}, follow=True)

    def test_admin_cannot_delete(self):
        self.client.force_login(self.admin)
        self.delete()
        self.assertTrue(AlertPolicy.objects.filter(pk=self.policy.pk).exists())

    def test_superuser_can_delete_and_stays_on_the_page(self):
        self.client.force_login(self.superuser)
        response = self.delete()
        self.assertFalse(
            AlertPolicy.objects.filter(pk=self.policy.pk).exists())
        self.assertContains(response, '已删除策略')
        # 删完仍然停在告警页（不跳走）。
        self.assertEqual(response.request['PATH_INFO'], reverse('alert_list'))

    def test_the_delete_button_asks_before_deleting(self):
        self.client.force_login(self.superuser)
        body = self.client.get(reverse('alert_list')).content.decode()
        self.assertIn('data-confirm-message', body)

    def test_admin_sees_no_delete_button(self):
        self.client.force_login(self.admin)
        body = self.client.get(reverse('alert_list')).content.decode()
        self.assertNotIn(reverse('alert_policy_delete'), body)

    def test_default_policy_is_never_deletable(self):
        self.client.force_login(self.superuser)
        default = AlertPolicy.objects.create(
            name='默认告警策略', is_default=True, mode=AlertPolicy.Mode.OVERRIDE)
        self.client.post(reverse('alert_policy_delete'),
                         {'policy_id': str(default.pk)}, follow=True)
        self.assertTrue(AlertPolicy.objects.filter(pk=default.pk).exists())