import csv

from tests import response_body
from io import StringIO
from unittest.mock import patch

from django.contrib import admin
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, DatabaseError
from django.test import TestCase
from django.urls import reverse
from tests.auth import login_admin, login_reader

from index.common.table_registry import get_table_definition
from net.models import Domain_Account, Domain_Computer, Network_Device, Server
from net.data_exchange.inventory_csv import import_csv

SERVER_HEADER = '服务器名称,IP地址,服务器类型\n'


def upload_csv(client, content, entity='servers'):
    upload = SimpleUploadedFile(
        f'{entity}.csv',
        content.encode('utf-8-sig') if isinstance(content, str) else content,
        content_type='text/csv',
    )
    return client.post(
        reverse('import_inventory', args=[entity]), {'file': upload}, follow=True,
    )


class FilteredExportContractTests(TestCase):
    def setUp(self):
        login_reader(self.client)

    def test_network_lists_and_exports_expose_only_public_connection_settings(self):
        Network_Device.objects.create(
            device_name='secret-network', ip='192.0.2.95',
            connection_type='hybrid', snmp_version='v3', snmp_port=1161,
            password='ssh-password-private', snmp_community='community-private',
            snmp_username='snmp-reader', snmp_security_level='authPriv',
            snmp_auth_protocol='sha256', snmp_auth_password='auth-private',
            snmp_priv_protocol='aes128', snmp_priv_password='priv-private',
        )

        response = self.client.get(reverse('table_export', args=['networks']))
        exported = response_body(response).decode('utf-8-sig')
        headers = next(csv.reader(StringIO(exported)))
        rows = list(csv.DictReader(StringIO(exported)))
        definition = get_table_definition('networks')
        field_keys = {field.key for field in definition.fields}
        field_labels = {field.label for field in definition.fields}
        admin_search_fields = set(
            admin.site._registry[Network_Device].search_fields
        )
        secret_names = {
            'password', 'snmp_community', 'snmp_auth_password',
            'snmp_priv_password',
        }
        secret_labels = {
            'SSH密码', 'SNMP Community', 'SNMP认证密码', 'SNMP加密密码',
            '认证密码', '加密密码',
        }

        self.assertEqual(
            {'connection_type', 'snmp_version', 'snmp_port'} & field_keys,
            {'connection_type', 'snmp_version', 'snmp_port'},
        )
        self.assertTrue(secret_names.isdisjoint(field_keys))
        self.assertTrue(secret_names.isdisjoint(admin_search_fields))
        self.assertTrue(secret_labels.isdisjoint(headers))
        self.assertTrue(secret_labels.isdisjoint(field_labels))
        for header, secret in (
            ('SSH密码', 'ssh-password-private'),
            ('SNMP Community', 'community-private'),
            ('认证密码', 'auth-private'),
            ('加密密码', 'priv-private'),
        ):
            with self.subTest(header=header):
                self.assertNotIn(header, headers)
                self.assertTrue(all(secret not in row.values() for row in rows))
                self.assertNotIn(secret, exported)

    def test_known_secret_is_never_rendered_or_stored_in_session(self):
        response = self.client.post(reverse('people_provider_save', args=['feishu']), {
            'app_id': 'cli-test', 'app_secret': 'super-secret',
            'root_department_ids': '0', 'is_enabled': 'on',
        }, follow=True)
        self.assertNotIn(b'super-secret', response.content)
        self.assertNotIn('super-secret', str(dict(self.client.session)))


class CsvImportIsolationTests(TestCase):
    """坏文件必须整份拒绝：任何一条失败都不能留下半批数据。"""

    def setUp(self):
        login_admin(self.client)

    def test_malformed_uploads_are_rejected_whole_without_writes(self):
        row_limit_rows = ''.join(
            f'服务器{number},192.0.2.{number % 250 + 1},Linux\n'
            for number in range(5001)
        )
        cases = (
            ('文件不能超过 2 MB', b'IP\xe5\x9c\xb0\xe5\x9d\x80\n' + b'x' * (2 * 1024 * 1024)),
            ('CSV 格式错误', SERVER_HEADER + '"未闭合服务器,192.0.2.51,Linux\n'),
            ('CSV 最多允许 5000 行数据', SERVER_HEADER + row_limit_rows),
            ('主键重复',
             SERVER_HEADER + '服务器一,192.0.2.40,Linux\n服务器二,192.0.2.40,Windows\n'),
            ('', SERVER_HEADER + '有效服务器,192.0.2.20,Linux\n错误服务器,not-an-ip,Linux\n'),
        )

        for expected, content in cases:
            with self.subTest(expected=expected):
                response = upload_csv(self.client, content)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, '导入失败：')
                if expected:
                    self.assertContains(response, expected)
                self.assertEqual(Server.objects.count(), 0)
                self.assertEqual(Network_Device.objects.count(), 0)

    def test_upload_read_failure_becomes_import_validation_error(self):
        class BrokenUpload:
            size = 100

            def read(self, *_args, **_kwargs):
                raise OSError('disk read failed')

        with self.assertRaisesRegex(ValueError, '读取上传文件失败'):
            import_csv('servers', BrokenUpload())

class CsvModelValidationTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_row_validation_errors_name_the_row_and_write_nothing(self):
        cases = (
            ('Windows API地址',
             '服务器名称,IP地址,服务器类型,Windows API地址\n'
             '新服务器,192.0.2.60,Windows,not-a-url\n'),
            ('第 3 行',
             '服务器名称,IP地址,服务器类型,Windows API地址\n'
             '有效服务器,192.0.2.64,Linux,\n'
             '错误服务器,192.0.2.65,Windows,not-a-url\n'),
        )

        for expected, body in cases:
            with self.subTest(expected=expected):
                response = upload_csv(self.client, body)

                self.assertContains(response, '导入失败：第')
                self.assertContains(response, expected)
                self.assertEqual(Server.objects.count(), 0)

    def test_update_rejects_invalid_url_without_changing_existing_row(self):
        server = Server.objects.create(
            name='原服务器', ip='192.0.2.62', server_type='windows',
            api_url='http://192.0.2.62/inspection',
        )

        response = upload_csv(
            self.client,
            '服务器名称,IP地址,服务器类型,Windows API地址\n'
            '新名称,192.0.2.62,Windows,not-a-url\n',
        )

        self.assertContains(response, '导入失败：第 2 行')
        server.refresh_from_db()
        self.assertEqual(server.name, '原服务器')
        self.assertEqual(server.api_url, 'http://192.0.2.62/inspection')

    @patch('net.models.devices.Server.save', side_effect=DatabaseError('boom'))
    def test_database_error_rolls_back_and_returns_controlled_feedback(self, _save):
        self.client.raise_request_exception = False
        response = upload_csv(self.client, SERVER_HEADER + '新服务器,192.0.2.66,Linux\n')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '导入失败：数据库写入失败')
        self.assertEqual(Server.objects.count(), 0)

    @patch('net.models.devices.Server.save', side_effect=IntegrityError('race'))
    def test_unique_race_gets_its_own_message(self, _save):
        """两人同时导入同一批数据时撞唯一约束，提示要指向主键冲突而不是笼统的写入失败。"""
        self.client.raise_request_exception = False
        response = upload_csv(self.client, SERVER_HEADER + '新服务器,192.0.2.67,Linux\n')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '主键与已有记录冲突')
        self.assertEqual(Server.objects.count(), 0)


class CanonicalIpImportTests(TestCase):
    def setUp(self):
        login_admin(self.client)

    def test_equivalent_ipv6_rows_are_rejected_as_duplicate_business_keys(self):
        response = upload_csv(
            self.client,
            SERVER_HEADER + '服务器一,2001:db8::1,Linux\n服务器二,2001:0db8:0:0:0:0:0:1,Linux\n',
        )

        self.assertContains(response, '导入失败：')
        self.assertContains(response, '主键重复')
        self.assertEqual(Server.objects.count(), 0)

    def test_equivalent_existing_ipv6_is_updated_and_canonicalized(self):
        server = Server.objects.create(
            name='原服务器', ip='2001:0db8:0:0:0:0:0:2', server_type='linux',
        )

        response = upload_csv(
            self.client, SERVER_HEADER + '更新服务器,2001:db8::2,Linux\n',
        )

        self.assertContains(response, '导入完成：新增 0 条，更新 1 条')
        self.assertEqual(Server.objects.count(), 1)
        server.refresh_from_db()
        self.assertEqual(server.name, '更新服务器')
        self.assertEqual(server.ip, '2001:db8::2')


