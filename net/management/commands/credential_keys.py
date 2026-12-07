"""导出 Fernet 密钥，并检查库里有没有用当前密钥解不开的密文。

换机器、重建演示运行时目录、轮换密钥这三种场景的共同坑：数据库跟着走了，
密钥没跟走。密文解不开时 EncryptedCharField/EncryptedJSONField 的 from_db_value
直接抛 ValueError，整张表的列表页都打不开，而从报错里看不出是哪张表、哪一条。

  manage.py credential_keys export --to <目录>
  manage.py credential_keys check

export 写出的文件名与 deploy.demo 一致，方便直接放回运行时目录。
"""
import hashlib
import json
import os
import uuid
from pathlib import Path

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
import contextlib

from net.infrastructure.credentials import (
    EncryptedCharField,
    EncryptedJSONField,
    decrypt,
)


def _restrict(path, mode):
    """把已存在路径的权限收紧；Windows 没有 POSIX 位，失败就不管。"""
    with contextlib.suppress(OSError):
        os.chmod(path, mode)


KEYS = (
    ('DEVICE_BACKUP_ENCRYPTION_KEY', '.device-backup.key'),
    ('PC_LOG_SOURCE_ENCRYPTION_KEY', '.pc-log-source.key'),
    ('DOMAIN_OPERATION_ENCRYPTION_KEY', '.domain-operation.key'),
)


def fingerprint(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]


def encrypted_fields():
    for model in apps.get_models():
        for field in model._meta.get_fields():
            if isinstance(field, (EncryptedCharField, EncryptedJSONField)):
                yield model, field


def readable_pk(value):
    """UUIDField 在 MariaDB 里是无连字符的 32 位，打印成 UUID 才方便拿去查。"""
    text = str(value)
    if len(text) == 32:
        try:
            return str(uuid.UUID(text))
        except ValueError:
            return text
    return text


def broken_leaves(value):
    """返回解不开的叶子数。只认字符串叶子，数字和布尔不是秘密。"""
    if isinstance(value, str):
        if not value:
            return 0
        try:
            decrypt(value)
        except ValueError:
            return 1
        return 0
    if isinstance(value, dict):
        return sum(broken_leaves(item) for item in value.values())
    if isinstance(value, list):
        return sum(broken_leaves(item) for item in value)
    return 0


def parse_raw(raw, field):
    if raw is None or raw == '':
        return raw
    if isinstance(field, EncryptedJSONField):
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw
    return raw


class Command(BaseCommand):
    help = '导出 Fernet 密钥，或检查库里的密文能不能用当前密钥解开。'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['export', 'check'])
        parser.add_argument('--to', help='export 的目标目录')

    def handle(self, *args, **options):
        if options['action'] == 'export':
            return self.export_keys(options.get('to'))
        return self.check_keys()

    def export_keys(self, target):
        if not target:
            raise CommandError('export 需要 --to <目录>')
        directory = Path(target)
        # 三把主密钥落盘后必须只有当前账号读得到：默认 umask 022 会写成 0644，
        # 同机其他用户能直接读走全部凭据的解密能力。deploy/setup.py 与
        # deploy/transfer_database.py 都用 0o600，这里保持一致。
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        _restrict(directory, 0o700)
        from django.conf import settings

        for name, filename in KEYS:
            value = getattr(settings, name, '') or ''
            if not value:
                self.stdout.write('%-32s 未配置，跳过' % name)
                continue
            path = directory / filename
            descriptor = os.open(
                path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, 'w', encoding='ascii') as handle:
                handle.write(value)
            # mode 只在「这次创建了文件」时生效。0o600 的旧文件被覆盖后
            # 仍是 0o600，可 0o644 的旧文件被覆盖后也还是 0o644——升级前导出过
            # 一次的目录正好是这种状态。写完显式收紧。
            _restrict(path, 0o600)
            self.stdout.write('%-32s -> %s  %s' % (name, path, fingerprint(value)))
        self.stdout.write('')
        self.stdout.write('把这些文件与数据库一起备份；换个环境时密钥对不上，'
                          '库里已有的密文将永久无法解出。')

    def check_keys(self):
        broken_total = 0
        checked_total = 0
        for model, field in encrypted_fields():
            table = model._meta.db_table
            column = field.column
            pk_column = model._meta.pk.column
            # 标识符引用跟随后端：MariaDB 用反引号，PostgreSQL 用双引号。写死反引号
            # 在 PG 上直接语法错误，check 命令整条跑不动。
            query = 'SELECT %s, %s FROM %s' % (
                connection.ops.quote_name(pk_column),
                connection.ops.quote_name(column),
                connection.ops.quote_name(table),
            )
            with connection.cursor() as cursor:
                cursor.execute(query)
                rows = cursor.fetchall()
            broken = [(pk, broken_leaves(parse_raw(raw, field))) for pk, raw in rows]
            broken = [(pk, count) for pk, count in broken if count]
            checked_total += len(rows)
            broken_total += len(broken)
            if broken:
                self.stdout.write(self.style.WARNING(
                    '%s.%s: %d/%d 条解不开' % (model.__name__, field.name, len(broken), len(rows)))
                )
                for pk, count in broken[:10]:
                    self.stdout.write('    %s -> %d 个叶子' % (readable_pk(pk), count))
        if broken_total:
            self.stdout.write('')
            self.stdout.write(self.style.WARNING(
                '共 %d 条记录无法用当前密钥解密。要么换回原来的密钥，'
                '要么清掉这些记录的凭据字段重新填写。' % broken_total))
            return
        self.stdout.write(self.style.SUCCESS(
            '扫描 %d 条加密字段记录，全部可以用当前密钥解出。' % checked_total))
