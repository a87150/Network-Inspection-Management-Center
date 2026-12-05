"""终端上报端点的错误分支：鉴权停用、超大请求、坏格式、写库失败。

正常 201/200 与 401 的路径由 test_api_ingestion 覆盖；这里补的是那些
「只有异常时才走到」的分支——它们一旦被改坏，终端只会看到一个数字，
排查时没有任何线索。
"""
import base64
import json

from django.db import DatabaseError
from django.test import Client, RequestFactory, TestCase, override_settings
from unittest import mock

from net.devices.pc.upload_api import MAX_LOG_FILE_BYTES, pc_log_upload
from net.models import ComputerLogFile, PCUploadConfig


UPLOAD_URL = '/api/pc/logs/'
ENCRYPTION_KEY = base64.urlsafe_b64encode(b'0' * 32).decode()


def payload_bytes(name='PC-ENDPOINT'):
    return json.dumps({
        'platform': 'windows',
        '日志时间': '2026-09-16 10:00:00',
        '系统信息概览': {'计算机名': name},
        '已安装软件列表': [],
        '计算机硬件资源情况': {'CPU型号': 'CPU TEST'},
    }, ensure_ascii=False).encode()


@override_settings(PC_LOG_SOURCE_ENCRYPTION_KEY=ENCRYPTION_KEY)
class UploadEndpointFailureTests(TestCase):
    def setUp(self):
        self.config = PCUploadConfig(endpoint_url='http://localhost/api/pc/logs/')
        self.config.set_token('test-token-with-at-least-thirty-two-characters')
        self.config.save()
        self.token = self.config.get_token()

    def post(self, body=None, **extra):
        extra.setdefault('content_type', 'application/json')
        extra.setdefault('HTTP_AUTHORIZATION', 'Bearer ' + self.token)
        return self.client.post(UPLOAD_URL, payload_bytes() if body is None else body, **extra)

    def test_unknown_or_missing_bearer_token_is_refused(self):
        response = self.client.post(UPLOAD_URL, payload_bytes(), content_type='application/json')
        self.assertEqual(response.status_code, 401)
        wrong = self.client.post(
            UPLOAD_URL, payload_bytes(), content_type='application/json',
            HTTP_AUTHORIZATION='Bearer not-the-right-token',
        )
        self.assertEqual(wrong.status_code, 401)
        self.assertFalse(ComputerLogFile.objects.exists())

    def test_disabling_upload_stops_an_otherwise_valid_token(self):
        """停用后令牌本身没变，但端点必须立刻拒收。"""
        self.config.is_enabled = False
        self.config.save(update_fields=['is_enabled'])
        self.assertEqual(self.post().status_code, 401)
        self.assertFalse(ComputerLogFile.objects.exists())

    def test_non_json_content_type_is_refused_before_parsing(self):
        response = self.post(body=json.dumps({'platform': 'windows'}),
                             content_type='application/x-www-form-urlencoded')
        self.assertEqual(response.status_code, 415)

    def test_declared_length_over_the_limit_is_refused(self):
        response = self.post(CONTENT_LENGTH=str(MAX_LOG_FILE_BYTES + 1))
        self.assertEqual(response.status_code, 413)
        self.assertFalse(ComputerLogFile.objects.exists())

    def test_body_over_the_limit_without_a_content_length_is_refused(self):
        """没有 Content-Length 的客户端只能靠按上限读来拦，不能先整段读进内存。"""
        # test client 总会补上 CONTENT_LENGTH，这里直接构造请求把声明长度抹掉。
        request = RequestFactory().post(
            UPLOAD_URL, payload_bytes(), content_type='application/json',
            HTTP_AUTHORIZATION='Bearer ' + self.token,
        )
        request.META['CONTENT_LENGTH'] = ''
        with mock.patch('net.devices.pc.upload_api.MAX_LOG_FILE_BYTES', 16):
            response = pc_log_upload(request)
        self.assertEqual(response.status_code, 413, response.content)
        self.assertFalse(ComputerLogFile.objects.exists())

    def test_unparsable_payload_is_a_400(self):
        response = self.post(body=b'\xff\xfe not json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ComputerLogFile.objects.exists())

    def test_database_failure_is_a_503_not_a_500(self):
        with mock.patch(
            'net.devices.pc.upload_api.ingest_log', side_effect=DatabaseError('gone away'),
        ):
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertIn('稍后重试', response.json()['error'])

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(UPLOAD_URL).status_code, 405)

    def test_the_endpoint_is_csrf_exempt_but_still_token_guarded(self):
        """终端没有会话也没有 CSRF token：豁免 CSRF 是对的，令牌才是它的门。"""
        client = Client(enforce_csrf_checks=True)
        response = client.post(
            UPLOAD_URL, payload_bytes(), content_type='application/json',
            HTTP_AUTHORIZATION='Bearer ' + self.token,
        )
        self.assertEqual(response.status_code, 201)
        anonymous = client.post(UPLOAD_URL, payload_bytes(), content_type='application/json')
        self.assertEqual(anonymous.status_code, 401)
