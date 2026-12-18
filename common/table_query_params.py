"""Parse request parameters into the table state for a query contract.

Holds parameter naming, page size, sort order and allowlisted filters.
"""

from decimal import Decimal, InvalidOperation

from django.utils.dateparse import parse_date


PAGE_SIZES = (20, 50, 100, 200, 500)

# One operator vocabulary for every numeric column; eq maps to the bare lookup.
NUMBER_LOOKUPS = {'gt': 'gt', 'lt': 'lt', 'eq': 'exact'}


def _parameter(prefix, name):
    return f'{prefix}_{name}' if prefix else name


def _parse_boolean(value):
    values = {
        'true': True, '1': True, 'yes': True, 'normal': True,
        'false': False, '0': False, 'no': False, 'abnormal': False,
    }
    return values.get(value.strip().lower())


def _parse_filter_date(value):
    if not value:
        return None
    try:
        return parse_date(value)
    except ValueError:
        return None


def _page_size(value, default):
    try:
        requested = int(value)
    except (TypeError, ValueError):
        return default
    if requested in PAGE_SIZES:
        return requested
    if requested <= PAGE_SIZES[0]:
        return PAGE_SIZES[0]
    if requested >= PAGE_SIZES[-1]:
        return PAGE_SIZES[-1]
    return max(size for size in PAGE_SIZES if size < requested)


def _table_state(request, definition, prefix, filters, sort, order, *, include_legacy_status=True):
    page_size = _page_size(
        request.GET.get(_parameter(prefix, 'page_size')),
        definition.default_page_size,
    )
    state = {
        'filters': filters,
        'sort': sort,
        'order': order,
        'page_size': page_size,
        'field_definitions': definition.fields,
        'default_visible_fields': tuple(field for field in definition.fields if field.default_visible),
        'default_filter_fields': tuple(field for field in definition.fields if field.default_filter),
        'prefix': prefix,
        'parameter_names': {
            name: _parameter(prefix, name)
            for name in ('sort', 'order', 'page_size')
        },
    }
    state['active_filter_keys'] = tuple(filters)
    fields = {field.key: field for field in definition.fields}
    state['has_active_optional_filters'] = any(
        not fields[key].default_filter for key in filters
    )
    if include_legacy_status:
        state['status'] = request.GET.get(_parameter(prefix, 'status'), '').strip()
        state['parameter_names']['status'] = _parameter(prefix, 'status')
    return state


def _requested_sort(request, definition, prefix):
    sortable_fields = {field.key: field for field in definition.fields if field.sortable}
    requested = request.GET.get(_parameter(prefix, 'sort'), definition.default_sort)
    sort = requested if requested in sortable_fields else definition.default_sort
    order = request.GET.get(_parameter(prefix, 'order'), definition.default_order).lower()
    return sortable_fields[sort], sort, order if order in {'asc', 'desc'} else definition.default_order


def _requested_filters(request, definition, prefix):
    filters = {}
    for field in definition.fields:
        if not field.filterable:
            continue
        if field.kind in {'date', 'datetime'}:
            from_value = request.GET.get(_parameter(prefix, f'filter_{field.key}_from'), '').strip()
            to_value = request.GET.get(_parameter(prefix, f'filter_{field.key}_to'), '').strip()
            parsed_from = _parse_filter_date(from_value)
            parsed_to = _parse_filter_date(to_value)
            if parsed_from or parsed_to:
                filters[field.key] = {
                    'from': parsed_from.isoformat() if parsed_from else '',
                    'to': parsed_to.isoformat() if parsed_to else '',
                    '_from_date': parsed_from,
                    '_to_date': parsed_to,
                }
            continue
        if field.kind == 'number':
            operator = request.GET.get(_parameter(prefix, f'filter_{field.key}_op'), '').strip()
            raw = request.GET.get(_parameter(prefix, f'filter_{field.key}'), '').strip()
            if not raw:
                continue
            try:
                number = Decimal(raw)
            except (InvalidOperation, ValueError):
                continue
            filters[field.key] = {
                'op': operator if operator in NUMBER_LOOKUPS else 'gt',
                'value': raw,
                '_number': number,
            }
            continue
        value = request.GET.get(_parameter(prefix, f'filter_{field.key}'), '').strip()
        if not value:
            continue
        if field.kind == 'choice':
            allowed_values = {choice[0] for choice in field.choices}
            if allowed_values and value not in allowed_values:
                continue
            if field.comparison == 'boolean' and _parse_boolean(value) is None:
                continue
        if field.kind == 'boolean' and _parse_boolean(value) is None:
            continue
        filters[field.key] = value
    for key, value in definition.default_filters:
        filters.setdefault(key, value)
    return filters
