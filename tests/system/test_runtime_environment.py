import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from django.test import SimpleTestCase


class RuntimeEnvironmentTests(SimpleTestCase):
    def test_loads_database_password_from_os_credential_store(self):
        from net.infrastructure.environment import load_environment
        with (
            TemporaryDirectory() as directory,
            patch.dict(os.environ, {
                'NET_ENV_FILE': str(Path(directory) / 'absent.env'),
                'DB_USER': 'net_app',
                'DB_PASSWORD_KEYRING_SERVICE': 'test-net',
            }, clear=True),
            patch('keyring.get_password', return_value='test-secret'),
        ):
            load_environment()
            self.assertEqual(os.environ['DB_PASSWORD'], 'test-secret')

    def test_file_loads_without_overwriting_explicit_process_environment(self):
        from net.infrastructure.environment import load_environment
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text('DB_ENGINE=mysql\nDB_PORT=3306\n', encoding='utf-8')
            with patch.dict(os.environ, {'NET_ENV_FILE': str(path), 'DB_PORT': '3307'}, clear=True):
                load_environment()
                self.assertEqual(os.environ['DB_ENGINE'], 'mysql')
                self.assertEqual(os.environ['DB_PORT'], '3307')

    def test_demo_forces_the_test_database_over_external_settings(self):
        # The shared .env must never point the demo at the production database.
        from deploy.demo import configure_environment
        with patch.dict(os.environ, {'DB_ENGINE': 'postgresql', 'DB_NAME': 'net',
                                   'DJANGO_SECRET_KEY': 'existing'}, clear=True):
            configure_environment(Path('runtime'))
            # 引擎跟随配置（MariaDB 或 PostgreSQL 都行），库名一律换成测试库。
            self.assertEqual(os.environ['DB_ENGINE'], 'postgresql')
            self.assertEqual(os.environ['DB_NAME'], 'net-test')
            self.assertTrue(os.environ['DJANGO_SQLITE_PATH'].endswith('demo.sqlite3'))
            self.assertEqual(Path(os.environ['DJANGO_STATIC_ROOT']),
                             Path('runtime') / 'staticfiles')

    def test_demo_default_engine_matches_settings(self):
        # demo_engine 的默认值必须和 net/settings.py 的 DB_ENGINE 默认值一致，
        # 否则不设环境变量时 demo 与正式进程连的不是同一种库。
        from deploy.demo import demo_engine
        with patch.dict(os.environ, clear=True):
            self.assertEqual(demo_engine(), 'postgresql')

    def test_demo_honours_a_configured_database_name(self):
        from deploy.demo import configure_environment
        with patch.dict(os.environ, {'DB_ENGINE': 'mysql', 'DB_DEMO_NAME': 'net-demo'},
                        clear=True):
            configure_environment(Path('runtime'))
            self.assertEqual(os.environ['DB_NAME'], 'net-demo')

    def test_demo_uses_its_own_cache_prefix(self):
        # 演示和正式可能共用同一个 Redis。键前缀不同，登录限流计数、AI 每日配额、
        # 页面缓存代际才不会互相踩；若沿用正式的 net-inspection 前缀，演示里试错
        # 几次就能把正式环境的同 IP 锁掉。
        from deploy.demo import configure_environment
        with patch.dict(os.environ, {'DB_ENGINE': 'postgresql'}, clear=True):
            configure_environment(Path('runtime'))
            self.assertEqual(os.environ['NET_PAGE_CACHE_PREFIX'], 'net-inspection-demo')

    def test_demo_cache_prefix_can_be_overridden(self):
        from deploy.demo import configure_environment
        with patch.dict(os.environ, {'DB_ENGINE': 'postgresql',
                                   'NET_DEMO_CACHE_PREFIX': 'my-demo'}, clear=True):
            configure_environment(Path('runtime'))
            self.assertEqual(os.environ['NET_PAGE_CACHE_PREFIX'], 'my-demo')

    def test_redis_key_prefix_is_overridable_and_falls_back(self):
        # settings 里 CACHES['pages']['KEY_PREFIX'] 读环境变量；空值必须回落到
        # 正式前缀，否则所有键变成裸键，反而更容易和别的应用撞。
        source = (Path(__file__).resolve().parents[2] / 'net' / 'settings.py').read_text(encoding='utf-8')
        self.assertIn("NET_PAGE_CACHE_PREFIX', 'net-inspection'", source)
        self.assertIn(".strip() or 'net-inspection'", source)
