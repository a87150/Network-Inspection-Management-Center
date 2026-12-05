"""Transactional alert state changes and durable, lease-fenced fan-out."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from net.alerts import build_alert_message, send_alert
from net.alerts.base import summarize
from net.models import (
    AlertDelivery, AlertEvent, AlertPolicy, AlertState, TaskRun, TaskTargetRun,
)


RETRY_DELAY_SECONDS = 30
# webhook 一次往返通常 <1s，30 秒足够；SMTP 握手 + TLS + 大附件可能几十秒，
# 30 秒的租约会在发送还没结束时过期，另一个 worker 把同一条重新领走，
# 用户就收到两封一样的邮件。
DELIVERY_LEASE_SECONDS = 30
EMAIL_DELIVERY_LEASE_SECONDS = 300


@dataclass(frozen=True)
class Finding:
    """A normalized, persisted observation for one stable alert key."""

    key: str
    severity: str
    title: str
    detail: str
    state: str = 'abnormal'

    def as_dict(self):
        return {
            'key': self.key,
            'severity': self.severity,
            'title': self.title,
            'detail': self.detail,
            'state': self.state,
        }


def _finding_dict(value):
    if isinstance(value, Finding):
        value = value.as_dict()
    if not isinstance(value, dict):
        return None
    key = str(value.get('key') or '').strip()
    severity = str(value.get('severity') or '').strip()
    title = str(value.get('title') or '').strip()
    detail = str(value.get('detail') or '').strip()
    state = str(value.get('state') or 'abnormal').strip().lower()
    if not key or not severity or not title or state not in {'abnormal', 'normal', 'unknown'}:
        return None
    return {
        'key': key[:191],
        'severity': severity[:16],
        'title': title[:500],
        'detail': detail[:2000],
        'state': state,
    }


def _normalised_findings(findings):
    grouped = {}
    for value in findings or ():
        finding = _finding_dict(value)
        if finding is None:
            continue
        # An abnormal observation wins over a normal duplicate from the same
        # result, so ambiguous data can never create a false recovery.
        current = grouped.get(finding['key'])
        ranks = {'info': 0, 'warning': 1, 'critical': 2}
        if current is None or (current['state'] != 'abnormal' and finding['state'] == 'abnormal') or (
            current['state'] == finding['state'] and ranks.get(finding['severity'], 0) > ranks.get(current['severity'], 0)
        ):
            grouped[finding['key']] = finding
    return [grouped[key] for key in sorted(grouped)]


# 会产出告警的任务类型。巡检和日志分析有档案可挂；域控同步、人员自动同步没有
# 档案，按各自配置分作用域，走通用失败兜底。
ALERTED_TASK_TYPES = (
    TaskRun.TaskType.INSPECTION,
    TaskRun.TaskType.COMPUTER_ANALYSIS,
    TaskRun.TaskType.DOMAIN_SYNC,
    TaskRun.TaskType.PEOPLE_SYNC,
)


def _target_scope(target):
    task = target.task
    from net.models.alerts import alert_task_scope

    profile_type, profile_id = alert_task_scope(task)
    target_type, target_id = target.target_type, target.target_id
    if task.task_type == TaskRun.TaskType.COMPUTER_ANALYSIS and target.result_type == 'computer_analysis':
        from net.models import ComputerAnalysis

        analysis = ComputerAnalysis.objects.filter(pk=target.result_id).only('computer_id').first()
        if analysis is not None:
            target_type, target_id = 'computer', str(analysis.computer_id)
    return profile_type, profile_id, target_type, str(target_id)


def _policy_for_scope(profile_type, profile_id):
    # 配置指向策略：先看这个配置选了哪条策略，没选就用默认策略。
    # 域控同步这种按 DC 配置分作用域的没有策略可选，直接用默认。
    from net.models import ComputerAnalysisProfile, InspectionProfile
    model = {'inspection_profile': InspectionProfile,
             'computer_analysis_profile': ComputerAnalysisProfile}.get(profile_type)
    chosen = None
    if model is not None:
        chosen = model.objects.filter(pk=profile_id).select_related('alert_policy').first()
    if chosen is not None and chosen.alert_policy_id:
        return chosen.alert_policy
    return AlertPolicy.objects.filter(default_slot=AlertPolicy.DEFAULT_SLOT).first()


def _event_defaults(target, event_type, findings, observed_at, policy):
    profile_type, profile_id, target_type, target_id = _target_scope(target)
    safe_findings = [{key: value for key, value in finding.items() if key != 'state'} for finding in findings]
    return {
        'task': target.task,
        'policy': policy,
        'profile_type': profile_type,
        'profile_id': profile_id,
        'target_type': target_type,
        'target_id': target_id,
        'event_type': event_type,
        'findings': safe_findings,
        'severity': max((item['severity'] for item in findings), default='',
                        key=lambda level: {'info': 0, 'warning': 1, 'critical': 2}.get(level, 0)),
        'summary': f'{len(findings)} merged finding(s)',
        'occurred_at': observed_at,
    }


def _state_scope_filter(scope):
    profile_type, profile_id, target_type, target_id = scope
    return {
        'profile_type': profile_type,
        'profile_id': profile_id,
        'target_type': target_type,
        'target_id': target_id,
    }


def _locked_states(scope):
    """一次锁住这个目标已有的全部告警状态。

    原来每个发现项各跑一次 SELECT ... FOR UPDATE，锁持有时间与发现项数成正比；
    同一个目标的 finding_key 集合是有限的，一条查询就能全部取回。
    """
    return {
        state.finding_key: state
        for state in AlertState.objects.select_for_update().filter(
            **_state_scope_filter(scope),
        )
    }


def _create_state(scope, finding_key):
    """新建一条状态行；唯一约束撞车时回退到已存在的那一行。"""
    try:
        with transaction.atomic():
            return AlertState.objects.create(
                **_state_scope_filter(scope),
                finding_key=finding_key,
                status=AlertState.Status.NORMAL,
            ), True
    except IntegrityError:
        return AlertState.objects.get(
            **_state_scope_filter(scope), finding_key=finding_key,
        ), False


def _channels_for_task(task, policy):
    """本次任务该发哪些渠道：快照里的 channel_ids 优先，其次策略的启用渠道。"""
    from net.models import AlertChannel
    routing = (task.profile_snapshot or {}).get('alert_routing')
    if routing is not None:
        return list(AlertChannel.objects.filter(
            pk__in=routing.get('channel_ids', []), is_enabled=True).order_by('pk'))
    return list(policy.effective_channels()) if policy else []


def _routes_for_task(task, policy, trigger, severity=None):
    """本次任务在某个时机下要发的「渠道 × 模板」配对。

    快照里的 routes 是入队时冻结的；没有快照（老任务或直接调用）就退回
    策略当前的路由，再退回该时机的默认模板。

    severity 是本次要发的内容里最高的问题等级；给了它，低于路由
    min_severity 的渠道会被跳过。汇总报告等级为 None，不受过滤。
    """
    from net.models import AlertChannel, AlertNotificationTemplate

    routing = (task.profile_snapshot or {}).get('alert_routing') or {}
    frozen = routing.get('routes')
    if frozen:
        # 模板为空的路由表示「明确不发」。
        wanted = [row for row in frozen
                  if row.get('trigger') == trigger and row.get('template_id')
                  and _route_allows(row.get('min_severity'), severity)]
        if not wanted:
            return []
        channels = {
            str(row.pk): row
            for row in AlertChannel.objects.filter(
                pk__in=[row['channel_id'] for row in wanted], is_enabled=True)
        }
        templates = {
            str(row.pk): row
            for row in AlertNotificationTemplate.objects.filter(
                pk__in=[row['template_id'] for row in wanted])
        }
        return [
            (channels[row['channel_id']], templates[row['template_id']])
            for row in wanted
            if row['channel_id'] in channels and row['template_id'] in templates
        ]
    if policy is None:
        return []
    routes = list(
        policy.routes.filter(trigger=trigger, channel__is_enabled=True)
        .select_related('channel', 'template').order_by('channel_id'))
    # 有路由但模板为空 = 这条渠道明确「不发」，跳过。
    # 压根没有路由 = 这个渠道这一类通知没配，继承默认策略里同渠道的模板。
    configured = {route.channel_id for route in routes}
    unconfigured = [pk for pk in policy.channels.filter(is_enabled=True)
                    .values_list('pk', flat=True) if pk not in configured]
    inherited = []
    if unconfigured:
        default = AlertPolicy.objects.filter(
            default_slot=AlertPolicy.DEFAULT_SLOT).first()
        fallback = _default_template(default, trigger) if default is not None else None
        if fallback is not None:
            # 默认模板不绑渠道，所以这条渠道直接沿用默认策略那套模板和等级。
            from types import SimpleNamespace
            severity_default = getattr(
                default, 'default_device_min_severity', 'info')
            inherited = [
                SimpleNamespace(channel=channel, template=fallback,
                                min_severity=severity_default)
                for channel in AlertChannel.objects.filter(
                    pk__in=unconfigured, is_enabled=True)
            ]
    return [
        (route.channel, route.template)
        for route in routes + inherited
        if route.template is not None and _route_allows(route.min_severity, severity)
    ]


def _default_template(policy, trigger):
    """默认策略给某个触发时机准备的通用模板。"""
    if policy is None:
        return None
    return getattr(policy, 'default_summary_template' if trigger == 'summary'
                   else 'default_device_template', None)


def _route_allows(min_severity, severity):
    """这条路由要不要因为等级被跳过。

    没给等级（汇总报告）一律发；路由没配等级按「提示及以上」处理。
    """
    if severity is None:
        return True
    from net.devices.pc.severity import RANK
    return RANK.get(severity, 0) >= RANK.get(min_severity or 'info', 0)


def _in_maintenance(target, now=None):
    """这台设备是否正在维护窗口内。维护窗口只管「设备」，不管「任务」。

    用带索引的定向存在性查询，每次目标处理只查一次，不再为了一个目标把
    全部维护窗口拉成集合。MaintenanceWindow.target_id 是 UUIDField，测试和
    域同步路径里存在非 UUID 的目标标识，那种标识按「不在维护中」处理。
    """
    from net.models import MaintenanceWindow

    now = now or timezone.now()
    try:
        return MaintenanceWindow.objects.filter(
            is_enabled=True,
            starts_at__lte=now,
            ends_at__gt=now,
            target_type=target.target_type,
            target_id=target.target_id,
        ).exists()
    except (ValidationError, ValueError):
        return False


def process_target_findings(target_run, findings) -> list[AlertEvent]:
    """Persist station-local abnormal/recovery evidence without delivery rows.

    This function only writes state, event, and outbox rows.  Transport I/O is
    deliberately deferred to :func:`deliver_event` after this transaction.
    """
    target_id = getattr(target_run, 'pk', target_run)
    normalized = _normalised_findings(findings)
    if not normalized:
        return []
    with transaction.atomic():
        target = TaskTargetRun.objects.select_for_update().select_related('task').get(pk=target_id)
        observed_at = target.finished_at or timezone.now()
        scope = _target_scope(target)
        abnormal, recovered = [], []
        state_groups = {'abnormal': [], 'recovery': []}
        # 一次性锁住这个目标的全部状态行，逐项只改内存对象。
        states = _locked_states(scope)
        pending = []
        for finding in normalized:
            if finding['state'] == 'unknown':
                continue
            state = states.get(finding['key'])
            if state is None:
                state, created = _create_state(scope, finding['key'])
                states[finding['key']] = state
            else:
                created = False
            if not created and state.last_seen_at and observed_at <= state.last_seen_at:
                continue
            was_abnormal = state.status == AlertState.Status.ABNORMAL
            state.last_seen_at = observed_at
            state.finding_snapshot = {key: value for key, value in finding.items() if key != 'state'}
            if finding['state'] == 'abnormal':
                state.status = AlertState.Status.ABNORMAL
                state.last_abnormal_at = observed_at
                # 每个任务最多一条 abnormal 事件（get_or_create 按 target_run 去重），
                # 所以这里每次都收：一轮巡检发现问题就该通知一次。
                abnormal.append(finding)
                state_groups['abnormal'].append(state)
            else:
                state.status = AlertState.Status.NORMAL
                state.last_normal_at = observed_at
                if was_abnormal:
                    recovered.append(finding)
                    state_groups['recovery'].append(state)
            pending.append(state)
        if pending:
            # 一条 UPDATE 写完本目标的全部状态值；last_event 仍走实例 save()
            # （模型的写保护要求历史关联逐条校验，见 AlertState.SCOPE_WRITE_FIELDS）。
            written_at = timezone.now()
            for state in pending:
                state.updated_at = written_at
            AlertState.objects.bulk_update(
                pending,
                ['status', 'finding_snapshot', 'last_seen_at', 'last_abnormal_at',
                 'last_normal_at', 'updated_at'],
                batch_size=200,
            )

        routing = target.task.profile_snapshot.get('alert_routing')
        policy = (_policy_for_scope(scope[0], scope[1]) if routing is None else
                  AlertPolicy.objects.filter(pk=routing.get('effective_policy_id')).first())
        events = []
        # 维护窗口每次目标处理最多查一次，不再按事件类型各扫一遍全表。
        in_maintenance = None
        for event_type, event_findings in (
            (AlertEvent.EventType.ABNORMAL, abnormal),
            (AlertEvent.EventType.RECOVERY, recovered),
        ):
            if not event_findings:
                continue
            defaults = _event_defaults(target, event_type, event_findings, observed_at, policy)
            event, created = AlertEvent.objects.get_or_create(
                target_run=target,
                event_type=event_type,
                defaults=defaults,
            )
            if not created:
                events.append(event)
                continue
            event.states.add(*state_groups['abnormal' if event_type == AlertEvent.EventType.ABNORMAL else 'recovery'])
            for state in state_groups['abnormal' if event_type == AlertEvent.EventType.ABNORMAL else 'recovery']:
                state.last_event = event
                state.save(update_fields={'last_event', 'updated_at'})
            # 单设备通知：只有策略里配了 device 路由才发。没配就是不发，
            # 不能因为渠道在策略里就把每台设备的异常都推一遍。
            if in_maintenance is None:
                in_maintenance = _in_maintenance(target)
            if not in_maintenance:
                # 这一轮最高的问题等级决定发不发：策略可以配「只发严重」。
                from net.devices.pc.severity import RANK
                severity = max(
                    (finding['severity'] for finding in event_findings),
                    key=lambda value: RANK.get(value, 0), default=None)
                for channel, template in _routes_for_task(
                        target.task, policy, 'device', severity=severity):
                    AlertDelivery.objects.get_or_create(
                        event=event, channel=channel, defaults={'template': template})
            event.status = 'recorded'
            event.save(update_fields={'status', 'updated_at'})
            events.append(event)
        return events


def findings_for_target(target_run):
    """Normalize explicit persisted results; never invent threshold findings."""
    target = TaskTargetRun.objects.select_related('task').get(pk=getattr(target_run, 'pk', target_run))
    snapshot = target.result_snapshot if isinstance(target.result_snapshot, dict) else {}
    if target.result_type == 'computer_analysis':
        from net.models import ComputerAnalysis

        analysis = ComputerAnalysis.objects.filter(pk=target.result_id).first()
        if analysis is None:
            return []
        exceptions = analysis.exceptions if isinstance(analysis.exceptions, list) else []
        findings = []
        failed_items = set()
        for issue in exceptions:
            if not isinstance(issue, dict):
                continue
            from net.devices.pc.severity import grade_issue
            issue = grade_issue(issue)
            item = str(issue.get('analysis_item') or '').strip()
            issue_type = str(issue.get('问题类型') or 'analysis exception').strip()
            key = f'analysis.{item}' if item else f'analysis.exception.{issue_type.casefold()[:120]}'
            if item:
                failed_items.add(item)
            findings.append(Finding(
                key=key,
                severity=issue['severity'],
                state='unknown' if issue['severity'] == 'info' else 'abnormal',
                title=issue_type,
                detail=str(issue.get('详细问题') or analysis.summary),
            ))
        for item in analysis.analysis_items if isinstance(analysis.analysis_items, list) else []:
            if item not in failed_items:
                findings.append(Finding(
                    key=f'analysis.{item}', severity='info', title=str(item),
                    detail='Selected analysis item completed normally.', state='normal',
                ))
        return findings
    if target.result_type.endswith('_inspection'):
        from net.inspections.result_storage import expanded_result_snapshot
        snapshot = expanded_result_snapshot(target)
        if snapshot is None:
            return []
        status = str(snapshot.get('status') or target.status)
        details = snapshot.get('details', {})
        if 'normal_issue_items' in details:
            from net.devices.pc.severity import grade_issue
            findings = []
            failed_items = set()
            def item_key(item):
                return 'inspection.collection' if item == 'inspection_collection' else f'inspection.{item}'
            for value in details.get('issue_findings', []):
                issue = grade_issue(value)
                item = issue['analysis_item']
                failed_items.add(item)
                findings.append(Finding(key=item_key(item), severity=issue['severity'], title=issue['问题类型'],
                    detail=str(issue.get('详细问题') or status), state='unknown' if issue['severity'] == 'info' else 'abnormal'))
            # Reachability alone is not a complete collection. Missing metric
            # evidence remains unknown, but a persisted failed/partial run must
            # not silently recover the independent collection alert. Preserve
            # explicitly graded collection findings (including policy overrides).
            if status != TaskRun.Status.SUCCESS and 'inspection_collection' not in failed_items:
                failed_items.add('inspection_collection')
                findings.append(Finding(
                    key='inspection.collection', severity='critical', title='Infrastructure collection',
                    detail=str(snapshot.get('summary') or target.error_message or status),
                ))
            for item in details['normal_issue_items']:
                if item not in failed_items:
                    findings.append(Finding(key=item_key(item), severity='info', title=item,
                                            detail='本次检查正常', state='normal'))
            return findings
        issues = snapshot.get('details', {}).get('issue_findings')
        if issues:
            from net.devices.pc.severity import grade_issue, RANK
            finding = max((grade_issue(issue) for issue in issues), key=lambda issue: RANK[issue['severity']])
            return [Finding(key='inspection.collection', severity=finding['severity'],
                            title=finding['问题类型'], detail=str(finding.get('详细问题') or status),
                            state='unknown' if finding['severity'] == 'info' else 'abnormal')]
        return [Finding(
            key='inspection.collection',
            severity='critical' if status != TaskRun.Status.SUCCESS else 'info',
            title='Infrastructure collection',
            detail=str(snapshot.get('summary') or target.error_message or status),
            state='normal' if status == TaskRun.Status.SUCCESS else 'abnormal',
        )]
    # A failed target is abnormal evidence, but it contains no normal evidence
    # for any previously selected finding and therefore cannot recover it.
    if target.status in {TaskRun.Status.FAILED, TaskRun.Status.PARTIAL}:
        return [Finding(
            key='execution.failure', severity='critical', title='Target execution failed',
            detail=target.error_message or target.status,
        )]
    return []


def maintenance_targets(now=None):
    """(target_type, target_id) pairs whose maintenance window covers this instant."""
    from net.models import MaintenanceWindow

    now = now or timezone.now()
    rows = MaintenanceWindow.objects.filter(
        is_enabled=True, starts_at__lte=now, ends_at__gt=now,
    ).values_list('target_type', 'target_id')
    return {(target_type, str(target_id)) for target_type, target_id in rows}


def _claim_deliveries(*, event=None, limit=1, now=None):
    now = now or timezone.now()
    event_id = getattr(event, 'pk', event)
    with transaction.atomic():
        due = Q(status=AlertDelivery.Status.PENDING)
        due |= Q(status=AlertDelivery.Status.RETRY, next_attempt_at__lte=now)
        due |= Q(status=AlertDelivery.Status.SENDING, lease_expires_at__lte=now)
        # 原来这里只领 summary —— 因为当时只有汇总会建投递行。单设备告警
        # （abnormal / recovery）现在也建投递行，写死 summary 会让那些行永远
        # 停在 PENDING。
        rows = AlertDelivery.objects.select_for_update().select_related('event', 'channel').filter(
            due, event__event_type__in=('summary', 'abnormal', 'recovery'))
        if event_id is not None:
            rows = rows.filter(event_id=event_id)
        # 维护窗口不拦汇总通知：summary 事件的 target_type 恒为 'task'，
        # 与 MaintenanceWindow 的三个资产类型永不相交，这段 exclude 从来没生效过。
        # 真正该做的是在生成汇总内容时把维护中的设备剔除（见 summary_data）。
        claimed = []
        for delivery in rows.order_by('created_at', 'pk')[:max(1, limit)]:
            if delivery.status == AlertDelivery.Status.SENDING and delivery.attempt_count >= delivery.max_attempts:
                delivery.status = AlertDelivery.Status.FAILED
                delivery.lease_expires_at = None
                delivery.lease_token = ''
                delivery.error_summary = 'Delivery lease expired after the final attempt.'
                delivery.save(update_fields={'status', 'lease_expires_at', 'lease_token', 'error_summary', 'updated_at'})
                _event_status(delivery.event_id)
                continue
            delivery.status = AlertDelivery.Status.SENDING
            delivery.attempt_count += 1
            delivery.attempted_at = now
            lease = (EMAIL_DELIVERY_LEASE_SECONDS
                     if delivery.channel.channel_type == 'email'
                     else DELIVERY_LEASE_SECONDS)
            delivery.lease_expires_at = now + timedelta(seconds=lease)
            delivery.lease_token = uuid4().hex
            delivery.next_attempt_at = None
            delivery.save(update_fields={
                'status', 'attempt_count', 'attempted_at', 'lease_expires_at', 'lease_token',
                'next_attempt_at', 'updated_at',
            })
            claimed.append((delivery.pk, delivery.lease_token))
        return claimed


def _event_status(event_id):
    event = AlertEvent.objects.select_for_update().get(pk=event_id)
    statuses = list(event.deliveries.values_list('status', flat=True))
    if statuses and all(status == AlertDelivery.Status.SENT for status in statuses):
        event.status = AlertEvent.Status.DELIVERED
    elif AlertDelivery.Status.SENT in statuses:
        event.status = AlertEvent.Status.PARTIAL
    elif statuses and all(status == AlertDelivery.Status.FAILED for status in statuses):
        event.status = AlertEvent.Status.FAILED
    elif AlertDelivery.Status.SENDING in statuses:
        event.status = AlertEvent.Status.SENDING
    else:
        event.status = AlertEvent.Status.PENDING
    event.save(update_fields={'status', 'updated_at'})


def _finish_delivery(delivery_id, token, result):
    now = timezone.now()
    with transaction.atomic():
        delivery = (AlertDelivery.objects.select_for_update()
                    .select_related('event', 'channel').get(pk=delivery_id))
        if delivery.status != AlertDelivery.Status.SENDING or delivery.lease_token != token:
            return delivery
        delivery.response_summary = summarize(result.response_summary, *delivery.channel.settings.values())
        delivery.error_summary = '' if result.success else delivery.response_summary
        delivery.lease_expires_at = None
        delivery.lease_token = ''
        if result.success:
            delivery.status = AlertDelivery.Status.SENT
            delivery.delivered_at = now
            delivery.next_attempt_at = None
        elif result.retryable and delivery.attempt_count < delivery.max_attempts:
            delivery.status = AlertDelivery.Status.RETRY
            delivery.next_attempt_at = now + timedelta(seconds=RETRY_DELAY_SECONDS)
            delivery.delivered_at = None
        else:
            delivery.status = AlertDelivery.Status.FAILED
            delivery.next_attempt_at = None
            delivery.delivered_at = None
        delivery.save(update_fields={
            'status', 'delivered_at', 'next_attempt_at', 'lease_expires_at', 'lease_token',
            'response_summary', 'error_summary', 'updated_at',
        })
        _event_status(delivery.event_id)
        return delivery


def deliver_due_alerts(*, event=None, limit=1):
    """Claim due rows briefly, send outside locks, then fence the result."""
    delivered = []
    for delivery_id, token in _claim_deliveries(event=event, limit=limit):
        # 这一整段都在 try 里：取行、取 channel、解密 settings、渲染消息，任何一步
        # 抛错都只影响这一行。放在外面的话异常会逃出 for 循环，本批剩余行不处理，
        # 而 claim 按 created_at 排序，坏行每轮都在队头 —— 一行坏数据就能让整个
        # 告警队列停摆到 attempt 耗尽。
        try:
            delivery = AlertDelivery.objects.select_related(
                'event', 'channel', 'template').get(pk=delivery_id)
            result = send_alert(
                delivery.channel,
                build_alert_message(delivery.event, delivery.channel, delivery.template))
        except Exception as exc:  # The durable row records an unexpected adapter failure.
            from net.alerts.base import DeliveryResult

            logging.getLogger(__name__).warning(
                'delivery=%s 发送前处理失败，按可重试记录', delivery_id, exc_info=True,
            )
            # delivery 可能压根没取到（get 抛了），所以脱敏用的 secret 单独兜一层：
            # 拿不到就不脱敏，能拿到就一定脱。
            secrets = ()
            try:
                secrets = tuple(delivery.channel.settings.values())
            except Exception:
                pass
            result = DeliveryResult(False, summarize(str(exc), *secrets), True)
        delivered.append(_finish_delivery(delivery_id, token, result))
    return delivered


def deliver_event(event) -> list[AlertDelivery]:
    return deliver_due_alerts(event=event, limit=100)


def process_persisted_target(target_run):
    """Commit alert rows and completion together, independently of the record.

    Failed processing stays eligible. Its attempt time moves it behind untouched
    work and older retries, so poison input cannot pin the reconciliation batch.
    """
    from net.inspections.executor import _database_guard

    target_id = getattr(target_run, 'pk', target_run)
    with _database_guard():
        try:
            with transaction.atomic():
                target = TaskTargetRun.objects.select_for_update().get(pk=target_id)
                # 域控同步、人员自动同步失败同样要报警：它们的 result_type 分别是
                # 'domain_sync'/'people_sync'，走 findings_for_target 的通用失败兜底
                # 生成 execution.failure。
                if target.task.task_type not in ALERTED_TASK_TYPES:
                    return []
                if target.status not in TaskRun.TERMINAL_STATUSES or target.alert_processed_at is not None:
                    return []
                findings = findings_for_target(target)
                events = process_target_findings(target, findings)
                observation = _normalised_findings(findings)
                snapshot = dict(target.result_snapshot or {})
                snapshot['alert_observation'] = {
                    'abnormal': any(item['state'] == 'abnormal' for item in observation),
                    'info': any(item['state'] == 'unknown' for item in observation),
                }
                now = timezone.now()
                TaskTargetRun.objects.filter(pk=target.pk).update(
                    alert_processed_at=now, alert_attempted_at=now, alert_processing_error='',
                    result_snapshot=snapshot,
                )
                return events
        except Exception as exc:
            # The failed transaction rolled back all alert/state writes. Audit
            # separately without reserving an event's unique slot with a fake
            # finding, which would otherwise prevent a later successful retry.
            # 只记类名会让界面上的错误完全查不动；带上消息，但先脱敏。
            message = summarize(f'{type(exc).__name__}: {exc}')
            TaskTargetRun.objects.filter(pk=target_id, alert_processed_at__isnull=True).update(
                alert_attempted_at=timezone.now(),
                alert_processing_error=f'Alert processing failed ({message}).',
            )
            # reconcile_terminal_targets retries this every cycle, so a reproducible bug
            # failed silently forever. Logged after the audit write is committed.
            logging.getLogger(__name__).warning(
                'Alert processing failed target=%s (%s)', target_id, type(exc).__name__,
                exc_info=True)
            return []


def reconcile_terminal_targets(*, limit=100):
    """Replay terminal results after a restart between record commit and alert work."""
    targets = list(TaskTargetRun.objects.filter(
        status__in=TaskRun.TERMINAL_STATUSES,
        alert_processed_at__isnull=True,
        task__task_type__in=ALERTED_TASK_TYPES,
    ).order_by(
        F('alert_attempted_at').asc(nulls_first=True), 'finished_at', 'pk')[:limit])
    for target in targets:
        process_persisted_target(target)
