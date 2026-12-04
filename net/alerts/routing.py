"""Non-secret enqueue-time routing; credentials and revocation remain live."""
from net.models import AlertPolicy


TRIGGERS = ("summary", "device")


def snapshot_routing(profile):
    """入队时冻结「这一轮到底发到哪、用什么模板」。

    策略自己给某个渠道配了模板就用它的；没配就继承默认策略的通用模板。
    默认策略的模板不绑渠道，所以继承时按触发类型取，而不是按渠道找。
    """
    policy = getattr(profile, "alert_policy", None)
    default = AlertPolicy.objects.filter(default_slot=AlertPolicy.DEFAULT_SLOT).first()
    effective = policy if policy is not None else default
    routes = []
    if effective is not None:
        bound = list(effective.channels.filter(is_enabled=True)
                     .order_by("pk").values_list("pk", flat=True))
        # 被继承的一方：配置选了策略就是默认策略；没选就直接是默认策略自己。
        donor = default if default is not None and effective.pk != default.pk else None
        for trigger in TRIGGERS:
            own = {route.channel_id: route for route in effective.routes.filter(
                trigger=trigger, channel__is_enabled=True)}
            fallback = _donor_template(donor, trigger)
            fallback_severity = getattr(
                donor, "default_device_min_severity", "info") if donor else "info"
            for channel_id in bound:
                route = own.get(channel_id)
                if route is not None:
                    # 自己对这条渠道有配置：模板为空表示明确「不发」。
                    if route.template_id is None:
                        continue
                    routes.append({
                        "channel_id": str(channel_id),
                        "template_id": str(route.template_id),
                        "trigger": trigger,
                        "min_severity": route.min_severity,
                    })
                elif fallback is not None:
                    routes.append({
                        "channel_id": str(channel_id),
                        "template_id": str(fallback.pk),
                        "trigger": trigger,
                        "min_severity": fallback_severity,
                    })
    return {"mode": "override" if policy is not None else "inherit",
            "policy_id": str(policy.pk) if policy else None,
            "effective_policy_id": str(effective.pk) if effective else None,
            "channel_ids": [str(pk) for pk in effective.channels.filter(is_enabled=True)
                            .order_by("pk").values_list("pk", flat=True)] if effective else [],
            "routes": routes}


def _donor_template(policy, trigger):
    """默认策略给某个触发时机准备的通用模板。"""
    if policy is None:
        return None
    field = ("default_summary_template" if trigger == "summary"
             else "default_device_template")
    return getattr(policy, field, None)
