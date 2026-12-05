import csv
import json
from collections.abc import Mapping
from datetime import date, datetime
from urllib.parse import quote

from django.core.exceptions import FieldDoesNotExist
from django.http import StreamingHttpResponse
from django.utils import timezone


FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r', '\n')


def _raw_value(record, source):
    if isinstance(record, Mapping):
        return record.get(source)
    value = record
    for part in source.split('__'):
        value = value.get(part) if isinstance(value, Mapping) else getattr(value, part, None)
        if value is None:
            break
    return value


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


def _spreadsheet_safe(value):
    if not isinstance(value, str) or not value:
        return value
    candidate = value.lstrip()
    if value.startswith(FORMULA_PREFIXES) or candidate.startswith(FORMULA_PREFIXES):
        return f"'{value}"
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


class _CsvBuffer:
    def write(self, value):
        return value


def export_filtered_csv(request, definition, queryset, filename):
    from index.common.table_query import apply_table_filters

    records, _state = apply_table_filters(
        request, queryset, definition, include_legacy_status=False,
    )

    # 导出的列跟着页面勾选的「显示列」走；一列都没勾就退回全部列，
    # 导出按钮上会写明这是全量导出。
    requested = [key for key in request.GET.get('columns', '').split(',') if key]
    if requested:
        known = {field.key: field for field in definition.fields}
        fields = [known[key] for key in requested if key in known] or list(definition.fields)
    else:
        fields = list(definition.fields)

    # 导出的列引用外键时（如门禁记录的 source__name），逐行回查会变成
    # 1 + 行数 条 SQL；按导出字段推导 join，未分页的 queryset 一次取回。
    records = _with_export_joins(records, fields)

    def rows():
        yield '﻿'
        writer = csv.writer(_CsvBuffer(), lineterminator='\r\n')
        yield writer.writerow([field.label for field in fields])
        iterator = records.iterator(chunk_size=1000) if hasattr(records, 'iterator') else iter(records)
        for record in iterator:
            yield writer.writerow([
                _spreadsheet_safe(_display_value(record, field))
                for field in fields
            ])

    response = StreamingHttpResponse(rows(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response
