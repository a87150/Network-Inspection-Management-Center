"""告警策略的写入口：告警页弹窗和巡检配置弹窗共用。

两条路径落的是同一套 AlertPolicy + AlertPolicyRoute。逻辑只留一份，
否则「在告警页改的」和「在巡检配置里改的」迟早对不上。
"""
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from net.models import (
    AlertChannel, AlertNotificationTemplate, AlertPolicy, AlertPolicyRoute,
    ComputerAnalysisProfile, InspectionProfile,
)

# 表单里每个渠道带两个下拉：template_summary_<pk> / template_device_<pk>。
BINDING_FIELDS = (('summary', 'template_summary'), ('device', 'template_device'))


def scope_for_profile(profile):
    if isinstance(profile, InspectionProfile):
        return 'inspection'
    if isinstance(profile, ComputerAnalysisProfile):
        return 'analysis'
    return 'default'


def policy_for_profile(profile):
    """这个配置选中的策略；没选就返回 None（走默认策略）。"""
    if isinstance(profile, (InspectionProfile, ComputerAnalysisProfile)):
        return profile.alert_policy
    return None


def channels_for_picker():
    return AlertChannel.objects.order_by('name', 'pk')


def templates_by_trigger():
    return {
        trigger: list(AlertNotificationTemplate.objects.filter(trigger=trigger)
                      .order_by('-is_default', 'name'))
        for trigger, _field in BINDING_FIELDS
    }


def channel_rows(policy):
    """每个渠道一行，带它已配的两个模板 id，给模板直接遍历。"""
    routes = route_map(policy)
    severities = severity_map(policy)
    return [
        {'channel': channel,
         'summary_template_id': routes.get(str(channel.pk), {}).get('summary', ''),
         'device_template_id': routes.get(str(channel.pk), {}).get('device', ''),
         'device_min_severity': severities.get(str(channel.pk), 'info')}
        for channel in channels_for_picker()
    ]


def severity_map(policy):
    """{channel_id: 单设备通知的最低等级}；没配过就是「提示及以上」。"""
    severities = {}
    if policy is not None:
        for route in policy.routes.filter(trigger='device'):
            severities[str(route.channel_id)] = route.min_severity
    return severities


def route_map(policy):
    """{channel_id: {trigger: template_id}}，给模板回显用。"""
    routes = {}
    if policy is not None:
        for route in policy.routes.all():
            # 没有模板的路由 = 明确不发，回显成 off 让下拉停在「不发」。
            routes.setdefault(str(route.channel_id), {})[route.trigger] = (
                str(route.template_id) if route.template_id else 'off')
    return routes


def sync_policy_routes(policy, data, channel_ids):
    """按下拉同步「模板 × 渠道」配对。

    留空表示这个时机不给这条渠道配模板，也就是这一类通知不发；不再回退默认策略。
    """
    keep = {str(pk) for pk in channel_ids}
    AlertPolicyRoute.objects.filter(policy=policy).exclude(channel_id__in=keep).delete()
    for channel_id in keep:
        # 单设备通知的最低问题等级跟着渠道走；汇总报告不看等级。
        min_severity = (data.get(f'min_severity_{channel_id}') or '').strip()
        if min_severity not in dict(AlertPolicyRoute.SEVERITY_CHOICES):
            min_severity = 'info'
        for trigger, _field in BINDING_FIELDS:
            value = (data.get(f'template_{trigger}_{channel_id}') or '').strip()
            if not value:
                # 留空 = 这个时机不给这条渠道配模板，也就是这一类通知不发。
                AlertPolicyRoute.objects.filter(
                    policy=policy, channel_id=channel_id, trigger=trigger).delete()
                continue
            if value == 'off':
                # 明确「不发」：留一条 template 为空的路由，回显时停在「不发」。
                AlertPolicyRoute.objects.update_or_create(
                    policy=policy, channel_id=channel_id, trigger=trigger,
                    defaults={'template': None})
                continue
            template = AlertNotificationTemplate.objects.filter(
                pk=value, trigger=trigger).first()
            if template is None:
                continue
            defaults = {'template': template}
            if trigger == 'device':
                defaults['min_severity'] = min_severity
            AlertPolicyRoute.objects.update_or_create(
                policy=policy, channel_id=channel_id, trigger=trigger,
                defaults=defaults)


def save_policy(policy=None, *, name='', channel_ids=(), data=None,
                invalid_channels=False, default=False, owner=None):
    """保存一条告警策略，返回 policy。

    一条策略 = 一个或多个通知方式 + 每个渠道最多两个模板（汇总、单设备各一个）。
    每个勾选的渠道必须至少配一个模板，模板不再回退默认策略。

    policy 传已有对象就是编辑它；传 None 就是新建。
    default=True 保存的是那条默认策略：只保存名称和默认渠道，没有模板。

    `invalid_channels` 由调用方标记：调用方通常会先过滤非法 id，过滤完这里
    就看不出「曾经传过垃圾」，不显式告诉它就会照常落库。

    校验失败抛 ValidationError，调用方决定是回弹窗还是回 JSON。
    """
    data = data or {}
    name = (name or '').strip() or ('默认告警策略' if default else '')
    if not name:
        raise ValidationError('请给策略起个名字。')
    if len(name) > 255:
        raise ValidationError('策略名称不能超过 255 个字符。')
    parsed_ids = []
    for value in channel_ids:
        try:
            parsed_ids.append(UUID(str(value)))
        except (ValueError, TypeError):
            invalid_channels = True
    channels = list(AlertChannel.objects.filter(pk__in=parsed_ids).order_by('name', 'pk'))

    if invalid_channels or {channel.pk for channel in channels} != set(parsed_ids):
        raise ValidationError('通知方式选择无效，请重新选择已有渠道。')

    with transaction.atomic():
        if policy is None:
            policy = AlertPolicy(
                is_default=default,
                mode=AlertPolicy.Mode.OVERRIDE,
                created_by=owner,
            )
        policy.name = name
        policy.is_default = bool(default)
        policy.mode = AlertPolicy.Mode.OVERRIDE
        if default:
            # 默认策略只有两个字段：名称 + 没单独选策略时默认发到哪些渠道。
            policy.save()
            policy.channels.set(channels)
        else:
            if not channels:
                raise ValidationError('请先选择这条策略的通知方式。')
            policy.save()
            active = [str(channel.pk) for channel in channels]
            policy.channels.set(channels)
            sync_policy_routes(policy, data, active)
            _require_one_template(policy)
        policy.full_clean()
        policy.save()
    return policy


def _effective_templates(policy):
    """这条策略每个渠道自己配的模板，按渠道分组。

    不再回退默认策略：某个渠道没配模板就是这一类通知不发。
    """
    resolved = {}
    for route in policy.routes.all():
        resolved.setdefault(route.channel_id, []).append(route.template_id)
    return resolved


def _require_one_template(policy):
    """这条策略勾选的每个渠道，至少要配一个模板（汇总或单设备）。

    一个都不配，这个渠道就永远收不到这条策略的通知——那不是策略，是配错了，
    直接拒绝并指出是哪个渠道没配。
    """
    templates = _effective_templates(policy)
    for channel in policy.channels.order_by('name', 'pk'):
        if not any(templates.get(channel.pk, ())):
            raise ValidationError(
                f'渠道「{channel.name}」没有选模板：任务汇总或单设备告警至少选一个。')