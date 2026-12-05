"""响应头与整表导出的边界。"""

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from tests.auth import login_reader


class SecurityHeaderTests(SimpleTestCase):
    def test_login_page_carries_a_content_security_policy(self):
        # 没有 CSP 时，XSS 拿到执行权就能把页面数据 POST 到站外；策略的主要
        # 价值就是封死这个出口。'unsafe-inline'/'unsafe-eval' 仍放行（模板有
        # 内联脚本，Vue 完整版编译器要 new Function），但外域一律不许。
        response = self.client.get('/login/')
        policy = response.headers.get('Content-Security-Policy', '')
        self.assertIn("default-src 'self'", policy)
        self.assertIn("connect-src 'self'", policy)
        self.assertIn("object-src 'none'", policy)
        self.assertNotIn('http:', policy.replace("'self'", ''))


class TableExportStaysReaderAccessibleTests(TestCase):
    """reader 能导出联系人是既有设计，别把整表导出当成越权。

    tests/system/test_access_policy.py 固定了这条：reader 可读联系人并导出，
    但不能碰配置类文件。收紧导出属于产品决策，不该夹在安全整改里悄悄改掉。
    """

    def test_reader_can_still_export_people(self):
        login_reader(self.client)
        response = self.client.get(reverse('table_export', args=['people']))
        self.assertEqual(response.status_code, 200)

    def test_reader_can_still_export_assets(self):
        login_reader(self.client)
        response = self.client.get(reverse('table_export', args=['networks']))
        self.assertEqual(response.status_code, 200)
