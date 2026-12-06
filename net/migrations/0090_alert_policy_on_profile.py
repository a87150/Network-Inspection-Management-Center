"""告警策略改成「策略库 + 配置选一条策略」。

原来策略指向配置（AlertPolicy.inspection_profile/analysis_profile，唯一约束保证
一对一），一个配置一条策略。现在反过来：配置指向策略，多个配置可以共用一条策略，
告警页也能维护一份独立的策略库。

MariaDB 上三点必须手写 DDL，否则会报错：

1. profile 侧外键：net_alertpolicy.id 在库里是原生 uuid，Django 的 AddField 会按
   char(32) 建列，外键两侧类型不一致直接 errno 150（0078 建路由表时踩过）。
2. 策略侧的约束：库里从来没有 net_alert_policy_shape_ck 和两条 uniq，只有外键。
   交给 Django 生成 DDL 会去 DROP 不存在的约束、再重建外键索引撞 1061。
   所以所有 schema 变化都在 state 里描述，数据库用下面几个函数显式改。

PostgreSQL / SQLite 没有这些历史包袱，Django 生成的 DDL 才是对的：约束变动、
加列、删列都由 _vendor.IfNotMySQL 里的标准操作完成，MariaDB 仍走手写 DDL。
"""
import django.db.models.deletion
from django.db import migrations, models

from . import _vendor


def _column_type(schema_editor, table, column):
    """读被引用列的真实类型。"""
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


def _drop_constraint_if_exists(schema_editor, table, name):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
            "AND CONSTRAINT_NAME = %s", [table, name])
        if not cursor.fetchone()[0]:
            return
    schema_editor.execute("ALTER TABLE " + table + " DROP CONSTRAINT " + name)


FOREIGN_KEYS = (
    ("net_inspectionprofile", "net_inspectionprofile_alert_policy_fk"),
    ("net_computeranalysisprofile", "net_computeranalysisprofile_alert_policy_fk"),
)
POLICY_COLUMNS = ("inspection_profile_id", "analysis_profile_id")

RETIRED_CONSTRAINTS = (
    "net_alert_policy_shape_ck",
    "net_alert_policy_inspection_uniq",
    "net_alert_policy_analysis_uniq",
)


def add_profile_policy(apps, schema_editor):
    """给两类配置加 alert_policy，按库里真实的 uuid 类型建外键。"""
    if schema_editor.connection.vendor != "mysql":
        return
    policy_type = _column_type(schema_editor, "net_alertpolicy", "id")
    for table, constraint in FOREIGN_KEYS:
        if _column_exists(schema_editor, table, "alert_policy_id"):
            continue
        schema_editor.execute(
            "ALTER TABLE " + table + " "
            "ADD COLUMN alert_policy_id " + policy_type + " NULL, "
            "ADD CONSTRAINT " + constraint + " FOREIGN KEY (alert_policy_id) "
            "REFERENCES net_alertpolicy (id) ON DELETE SET NULL"
        )


def drop_profile_policy(apps, schema_editor):
    if schema_editor.connection.vendor != "mysql":
        return
    for table, constraint in FOREIGN_KEYS:
        if not _column_exists(schema_editor, table, "alert_policy_id"):
            continue
        schema_editor.execute("ALTER TABLE " + table + " DROP FOREIGN KEY " + constraint)
        schema_editor.execute("ALTER TABLE " + table + " DROP COLUMN alert_policy_id")


def drop_policy_profile_columns(apps, schema_editor):
    """删掉策略侧指向配置的两列（连带外键，索引随列一起删）。

    旧库里可能还留着引用这两列的 CHECK / UNIQUE 约束（全新库从早期迁移一路
    建上来时就有），不先删掉，删列会报 1054 Unknown column ... in CHECK。
    """
    if schema_editor.connection.vendor != "mysql":
        return
    _drop_constraint_if_exists(schema_editor, "net_alertpolicy",
                               "net_alert_policy_shape_ck")
    # 旧库里的两条 uniq 索引一直承担外键索引的角色，不能先删；下面删列时
    # 外键先被删掉，索引随列一起消失。
    for column in POLICY_COLUMNS:
        if not _column_exists(schema_editor, "net_alertpolicy", column):
            continue
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
                "AND COLUMN_NAME = %s AND REFERENCED_TABLE_NAME IS NOT NULL",
                ["net_alertpolicy", column])
            for (fk,) in cursor.fetchall():
                schema_editor.execute(
                    "ALTER TABLE net_alertpolicy DROP FOREIGN KEY " + fk)
        schema_editor.execute("ALTER TABLE net_alertpolicy DROP COLUMN " + column)


def restore_policy_profile_columns(apps, schema_editor):
    """回滚用：把策略侧的两列加回来。"""
    if schema_editor.connection.vendor != "mysql":
        return
    profile_type = _column_type(schema_editor, "net_inspectionprofile", "id")
    for column in POLICY_COLUMNS:
        if _column_exists(schema_editor, "net_alertpolicy", column):
            continue
        schema_editor.execute(
            "ALTER TABLE net_alertpolicy ADD COLUMN " + column + " "
            + profile_type + " NULL")


def move_policy_to_profile(apps, schema_editor):
    """把「策略指向配置」反写成「配置指向策略」。

    旧结构里一个策略最多绑一个配置，直接一对一搬过去即可。
    默认策略本来就不绑配置，留在策略库里继续当默认。
    """
    AlertPolicy = apps.get_model("net", "AlertPolicy")
    InspectionProfile = apps.get_model("net", "InspectionProfile")
    ComputerAnalysisProfile = apps.get_model("net", "ComputerAnalysisProfile")
    for policy in AlertPolicy.objects.exclude(inspection_profile__isnull=True):
        InspectionProfile.objects.filter(pk=policy.inspection_profile_id).update(
            alert_policy_id=policy.pk)
    for policy in AlertPolicy.objects.exclude(analysis_profile__isnull=True):
        ComputerAnalysisProfile.objects.filter(pk=policy.analysis_profile_id).update(
            alert_policy_id=policy.pk)


def move_profile_to_policy(apps, schema_editor):
    """回滚：把配置上的策略再写回策略的 profile 字段。"""
    AlertPolicy = apps.get_model("net", "AlertPolicy")
    InspectionProfile = apps.get_model("net", "InspectionProfile")
    ComputerAnalysisProfile = apps.get_model("net", "ComputerAnalysisProfile")
    for profile in InspectionProfile.objects.exclude(alert_policy__isnull=True):
        AlertPolicy.objects.filter(pk=profile.alert_policy_id).update(
            inspection_profile_id=profile.pk)
    for profile in ComputerAnalysisProfile.objects.exclude(alert_policy__isnull=True):
        AlertPolicy.objects.filter(pk=profile.alert_policy_id).update(
            analysis_profile_id=profile.pk)


def _retired_constraint_ops():
    return [migrations.RemoveConstraint(model_name="alertpolicy", name=name)
            for name in RETIRED_CONSTRAINTS]


def _profile_policy_fields():
    return [
        migrations.AddField(
            model_name="inspectionprofile",
            name="alert_policy",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="inspection_profiles",
                to="net.alertpolicy"),
        ),
        migrations.AddField(
            model_name="computeranalysisprofile",
            name="alert_policy",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="analysis_profiles",
                to="net.alertpolicy"),
        ),
    ]


def _shape_constraint_ops():
    return [
        migrations.AddConstraint(
            model_name="alertpolicy",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(is_default=True, default_slot="default",
                             mode="override")
                    | models.Q(is_default=False, default_slot__isnull=True)
                ),
                name="net_alert_policy_shape_ck"),
        ),
    ]


def _state_and_vendor_database(state_operations, database_operations):
    """state 照旧描述；数据库侧 MariaDB 走手写 DDL，其它后端走 Django 操作。"""
    return migrations.SeparateDatabaseAndState(
        state_operations=state_operations,
        database_operations=database_operations,
    )


class Migration(migrations.Migration):

    # 这里要在 RunPython 里执行 ALTER TABLE。MariaDB 的 DDL 不能回滚，包在事务里
    # Django 会直接拒绝执行（TransactionManagementError），所以整条迁移不开事务。
    atomic = False

    dependencies = [
        ("net", "0089_alert_route_min_severity"),
    ]

    operations = [
        _state_and_vendor_database(
            _retired_constraint_ops(),
            [_vendor.IfNotMySQL(_retired_constraint_ops())],
        ),
        _state_and_vendor_database(
            _profile_policy_fields(),
            [
                migrations.RunPython(add_profile_policy, drop_profile_policy),
                _vendor.IfNotMySQL(_profile_policy_fields()),
            ],
        ),
        migrations.RunPython(move_policy_to_profile, move_profile_to_policy),
        _state_and_vendor_database(
            [
                migrations.RemoveField(
                    model_name="alertpolicy", name="analysis_profile"),
                migrations.RemoveField(
                    model_name="alertpolicy", name="inspection_profile"),
            ],
            [
                migrations.RunPython(
                    drop_policy_profile_columns, restore_policy_profile_columns),
                _vendor.IfNotMySQL([
                    migrations.RemoveField(
                        model_name="alertpolicy", name="analysis_profile"),
                    migrations.RemoveField(
                        model_name="alertpolicy", name="inspection_profile"),
                ]),
            ],
        ),
        _state_and_vendor_database(
            _shape_constraint_ops(),
            [_vendor.IfNotMySQL(_shape_constraint_ops())],
        ),
    ]
