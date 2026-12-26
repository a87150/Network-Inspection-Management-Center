"""Validate the payload shape shared by the Windows Agent and SSH collectors."""

from ipaddress import ip_address

from net.infrastructure.collection import CollectionResult
from net.infrastructure.sanitization import sanitize
from net.inspections.selection import WINDOWS_FIELDS, selected_fields


def valid_windows_network(value):
    """Validate the shipped Agent's interface array without normalizing evidence."""
    if not isinstance(value, list):
        return False
    for interface in value:
        if (not isinstance(interface, dict)
                or not isinstance(interface.get('interface'), str)
                or not interface['interface'].strip()):
            return False
        for field in ('ipv4', 'gateway', 'dns'):
            addresses = interface.get(field)
            if not isinstance(addresses, list):
                return False
            for address in addresses:
                # PowerShell @($null) emits [null] for an absent address/gateway.
                if address is None:
                    continue
                if not isinstance(address, str):
                    return False
                try:
                    parsed = ip_address(address)
                except ValueError:
                    return False
                if field != 'dns' and parsed.version != 4:
                    return False
    # [] explicitly reports no interfaces; missing/null never reaches this path.
    return True


def windows_collection_errors(payload, selected_items, secrets=()):
    errors = payload.get('collection_errors') if isinstance(payload, dict) else None
    requested = WINDOWS_FIELDS if selected_items is None else set(selected_items)
    if not isinstance(errors, dict):
        return {}
    result = {}
    for item in requested:
        messages = errors.get(item)
        if isinstance(messages, str):
            messages = [messages]
        if isinstance(messages, list):
            safe = [sanitize(message, secrets=secrets) for message in messages if isinstance(message, str) and message.strip()]
            if safe:
                result[item] = safe
    return result


def windows_collection_result(payload, selected_items=None, *, secrets=(), duration_ms=0):
    """Turn an Agent-shaped payload into the collector result used by task records."""
    if not isinstance(payload, dict):
        payload = {}
    physical_disks = payload.get('physical_disks')
    field_errors = windows_collection_errors(payload, selected_items, secrets)
    payload = selected_fields(payload, selected_items, WINDOWS_FIELDS)
    if field_errors:
        payload['collection_errors'] = field_errors
    field_errors = payload.pop('collection_errors', {})
    data = {}
    missing = []
    incomplete = []
    diagnostics = []
    for item in WINDOWS_FIELDS if selected_items is None else selected_items:
        value = next((payload[key] for key in WINDOWS_FIELDS.get(item, (item,)) if key in payload), None)
        if item in ('services', 'logs', 'storage_status'):
            valid = isinstance(value, list) and all(isinstance(row, (dict, str)) and bool(row) for row in value)
        elif item == 'computer_name':
            valid = isinstance(value, str) and bool(value.strip())
        elif item in ('cpu', 'memory'):
            number = value.get('usage_percent' if item == 'cpu' else 'used_percent') if isinstance(value, dict) else None
            valid = isinstance(number, (int, float)) and not isinstance(number, bool) and 0 <= number <= 100
        elif item == 'network_info':
            valid = valid_windows_network(value)
        else:
            valid = isinstance(value, dict) and bool(value) and any(v is not None for v in value.values())
        # Only services can retain a non-empty partial array: other field
        # errors make even a well-shaped value incomplete evidence.  An
        # empty service array with an error cannot prove no rows were omitted.
        if item in field_errors and (item != 'services' or value == []):
            valid = False
        if valid:
            data[item] = value
        else:
            missing.append(item)
        if item in field_errors:
            diagnostics.append(item + '（' + '；'.join(field_errors[item]) + '）')
            if valid:
                incomplete.append(item)
    if 'storage_status' in data and isinstance(physical_disks, list):
        data['physical_disks'] = physical_disks
        payload['physical_disks'] = physical_disks
    status = 'partial' if (missing or incomplete) and data else 'failed' if missing else 'success'
    message = '缺少有效采集证据：' + ', '.join(missing) if missing else ''
    if incomplete:
        message += ('；' if message else '') + '已取得部分证据，采集受限：' + ', '.join(incomplete)
    if diagnostics:
        message += ('；' if message else '') + '采集错误：' + '；'.join(diagnostics)
    if field_errors:
        payload['collection_errors'] = field_errors
    return CollectionResult(True, status, message, data=data, raw=payload, duration_ms=duration_ms)
