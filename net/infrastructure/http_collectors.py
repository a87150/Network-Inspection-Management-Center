from xml.etree import ElementTree
from time import monotonic
from urllib.parse import unquote_plus, urlsplit, urlunsplit

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from net.devices.security.payload import normalize_security_payload, collect_native_configuration
from net.infrastructure.collection import CollectionResult, Timer
from net.infrastructure.sanitization import sanitize
from net.infrastructure.windows_collection import windows_collection_result
from net.infrastructure.xml_safe import safe_fromstring
from net.inspections.selection import SECURITY_FIELDS, selected_fields


def _xml_fields(node):
    """Retain parent paths and repeated elements so logs cannot impersonate status."""
    if len(node) == 0:
        return node.text
    grouped = {}
    for child in node:
        grouped.setdefault(child.tag.split('}')[-1], []).append(_xml_fields(child))
    return {key: values[0] if len(values) == 1 else values for key, values in grouped.items()}


def _response_data(response, *, structured_xml=False):
    content_type = response.headers.get('content-type', '').lower()
    if 'json' in content_type:
        return response.json()
    text = response.text.strip()
    try:
        return response.json()
    except ValueError:
        pass
    if text.startswith('<'):
        root = safe_fromstring(text)
        if structured_xml:
            return _xml_fields(root)
        return {node.tag.split('}')[-1]: node.text for node in root.iter() if len(node) == 0}
    return {'response': text}


def _request(url, token='', username='', password='', verify_ssl=True, timeout=12, digest=False, selected_items=None, structured_xml=False, error_body=False):
    headers = {'Accept': 'application/json, application/xml, text/xml'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    auth = None
    if username:
        auth_class = HTTPDigestAuth if digest else HTTPBasicAuth
        auth = auth_class(username, password or '')
    options = {} if selected_items is None else {'params': {'fields': ','.join(selected_items)}}
    if selected_items is not None:
        parts = urlsplit(url)
        query = '&'.join(part for part in parts.query.split('&')
                         if unquote_plus(part.partition('=')[0]).lower() != 'fields')
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))
    response = requests.get(url, headers=headers, auth=auth, timeout=timeout, verify=verify_ssl, **options)
    try:
        response.raise_for_status()
    except requests.HTTPError:
        if error_body:
            try:
                detail = _response_data(response, structured_xml=structured_xml).get('error')
            except (ValueError, ElementTree.ParseError, AttributeError):
                detail = None
            if isinstance(detail, str) and detail.strip():
                raise requests.HTTPError('Windows agent error: ' + detail.strip(), response=response) from None
        raise
    return _response_data(response, structured_xml=structured_xml)


def collect_windows_http(server, timeout=12, selected_items=None):
    timer = Timer()
    try:
        with timer:
            url = server.api_url or f'http://{server.ip}:9180/inspection'
            payload = _request(url, token=server.api_token or '', verify_ssl=server.verify_ssl, timeout=timeout, selected_items=selected_items, error_body=True)
        return windows_collection_result(
            payload, selected_items, secrets=(server.api_token or '',),
            duration_ms=timer.duration_ms,
        )
    except (requests.RequestException, ValueError, ElementTree.ParseError) as exc:
        return CollectionResult(False, 'failed', 'Windows HTTP 采集失败：' + sanitize(str(exc), secrets=(server.api_token or '',)), duration_ms=getattr(timer, 'duration_ms', 0))


def collect_security_api(device, timeout=12, selected_items=None):
    if selected_items is not None and 'config_info' in selected_items:
        # Independent item results: failure of a status read must not discard a
        # successful native configuration section (or vice versa).
        others = [item for item in selected_items if item != 'config_info']
        deadline = monotonic() + max(0, float(timeout))
        result = collect_security_api(device, timeout / 2, others) if others else CollectionResult(True, 'success')
        remaining = deadline - monotonic()
        config = (collect_native_configuration(device, remaining) if remaining > 0 else
                  {'status': 'failed', 'message': 'API 采集时限已到，未读取原生配置。'})
        # 未注册原生配置接口的厂商返回 unsupported，那是「本就不适用」而不是
        # 「采失败了」——算成失败会让这类设备每轮都 partial 并触发采集告警。
        config_settled = config['status'] in {'success', 'unsupported'}
        result.reachable = result.reachable or config['status'] == 'success'
        result.data['config_info'] = config
        result.raw['config_info'] = config
        successes = (1 if config_settled else 0) + len([key for key in result.data if key != 'config_info'])
        result.status = 'success' if config_settled and result.status == 'success' else ('partial' if successes else 'failed')
        # 保留底层已经写好的具体原因（HTTP 401、超时、未配置 api_url 之类）。
        # 原来无条件覆盖成固定串，用户只能看到「请查看各项证据」，
        # 认证失败和网络失败再也分不出来。
        if result.status == 'success':
            result.message = ''
        elif not result.message:
            result.message = '部分巡检项未成功；请查看各项证据。'
        return result
    vendor = (device.vendor or '').lower()
    timer = Timer()
    try:
        with timer:
            payload = _request(
                device.api_url,
                token=device.api_token or '',
                username=device.api_username or '',
                password=device.api_password or '',
                verify_ssl=device.verify_ssl,
                timeout=timeout,
                digest=any(name in vendor for name in ('hikvision', '海康', 'dahua', '大华')),
                selected_items=selected_items,
                structured_xml=True,
            )
            data, raw = normalize_security_payload(payload)
            data = selected_fields(data, selected_items)
            raw = selected_fields(raw, selected_items, SECURITY_FIELDS)
        missing = [item for item in (selected_items or []) if item not in data]
        status, message = 'success', ''
        if selected_items is not None and not selected_items:
            # 显式传入空列表：没请求项就没证据，不能记成功。之前这条从 missing
            # （空列表 → 空集）和 (is None and not data) 两个条件里同时漏过，
            # 会真的发一次 '?fields=' 然后记一次成功。
            status = 'failed'
            message = '未选择任何巡检项。'
        elif missing or (selected_items is None and not data):
            status = 'partial' if data else 'failed'
            message = '弱电设备 API 无法映射请求的巡检项：' + ', '.join(missing or ['status_data'])
        return CollectionResult(True, status, message, data=data, raw=raw, duration_ms=timer.duration_ms)
    except (requests.RequestException, ValueError, ElementTree.ParseError) as exc:
        return CollectionResult(False, 'failed', f'弱电设备 API 采集失败：{exc}', duration_ms=getattr(timer, 'duration_ms', 0))
