"""三条敏感入口的权限与 CSRF 契约。

`AccessMiddleware` 对 `/api/` 前缀整段放行（理由写在 access.py 里），所以
`/api/v1/access-report/` 与 `/api/ai/retrieve_test/` 唯一的保护是视图自带的
装饰器；采集令牌重置在 `/api/` 之外，但它会换掉全部终端的上报凭据。
全站那条「每个写入口都要管理员」的遍历用默认 test client 发 POST，不校验
CSRF，装饰器删了靠它兜不住 CSRF 这一面。
"""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from cryptography.fernet import Fernet

from net.models import PCUploadConfig


ENCRYPTION_KEY = Fernet.generate_key().decode()


class SensitiveRouteTestCase(TestCase):
    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_user('route-admin', password='admin-pass', is_staff=True)
        self.reader = users.objects.create_user('route-reader', password='reader-pass')

    def csrf_client(self, user):
        """带 CSRF 校验的 client：先渲染登录页拿到 csrftoken cookie，再登录。"""
        client = Client(enforce_csrf_checks=True)
        client.get('/login/')
        client.force_login(user)
        return client, client.cookies['csrftoken'].value

    def assert_login_redirect(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith('/login/?next='), response.url)


@override_settings(PC_LOG_SOURCE_ENCRYPTION_KEY=ENCRYPTION_KEY)
class UploadTokenResetRouteTests(SensitiveRouteTestCase):
    def setUp(self):
        super().setUp()
        config = PCUploadConfig(
            id=1, endpoint_url='https://logs.example.test/api/pc/logs/', is_enabled=True,
        )
        config.set_token('k' * 40)
        config.save()
        self.before = bytes(PCUploadConfig.load().encrypted_token)

    def test_anonymous_cannot_reset_the_terminal_token(self):
        response = self.client.post(reverse('pc_upload_config_reset_token'))
        self.assert_login_redirect(response)
        self.assertEqual(bytes(PCUploadConfig.load().encrypted_token), self.before)

    def test_reader_cannot_reset_the_terminal_token(self):
        self.client.force_login(self.reader)
        response = self.client.post(reverse('pc_upload_config_reset_token'))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(bytes(PCUploadConfig.load().encrypted_token), self.before)

    def test_admin_reset_needs_a_csrf_token(self):
        client, _token = self.csrf_client(self.admin)
        response = client.post(reverse('pc_upload_config_reset_token'))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(bytes(PCUploadConfig.load().encrypted_token), self.before)

    def test_admin_reset_rotates_the_token(self):
        client, token = self.csrf_client(self.admin)
        response = client.post(
            reverse('pc_upload_config_reset_token'), HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 302)
        config = PCUploadConfig.load()
        self.assertNotEqual(bytes(config.encrypted_token), self.before)
        self.assertFalse(config.accepts_token('k' * 40))
        self.assertTrue(config.accepts_token(config.get_token()))


class AccessReportRouteTests(SensitiveRouteTestCase):
    def test_report_json_is_refused_to_anonymous(self):
        self.assert_login_redirect(self.client.get(reverse('access_report_api')))

    def test_reader_may_read_the_report(self):
        """按设计保留：读者可以查询与导出，报表出口不额外收窄。"""
        self.client.force_login(self.reader)
        response = self.client.get(reverse('access_report_api'), {'days': 30})
        self.assertEqual(response.status_code, 200)
        self.assertIn('days', response.json())

    def test_report_config_is_administration_only(self):
        url = reverse('access_report_config')
        self.assert_login_redirect(self.client.post(url))
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_report_config_needs_a_csrf_token(self):
        client, _token = self.csrf_client(self.admin)
        self.assertEqual(client.post(reverse('access_report_config')).status_code, 403)

    def test_admin_saves_the_report_config_with_csrf(self):
        client, token = self.csrf_client(self.admin)
        response = client.post(
            reverse('access_report_config'),
            {'is_enabled': 'on', 'interval_hours': '12', 'range_days': '30'},
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 302)
        from net.models.access import AccessReportConfig
        config = AccessReportConfig.load()
        self.assertTrue(config.is_enabled)
        self.assertEqual(config.interval_hours, 12)
        self.assertEqual(config.range_days, 30)


class AiRetrieveTestRouteTests(SensitiveRouteTestCase):
    """`api/ai/retrieve_test` 在 `/api/` 前缀下，中间件不管它。"""

    def setUp(self):
        super().setUp()
        from django.conf import settings
        config = dict(settings.AI_CONFIG)
        # 关键词路不调模型：这条用例只验权限，不该依赖任何 AI 端点。
        config['RAG_BACKEND'] = 'keyword'
        self.override = override_settings(AI_CONFIG=config)
        self.override.enable()

    def tearDown(self):
        super().tearDown()
        self.override.disable()

    def _post(self, client, **extra):
        return client.post(
            reverse('ai_retrieve_test'),
            data='{"query": "交换机"}', content_type='application/json', **extra,
        )

    def test_anonymous_cannot_run_a_retrieval(self):
        self.assert_login_redirect(self._post(self.client))

    def test_reader_cannot_run_a_retrieval(self):
        self.client.force_login(self.reader)
        self.assertEqual(self._post(self.client).status_code, 403)

    def test_admin_retrieval_needs_a_csrf_token(self):
        client, _token = self.csrf_client(self.admin)
        self.assertEqual(self._post(client).status_code, 403)

    def test_admin_can_run_a_retrieval_with_csrf(self):
        client, token = self.csrf_client(self.admin)
        response = self._post(client, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['query'], '交换机')
