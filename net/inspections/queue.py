"""Creation of immutable queue task snapshots and lease transitions."""

import json
import configparser
import hashlib

from pathlib import Path
import time
from collections.abc import Mapping
from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.db.models.functions import Now
from django.utils import timezone

from net.models import (
    ComputerAnalysisProfile,
    ComputerLogFile,
    InspectionProfile,
    WeakCurrentDevice,
    Network_Device,
    Server,
    TaskRun,
    TaskTargetRun,
)

from .state import (
    MAX_TASK_ATTEMPTS,
    bounded_error_summary,
    require_positive_int,
    save_target,
    save_task,
    target_failed,
    target_is_terminal,
)


# 单个任务的目标数上限。上千台设备是常态，所以这个值要放得开；
# 留一条上限只是拦住「误操作把整库塞进一个任务」。
MAX_TARGETS_PER_TASK = 5000
# 目标行分批写入：逐条 save 会在一个事务里发 N 条 INSERT，几千条就把 worker 卡住。
TARGET_INSERT_BATCH = 200


_ASSET_SPECS = {
    TaskTargetRun.TargetType.NETWORK_DEVICE: (
        Network_Device,
        (
            'device_name', 'ip', 'device_type', 'model', 'vendor', 'os_version',
            'connection_type', 'cli_protocol', 'port',
            'snmp_version', 'snmp_port', 'snmp_security_level',
            'snmp_username', 'snmp_auth_protocol', 'snmp_priv_protocol',
            'snmp_context_name', 'snmp_retries',
        ),
    ),
    TaskTargetRun.TargetType.SERVER: (
        Server,
        ('name', 'ip', 'server_type', 'connection_type', 'os', 'port', 'api_url', 'verify_ssl'),
    ),
    TaskTargetRun.TargetType.WEAK_CURRENT: (
        WeakCurrentDevice,
        (
            'device_name', 'ip', 'device_type', 'model', 'vendor',
            'api_url', 'verify_ssl',
        ),
    ),
    TaskTargetRun.TargetType.COMPUTER_LOG: (
        ComputerLogFile,
        ('computer_id', 'collected_at', 'content_hash'),
    ),
}


def software_policy_snapshot(file_path):
    """Parse and hash identical bytes without persisting parser diagnostics."""
    if not file_path:
        return {'content': {}, 'sha256': hashlib.sha256(b'').hexdigest()}
    from django.conf import settings
    path = Path(file_path)
    if not path.is_absolute():
        path = Path(settings.BASE_DIR) / path
    try:
        raw = path.read_bytes()
        config = configparser.ConfigParser()
        config.optionxform = str
        config.read_string(raw.decode('utf-8-sig'))
        content = {section: {key: [item.strip() for item in value.split(',') if item.strip()]
                             for key, value in config.items(section)}
                   for section in config.sections()}
        return {'content': content, 'sha256': hashlib.sha256(raw).hexdigest()}
    except (OSError, UnicodeError, configparser.Error):
        return {'error': '软件策略文件无法读取或格式无效。', 'sha256': ''}


def _task_context_for_profile(profile):
    from net.inspections.issues import configuration_snapshot, DEVICE_PROJECTS
    issue_project = DEVICE_PROJECTS.get(profile.device_type) if isinstance(profile, InspectionProfile) else 'computers'
    issue_policy, issue_thresholds = configuration_snapshot(issue_project)
    from net.alerts.routing import snapshot_routing
    routing = snapshot_routing(profile)
    if isinstance(profile, InspectionProfile):
        return (
            TaskRun.TaskType.INSPECTION,
            profile.device_type,
            profile.selected_items,
            {
                'id': str(profile.pk),
                'name': profile.name,
                'device_type': profile.device_type,
                'selected_items': list(profile.selected_items),
                'target_selector': profile.target_selector,
                'timeout_seconds': profile.timeout_seconds,
                'concurrent_workers': profile.concurrent_workers,
                'record_retention': profile.record_retention,
                'alert_policy_mode': routing['mode'],
                'alert_routing': routing,
                'issue_severity_overrides': issue_policy,
                'issue_project': issue_project,
                'issue_thresholds': issue_thresholds,
            },
        )
    if isinstance(profile, ComputerAnalysisProfile):
        return (
            TaskRun.TaskType.COMPUTER_ANALYSIS,
            TaskTargetRun.TargetType.COMPUTER_LOG,
            profile.analysis_items,
            {
                'id': str(profile.pk),
                'name': profile.name,
                'analysis_items': list(profile.analysis_items),
                'matching_mode': profile.matching_mode,
                'analysis_retention': profile.analysis_retention,
                'software_policy_path': profile.software_policy_path,
                'software_policy_mode': profile.software_policy_mode,
                'software_policy_snapshot': software_policy_snapshot(profile.software_policy_path),
                'minimum_windows_release': profile.minimum_windows_release,
                'defender_update_max_days': profile.defender_update_max_days,
                'defender_scan_max_days': profile.defender_scan_max_days,
                'patch_max_days': profile.patch_max_days,
                'uptime_max_hours': profile.uptime_max_hours,
                'disk_max_percent': profile.disk_max_percent,
                'cpu_max_percent': profile.cpu_max_percent,
                'cpu_temperature_max_celsius': profile.cpu_temperature_max_celsius,
                'site_ip_prefixes': profile.site_ip_prefixes,
                'memory_max_percent': profile.memory_max_percent,
                'kms_servers': list(profile.kms_servers),
                'concurrent_workers': profile.concurrent_workers,
                'alert_policy_mode': routing['mode'],
                'alert_routing': routing,
                'issue_severity_overrides': issue_policy,
                **issue_thresholds,
            },
        )
    raise ValidationError({'profile': '必须提供已保存的巡检或日志分析配置。'})


def _normalize_target_ids(target_ids, expected_target_type):
    if isinstance(target_ids, (str, bytes)) or not hasattr(target_ids, '__iter__'):
        raise ValidationError({'target_ids': '目标必须是非空的 ID 列表。'})
    normalized = []
    for target in target_ids:
        if isinstance(target, Mapping):
            declared_type = target.get('target_type', expected_target_type)
            if declared_type != expected_target_type:
                raise ValidationError({
                    'target_type': '目标类型必须与任务配置的设备类型一致。',
                })
            target_id = target.get('target_id', target.get('id'))
            supplied_snapshot = target.get(
                'target_snapshot', target.get('snapshot'),
            )
            if supplied_snapshot is not None and not isinstance(
                supplied_snapshot, Mapping,
            ):
                raise ValidationError({'target_snapshot': '目标快照必须是 JSON 对象。'})
            if supplied_snapshot is not None:
                _json_object_copy(supplied_snapshot, 'target_snapshot')
        else:
            target_id = target
        normalized.append(str(target_id) if target_id is not None else '')
    if not normalized or any(not target_id for target_id in normalized):
        raise ValidationError({'target_ids': '至少需要一个有效目标。'})
    if len(normalized) != len(set(normalized)):
        raise ValidationError({'target_ids': '目标不能重复。'})
    return sorted(normalized)


def _target_snapshot(target, fields):
    snapshot = {'id': str(target.pk)}
    # API connection metadata is immutable only for Sangfor targets.  Keeping
    # it off conventional SSH/SNMP snapshots preserves their established schema.
    if getattr(target, 'connection_type', '') == 'sangfor_api':
        target.clean()  # Reject credentials embedded in an endpoint before freezing it.
        fields = (*fields, 'api_url', 'verify_ssl')
    for field_name in fields:
        value = getattr(target, field_name)
        snapshot[field_name] = (
            value.isoformat() if hasattr(value, 'isoformat') else (str(value) if field_name == 'computer_id' else value)
        )
    return snapshot


def _json_object_copy(value, field_name):
    if not isinstance(value, Mapping):
        raise ValidationError({field_name: '必须是 JSON 对象。'})
    try:
        return json.loads(json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
        ))
    except (TypeError, ValueError) as exc:
        raise ValidationError({field_name: '必须可序列化为 JSON。'}) from exc


def _validated_target_inputs(profile, target_ids, selected_items, *, context=None):
    task_type, target_type, profile_items, profile_snapshot = (
        context if context is not None else _task_context_for_profile(profile)
    )
    if profile.pk is None:
        raise ValidationError({'profile': '配置必须先保存。'})
    if not profile.is_enabled:
        raise ValidationError({'profile': '已停用的配置不能创建任务。'})
    try:
        profile.full_clean()
    except ValidationError as exc:
        raise ValidationError({'profile': exc.message_dict}) from exc
    if any(item not in profile_items for item in selected_items):
        raise ValidationError({'selected_items': '只能选择配置已启用的检查项目。'})

    model, snapshot_fields = _ASSET_SPECS[target_type]
    target_id_list = _normalize_target_ids(target_ids, target_type)
    try:
        database_ids = [model._meta.pk.to_python(target_id) for target_id in target_id_list]
    except (TypeError, ValueError, ValidationError) as exc:
        raise ValidationError({'target_ids': '目标 ID 格式无效。'}) from exc
    records = model.objects.in_bulk(database_ids)
    if len(records) != len(target_id_list):
        found = {str(primary_key) for primary_key in records}
        missing = [target_id for target_id in target_id_list if target_id not in found]
        raise ValidationError({'target_ids': f'目标不存在: {", ".join(missing)}'})
    records_by_id = {str(primary_key): record for primary_key, record in records.items()}
    targets = [
        (target_id, _target_snapshot(records_by_id[target_id], snapshot_fields))
        for target_id in target_id_list
    ]
    if isinstance(profile, InspectionProfile):
        from net.devices.collection_profiles import collection_settings_for_assets
        from net.inspections.issues import DEVICE_PROJECTS
        all_settings = collection_settings_for_assets(DEVICE_PROJECTS[target_type], records_by_id.values())
        for target_id, snapshot in targets:
            effective = all_settings[target_id]
            if effective:
                snapshot['collection_settings'] = effective
    return task_type, target_type, profile_snapshot, targets


def _validate_target_before_enqueue(target):
    """Run every target contract that does not require the new task row yet."""
    target.clean_fields(exclude={'task'})
    target.clean()
    target.validate_unique(exclude={'task'})
    target.validate_constraints(exclude={'task'})


def enqueue_task(profile, target_ids, source, overrides=None, *, _frozen_parent=None):
    if not isinstance(profile, ComputerAnalysisProfile):
        return _enqueue_task(profile, target_ids, source, overrides, _frozen_parent=_frozen_parent)
    from net.models import Computer
    from net.devices.pc.analysis_scope import latest_logs
    from net.inspections.executor import _database_guard
    selected_ids = _normalize_target_ids(target_ids, TaskTargetRun.TargetType.COMPUTER_LOG)
    with _database_guard(), transaction.atomic():
        ComputerAnalysisProfile.objects.select_for_update().get(pk=profile.pk)
        computer_ids = list(ComputerLogFile.objects.filter(pk__in=selected_ids).order_by('computer_id')
                            .values_list('computer_id', flat=True).distinct())
        if not computer_ids:
            raise ValidationError('没有可分析的数据库日志，请等待终端上报。')
        list(Computer.objects.select_for_update().filter(pk__in=computer_ids).order_by('pk').values_list('pk', flat=True))
        if TaskTargetRun.objects.filter(task__analysis_profile=profile,
                task__status__in=TaskRun.ACTIVE_STATUSES, target_type='computer_log',
                target_snapshot__computer_id__in=[str(pk) for pk in computer_ids]).exists():
            raise ValidationError('当前配置已有这些 PC 的活动分析任务，请等待完成。')
        ids = list(latest_logs(computer_ids).values_list('pk', flat=True))
        return _enqueue_task(profile, ids, source, overrides, _frozen_parent=_frozen_parent)


def _normalized_overrides(overrides):
    if overrides is None:
        return {}
    if not isinstance(overrides, Mapping):
        raise ValidationError({'overrides': '任务参数必须是 JSON 对象。'})
    overrides = dict(overrides)
    unsupported = set(overrides) - {
        'selected_items', 'parameters', 'available_at', 'schedule', 'requested_by',
    }
    if unsupported:
        raise ValidationError({'overrides': f'不支持的任务参数: {", ".join(sorted(unsupported))}'})
    return overrides


def _task_context(profile, frozen_parent):
    if frozen_parent is None:
        return _task_context_for_profile(profile)
    if isinstance(profile, InspectionProfile):
        return (TaskRun.TaskType.INSPECTION, profile.device_type,
                list(frozen_parent.selected_items_snapshot), frozen_parent.profile_snapshot)
    return (TaskRun.TaskType.COMPUTER_ANALYSIS, TaskTargetRun.TargetType.COMPUTER_LOG,
            list(frozen_parent.selected_items_snapshot), frozen_parent.profile_snapshot)


def _selected_items(overrides, profile_items):
    selected_items = overrides.get('selected_items', profile_items)
    if not isinstance(selected_items, list) or any(
        not isinstance(item, str) or not item.strip() for item in selected_items
    ) or len(selected_items) != len(set(selected_items)):
        raise ValidationError({'selected_items': '检查项目必须是无重复的非空字符串列表。'})
    if not selected_items:
        # 空列表过去能建出任务：服务器会正常连一次 SSH、循环为空、记 success。
        raise ValidationError({'selected_items': '检查项目不能为空。'})
    return selected_items


def _parameter_overrides(overrides):
    parameters = _json_object_copy(overrides.get('parameters', {}), 'parameters')
    available_at = overrides.get('available_at', timezone.now())
    if not isinstance(available_at, datetime) or timezone.is_naive(available_at):
        raise ValidationError({'available_at': '可执行时间必须使用带时区的时间。'})
    return parameters, available_at, overrides.get('schedule')


def _ensure_target_limit(target_ids):
    # 一次任务的目标数上限。原来逐条校验、逐条 save，没有上限，一个 5 万条的
    # 目标列表能在一个事务里把 worker 卡住。
    if isinstance(target_ids, (list, tuple, set)) and len(target_ids) > MAX_TARGETS_PER_TASK:
        raise ValidationError(
            {'target_ids': '一次最多添加 %d 个目标，当前 %d 个。'
                           % (MAX_TARGETS_PER_TASK, len(target_ids))})


def _include_config_backup(target_type, targets, selected_items, profile_snapshot):
    """Daily raw backups are independent of optional metric selection."""
    if target_type == TaskTargetRun.TargetType.NETWORK_DEVICE and any(
        snapshot.get('connection_type') != 'sangfor_api' for _target_id, snapshot in targets
    ):
        selected_items = list(dict.fromkeys([*selected_items, 'config_info']))
        profile_snapshot = dict(profile_snapshot, selected_items=selected_items)
    return selected_items, profile_snapshot


def _executable_targets(targets, selected_items, parameters):
    """Drop targets whose profile supports none of the selected items, and record why."""
    applicable = []
    skipped = []
    for target_id, snapshot in targets:
        supported = snapshot.get('collection_settings', {}).get('selected_items')
        # config_info 是入队时强加的每日配置备份，不是用户选中的巡检项。
        # 拿它参与判空会让「模板把所有指标标为不适用」永远判不出空集：
        # 任务照排、只采配置、记录还是成功，等于整批设备静默空转。
        optional = {item for item in selected_items if item != 'config_info'}
        if supported is not None and optional and not optional.intersection(
                {item for item in supported if item != 'config_info'}):
            skipped.append(target_id)
        else:
            applicable.append((target_id, snapshot))
    if not applicable:
        raise ValidationError({'selected_items': '当前设备没有适用于所选项目的巡检任务，请重新选择设备或项目。'})
    if skipped:
        parameters['inapplicable_target_ids'] = skipped
    return applicable


def _analysis_parameters(parameters, profile_snapshot, frozen_parent):
    from net.devices.pc.matching import personnel_snapshot
    # Legacy parents without a roster remain frozen to an empty roster.
    if frozen_parent is not None:
        roster = frozen_parent.parameters_snapshot.get('personnel_roster', [])
    elif profile_snapshot.get('matching_mode') == 'people':
        roster = personnel_snapshot(active_only=True)
    else:
        roster = personnel_snapshot()
    return _json_object_copy({**parameters, 'personnel_roster': roster}, 'parameters')


def _assign_scope_key(task, profile, target_scope_snapshot):
    task.scope_key = TaskRun.build_scope_key(
        task_type=task.task_type,
        profile_id=profile.pk,
        target_scope_snapshot=target_scope_snapshot,
    )
    task.active_scope_key = task.scope_key


def _ensure_scope_is_free(task):
    if TaskRun.objects.filter(active_scope_key=task.scope_key).exists():
        raise ValidationError({'target_ids': '相同配置和目标范围已有活动任务。'})


def _ensure_targets_are_idle(target_type, targets):
    # 目标级互斥只能靠显式预检：MariaDB 不支持带条件的唯一约束，
    # net_target_active_execution_scope_uniq 在这套部署上从未真正建过。
    keys = [f'{target_type}:{target_id}' for target_id, _ in targets]
    busy_targets = []
    for start in range(0, len(keys), TARGET_INSERT_BATCH):
        busy_targets.extend(TaskTargetRun.objects.filter(
            status__in=TaskRun.ACTIVE_STATUSES,
            execution_scope_key__in=keys[start:start + TARGET_INSERT_BATCH],
        ).values_list('target_id', flat=True)[:3])
        if busy_targets:
            break
    busy_targets = [str(target_id) for target_id in busy_targets]
    if busy_targets:
        raise ValidationError({'target_ids': (
            '以下设备正在被其他任务巡检，请等那次任务结束或换一批设备：'
            + '、'.join(busy_targets))})


def _build_target_runs(task, target_type, targets):
    target_runs = [
        TaskTargetRun(
            task=task,
            target_type=target_type,
            target_id=target_id,
            target_snapshot=snapshot,
            # 目标级执行互斥：同一台设备在同一时刻只能有一个活动任务在采它。
            # task 级 scope_key 含目标 id 列表，目标集合一变就换键，拦不住
            # 「A+B 和 A+C 同时跑、A 被采两次」这种情况。
            execution_scope_key=f'{target_type}:{target_id}',
        )
        for target_id, snapshot in targets
    ]
    for target in target_runs:
        _validate_target_before_enqueue(target)
    return target_runs


def _persist_task(task, target_runs):
    try:
        with transaction.atomic():
            task.save()
            if task.task_type == TaskRun.TaskType.DOMAIN_OPERATION:
                # 域控任务的目标行要逐条 save：那是唯一做敏感快照校验的路径
                # （TaskTargetRun.save 里对域控快照的检查），bulk_create 会绕过它。
                for target in target_runs:
                    target.save()
            else:
                TaskTargetRun.objects.bulk_create(
                    target_runs, batch_size=TARGET_INSERT_BATCH)
    except IntegrityError as exc:
        if TaskRun.objects.filter(active_scope_key=task.scope_key).exists():
            raise ValidationError({'target_ids': '相同配置和目标范围已有活动任务。'}) from exc
        busy = TaskTargetRun.objects.filter(
            status__in=TaskRun.ACTIVE_STATUSES,
            execution_scope_key__in=[row.execution_scope_key for row in target_runs],
        ).exists()
        if busy:
            raise ValidationError({
                'target_ids': '部分设备正在被其他任务巡检，请等那次任务结束或换一批设备。'}) from exc
        raise


def _enqueue_task(profile, target_ids, source, overrides=None, *, _frozen_parent=None):
    """Create one queued task with immutable profile and target snapshots."""
    overrides = _normalized_overrides(overrides)
    if source not in TaskRun.Source.values:
        raise ValidationError({'source': '任务来源无效。'})
    context = _task_context(profile, _frozen_parent)
    _task_type, _target_type, profile_items, _profile_snapshot = context
    selected_items = _selected_items(overrides, profile_items)
    parameters, available_at, schedule = _parameter_overrides(overrides)
    _ensure_target_limit(target_ids)
    task_type, target_type, profile_snapshot, targets = _validated_target_inputs(
        profile,
        target_ids,
        selected_items,
        context=context,
    )
    selected_items, profile_snapshot = _include_config_backup(
        target_type, targets, selected_items, profile_snapshot,
    )
    if task_type == TaskRun.TaskType.INSPECTION:
        targets = _executable_targets(targets, selected_items, parameters)
    target_scope_snapshot = {
        # Child context is inherited below, never re-resolved from live policy.
        'targets': [
            {'target_type': target_type, 'target_id': target_id}
            for target_id, _snapshot in targets
        ],
    }
    task_kwargs = {
        'task_type': task_type,
        'source': source,
        'inspection_profile': profile if task_type == TaskRun.TaskType.INSPECTION else None,
        'analysis_profile': profile if task_type == TaskRun.TaskType.COMPUTER_ANALYSIS else None,
        'schedule': schedule,
        'available_at': available_at,
        'profile_snapshot': _json_object_copy(
            _frozen_parent.profile_snapshot if _frozen_parent is not None else profile_snapshot, 'profile_snapshot'),
        'parameters_snapshot': parameters,
        'selected_items_snapshot': list(selected_items),
        'target_scope_snapshot': _json_object_copy(
            target_scope_snapshot,
            'target_scope_snapshot',
        ),
        'total_targets': len(targets),
    }
    if task_type == TaskRun.TaskType.COMPUTER_ANALYSIS:
        task_kwargs['parameters_snapshot'] = _analysis_parameters(
            parameters, profile_snapshot, _frozen_parent,
        )
    # 谁发起的决定谁能中断；定时和命令行发起的留空，只有超级管理员能停。
    task_kwargs['requested_by'] = overrides.get('requested_by') or None
    task = TaskRun(**task_kwargs)
    _assign_scope_key(task, profile, target_scope_snapshot)
    _ensure_scope_is_free(task)
    _ensure_targets_are_idle(target_type, targets)
    task.full_clean()
    _persist_task(task, _build_target_runs(task, target_type, targets))
    return task


def _queue_now(now):
    now = timezone.now() if now is None else now
    if not isinstance(now, datetime) or timezone.is_naive(now):
        raise ValidationError({'now': '必须使用带时区的时间。'})
    return now


# 过期租约每批恢复多少条任务，每批一个独立短事务。原来整个恢复跑在认领事务里，
# 一个 5000 目标的过期任务会让认领一路持有它的全部目标行锁到认领完成。
RECOVERY_BATCH = 20


def _locking_queryset(queryset):
    """行锁查询：支持 SKIP LOCKED 的后端不排在别人正在处理的行后面等。"""
    if connection.features.has_select_for_update_skip_locked:
        return queryset.select_for_update(skip_locked=True)
    return queryset.select_for_update()


def _recover_expired_batch(now):
    """恢复至多 RECOVERY_BATCH 条过期任务，本批在独立事务里提交。"""
    with transaction.atomic():
        expired = list(
            _locking_queryset(TaskRun.objects.filter(
                status=TaskRun.Status.RUNNING,
                lease_expires_at__lte=now,
            )).order_by('lease_expires_at', 'created_at', 'pk')[:RECOVERY_BATCH]
        )
        for task in expired:
            target_runs = list(
                _locking_queryset(task.target_runs).order_by('created_at', 'pk')
            )
            if target_runs and all(target_is_terminal(target) for target in target_runs):
                _finish_locked(task, now=now, target_runs=target_runs)
                _aggregate_domain_operation(task)
            elif task.attempt_count >= MAX_TASK_ATTEMPTS:
                for target in target_runs:
                    if target_is_terminal(target):
                        continue
                    target.status = TaskRun.Status.FAILED
                    target.finished_at = now
                    target.error_message = (
                        f'{target.error_message}\n' if target.error_message else ''
                    ) + '任务租约过期且已达到最大重试次数。'
                    save_target(target, {'status', 'finished_at', 'error_message'})
                _finish_locked(task, now=now, target_runs=target_runs)
                _aggregate_domain_operation(task)
            else:
                for target in target_runs:
                    if target.status == TaskRun.Status.RUNNING:
                        target.status = TaskRun.Status.QUEUED
                        target.started_at = None
                        save_target(target, {'status', 'started_at'})
                task.status = TaskRun.Status.QUEUED
                task.worker_id = ''
                task.lease_expires_at = None
                task.available_at = now
                save_task(task, {
                    'status', 'worker_id', 'lease_expires_at', 'available_at',
                })
        return len(expired)


def _aggregate_domain_operation(task):
    """Keep a domain audit envelope terminal when lease recovery finishes its task."""
    if task.task_type != TaskRun.TaskType.DOMAIN_OPERATION:
        return None
    from net.domain.executor import aggregate_domain_operation

    return aggregate_domain_operation(task)


def claim_next_task(worker_id, lease_seconds, now=None, task_type=None):
    """Claim the oldest available task with an exclusive database lease."""
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValidationError({'worker_id': 'Worker 标识不能为空。'})
    require_positive_int(lease_seconds, 'lease_seconds')
    if task_type is not None and task_type not in TaskRun.TaskType.values:
        raise ValidationError({'task_type': '任务类型无效。'})
    now = _queue_now(now)
    # 恢复走自己的短事务：认领事务里只剩「选中那一行」的锁。
    recover_expired_tasks(now)
    with transaction.atomic():
        candidates = _locking_queryset(TaskRun.objects.filter(
            status=TaskRun.Status.QUEUED,
            available_at__lte=now,
        ))
        if task_type is not None:
            candidates = candidates.filter(task_type=task_type)
        task = candidates.order_by('available_at', 'created_at', 'pk').first()
        if task is None:
            return None
        task.status = TaskRun.Status.RUNNING
        task.started_at = now
        task.worker_id = worker_id.strip()
        task.lease_expires_at = now + timedelta(seconds=lease_seconds)
        task.attempt_count += 1
        save_task(task, {
            'status', 'started_at', 'worker_id', 'lease_expires_at', 'attempt_count',
        })
        return task


_MYSQL_RETRYABLE = frozenset({1205, 1213})       # lock wait timeout / deadlock found
_POSTGRES_RETRYABLE = frozenset({'40001', '40P01'})  # serialization_failure / deadlock_detected


def is_transient_lock_error(error):
    """这次失败是不是「撞上锁了，重试就能过去」。

    原来只认 SQLite 的 BUSY/LOCKED。可这套代码生产跑在 MariaDB 上：MySQL 的
    锁等待超时(1205)与死锁(1213)、PostgreSQL 的序列化失败(40001)与死锁(40P01)
    都是一过性冲突，却会被当成真失败——Worker 在高并发下把本来能完成的任务
    记成 failed。三种后端按各自的错误码判定，别的一律不重试。
    """
    if not isinstance(error, OperationalError):
        return False
    vendor = connection.vendor
    cause = getattr(error, '__cause__', None)
    if vendor == 'sqlite':
        code = getattr(cause, 'sqlite_errorcode', None)
        if code is not None:
            return (code & 255) in (5, 6)  # SQLITE_BUSY / SQLITE_LOCKED, incl. extended.
        return str(error).lower().startswith((
            'database is locked', 'database table is locked', 'database schema is locked',
        ))
    # Django 包装异常时用原始 args 构造，并把它挂在 __cause__ 上；直接
    # raise OperationalError(1205, ...) 这类写法则只有自身 args。两处都看。
    if vendor == 'mysql':
        args = getattr(cause, 'args', None) or getattr(error, 'args', ()) or ()
        return bool(args) and args[0] in _MYSQL_RETRYABLE
    if vendor == 'postgresql':
        pgcode = getattr(cause, 'pgcode', None)
        if pgcode is None:
            args = getattr(cause, 'args', None) or getattr(error, 'args', ()) or ()
            pgcode = args[0] if args else None
        return str(pgcode) in _POSTGRES_RETRYABLE
    return False


# 旧名字在仓库里用得多，改成 is_transient_lock_error 后保留一层薄别名会让人
# 继续写错后端假设。直接替换全部调用点，不留这个名字。


def renew_lease(task_id, worker_id, lease_seconds):
    """Extend a live task lease only for its current owner."""
    if not isinstance(worker_id, str) or not worker_id.strip():
        return False
    require_positive_int(lease_seconds, 'lease_seconds')
    try:
        normalized_task_id = TaskRun._meta.pk.to_python(task_id)
    except (TypeError, ValueError, ValidationError):
        return False
    for attempt in range(3):
        now = timezone.now()
        try:
            # Only the lease changes: no snapshot/state transition is involved.
            # A single conditional write avoids SQLite's read-to-write upgrade.
            # Database time also fences leases that expire while waiting for a lock.
            return bool(TaskRun.objects.filter(
                pk=normalized_task_id, status=TaskRun.Status.RUNNING,
                worker_id=worker_id.strip(), lease_expires_at__gt=now,
            ).filter(lease_expires_at__gt=Now()).update(
                lease_expires_at=now + timedelta(seconds=lease_seconds),
            ))
        except OperationalError as exc:
            # Never retry inside a caller's transaction or replay external work.
            if not is_transient_lock_error(exc) or connection.in_atomic_block or attempt == 2:
                raise
            time.sleep(0.1 * (attempt + 1))


def cancel_task(task_id, *, now=None):
    """Atomically cancel active work and fence its current Worker lease."""
    if now is not None:
        now = _queue_now(now)
    try:
        normalized_task_id = TaskRun._meta.pk.to_python(task_id)
    except (TypeError, ValueError, ValidationError):
        raise ValidationError({'task_id': '任务 ID 无效。'}) from None
    for attempt in range(3):
        try:
            return _cancel_task_once(normalized_task_id, now=now)
        except OperationalError as exc:
            # Retry the whole rolled-back transaction, never a caller's transaction.
            if not is_transient_lock_error(exc) or connection.in_atomic_block or attempt == 2:
                raise
            time.sleep(0.1 * (attempt + 1))


def _cancel_task_once(normalized_task_id, *, now):
    with transaction.atomic():
        if connection.vendor == 'sqlite':
            # SQLite ignores select_for_update. Acquire its write lock before
            # reading, avoiding a read-to-write upgrade deadlock with the Worker.
            TaskRun.objects.filter(
                pk=normalized_task_id, status__in=TaskRun.ACTIVE_STATUSES,
            ).update(lease_expires_at=F('lease_expires_at'))
        task = TaskRun.objects.select_for_update().filter(pk=normalized_task_id).first()
        if task is None:
            raise ValidationError({'task_id': '任务不存在。'})
        if task.status not in TaskRun.ACTIVE_STATUSES:
            raise ValidationError({'status': '任务已经结束，不能重复结束。'})
        now = _queue_now(now)
        targets = list(
            task.target_runs.select_for_update().order_by('created_at', 'pk')
        )
        for target in targets:
            if target_is_terminal(target):
                continue
            target.status = TaskRun.Status.CANCELLED
            target.finished_at = now
            if not target.error_message:
                target.error_message = '任务已由用户手动结束。'
            save_target(target, {'status', 'finished_at', 'error_message'})

        statuses = [target.status for target in targets]
        task.status = TaskRun.Status.CANCELLED
        task.progress = 100
        task.completed_targets = len(targets)
        task.successful_targets = statuses.count(TaskRun.Status.SUCCESS)
        task.failed_targets = sum(
            status in {TaskRun.Status.FAILED, TaskRun.Status.PARTIAL}
            for status in statuses
        )
        task.finished_at = now
        task.lease_expires_at = None
        task.error_summary = '任务已由用户手动结束。'
        save_task(task, {
            'status', 'progress', 'completed_targets', 'successful_targets',
            'failed_targets', 'finished_at', 'lease_expires_at', 'error_summary',
        })

        if task.task_type == TaskRun.TaskType.DOMAIN_OPERATION:
            # DomainOperationSecret is not re-exported by net.models; this import
            # used to raise ImportError on every domain-operation path.
            from net.models.domain import DomainOperation, DomainOperationSecret

            operation = DomainOperation.objects.select_for_update().filter(
                task_id=task.pk,
            ).first()
            if operation is not None:
                DomainOperationSecret.objects.filter(operation=operation).delete()
                operation.status = DomainOperation.Status.CANCELLED
                operation.started_at = task.started_at
                operation.finished_at = now
                operation.save(update_fields={
                    'status', 'started_at', 'finished_at', 'updated_at',
                })
        return task


def recover_expired_tasks(now=None):
    """Release expired leases or terminally fail tasks that exhausted retries.

    每批 RECOVERY_BATCH 条各自提交：恢复量再大也不会变成一个覆盖所有过期
    行（及其目标行）的长事务。
    """
    now = _queue_now(now)
    recovered = 0
    while True:
        count = _recover_expired_batch(now)
        recovered += count
        if count < RECOVERY_BATCH:
            return recovered


def _finish_locked(task, *, now, target_runs=None):
    if task.status in TaskRun.TERMINAL_STATUSES:
        return task
    if task.status != TaskRun.Status.RUNNING:
        raise ValidationError({'status': '只能汇总运行中的任务。'})
    target_runs = (
        list(task.target_runs.select_for_update().order_by('created_at', 'pk'))
        if target_runs is None else target_runs
    )
    for target in target_runs:
        target.full_clean()
    unfinished = [target for target in target_runs if not target_is_terminal(target)]
    if unfinished:
        raise ValidationError({'target_runs': '仍有目标尚未结束，不能汇总任务。'})
    successes = sum(
        target.status == TaskRun.Status.SUCCESS for target in target_runs
    )
    partials = sum(
        target.status == TaskRun.Status.PARTIAL for target in target_runs
    )
    failures = sum(target_failed(target) for target in target_runs)
    if not target_runs:
        # 空目标集不能算成功：0 == 0 会让一个什么都没跑的任务显示 100% 正常。
        # 只有手工造出 total_targets=0 的运行中任务能走到这里。
        status = TaskRun.Status.FAILED
    elif successes == len(target_runs):
        status = TaskRun.Status.SUCCESS
    elif successes or partials:
        status = TaskRun.Status.PARTIAL
    else:
        status = TaskRun.Status.FAILED
    task.status = status
    task.progress = 100
    task.completed_targets = len(target_runs)
    task.successful_targets = successes
    task.failed_targets = failures
    task.finished_at = now
    task.lease_expires_at = None
    task.error_summary = bounded_error_summary(target_runs)
    save_task(task, {
        'status', 'progress', 'completed_targets', 'successful_targets',
        'failed_targets', 'finished_at', 'lease_expires_at', 'error_summary',
    })
    return task


def finish_task(task_id, worker_id):
    """Aggregate a task only for the Worker holding its current live lease."""
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValidationError({'worker_id': 'Worker 标识不能为空。'})
    now = timezone.now()
    with transaction.atomic():
        task = TaskRun.objects.select_for_update().filter(pk=task_id).first()
        if task is None:
            raise ValidationError({'task_id': '任务不存在。'})
        if (
            task.status != TaskRun.Status.RUNNING
            or task.worker_id != worker_id.strip()
            or task.lease_expires_at is None
            or task.lease_expires_at <= now
        ):
            raise ValidationError({
                'worker_id': '只有持有当前有效租约的 Worker 才能完成任务。',
            })
        return _finish_locked(task, now=now)
