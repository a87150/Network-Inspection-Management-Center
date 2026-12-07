"""Locate an IP or MAC using ARP/MAC evidence inspections already collect.

Read-only projection over saved results: no extra device access, no new
scanner. ARP and MAC entries are passive observations with a timestamp - they
never prove a host is currently online, and every row carries its source time.
"""
from __future__ import annotations

from datetime import timedelta
from ipaddress import ip_network

from django.db.models import Exists, OuterRef
from django.utils import timezone

from net.models import Network_Device_Inspection

LOOKBACK_DAYS = 7
MAX_MATCHES = 50

_IP_KEYS = ("ip_address", "ip", "address", "ipv4_address")
# destination_address / destination_port 是四厂商解析器早先落库的键名（华为/
# 思科/锐捷），新记录已由 ssh_collectors 收口成 mac_address / interface；
# 库里旧记录还要能读，否则升级一次历史证据就静默消失。
_MAC_KEYS = ("mac_address", "mac", "mac_addr", "destination_address")
_INTERFACE_KEYS = ("interface", "port", "iface", "physical_interface", "destination_port")
_VLAN_KEYS = ("vlan", "vlan_id", "vlanid")
# 直连路由的四厂商写法：华为/华三输出 Direct，思科/锐捷的 textfsm 只留协议首字母
# C，部分设备写 Connected。比较前统一 casefold。
_DIRECT_PROTOCOLS = frozenset({"direct", "c", "connected"})
_PROTOCOL_KEYS = ("protocol",)
# 华为/华三解析器的 destination 自带掩码；思科/锐捷的 textfsm 拆成 network +
# prefix_length 两个字段。两种形状都要能读。
_ROUTE_DESTINATION_KEYS = ("destination", "network")
_ROUTE_PREFIX_KEYS = ("prefix_length", "prefixlen")


def _first(record, keys):
    if not isinstance(record, dict):
        return ""
    for key in keys:
        value = record.get(key)
        if isinstance(value, (list, tuple)):
            # 旧记录里 destination_port 是 list（一个 MAC 学到多个口）。
            value = value[0] if value else None
        if value is None:
            continue
        text = str(value).strip()
        if text and text != "-":
            return text
    return ""


def normalize_mac(value):
    """Compare MACs regardless of separators: aa:bb:cc equals aabbcc."""
    return "".join(char for char in str(value).lower() if char.isalnum())


def _records(details, item):
    payload = details.get(item) if isinstance(details, dict) else None
    if not isinstance(payload, dict):
        return []
    rows = payload.get("records")
    return rows if isinstance(rows, list) else []


def latest_inspections(*, lookback_days=LOOKBACK_DAYS):
    """One successful result per device: the newest inside the lookback window.

    在查询里直接排掉"同一设备还有更晚成功记录"的行，每设备只留最新一条。
    原来是先按 created_at 全局取 [:MAX_RECORDS] 再按设备 setdefault：设备数乘
    采集轮数一过上限，排在后面的设备一条都不剩，它们的 MAC 证据静默消失。
    设备表是人工维护的物理清单，每设备恰好一行，行数天然有界，不需要全局预算。
    """
    since = timezone.now() - timedelta(days=lookback_days)
    superseded = Network_Device_Inspection.objects.filter(
        status="success", created_at__gte=since,
        device_id=OuterRef("device_id"), created_at__gt=OuterRef("created_at"))
    rows = (Network_Device_Inspection.objects
            .select_related("device", "task_target")
            .filter(status="success", created_at__gte=since)
            .filter(~Exists(superseded))
            .order_by("device_id", "-created_at"))
    latest = {}
    for row in rows:
        latest.setdefault(row.device_id, row)
    return latest


def observed_addresses(*, lookback_days=LOOKBACK_DAYS):
    """Every IP in ARP evidence, with the normalized MACs and device that saw it."""
    latest = latest_inspections(lookback_days=lookback_days)
    seen = {}
    for inspection in latest.values():
        for record in _records(inspection.details or {}, "arp_table"):
            ip = _first(record, _IP_KEYS)
            if not ip:
                continue
            entry = seen.setdefault(ip, {"macs": set(), "devices": []})
            mac = _first(record, _MAC_KEYS)
            if mac:
                entry["macs"].add(normalize_mac(mac))
            entry["devices"].append(inspection.device.device_name)
    return {"addresses": seen, "devices": len(latest)}


def mac_locations(*, lookback_days=LOOKBACK_DAYS):
    """每个 MAC 出现在哪些设备的哪个口上，每台设备各自一条证据。

    交换机的 MAC 地址表是终端位置的真凭据：PC 和服务器不发 LLDP，拓扑里看不到
    它们，但它们的 MAC 一定会在某一台接入交换机的某个口上被学到。

    同一个 MAC 通常会被级联的多台设备一起学到（上游设备从下联口学，上联口方向
    也会出现）。跨设备只留「巡检时间最新」的那台等于在比「谁最后被巡检」，
    下游接入交换机反而会被上游核心顶掉；保留下来的时间只能当同层弱参考。
    所以这里保留全部证据，由调用方按物理链路判断谁是上游、只取最靠近终端的那台。

    返回 {归一化 MAC: [(设备 pk, 接口名, 巡检创建时间), ...]}。
    """
    latest = latest_inspections(lookback_days=lookback_days)
    found = {}
    for inspection in latest.values():
        for record in _records(inspection.details or {}, "mac_table"):
            mac = normalize_mac(_first(record, _MAC_KEYS))
            interface = _first(record, _INTERFACE_KEYS)
            if not mac or not interface:
                continue
            found.setdefault(mac, []).append(
                (inspection.device_id, interface, inspection.created_at))
    for locations in found.values():
        # 同一 MAC 在单台设备上可能占多个口（环路、堆叠）；排序保证输出稳定。
        locations.sort(key=lambda item: (str(item[0]), item[1]))
    return dict(found)


def _served_network(record):
    """一条路由记录 -> 这条直连路由服务的网段；不是直连或解析不出返回 None。

    直连路由的目的地就是接口所在网段，next_hop 是设备自己的 SVI 地址。主机
    路由（/32、/128）是设备自己的接口地址，不是它对外服务的网段，要排掉。
    """
    if not isinstance(record, dict):
        return None
    if _first(record, _PROTOCOL_KEYS).casefold() not in _DIRECT_PROTOCOLS:
        return None
    destination = _first(record, _ROUTE_DESTINATION_KEYS)
    if not destination:
        return None
    if "/" not in destination:
        length = _first(record, _ROUTE_PREFIX_KEYS)
        if not length.isdigit():
            return None
        destination = f"{destination}/{length}"
    try:
        network = ip_network(destination, strict=False)
    except ValueError:
        return None
    return None if network.prefixlen >= network.max_prefixlen else network


def served_networks(*, lookback_days=LOOKBACK_DAYS):
    """每台设备有接口所在的网段：路由表里直连路由的目的地。

    设备的管理地址只说明它自己在哪个网段，说明不了它服务哪些业务 VLAN；
    真实企业网里管理 VLAN 与业务 VLAN 通常不重合。路由表的直连路由是「这台
    设备有接口在这个网段」的直接证据，终端归属应该拿它来判断。

    返回 {设备 pk: {网段, ...}}。解析不出直连网段的设备不出现，也不返回空
    集合；单条记录格式不对只跳过那一条，同一台设备其余记录照常生效。
    """
    latest = latest_inspections(lookback_days=lookback_days)
    found = {}
    for inspection in latest.values():
        for record in _records(inspection.details or {}, "routing_table"):
            network = _served_network(record)
            # 只有解析成功才建条目：一条都解析不出的设备不会出现在结果里。
            if network is not None:
                found.setdefault(inspection.device_id, set()).add(network)
    return found


def search(query, *, lookback_days=LOOKBACK_DAYS):
    """Match one IP or MAC against each device's latest successful result."""
    needle = (query or "").strip()
    if not needle:
        return {"query": "", "matches": [], "devices": 0, "window_days": lookback_days}
    needle_mac = normalize_mac(needle)
    needle_ip = needle.lower()

    latest = latest_inspections(lookback_days=lookback_days)

    matches = []
    truncated = False
    for inspection in latest.values():
        details = inspection.details or {}
        device = inspection.device
        for source, item in (("arp", "arp_table"), ("mac", "mac_table")):
            for record in _records(details, item):
                ip = _first(record, _IP_KEYS)
                mac = _first(record, _MAC_KEYS)
                hit_ip = bool(ip) and ip.lower() == needle_ip
                hit_mac = bool(mac) and bool(needle_mac) and normalize_mac(mac) == needle_mac
                if not (hit_ip or hit_mac):
                    continue
                if len(matches) >= MAX_MATCHES:
                    truncated = True
                    break
                matches.append({
                    "device_id": str(device.pk),
                    "device_name": device.device_name,
                    "device_ip": device.ip,
                    "ip": ip,
                    "mac": mac,
                    "interface": _first(record, _INTERFACE_KEYS),
                    "vlan": _first(record, _VLAN_KEYS),
                    "source": source,
                    "observed_at": inspection.created_at,
                    "task_id": inspection.task_target.task_id if inspection.task_target_id else None,
                })
            if truncated:
                break
        if truncated:
            break

    return {
        "query": needle,
        "matches": matches,
        "devices": len(latest),
        "window_days": lookback_days,
        "truncated": truncated,
    }
