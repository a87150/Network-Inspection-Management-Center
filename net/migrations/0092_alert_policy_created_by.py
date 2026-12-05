"""告警策略加创建人：管理员只能改自己建的，超管不受限。

和 0090/0091 同样的坑：net_alert_policy_shape_ck 在库里并不存在，Django 生成
的 RemoveConstraint / AddConstraint 会直接报错，所以约束变动只走 state。
created_by 指向 auth_user（int 主键），AddField 能正确建列，不需要手写 DDL。
"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("net", "0091_alert_policy_default_templates"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="alertpolicy",
                    name="net_alert_policy_shape_ck",
                ),
            ],
        ),
        migrations.AddField(
            model_name="alertpolicy",
            name="created_by",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="auth.user"),
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.AddConstraint(
                    model_name="alertpolicy",
                    constraint=models.CheckConstraint(
                        condition=(models.Q(is_default=True, default_slot="default",
                                           mode="override")
                                   | models.Q(is_default=False,
                                              default_slot__isnull=True)),
                        name="net_alert_policy_shape_ck",
                    ),
                ),
            ],
        ),
    ]
