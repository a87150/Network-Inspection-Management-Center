"""隔离演示环境的启动契约：重复 prepare 不覆盖用户改动。"""
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import TestCase

from tests.databases import connect, isolated_database, scalars, subprocess_environment


class DemoLauncherTests(TestCase):
    # 用 TestCase 而非 SimpleTestCase：prepare 用例要直连隔离库做断言。
    def test_prepare_creates_isolated_persistent_database_and_keeps_user_changes(self):
        with TemporaryDirectory() as directory, isolated_database() as name:
            root = Path(directory) / 'isolated-demo'
            cmd = [sys.executable, '-m', 'deploy.demo', '--runtime-dir', str(root),
                   '--prepare-only']
            env = subprocess_environment(name, root / 'absent.env',
                                         DJANGO_STATIC_ROOT=str(root / 'staticfiles'))
            for attempt in range(2):
                result = subprocess.run(cmd, cwd=settings.BASE_DIR, env=env,
                                        capture_output=True, timeout=600)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
                database = connect(name)
                try:
                    self.assertEqual(
                        scalars(database, 'SELECT count(*) FROM net_peoplesyncsource'), [2])
                    # 29 个默认模板（20 网络 + 9 弱电）由部署创建，另 2 个深信服模板来自迁移
                    # 0048；第二次 prepare 幂等，数量不增。
                    self.assertEqual(
                        scalars(database, 'SELECT count(*) FROM net_devicecollectiontemplate'),
                        [31],
                    )
                    if attempt == 0:
                        with database.cursor() as cursor:
                            cursor.execute(
                                "UPDATE net_people SET name='Retained edit'"
                                " WHERE employee_id='DEMO-P001'")
                    else:
                        self.assertEqual(
                            scalars(database, "SELECT name FROM net_people"
                                              " WHERE employee_id='DEMO-P001'"),
                            ['Retained edit'],
                        )
                finally:
                    database.close()

    def test_prepare_refuses_nonempty_unowned_directory(self):
        with TemporaryDirectory() as directory:
            marker = Path(directory) / 'user.txt'
            marker.write_text('user content')
            result = subprocess.run(
                [sys.executable, '-m', 'deploy.demo', '--runtime-dir', directory,
                 '--prepare-only'],
                cwd=settings.BASE_DIR, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'unowned', result.stderr)
            self.assertEqual(marker.read_text(), 'user content')
