"""Fast Web entrypoints for the database-backed inspection task queue."""

from types import SimpleNamespace
from urllib.parse import urlsplit

from django.contrib import messages
from index.common.access import (
    admin_required,
    can_cancel_task,
    can_delete_profile,
    can_edit_profile,
    is_admin,
)
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError, transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from inspections.forms import (
    ComputerAnalysisProfileConfigForm,
    InspectionProfileConfigForm,
    ManualTaskForm,
    analysis_item_choices,
    inspection_item_choices,
)
from index.common.badges import status_tone
from index.common.form_json import form_errors, form_saved, wants_json
from index.common.table_payload import row_payloads, table_payload
from index.common.table_query import PAGE_SIZES, apply_table_filters, query_without_page
from index.common.table_registry import get_table_definition, project_record_definition
from pc.software_policy import (
    software_policy_target,
    store_software_policy_upload,
)
from net.models import (
    TASK_HISTORY_RETENTION_CHOICES,
    TASK_HISTORY_RETENTION_DAYS,
    TaskHistoryConfig,
    ComputerAnalysisProfile,
    ComputerLogFile,
    InspectionProfile,
    WeakCurrentDevice,
    Network_Device,
    Schedule,
    Server,
    TaskRun,
)
from net.inspections.budget import limit as session_limit, parse_limit
from net.inspections.executor import _database_guard
from net.inspections.queue import cancel_task, enqueue_task, is_transient_lock_error
from net.devices.pc.analysis_scope import enqueue_latest_analysis


PROJECTS = {
    'networks': (InspectionProfile.DeviceType.NETWORK_DEVICE, Network_Device, 'networks'),
    'servers': (InspectionProfile.DeviceType.SERVER, Server, 'servers'),
    'weakcurrent': (InspectionProfile.DeviceType.WEAK_CURRENT, WeakCurrentDevice, 'weakcurrent'),
}


def _form_error_text(form):
    """把表单错误拼成一句能看懂的话，并且带上字段名。

    原来只拼 message，必填项没填时用户看到的是「配置未保存：该字段是必填项。」
    ——二十多个字段里是哪一个完全靠猜。带上是哪个字段的 label 才知道该补什么。
    """
    parts = []
    for name, field_messages in form.errors.items():
        field = form.fields.get(name)
        label = getattr(field, 'label', None) if field is not None else None
        for message in field_messages:
            parts.append('{}：{}'.format(label, message) if label else message)
    return '；'.join(parts)


def _safe_next(request, value, fallback):
    candidate = (value or '').strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        parsed = urlsplit(candidate)
        if parsed.path.startswith('/') and not parsed.path.startswith('//'):
            return candidate
    return fallback


def _remember_modal(request, kind):
    request.session['task_ui_modal'] = {'kind': kind}


def _take_modal_state(request):
    value = request.session.pop('task_ui_modal', {})
    return value if isinstance(value, dict) else {}


def _project_profiles(project_kind):
    if project_kind == 'computers':
        return ComputerAnalysisProfile.objects.filter(is_enabled=True).order_by('name', 'pk')
    if project_kind in PROJECTS:
        device_type, _model, _table = PROJECTS[project_kind]
        return InspectionProfile.objects.filter(
            is_enabled=True, device_type=device_type,
        ).order_by('name', 'pk')
    return InspectionProfile.objects.none()


def task_modal_context(request, project_kind, *, allow_target_selection=False, target_source='assets'):
    """Shared modal state for list/record pages without mutating state on GET."""
    if not is_admin(request.user):
        return {'task_default_profile': None}
    state = _take_modal_state(request)
    profiles = list(_project_profiles(project_kind))
    # 「默认配置」= 这个项目下最早创建的那条。它承载全局兜底参数，所以不许删；
    # 删掉之后新任务就没有可回落的配置了。不指定 task_profile 时也落在它上面，
    # 否则「打开弹窗看到的那条」和「不能删的那条」可能是两个不同的配置。
    first_created = min(profiles, key=lambda row: (row.created_at, str(row.pk))) if profiles else None
    default_profile = next(
        (profile for profile in profiles if str(profile.pk) == request.GET.get('task_profile')),
        first_created or (profiles[0] if profiles else None),
    )
    profile_is_default = bool(
        first_created is not None and default_profile is not None
        and first_created.pk == default_profile.pk
    )
    if project_kind == 'computers':
        item_choices = analysis_item_choices()
        action_label = '手动执行分析'
        config_label = '分析配置'
    elif project_kind in PROJECTS:
        item_choices = inspection_item_choices(PROJECTS[project_kind][0])
        action_label = '手动执行巡检'
        config_label = '巡检配置'
    else:
        item_choices = ()
        action_label = '手动执行巡检'
        config_label = '巡检配置'
    filter_values = [
        (key, value)
        for key, values in request.GET.lists()
        for value in values
        if key == 'target' or key.startswith('filter_')
    ]
    pc_upload_config = pc_upload_config_form = pc_analysis_form = None
    if project_kind == 'computers':
        from net.models import PCUploadConfig
        from pc.upload_config import PCUploadConfigForm
        pc_upload_config = PCUploadConfig.load()
        pc_upload_config_form = PCUploadConfigForm(instance=pc_upload_config)
        pc_analysis_form = ComputerAnalysisProfileConfigForm(
            instance=default_profile,
            schedule=_schedule_for_profile(default_profile) if default_profile else None,
            initial={'name': getattr(default_profile, 'name', 'PC 默认分析'),
                     'concurrent_workers': getattr(default_profile, 'concurrent_workers', 4)})
        from django import forms
        for field in pc_analysis_form.fields.values():
            if isinstance(field.widget, forms.CheckboxSelectMultiple):
                continue
            field.widget.attrs['class'] = ('form-check-input' if isinstance(field.widget, forms.CheckboxInput)
                                          else 'form-select' if isinstance(field.widget, forms.Select)
                                          else 'form-control')
        pc_analysis_form.fields['daily_time'].widget = forms.TimeInput(attrs={'type': 'time', 'class': 'form-control'})
        pc_analysis_form.fields['kms_servers_text'].widget.attrs['rows'] = 3
        pc_analysis_form.fields['site_ip_prefixes'].widget.attrs['rows'] = 3
        if not default_profile:
            defaults = ComputerAnalysisProfile()
            for name in ('minimum_windows_release', 'defender_update_max_days', 'defender_scan_max_days',
                         'patch_max_days', 'uptime_max_hours', 'cpu_max_percent', 'memory_max_percent', 'disk_max_percent',
                         'cpu_temperature_max_celsius', 'upload_interval_hours'):
                pc_analysis_form.initial[name] = getattr(defaults, name)
        if not pc_analysis_form.initial.get('interval_value'):
            pc_analysis_form.initial['interval_value'] = 30
    single_asset = None
    if allow_target_selection and project_kind in PROJECTS and request.GET.get('task_single_target'):
        try:
            single_asset = PROJECTS[project_kind][1].objects.get(pk=request.GET['task_single_target'])
        except (ValidationError, ValueError, PROJECTS[project_kind][1].DoesNotExist) as exc:
            raise Http404 from exc
    # 告警方式：从策略库里选一条策略，留空表示默认模板策略。
    task_alert_policies = []
    task_alert_policy_id = ''
    if project_kind in PROJECTS or project_kind == 'computers':
        from net.models import AlertPolicy
        from alerts.policy_ops import route_map
        chosen = getattr(default_profile, 'alert_policy', None)
        task_alert_policy_id = str(chosen.pk) if chosen is not None else ''
        for row in AlertPolicy.objects.exclude(
                default_slot=AlertPolicy.DEFAULT_SLOT).prefetch_related('channels').order_by('name'):
            channel = row.channels.order_by('name', 'pk').first()
            routes = route_map(row).get(str(channel.pk), {}) if channel else {}
            task_alert_policies.append({
                'policy': row,
                'channel': channel,
                'summary_template_id': routes.get('summary', ''),
                'device_template_id': routes.get('device', ''),
            })
    return {
        # 删除与编辑权限：超级管理员能删，管理员只能动自己建的配置。
        'profile_can_delete': can_delete_profile(request.user, default_profile),
        'profile_can_edit': can_edit_profile(request.user, default_profile),
        'profile_owner': getattr(getattr(default_profile, 'created_by', None), 'username', ''),
        'task_alert_policies': task_alert_policies,
        'task_alert_policy_id': task_alert_policy_id,
        'task_single_asset': single_asset,
        'pc_upload_config': pc_upload_config,
        'pc_upload_config_form': pc_upload_config_form,
        'pc_analysis_form': pc_analysis_form,
        'target_rule_form': (InspectionProfileConfigForm(device_type=PROJECTS[project_kind][0], instance=default_profile)
                             if project_kind in PROJECTS else None),
        'task_project_kind': project_kind,
        'task_target_source': target_source,
        'task_selected_ids': request.GET.get('task_targets', '').split(','),
        'task_target_mode': request.GET.get('task_mode', 'all'),
        'task_profiles': profiles,
        'task_default_profile': default_profile,
        'profile_is_default': profile_is_default,
        # 弹窗回显与信号量共用同一个解析，页面显示的值就是实际限流的值。
        'ssh_concurrency': session_limit(),
        'task_default_items': (
            default_profile.analysis_items
            if isinstance(default_profile, ComputerAnalysisProfile)
            else (default_profile.selected_items if default_profile is not None else [])
        ),
        'task_default_schedule': (
            _schedule_for_profile(default_profile)
            if default_profile is not None else None
        ),
        'task_device_type': (
            PROJECTS[project_kind][0] if project_kind in PROJECTS else ''
        ),
        'task_item_choices': item_choices,
        'task_filter_values': filter_values,
        'task_action_label': action_label,
        'task_config_label': config_label,
        'task_modal_auto_open': (state.get('kind') or request.GET.get('task_modal')) == 'run',
        'profile_modal_auto_open': (state.get('kind') or request.GET.get('task_modal')) == 'profile',
        # Only asset tables expose checkboxes whose IDs match queue targets.
        # Record rows and Computer assets are not direct task target IDs.
        'task_allow_target_selection': (
            allow_target_selection and project_kind in PROJECTS
        ),
    }


def _profile_from_post(value):
    try:
        return InspectionProfile.objects.filter(pk=value).first() or (
            ComputerAnalysisProfile.objects.filter(pk=value).first()
        )
    except (ValidationError, ValueError, TypeError):
        return None


def _filtered_queryset(post_data, profile):
    """Apply the exact allowlisted table filters submitted from the open page."""
    request = SimpleNamespace(GET=post_data)
    if isinstance(profile, ComputerAnalysisProfile):
        source = ComputerLogFile.objects.filter(retained=True)
        definition = get_table_definition('computer_logs')
    else:
        _device_type, model, table_key = next(
            project for project in PROJECTS.values()
            if project[0] == profile.device_type
        )
        # 停用的设备不在可巡检范围内，筛选时也不该出现——否则「筛选」和
        # 「全部资产」两种口径会给出不同的可执行集合。
        source = model.objects.filter(is_enabled=True)
        definition = get_table_definition(table_key)
    return apply_table_filters(
        request, source, definition, include_legacy_status=False,
    )


def _target_ids_from_request(post_data, profile, target_mode):
    if target_mode == 'filtered' and post_data.get('target_source') == 'records' and isinstance(profile, InspectionProfile):
        from .records import _infrastructure_records
        kind = next(key for key, value in PROJECTS.items() if value[0] == profile.device_type)
        rows, _state = apply_table_filters(
            SimpleNamespace(GET=post_data),
            _infrastructure_records(kind, target=post_data.get('target', '')),
            project_record_definition(kind),
        )
        ids = {str(row['target_id']) for row in rows if row['target_id'] is not None}
        model = PROJECTS[kind][1]
        target_ids = list(model.objects.filter(pk__in=ids).order_by('pk').values_list('pk', flat=True))
        if not target_ids:
            raise ValidationError({'target_ids': '目标范围没有可执行对象。'})
        return target_ids
    filtered, state = _filtered_queryset(post_data, profile)
    if target_mode == 'all':
        if isinstance(profile, ComputerAnalysisProfile):
            source = ComputerLogFile.objects.filter(retained=True)
        else:
            _device_type, source, _table_key = next(
                project for project in PROJECTS.values()
                if project[0] == profile.device_type
            )
            # 停用的设备已经不在用了，拉进任务只会白跑一趟再留一条失败告警。
            # 历史结果和配置备份仍留在库里，只是不再产生新的。
            source = source.objects.filter(is_enabled=True)
        target_ids = list(source.order_by('pk').values_list('pk', flat=True))
    elif target_mode == 'filtered':
        if not state['filters']:
            raise ValidationError({'target_mode': '当前没有有效筛选条件，请选择全部资产。'})
        target_ids = list(filtered.values_list('pk', flat=True))
    elif target_mode == 'selected':
        selected_ids = [value for value in post_data.getlist('target_ids') if value]
        if not selected_ids:
            raise ValidationError({'target_ids': '请至少选择一个目标。'})
        allowed_ids = {str(value) for value in filtered.values_list('pk', flat=True)}
        if any(str(value) not in allowed_ids for value in selected_ids):
            raise ValidationError({'target_ids': '所选目标不在当前筛选范围内。'})
        target_ids = selected_ids
    else:
        raise ValidationError({'target_mode': '目标范围模式无效。'})
    if not target_ids:
        raise ValidationError({'target_ids': '目标范围没有可执行对象。'})
    return target_ids


@admin_required
@require_POST
def single_device_task_create(request, kind, pk):
    if kind not in PROJECTS:
        raise Http404
    device_type, model, _table = PROJECTS[kind]
    asset = get_object_or_404(model, pk=pk)
    profile = _profile_from_post(request.POST.get('profile_id'))
    if not isinstance(profile, InspectionProfile) or not profile.is_enabled or profile.device_type != device_type:
        profile = None
    fallback = reverse('asset_list', kwargs={'kind': kind}) + f'?task_modal=run&task_single_target={asset.pk}'
    if profile is None:
        messages.error(request, '请选择该设备类型的启用巡检配置。')
        return redirect(fallback)
    try:
        # The URL owns the target. Posted ranges can never expand a row task.
        task = enqueue_task(profile, [asset.pk], TaskRun.Source.MANUAL,
                            overrides={'requested_by': request.user})
    except ValidationError as exc:
        messages.error(request, '任务未创建：' + '；'.join(exc.messages))
        return redirect(fallback)
    messages.success(request, '单台巡检已入队，共 1 个目标。')
    return redirect('task_detail', pk=task.pk)


@require_POST
def manual_task_create(request):
    fallback = reverse('index')
    next_url = _safe_next(request, request.POST.get('next'), fallback)
    profile = _profile_from_post(request.POST.get('profile_id'))
    if profile is None or not profile.is_enabled:
        messages.error(request, '请选择一个启用的任务配置。')
        _remember_modal(request, 'run')
        return redirect(next_url)
    if request.POST.get('single_target_id') and not request.POST.get('target_mode'):
        messages.error(request, '单台巡检范围丢失，请从设备列表重新打开。')
        return redirect(next_url)
    if not request.POST.get('target_mode'):
        try:
            if isinstance(profile, ComputerAnalysisProfile):
                task = enqueue_latest_analysis(
                    profile, TaskRun.Source.MANUAL,
                    overrides={'requested_by': request.user})
            else:
                from net.inspections.schedules import _selected_target_ids
                task = enqueue_task(
                    profile,
                    _selected_target_ids(profile),
                    TaskRun.Source.MANUAL,
                    overrides={'requested_by': request.user},
                )
        except ValidationError as exc:
            messages.error(request, '任务未创建：' + '；'.join(exc.messages))
            _remember_modal(request, 'run')
            return redirect(next_url)
        messages.success(request, f'任务已入队，共 {task.total_targets} 个目标。')
        return redirect('task_detail', pk=task.pk)
    single_target_id = request.POST.get('single_target_id')
    if single_target_id and (request.POST.get('target_mode') != 'selected' or request.POST.getlist('target_ids') != [single_target_id]):
        messages.error(request, '任务未创建：单设备巡检只能包含当前设备。')
        _remember_modal(request, 'run')
        return redirect(next_url)
    if request.POST.get('target_mode') == 'selected' and not request.POST.getlist('selected_items') and isinstance(profile, InspectionProfile):
        try:
            task = enqueue_task(profile, _target_ids_from_request(request.POST, profile, 'selected'),
                                TaskRun.Source.MANUAL, overrides={'requested_by': request.user})
        except ValidationError as exc:
            messages.error(request, '任务未创建：' + '；'.join(exc.messages))
            _remember_modal(request, 'run')
            return redirect(next_url)
        messages.success(request, f'任务已入队，共 {task.total_targets} 个目标。')
        return redirect('task_detail', pk=task.pk)
    form = ManualTaskForm(request.POST, profile=profile)
    if not form.is_valid():
        messages.error(request, '任务未创建：' + _form_error_text(form))
        _remember_modal(request, 'run')
        return redirect(next_url)

    cleaned = form.cleaned_data
    overrides = {'selected_items': cleaned['selected_items'],
                 'requested_by': request.user}
    if cleaned.get('concurrent_workers') is not None:
        overrides['parameters'] = {
            'concurrent_workers': cleaned['concurrent_workers'],
        }
    try:
        if isinstance(profile, ComputerAnalysisProfile):
            task = enqueue_latest_analysis(profile, TaskRun.Source.MANUAL, overrides=overrides)
        else:
            target_ids = _target_ids_from_request(request.POST, profile, cleaned['target_mode'])
            task = enqueue_task(profile, target_ids, TaskRun.Source.MANUAL, overrides=overrides)
    except ValidationError as exc:
        messages.error(request, '任务未创建：' + '；'.join(exc.messages))
        _remember_modal(request, 'run')
        return redirect(next_url)
    messages.success(request, f'任务已入队，共 {task.total_targets} 个目标。')
    return redirect('task_detail', pk=task.pk)


def _schedule_for_profile(profile):
    if isinstance(profile, InspectionProfile):
        return Schedule.objects.filter(inspection_profile=profile).order_by('created_at', 'pk').first()
    return Schedule.objects.filter(analysis_profile=profile).order_by('created_at', 'pk').first()


def _save_schedule(profile, form):
    schedule = _schedule_for_profile(profile)
    timing_fields = ('is_enabled', 'kind', 'interval_value', 'interval_unit', 'daily_time')
    previous = tuple(getattr(schedule, key) for key in timing_fields) if schedule else None
    if not form.cleaned_data['schedule_enabled']:
        if schedule is not None and schedule.is_enabled:
            schedule.is_enabled = False
            schedule.save(update_fields=['is_enabled', 'updated_at'])
        return
    schedule = schedule or Schedule()
    schedule.inspection_profile = profile if isinstance(profile, InspectionProfile) else None
    schedule.analysis_profile = profile if isinstance(profile, ComputerAnalysisProfile) else None
    schedule.kind = form.cleaned_data['schedule_kind']
    schedule.is_enabled = True
    if schedule.kind == Schedule.Kind.INTERVAL:
        schedule.interval_value = form.cleaned_data['interval_value']
        schedule.interval_unit = form.cleaned_data['interval_unit']
        schedule.daily_time = None
    else:
        schedule.interval_value = None
        schedule.interval_unit = ''
        schedule.daily_time = form.cleaned_data['daily_time']
    schedule.full_clean()
    if previous != tuple(getattr(schedule, key) for key in timing_fields):
        from net.inspections.schedules import next_run_at
        schedule.next_run_at = next_run_at(schedule, timezone.now())
    schedule.save()


def _save_session_limit(post):
    """页面「巡检配置」里的全局会话上限；留空或越界按没填处理，回落环境变量。"""
    if 'ssh_concurrency' not in post:
        return
    TaskHistoryConfig.objects.update_or_create(
        pk=1, defaults={'ssh_concurrency': parse_limit(post.get('ssh_concurrency'))})


def _save_profile(profile, form):
    if not profile._state.adding:
        profile = type(profile).objects.select_for_update().get(pk=profile.pk)
    for field, value in form.profile_values().items():
        setattr(profile, field, value)
    profile.full_clean()
    profile.save()
    _save_schedule(profile, form)
    return profile


@require_POST
def inspection_profile_configure(request):
    # SQLite needs process serialization before the first read; other databases
    # serialize the profile and its schedule using the row lock in _save_profile.
    with _database_guard():
        return _inspection_profile_configure(request)


def _save_alert_policy(request, profile):
    """巡检配置里选「用哪条告警策略」。

    没提交 alert_policy 就完全不动 —— 否则每次保存巡检参数都会把已经选好的
    策略清掉。空值表示默认模板策略。
    """
    if 'alert_policy' not in request.POST:
        return
    from net.models import AlertPolicy
    value = (request.POST.get('alert_policy') or '').strip()
    if not value:
        profile.alert_policy = None
    else:
        try:
            profile.alert_policy = AlertPolicy.objects.get(pk=value)
        except (AlertPolicy.DoesNotExist, ValidationError) as exc:
            raise ValidationError('选择的告警策略不存在。') from exc
    profile.save(update_fields=['alert_policy'])


def _inspection_profile_configure(request):
    next_url = _safe_next(request, request.POST.get('next'), reverse('index'))
    existing = None
    if request.POST.get('profile_id'):
        existing = get_object_or_404(InspectionProfile, pk=request.POST['profile_id'])
        if not can_edit_profile(request.user, existing):
            error = '只有创建人本人或超级管理员可以修改这条配置。'
            if wants_json(request):
                return form_errors([error], next_url)
            messages.error(request, error)
            _remember_modal(request, 'profile')
            return redirect(next_url)
        device_type = existing.device_type
    else:
        device_type = request.POST.get('device_type', '')
        if device_type not in InspectionProfile.DeviceType.values:
            if wants_json(request):
                return form_errors(['请选择要配置的巡检项目。'], next_url)
            messages.error(request, '请选择要配置的巡检项目。')
            _remember_modal(request, 'profile')
            return redirect(next_url)
    form = InspectionProfileConfigForm(
        request.POST, device_type=device_type, instance=existing,
        schedule=_schedule_for_profile(existing) if existing else None,
    )
    if not form.is_valid():
        error = '配置未保存：' + _form_error_text(form)
        if wants_json(request):
            return form_errors([error], next_url)
        messages.error(request, error)
        _remember_modal(request, 'profile')
        return redirect(next_url)
    try:
        with transaction.atomic():
            profile = existing or InspectionProfile(device_type=device_type)
            profile = _save_profile(profile, form)
            if existing is None:
                profile.created_by = request.user
                profile.save(update_fields=['created_by'])
            _save_session_limit(request.POST)
            _save_alert_policy(request, profile)
    except ValidationError as exc:
        if wants_json(request):
            return form_errors(exc.messages, next_url)
        messages.error(request, '配置未保存：' + '；'.join(exc.messages))
        _remember_modal(request, 'profile')
        return redirect(next_url)
    if wants_json(request):
        return form_saved(f'已保存“{profile.name}”的巡检配置。', next_url)
    messages.success(request, f'已保存“{profile.name}”的巡检配置。')
    _remember_modal(request, 'profile')
    return redirect(next_url)


@require_POST
@require_POST
def inspection_profile_delete(request):
    """删除巡检配置。只有超级管理员可以删：管理员能建能改自己的，但不能删。"""
    with _database_guard():
        next_url = _safe_next(request, request.POST.get('next'), reverse('index'))
        profile = get_object_or_404(InspectionProfile, pk=request.POST.get('profile_id'))
        if not can_delete_profile(request.user, profile):
            error = '只有超级管理员可以删除巡检配置。'
            if wants_json(request):
                return form_errors([error], next_url)
            messages.error(request, error)
            return redirect(next_url)
        name = profile.name
        from django.db.models.deletion import ProtectedError
        try:
            with transaction.atomic():
                profile.delete()
        except ProtectedError:
            error = f'“{name}”已被历史任务引用，不能删除。'
            if wants_json(request):
                return form_errors([error], next_url)
            messages.error(request, error)
            return redirect(next_url)
        if wants_json(request):
            return form_saved(f'已删除“{name}”的巡检配置。', next_url)
        messages.success(request, f'已删除“{name}”的巡检配置。')
        return redirect(next_url)


@require_POST
def computer_analysis_profile_delete(request):
    """删除 PC 分析配置，规则与巡检配置相同：只有超级管理员可以删。"""
    with _database_guard():
        next_url = _safe_next(request, request.POST.get('next'), reverse('index'))
        profile = get_object_or_404(ComputerAnalysisProfile, pk=request.POST.get('profile_id'))
        if not can_delete_profile(request.user, profile):
            error = '只有超级管理员可以删除分析配置。'
            if wants_json(request):
                return form_errors([error], next_url)
            messages.error(request, error)
            return redirect(next_url)
        name = profile.name
        from django.db.models.deletion import ProtectedError
        try:
            with transaction.atomic():
                profile.delete()
        except ProtectedError:
            error = f'“{name}”已被历史任务引用，不能删除。'
            if wants_json(request):
                return form_errors([error], next_url)
            messages.error(request, error)
            return redirect(next_url)
        if wants_json(request):
            return form_saved(f'已删除“{name}”的分析配置。', next_url)
        messages.success(request, f'已删除“{name}”的分析配置。')
        return redirect(next_url)


def computer_analysis_profile_configure(request):
    with _database_guard():
        return _computer_analysis_profile_configure(request)


def _computer_analysis_profile_configure(request):
    next_url = _safe_next(request, request.POST.get('next'), reverse('asset_list', args=['computers']) + '?object=analyses')
    existing = None
    if request.POST.get('profile_id'):
        existing = get_object_or_404(ComputerAnalysisProfile, pk=request.POST['profile_id'])
        if not can_edit_profile(request.user, existing):
            error = '只有创建人本人或超级管理员可以修改这条配置。'
            if wants_json(request):
                return form_errors([error], next_url)
            messages.error(request, error)
            _remember_modal(request, 'profile')
            return redirect(next_url)
    form = ComputerAnalysisProfileConfigForm(
        request.POST, request.FILES, instance=existing,
        schedule=_schedule_for_profile(existing) if existing else None,
    )
    if not form.is_valid():
        error = '配置未保存：' + _form_error_text(form)
        if wants_json(request):
            return form_errors([error], next_url)
        messages.error(request, error)
        _remember_modal(request, 'profile')
        return redirect(next_url)
    try:
        with transaction.atomic():
            profile = existing or ComputerAnalysisProfile()
            profile = _save_profile(profile, form)
            if existing is None:
                profile.created_by = request.user
                profile.save(update_fields=['created_by'])
            uploaded_policy = form.cleaned_data.get('software_policy_file')
            if uploaded_policy is not None:
                policy_path = software_policy_target(profile.pk)
                profile.software_policy_path = str(policy_path)
                profile.full_clean()
                profile.save(update_fields=['software_policy_path', 'updated_at'])
                store_software_policy_upload(uploaded_policy, policy_path)
            # 和巡检配置共用同一个写入口；profile 是 ComputerAnalysisProfile，
            # 落的是 analysis 作用域的 AlertPolicy。
            _save_alert_policy(request, profile)
    except ValidationError as exc:
        if wants_json(request):
            return form_errors(exc.messages, next_url)
        messages.error(request, '配置未保存：' + '；'.join(exc.messages))
        _remember_modal(request, 'profile')
        return redirect(next_url)
    if wants_json(request):
        return form_saved(f'已保存“{profile.name}”的分析配置。', next_url)
    messages.success(request, f'已保存“{profile.name}”的分析配置。')
    _remember_modal(request, 'profile')
    return redirect(next_url)


@require_POST
def task_history_settings(request):
    """Save the global task-history retention window from the tasks page."""
    if not is_admin(request.user):
        raise PermissionDenied
    days = request.POST.get('retention_days', '')
    if days not in TASK_HISTORY_RETENTION_DAYS:
        messages.error(request, '任务保留天数无效。')
    else:
        TaskHistoryConfig.objects.update_or_create(
            pk=1, defaults={'retention_days': days})
        messages.success(request, f'任务保留设置已保存：保留 {days} 天。')
    target = request.POST.get('next') or ''
    if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(target)
    return redirect(reverse('task_list'))


def _task_status_badge(task):
    return {
        'class': status_tone(task.status),
        'status': task.status,
        'label': task.get_status_display(),
    }


def _task_actions(task, user):
    actions = [{
        'kind': 'link', 'label': '查看详情',
        'url': reverse('task_detail', args=[task.pk]),
        # 任务详情是独立页面，不是资产那种 /detail.json 弹窗。标了 detail_modal
        # 会让前端去读 detailBase（任务表没有这个值）然后静默 return，按钮点不动。
    }]
    # 只有超级管理员和发起人本人能看到「结束任务」。
    if can_cancel_task(user, task) and task.status in task.ACTIVE_STATUSES:
        actions.append({
            'kind': 'form', 'label': '结束任务', 'danger': True,
            'url': reverse('task_cancel', args=[task.pk]),
            'confirm': '确定结束这个任务吗？尚未开始的目标会被取消，正在执行的外部调用将在超时后退出。',
        })
    return actions


def _task_center_context(request):
    definition = get_table_definition('task_runs')
    tasks, table_state = apply_table_filters(
        request,
        TaskRun.objects.select_related(
            'inspection_profile', 'analysis_profile', 'schedule'),
        definition,
        include_legacy_status=False,
    )
    task_metrics = tasks.aggregate(
        total=Count('pk'),
        queued=Count('pk', filter=Q(status=TaskRun.Status.QUEUED)),
        running=Count('pk', filter=Q(status=TaskRun.Status.RUNNING)),
        success=Count('pk', filter=Q(status=TaskRun.Status.SUCCESS)),
        attention=Count('pk', filter=Q(status__in=(TaskRun.Status.PARTIAL, TaskRun.Status.FAILED))),
        cancelled=Count('pk', filter=Q(status=TaskRun.Status.CANCELLED)),
    )
    page_obj = Paginator(tasks, table_state['page_size']).get_page(request.GET.get('page'))
    return {
        'page_obj': page_obj,
        'records_bootstrap': table_payload(
            page_obj, definition,
            row_payloads(
                page_obj.object_list, definition,
                badges={'status': _task_status_badge},
                actions=lambda task: _task_actions(task, request.user),
                # 前端靠行的 id 打开详情弹窗、也靠它做行勾选（批量操作）；
                # 不传的话渲染成 value="on"，详情按钮点了没反应。
                row_id=lambda task: task.pk,
            ),
            extra={
                'endpoint': '/api/v1/task-runs/', 'label': '后台任务',
                'region_label': '后台任务数据表',
                'csrf': get_token(request),
            },
        ),
        'task_metrics': task_metrics,
        'table_definition': definition,
        'table_state': table_state,
        'page_sizes': PAGE_SIZES,
        'table_export_path': reverse('table_export', args=['task_runs']),
        'pagination_query': query_without_page(request),
        'can_administer': is_admin(request.user),
        'task_history_retention': getattr(TaskHistoryConfig.load(), 'retention_days', '') or '90',
        'task_history_choices': TASK_HISTORY_RETENTION_CHOICES,
    }


def _error_metrics():
    """异常卡片的计数。两个视图共用页头，所以不能只在异常视图里算。"""
    from .records import _error_records

    # 行集合是 UNION，遍历会带上各分支的排序；计数走 count() 最省。
    return {'total': _error_records().count()}


def _error_center_context(request):
    """异常中心的 context：和任务中心同页，各占一个视图。"""
    from .records import ERROR_RECORD_BADGES, _error_records, _records_bootstrap

    table_definition = get_table_definition('error_records')
    records, table_state = apply_table_filters(
        request, _error_records(), table_definition,
    )
    page_obj = Paginator(records, table_state['page_size']).get_page(
        request.GET.get('page'),
    )
    metrics = _error_metrics()
    return {
        'page_obj': page_obj,
        'table_definition': table_definition,
        'records_bootstrap': _records_bootstrap(
            page_obj, table_definition, '/api/v1/error-records/', '全部异常记录',
            ERROR_RECORD_BADGES,
        ),
        'table_state': table_state,
        'page_sizes': PAGE_SIZES,
        'table_export_path': reverse('table_export', args=['error_records']),
        'pagination_query': query_without_page(request),
        'error_metrics': metrics,
    }


def task_list(request):
    """任务中心：任务与异常两个视图同页切换，地址栏用 ?object= 记住位置。"""
    view = 'errors' if request.GET.get('object') == 'errors' else 'tasks'
    context = ( _error_center_context(request) if view == 'errors'
               else _task_center_context(request) )
    # 页头两个卡片始终并排显示，任务视图也要有异常计数。
    context.setdefault('error_metrics', _error_metrics())
    context['view'] = view
    # 状态轮询的唯一判据：还有排队/运行中的任务才值得让页面自己去刷。
    # 放在这里而不是模板里判断，异常视图没有 task_metrics，模板条件会很难读。
    metrics = context.get('task_metrics') or {}
    context['task_pending'] = view == 'tasks' and bool(
        metrics.get('running') or metrics.get('queued'))
    if request.GET.get('fragment') == 'pane':
        return render(request, 'inspections/_task_center_pane.html', context)
    return render(request, 'inspections/task_center.html', context)


@login_required
@require_POST
def task_cancel(request, pk):
    task = get_object_or_404(TaskRun, pk=pk)
    # 谁能中断：超级管理员随时；其他人只能停自己发起的。
    if not can_cancel_task(request.user, task):
        raise PermissionDenied('只有发起人本人或超级管理员可以结束这个任务。')
    if task.task_type in TaskRun.PEOPLE_INTERACTIVE_TASK_TYPES:
        from people.integrations import require_people_owner
        require_people_owner(request, task)
    if (
        task.task_type in {TaskRun.TaskType.DOMAIN_OPERATION, TaskRun.TaskType.DOMAIN_SYNC}
        and not is_admin(request.user)
    ):
        raise PermissionDenied
    default_url = (
        reverse('people_operation', args=[task.pk])
        if task.task_type in TaskRun.PEOPLE_INTERACTIVE_TASK_TYPES
        else reverse('task_detail', args=[task.pk])
    )
    next_url = _safe_next(request, request.POST.get('next'), default_url)
    try:
        cancel_task(task.pk)
    except ValidationError as exc:
        messages.error(request, '任务未结束：' + '；'.join(exc.messages))
    except OperationalError as exc:
        if not is_transient_lock_error(exc):
            raise
        messages.error(request, '任务未结束：数据库正忙，请稍后重试结束任务。')
    else:
        messages.success(request, '任务已结束；正在执行的外部调用将在超时后退出。')
    return redirect(next_url)


def _target_result_url(target):
    if isinstance(target.result_snapshot, dict) and target.result_snapshot.get('record_expired'):
        return ''
    route_map = {
        'computer_analysis': ('computer_analysis_detail', (target.result_id,)),
        'network_device_inspection': ('record_detail', ('networks', target.result_id)),
        'server_inspection': ('record_detail', ('servers', target.result_id)),
        'monitor_inspection': ('record_detail', ('weakcurrent', target.result_id)),
    }
    try:
        route, args = route_map[target.result_type]
        return reverse(route, args=args)
    except (KeyError, NoReverseMatch, ValueError):
        return ''


def task_detail(request, pk):
    task = get_object_or_404(
        TaskRun.objects.select_related(
            'inspection_profile', 'analysis_profile', 'schedule'),
        pk=pk,
    )
    if task.task_type in TaskRun.PEOPLE_INTERACTIVE_TASK_TYPES:
        from people.integrations import require_people_owner
        require_people_owner(request, task)
        return redirect('people_operation', pk=task.pk)
    definition = get_table_definition('task_targets')
    from net.inspections.state import target_progress
    progress_counts = target_progress(task.target_runs.all())
    task.completed_targets = progress_counts['completed']
    task.successful_targets = progress_counts['successful']
    task.failed_targets = task.completed_targets - task.successful_targets
    task.progress = int(100 * task.completed_targets / progress_counts['total']) if progress_counts['total'] else 0
    target_source = task.target_runs.all()
    if task.task_type in {TaskRun.TaskType.INSPECTION, TaskRun.TaskType.COMPUTER_ANALYSIS}:
        target_source = target_source.defer('result_snapshot', 'target_snapshot')
    targets, table_state = apply_table_filters(
        request, target_source, definition, include_legacy_status=False,
    )
    page_obj = Paginator(targets, table_state['page_size']).get_page(request.GET.get('page'))
    domain_operation = getattr(task, 'domain_operation', None)
    # 只问「有没有」，不要把失败目标的结果快照整片读进内存再逐个 any()：
    # JSON 路径过滤和 result_snapshot__ignored 这些既有写法一样走数据库。
    domain_manual_intervention = bool(
        domain_operation
        and task.target_runs.filter(
            status=TaskRun.Status.FAILED,
            result_snapshot__stage='manual_intervention_required',
        ).exists()
    )
    domain_retry_available = bool(
        domain_operation
        and is_admin(request.user)
        and task.status in TaskRun.AGGREGATED_TERMINAL_STATUSES
        and task.failed_targets > 0
        and not domain_manual_intervention
    )
    domain_retry_requires_password = bool(
        domain_retry_available
        and domain_operation.action in {'create_user', 'reset_password'}
    )
    for target in page_obj:
        target.result_url = _target_result_url(target)
        if task.task_type == TaskRun.TaskType.PEOPLE_SYNC:
            snapshot = target.result_snapshot if isinstance(target.result_snapshot, dict) else {}
            target.people_sync_counts = snapshot.get('counts', {})
        if domain_operation:
            snapshot = target.target_snapshot if isinstance(target.target_snapshot, dict) else {}
            target.domain_name = snapshot.get('name') or target.target_id
            target.domain_dn = snapshot.get('distinguished_name', '')
    context = {
        'task': task,
        # 任务详情也靠这个标记决定要不要继续轮询；终态的任务不该再让浏览器定时取。
        'task_pending': task.status in TaskRun.ACTIVE_STATUSES,
        'page_obj': page_obj,
        'table_definition': definition,
        'table_state': table_state,
        'page_sizes': PAGE_SIZES,
        'table_export_path': reverse('table_export_scoped', args=['task_targets', task.pk]),
        'pagination_query': query_without_page(request),
        'domain_operation': domain_operation,
        'domain_retry_available': domain_retry_available,
        'domain_retry_requires_password': domain_retry_requires_password,
        'domain_manual_intervention': domain_manual_intervention,
    }
    from .task_results import task_result_context
    result_context = task_result_context(request, task)
    context.update(result_context)
    alert_processing_page = None
    if result_context.get('show_result_table'):
        diagnostics = task.target_runs.exclude(alert_processing_error='').only(
            'pk', 'target_id', 'alert_processing_error', 'alert_attempted_at').order_by('pk')
        alert_processing_page = Paginator(diagnostics, 20).get_page(
            request.GET.get('alert_page'))
    from django.middleware.csrf import get_token
    from .task_payload import task_detail_payload
    context['detail'] = task_detail_payload(
        task=task,
        request=request,
        page_obj=page_obj,
        table_definition=definition,
        table_state=table_state,
        target_page_obj=page_obj,
        domain_operation=domain_operation,
        domain_retry_available=domain_retry_available,
        domain_retry_requires_password=domain_retry_requires_password,
        domain_manual_intervention=domain_manual_intervention,
        can_administer=is_admin(request.user),
        result_context=result_context,
        alert_processing_page=alert_processing_page,
        csrf=get_token(request),
    )
    if request.GET.get('modal') == '1':
        # 任务详情在列表里以弹窗打开，单独渲染一份不带站点外壳的主体。
        return render(request, 'inspections/_task_detail_body.html', context)
    return render(request, 'inspections/task_detail.html', context)
