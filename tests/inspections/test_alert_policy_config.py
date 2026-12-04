"""巡检配置弹窗里的「告警方式」：每个配置可以有自己的渠道和模板。

以前这套只在告警页的独立弹窗里配，巡检配置里看不到，「每个任务有自己的
告警方式」实际上没人能配上。这个文件钉住两条路径的落库结果一致。
"""
from django.test import TestCase
from django.urls import reverse

from alerts.policy_ops import route_map
from inspections.forms import analysis_item_choices
from net.models import (
    AlertChannel, AlertNotificationTemplate, AlertPolicy, ComputerAnalysisProfile,
    InspectionProfile,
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
        # 「继承默认」必须有东西可继承，否则模型校验会拒绝。save() 自己同步 default_slot。
        self.default_policy = AlertPolicy.objects.create(
            name='默认告警策略', is_default=True, mode='override')

    def save(self, **overrides):
        data = {
            'profile_id': str(self.profile.pk), 'name': 'alert-ui',
            'device_type': 'network_device', 'selected_items': ['device_info'],
            'timeout_seconds': '60', 'concurrent_workers': '2',
            'target_rule_mode': 'all',
        }
        data.update(overrides)
        return self.client.post(reverse('inspection_profile_configure'), data, follow=True)

    def test_saving_override_creates_policy_with_channels_and_routes(self):
        self.save(
            alert_mode='override', alert_channels=[str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.template.pk)},
        )
        policy = AlertPolicy.objects.get(inspection_profile=self.profile)
        self.assertEqual(policy.mode, 'override')
        self.assertEqual(list(policy.channels.values_list('pk', flat=True)), [self.channel.pk])
        self.assertEqual(
            policy.routes.get(trigger='summary').template_id, self.template.pk)

    def test_summary_can_be_explicitly_turned_off(self):
        """「不发汇总报告」必须和「用默认模板」区分开。留空只表示不选模板，
        保存时删掉路由，发送时会回落到默认模板，那样汇总永远关不掉。"""
        self.save(
            alert_mode='override', alert_channels=[str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': 'off'},
        )
        policy = AlertPolicy.objects.get(inspection_profile=self.profile)
        route = policy.routes.get(trigger='summary')
        self.assertIsNone(route.template)
        # 下拉要停在「不发」，不能因为模板为空就回显成「用默认模板」。
        self.assertEqual(route_map(policy)[str(self.channel.pk)]['summary'], 'off')

    def test_computer_analysis_profile_saves_its_own_alert_policy(self):
        """PC 分析配置也要能配告警。资产页的告警配置按钮删掉以后，
        分析配置弹窗是 PC 唯一的入口，不接上 PC 就发不出通知。"""
        profile = ComputerAnalysisProfile.objects.create(
            name='PC 分析配置', created_by=self.admin)
        self.client.post(reverse('computer_analysis_profile_configure'), {
            'profile_id': str(profile.pk), 'name': 'PC 分析配置',
            'matching_mode': 'logs', 'analysis_retention': 'daily_latest',
            'analysis_items': [analysis_item_choices()[0][0]],
            'concurrent_workers': '2',
            'alert_mode': 'override', 'alert_channels': [str(self.channel.pk)],
            **{f'template_summary_{self.channel.pk}': str(self.template.pk)},
        })
        policy = AlertPolicy.objects.get(analysis_profile=profile)
        self.assertEqual(policy.mode, 'override')
        self.assertEqual(
            policy.routes.get(trigger='summary').template_id, self.template.pk)

    def test_saving_without_alert_fields_creates_no_policy(self):
        """不改告警就别凭空建一条空策略，否则「继承默认」会变「自定义但没渠道」。"""
        self.save()
        self.assertFalse(
            AlertPolicy.objects.filter(inspection_profile=self.profile).exists())

    def test_switching_back_to_inherit_clears_channels_and_routes(self):
        self.save(alert_mode='override', alert_channels=[str(self.channel.pk)])
        self.save(alert_mode='inherit')
        policy = AlertPolicy.objects.get(inspection_profile=self.profile)
        self.assertEqual(policy.mode, 'inherit')
        self.assertEqual(policy.channels.count(), 0)
        self.assertEqual(policy.routes.count(), 0)

    def test_alert_mode_is_not_preselected(self):
        """两个单选都不该预勾。默认勾上 inherit 会让每次保存都写策略；而库里
        没有默认策略时 inherit 校验失败，会把整次巡检配置保存一起拖回滚。"""
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertIn('name="alert_mode"', body)
        # 只看 06 区块自己：同一页面的告警配置弹窗也有同名的 inherit 单选。
        at = body.index('name="alert_mode"')
        segment = body[at:at + 500]
        self.assertNotIn('value="inherit" checked', segment)
        self.assertNotIn('value="override" checked', segment)

    def test_modal_offers_the_alert_section(self):
        body = self.client.get(reverse('asset_list', args=['networks'])).content.decode()
        self.assertIn('name="alert_mode"', body)
        self.assertIn('告警方式', body)
        self.assertIn('name="alert_channels"', body)
