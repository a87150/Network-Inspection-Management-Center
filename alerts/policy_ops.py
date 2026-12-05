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
    """这个配置选中的策略；没选就返回 None（走继承默认）。"""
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
            # 没有模板的路由 = 明确不发，回显成 off 让下拉停在「不发」而不是「用默认」。
            routes.setdefault(str(route.channel_id), {})[route.trigger] = (
                str(route.template_id) if route.template_id else 'off')
    return routes


def sync_policy_routes(policy, data, channel_ids):
    """按下拉同步「模板 × 渠道」配对。

    留空表示这个时机不给这条渠道配模板 —— 汇总退回默认模板，单设备则不发。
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
                # 留空 = 不配置，回落到默认模板（汇总）或不发（单设备）。
                AlertPolicyRoute.objects.filter(
                    policy=policy, channel_id=channel_id, trigger=trigger).delete()
                continue
            if value == 'off':
                # 明确「不发」：留一条 template 为空的路由。删掉路由会被默认模板兜底，
                # 那样汇总报告就永远关不掉。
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

    一条策略 = 一个通知方式 + 最多两个模板（汇总、单设备各一个，都可以不配）。
    模板留空表示继承默认策略里同渠道的模板——那是「全局通用模板」。

    policy 传已有对象就是编辑它；传 None 就是新建。
    default=True 保存的是那条全局默认策略（不绑渠道，可以有多个渠道的模板）。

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
    if not default and len(channels) > 1:
        raise ValidationError('一条策略只能选一个通知方式。')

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
            # 默认策略 = 默认发到哪些渠道 + 一套通用模板。渠道策略没配模板时
            # 继承这里的模板，配置没选策略时也按这里的渠道发。
            policy.default_summary_template = _template_or_none(
                data.get('default_summary_template'), 'summary')
            policy.default_device_template = _template_or_none(
                data.get('default_device_template'), 'device')
            severity = (data.get('default_device_min_severity') or '').strip()
            policy.default_device_min_severity = (
                severity if severity in dict(AlertPolicyRoute.SEVERITY_CHOICES)
                else 'info')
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
    """这条策略最终会用上的两套模板：自己配的，或者继承默认策略的通用模板。"""
    default = (AlertPolicy.objects
               .filter(default_slot=AlertPolicy.DEFAULT_SLOT)
               .exclude(pk=policy.pk).first())
    resolved = []
    for trigger, donor_field in (('summary', 'default_summary_template'),
                                 ('device', 'default_device_template')):
        route = policy.routes.filter(trigger=trigger).first()
        if route is not None:
            # 有路由就是明确表态：模板空 = 不发，不继承。
            resolved.append(route.template_id)
        else:
            resolved.append(getattr(default, donor_field + '_id', None))
    return resolved


def _require_one_template(policy):
    """一条策略最少要有一个模板，最多两个（汇总、单设备各一个）。

    两个都「不发」又没有默认模板可继承，这条策略就什么都不发——那不是策略，
    是配错了，直接拒绝，避免建出一条永远静默的配置。
    """
    if all(template_id is None for template_id in _effective_templates(policy)):
        raise ValidationError(
            '一条策略最少要有一个模板：任务汇总或单设备告警，至少选一个。')


def _template_or_none(value, trigger):
    """把下拉里的模板 id 解析成实例；空值或类型不匹配都当没配。"""
    value = (value or '').strip()
    if not value:
        return None
    return AlertNotificationTemplate.objects.filter(pk=value, trigger=trigger).first()