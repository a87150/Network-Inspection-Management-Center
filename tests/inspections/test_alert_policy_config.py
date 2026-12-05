"""巡检配置弹窗里的「告警方式」：从策略库里选一条策略。

策略本身在「告警·维护」页维护（一条策略 = 一个或多个通知方式 + 每个渠道最多两个模板）；
巡检配置这里只做选择，留空表示继承默认告警策略。
"""
from django.test import TestCase
from django.urls import reverse

from net.models import (
    AlertChannel, AlertNotificationTemplate, AlertPolicy, AlertPolicyRoute,
    ComputerAnalysisProfile, InspectionProfile,
)
from tests.auth import login_admin


class ProfileAlertPolicyTests(TestCase):
    def setUp(self):
        self.admin = login_admin(self.client)
        self.profile = InspectionProfile.objects.create(
            name='alert-ui', device_type='network_device',
            selected_items=['device_info'], record_retention='180',
            created_by=self.admin,
        )
        self.channel = AlertChannel.objects.create(
            name='飞书群', channel_type='feishu', settings={})
        self.template = AlertNotificationTemplate.objects.create(
            name='汇总模板', trigger='summary', title_template='{task_name}')
        self.device_template = AlertNotificationTemplate.objects.create(
            name='设备模板', trigger='device', title_template='{device_name}')
        # 「继承默认」必须有东西可继承，否则模型校验会拒绝。save() 自己同步 default_slot。
        self.default_policy = AlertPolicy.objects.create(
            name='默认告警策略', is_default=True, mode='override')
        self.default_policy.channels.add(self.channel)
        self.default_policy.default_summary_template = self.template
        self.default_policy.save(update_fields=['default_summary_template'])

    def make_policy(self, name='飞书告警策略'):
        policy = AlertPolicy.objects.create(name=name)
        policy.channels.add(self.channel)
        AlertPolicyRoute.objects.create(
            policy=policy, channel=self.channel, trigger='summary',
            template=self.template)
        return policy

    def save(self, **overrides):
        data = {
            'profile_id': str(self.profile.pk), 'name': 'alert-ui',
            'device_type': 'network_device', 'selected_items': ['device_info'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all',
        }
        data.update(overrides)
        return self.client.post(reverse('inspection_profile_configure'), data, follow=True)

    def test_saving_a_policy_selection_stores_it_on_the_profile(self):
        policy = self.make_policy()
        self.save(alert_policy=str(policy.pk))
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.alert_policy_id, policy.pk)

    def test_saving_without_the_alert_field_leaves_the_selection_alone(self):
        """没提交 alert_policy 就不动它 —— 否则每次保存巡检参数都会清空选择。"""
        policy = self.make_policy()
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        self.save()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.alert_policy_id, policy.pk)

    def test_switching_back_to_inherit_clears_the_selection(self):
        policy = self.make_policy()
        self.profile.alert_policy = policy
        self.profile.save(update_fields=['alert_policy'])
        self.save(alert_policy='')
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.alert_policy_id)

    def test_unknown_policy_id_is_rejected(self):
        self.save(alert_policy='ffffffff-ffff-ffff-ffff-ffffffffffff')
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.alert_policy_id)

    def test_computer_analysis_profile_can_select_a_policy_too(self):
        pc_profile = ComputerAnalysisProfile.objects.create(
            name='PC 分析配置', created_by=self.admin)
        policy = self.make_policy('PC 告警策略')
        self.client.post(reverse('computer_analysis_profile_configure'), {
            'profile_id': str(pc_profile.pk), 'name': 'PC 分析配置',
            'analysis_items': ['activation', 'resource'],
            'matching_mode': 'logs', 'analysis_retention': 'all',
            'concurrent_workers': '2', 'alert_policy': str(policy.pk),
        }, follow=True)
        pc_profile.refresh_from_db()
        self.assertEqual(pc_profile.alert_policy_id, policy.pk)

    def test_alert_mode_is_not_preselected(self):
        """两个都不勾 = 这次不碰告警设置；更不该悄悄写一条策略。"""
        before = AlertPolicy.objects.count()
        body = self.client.get(
            reverse('asset_list', args=['networks'])).content.decode()
        self.save()
        after = AlertPolicy.objects.count()
        self.assertEqual(before, after)
        self.assertIn('name="alert_policy"', body)

    def test_modal_offers_the_alert_section(self):
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertIn('告警方式', body)
        self.assertIn('name="alert_policy"', body)
        self.assertIn('继承默认告警策略', body)

    def test_modal_lists_the_policy_library(self):
        policy = self.make_policy('飞书告警策略')
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertIn(str(policy.pk), body)
        self.assertIn('飞书告警策略', body)
