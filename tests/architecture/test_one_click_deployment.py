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
import psycopg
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


class _PostgresConnection:
    """模拟一条 psycopg 连接兼游标：按语句前缀回答存在性查询，记录其余 DDL/DCL。

    记录的是 psycopg.sql 组合后的最终 SQL（as_string(None)），所以断言能直接看出
    标识符和密码字面量长什么样，也能抓到漏引用的 %s。
    """

    def __init__(self, role_exists=False, owner=None, deny=None):
        self.role_exists, self.owner, self.deny = role_exists, owner, deny
        self.statements, self._rows = [], []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass

    def execute(self, statement, params=None):
        text = statement if isinstance(statement, str) else statement.as_string(None)
        if self.deny and self.deny in text:
            raise psycopg.errors.InsufficientPrivilege()
        if text.startswith('SELECT 1 FROM pg_roles'):
            self._rows = [(1,)] if self.role_exists else []
        elif text.startswith('SELECT pg_get_userbyid'):
            self._rows = [(self.owner,)] if self.owner else []
        else:
            self.statements.append(text)
            self._rows = []

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None


def run_postgres_provisioning(role_exists=False, owner=None, deny=None):
    """跑一遍 PG 建库，返回两条假连接上实际执行的 SQL 和部署输出。"""
    admin = _PostgresConnection(role_exists=role_exists, owner=owner, deny=deny)
    application = _PostgresConnection()
    connections = {'postgres': admin, 'net_deploy': application}

    def connect(**options):
        return connections[options['dbname']]

    output = io.StringIO()
    error = None
    with patch('psycopg.connect', side_effect=connect), contextlib.redirect_stdout(output):
        try:
            setup.provision_database('127.0.0.1', '5432', 'net_deploy', 'net_deploy', 'p"w',
                                     'postgres', 'secret', engine='postgresql')
        except ValueError as exc:
            error = exc
    return SimpleNamespace(admin=admin, application=application, output=output.getvalue(),
                           error=error)


class PostgreSQLProvisioningTests(SimpleTestCase):
    """PostgreSQL 建库/授权跟 MySQL 走同一入口，但 SQL 与幂等语义是 PG 自己的。"""

    def test_postgresql_creates_role_c_database_and_grants(self):
        result = run_postgres_provisioning()
        admin = '\n'.join(result.admin.statements)
        application = '\n'.join(result.application.statements)

        self.assertIsNone(result.error)
        self.assertIn('CREATE ROLE "net_deploy" WITH LOGIN PASSWORD', admin)
        self.assertIn('CREATE DATABASE "net_deploy" OWNER "net_deploy"', admin)
        # 排序规则跟 docs/database.md 的 C 一致，中文名和 DN 的大小写顺序才跟 MariaDB 对得上。
        self.assertIn("TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C'", admin)
        self.assertIn('GRANT ALL ON DATABASE "net_deploy" TO "net_deploy"', application)
        # PG 15+ 少了这条，prepare 的 migrate 会以 cannot create in schema public 停下。
        self.assertIn('GRANT ALL ON SCHEMA public TO "net_deploy"', application)
        # 工具语句不接受绑定参数：漏引用会在真库上报 $1 语法错误。
        self.assertNotIn('%s', admin + application)
        self.assertNotIn('secret', result.output)

    def test_rerun_alters_the_existing_role_without_recreating_the_database(self):
        result = run_postgres_provisioning(role_exists=True, owner='net_deploy')
        admin = '\n'.join(result.admin.statements)

        self.assertIsNone(result.error)
        self.assertIn('ALTER ROLE "net_deploy" WITH LOGIN PASSWORD', admin)
        self.assertNotIn('CREATE DATABASE', admin)
        self.assertIn('Reusing', result.output)

    def test_database_owned_by_another_account_stops_before_changing_anything(self):
        result = run_postgres_provisioning(owner='postgres')

        self.assertIsNotNone(result.error)
        self.assertIn("owned by 'postgres'", str(result.error))
        self.assertIn('ALTER DATABASE "net_deploy" OWNER TO "net_deploy"', str(result.error))
        # owner 不对就先停：角色没建、库没动、应用账号也没连过。
        self.assertEqual(result.admin.statements, [])
        self.assertEqual(result.application.statements, [])

    def test_missing_createrole_privilege_names_the_privilege(self):
        result = run_postgres_provisioning(deny='CREATE ROLE')

        self.assertIsNotNone(result.error)
        self.assertIn('CREATEROLE', str(result.error))

    def test_unsafe_identifiers_are_rejected_before_connecting(self):
        with patch('psycopg.connect', side_effect=AssertionError('unreachable')), \
                self.assertRaises(ValueError):
            setup.provision_database('127.0.0.1', '5432', 'net"deploy', 'net_deploy', 'pw',
                                     'postgres', 'secret', engine='postgresql')

    def test_unreachable_admin_is_reported_with_an_actionable_hint(self):
        with patch('psycopg.connect', side_effect=psycopg.OperationalError('connection refused')), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError) as error:
            setup.provision_database('127.0.0.1', '5433', 'net_deploy', 'net_deploy', 'pw',
                                     'postgres', 'secret', engine='postgresql')

        self.assertIn('pg_hba.conf', str(error.exception))
        self.assertIn('No changes were made', str(error.exception))


class AdminAccountPromptTests(SimpleTestCase):
    """管理员默认值和来源主机提问必须跟着后端切换，不能写死 MySQL。"""

    def run_interactively(self, engine):
        prompts = []

        def fake_input(prompt=''):
            prompts.append(prompt)
            return ''

        with patch('builtins.input', side_effect=fake_input), \
                patch('getpass.getpass', return_value='secret'), \
                patch.object(setup, 'database_ready', return_value=False), \
                patch.object(setup, 'provision_database') as provision, \
                contextlib.redirect_stdout(io.StringIO()):
            usable = setup.ensure_database_interactively({
                'ENGINE': engine, 'HOST': '127.0.0.1', 'PORT': '',
                'NAME': 'net_inspection', 'USER': 'net_app', 'PASSWORD': 'pw'})
        return prompts, provision, usable

    def test_postgresql_asks_for_postgres_and_skips_the_mysql_client_host(self):
        prompts, provision, usable = self.run_interactively('django.db.backends.postgresql')

        self.assertTrue(usable)
        self.assertIn('[postgres]', prompts[1])
        self.assertFalse(any('database sees it' in prompt for prompt in prompts))
        self.assertEqual(provision.call_args.kwargs['engine'], 'postgresql')
        self.assertEqual(provision.call_args.args[5], 'postgres')

    def test_mysql_keeps_root_and_still_asks_for_the_client_host(self):
        prompts, provision, usable = self.run_interactively('django.db.backends.mysql')

        self.assertTrue(usable)
        self.assertIn('[root]', prompts[1])
        self.assertTrue(any('database sees it' in prompt for prompt in prompts))
        self.assertEqual(provision.call_args.kwargs['client_host'], 'localhost')

    def test_sqlite_is_never_provisioned(self):
        prompts, provision, usable = self.run_interactively('django.db.backends.sqlite3')

        self.assertFalse(usable)
        self.assertEqual(prompts, [])
        provision.assert_not_called()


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
            self.assertEqual(os.environ['DB_ENGINE'], 'postgresql')
            # 全默认必须同时给出 PG 的端口；只对引擎会让 3306 混进来还全绿。
            self.assertEqual(os.environ['DB_PORT'], '5432')
            self.assertEqual(len({os.environ[key] for key in setup.KEYS}), 3)
            original = path.read_bytes()
            setup.configure(path)
            self.assertEqual(path.read_bytes(), original)

    def configure_interactively(self, root, engine=''):
        """Record every prompt; only the engine question gets a non-default answer."""
        prompts = []

        def fake_input(prompt=''):
            prompts.append(prompt)
            return engine if 'Database engine' in prompt else ''

        with patch('builtins.input', side_effect=fake_input), \
                patch('getpass.getpass', return_value='secret'):
            setup.configure(root / '.env')
        return prompts

    def test_default_prompts_and_port_follow_postgresql(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
            root = Path(directory)
            with patch.object(setup, 'ROOT', root):
                prompts = self.configure_interactively(root)
                setup.load_config(root / '.env')
            self.assertEqual(os.environ['DB_ENGINE'], 'postgresql')
            self.assertEqual(os.environ['DB_PORT'], '5432')
            self.assertIn('PostgreSQL host [127.0.0.1]: ', prompts)
            self.assertIn('PostgreSQL port [5432]: ', prompts)

    def test_mysql_choice_switches_port_and_prompt_text(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
            root = Path(directory)
            with patch.object(setup, 'ROOT', root):
                prompts = self.configure_interactively(root, 'mysql')
                setup.load_config(root / '.env')
            self.assertEqual(os.environ['DB_ENGINE'], 'mysql')
            self.assertEqual(os.environ['DB_PORT'], '3306')
            self.assertIn('MySQL/MariaDB host [127.0.0.1]: ', prompts)
            self.assertIn('MySQL/MariaDB port [3306]: ', prompts)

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
            self.assertTrue((root / 'staticfiles/app/css/foundation.css').is_file())
            self.assertFalse((root / 'staticfiles/app/css/style.css').exists())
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
