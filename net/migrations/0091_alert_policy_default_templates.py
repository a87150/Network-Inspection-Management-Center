"""默认策略变成「全局通用模板」：不绑渠道，只给一套模板 + 等级。

MariaDB 上模板列同样是原生 uuid，Django 的 AddField 会按 char(32) 建，外键
类型不一致直接 errno 150；shape 约束在库里也不存在（0090 已记录过同样问题），
所以数据库改动全部手写，state 单独描述。

PostgreSQL / SQLite 交给 Django 的 schema editor（见 _vendor.IfNotMySQL）。
"""
import django.db.models.deletion
from django.db import migrations, models

from . import _vendor


def _column_type(schema_editor, table, column):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = %s AND COLUMN_NAME = %s", [table, column])
        row = cursor.fetchone()
    return row[0] if row else "char(32)"


def _column_exists(schema_editor, table, column):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = %s AND COLUMN_NAME = %s", [table, column])
        return bool(cursor.fetchone()[0])


def add_default_templates(apps, schema_editor):
    if schema_editor.connection.vendor != "mysql":
        return
    template_type = _column_type(
        schema_editor, "net_alertnotificationtemplate", "id")
    for column, constraint in (
        ("default_summary_template_id", "net_alertpolicy_default_summary_fk"),
        ("default_device_template_id", "net_alertpolicy_default_device_fk"),
    ):
        if _column_exists(schema_editor, "net_alertpolicy", column):
            continue
        schema_editor.execute(
            "ALTER TABLE net_alertpolicy ADD COLUMN " + column + " "
            + template_type + " NULL, "
            "ADD CONSTRAINT " + constraint + " FOREIGN KEY (" + column + ") "
            "REFERENCES net_alertnotificationtemplate (id) ON DELETE SET NULL")
    if not _column_exists(
            schema_editor, "net_alertpolicy", "default_device_min_severity"):
        schema_editor.execute(
            "ALTER TABLE net_alertpolicy ADD COLUMN default_device_min_severity "
            "varchar(16) NOT NULL DEFAULT 'info'")


def drop_default_templates(apps, schema_editor):
    if schema_editor.connection.vendor != "mysql":
        return
    for column, constraint in (
        ("default_summary_template_id", "net_alertpolicy_default_summary_fk"),
        ("default_device_template_id", "net_alertpolicy_default_device_fk"),
    ):
        if not _column_exists(schema_editor, "net_alertpolicy", column):
            continue
        schema_editor.execute(
            "ALTER TABLE net_alertpolicy DROP FOREIGN KEY " + constraint)
        schema_editor.execute(
            "ALTER TABLE net_alertpolicy DROP COLUMN " + column)
    if _column_exists(
            schema_editor, "net_alertpolicy", "default_device_min_severity"):
        schema_editor.execute(
            "ALTER TABLE net_alertpolicy DROP COLUMN default_device_min_severity")


def _default_template_fields():
    """state 与 PostgreSQL/SQLite 的加列共用同一份定义。"""
    return [
        migrations.AddField(
            model_name="alertpolicy",
            name="default_summary_template",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="net.alertnotificationtemplate"),
        ),
        migrations.AddField(
            model_name="alertpolicy",
            name="default_device_template",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="net.alertnotificationtemplate"),
        ),
        migrations.AddField(
            model_name="alertpolicy",
            name="default_device_min_severity",
            field=models.CharField(default="info", max_length=16,
                                   choices=(("info", "提示及以上"),
                                            ("warning", "警告及以上"),
                                            ("critical", "仅严重"))),
        ),
    ]


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ("net", "0090_alert_policy_on_profile"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=_default_template_fields(),
            database_operations=[
                migrations.RunPython(add_default_templates, drop_default_templates),
                _vendor.IfNotMySQL(_default_template_fields()),
            ],
        ),
    ]
