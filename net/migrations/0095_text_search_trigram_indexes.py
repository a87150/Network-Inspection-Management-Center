"""pg_trgm GIN indexes for the ledger text filters (PostgreSQL only).

台账页面的文本筛选走 `icontains`，落到 PostgreSQL 的 SQL 是
`UPPER("col"::text) LIKE UPPER('%x%')`——前导通配让 B 树索引完全用不上。
这里给真正参与文本搜索的列建 pg_trgm GIN 索引。

索引建在 `UPPER(col)` 表达式上，不是裸列：Django 的 `icontains` 在 PostgreSQL
上生成的左值是 `UPPER(col::text)`，裸列上的 GIN 索引匹配不到这个表达式（实测
走 Seq Scan）。`varchar::text` 是 relabel 转换，`UPPER(col)` 与
`UPPER(col::text)` 是同一个表达式，索引与查询能对上。

索引列来自 `net.infrastructure.table_definitions`：那 8 张台账表里
`kind == 'text'` 且 `filterable` 的字段，正好是 `table_query_apply` 里
`f'{source}__icontains'` 这条路径会命中的列。两个约束：
`TableDefinition.search_fields` 不再驱动查询（关键词框已从 HTML 删除，见
`common/table_workspace.html` 的注释），所以不拿它当清单；记录/任务/告警类表
的文本字段落在关联列或 JSON 路径上（`computer__computer_name`、
`details__enrichment__department`），不是台账的普通列，不在这里。

只做索引、不改查询：搜索语义仍是「包含」，不做前缀匹配，也不加最小长度。

只在 PostgreSQL 上执行。MariaDB / SQLite 上这条迁移是空操作——那边没有
pg_trgm，硬造一个同名索引只会假装有索引。

实测（2026-12）：pg_trgm 对中文两字会生成 3 个 trigram（首尾 padding 也算），
`show_trgm('研发')` 与 `show_trgm('交换')` 都返回 3 个；`SET enable_seqscan = off`
下 `LIKE '%研发%'`、`LIKE '%研发部%'`、`LIKE '%研%'` 都走
Bitmap Index Scan on net_people_name_trgm。两字中文用得上本索引，不需要 pg_bigm。
单字也能命中索引，但 3 个 trigram 覆盖大半个表、选择性差，PG 会按 cost 在索引与
全表扫之间选；业务上不支持单字查询，这里也不加最小长度——单字搜索照常工作，
只是可能全表扫。
"""
from django.db import DatabaseError, migrations, transaction

EXTENSION = 'pg_trgm'

# (table, column)。顺序固定，迁移在两个方向上都按同一份清单走。
TRIGRAM_COLUMNS = (
    # 人员台账（table_definitions: people）
    ('net_people', 'name'),
    ('net_people', 'employee_id'),
    ('net_people', 'email'),
    ('net_people', 'phone'),
    ('net_people', 'leader'),
    ('net_people', 'platform_user_id'),
    # PC 台账（table_definitions: computers）
    ('net_computer', 'computer_name'),
    ('net_computer', 'ip_addresses'),
    ('net_computer', 'os'),
    ('net_computer', 'user_name'),
    ('net_computer', 'mac_addresses'),
    ('net_computer', 'os_version'),
    ('net_computer', 'system_installed_at'),
    ('net_computer', 'manufacturer'),
    ('net_computer', 'model'),
    ('net_computer', 'serial_number'),
    ('net_computer', 'cpu_model'),
    # 网络设备台账（table_definitions: networks）
    ('net_network_device', 'device_name'),
    ('net_network_device', 'ip'),
    ('net_network_device', 'os_version'),
    ('net_network_device', 'model'),
    ('net_network_device', 'cpu_model'),
    # 服务器台账（table_definitions: servers）
    ('net_server', 'name'),
    ('net_server', 'ip'),
    ('net_server', 'os'),
    ('net_server', 'os_version'),
    ('net_server', 'os_build'),
    ('net_server', 'system_installed_at'),
    ('net_server', 'manufacturer'),
    ('net_server', 'model'),
    ('net_server', 'serial_number'),
    ('net_server', 'architecture'),
    ('net_server', 'cpu_model'),
    # 弱电设备台账（table_definitions: weakcurrent）
    ('net_weakcurrentdevice', 'device_name'),
    ('net_weakcurrentdevice', 'ip'),
    ('net_weakcurrentdevice', 'model'),
    ('net_weakcurrentdevice', 'cpu_model'),
    # 域账户台账（table_definitions: domain_accounts）
    ('net_domain_account', 'account_name'),
    ('net_domain_account', 'login_name'),
    ('net_domain_account', 'ou'),
    ('net_domain_account', 'group_names'),
    ('net_domain_account', 'allowed_workstations'),
    # 域计算机台账（table_definitions: domain_computers）
    ('net_domain_computer', 'computer_name'),
    ('net_domain_computer', 'os'),
    ('net_domain_computer', 'ou'),
    ('net_domain_computer', 'group_names'),
    # 域分组台账（table_definitions: domain_groups）
    ('net_domain_group', 'group_name'),
    ('net_domain_group', 'login_name'),
    ('net_domain_group', 'ou'),
    ('net_domain_group', 'description'),
    ('net_domain_group', 'distinguished_name'),
)

PERMISSION_HINT = (
    '无法安装 PostgreSQL 扩展 pg_trgm，迁移中止。'
    '当前数据库账号没有 CREATE EXTENSION 权限（需要超级用户，或 pg_trgm 未标记为'
    ' trusted 的旧版本 PostgreSQL）。请让有权限的账号先执行'
    ' "CREATE EXTENSION pg_trgm;"，然后重跑本迁移——扩展已存在时本迁移不会再尝试创建。'
    ' 原始错误：%s'
)


def index_name(table, column):
    return f'{table}_{column}_trgm'


def ensure_extension(schema_editor):
    """装 pg_trgm。已经装好就什么都不做，装不上就带着原因报错。"""
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1 FROM pg_extension WHERE extname = %s', [EXTENSION])
        if cursor.fetchone() is not None:
            return
    try:
        # 保存点：CREATE EXTENSION 失败会把事务打成 aborted，没有保存点就
        # 连错误信息都读不出来，只能看到一句 "current transaction is aborted"。
        with transaction.atomic(using=connection.alias):
            schema_editor.execute(f'CREATE EXTENSION IF NOT EXISTS {EXTENSION}')
    except DatabaseError as error:
        raise RuntimeError(PERMISSION_HINT % error) from error


def install(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    ensure_extension(schema_editor)
    for table, column in TRIGRAM_COLUMNS:
        schema_editor.execute(
            f'CREATE INDEX IF NOT EXISTS {index_name(table, column)} '
            f'ON {table} USING GIN (UPPER({column}) gin_trgm_ops)')


def uninstall(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    # 扩展本身不 DROP：同一个库里别的模块可能也在用。
    for table, column in reversed(TRIGRAM_COLUMNS):
        schema_editor.execute(f'DROP INDEX IF EXISTS {index_name(table, column)}')


class Migration(migrations.Migration):
    # 索引和扩展都在一个事务里，失败时不留半套索引。MariaDB / SQLite 上
    # install / uninstall 直接 return，state 里没有任何操作，两边都是空操作。
    dependencies = [('net', '0094_alert_policy_mode_labels')]

    operations = [
        migrations.RunPython(install, uninstall),
    ]
