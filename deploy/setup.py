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


def provision_database(host, port, name, user, password, admin_user, admin_password,
                       client_host='localhost'):
    """Create the database and a least-privilege application user; the admin password is never stored.

    client_host 是数据库端看到的来源主机。默认 localhost：configure() 默认
    DB_HOST=127.0.0.1，Web 与数据库同机，这也是这套部署的默认形态。数据库在
    另一台机器时必须给出应用服务器的地址或网段（10.0.12.%），不要退化成 %
    ——% 等于允许任意主机直连，绕过反向代理、审计和网段限制。
    """
    for label, value in (('database name', name), ('database user', user)):
        if not re.fullmatch(r'[A-Za-z0-9_$-]{1,64}', value):
            raise ValueError(f'Unsafe {label}: use letters, digits, underscore, hyphen or $ only.')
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


def configure(path, *, interactive=True):
    if path.exists():
        print(f'Using existing configuration: {path}')
        return
    if not interactive:
        raise ValueError('Configuration is missing. Run interactively once or provide --env-file.')
    def ask(label, default):
        return input(f'{label} [{default}]: ').strip() or default
    hosts = ask('Allowed website host/IP (comma separated, no http:// or port)', f'{socket.gethostname()},127.0.0.1,localhost')
    db_host = ask('MySQL/MariaDB host', '127.0.0.1')
    db_port = ask('Database port', '3306')
    db_name = ask('Database name', 'net_inspection')
    db_user = ask('Application database user', 'net_inspection')
    db_password = getpass.getpass('Application database password (hidden): ')
    if not db_password:
        raise ValueError('Database password cannot be empty. No configuration was written.')
    values = {
        'DJANGO_SECRET_KEY': secrets.token_urlsafe(64), 'DJANGO_DEBUG': 'false',
        'DJANGO_ALLOWED_HOSTS': hosts, 'DB_ENGINE': 'mysql',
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


def ensure_database_interactively(database):
    """Offer to create the configured database and application user. True once it is reachable."""
    vendor = database_vendor(database['ENGINE'])
    if vendor not in {'mysql', 'postgresql'}:
        return False
    default_port = 5432 if vendor == 'postgresql' else 3306
    host, port = database['HOST'] or '127.0.0.1', int(database['PORT'] or default_port)
    name, user, password = database['NAME'], database['USER'], database['PASSWORD']
    if database_ready(host, port, name, user, password, engine=vendor):
        print(f"Using the existing database {name!r} and user {user!r}.")
        return True
    print(f"Database {name!r} or user {user!r} is not usable yet.")
    if vendor == 'postgresql':
        # provision_database 的建库/授权语句是 MySQL 语法（CREATE USER ... IDENTIFIED
        # BY、GRANT ... TO user@host），照抄到 PostgreSQL 会直接语法错误。还没在真
        # PG 上验证过，就先不猜着改；让人手工建库建号再重跑，比部署到一半才炸安全。
        print('PostgreSQL 需要先手工创建数据库和账号（createdb / CREATE ROLE），'
              '本脚本暂不代为建库；建好后重跑 prepare。')
        return False
    if input(f"Create database {name!r} and user {user!r} now? [Y/n]: ").strip().lower() in ('n', 'no'):
        return False
    admin_user = input('Database admin account (used once, never stored) [root]: ').strip() or 'root'
    admin_password = getpass.getpass('Database admin password (hidden, never stored): ')
    # 空回车保留 localhost：数据库与 Web 同机时不给自己留下 % 的入口。
    client_host = input(
        'Host the application connects from, as the database sees it '
        '[localhost]: ').strip() or 'localhost'
    provision_database(host, port, name, user, password, admin_user, admin_password,
                       client_host=client_host)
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
            hint = (' PostgreSQL 需要手工建库和账号；prepare 不会代为创建。'
                    if database_vendor(database['ENGINE']) == 'postgresql' else '')
            raise ValueError('Database connection failed. Verify the database exists, credentials, '
                             'network and service-account access; no reset was attempted.' + hint) from None
    call_command('check')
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
    routes = (('/healthz/', 'readiness'), ('/static/app/css/style.css', 'static file'))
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
