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
    """记录 provision_database 发出的 SQL，并按 MySQLdb 的规则先做 % 格式化。"""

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

    def test_unsafe_client_host_is_rejected_before_connecting(self):
        module = SimpleNamespace(
            connect=lambda **options: self.fail('不安全的来源主机不该走到建连'),
            Error=Exception,
        )
        with patch.dict(sys.modules, {'MySQLdb': module}), self.assertRaises(ValueError):
            setup.provision_database('127.0.0.1', '3306', 'net_inspection', 'net_app', 'pw',
                                     'root', 'secret', client_host="localhost'; DROP TABLE x; --")


class DatabaseReadinessTests(SimpleTestCase):
    """探测不能把部署挂在一个不可达的数据库上；SQLite 不探测。"""

    def test_unreachable_database_and_sqlite_are_reported_not_ready(self):
        class _Error(Exception):
            pass

        def refuse(**options):
            raise _Error('unreachable')

        driver = SimpleNamespace(connect=refuse, Error=_Error)
        with patch.dict(sys.modules, {'MySQLdb': driver, 'psycopg': driver}):
            self.assertFalse(setup.database_ready('127.0.0.1', '5432', 'net', 'u', 'pw',
                                                  engine='postgresql'))
            self.assertFalse(setup.database_ready('127.0.0.1', '3306', 'net', 'u', 'pw',
                                                  engine='mysql'))
        self.assertFalse(setup.database_ready('', '', 'db.sqlite3', '', '', engine='sqlite'))


class _PgCursor:
    """按语句前缀回答存在性查询，其余 DDL/DCL 记录下来供断言。"""

    def __init__(self, role_exists=False, owner=None):
        self.role_exists, self.owner = role_exists, owner
        self.statements, self._rows = [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

    def cursor(self):
        return self

    def execute(self, statement, params=None):
        text = statement if isinstance(statement, str) else statement.as_string(None)
        if text.startswith('SELECT 1 FROM pg_roles'):
            self._rows = [(1,)] if self.role_exists else []
        elif text.startswith('SELECT pg_get_userbyid'):
            self._rows = [(self.owner,)] if self.owner else []
        else:
            self.statements.append(text)
            self._rows = []

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None


def run_postgres_provisioning(role_exists=False, owner=None):
    """跑一遍 PG 建库，返回两条假连接上实际执行的 SQL 和部署输出。"""
    admin = _PgCursor(role_exists=role_exists, owner=owner)
    application = _PgCursor()
    connections = {'postgres': admin, 'net_deploy': application}
    output = io.StringIO()
    error = None
    with patch('psycopg.connect', side_effect=lambda **options: connections[options['dbname']]), \
            contextlib.redirect_stdout(output):
        try:
            setup.provision_database('127.0.0.1', '5432', 'net_deploy', 'net_deploy', 'p"w',
                                     'postgres', 'secret', engine='postgresql')
        except ValueError as exc:
            error = exc
    return admin, application, output.getvalue(), error


class PostgreSQLProvisioningTests(SimpleTestCase):
    """PostgreSQL 建库/授权跟 MySQL 走同一入口，SQL 与幂等语义是 PG 自己的。"""

    def test_creates_role_database_and_grants(self):
        admin, application, output, error = run_postgres_provisioning()
        statements = '\n'.join(admin.statements)
        self.assertIsNone(error)
        self.assertIn('CREATE ROLE "net_deploy" WITH LOGIN PASSWORD', statements)
        self.assertIn('CREATE DATABASE "net_deploy" OWNER "net_deploy"', statements)
        # 排序规则跟 docs/database.md 的 C 一致，中文名和 DN 的大小写顺序才跟 MariaDB 对得上。
        self.assertIn("TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C'", statements)
        self.assertIn('GRANT ALL ON SCHEMA public TO "net_deploy"',
                      '\n'.join(application.statements))
        # 工具语句不接受绑定参数，漏引用会在真库上报 $1 语法错误。
        self.assertNotIn('%s', statements)
        self.assertNotIn('secret', output)

    def test_database_owned_by_another_account_stops_before_changing_anything(self):
        admin, application, _output, error = run_postgres_provisioning(owner='postgres')
        self.assertIn("owned by 'postgres'", str(error))
        self.assertEqual(admin.statements, [])
        self.assertEqual(application.statements, [])

    def test_unsafe_identifiers_are_rejected_before_connecting(self):
        with patch('psycopg.connect', side_effect=AssertionError('unreachable')), \
                self.assertRaises(ValueError):
            setup.provision_database('127.0.0.1', '5432', 'net"deploy', 'net_deploy', 'pw',
                                     'postgres', 'secret', engine='postgresql')


class WorkerLivenessTests(SimpleTestCase):
    """探活必须能看出 Worker 停了。"""

    def test_a_free_role_lock_means_the_worker_is_down(self):
        with TemporaryDirectory() as directory, self.assertRaisesRegex(ValueError, 'Worker'):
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


class DeploymentSetupTests(TestCase):
    # TestCase 而非 SimpleTestCase：prepare 用例要直连隔离库做断言。
    def test_existing_configuration_is_never_regenerated(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_bytes(b'keep-existing-keys-and-database')
            setup.configure(path, interactive=False)
            self.assertEqual(path.read_bytes(), b'keep-existing-keys-and-database')

    def test_new_configuration_quotes_password_and_uses_unique_stable_keys(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True), \
                patch.object(setup, 'ROOT', Path(directory)):
            path = Path(directory) / '.env'
            password = "literal'\\${NEVER_EXPAND}password"
            with patch('builtins.input', return_value=''), \
                    patch('getpass.getpass', return_value=password):
                setup.configure(path)
            setup.load_config(path)
            self.assertEqual(os.environ['DB_PASSWORD'], password)
            self.assertEqual(os.environ['DB_ENGINE'], 'postgresql')
            # 全默认必须同时给出 PG 的端口；只对引擎会让 3306 混进来还全绿。
            self.assertEqual(os.environ['DB_PORT'], '5432')
            self.assertEqual(len({os.environ[key] for key in setup.KEYS}), 3)
            original = path.read_bytes()
            setup.configure(path)
            self.assertEqual(path.read_bytes(), original)

    def test_unsupported_engine_is_rejected_before_writing_the_environment(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch('builtins.input', return_value='sqlite'), \
                    self.assertRaisesRegex(ValueError, 'DB_ENGINE must be one of'):
                setup.configure(root / '.env')
            self.assertFalse((root / '.env').exists())

    def test_invalid_newline_does_not_leave_partial_environment(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            with patch('builtins.input', return_value=''), \
                    patch('getpass.getpass', return_value='invalid\npassword'), \
                    self.assertRaises(ValueError):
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
                os.environ.update(DB_ENGINE='mysql', DB_PASSWORD='wrong-database-secret',
                                  NET_ENV_FILE='absent')
                setup.load_config(path)
                self.assertEqual(os.environ['DB_ENGINE'], 'sqlite')
                self.assertNotIn('DB_PASSWORD', os.environ)
                self.assertEqual(os.environ['NET_ENV_FILE'], str(path))

    def test_refuses_implicit_database_debug_placeholder_and_missing_keys(self):
        for overrides in ({'DB_ENGINE': ''}, {'DJANGO_DEBUG': 'true'},
                          {'DJANGO_SECRET_KEY': 'replace-with-secret'},
                          {setup.KEYS[0]: ''}, {'DJANGO_SQLITE_PATH': ''}):
            with self.subTest(overrides=overrides), TemporaryDirectory() as directory, \
                    patch.dict(os.environ, clear=True):
                root = Path(directory)
                path = configuration(root, **overrides)
                with patch.object(setup, 'ROOT', root), self.assertRaises(ValueError):
                    setup.load_config(path)

    def test_busy_port_is_rejected_without_starting_a_server(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True), \
                socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            root = Path(directory)
            path = configuration(root, WEB_LISTEN=f'127.0.0.1:{sock.getsockname()[1]}')
            with patch.object(setup, 'ROOT', root), self.assertRaisesRegex(ValueError, 'occupied'):
                setup.preflight(path)

    def test_role_lock_blocks_duplicates_and_releases_after_failure(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'worker.lock'
            with role_lock(path), self.assertRaises(RuntimeError), role_lock(path):
                self.fail('Duplicate process was allowed')
            with role_lock(path):
                pass

    def test_invalid_environment_is_rejected_without_echoing_its_content(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / '.env'
            path.write_text("DB_PASSWORD='private-fixture-value", encoding='utf-8')
            with self.assertRaises(ValueError) as error:
                setup.load_config(path)
            self.assertIn('syntax', str(error.exception))
            self.assertNotIn('private-fixture-value', str(error.exception))

    def test_prepare_migrates_only_fixture_database_and_preserves_existing_records(self):
        with TemporaryDirectory() as directory, isolated_database() as name:
            root = Path(directory)
            # setup.load_config 读 .env 并清掉环境里的 DB_*，引擎、库名和凭证都得写进文件本身。
            env_path = configuration(root, **{**credentials(), 'DB_NAME': name})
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
            result = subprocess.run(command, cwd=settings.BASE_DIR, env=env,
                                    capture_output=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            database = connect(name)
            try:
                for table in ('net_people', 'net_network_device', 'net_taskrun'):
                    self.assertEqual(scalars(database, 'SELECT count(*) FROM ' + table), [0])
                with database.cursor() as cursor:
                    # MariaDB 的 tinyint(1) 接受 1，PostgreSQL 的 boolean 只接受 TRUE。
                    flag = 'TRUE' if database.vendor == 'postgresql' else '1'
                    cursor.execute(
                        'INSERT INTO auth_user (password,is_superuser,username,'
                        'first_name,last_name,email,is_staff,is_active,date_joined)'
                        ' VALUES (%s,' + flag + ',%s,%s,%s,%s,' + flag + ',' + flag + ',now())',
                        ['!fixture', 'fixture', '', '', ''])
            finally:
                database.close()
            original = env_path.read_bytes()
            result = subprocess.run(command, cwd=settings.BASE_DIR, env=env,
                                    capture_output=True, timeout=600)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertEqual(env_path.read_bytes(), original)
            self.assertTrue((root / 'staticfiles/app/css/foundation.css').is_file())
            self.assertFalse((root / 'staticfiles/app/css/style.css').exists())
            database = connect(name)
            try:
                self.assertEqual(
                    scalars(database, 'SELECT username FROM auth_user'), ['fixture'])
            finally:
                database.close()
