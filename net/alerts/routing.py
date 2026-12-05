"""Non-secret enqueue-time routing; credentials and revocation remain live."""
from net.models import AlertPolicy


TRIGGERS = ("summary", "device")


def snapshot_routing(profile):
    """入队时冻结「这一轮到底发到哪、用什么模板」。

    每个渠道只用策略自己配的模板；没配就是不发，不再回退默认策略。
    """
    policy = getattr(profile, "alert_policy", None)
    default = AlertPolicy.objects.filter(default_slot=AlertPolicy.DEFAULT_SLOT).first()
    effective = policy if policy is not None else default
    routes = []
    if effective is not None:
        bound = list(effective.channels.filter(is_enabled=True)
                     .order_by("pk").values_list("pk", flat=True))
        for trigger in TRIGGERS:
            own = {route.channel_id: route for route in effective.routes.filter(
                trigger=trigger, channel__is_enabled=True)}
            for channel_id in bound:
                route = own.get(channel_id)
                # 没有路由，或路由的模板为空（明确「不发」），这一类通知都不发。
                if route is None or route.template_id is None:
                    continue
                routes.append({
                    "channel_id": str(channel_id),
                    "template_id": str(route.template_id),
                    "trigger": trigger,
                    "min_severity": route.min_severity,
                })
    return {"mode": "override" if policy is not None else "inherit",
            "policy_id": str(policy.pk) if policy else None,
            "effective_policy_id": str(effective.pk) if effective else None,
            "channel_ids": [str(pk) for pk in effective.channels.filter(is_enabled=True)
                            .order_by("pk").values_list("pk", flat=True)] if effective else [],
            "routes": routes}
