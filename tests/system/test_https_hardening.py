"""HTTPS 加固的启动检查（net.W002）。

默认值保持全关是有意的：HTTP 站点打开重定向会把自己锁在门外，Secure Cookie
会被浏览器丢弃。所以检查只在「声明了 HTTPS 却漏开」或「只开了一部分」时告警，
本地 demo（http://127.0.0.1:8000）与纯内网 HTTP 部署不受影响。
"""
from django.core.checks import Warning as CheckWarning
from django.test import SimpleTestCase, override_settings

from net.infrastructure import httpscheck


ALL_ON = dict(NET_SECURE_COOKIES=True, SESSION_COOKIE_SECURE=True,
              CSRF_COOKIE_SECURE=True, SECURE_SSL_REDIRECT=True,
              SECURE_HSTS_SECONDS=31536000)
ALL_OFF = dict(NET_SECURE_COOKIES=False, SESSION_COOKIE_SECURE=False,
               CSRF_COOKIE_SECURE=False, SECURE_SSL_REDIRECT=False,
               SECURE_HSTS_SECONDS=0)


class HttpsHardeningCheckTests(SimpleTestCase):
    def _check(self, **settings):
        with override_settings(**settings):
            return httpscheck.check_https_hardening(None)

    def test_https_site_with_everything_off_is_reported(self):
        issues = self._check(NET_PUBLIC_BASE_URL='https://inspection.example.com', **ALL_OFF)

        self.assertEqual(len(issues), 1)
        self.assertIsInstance(issues[0], CheckWarning)
        self.assertEqual(issues[0].id, 'net.W002')
        self.assertIn('https://inspection.example.com', str(issues[0]))
        hint = str(issues[0].hint)
        for name in ('NET_SECURE_COOKIES', 'NET_SECURE_SSL_REDIRECT', 'NET_SECURE_HSTS_SECONDS'):
            self.assertIn(name, hint)

    def test_https_site_with_everything_on_is_silent(self):
        self.assertEqual(
            self._check(NET_PUBLIC_BASE_URL='https://inspection.example.com', **ALL_ON), [])

    def test_local_http_demo_is_not_nagged(self):
        """本地 demo 与纯内网 HTTP 部署：全关是设计，不该在 check 里冒红。"""
        self.assertEqual(
            self._check(NET_PUBLIC_BASE_URL='http://127.0.0.1:8000', **ALL_OFF), [])
        self.assertEqual(self._check(NET_PUBLIC_BASE_URL='', **ALL_OFF), [])

    def test_partially_enabled_hardening_is_reported(self):
        """只开重定向不开 Secure Cookie：看着加固了，会话仍能走明文。"""
        issues = self._check(NET_PUBLIC_BASE_URL='', **{**ALL_OFF, 'SECURE_SSL_REDIRECT': True})

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].id, 'net.W002')
        self.assertIn('NET_SECURE_COOKIES', str(issues[0]))

    def test_the_check_is_registered_under_the_net_tag(self):
        from django.core.checks import run_checks

        # 真跑一遍注册表：ready() 里漏 import 的话这里就没有 net.W002。
        with override_settings(NET_PUBLIC_BASE_URL='https://inspection.example.com', **ALL_OFF):
            ids = {issue.id for issue in run_checks(tags=['net'])}
        self.assertIn('net.W002', ids)
