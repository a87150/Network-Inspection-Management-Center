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
            if os.name != 'nt':
                # 模拟「升级前导出的目录」：O_TRUNC 不改已有文件的 mode，
                # 不显式 chmod 的话下面这条断言就是红的。
                target.mkdir(parents=True, exist_ok=True)
                for name, _f in credential_keys.KEYS:
                    path = target / (name + '.key')
                    path.write_text('old', encoding='ascii')
                    os.chmod(path, 0o644)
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

    def test_every_exported_file_is_restricted_after_writing(self):
        """写完必须显式收紧：O_TRUNC 不会改已有文件的 mode。

        Windows 没有 POSIX 位（上面那条断言在那里跳过），所以这里用调用记录
        证明收紧照常发生——删掉那行 chmod，两个平台上都会红。
        """
        from net.management.commands import credential_keys

        fake = 'ZmFrZS1rZXktdmFsdWUtZm9yLXRlc3Rpbmctb25seT0='
        pairs = [(name, name + '.key') for name, _f in credential_keys.KEYS]
        names = {name: fake for name, _f in credential_keys.KEYS}
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'keys'
            with patch.object(credential_keys, 'KEYS', pairs), \
                    patch.object(credential_keys, '_restrict') as restrict, \
                    override_settings(**names):
                credential_keys.Command().export_keys(str(target))

            restricted = [entry.args for entry in restrict.call_args_list]
            for name, _f in credential_keys.KEYS:
                self.assertIn((target / (name + '.key'), 0o600), restricted)
