"""Planned maintenance window queries and validation (domain layer)."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from net.models import MaintenanceWindow, TARGET_MODELS

# One asset kind per list page; the values mirror AlertEvent.target_type.
KIND_TARGET_TYPES = {
    "networks": "network_device",
    "servers": "server",
    "weakcurrent": "monitor",
}


def phase_of(window, at=None):
    """Half-open [starts_at, ends_at); a disabled window still reports its phase."""
    at = at or timezone.now()
    if window.starts_at <= at < window.ends_at:
        return "active"
    return "pending" if at < window.starts_at else "ended"


def window_metrics(now=None):
    """Counters for the page header cards; one aggregate query.

    The four buckets must add up to total. 「已结束」天然包含停用过的窗口，
    所以「停用且还没结束」单独记一格，否则这类窗口既不在进行中、也不在待生效、
    也不在已结束，三块之和永远小于总数。
    """
    now = now or timezone.now()
    return MaintenanceWindow.objects.aggregate(
        total=Count("id"),
        active=Count("id", filter=Q(
            is_enabled=True, starts_at__lte=now, ends_at__gt=now)),
        pending=Count("id", filter=Q(is_enabled=True, starts_at__gt=now)),
        ended=Count("id", filter=Q(ends_at__lte=now)),
        disabled=Count("id", filter=Q(is_enabled=False, ends_at__gt=now)),
    )


def asset_names(target_type, target_ids):
    model = TARGET_MODELS[target_type]
    label_field = "name" if target_type == "server" else "device_name"
    return {
        str(pk): name
        for pk, name in model.objects.filter(pk__in=target_ids).values_list("pk", label_field)
    }


def window_queryset(state="", now=None):
    """Shared filter for the page and the REST list."""
    now = now or timezone.now()
    windows = MaintenanceWindow.objects.order_by("-starts_at", "-created_at")
    if state == "active":
        return windows.filter(is_enabled=True, starts_at__lte=now, ends_at__gt=now)
    if state == "pending":
        return windows.filter(is_enabled=True, starts_at__gt=now)
    if state == "ended":
        return windows.filter(ends_at__lte=now)
    return windows


def create_windows(target_type, target_ids, starts_at, ends_at, note=""):
    """One window per asset. Shared by the form view and the REST endpoint.

    Validation lives here rather than in the callers: the REST endpoint used to
    skip it entirely and could write windows pointing at assets that never
    existed, or two overlapping windows for the same asset.
    """
    model = TARGET_MODELS.get(target_type)
    if model is None:
        raise ValidationError("这类资产不支持维护窗口。")
    wanted = list(dict.fromkeys(str(value) for value in target_ids))
    if not wanted:
        raise ValidationError("请先勾选要加入维护窗口的资产。")
    with transaction.atomic():
        known = {str(pk) for pk in model.objects.filter(pk__in=wanted).values_list("pk", flat=True)}
        missing = [value for value in wanted if value not in known]
        if missing:
            raise ValidationError("有 %d 个选中项已不存在，请刷新列表后重新选择。" % len(missing))
        overlapping = {
            str(value) for value in MaintenanceWindow.objects.filter(
                target_type=target_type, target_id__in=wanted,
                starts_at__lt=ends_at, ends_at__gt=starts_at,
            ).values_list("target_id", flat=True)
        }
        rows = [
            MaintenanceWindow(
                target_type=target_type, target_id=value,
                starts_at=starts_at, ends_at=ends_at, note=note,
            )
            for value in wanted
            if value not in overlapping
        ]
        return MaintenanceWindow.objects.bulk_create(rows)
