"""Apply a parsed table state to ORM querysets or in-memory record lists.

Filtering, ordering and state wiring for one table definition.
"""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.core.exceptions import FieldError, ValidationError
from django.db.models import F, Q
from django.db.models.query import QuerySet
from django.utils import timezone

from index.common.table_options import (
    build_field_option_context,
    include_active_filter_options,
)
from index.common.table_query_params import (
    NUMBER_LOOKUPS,
    _parse_boolean,
    _parameter,
    _requested_filters,
    _requested_sort,
    _table_state,
)
from index.common.table_registry import TableDefinition, get_table_definition


def _filter_queryset(queryset, definition, filters):
    fields = {field.key: field for field in definition.fields}
    invalid_keys = []
    for key, value in filters.items():
        field = fields[key]
        field = replace(field, source=field.query_source or field.source)
        try:
            if field.kind == 'text':
                queryset = queryset.filter(**{f'{field.source}__icontains': value})
            elif field.kind == 'choice':
                allowed_values = {choice[0] for choice in field.choices}
                if not allowed_values or value in allowed_values:
                    if field.comparison == 'boolean':
                        boolean = _parse_boolean(value)
                        if boolean is not None:
                            queryset = queryset.filter(**{field.source: boolean})
                    else:
                        if field.source == '_report_level' and value == 'abnormal':
                            lookup = Q(**{f'{field.source}__in': ('warning', 'critical')})
                        else:
                            lookup = Q(**{field.source: value})
                        if field.comparison == 'related':
                            # 关联行命中后按主键子查询去重，不再对整行 distinct()：
                            # 整行去重会把 JSON 列一起塞进临时表（MariaDB 的
                            # "Using temporary"），而且外层排序也跟着变脆。
                            queryset = queryset.filter(
                                pk__in=queryset.order_by().filter(lookup).values('pk'),
                            )
                        else:
                            queryset = queryset.filter(lookup)
            elif field.kind == 'boolean':
                boolean = _parse_boolean(value)
                if boolean is not None:
                    queryset = queryset.filter(**{field.source: boolean})
            elif field.kind == 'number':
                queryset = queryset.filter(
                    **{f'{field.source}__{NUMBER_LOOKUPS[value["op"]]}': value['_number']},
                )
            elif field.kind in {'date', 'datetime'}:
                from_value = value['_from_date']
                to_value = value['_to_date']
                if field.kind == 'datetime':
                    # 半开区间，不用 __date。__date 让 MariaDB 先对列做 CONVERT_TZ 再截断成日期，
                    # 列上的索引直接用不上；而本机 mysql.time_zone_name 为空时 CONVERT_TZ 返回 NULL，
                    # 整列筛选静默失效。
                    #
                    # 日期边界必须是「本地时间的 0 点」，所以显式 make_aware。以前直接传 naive
                    # datetime，结果一样（Django 在 USE_TZ=True 下把 naive 当作 TIME_ZONE），
                    # 但那是隐式约定，每次筛选都会抛 RuntimeWarning，读代码的人也得去查文档
                    # 才能确定它到底按哪个时区解释。
                    if from_value:
                        queryset = queryset.filter(
                            **{f'{field.source}__gte': timezone.make_aware(
                                datetime.combine(from_value, time.min),
                            )},
                        )
                    if to_value:
                        queryset = queryset.filter(
                            **{f'{field.source}__lt': timezone.make_aware(
                                datetime.combine(to_value + timedelta(days=1), time.min),
                            )},
                        )
                else:
                    if from_value:
                        queryset = queryset.filter(
                            **{f'{field.source}__gte': from_value},
                        )
                    if to_value:
                        queryset = queryset.filter(
                            **{f'{field.source}__lte': to_value},
                        )
        except (FieldError, TypeError, ValidationError, ValueError):
            invalid_keys.append(key)
    for key in invalid_keys:
        filters.pop(key, None)
    return queryset


def apply_table_query(request, queryset, definition: TableDefinition, *, prefix='', include_legacy_status=True):
    field_options, field_option_modes = build_field_option_context(
        queryset, definition,
    )
    filters = _requested_filters(request, definition, prefix)
    queryset = _filter_queryset(queryset, definition, filters)
    include_active_filter_options(
        field_options, field_option_modes, filters,
    )

    sort_field, sort, order = _requested_sort(request, definition, prefix)
    source = sort_field.query_source or sort_field.source
    ordering = f'-{source}' if order == 'desc' else source
    if definition.record_semantics:
        ordering = F(source).desc(nulls_first=True) if order == 'desc' else F(source).asc(nulls_last=True)
    table_state = _table_state(
        request, definition, prefix, filters, sort, order,
        include_legacy_status=include_legacy_status,
    )
    table_state['field_options'] = field_options
    table_state['field_option_modes'] = field_option_modes
    if definition.record_semantics:
        category = request.GET.get(_parameter(prefix, 'category'), '').strip()
        field = next((field for field in definition.fields if field.key == 'category'), None)
        table_state['category'] = category
        table_state['categories'] = [value for value, _ in field_options.get('category', ())]
        table_state['parameter_names']['category'] = _parameter(prefix, 'category')
        if category:
            queryset = queryset.filter(**{field.query_source or field.source: category}) if field else queryset.none()
    return queryset.order_by(ordering, 'pk'), table_state


def query_without_page(request, page_parameter='page'):
    params = request.GET.copy()
    params.pop(page_parameter, None)
    return params.urlencode()


def preserve_table_parameters(table_state, parameters):
    preserved = {
        str(name): str(value)
        for name, value in parameters.items()
        if value not in (None, '')
    }
    table_state['preserved_parameters'] = preserved
    table_state['reset_query'] = urlencode(preserved)
    return table_state


def _record_value(record, field):
    from net.data_exchange.table_csv import _raw_value
    return _raw_value(record, field.source)


def _record_matches(record, field, value):
    actual = _record_value(record, field)
    if field.kind == 'text':
        return value.lower() in str(actual or '').lower()
    if field.kind == 'choice':
        if field.source == 'result_level' and value == 'abnormal':
            return actual in ('warning', 'critical')
        if field.comparison == 'boolean':
            boolean = _parse_boolean(value)
            return boolean is None or actual is boolean
        return actual == value
    if field.kind == 'boolean':
        boolean = _parse_boolean(value)
        return boolean is None or actual is boolean
    if field.kind in {'date', 'datetime'}:
        from_value = value['_from_date']
        to_value = value['_to_date']
        if isinstance(actual, datetime):
            actual = (timezone.localtime(actual) if timezone.is_aware(actual) else actual).date()
        if isinstance(actual, date):
            return (from_value is None or actual >= from_value) and (to_value is None or actual <= to_value)
        return False
    return True


def apply_record_table(request, records, definition, *, prefix=''):
    if isinstance(definition, str):
        definition = get_table_definition(definition)
    records = list(records)
    field_options, field_option_modes = build_field_option_context(
        records, definition,
    )
    filters = _requested_filters(request, definition, prefix)
    include_active_filter_options(
        field_options, field_option_modes, filters,
    )
    fields = {field.key: field for field in definition.fields}
    filtered = [
        record for record in records
        if all(_record_matches(record, fields[key], value) for key, value in filters.items())
    ]

    category = request.GET.get(_parameter(prefix, 'category'), '').strip()
    if category:
        from net.data_exchange.table_csv import _raw_value
        filtered = [record for record in filtered if _raw_value(record, 'category') == category]
    sort_field, sort, order = _requested_sort(request, definition, prefix)
    # Empty values always sort last, in both directions. A single reverse= on a
    # (is_none, value) key would also flip the marker and put empties first.
    def sort_value(record):
        return _record_value(record, sort_field)
    present = [record for record in filtered if sort_value(record) is not None]
    missing = [record for record in filtered if sort_value(record) is None]
    present.sort(key=sort_value, reverse=order == 'desc')
    filtered = present + missing
    state = _table_state(
        request, definition, prefix, filters, sort, order,
        include_legacy_status=False,
    )
    state['category'] = category
    from net.data_exchange.table_csv import _raw_value
    state['categories'] = sorted({value for record in records if (value := _raw_value(record, 'category'))})
    state['parameter_names']['category'] = _parameter(prefix, 'category')
    state['field_options'] = field_options
    state['field_option_modes'] = field_option_modes
    return filtered, state


def apply_table_filters(
    request,
    source,
    definition,
    *,
    prefix='',
    include_legacy_status=True,
):
    """Apply one allowlisted filter/sort contract to ORM or record sources."""
    # Old PC report bookmarks used a binary outcome. Keep that selection
    # visible and filter both actionable severity levels instead of dropping it.
    if (definition.key == 'computer_inspections'
            and request.GET.get(_parameter(prefix, 'filter_status'), '').strip() == 'abnormal'):
        definition = replace(definition, fields=tuple(
            replace(field, choices=field.choices + (('abnormal', '异常'),))
            if field.key == 'status' else field
            for field in definition.fields
        ))
    if hasattr(source, 'apply_query'):
        return source.apply_query(request, definition, prefix=prefix,
                                  include_legacy_status=include_legacy_status)
    if isinstance(source, QuerySet):
        return apply_table_query(
            request,
            source,
            definition,
            prefix=prefix,
            include_legacy_status=include_legacy_status,
        )
    return apply_record_table(request, source, definition, prefix=prefix)
