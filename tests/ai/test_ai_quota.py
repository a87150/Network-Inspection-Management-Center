"""AI 提问配额。"""
from unittest.mock import patch

from django.core.cache import caches
from django.test import SimpleTestCase, override_settings

from ai_assistant import throttle

LOCMEM_PAGES = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    'pages': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'ai-quota-test',
    },
}


@override_settings(CACHES=LOCMEM_PAGES)
class QuotaTests(SimpleTestCase):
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