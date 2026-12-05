"""策略库：一条策略 = 一个或多个通知方式 + 每个渠道最多两个模板 + 等级。

每个勾选的渠道必须自己选模板（至少汇总或单设备一个），不再继承默认策略；
选「不发」表示这一类通知不发。任务侧通过 profile.alert_policy 选中一条策略。
"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from net.alerts.service import _routes_for_task
from net.inspections.queue import enqueue_task
from net.models import (
    AlertChannel, AlertNotificationTemplate, AlertPolicy, AlertPolicyRoute,
    InspectionProfile, Server, TaskRun,
)

User = get_user_model()


def _template(name, trigger, **extra):
    return AlertNotificationTemplate.objects.create(
        name=name, trigger=trigger, title_template='{task_name}',
        body_template='{issues}', **extra)


class PolicyLibraryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            'policy-admin', 'root@example.com', 'x')
        self.client.force_login(self.user)
        self.feishu = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.mail = AlertChannel.objects.create(
            name='邮件组', channel_type=AlertChannel.ChannelType.EMAIL,
            settings={'host': 'smtp.example.test', 'port': 25,
                      'username': 'a@example.test', 'password': 'x',
                      'from_email': 'a@example.test',
                      'recipients': ['b@example.test']})
        self.summary_tpl = _template('汇总模板', 'summary')
        self.device_tpl = _template('设备模板', 'device')
        self.profile = InspectionProfile.objects.create(
            name='策略库巡检', device_type='server', selected_items=['cpu'],
            created_by=self.user)

    def create_policy(self, name, channel, summary=None, device=None,
                      min_severity='info'):
        policy = AlertPolicy.objects.create(name=name)
        policy.channels.add(channel)
        for trigger, template in (('summary', summary), ('device', device)):
            AlertPolicyRoute.objects.create(
                policy=policy, channel=channel, trigger=trigger,
                template=template, min_severity=min_severity)
        return policy

    def post_policy(self, **data):
        return self.client.post(reverse('alert_policy_save'), data, follow=True)

    def test_creating_a_policy_needs_a_name(self):
        response = self.post_policy(name='', channels=[self.feishu.pk])
        self.assertEqual(AlertPolicy.objects.count(), 0)
        self.assertContains(response, '起个名字')

    def test_creating_a_policy_accepts_multiple_channels(self):
        """具名策略和默认策略一样可以勾多个渠道。

        原来这里限制"一条策略只能选一个通知方式"，但默认策略本来就是多选的，
        同一个模型两套规则说不通，已放开。
        """
        self.post_policy(
            name='两个渠道', channels=[self.feishu.pk, self.mail.pk],
            **{f'template_summary_{self.feishu.pk}': self.summary_tpl.pk,
               f'template_summary_{self.mail.pk}': self.summary_tpl.pk})
        policy = AlertPolicy.objects.get(name='两个渠道')
        self.assertEqual(
            set(policy.channels.values_list('pk', flat=True)),
            {self.feishu.pk, self.mail.pk})

    def test_creating_a_policy_stores_its_channel_and_templates(self):
        self.post_policy(
            name='飞书告警', channels=[self.feishu.pk],
            **{f'template_summary_{self.feishu.pk}': self.summary_tpl.pk,
               f'template_device_{self.feishu.pk}': self.device_tpl.pk,
               f'min_severity_{self.feishu.pk}': 'warning'})
        policy = AlertPolicy.objects.get(name='飞书告警')
        self.assertFalse(policy.is_default)
        self.assertEqual(list(policy.channels.all()), [self.feishu])
        routes = {r.trigger: r for r in policy.routes.all()}
        self.assertEqual(routes['summary'].template, self.summary_tpl)
        self.assertEqual(routes['device'].template, self.device_tpl)
        self.assertEqual(routes['device'].min_severity, 'warning')

    def test_a_policy_can_leave_one_of_the_two_templates_unset(self):
        """最少一个模板：汇总配了、单设备留空，也是合法策略。"""
        self.post_policy(
            name='只发汇总', channels=[self.feishu.pk],
            **{f'template_summary_{self.feishu.pk}': self.summary_tpl.pk,
               f'template_device_{self.feishu.pk}': ''})
        policy = AlertPolicy.objects.get(name='只发汇总')
        routes = {r.trigger: r for r in policy.routes.all()}
        self.assertEqual(routes['summary'].template, self.summary_tpl)
        # 单设备留空 = 没有路由 = 这一类通知不发。
        self.assertNotIn('device', routes)

    def test_profile_can_select_a_policy(self):
        policy = self.create_policy('飞书告警', self.feishu, self.summary_tpl)
        response = self.client.post(reverse('inspection_profile_configure'), {
            'profile_id': str(self.profile.pk), 'name': '策略库巡检',
            'device_type': 'server', 'selected_items': ['cpu'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all',
            'alert_policy': str(policy.pk),
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.alert_policy_id, policy.pk)

    def test_profile_can_go_back_to_inheriting_the_default(self):
        policy = self.create_policy('飞书告警', self.feishu, self.summary_tpl)
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        self.client.post(reverse('inspection_profile_configure'), {
            'profile_id': str(self.profile.pk), 'name': '策略库巡检',
            'device_type': 'server', 'selected_items': ['cpu'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all',
            'alert_policy': '',
        }, follow=True)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.alert_policy_id)

    def test_default_policy_cannot_be_deleted(self):
        default = AlertPolicy.objects.create(
            name='默认告警策略', is_default=True, mode=AlertPolicy.Mode.OVERRIDE)
        self.client.post(reverse('alert_policy_delete'), {'policy_id': str(default.pk)})
        self.assertTrue(AlertPolicy.objects.filter(pk=default.pk).exists())

    def test_deleting_a_policy_detaches_it_from_profiles(self):
        policy = self.create_policy('飞书告警', self.feishu, self.summary_tpl)
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        self.client.post(reverse('alert_policy_delete'), {'policy_id': str(policy.pk)})
        self.assertFalse(AlertPolicy.objects.filter(pk=policy.pk).exists())
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.alert_policy_id)


class NoDefaultTemplateFallbackTests(TestCase):
    """策略没给某渠道配模板时不再回落默认策略：没模板就是这一类通知不发。"""

    def setUp(self):
        self.default = AlertPolicy.objects.create(
            name='默认告警策略', is_default=True, mode=AlertPolicy.Mode.OVERRIDE)
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'})
        self.default.channels.add(self.channel)
        self.device_tpl = _template('默认设备', 'device')
        self.profile = InspectionProfile.objects.create(
            name='无继承测试', device_type='server', selected_items=['cpu'])
        self.server = Server.objects.create(
            name='srv', ip='192.0.2.91', server_type='linux')

    def make_task(self, policy):
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        return enqueue_task(
            self.profile, [self.server.pk], TaskRun.Source.MANUAL,
            overrides={'requested_by': None})

    def test_policy_without_routes_sends_nothing(self):
        """默认策略有模板也不回退：没路由 = 这一类通知不发。"""
        AlertPolicyRoute.objects.create(
            policy=self.default, channel=self.channel, trigger='device',
            template=self.device_tpl)
        policy = AlertPolicy.objects.create(name='空策略')
        policy.channels.add(self.channel)
        task = self.make_task(policy)
        self.assertEqual(_routes_for_task(task, policy, 'device'), [])
        self.assertEqual(_routes_for_task(task, policy, 'summary'), [])

    def test_configured_route_wins_over_the_default(self):
        own_tpl = _template('自己的设备模板', 'device')
        policy = AlertPolicy.objects.create(name='自定义')
        policy.channels.add(self.channel)
        AlertPolicyRoute.objects.create(
            policy=policy, channel=self.channel, trigger='device',
            template=own_tpl)
        task = self.make_task(policy)
        routes = _routes_for_task(task, policy, 'device')
        self.assertEqual([t.pk for _c, t in routes], [own_tpl.pk])

    def test_explicit_off_does_not_fall_back(self):
        """显式「不发」留下 template 为空的路由，不能回落默认模板。"""
        AlertPolicyRoute.objects.create(
            policy=self.default, channel=self.channel, trigger='device',
            template=self.device_tpl)
        policy = AlertPolicy.objects.create(name='明确不发')
        policy.channels.add(self.channel)
        AlertPolicyRoute.objects.create(
            policy=policy, channel=self.channel, trigger='device', template=None)
        task = self.make_task(policy)
        self.assertEqual(_routes_for_task(task, policy, 'device'), [])

    def test_a_task_without_a_policy_uses_the_default_policys_own_routes(self):
        AlertPolicyRoute.objects.create(
            policy=self.default, channel=self.channel, trigger='device',
            template=self.device_tpl)
        task = self.make_task(None)
        self.assertIsNone(task.profile_snapshot['alert_routing']['policy_id'])
        routes = _routes_for_task(task, self.default, 'device')
        self.assertEqual([t.pk for _c, t in routes], [self.device_tpl.pk])
