"""Administrator-only task-summary template editor and local preview."""
from uuid import UUID

from django import forms
from django.contrib import messages
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from index.common.access import admin_required
from net.alerts.templates import (
    MAX_BODY_TEMPLATE_LENGTH, VARIABLES, DEVICE_VARIABLES,
    PRESETS, DEVICE_PRESETS,
    render_device_alert, render_task_summary,
    template_variables, validate_template,
)


TRIGGER_CHOICES = (('summary', '任务汇总'), ('device', '单设备告警'))


class AlertNotificationTemplateForm(forms.Form):
    name = forms.CharField(label='模板名称', max_length=64,
        widget=forms.TextInput(attrs={'class': 'form-control'}))
    trigger = forms.ChoiceField(label='通知时机', choices=TRIGGER_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}))
    # 展示模式不再是一个开关：改用「简洁示例 / 详细示例」按钮直接把内容填进字段，
    # 填进去的就是最终会发出去的东西，不需要用户再猜档位和自定义谁优先。
    title_template = forms.CharField(label='自定义标题', max_length=255, required=False,
        widget=forms.TextInput(attrs={'class': 'form-control'}))
    body_template = forms.CharField(label='自定义正文', max_length=MAX_BODY_TEMPLATE_LENGTH,
        required=False, widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 6}))

    def clean(self):
        cleaned = super().clean()
        # 变量集取决于通知时机：汇总用任务维度变量，单设备用设备维度变量。
        allowed = template_variables(cleaned.get('trigger') or 'summary')
        for field in ('title_template', 'body_template'):
            value = cleaned.get(field) or ''
            try:
                validate_template(value, allowed)
            except forms.ValidationError as exc:
                self.add_error(field, exc)
        return cleaned


DEVICE_PREVIEW_DATA = {
    'device_name': '示例服务器 A', 'device_ip': '192.0.2.10',
    'target_type': 'server', 'status': 'abnormal', 'tasks_name': '夜间巡检',
    'occurred_at': '2026-09-09 09:01:30', 'details_url': '/alerts/example/',
    'issues': ['磁盘使用率偏高', '采集失败'], 'recovered_count': 1,
}

PREVIEW_DATA = {
    'task_name': '示例服务器巡检', 'task_status': '部分成功', 'task_type': '服务器巡检',
    'total': 10, 'normal': 7, 'abnormal': 2, 'recovered': 1, 'failed': 1,
    'cancelled': 0, 'skipped': 0, 'info': 0,
    'started_at': '2026-09-09 09:00:00', 'finished_at': '2026-09-09 09:01:30',
    'duration': '90 秒', 'details_url': '/tasks/00000000-0000-0000-0000-000000000001/',
    'issues': ['示例服务器 A：磁盘使用率偏高', '示例服务器 B：采集失败'],
    'recoveries': ['示例服务器 C：CPU 使用率恢复正常'],
}


def _template_or_none(request, requested):
    """定位要编辑的模板；找不到就回落默认并提示。

    早先这里对非法 id 直接抛 ValidationError（500），合法但不存在的 id 则
    静默打开默认模板（用户以为在编辑 A、实际在覆盖默认）。改成回落 + 提示：
    模板被删或书签失效时弹窗必须还能打开，但不能让人不知道自己编辑的是哪条。
    """
    from net.models import AlertNotificationTemplate
    if requested:
        row = None
        try:
            row = AlertNotificationTemplate.objects.filter(pk=UUID(str(requested))).first()
        except (ValueError, TypeError):
            row = None
        if row is not None:
            return row
        messages.warning(request, '指定的告警模板不存在，已切换到默认模板。')
    # 没指定就落在这个时机的默认模板上（没有默认就取第一条）。
    return (AlertNotificationTemplate.objects.filter(is_default=True).order_by('trigger').first()
            or AlertNotificationTemplate.objects.order_by('trigger', 'name').first())



def _presets(presets):
    """把内置预设摊平成按钮要用的形状。"""
    labels = {'compact': '简洁示例', 'detailed': '详细示例'}
    return [{'mode': mode, 'label': labels.get(mode, mode),
             'title': presets[mode]['title_template'],
             'body': presets[mode]['body_template']}
            for mode in ('compact', 'detailed')]


def _template_groups():
    """按通知时机分组，供弹窗顶部的切换列表使用。"""
    from net.models import AlertNotificationTemplate
    groups = []
    for value, label in TRIGGER_CHOICES:
        rows = AlertNotificationTemplate.objects.filter(trigger=value).order_by('-is_default', 'name')
        if rows:
            groups.append({'value': value, 'label': label, 'templates': list(rows)})
    return groups


@never_cache
@admin_required
@require_http_methods(['GET', 'POST'])
@csrf_protect
def alert_template_settings(request):
    from net.models import AlertNotificationTemplate
    requested = (request.GET.get('template') or request.POST.get('template_id') or '').strip()
    if request.method == 'POST':
        # POST 没带 template_id 就是新建。带上才改现有那条。
        creating = not requested
    else:
        creating = request.GET.get('new') == '1'
    current = None if creating else _template_or_none(request, requested)
    initial = {
        'name': '' if creating else (getattr(current, 'name', '') or '默认任务汇总'),
        'trigger': getattr(current, 'trigger', 'summary') or 'summary',
        'mode': getattr(current, 'mode', 'compact') or 'compact',
        'title_template': getattr(current, 'title_template', '') or '',
        'body_template': getattr(current, 'body_template', '') or '',
    }
    form = AlertNotificationTemplateForm(
        request.POST if request.method == 'POST' else None,
        initial=initial, auto_id='alert-template-%s')
    saved, preview, status = False, None, 200
    # 预览走 POST 的 action=preview：用表单当前值渲染，不写库。
    # 以前是 GET ?preview=1，读的是数据库里的旧值，用户刚填的正文会被整页替换掉。
    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        valid = form.is_valid()
        if action not in ('save', 'preview', 'delete', 'set_default'):
            form.add_error(None, '未知操作，请选择保存、预览或删除。')
            valid = False
        if action == 'set_default':
            # 每种触发时机只有一个默认模板：提升这一个，同类的其他模板让位。
            if current is None:
                status = 404
            elif current.is_default:
                saved = True
            else:
                from django.db import transaction
                with transaction.atomic():
                    AlertNotificationTemplate.objects.filter(
                        trigger=current.trigger, is_default=True,
                    ).exclude(pk=current.pk).update(is_default=False)
                    current.is_default = True
                    current.save(update_fields=['is_default'])
                saved = True
        elif action == 'delete':
            if current is None:
                status = 404
            elif current.is_default:
                form.add_error(None, '默认模板不能删除；先把别的模板设为默认。')
                status = 400
            else:
                from django.db.models.deletion import ProtectedError
                try:
                    current.delete()
                except ProtectedError:
                    # 被告警策略路由或历史投递行引用时 PROTECT 会拦下。原来这里
                    # 直接 500，用户只看到一句服务器错误，不知道是「有引用」。
                    form.add_error(
                        None, '该模板已被告警策略或历史通知引用，不能删除；先解除引用再删。')
                    status = 400
                else:
                    saved = True
                    current = AlertNotificationTemplate.objects.filter(trigger='summary').first()
                    form = AlertNotificationTemplateForm(initial={
                        'name': getattr(current, 'name', '') or '默认任务汇总',
                        'trigger': getattr(current, 'trigger', 'summary') or 'summary',
                        'mode': getattr(current, 'mode', 'compact') or 'compact',
                        'title_template': getattr(current, 'title_template', '') or '',
                        'body_template': getattr(current, 'body_template', '') or '',
                    }, auto_id='alert-template-%s')
        elif valid:
            data = dict(form.cleaned_data)
            if action == 'save':
                if current is None:
                    current = AlertNotificationTemplate(
                        is_default=not AlertNotificationTemplate.objects.filter(
                            trigger=data['trigger'], is_default=True).exists())
                for field, value in data.items():
                    setattr(current, field, value)
                current.save()
                saved = True
            # 表单里已经没有 mode 字段，但真实发送是按库里的 mode 渲染的。不补这一项，
            # 预览会一律按 compact 兜底：detailed 模板标题正文留空时，预览显示简洁预设、
            # 实际发出去是详细预设。
            data.setdefault('mode', getattr(current, 'mode', 'compact') or 'compact')
            # 预览要跟真实通知长得一样：示例数据里的相对路径补成当前站点的完整地址，
            # 不然看不出收件人点开是什么效果。
            preview_data = dict(PREVIEW_DATA)
            device_preview_data = dict(DEVICE_PREVIEW_DATA)
            for sample in (preview_data, device_preview_data):
                sample['details_url'] = request.build_absolute_uri(sample['details_url'])
            rendered = (render_device_alert(device_preview_data, template=data)
                        if data['trigger'] == 'device'
                        else render_task_summary(preview_data, template=data))
            preview = rendered
        else:
            status = 400
    if (request.method == 'POST' and status < 400 and action == 'delete' and saved
            and request.headers.get('X-Form-Ajax')):
        # 删除成功不关窗：弹窗切到剩下的模板继续编辑。直接回 HTML 会被
        # data-form-ajax 当成功处理顺手关掉，用户正要改别的还得重新点开。
        from django.http import JsonResponse
        return JsonResponse({
            'ok': True,
            'message': '模板已删除。',
            'keepOpen': True,
            'reload': reverse('alert_template_settings'),
        })
    if status >= 400 and request.method == 'POST' and request.headers.get('X-Form-Ajax'):
        # 校验失败必须回 JSON：data-form-ajax 只认 application/json 才会把错误留在
        # 框里，回 HTML 会被当成功处理、直接把弹窗关掉，用户看到的就是「保存不了」。
        from django.http import JsonResponse
        errors = [message for messages_ in form.errors.values() for message in messages_]
        errors += [str(message) for message in form.non_field_errors()]
        return JsonResponse({'ok': False, 'errors': errors or ['保存失败，请检查填入内容。']},
                            status=status)
    return render(request, 'alerts/template_modal.html', {
        'template_form': form, 'template_saved': saved, 'template_preview': preview,
        # 两套变量都传：页面里切换「通知时机」不用回服务端，前端自己换列表。
        'template_summary_variables': VARIABLES,
        'template_device_variables': DEVICE_VARIABLES,
        # 重渲染时要用「表单里现在的」trigger，不能用打开弹窗时的旧值：
        # 否则改成单设备再预览，变量列表还是汇总那套，插进去保存就被拒。
        'template_trigger': form['trigger'].value() if form.is_bound else initial['trigger'],
        # 示例模板：点一下把内容填进标题和正文，之后随用户继续改。
        'template_summary_presets': _presets(PRESETS),
        'template_device_presets': _presets(DEVICE_PRESETS),
        'template_groups': _template_groups(),
        'current_template_id': str(current.pk) if current is not None else '',
        'template_is_new': creating,
        'template_can_delete': '0' if (current is None or current.is_default) else '1',
        # 非默认模板才需要「设为默认」；已经是默认的就不用显示这个按钮。
        'template_can_be_default': (
            current is not None and not current.is_default and not creating),
    }, status=status)
