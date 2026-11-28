"""AI 提问配额。"""
from unittest.mock import patch

from django.core.cache import caches
from django.test import TestCase, override_settings

from ai_assistant import throttle
from ai_assistant.models import AiSetting

LOCMEM_PAGES = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    'pages': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'ai-quota-test',
    },
}


# 配额现在先读 AiSetting（页面「配置 API → 对话参数」保存的值），读不到才回落
# settings.NET_AI_*。所以这一组必须是 TestCase——SimpleTestCase 禁止查库。
@override_settings(CACHES=LOCMEM_PAGES)
class QuotaTests(TestCase):
    def setUp(self):
        caches['pages'].clear()

    @override_settings(NET_AI_DAILY_QUESTIONS=2, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_daily_limit_stops_the_third_question(self):
        first = throttle.consume(1)
        second = throttle.consume(1)
        third = throttle.consume(1)
        self.assertTrue(first.allowed)
        self.assertTrue(second.allowed)
        self.assertFalse(third.allowed)
        self.assertIn('用完', third.message)

    @override_settings(NET_AI_DAILY_QUESTIONS=2, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_quota_is_per_user(self):
        throttle.consume(1)
        throttle.consume(1)
        self.assertFalse(throttle.consume(1).allowed)
        self.assertTrue(throttle.consume(2).allowed)

    @override_settings(NET_AI_DAILY_QUESTIONS=100, NET_AI_MIN_INTERVAL_SECONDS=30)
    def test_minimum_interval_blocks_a_burst(self):
        self.assertTrue(throttle.consume(1).allowed)
        blocked = throttle.consume(1)
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.retry_after, 30)

    @override_settings(NET_AI_DAILY_QUESTIONS=0, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_zero_means_unlimited(self):
        for _ in range(50):
            self.assertTrue(throttle.consume(1).allowed)

    @override_settings(NET_AI_DAILY_QUESTIONS=1, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_cache_outage_fails_open(self):
        # 配额是控成本的手段，不是授权。缓存挂了不该让问答页整个瘫掉。
        with patch.object(throttle, '_store', return_value=None):
            self.assertTrue(throttle.consume(1).allowed)
            self.assertTrue(throttle.consume(1).allowed)

    @override_settings(NET_AI_DAILY_QUESTIONS=1, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_rejected_attempt_does_not_consume_quota(self):
        self.assertTrue(throttle.consume(1).allowed)
        self.assertFalse(throttle.consume(1).allowed)
        self.assertFalse(throttle.consume(1).allowed)  # 反复被拒，计数不该继续涨

    @override_settings(NET_AI_DAILY_QUESTIONS=100, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_page_setting_overrides_the_environment(self):
        # 页面上填 1，环境变量是 100：以页面为准。
        AiSetting.objects.create(daily_questions=1, min_interval_seconds=0)
        self.assertTrue(throttle.consume(1).allowed)
        self.assertFalse(throttle.consume(1).allowed)

    @override_settings(NET_AI_DAILY_QUESTIONS=1, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_page_zero_overrides_a_finite_environment_limit(self):
        # 页面填 0 是「明确不限」，不能被环境变量的 1 盖回去。
        AiSetting.objects.create(daily_questions=0, min_interval_seconds=0)
        for _ in range(5):
            self.assertTrue(throttle.consume(1).allowed)

    @override_settings(NET_AI_DAILY_QUESTIONS=1, NET_AI_MIN_INTERVAL_SECONDS=0)
    def test_blank_page_value_falls_back_to_the_environment(self):
        # 两个字段都是 NULL（页面上留空）→ 回落环境变量。
        AiSetting.objects.create(daily_questions=None, min_interval_seconds=None)
        self.assertTrue(throttle.consume(1).allowed)
        self.assertFalse(throttle.consume(1).allowed)
