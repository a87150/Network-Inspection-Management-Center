"""密钥导出与密文可解密性检查。"""
import json
import tempfile
from io import StringIO
from pathlib import Path

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings

from net.models import PeopleSyncSource

OTHER_KEY = Fernet.generate_key().decode('ascii')


def run(*args):
    out = StringIO()
    call_command('credential_keys', *args, stdout=out)
    return out.getvalue()


def make_source(source_key):
    return PeopleSyncSource.objects.create(
        name='飞书', source_type=PeopleSyncSource.SourceType.FEISHU,
        source_key=source_key, credentials={'app_secret': 'secret'},
    )


class CheckCommandTests(TestCase):
    def test_all_records_reported_clean_when_key_matches(self):
        make_source('feishu-a')
        output = run('check')
        self.assertIn('全部可以用当前密钥解出', output)

    def test_record_written_with_another_key_is_reported(self):
        make_source('feishu-ok')
        broken = make_source('feishu-broken')
        # 绕过字段的加密，直接写一段用别的密钥加密的叶子。
        foreign = Fernet(OTHER_KEY).encrypt(b'old-secret').decode('ascii')
        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE net_peoplesyncsource SET credentials=%s WHERE id=%s',
                # UUIDField 在 MySQL 存成无连字符的 32 位，传 str() 匹配不到行。
                [json.dumps({'app_secret': foreign}), broken.pk.hex],
            )
        output = run('check')
        self.assertIn('1/2 条解不开', output)
        self.assertIn(str(broken.id), output)
        self.assertNotIn(str(PeopleSyncSource.objects.filter(source_key='feishu-ok').get().id)
                         + ' ->', output)

    def test_plain_string_value_is_reported_not_crashed(self):
        source = make_source('feishu-string')
        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE net_peoplesyncsource SET credentials=%s WHERE id=%s',
                [json.dumps('not-a-credential'), source.pk.hex],
            )
        output = run('check')
        self.assertIn('解不开', output)


class ExportCommandTests(TestCase):
    def test_requires_a_target_directory(self):
        with self.assertRaises(CommandError):
            run('export')

    @override_settings(DEVICE_BACKUP_ENCRYPTION_KEY=OTHER_KEY,
                       PC_LOG_SOURCE_ENCRYPTION_KEY=OTHER_KEY,
                       DOMAIN_OPERATION_ENCRYPTION_KEY=OTHER_KEY)
    def test_writes_one_file_per_configured_key(self):
        with tempfile.TemporaryDirectory() as directory:
            output = run('export', '--to', directory)
            written = sorted(path.name for path in Path(directory).iterdir())
            self.assertEqual(written, ['.device-backup.key', '.domain-operation.key',
                                       '.pc-log-source.key'])
            self.assertEqual((Path(directory) / '.device-backup.key').read_text(encoding='ascii'),
                             OTHER_KEY)
            self.assertIn('DEVICE_BACKUP_ENCRYPTION_KEY', output)

    @override_settings(DEVICE_BACKUP_ENCRYPTION_KEY='', PC_LOG_SOURCE_ENCRYPTION_KEY='',
                       DOMAIN_OPERATION_ENCRYPTION_KEY='')
    def test_unconfigured_key_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            output = run('export', '--to', directory)
            self.assertIn('未配置', output)
            self.assertEqual(list(Path(directory).iterdir()), [])
