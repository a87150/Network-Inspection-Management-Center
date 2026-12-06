"""在装了 pgvector 的 PostgreSQL 上补出 embedding 列。

0001 只在 MariaDB 上建 VECTOR(1536)。PostgreSQL 要有 pgvector 才有 vector 类型和
`<=>` 余弦距离算子，而扩展是服务器级的东西：本机（以及 CI 的 postgres 镜像）常常
没装。所以这里按「扩展可创建」分派，不动 0001 的历史——2.52 已经发布，改历史迁移会
让已建库的 django_migrations 与真实表结构对不上。

扩展不可用时什么都不做，只打印一行：那条消息也告诉运维装好之后怎么补这一列，
因为迁移一旦记录成已应用，重跑 migrate 不会再执行它。

不建 HNSW/IVFFlat 索引：知识库是几十条量级的配置文档，顺序扫描足够。HNSW 本身对
2000 维以内可用（1536 够），但建立索引要随每次写入付维护成本，而它的收益（上万行
以上才显现）现在不存在。真要加时再单独一个迁移。
"""
from django.db import migrations

_TABLE = "ai_assistant_knowledgedoc"


def _pgvector_creatable(schema_editor):
    """服务器上有没有 pgvector 的文件。有才谈得上 CREATE EXTENSION。"""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
        return cursor.fetchone() is not None


def install_pgvector(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        # MariaDB 的列在 0001 里建过了；SQLite 两个后端的能力都没有。
        return
    if not _pgvector_creatable(schema_editor):
        print(
            "PostgreSQL 上没有 pgvector 扩展（pg_available_extensions 里没有 vector），"
            "跳过 %s.embedding：AI 知识库检索继续走关键词。装好 pgvector 后用下面两条"
            "命令补上这一列（迁移已记录为应用，直接重跑 migrate 不会再执行它）：\n"
            "  python manage.py migrate ai_assistant 0008\n"
            "  python manage.py migrate" % _TABLE)
        return
    try:
        schema_editor.execute("CREATE EXTENSION IF NOT EXISTS vector")
    except Exception as error:
        # 扩展文件在、但当前角色没有 CREATE 权限时走到这里。让 migrate 继续跑完，
        # 把原因打出来——没有距离算子时建了列也只是多一列死数据。
        print("创建 pgvector 扩展失败（%s），跳过 %s.embedding：AI 知识库检索继续走"
              "关键词。用超级用户执行 CREATE EXTENSION vector 后，再跑 "
              "python manage.py migrate ai_assistant 0008 与 python manage.py migrate。"
              % (error, _TABLE))
        return
    schema_editor.execute(
        "ALTER TABLE %s ADD COLUMN IF NOT EXISTS embedding vector(1536)" % _TABLE)


def uninstall_pgvector(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    # 只回滚自己建过的东西：扩展是服务器级能力，可能还被别的库/表用着，不在这里删。
    schema_editor.execute(
        "ALTER TABLE %s DROP COLUMN IF EXISTS embedding" % _TABLE)


class Migration(migrations.Migration):

    dependencies = [
        ("ai_assistant", "0008_aisetting_runtime_limits"),
    ]

    operations = [
        # atomic=False：手写 DDL，让每条语句自己提交。CREATE EXTENSION 失败时打印的
        # 那句话，不会被一个已经 abort 的事务吞掉。
        migrations.RunPython(install_pgvector, uninstall_pgvector, atomic=False),
    ]
