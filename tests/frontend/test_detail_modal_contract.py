"""详情 payload 里的动作类型：站内详情与关闭回列表要能区分。"""
from types import SimpleNamespace

from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from inspections.detail_payload import (
    analysis_detail_payload, inspection_record_detail_payload,
)


class DetailActionKindTests(SimpleTestCase):
    """payload 里的动作要能区分"站内详情"和"关掉弹窗回列表"。"""

    def test_inspection_record_returns_to_the_list_by_closing_the_modal(self):
        payload = inspection_record_detail_payload(
            inspection=SimpleNamespace(
                created_at=timezone.now(), details={}, is_reachable=True,
                status='success', duration_ms=12, summary='',
            ),
            record_kind='networks',
            item_name='交换机',
            asset_name='SW-1',
            detail_fields=[],
            inspection_errors=[],
            back_url='/inspections/',
        )

        self.assertEqual(payload['actions'], [
            {'kind': 'close', 'label': '返回巡检记录', 'url': '/inspections/', 'variant': ''},
        ])

    def test_analysis_detail_opens_the_log_in_the_same_modal(self):
        log_file_id = 42
        payload = analysis_detail_payload(
            analysis=SimpleNamespace(
                computer=SimpleNamespace(computer_name='PC-1', user_name='tester'),
                details={}, analysis_items=[], log_file_id=log_file_id,
                graded_findings=[], summary='', created_at=timezone.now(),
                source_collected_at=None, get_status_display=lambda: '成功',
            ),
            detail_fields=[],
            back_url='/inspections/analyses/',
        )

        self.assertEqual(payload['actions'], [
            {
                'kind': 'detail',
                'label': '查看日志详情',
                'url': reverse('computer_log_detail', args=[log_file_id]),
                'variant': 'primary',
            },
            {
                'kind': 'close',
                'label': '返回日志分析记录',
                'url': '/inspections/analyses/',
                'variant': '',
            },
        ])

    def test_actions_survive_the_shared_payload_filter(self):
        # detail_payload() 会丢掉 kind == 'link' 的跳转动作，kind 必须显式区分。
        payload = inspection_record_detail_payload(
            inspection=SimpleNamespace(
                created_at=timezone.now(), details={}, is_reachable=False,
                status='failed', duration_ms=0, summary='连接超时',
            ),
            record_kind='servers', item_name='服务器', asset_name='SRV-1',
            detail_fields=[], inspection_errors=[], back_url='/inspections/',
        )
        self.assertTrue(payload['actions'])
        self.assertNotIn('link', [action['kind'] for action in payload['actions']])
