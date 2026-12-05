from django.contrib.auth import get_user_model
from django.core.cache import cache, caches
from django.test import TestCase, override_settings

from index.common import login_throttle


# 计数器现在写共享缓存（settings.CACHES['pages']）；测试里换成进程内实例，
# 免得打真实的 Redis，也避免不同用例之间计数串味。
TEST_CACHES = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
    'pages': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'login-throttle-test',
    },
}


@override_settings(NET_LOGIN_MAX_FAILURES=3, NET_LOGIN_WINDOW_SECONDS=900,
                   NET_LOGIN_LOCK_SECONDS=900, CACHES=TEST_CACHES)
class LoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        caches['pages'].clear()
        self.user = get_user_model().objects.create_user(
            username='throttle-admin', password='correct-horse', is_staff=True, is_superuser=True)
        self.url = '/login/'

    def _post(self, username, password='wrong-password'):
        return self.client.post(self.url, {'username': username, 'password': password})

    def test_repeated_failures_lock_the_account_and_a_valid_password_is_refused(self):
        for _ in range(3):
            self._post(self.user.username)
        response = self._post(self.user.username, 'correct-horse')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/login/')
        self.assertFalse('_auth_user_id' in self.client.session)

    def test_a_successful_login_clears_the_counter(self):
        self._post(self.user.username)
        self.assertEqual(self._post(self.user.username, 'correct-horse').status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)
        # A later burst starts from zero again instead of resuming at the old count.
        for _ in range(2):
            self.assertEqual(self._post(self.user.username).status_code, 200)
        self.assertEqual(self._post(self.user.username, 'correct-horse').status_code, 302)

    def test_limit_zero_disables_throttling_entirely(self):
        with override_settings(NET_LOGIN_MAX_FAILURES=0):
            for _ in range(6):
                self._post(self.user.username)
            self.assertEqual(self._post(self.user.username, 'correct-horse').status_code, 302)

    def test_counters_live_in_the_shared_cache_not_the_process_cache(self):
        """多进程部署时每个进程有自己的本地缓存，计数写回本地就等于没限。"""
        shared = {
            # 什么都存不住的默认缓存，模拟"另一个进程的本地计数"。
            'default': {'BACKEND': 'django.core.cache.backends.dummy.DummyCache'},
            'pages': {
                'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                'LOCATION': 'login-throttle-shared',
            },
        }
        with override_settings(CACHES=shared):
            caches['pages'].clear()
            for _ in range(3):
                self._post(self.user.username)
            self.assertTrue(login_throttle.is_locked(self.user.username, '10.0.0.9'))

    def test_a_cache_outage_fails_open(self):
        class Broken:
            def get(self, *args, **kwargs):
                raise RuntimeError('cache down')

            def set(self, *args, **kwargs):
                raise RuntimeError('cache down')

            def incr(self, *args, **kwargs):
                raise RuntimeError('cache down')

        with override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.dummy.DummyCache'}}):
            for _ in range(5):
                self.assertEqual(self._post(self.user.username).status_code, 200)
            self.assertEqual(self._post(self.user.username, 'correct-horse').status_code, 302)

    def test_locking_one_account_leaves_another_one_usable(self):
        for _ in range(3):
            self._post('somebody-else')
        self.assertTrue(login_throttle.is_locked('somebody-else', '10.0.0.9'))
        self.assertFalse(login_throttle.is_locked(self.user.username, '10.0.0.9'))
        self.assertEqual(self._post(self.user.username, 'correct-horse').status_code, 302)

    def test_the_source_limit_is_looser_than_the_account_limit(self):
        # One NAT address serves a whole office, so account lockout must not spread
        # to every colleague behind the same address.
        for _ in range(3):
            self._post('somebody-else')
        self.assertTrue(login_throttle.is_locked('somebody-else', '127.0.0.1'))
        self.assertFalse(login_throttle.is_locked(self.user.username, '127.0.0.1'))
        self.assertEqual(self._post(self.user.username, 'correct-horse').status_code, 302)

    def test_repeated_failures_from_one_source_eventually_lock_it(self):
        with override_settings(NET_LOGIN_IP_MAX_FAILURES=4):
            for index in range(4):
                self._post('someone-%d' % index)
            self.assertTrue(login_throttle.is_locked('a-different-account', '127.0.0.1'))