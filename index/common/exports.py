import copy
import json
from datetime import date, datetime

from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from index.common.table_query import apply_table_filters
from index.common.table_registry import get_table_definition, project_record_definition
from net.data_exchange.table_csv import _raw_value, export_csv
from net.models import (
    Computer,
    ComputerLogFile,
    Domain_Account,
    Domain_Computer,
    Domain_Group,
    WeakCurrentDevice,
    Network_Device,
    People,
    Server,
    TaskRun,
    TaskTargetRun,
    AlertEvent,
)

from inspections.records import (
    RECORD_PAGES,
    _computer_analysis_records,
    _error_records,
    _infrastructure_records,
    _inspection_records,
)


def _display_value(record, field):
    value = _raw_value(record, field.export_source or field.source)
    if value is None:
        return ''
    if field.kind == 'boolean':
        return '是' if value else '否'
    if field.kind == 'choice':
        if field.comparison == 'boolean':
            value = 'normal' if value else 'abnormal'
        labels = {str(key): label for key, label in field.choices}
        return labels.get(str(value), value)
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return value


def _related_paths(model, fields):
    """导出字段里跨外键的路径，用一条 JOIN 取回而不是逐行回查。

    只认 many_to_one/one_to_one：反向 FK 不能 select_related，JSON 路径
    （details__enrichment__x）或注解列（_report_asset）的第一段也不是关系
    字段，遇到就停。
    """
    paths = []
    for field in fields:
        parts = (field.export_source or field.source).split('__')
        current = model
        path = []
        for part in parts[:-1]:
            try:
                relation = current._meta.get_field(part)
            except FieldDoesNotExist:
                break
            if not (relation.many_to_one or relation.one_to_one):
                break
            path.append(part)
            current = relation.related_model
        else:
            if path:
                paths.append('__'.join(path))
    return tuple(dict.fromkeys(paths))


def _with_export_joins(records, fields):
    """给导出来源补上字段引用的外键 join（例如 access_records.source）。"""
    model = getattr(records, 'model', None)
    if model is None or not hasattr(records, 'select_related'):
        return records
    paths = _related_paths(model, fields)
    return records.select_related(*paths) if paths else records


def _export_fields(request, definition):
    # 导出的列跟着页面勾选的「显示列」走；一列都没勾就退回全部列，
    # 导出按钮上会写明这是全量导出。
    requested = [key for key in request.GET.get('columns', '').split(',') if key]
    if requested:
        known = {field.key: field for field in definition.fields}
        return [known[key] for key in requested if key in known] or list(definition.fields)
    return list(definition.fields)


def _export_rows(records, fields):
    yield [field.label for field in fields]
    iterator = records.iterator(chunk_size=1000) if hasattr(records, 'iterator') else iter(records)
    for record in iterator:
        yield [_display_value(record, field) for field in fields]


MODEL_TABLES = {
    'computer_logs': ComputerLogFile,
    'people': People,
    'computers': Computer,
    'networks': Network_Device,
    'servers': Server,
    'weakcurrent': WeakCurrentDevice,
    'domain_accounts': Domain_Account,
    'domain_computers': Domain_Computer,
    'domain_groups': Domain_Group,
    'task_runs': TaskRun,
    'alert_events': AlertEvent,
}


def _table_source(request, table_key, scope):
    if table_key in MODEL_TABLES:
        if scope:
            raise Http404('该表不支持分组导出')
        queryset = MODEL_TABLES[table_key].objects.all()
        if table_key == 'computer_logs':
            queryset = queryset.filter(retained=True)
        if table_key == 'alert_events':
            queryset = queryset.prefetch_related('deliveries__channel')
        return queryset
    if table_key == 'computer_inspections':
        if scope:
            raise Http404('该表不支持分组导出')
        task = None
        if request.GET.get('task'):
            try:
                task = get_object_or_404(TaskRun, pk=request.GET['task'], task_type='computer_analysis')
            except (ValidationError, ValueError) as exc:
                raise Http404('任务无效') from exc
        return _computer_analysis_records(request.GET.get('target', '').strip(), task=task)
    if table_key == 'computer_errors':
        if scope:
            raise Http404('该表不支持分组导出')
        from inspections.result_query import computer_queryset
        return computer_queryset().filter(_error_total__gt=0)
    if table_key == 'inspection_records':
        if scope:
            if scope not in RECORD_PAGES:
                raise Http404('未知的巡检类型')
            task = None
            if request.GET.get('task'):
                device_type = {'networks': 'network_device', 'servers': 'server', 'weakcurrent': 'monitor'}[scope]
                try:
                    task = get_object_or_404(TaskRun, pk=request.GET['task'], task_type='inspection',
                                             inspection_profile__device_type=device_type)
                except (ValidationError, ValueError) as exc:
                    raise Http404('任务无效') from exc
            return _infrastructure_records(
                scope, target=request.GET.get('target', '').strip(), task=task,
            )
        return _inspection_records()
    if table_key == 'access_records':
        if scope:
            raise Http404('该表不支持分组导出')
        from net.models import AccessRecord
        return AccessRecord.objects.all()
    if table_key == 'error_records' and not scope:
        return _error_records()
    if table_key == 'task_targets' and scope:
        try:
            task = TaskRun.objects.get(pk=scope)
        except (TaskRun.DoesNotExist, ValidationError, ValueError) as exc:
            raise Http404('未知的任务') from exc
        if task.task_type in TaskRun.PEOPLE_INTERACTIVE_TASK_TYPES:
            from people.integrations import require_people_owner
            require_people_owner(request, task)
        return TaskTargetRun.objects.filter(task=task)
    raise Http404('未知的数据表')


# 域对象三张表在页面里用页签前缀（accounts_filter_x）互不打架，导出端点没有页签
# 概念，所以把带前缀的参数补一份无前缀别名，筛选才会真的跟着导出走。
EXPORT_PARAMETER_PREFIXES = {
    'domain_accounts': 'accounts',
    'domain_computers': 'computers',
    'domain_groups': 'groups',
}


def _with_unprefixed_parameters(request, table_key):
    prefix = EXPORT_PARAMETER_PREFIXES.get(table_key)
    if not prefix:
        return request
    data = request.GET.copy()
    for key in list(data):
        if key.startswith(f'{prefix}_'):
            data.setdefault(key[len(prefix) + 1:], data[key])
    if data == request.GET:
        return request
    alias = copy.copy(request)
    alias.GET = data
    return alias


def _selected_only(request, source):
    """导出所选：前端把勾选的主键逗号拼在 target_ids 里，只导这些行。"""
    raw = (request.GET.get('target_ids') or '').strip()
    if not raw:
        return source
    wanted = {value.strip() for value in raw.split(',') if value.strip()}
    if not wanted:
        return source
    if hasattr(source, 'filter'):
        model = getattr(source, 'model', None)
        if model is None:
            return source
        try:
            keys = [model._meta.pk.to_python(value) for value in wanted]
        except (ValidationError, ValueError):
            return source.none()
        return source.filter(pk__in=keys)
    return [row for row in source if str(_row_pk(row)) in wanted]


def _row_pk(row):
    if isinstance(row, dict):
        return row.get('id') or row.get('pk') or ''
    return getattr(row, 'pk', '')


def table_export(request, table_key, scope=''):
    try:
        definition = get_table_definition(table_key)
    except KeyError as exc:
        raise Http404('未知的数据表') from exc
    request = _with_unprefixed_parameters(request, table_key)
    source = _selected_only(request, _table_source(request, table_key, scope))
    if table_key == 'computer_inspections':
        definition = project_record_definition('computers')
    elif table_key == 'inspection_records' and scope in RECORD_PAGES:
        definition = project_record_definition(scope)
    records, _state = apply_table_filters(
        request, source, definition, include_legacy_status=False,
    )
    fields = _export_fields(request, definition)
    # 导出的列引用外键时（如门禁记录的 source__name），逐行回查会变成
    # 1 + 行数 条 SQL；按导出字段推导 join，未分页的 queryset 一次取回。
    records = _with_export_joins(records, fields)
    return export_csv(_export_rows(records, fields), f'{table_key}.csv')
