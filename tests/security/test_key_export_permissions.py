"""密钥导出的落盘权限位。"""
import os
import stat
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings


class KeyExportPermissionTests(SimpleTestCase):
    """三把主密钥以明文落盘时，其他本机账号不能读。"""

    def test_exported_keys_are_owner_only(self):
        from net.management.commands import credential_keys

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'keys'
            fake = 'ZmFrZS1rZXktdmFsdWUtZm9yLXRlc3Rpbmctb25seT0='
            pairs = [(name, name + '.key') for name, _f in credential_keys.KEYS]
            names = {name: fake for name, _f in credential_keys.KEYS}
            with patch.object(credential_keys, 'KEYS', pairs), \
                    override_settings(**names):
                credential_keys.Command().export_keys(str(target))

            if os.name == 'nt':
                # Windows 没有 POSIX 位，O_CREAT 的 mode 被忽略，只验能写出来。
                self.assertTrue(target.is_dir())
                return
            mode = stat.S_IMODE(target.stat().st_mode)
            self.assertEqual(mode & 0o077, 0, '导出目录不该给组和其他人任何权限')
            for name, _f in credential_keys.KEYS:
                path = target / (name + '.key')
                self.assertTrue(path.exists(), name)
                file_mode = stat.S_IMODE(path.stat().st_mode)
                self.assertEqual(file_mode & 0o077, 0,
                                 '%s 不该给组和其他人读权限' % name)