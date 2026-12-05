"""去掉「继承默认策略的通用模板」：每条策略的每个渠道自己选模板。

0091 把三个通用模板字段加到默认策略上，具名策略某渠道没配模板时就回退到它们。
产品决定取消继承，所以先把现有的继承实体化成具名策略自己的路由，再删字段。
"""
from django.db import migrations


# (trigger, 默认策略上提供模板的字段)
TRIGGER_FIELDS = (
    ("summary", "default_summary_template_id"),
    ("device", "default_device_template_id"),
)


def materialize_inherited_templates(apps, schema_editor):
    """把原来靠回退拿到的模板写进具名策略自己的路由。

    继承的载体是「这条策略对该渠道、该时机没有路由」；已经有路由的渠道不动它，
    template 为空的路由表示明确「不发」，不是继承。
    """
    alias = schema_editor.connection.alias
    AlertPolicy = apps.get_model("net", "AlertPolicy")
    AlertPolicyRoute = apps.get_model("net", "AlertPolicyRoute")
    default = (AlertPolicy.objects.using(alias)
               .filter(default_slot="default").first())
    if default is None:
        return
    device_severity = default.default_device_min_severity or "info"
    # 先整个取出来：MySQL 的 iterator() 会开服务端游标，边读边写会打乱它。
    policies = list(AlertPolicy.objects.using(alias).exclude(pk=default.pk))
    for policy in policies:
        for channel_id in policy.channels.values_list("pk", flat=True):
            for trigger, field in TRIGGER_FIELDS:
                template_id = getattr(default, field)
                if template_id is None:
                    # 默认策略也没配，保持空；这条策略对这个渠道就不再发这一类通知。
                    continue
                if AlertPolicyRoute.objects.using(alias).filter(
                        policy_id=policy.pk, channel_id=channel_id,
                        trigger=trigger).exists():
                    continue
                AlertPolicyRoute.objects.using(alias).create(
                    policy_id=policy.pk, channel_id=channel_id, trigger=trigger,
                    template_id=template_id,
                    min_severity=device_severity if trigger == "device" else "info")


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ("net", "0093_task_created_indexes"),
    ]

    operations = [
        migrations.RunPython(materialize_inherited_templates,
                             migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="alertpolicy", name="default_summary_template"),
        migrations.RemoveField(
            model_name="alertpolicy", name="default_device_template"),
        migrations.RemoveField(
            model_name="alertpolicy", name="default_device_min_severity"),
    ]
