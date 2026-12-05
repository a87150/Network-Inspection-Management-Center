"""Secret-safe alert configuration, history, and operator test-send views."""

from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from django.contrib import messages
from index.common.access import (
    can_delete_policy, can_edit_policy, is_admin,
)
from index.common.form_json import form_errors, form_saved, wants_json
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from alerts.forms import DingTalkAlertChannelForm, EmailAlertChannelForm, FeishuAlertChannelForm
from alerts.policy_ops import (
    BINDING_FIELDS, route_map, save_policy, severity_map,
)
from alerts.payloads import (
    alert_detail_payload, alert_event_metrics, alert_event_payloads,
    alert_event_queryset,
)
from index.common.table_query import PAGE_SIZES, apply_table_filters, query_without_page
from index.common.table_registry import get_table_definition
from net.alerts import AlertMessage, send_alert
from net.alerts.base import summarize
from net.models import (
    AlertChannel, AlertPolicy, AlertPolicyRoute, AlertTestSend,
    ComputerAnalysisProfile, InspectionProfile,
)


CHANNEL_FORMS = {
    AlertChannel.ChannelType.FEISHU: FeishuAlertChannelForm,
    AlertChannel.ChannelType.DINGTALK: DingTalkAlertChannelForm,
    AlertChannel.ChannelType.EMAIL: EmailAlertChannelForm,
}


def _safe_next(request, value, fallback):
    candidate = (value or '').strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        parsed = urlsplit(candidate)
        if parsed.path.startswith('/') and not parsed.path.startswith('//'):
            return candidate
    return fallback


def _channel_form(channel_type, *, instance=None, data=None):
    form_class = CHANNEL_FORMS.get(channel_type, FeishuAlertChannelForm)
    return form_class(data, instance=instance)


def _failure_redirect(request, next_url, modal, *, state, message='', **query):
    """Carry only explicitly selected non-secret state across one redirect.

    Discard arbitrary return-query values, including credential-like parameters.
    The token prevents another tab's modal from consuming this form state.
    """
    if wants_json(request):
        if state.get('errors'):
            return form_errors(state['errors'], next_url)
        # 成功：直接把这条消息交给模态框，不读 session 里别的请求留下的 flash。
        return form_saved(message, next_url)
    path = urlsplit(next_url).path
    allowed_paths = {reverse('alert_list')}
    if modal == 'policy':
        allowed_paths.add(reverse('asset_list', args=['computers']) + '?object=analyses')
        allowed_paths.update(reverse('asset_list', args=[kind])
                             for kind in ('computers', 'networks', 'servers', 'weakcurrent'))
        allowed_paths.update(reverse('asset_list', args=[kind]) + '?object=records'
                             for kind in ('networks', 'servers', 'weakcurrent'))
    if path not in allowed_paths:
        path = reverse('alert_list')
    token = uuid4().hex
    query = {'alert_modal': modal, **query, 'alert_form_token': token}
    request.session['alert_form_failure'] = {'token': token, 'modal': modal, **state}
    return redirect(f'{path}?{urlencode(query)}')


def alert_modal_context(request, *, profile=None):
    """Context shared by alert-history and task-profile pages.

    It intentionally exposes only channel labels and non-secret form values.
    """
    if not is_admin(request.user):
        return {}
    failure = request.session.get('alert_form_failure', {})
    if (failure.get('token') == request.GET.get('alert_form_token')
            and failure.get('modal') == request.GET.get('alert_modal')):
        request.session.pop('alert_form_failure', None)
    else:
        failure = {}
    if request.GET.get('alert_modal') == 'policy':
        requested_scope = request.GET.get('alert_policy_scope')
        if requested_scope == 'default':
            profile = None
        elif requested_scope in {'inspection', 'analysis'}:
            model = InspectionProfile if requested_scope == 'inspection' else ComputerAnalysisProfile
            try:
                profile = get_object_or_404(model, pk=request.GET.get('alert_policy_profile_id'))
            except (ValidationError, ValueError):
                raise Http404('未知的告警策略配置') from None
    channel_id = request.GET.get('alert_channel_id', '').strip()
    channel = None
    if channel_id:
        try:
            channel = AlertChannel.objects.filter(pk=channel_id).first()
        except (ValidationError, ValueError):
            channel = None
    channel_type = request.GET.get('alert_channel_type', '')
    if channel is not None:
        channel_type = channel.channel_type
    if channel_type not in CHANNEL_FORMS:
        channel_type = AlertChannel.ChannelType.FEISHU

    from net.models import AlertNotificationTemplate
    template_choices = {
        trigger: list(AlertNotificationTemplate.objects.filter(trigger=trigger).order_by('-is_default', 'name'))
        for trigger, _field in BINDING_FIELDS
    }

    default_policy = AlertPolicy.objects.filter(default_slot=AlertPolicy.DEFAULT_SLOT).first()
    # 弹窗编辑哪条策略：?alert_policy=<id> 编辑它，?alert_new=1 是全新一条空表单，
    # 都不带就是默认策略（「默认告警策略」按钮进来的就是这种）。
    requested_id = request.GET.get('alert_policy', '').strip()
    if request.GET.get('alert_new') == '1':
        policy = None
    elif requested_id:
        policy = AlertPolicy.objects.filter(pk=requested_id).first() or default_policy
    else:
        policy = default_policy
    scope = 'default'
    profile_id = ''
    if isinstance(profile, InspectionProfile):
        scope, profile_id = 'inspection', str(profile.pk)
    elif isinstance(profile, ComputerAnalysisProfile):
        scope, profile_id = 'analysis', str(profile.pk)
    selected_channels = set(policy.channels.values_list('pk', flat=True)) if policy else set()
    is_default_policy = bool(policy and policy.is_default)
    mode = policy.mode if policy else AlertPolicy.Mode.OVERRIDE
    effective_source = policy
    channel_form = _channel_form(channel_type, instance=channel)
    if failure.get('modal') == 'channel':
        channel_form.initial.update(failure['values'])
    # 策略里配的「模板 × 渠道」配对，摊平成每个渠道一行，模板直接遍历。
    policy_routes = route_map(policy)
    policy_severities = severity_map(policy)
    policy_channel_rows = [
        {'channel': row,
         'summary_template_id': policy_routes.get(str(row.pk), {}).get('summary', ''),
         'device_template_id': policy_routes.get(str(row.pk), {}).get('device', ''),
         'device_min_severity': policy_severities.get(str(row.pk), 'info')}
        for row in AlertChannel.objects.order_by('name', 'pk')
    ]
    # 策略库：默认策略之外的所有具名策略，页面上逐条列出可编辑/删除。
    policy_library = []
    for row in (AlertPolicy.objects.exclude(default_slot=AlertPolicy.DEFAULT_SLOT)
                .select_related('created_by')
                .prefetch_related('channels', 'routes').order_by('name')):
        channel = row.channels.order_by('name', 'pk').first()
        routes = route_map(row).get(str(channel.pk), {}) if channel else {}
        policy_library.append({
            'policy': row,
            'channel': channel,
            'summary_template_id': routes.get('summary', ''),
            'device_template_id': routes.get('device', ''),
            'min_severity': severity_map(row).get(
                str(channel.pk), 'info') if channel else 'info',
            'can_edit': can_edit_policy(request.user, row),
            'can_delete': can_delete_policy(request.user, row),
            'owner_name': getattr(row.created_by, 'username', ''),
        })
    context = {
        'alert_policy_library': policy_library,
        # 弹窗里的删除按钮：超管可见，且默认策略永远不可删。
        'alert_policy_can_delete': can_delete_policy(request.user, policy),
        'alert_policy_can_edit': can_edit_policy(request.user, policy),
        'alert_policy_owner_name': getattr(
            getattr(policy, 'created_by', None), 'username', ''),
        'alert_severity_labels': dict(AlertPolicyRoute.SEVERITY_CHOICES),
        'alert_channels': AlertChannel.objects.order_by('name', 'pk'),
        'alert_channel_form': channel_form,
        'alert_channel_errors': failure.get('errors', []) if failure.get('modal') == 'channel' else [],
        'alert_channel_type': channel_type,
        'alert_edit_channel': channel,
        'alert_template_choices': template_choices,
        'alert_severity_choices': AlertPolicyRoute.SEVERITY_CHOICES,
        'alert_policy_channel_rows': policy_channel_rows,
        'alert_policy': policy,
        'alert_policy_name': policy.name if policy else '',
        'alert_policy_is_default': is_default_policy,
        'alert_policy_errors': failure.get('errors', []) if failure.get('modal') == 'policy' else [],
        'alert_policy_mode': mode,
        'alert_policy_scope': scope,
        'alert_policy_profile_id': profile_id,
        'alert_policy_channel_ids': selected_channels,
        'alert_inherited_channels': list(default_policy.channels.order_by('name', 'pk')) if default_policy else [],
        'alert_default_source_name': default_policy.name if default_policy else '尚未配置默认策略',
        'alert_effective_source_name': (
            effective_source.name if effective_source is not None else '尚未配置默认策略'
        ),
        'alert_default_policy': default_policy,
        'alert_creating_policy': request.GET.get('alert_new') == '1',
        'alert_channel_modal_auto_open': request.GET.get('alert_modal') == 'channel',
        'alert_policy_modal_auto_open': request.GET.get('alert_modal') == 'policy',
    }
    if failure.get('modal') == 'policy':
        # 失败回显：名称和已选渠道要留住，否则用户得从头再填一遍。
        context.update({
            'alert_policy_name': failure['name'],
            'alert_policy_channel_ids': {UUID(pk) for pk in failure['channels']},
        })
    return context


def _alert_events():
    return alert_event_queryset()


def alert_list(request):
    definition = get_table_definition('alert_events')
    events, table_state = apply_table_filters(
        request, _alert_events(), definition, include_legacy_status=False,
    )
    alert_metrics = alert_event_metrics(events)
    page_obj = Paginator(events, table_state['page_size']).get_page(request.GET.get('page'))
    context = {
        'page_obj': page_obj,
        'alert_metrics': alert_metrics,
        'alert_bootstrap': {
            'endpoint': '/api/v1/alert-events/',
            'rows': alert_event_payloads(page_obj.object_list),
            'count': page_obj.paginator.count,
            'page': page_obj.number,
            'pages': page_obj.paginator.num_pages,
            'page_size': table_state['page_size'],
            'start_index': page_obj.start_index() if page_obj.paginator.count else 0,
            'end_index': page_obj.end_index() if page_obj.paginator.count else 0,
        },
        'table_definition': definition,
        'table_state': table_state,
        'page_sizes': PAGE_SIZES,
        'table_export_path': reverse('table_export', args=['alert_events']),
        'pagination_query': query_without_page(request),
    }
    context.update(alert_modal_context(request))
    # 告警与维护记录合成一个页面，用顶部方块切换。
    from assets.maintenance import (
        PAGE_SIZE, STATE_CHOICES, row_payloads, window_metrics, window_queryset,
    )

    context['view'] = 'maintenance' if request.GET.get('object') == 'maintenance' else 'alerts'
    # 维护方块的数字两个视图都要有，没法只查一次列表就够。
    context['maintenance_metrics'] = window_metrics(timezone.now())
    if context['view'] == 'maintenance':
        now = timezone.now()
        state_filter = (request.GET.get('state') or '').strip()
        page = Paginator(window_queryset(state_filter, now), PAGE_SIZE).get_page(
            request.GET.get('page'),
        )
        context['maintenance_bootstrap'] = {
            'state': state_filter,
            'states': [{'value': value, 'label': label} for value, label in STATE_CHOICES],
            'endpoint': '/api/v1/maintenance-windows/',
            'count': page.paginator.count,
            'page': page.number,
            'pages': page.paginator.num_pages,
            'page_size': PAGE_SIZE,
            'rows': row_payloads(page.object_list, now),
            'metrics': window_metrics(now),
            'can_administer': is_admin(request.user),
        }
    return render(request, 'alerts/list.html', context)


def alert_detail(request, pk):
    event = get_object_or_404(
        _alert_events().select_related('policy', 'task', 'target_run')
        .prefetch_related('deliveries__channel'),
        pk=pk,
    )
    return render(request, 'alerts/detail.html', {
        'event': event,
        'detail': alert_detail_payload(event),
    })


@require_POST
def alert_channel_save(request):
    next_url = _safe_next(request, request.POST.get('next'), reverse('alert_list'))
    channel_type = request.POST.get('channel_type', '')
    channel = None
    channel_id = request.POST.get('channel_id', '').strip()
    if channel_id:
        channel = get_object_or_404(AlertChannel, pk=channel_id)
        channel_type = channel.channel_type
    if channel_type not in CHANNEL_FORMS:
        messages.error(request, '渠道未保存：请选择支持的告警渠道类型。')
        return _failure_redirect(request, next_url, 'channel',
                                 state={'values': {}, 'errors': ['请选择支持的渠道类型。']},
                                 alert_channel_type='feishu')
    form = _channel_form(channel_type, instance=channel, data=request.POST)
    valid = form.is_valid()
    try:
        saved = form.save() if valid else None
    except ValidationError:
        form.add_error(None, '渠道配置无效，请检查地址、邮箱或 TLS 设置。')
        saved = None
    if saved is None:
        messages.error(request, '渠道未保存：渠道配置无效，请检查必填项。')
        safe_fields = {'name', 'is_enabled', 'smtp_host', 'smtp_port', 'use_tls',
                       'use_ssl', 'username', 'from_email', 'recipients'}
        values = {name: form[name].value() for name in form.fields if name in safe_fields}
        errors = [f'{form.fields[name].label if name in form.fields else "配置"}: {error}'
                  for name, items in form.errors.items() for error in items]
        return _failure_redirect(
            request, next_url, 'channel', state={'values': values, 'errors': errors},
            alert_channel_type=channel_type, alert_channel_id=str(channel.pk) if channel else '',
        )
    message = f'已保存告警渠道“{saved.name}”。'
    messages.success(request, message)
    return _failure_redirect(request, next_url, 'channel', state={'values': {}, 'errors': []},
                             message=message,
                             alert_channel_type=saved.channel_type, alert_channel_id=str(saved.pk))


def _policy_from_post(request):
    """保存哪一条策略：带 policy_id 就编辑它，否则新建。"""
    policy_id = request.POST.get('policy_id', '').strip()
    if not policy_id:
        return None
    return get_object_or_404(AlertPolicy, pk=policy_id)


@require_POST
def alert_policy_save(request):
    """新建或编辑一条告警策略：名称 + 通知方式 + 两个模板 + 等级。"""
    next_url = _safe_next(request, request.POST.get('next'), reverse('alert_list'))
    policy = _policy_from_post(request)
    # 编辑已有策略要先过权限：管理员只能改自己建的，超管不受限。
    if policy is not None and not can_edit_policy(request.user, policy):
        messages.error(request, '只有创建人本人或超级管理员可以修改这条告警策略。')
        return redirect(next_url)
    name = request.POST.get('name', '').strip()
    is_default = request.POST.get('is_default') == '1' or bool(policy and policy.is_default)
    # 一条策略一个通知方式；先解析成 UUID，非法值要能回显。
    # 默认策略可以勾多个渠道（默认发到哪）；具名策略只能有一个通知方式。
    posted = (request.POST.getlist('channels') if is_default
              else request.POST.getlist('channel'))
    channel_ids = []
    invalid_channels = False
    for value in posted:
        if not value:
            continue
        try:
            channel_ids.append(UUID(value))
        except (ValueError, TypeError):
            invalid_channels = True
    try:
        saved = save_policy(policy, name=name, channel_ids=channel_ids,
                            data=request.POST, invalid_channels=invalid_channels,
                            default=is_default, owner=request.user)
    except ValidationError as exc:
        messages.error(request, '告警策略未保存，请检查配置。')
        return _failure_redirect(
            request, next_url, 'policy',
            state={'name': name[:255], 'channels': [str(pk) for pk in channel_ids],
                   'errors': exc.messages},
            **({'alert_policy': str(policy.pk)} if policy else {'alert_new': '1'}),
            alert_policy_is_default='1' if is_default else '',
        )
    message = f'已保存策略“{saved.name}”。'
    messages.success(request, message)
    # 保存成功后要落在这条策略上（而不是停在「新建」空表单），弹窗和列表才
    # 都对得上刚存的东西。这里自己拼 URL，不走 _safe_next 的取值。
    saved_url = '{}?{}'.format(reverse('alert_list'), urlencode(
        {'alert_modal': 'policy', 'alert_policy': str(saved.pk)}))
    return _failure_redirect(
        request, saved_url, 'policy', message=message,
        state={'errors': [], 'name': saved.name,
               'channels': [str(value) for value in saved.channels.values_list('pk', flat=True)]},
        alert_policy=str(saved.pk),
        alert_policy_is_default='1' if saved.is_default else '')


@require_POST
def alert_policy_delete(request):
    """删除一条策略。默认策略不能删；被巡检配置选用的会回到「继承默认」。"""
    next_url = _safe_next(request, request.POST.get('next'), reverse('alert_list'))
    policy = get_object_or_404(AlertPolicy, pk=request.POST.get('policy_id', ''))
    if policy.is_default:
        messages.error(request, '默认告警策略不能删除，可以直接修改它。')
        return redirect(next_url)
    # 策略被多条巡检配置共用，删掉的影响面比单条配置大，按全局删除约定只给超管。
    if not can_delete_policy(request.user, policy):
        messages.error(request, '只有超级管理员可以删除告警策略。')
        return redirect(next_url)
    name = policy.name
    try:
        policy.delete()
    except ProtectedError:
        messages.error(request, f'“{name}”正被历史记录引用，不能删除。')
    else:
        messages.success(request, f'已删除策略“{name}”。')
    return redirect(next_url)


@require_POST
def alert_test_send(request):
    next_url = _safe_next(request, request.POST.get('next'), reverse('alert_list'))
    channel = get_object_or_404(AlertChannel, pk=request.POST.get('channel_id', ''))
    message = AlertMessage(
        title='Alert channel test',
        text='This is a test of the saved alert channel configuration.',
        facts={'type': 'test'}, detail_url=reverse('alert_list'),
    )
    try:
        result = send_alert(channel, message)
    except Exception as exc:
        result = None
        summary = summarize(str(exc), *channel.settings.values())
    else:
        summary = summarize(result.response_summary, *channel.settings.values())
    success = bool(result and result.success)
    AlertTestSend.objects.create(
        channel=channel,
        status=AlertTestSend.Status.SENT if success else AlertTestSend.Status.FAILED,
        response_summary=summary,
        error_summary='' if success else summary,
    )
    message = '测试发送已记录。' if success else '测试发送未成功，结果已记录。'
    messages.success(request, message)
    return _failure_redirect(request, next_url, 'channel', state={'values': {}, 'errors': []},
                             message=message,
                             alert_channel_type=channel.channel_type, alert_channel_id=str(channel.pk))