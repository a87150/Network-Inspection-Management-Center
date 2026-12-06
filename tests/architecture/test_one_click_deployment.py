"""Deployment checks run only against temporary files and an isolated database."""
import contextlib
import io
import os
from pathlib import Path
from types import SimpleNamespace
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from cryptography.fernet import Fernet
from django.conf import settings
from django.test import SimpleTestCase, TestCase
from deploy import setup
from deploy.service import role_lock
from tests.databases import connect, credentials, isolated_database, scalars, subprocess_environment


def configuration(root, **overrides):
    values = {
        'DJANGO_SECRET_KEY': 'fixture-stable-secret-' * 4, 'DJANGO_DEBUG': 'false',
        'DJANGO_ALLOWED_HOSTS': 'localhost,127.0.0.1', 'DB_ENGINE': 'sqlite',
        'DJANGO_SQLITE_PATH': str(root / 'isolated.sqlite3'),
        'DJANGO_STATIC_ROOT': str(root / 'staticfiles'), 'WEB_LISTEN': '127.0.0.1:18080',
        **{key: Fernet.generate_key().decode() for key in setup.KEYS},
    }
    values.update(overrides)
    path = root / '.env'
    lines = []
    for key, value in values.items():
        text = str(value).replace(chr(92), '/')
        lines.append(f"{key}='{text}'")
    path.write_text('\n'.join(lines), encoding='utf-8')
    return path


class _ProvisioningCursor:
    """记录 provision_database 发出的 SQL，并按 MySQLdb 的规则先做 % 格式化。

    格式化这一步是刻意的：漏转义一个 % 会在这里直接 TypeError，而不是等到
    真库上才发现。
    """

    def __init__(self):
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append(sql % tuple(params) if params else sql)


def run_provisioning(**kwargs):
    cursor = _ProvisioningCursor()
    connection = SimpleNamespace(cursor=lambda: cursor, close=lambda: None)
    module = SimpleNamespace(connect=lambda **options: connection, Error=Exception)
    options = {'client_host': 'localhost', **kwargs}
    with patch.dict(sys.modules, {'MySQLdb': module}), contextlib.redirect_stdout(io.StringIO()):
        setup.provision_database('127.0.0.1', '3306', 'net_inspection', 'net_app', 'pw',
                                 'root', 'secret', **options)
    return cursor.statements


class DatabaseProvisioningTests(SimpleTestCase):
    """建库账号不能是「任意主机 + 多余权限」。"""

    def test_default_application_user_is_local_only(self):
        statements = '\n'.join(run_provisioning())

        self.assertNotIn("@" + "'%'", statements, '默认不该把应用账号开放给任意主机')
        self.assertIn("`net_app`@'localhost'", statements)
        self.assertIn('GRANT SELECT, INSERT, UPDATE, DELETE', statements)

    def test_explicit_subnet_prefix_is_granted_verbatim(self):
        statements = '\n'.join(run_provisioning(client_host='10.0.12.%'))

        self.assertIn("TO `net_app`@'10.0.12.%'", statements)
        self.assertIn("`net_app`@'10.0.12.%' IDENTIFIED BY", statements)

    def test_unsafe_client_host_is_rejected_before_connecting(self):
        module = SimpleNamespace(
            connect=lambda **options: self.fail('不安全的来源主机不该走到建连'),
            Error=Exception,
        )
        with patch.dict(sys.modules, {'MySQLdb': module}), self.assertRaises(ValueError):
            setup.provision_database('127.0.0.1', '3306', 'net_inspection', 'net_app', 'pw',
                                     'root', 'secret', client_host="localhost'; DROP TABLE x; --")

    def test_any_host_grant_is_announced(self):
        output = io.StringIO()
        cursor = _ProvisioningCursor()
        connection = SimpleNamespace(cursor=lambda: cursor, close=lambda: None)
        module = SimpleNamespace(connect=lambda **options: connection, Error=Exception)
        with patch.dict(sys.modules, {'MySQLdb': module}), contextlib.redirect_stdout(output):
            setup.provision_database('127.0.0.1', '3306', 'net_inspection', 'net_app', 'pw',
                                     'root', 'secret', client_host='%')
        self.assertIn('any host', output.getvalue())


class DatabaseReadinessTests(SimpleTestCase):
    """探测要按后端分派，而且不能把部署挂在一个不可达的数据库上。"""

    class _DriverError(Exception):
        pass

    def _driver(self, calls, *, fail=False):
        error = self._DriverError

        def connect(**options):
            calls.append(options)
            if fail:
                raise error('unreachable')
            return SimpleNamespace(close=lambda: None)

        return SimpleNamespace(connect=connect, Error=error)

    def test_mysql_engine_keeps_the_mysqldb_probe(self):
        calls = []
        with patch.dict(sys.modules, {'MySQLdb': self._driver(calls)}):
            self.assertTrue(setup.database_ready('127.0.0.1', '3306', 'net', 'net_app', 'pw'))
        self.assertEqual(calls[0]['db'], 'net')
        self.assertEqual(calls[0]['charset'], 'utf8mb4')

    def test_postgresql_engine_probes_with_psycopg_and_a_short_timeout(self):
        calls = []
        with patch.dict(sys.modules, {'psycopg': self._driver(calls)}):
            self.assertTrue(setup.database_ready('127.0.0.1', '5432', 'net', 'net_app', 'pw',
                                                engine='django.db.backends.postgresql'))
        self.assertEqual(calls[0]['dbname'], 'net')
        # 探测不该因为没有超时把一键部署卡住。
        self.assertLessEqual(calls[0]['connect_timeout'], 5)

    def test_unreachable_database_is_reported_as_not_ready(self):
        calls = []
        driver = self._driver(calls, fail=True)
        with patch.dict(sys.modules, {'MySQLdb': driver, 'psycopg': driver}):
            self.assertFalse(setup.database_ready('127.0.0.1', '5432', 'net', 'u', 'pw',
                                                  engine='postgresql'))
            self.assertFalse(setup.database_ready('127.0.0.1', '3306', 'net', 'u', 'pw',
                                                  engine='mysql'))

    def test_sqlite_engine_is_not_probed(self):
        self.assertFalse(setup.database_ready('', '', 'db.sqlite3', '', '', engine='sqlite'))


class WorkerLivenessTests(SimpleTestCase):
    """探活必须能看出 Worker 停了。"""

    def test_a_free_role_lock_means_the_worker_is_down(self):
        with (
            TemporaryDirectory() as directory,
            self.assertRaisesRegex(ValueError, 'Worker'),
        ):
            setup.require_running_worker(Path(directory))

    def test_an_unreadable_role_lock_is_not_reported_as_a_running_worker(self):
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            # 锁路径是个目录：两次 open 都会失败。权限异常不能被当成「在跑」。
            (runtime / 'worker.lock').mkdir()
            with self.assertRaisesRegex(ValueError, 'Cannot inspect'):
                setup.require_running_worker(runtime)

    def test_a_held_role_lock_means_the_worker_is_up(self):
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            with role_lock(runtime / 'worker.lock'):
                setup.require_running_worker(runtime)


class ProbeTests(TestCase):
    """部署探活：走就绪端点，并检查 Worker 进程还在。"""

    class _Response:
        status = 200
        body = b'{"status": "ok"}'

        def read(self, size=-1):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _probe(self, root, env_path, *, worker_up):
        fetched = []

        def fake_urlopen(request, timeout=None):
            fetched.append(request.full_url)
            return self._Response()

        lock = role_lock(root / 'runtime' / 'deployment' / 'worker.lock')
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(setup, 'ROOT', root), \
                patch('urllib.request.urlopen', fake_urlopen):
            if not worker_up:
                setup.probe(env_path)
                return fetched
            with lock:
                setup.probe(env_path)
        return fetched

    def test_probe_uses_the_readiness_endpoint(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
            root = Path(directory)
            fetched = self._probe(root, configuration(root), worker_up=True)

            self.assertTrue(any(url.endswith('/healthz/') for url in fetched), fetched)

    def test_probe_fails_when_the_worker_is_stopped(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, 'Worker'):
                self._probe(root, configuration(root), worker_up=False)


class DeploymentSetupTests(TestCase):
    # TestCase 而非 SimpleTestCase：prepare 用例要直连隔离库做断言。
    def test_existing_configuration_is_never_regenerated(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_bytes(b'keep-existing-keys-and-database')
            setup.configure(path, interactive=False)
            self.assertEqual(path.read_bytes(), b'keep-existing-keys-and-database')

    def test_new_configuration_quotes_password_and_uses_unique_stable_keys(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True), patch.object(setup, 'ROOT', Path(directory)):
            path = Path(directory) / '.env'
            password = "literal'\\${NEVER_EXPAND}password"
            with patch('builtins.input', return_value=''), patch('getpass.getpass', return_value=password):
                setup.configure(path)
            setup.load_config(path)
            self.assertEqual(os.environ['DB_PASSWORD'], password)
            self.assertEqual(os.environ['DB_ENGINE'], 'mysql')
            self.assertEqual(len({os.environ[key] for key in setup.KEYS}), 3)
            original = path.read_bytes()
            setup.configure(path)
            self.assertEqual(path.read_bytes(), original)

    def test_invalid_newline_does_not_leave_partial_environment(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            with (
                patch('builtins.input', return_value=''),
                patch('getpass.getpass', return_value='invalid\npassword'),
                self.assertRaises(ValueError),
            ):
                setup.configure(path)
            self.assertFalse(path.exists())

    def test_missing_environment_noninteractive_has_no_side_effect(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            with self.assertRaises(ValueError):
                setup.configure(path, interactive=False)
            self.assertFalse(path.exists())

    def test_selected_file_overrides_stale_shell_database_and_keys(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
            root = Path(directory)
            with patch.object(setup, 'ROOT', root):
                path = configuration(root)
                os.environ.update(DB_ENGINE='mysql', DB_PASSWORD='wrong-database-secret', NET_ENV_FILE='absent')
                setup.load_config(path)
                self.assertEqual(os.environ['DB_ENGINE'], 'sqlite')
                self.assertNotIn('DB_PASSWORD', os.environ)
                self.assertEqual(os.environ['NET_ENV_FILE'], str(path))

    def test_refuses_implicit_database_debug_placeholder_and_missing_keys(self):
        for overrides in ({'DB_ENGINE': ''}, {'DJANGO_DEBUG': 'true'}, {'DJANGO_SECRET_KEY': 'replace-with-secret'}, {setup.KEYS[0]: ''}, {'DJANGO_SQLITE_PATH': ''}):
            with self.subTest(overrides=overrides), TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
                root = Path(directory)
                path = configuration(root, **overrides)
                with patch.object(setup, 'ROOT', root), self.assertRaises(ValueError):
                    setup.load_config(path)

    def test_busy_port_is_rejected_without_starting_a_server(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True), socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); sock.listen()
            root = Path(directory)
            path = configuration(root, WEB_LISTEN=f'127.0.0.1:{sock.getsockname()[1]}')
            with patch.object(setup, 'ROOT', root), self.assertRaisesRegex(ValueError, 'occupied'):
                setup.preflight(path)

    def test_role_lock_blocks_duplicates_and_releases_after_failure(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'worker.lock'
            with (
                role_lock(path),
                self.assertRaises(RuntimeError),
                role_lock(path),
            ):
                self.fail('Duplicate process was allowed')
            with role_lock(path):
                pass

    def test_prepare_migrates_only_fixture_database_and_preserves_existing_records(self):
        with TemporaryDirectory() as directory, isolated_database() as name:
            root = Path(directory)
            # setup.load_config 读 .env 文件并清掉环境变量里的 DB_*，所以引擎、库名和
            # 凭证都得写进文件本身，光给子进程设环境变量没用。
            engine = {**credentials(), 'DB_NAME': name}
            env_path = configuration(root, **engine)
            env = subprocess_environment(name, env_path)
            script = '''from pathlib import Path
from deploy import setup
setup.ROOT = Path(__import__('sys').argv[1])
try:
    setup.prepare(setup.ROOT / '.env', interactive=False)
except ValueError as exc:
    if 'No active administrator' not in str(exc): raise
'''
            command = [sys.executable, '-X', 'utf8', '-c', script, str(root)]
            result = subprocess.run(command, cwd=settings.BASE_DIR, env=env, capture_output=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            database = connect(name)
            try:
                for table in ('net_people', 'net_network_device', 'net_taskrun'):
                    self.assertEqual(scalars(database, 'SELECT count(*) FROM ' + table), [0])
                with database.cursor() as cursor:
                    # MariaDB 的 tinyint(1) 接受 1，PostgreSQL 的 boolean 只接受 TRUE。
                    flag = 'TRUE' if database.vendor == 'postgresql' else '1'
                    cursor.execute('INSERT INTO auth_user (password,is_superuser,username,'
                                    'first_name,last_name,email,is_staff,is_active,date_joined)'
                                    ' VALUES (%s,' + flag + ',%s,%s,%s,%s,' + flag + ',' + flag + ',now())',
                                    ['!fixture', 'fixture', '', '', ''])
            finally:
                database.close()
            original = env_path.read_bytes()
            result = subprocess.run(command, cwd=settings.BASE_DIR, env=env, capture_output=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertEqual(env_path.read_bytes(), original)
            self.assertTrue((root / 'staticfiles/app/css/style.css').is_file())
            database = connect(name)
            try:
                self.assertEqual(scalars(database, 'SELECT username FROM auth_user'), ['fixture'])
            finally:
                database.close()

    def test_invalid_environment_is_rejected_without_echoing_its_content(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text("DB_PASSWORD='private-fixture-value", encoding='utf-8')
            with self.assertRaises(ValueError) as error:
                setup.load_config(path)
            self.assertIn('syntax', str(error.exception))
            self.assertNotIn('private-fixture-value', str(error.exception))
