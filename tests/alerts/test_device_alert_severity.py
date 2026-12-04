"""单设备告警按问题等级过滤：可以只让严重问题推通知。

等级只看「这一轮要发的最高等级」：一条严重就够了，全是提示就不发。
汇总报告不看等级，它走的是另一个触发时机。
"""
from django.test import TestCase
from django.utils import timezone

from net.alerts.service import process_target_findings
from net.inspections.queue import enqueue_task
from net.models import (
    AlertChannel, AlertDelivery, AlertNotificationTemplate, AlertPolicy,
    AlertPolicyRoute, InspectionProfile, Server, TaskRun,
)


def finding(severity='warning', key='inspection.cpu'):
    return {'key': key, 'severity': severity, 'title': 'CPU 使用率过高',
            'detail': '连续 5 分钟超过 90%', 'state': 'abnormal'}


class DeviceAlertSeverityTests(TestCase):
    def setUp(self):
        self.profile = InspectionProfile.objects.create(
            name='分级告警巡检', device_type=InspectionProfile.DeviceType.SERVER,
            selected_items=['cpu'],
        )
        self.device = Server.objects.create(name='SEV-SRV', ip='192.0.2.241')
        self.channel = AlertChannel.objects.create(
            name='严重通知', channel_type=AlertChannel.ChannelType.FEISHU,
            settings={'webhook_url': 'https://open.feishu.test/hook'},
        )
        self.policy = AlertPolicy.objects.create(
            name='默认', is_default=True, mode=AlertPolicy.Mode.OVERRIDE,
        )
        self.policy.channels.add(self.channel)
        self.template = AlertNotificationTemplate.objects.create(
            name='设备告警', trigger='device',
            title_template='{device_name} 异常', body_template='{issues}',
        )
        self.target = self._terminal_target()

    def _terminal_target(self):
        task = enqueue_task(self.profile, [self.device.pk], TaskRun.Source.MANUAL)
        target = task.target_runs.get()
        now = timezone.now()
        TaskRun.objects.filter(pk=task.pk).update(
            status=TaskRun.Status.FAILED, active_scope_key=None, progress=100,
            completed_targets=1, successful_targets=0, failed_targets=1, finished_at=now)
        target.__class__.objects.filter(pk=target.pk).update(
            status=TaskRun.Status.FAILED, started_at=now, finished_at=now)
        target.refresh_from_db()
        return target

    def route(self, min_severity):
        return AlertPolicyRoute.objects.create(
            policy=self.policy, channel=self.channel, template=self.template,
            trigger='device', min_severity=min_severity,
        )

    def delivered(self):
        return AlertDelivery.objects.filter(event__event_type='abnormal').count()

    def test_warning_finding_is_skipped_when_route_wants_critical_only(self):
        self.route('critical')

        process_target_findings(self.target, [finding('warning')])

        self.assertEqual(self.delivered(), 0)

    def test_critical_finding_goes_through_a_critical_only_route(self):
        self.route('critical')

        process_target_findings(self.target, [finding('critical')])

        self.assertEqual(self.delivered(), 1)

    def test_the_highest_severity_in_the_batch_decides(self):
        self.route('critical')

        process_target_findings(
            self.target, [finding('info', key='inspection.info'), finding('critical')])

        self.assertEqual(self.delivered(), 1)

    def test_default_route_still_sends_warnings(self):
        """没配等级的老策略行为不变：警告也发。"""
        self.route('info')

        process_target_findings(self.target, [finding('warning')])

        self.assertEqual(self.delivered(), 1)

    def test_warning_route_skips_info_findings(self):
        self.route('warning')

        process_target_findings(self.target, [finding('info')])

        self.assertEqual(self.delivered(), 0)
