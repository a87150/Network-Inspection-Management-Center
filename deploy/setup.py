"""Shared production deployment preparation. Never seeds or resets a database."""
import argparse
import base64
import getpass
import os
from pathlib import Path
import re
import secrets
import socket
import sys

ROOT = Path(__file__).resolve().parent.parent
KEYS = ('DOMAIN_OPERATION_ENCRYPTION_KEY', 'PC_LOG_SOURCE_ENCRYPTION_KEY', 'DEVICE_BACKUP_ENCRYPTION_KEY')
# 和 net/settings.py 的 DB_ENGINE 分支保持一致；漏了 postgresql 会让一键部署
# 选了 PostgreSQL 却被自己挡下来。
SUPPORTED_ENGINES = {'mysql', 'sqlite', 'postgresql'}

# 交互配置的默认值按后端取。主机提示和默认端口都必须跟 net/settings.py 的分支
# 一致：后端已是 postgresql 却还提示 MySQL、默认 3306，一路回车会写出
# DB_ENGINE='postgresql' + DB_PORT='3306' 这种 prepare 阶段必然连不上的配置。
DATABASE_DEFAULTS = {
    'postgresql': ('PostgreSQL', 5432),
    'mysql': ('MySQL/MariaDB', 3306),
}


# 探测连接的超时。准备阶段只是回答「这个库和账号现在能不能用」，
# 不该因为数据库不可达把一键部署挂在这里等上几分钟。
DATABASE_PROBE_TIMEOUT_SECONDS = 3


def database_vendor(engine):
    """把 settings 的 ENGINE（django.db.backends.postgresql）或 DB_ENGINE 归一成厂商名。"""
    return (engine or '').strip().lower().rsplit('.', 1)[-1]


def database_ready(host, port, name, user, password, engine='mysql'):
    """True when that database and user already work, so nothing needs creating.

    engine 接受 settings.DATABASES['default']['ENGINE'] 或 DB_ENGINE 的值；MySQL
    沿用原来的 MySQLdb 探测，PostgreSQL 走 psycopg，其它后端一律返回 False。
    """
    vendor = database_vendor(engine)
    if vendor == 'postgresql':
        import psycopg
        try:
            connection = psycopg.connect(host=host, port=int(port), dbname=name, user=user,
                                         password=password,
                                         connect_timeout=DATABASE_PROBE_TIMEOUT_SECONDS)
        except psycopg.Error:
            return False
    elif vendor == 'mysql':
        import MySQLdb
        try:
            connection = MySQLdb.connect(host=host, port=int(port), user=user,
                                         passwd=password, db=name, charset='utf8mb4')
        except MySQLdb.Error:
            return False
    else:
        return False
    connection.close()
    return True


# 应用账号的来源主机：localhost、地址，或带 % 的前缀（10.0.12.%）。这条字符串
# 会拼进 CREATE USER / GRANT，所以字符集必须白名单，不能直接信输入。
CLIENT_HOST_PATTERN = re.compile(r'[A-Za-z0-9._%:-]{1,255}')
# 库名/角色名会拼进 DDL，同样只收白名单，不能直接信输入。
IDENTIFIER_PATTERN = re.compile(r'[A-Za-z0-9_$-]{1,64}')


def _validated_identifier(kind, value):
    if not IDENTIFIER_PATTERN.fullmatch(value or ''):
        raise ValueError(f'Unsafe {kind}: use letters, digits, underscore, hyphen or $ only.')
    return value


def provision_database(host, port, name, user, password, admin_user, admin_password,
                       client_host='localhost', engine='mysql'):
    """Create the database and a least-privilege application user; the admin password is never stored.

    MySQL 的建号是 CREATE USER user@host，PostgreSQL 是 CREATE ROLE + 库级授权，两套
    方言没有一条能共用的 SQL，所以按 vendor 分派到各自的实现，不拼「一份模板两种后端」。
    PostgreSQL 不读 client_host：来源主机由 pg_hba.conf 决定，没有 MySQL 的 user@host 概念。
    """
    vendor = database_vendor(engine)
    if vendor == 'postgresql':
        return _provision_postgresql(host, port, name, user, password, admin_user, admin_password)
    if vendor != 'mysql':
        raise ValueError(f'Automatic database creation is not available for {vendor!r}; '
                         'create the database and user manually, then rerun prepare.')
    return _provision_mysql(host, port, name, user, password, admin_user, admin_password, client_host)


def _provision_mysql(host, port, name, user, password, admin_user, admin_password, client_host):
    """MySQL/MariaDB 路径。

    client_host 是数据库端看到的来源主机。默认 localhost：configure() 默认
    DB_HOST=127.0.0.1，Web 与数据库同机，这也是这套部署的默认形态。数据库在
    另一台机器时必须给出应用服务器的地址或网段（10.0.12.%），不要退化成 %
    ——% 等于允许任意主机直连，绕过反向代理、审计和网段限制。
    """
    name = _validated_identifier('database name', name)
    user = _validated_identifier('database user', user)
    if not CLIENT_HOST_PATTERN.fullmatch(client_host or ''):
        raise ValueError('Unsafe database client host: use localhost, an address, or a prefix such as 10.0.12.%.')
    if client_host == '%':
        print('WARNING: granting the application user access from any host (%). '
              'Prefer the application server address or subnet prefix.')
    import MySQLdb
    connection = MySQLdb.connect(host=host, port=int(port), user=admin_user,
                                 passwd=admin_password, charset='utf8mb4')
    try:
        cursor = connection.cursor()
        cursor.execute(f'CREATE DATABASE IF NOT EXISTS `{name}` '
                       'CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        # 这两条带参数，MySQLdb 会做 % 格式化，所以主机里的 % 要先写成 %%。
        parameterised_host = client_host.replace('%', '%%')
        cursor.execute(f"CREATE USER IF NOT EXISTS `{user}`@'{parameterised_host}' "
                       'IDENTIFIED BY %s', [password])
        cursor.execute(f"ALTER USER `{user}`@'{parameterised_host}' IDENTIFIED BY %s", [password])
        # docstring 说的是 least-privilege，这里就得真是：Django 只需要这张库里的
        # 增删改查，不需要 GRANT/CREATE USER/TRIGGER 这类能改写审计或持久化的权限。
        # DROP 保留：prepare() 用同一个账号跑 migrate，而迁移里有 DeleteModel 和
        # 原生 DROP TABLE（0077/0078）。想再去掉它，得先拆出一个独立的迁移账号。
        cursor.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, "
            f"REFERENCES ON `{name}`.* TO `{user}`@'{client_host}'")
        cursor.execute('FLUSH PRIVILEGES')
    finally:
        connection.close()
    print(f"Created database {name!r} and user {user!r} from {client_host!r} on {host}:{port} "
          'with rights on that database only.')


# PostgreSQL 的 CREATE ROLE / CREATE DATABASE 是工具语句：psycopg 的绑定参数在这里会
# 原样发成 $1，服务端直接语法错误，所以用 psycopg.sql 在客户端把标识符和字面量引好。
# 密码走 Literal，不做字符串拼接。
def _postgres_connect(host, port, dbname, user, password, account):
    import psycopg
    try:
        return psycopg.connect(host=host, port=int(port), dbname=dbname, user=user,
                               password=password, autocommit=True,
                               connect_timeout=DATABASE_PROBE_TIMEOUT_SECONDS)
    except psycopg.OperationalError as exc:
        raise ValueError(
            f'Cannot connect to PostgreSQL at {host}:{port} as the {account} account {user!r}. '
            'Start the service, check the password, and confirm pg_hba.conf accepts this client. '
            f'No changes were made. ({exc})') from exc


def _postgres_role(connection, user, password):
    """角色存在就重设密码并保证能登录，不存在才创建；重跑不会报「已存在」。"""
    import psycopg
    from psycopg import sql
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1 FROM pg_roles WHERE rolname = %s', (user,))
        exists = cursor.fetchone() is not None
        try:
            try:
                cursor.execute(sql.SQL('{} ROLE {} WITH LOGIN PASSWORD {}').format(
                    sql.SQL('ALTER' if exists else 'CREATE'), sql.Identifier(user),
                    sql.Literal(password)))
            except psycopg.errors.DuplicateObject:
                # 并发建同一个角色：对方刚建好，改成重设密码。
                cursor.execute(sql.SQL('ALTER ROLE {} WITH LOGIN PASSWORD {}').format(
                    sql.Identifier(user), sql.Literal(password)))
        except psycopg.errors.InsufficientPrivilege as exc:
            raise ValueError(
                f'The PostgreSQL admin account cannot create or alter role {user!r} '
                f'(SQLSTATE {getattr(exc, "sqlstate", "42501")}). Use a superuser (postgres) '
                'or grant CREATEROLE to the admin account.') from exc


def _postgres_database_owner(connection, name):
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s',
                       (name,))
        row = cursor.fetchone()
    return row[0] if row else None


def _postgres_create_database(connection, name, owner):
    """建库参数与 docs/database.md 对齐：UTF8 + C 排序规则，中文名的先后跟 MariaDB 一致。"""
    import psycopg
    from psycopg import sql
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL(
                'CREATE DATABASE {} OWNER {} ENCODING {} TEMPLATE template0 '
                'LC_COLLATE {} LC_CTYPE {}').format(
                    sql.Identifier(name), sql.Identifier(owner), sql.Literal('UTF8'),
                    sql.Literal('C'), sql.Literal('C')))
    except psycopg.errors.DuplicateDatabase:
        # 并发建库：调用方会重新读 owner，按「已存在」处理。
        return
    except psycopg.errors.InsufficientPrivilege as exc:
        raise ValueError(
            f'The PostgreSQL admin account cannot create database {name!r} '
            f'(SQLSTATE {getattr(exc, "sqlstate", "42501")}). Use a superuser (postgres) or '
            'grant CREATEDB to the admin account; rerunning is safe.') from exc


def _postgres_grant(host, port, name, user, password):
    """用应用账号连回目标库授权：库 owner 是它，所以管理员不需要在库内再有一份权限。"""
    import psycopg
    from psycopg import sql
    connection = _postgres_connect(host, port, name, user, password, 'application')
    try:
        with connection.cursor() as cursor:
            try:
                cursor.execute(sql.SQL('GRANT ALL ON DATABASE {} TO {}').format(
                    sql.Identifier(name), sql.Identifier(user)))
                # PG 15 起 public schema 默认不再给普通角色建表权限；少了这条，
                # prepare 的 migrate 会以「permission denied for schema public」停下。
                cursor.execute(sql.SQL('GRANT ALL ON SCHEMA public TO {}').format(
                    sql.Identifier(user)))
            except psycopg.errors.InsufficientPrivilege as exc:
                raise ValueError(
                    f'Database {name!r} is owned by {user!r}, but that account cannot grant on '
                    f'the database or its public schema (SQLSTATE {getattr(exc, "sqlstate", "42501")}). '
                    'Run the two GRANTs manually as a superuser, then rerun prepare.') from exc
    finally:
        connection.close()


def _provision_postgresql(host, port, name, user, password, admin_user, admin_password):
    """PostgreSQL 等价路径：角色、C 排序规则的库、库级与 public schema 授权，可重复执行。"""
    name = _validated_identifier('database name', name)
    user = _validated_identifier('database user', user)
    connection = _postgres_connect(host, port, 'postgres', admin_user, admin_password, 'admin')
    try:
        owner = _postgres_database_owner(connection, name)
        if owner is not None and owner != user:
            # 先查 owner 再动角色：要停时，这个库和应用账号一个字节都还没改。
            raise ValueError(
                f'Database {name!r} already exists but is owned by {owner!r}, not {user!r}. '
                f'Rerun as {owner!r} and execute ALTER DATABASE "{name}" OWNER TO "{user}", '
                'or choose another DB_NAME. Nothing was changed.')
        _postgres_role(connection, user, password)
        created = owner is None
        if created:
            _postgres_create_database(connection, name, user)
            created = _postgres_database_owner(connection, name) == user
    finally:
        connection.close()
    _postgres_grant(host, port, name, user, password)
    print(f"{'Created' if created else 'Reusing'} PostgreSQL database {name!r} owned by "
          f"{user!r} on {host}:{port}; granted that database and its public schema to the role.")


def configure(path, *, interactive=True):
    if path.exists():
        print(f'Using existing configuration: {path}')
        return
    if not interactive:
        raise ValueError('Configuration is missing. Run interactively once or provide --env-file.')
    def ask(label, default):
        return input(f'{label} [{default}]: ').strip() or default
    # 先定后端，后面的提示和默认值才跟着变；SQLite 需要显式 DJANGO_SQLITE_PATH，
    # 不在这条交互流程里。
    engine = ask('Database engine (' + ' or '.join(DATABASE_DEFAULTS) + ')', 'postgresql')
    vendor = database_vendor(engine)
    if vendor not in DATABASE_DEFAULTS:
        raise ValueError('DB_ENGINE must be one of: ' + ', '.join(DATABASE_DEFAULTS) + '.')
    label, default_port = DATABASE_DEFAULTS[vendor]
    hosts = ask('Allowed website host/IP (comma separated, no http:// or port)', f'{socket.gethostname()},127.0.0.1,localhost')
    db_host = ask(f'{label} host', '127.0.0.1')
    db_port = ask(f'{label} port', str(default_port))
    db_name = ask('Database name', 'net_inspection')
    db_user = ask('Application database user', 'net_inspection')
    db_password = getpass.getpass('Application database password (hidden): ')
    if not db_password:
        raise ValueError('Database password cannot be empty. No configuration was written.')
    values = {
        'DJANGO_SECRET_KEY': secrets.token_urlsafe(64), 'DJANGO_DEBUG': 'false',
        'DJANGO_ALLOWED_HOSTS': hosts, 'DB_ENGINE': vendor,
        'DB_HOST': db_host, 'DB_PORT': db_port, 'DB_NAME': db_name,
        'DB_USER': db_user, 'DB_PASSWORD': db_password,
        'NET_PAGE_CACHE_ENABLED': 'false', 'NET_TRUST_PROXY_HEADERS': 'false',
        'WEB_LISTEN': ask('Web listen address', '0.0.0.0:8000'), 'WEB_THREADS': '4',
        'WORKER_THREADS': '4', 'WORKER_POLL_SECONDS': '5', 'WORKER_LEASE_SECONDS': '60',
        'DJANGO_STATIC_ROOT': str(ROOT / 'runtime' / 'deployment' / 'staticfiles'),
        **{key: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode() for key in KEYS},
    }
    lines = []
    for key, value in values.items():
        value = str(value).replace('\\', '\\\\').replace("'", "\\'")
        if '\n' in value or '\r' in value or '\x00' in value:
            raise ValueError(f'Unsupported newline in {key}')
        lines.append(f"{key}='{value}'\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive create preserves an existing environment even if two installers race.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.writelines(lines)
    print(f'Created protected configuration: {path}; back it up with the database.')


def load_config(path):
    if not path.is_file():
        raise ValueError(f'Configuration not found: {path}')
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream
    with path.open(encoding='utf-8-sig') as stream:
        for binding in parse_stream(stream):
            if binding.error:
                raise ValueError(f'Invalid environment syntax near line {binding.original.line}; values were not printed.')
    values = dotenv_values(path, interpolate=False, encoding='utf-8-sig')
    if not values.get('DB_ENGINE'):
        raise ValueError('Set DB_ENGINE explicitly; refusing an implicit SQLite fallback.')
    if values['DB_ENGINE'].lower() not in SUPPORTED_ENGINES:
        raise ValueError('DB_ENGINE must be one of: ' + ', '.join(sorted(SUPPORTED_ENGINES)) + '.')
    # Service/maintenance commands use the selected file, not the invoking shell database.
    for name in list(os.environ):
        if name.startswith(('DB_', 'DJANGO_', 'NET_', 'DOMAIN_OPERATION_ENCRYPTION_KEY',
                            'PC_LOG_SOURCE_ENCRYPTION_KEY', 'DEVICE_BACKUP_', 'WEB_', 'WORKER_')):
            os.environ.pop(name, None)
    os.environ.update({key: value for key, value in values.items() if value is not None})
    os.environ['NET_ENV_FILE'] = str(path)
    os.environ['DJANGO_SETTINGS_MODULE'] = 'net.settings'
    from net.infrastructure.environment import load_environment
    load_environment()
    if os.environ.get('DJANGO_DEBUG', '').lower() not in {'false', '0', 'no'}:
        raise ValueError('Production deployment requires DJANGO_DEBUG=false in the environment file.')
    secret = os.environ.get('DJANGO_SECRET_KEY', '')
    if len(secret) < 32 or any(word in secret.lower() for word in ('change-me', 'change_me', 'replace-with', 'django-insecure', 'demo-only')):
        raise ValueError('Configure a stable, non-placeholder DJANGO_SECRET_KEY (32+ characters).')
    from cryptography.fernet import Fernet
    for name in KEYS:
        try:
            Fernet(os.environ.get(name, '').encode('ascii'))
        except (ValueError, UnicodeError):
            raise ValueError(f'{name} is missing/invalid. Restore the existing key; do not regenerate keys for existing data.') from None
    hosts = os.environ.get('DJANGO_ALLOWED_HOSTS', '').split(',')
    if not any(host.strip() for host in hosts) or any(host.strip() == '*' or '://' in host or '/' in host for host in hosts):
        raise ValueError('DJANGO_ALLOWED_HOSTS must contain explicit hostnames/IPs, without schemes, paths or wildcard *.')
    if values['DB_ENGINE'].lower() in {'mysql', 'postgresql'} and not all(
            os.environ.get(key) for key in ('DB_HOST', 'DB_NAME', 'DB_USER', 'DB_PASSWORD')):
        raise ValueError('Configure DB_HOST, DB_NAME, DB_USER and DB_PASSWORD (or a service-accessible keyring).')
    if values['DB_ENGINE'].lower() == 'sqlite':
        sqlite_path = os.environ.get('DJANGO_SQLITE_PATH', '')
        if not sqlite_path:
            raise ValueError('SQLite deployment requires an explicit DJANGO_SQLITE_PATH; refusing to select another database implicitly.')
        sqlite_path = Path(sqlite_path)
        os.environ['DJANGO_SQLITE_PATH'] = str(sqlite_path if sqlite_path.is_absolute() else ROOT / sqlite_path)
    listen_address()
    for key, default, minimum, maximum in (
        ('WEB_THREADS', 4, 1, 64), ('WORKER_THREADS', 4, 1, 64),
        ('WORKER_POLL_SECONDS', 5, 1, 3600), ('WORKER_LEASE_SECONDS', 60, 10, 86400),
    ):
        number = int(os.environ.get(key, default))
        if not minimum <= number <= maximum:
            raise ValueError(f'{key} must be between {minimum} and {maximum}.')
    runtime = ROOT / 'runtime' / 'deployment'
    (runtime / 'logs').mkdir(parents=True, exist_ok=True)
    return runtime


def listen_address():
    value = os.environ.get('WEB_LISTEN', '0.0.0.0:8000')
    host, separator, port = value.rpartition(':')
    if not separator or not host or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError('WEB_LISTEN must be host:port, for example 0.0.0.0:8000.')
    return host.strip('[]'), int(port)


def preflight(path):
    load_config(path)
    host, port = listen_address()
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            raise ValueError(f'Web port {port} is occupied/unavailable. Stop the existing deployment first.') from None
    print(f'Configuration and listen port validated; environment: {path}')


def _database_admin_credentials(vendor):
    """管理员账号只用一次、不落盘；PostgreSQL 默认 postgres，MySQL 默认 root。"""
    if vendor == 'postgresql':
        admin_user = input(
            'PostgreSQL admin account (used once, never stored) [postgres]: ').strip() or 'postgres'
        admin_password = getpass.getpass('PostgreSQL admin password (hidden, never stored): ')
        # 来源主机由 pg_hba.conf 决定；PostgreSQL 没有 MySQL 的 user@host 概念。
        return admin_user, admin_password, 'localhost'
    admin_user = input('Database admin account (used once, never stored) [root]: ').strip() or 'root'
    admin_password = getpass.getpass('Database admin password (hidden, never stored): ')
    # 空回车保留 localhost：数据库与 Web 同机时不给自己留下 % 的入口。
    client_host = input(
        'Host the application connects from, as the database sees it '
        '[localhost]: ').strip() or 'localhost'
    return admin_user, admin_password, client_host


def ensure_database_interactively(database):
    """Offer to create the configured database and application user. True once it is reachable."""
    vendor = database_vendor(database['ENGINE'])
    if vendor not in {'mysql', 'postgresql'}:
        return False
    default_port = DATABASE_DEFAULTS[vendor][1]
    host, port = database['HOST'] or '127.0.0.1', int(database['PORT'] or default_port)
    name, user, password = database['NAME'], database['USER'], database['PASSWORD']
    if database_ready(host, port, name, user, password, engine=vendor):
        print(f"Using the existing database {name!r} and user {user!r}.")
        return True
    print(f"Database {name!r} or user {user!r} is not usable yet.")
    if input(f"Create database {name!r} and user {user!r} now? [Y/n]: ").strip().lower() in ('n', 'no'):
        return False
    admin_user, admin_password, client_host = _database_admin_credentials(vendor)
    provision_database(host, port, name, user, password, admin_user, admin_password,
                       client_host=client_host, engine=vendor)
    return True


def prepare(path, *, interactive=True):
    load_config(path)
    import django
    django.setup()
    from django.conf import settings
    from django.db import connection
    from django.core.management import call_command
    database = settings.DATABASES['default']
    print(f'Database: {database["ENGINE"]} / {database.get("HOST", "")} / {database["NAME"]}')
    try:
        connection.ensure_connection()
    except Exception:
        if interactive and ensure_database_interactively(database):
            connection.ensure_connection()
        else:
            hint = (' PostgreSQL：交互式 prepare 会代为建库建号，这里失败说明建库后仍连不上，'
                    '检查 pg_hba.conf、角色的 LOGIN 与密码。'
                    if database_vendor(database['ENGINE']) == 'postgresql' else '')
            raise ValueError('Database connection failed. Verify the database exists, credentials, '
                             'network and service-account access; no reset was attempted.' + hint) from None
    call_command('check')
    # settings 的 statement_timeout 豁免只认 manage.py 的子命令；prepare 走的是
    # call_command('migrate')，argv[1] 是 'prepare'，请求级 30 秒上限还在。0095 要建
    # 51 个 GIN 索引，真实数据量下单个 CREATE INDEX 没有 30 秒能保证的上限，被
    # QueryCanceled 57014 取消会让整个迁移事务回滚。迁移里的 DDL 不受请求级上限约束。
    if database_vendor(database['ENGINE']) == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SET statement_timeout = 0')
    call_command('migrate', interactive=False)
    # 默认设备模板是业务必需配置而非演示数据；命令幂等，同范围的既有模板保持人工修改。
    call_command('create_network_templates', verbosity=0)
    call_command('collectstatic', interactive=False, verbosity=0)
    from django.contrib.auth import get_user_model
    admins = get_user_model().objects.filter(is_superuser=True, is_active=True).only('password')
    if not any(admin.has_usable_password() for admin in admins.iterator()):
        if not interactive:
            raise ValueError('No active administrator. Rerun interactively to create one; services have not been started.')
        print('Create the initial website administrator (not the database user):')
        call_command('createsuperuser', interactive=True)
    print('Database, default device templates, static files and administrator ready. No demonstration data was loaded.')


def require_running_worker(runtime):
    """Raise when no process holds the Worker role lock.

    Web 与 Worker 是两个进程，登录页和静态文件都不碰它们之间的协作：
    Worker 挂了探活仍然 200。角色锁是唯一不需要新表、也不需要 Worker 写心跳
    就能证明「那个进程还活着」的信号（deploy/service.py 用同一个路径）。
    """
    from deploy.service import role_lock
    path = runtime / 'worker.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('a+b'):
            pass
    except OSError as exc:
        # 打不开就不能断言「在跑」：权限问题要报出来，不能被当成 Worker 活着。
        raise ValueError(f'Cannot inspect the worker role lock {path}: {exc}') from None
    try:
        with role_lock(path):
            pass
    except RuntimeError:
        return
    raise ValueError('Worker process is not running; start the worker role and probe again.')


def probe(path):
    load_config(path)
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    import time
    host, port = listen_address()
    host = '127.0.0.1' if host == '0.0.0.0' else '::1' if host == '::' else host
    address = f'[{host}]' if ':' in host else host
    runtime = ROOT / 'runtime' / 'deployment'
    allowed = next(v.strip().lstrip('.') for v in os.environ['DJANGO_ALLOWED_HOSTS'].split(',') if v.strip())

    def fetch(route):
        try:
            with urlopen(Request(f'http://{address}:{port}{route}',
                                 headers={'Host': allowed}), timeout=2) as response:
                return response.status, response.read(4096)
        except HTTPError as error:
            return error.code, error.read()

    # 就绪端点查数据库，静态文件证明确实是这台 Web 在服务；
    # 两者都不入队、不执行任务。
    routes = (('/healthz/', 'readiness'), ('/static/app/css/foundation.css', 'static file'))
    for attempt in range(30):
        try:
            for route, label in routes:
                status, body = fetch(route)
                if status != 200:
                    raise OSError(f'{label} check returned HTTP {status}: '
                                  + body.decode('utf-8', 'replace')[:200])
            print(f'Web readiness (database) and static HTTP checks passed on port {port}.')
            break
        except (OSError, ValueError) as exc:
            if attempt == 29:
                raise ValueError(f'Web health check failed ({exc}); inspect runtime/deployment/logs '
                                 'and the configured service account.') from None
            time.sleep(1)
    # Worker 是本地进程，一次判定即可；停掉它就立刻失败并说明原因。
    require_running_worker(runtime)
    print('Worker process check passed: the worker role lock is held.')


def processes():
    """Linux read-only check: do not alter unrelated processes."""
    if sys.platform != 'linux':
        return
    for directory in Path('/proc').iterdir():
        if not directory.name.isdecimal() or int(directory.name) == os.getpid():
            continue
        try:
            command = (directory / 'cmdline').read_bytes().decode(errors='replace').split('\0')
            cwd = (directory / 'cwd').resolve()
        except (OSError, PermissionError):
            continue
        if not any(part in {'deploy.demo', 'deploy.service', 'run_task_worker', 'waitress', 'runserver'} for part in command):
            continue
        if cwd == ROOT or any(str(ROOT) in part for part in command):
            raise ValueError(f'Existing project process PID {directory.name}; stop its original launcher before deploying.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['configure', 'preflight', 'prepare', 'probe', 'processes'])
    parser.add_argument('--env-file', type=Path, default=ROOT / '.env')
    parser.add_argument('--non-interactive', action='store_true')
    args = parser.parse_args()
    os.chdir(ROOT)
    try:
        if args.action == 'processes':
            processes()
        elif args.action in {'configure', 'prepare'}:
            globals()[args.action](args.env_file.resolve(), interactive=not args.non_interactive)
        else:
            globals()[args.action](args.env_file.resolve())
    except (ValueError, OSError) as exc:
        print(f'Deployment stopped: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
