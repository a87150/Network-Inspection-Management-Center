"""Build a presentation-safe enterprise network topology payload."""

import re
from collections import Counter, deque
from datetime import UTC, datetime
from functools import lru_cache
from ipaddress import ip_interface

from django.urls import reverse

from net.devices.network.observations import normalize_mac
from common.table_payload import detail_field_payloads
from common.table_registry import get_table_definition


EPOCH = datetime.min.replace(tzinfo=UTC)

ROLE_TIERS = {
    'firewall': 0,
    'router': 0,
    'core_switch': 1,
    'distribution_switch': 2,
    'access_switch': 3,
    'wireless_controller': 3,
    'network_other': 3,
}
DEFAULT_PREFIX_LENGTH = {4: 24, 6: 64}


def _device_text(device):
    return ' '.join(
        str(value or '').strip() for value in (
            device.device_type, device.device_name, device.model,
        ) if str(value or '').strip()
    ).casefold()


def _has_code(value, code):
    return bool(re.search(rf'(?<![a-z0-9]){re.escape(code)}(?![a-z0-9])', value))


def network_role(device):
    """设备的拓扑角色。

    台账里显式标注的 network_role 优先——那一栏是用户按现场实际填的，
    比从名字里猜可靠。没标注（空值）才回退到按设备类型、名称、型号识别，
    这样旧数据和自动导入的设备不会因为没填这一栏就被画到错误的层。
    """
    explicit = (getattr(device, 'network_role', '') or '').strip()
    if explicit:
        return explicit
    value = _device_text(device)
    if any(token in value for token in ('access point', '无线接入点')) or _has_code(value, 'ap'):
        return 'access_point'
    if any(token in value for token in ('firewall', '防火墙', '安全网关', '出口网关')):
        return 'firewall'
    if any(token in value for token in ('core switch', '核心交换机', '核心')):
        return 'core_switch'
    if any(token in value for token in ('distribution switch', 'aggregation', '汇聚交换机', '汇聚')):
        return 'distribution_switch'
    if any(token in value for token in ('wireless controller', '无线控制器')) or _has_code(value, 'wlc') or _has_code(value, 'ac'):
        return 'wireless_controller'
    # 现场台账里大量设备只写了「接入」「汇聚」「POE」，没有英文型号，
    # 只认 switch/交换机 会把它们全部压成「其他」，层级就散了。
    if any(token in value for token in ('access switch', '接入交换机', '交换机', 'switch', 'poe')):
        return 'access_switch'
    if '接入' in value:
        return 'access_switch'
    if any(token in value for token in ('router', '路由器')):
        return 'router'
    if any(token in value for token in ('gateway', '网关')):
        return 'firewall'
    return 'network_other'


def network_tier(role):
    return ROLE_TIERS.get(role, 3)


UNLABELLED_SITE = '(未标注)'


def _device_addresses(device):
    """设备的管理地址原文：网络设备/服务器/弱电是 ip，Computer 是 ip_addresses。"""
    for field in ('ip', 'ip_addresses'):
        value = str(getattr(device, field, '') or '').strip()
        if value:
            return value
    return ''


def _subnet_hint(device):
    for candidate in re.split(r'[,;|\s]+', _device_addresses(device)):
        parts = candidate.split('.')
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return '%s.%s' % (parts[0], parts[1])
    return ''


def _site_hint(device):
    """给场地起名用的提示，不参与分组。

    场地本身按拓扑结构算（见 site_components）；这里只是让标签像人话：
    台账写「场地-设备名」时用前缀，否则用 IP 前两段。

    字段按模型取：Computer 叫 computer_name / ip_addresses，网络设备、服务器、
    弱电叫 device_name / ip。以前只读后两个，PC 的场地恒为空，场地过滤对 PC
    是死代码。
    """
    name = str(
        getattr(device, 'device_name', '') or getattr(device, 'computer_name', '') or ''
    ).strip()
    if '-' in name:
        head = name.split('-', 1)[0].strip()
        if head and head != UNLABELLED_SITE:
            return head
    return _subnet_hint(device)


def _network_order(network):
    """网段排序键：IPv4 在前、前缀长的在前、其余按字面。

    直接 sorted(网段集合) 在 IPv4 与 IPv6 混排时会抛 TypeError，而设备服务的
    网段可能同时有两种版本。
    """
    return (network.version, -network.prefixlen, str(network))


def address_networks(value):
    networks = set()
    for candidate in re.split(r'[,;|\s]+', str(value or '').strip()):
        if not candidate:
            continue
        try:
            interface = ip_interface(candidate)
            if '/' not in candidate:
                interface = ip_interface(
                    f'{candidate}/{DEFAULT_PREFIX_LENGTH[interface.version]}'
                )
        except ValueError:
            continue
        networks.add(interface.network)
    return tuple(sorted(networks, key=_network_order))


def address_hosts(value):
    """把自由文本的地址列表拆成主机地址，给「地址在不在网段里」用。

    和 address_networks 分开：网段判断的是「这台设备管的是哪一段」，主机地址
    判断的是「终端自己落在哪一段里」。主机地址先转网段会丢主机位——
    10.200.1.5/8 会变成 10.0.0.0/8，之后不管怎么比都不是终端自己的地址了。

    解析不出的条目直接跳过：台账里混着空值、中文说明、'not-an-ip'，
    它们不该让整台终端从图上消失。
    """
    hosts = []
    for candidate in re.split(r'[,;|\s]+', str(value or '').strip()):
        if not candidate:
            continue
        try:
            hosts.append(ip_interface(candidate))
        except ValueError:
            continue
    return tuple(hosts)


def _subnet_candidates(host, pool, ancestors=None):
    """一个主机地址落在 pool 里哪些主干节点的网段内：返回 (候选, 是否并列)。

    判据是「终端主机地址 in 主干网段」，不是两个网段 overlaps：10.200.1.5/8
    的网络地址是 10.0.0.0/8，它和 10.8.0.0/16 重叠，但这台终端的地址根本不在
    那台交换机的 /16 里。

    同一个地址可能同时落在核心的 /16 和接入的 /24 里（网段有包含关系）：
    - 有物理链路时，链路树里位于其他候选上游的那台只是「看到了同一个地址」，
      先按祖先关系排除，取离终端最近的那台——层级不固定，核心/汇聚/接入都可能是
      终端真正的上级，不能假设层数；
    - 没有链路数据时，按主干网段前缀长度降序（/24 比 /16 具体）；
    - 仍然并列 → 不明确，不按 UUID 字典序瞎挑。

    候选是 (节点, 前缀长度, 证据)。出口设备（router/firewall）永远不作为终端的
    父：那是明确的语义错误，不是「没有证据就挂上去」能解释的。
    """
    ancestors = ancestors or {}
    scored = []
    for node in pool:
        if node.get('role') in EXIT_ROLES:
            continue
        best = None
        for network in node.get('_networks') or ():
            if host.ip not in network:
                continue
            if best is None or network.prefixlen > best.prefixlen:
                best = network
        if best is not None:
            scored.append((best, node))
    if not scored:
        return [], False
    candidate_ids = {node['id'] for _network, node in scored}
    upstream = {
        node['id'] for _network, node in scored
        if any(
            node['id'] in ancestors.get(other_id, ())
            for other_id in candidate_ids if other_id != node['id']
        )
    }
    if upstream:
        # 有链路就按链路树取叶子：上游候选只是在别的设备下面看到了这个地址。
        scored = [item for item in scored if item[1]['id'] not in upstream]
    top = max(network.prefixlen for network, _node in scored)
    leaders = [
        (node, network.prefixlen, {
            'kind': 'subnet', 'ip': str(host.ip), 'network': str(network),
        })
        for network, node in scored if network.prefixlen == top
    ]
    return leaders, len(leaders) > 1


def _subnet_parents(endpoint, backbone_nodes, ancestors=None):
    """按网段给终端找上级：返回 ([(父节点, 证据), ...], 是否不明确)。

    每个主机地址单独判断——多网卡/多网段的地址可能分别落在不同交换机服务的
    网段里，那对应不同的线，都要画；同一台交换机命中两次只留一条边（按父去重）。

    分支 VPN 两端常复用同一个 192.168.x.0/24。原来在全体主干里挑最近的，
    本场地的终端会挂到外地那台交换机上，图上看就是总部 PC 连到了分部。
    所以每个地址只在同场地里挑；同场地没命中时才看外地，且只有唯一候选才认；
    最高分并列报不明确，不猜。
    """
    site = endpoint.get('site') or ''
    found = {}
    ambiguous = False
    for host in endpoint.get('_addresses') or ():
        if site:
            matches, tied = _subnet_candidates(
                host,
                [node for node in backbone_nodes if node.get('site') == site],
                ancestors,
            )
        else:
            matches, tied = ([], False)
        if not matches and not tied:
            matches, tied = _subnet_candidates(
                host,
                [node for node in backbone_nodes if not site or node.get('site') != site],
                ancestors,
            )
        if tied:
            ambiguous = True
            continue
        for node, prefixlen, evidence in matches:
            previous = found.get(node['id'])
            # 同一台交换机服务两个网段都命中：留前缀更长的证据，仍然一条边。
            if previous is None or prefixlen > previous[0]:
                found[node['id']] = (prefixlen, node, evidence)
    attachments = [
        (node, evidence) for _prefixlen, node, evidence in sorted(
            found.values(), key=lambda item: (-item[0], item[1]['id']))
    ]
    return attachments, ambiguous


@lru_cache(maxsize=None)
def _definition(table_key):
    return get_table_definition(table_key)


def _details(asset, table_key):
    """基础资料 pairs, identical to the asset detail page card."""
    return detail_field_payloads(asset, _definition(table_key))


def _node(*, node_id, kind, role, label, subtitle, ip, vendor='', model='',
          status='unknown', url='', tier=None, parent_id=None, parent_ids=(),
          attachment_source='', attachment_evidence=(), child_count=0, details=(),
          site=''):
    node = {
        # 详情按需取：抽屉打开时前端打这个地址，首屏不再背每个节点的明细。
        'detailsUrl': reverse('operations_overview_node', args=[node_id]),
        'id': node_id,
        'kind': kind,
        'role': role,
        'site': site,
        'tier': tier,
        'label': label,
        'subtitle': subtitle,
        'ip': ip,
        'vendor': vendor or '',
        'model': model or '',
        'status': status,
        'url': url,
        # parent_id 保留为布局用的主父；parent_ids 是全部父（MAC 证据可能来自多台
        # 设备）。未定位时两者分别为 None / []，老前端看 parent_id、新前端看列表。
        'parent_id': parent_id,
        'parent_ids': list(parent_ids),
        'attachment_source': attachment_source,
        'attachment_evidence': list(attachment_evidence),
        'child_count': child_count,
    }
    # 恒为列表：首屏不算详情时给空数组，不是省掉这个键。接口形状不随请求方式变。
    node['details'] = list(details)
    return node


def _node_status(enabled, reachable):
    """节点状态：停用优先，其次看最近一次巡检连不连得上。

    四种状态各自有明确含义，图上要能分开：
    停用 = 人为下架；异常 = 连着但连不上；正常 = 最近一次巡检成功；未知 = 还没查过。
    reachable 为 None 表示这台设备从来没有巡检记录。
    """
    if not enabled:
        return 'disabled'
    if reachable is None:
        return 'unknown'
    return 'normal' if reachable else 'abnormal'


def _device_networks(device, served_networks):
    """设备服务的网段：路由表直连路由优先，没有路由表证据才退回管理地址。

    管理地址只说明设备自己在哪个网段，说明不了它服务哪些业务 VLAN；而路由表
    里的直连路由（Direct/C/connected）就是「这台设备有接口在这个网段」。没有
    路由表数据的设备保持旧行为，不能因为没采到就被全判成未定位。
    """
    networks = (served_networks or {}).get(device.pk)
    if networks:
        return tuple(sorted(networks, key=_network_order))
    return address_networks(device.ip)


def _network_node(device, reachable=None, with_details=True, served_networks=None):
    """单个网络设备的节点。with_details=False 时不算详情——首屏用不上。"""
    role = network_role(device)
    kind = 'endpoint' if role == 'access_point' else 'backbone'
    node = _node(
        node_id=f'networks:{device.pk}',
        kind=kind,
        role=role,
        tier=None if kind == 'endpoint' else network_tier(role),
        label=device.device_name or device.ip,
        subtitle=device.device_type or '其他网络设备',
        ip=device.ip,
        vendor=device.vendor,
        model=device.model,
        # 停用画灰不可点、异常标红，两者必须能分开：前者是人为下架，后者是连不上。
        status=_node_status(device.is_enabled, reachable),
        url=reverse('asset_detail', args=['networks', device.pk]),
        details=_details(device, 'networks') if with_details else (),
        site=_site_hint(device),
    )
    # 场地提示（_subnet / site）继续只看管理地址：业务网段换一个 VLAN 就换一个
    # 前两段，拿它当场地标签会让同一场地的设备被拆开。网段归属才用服务网段。
    node['_subnet'] = _subnet_hint(device)
    node['_networks'] = _device_networks(device, served_networks)
    return node


def _mac_set(value):
    """把「AA-BB, 11:22:33」这种多 MAC 字段拆成可比较的集合。

    终端在台账里的 MAC 是自由文本：分隔符有横杠、冒号、空格、逗号，大小写不定。
    归一化之后才能拿去和交换机 MAC 表里的写法对上。归一化必须和
    observations.normalize_mac 同一套，否则两边算出不同的串，永远匹配不上。
    """
    # 分隔符要含空白：原来写成 r'[,s;]+'，s 是普通字符不是 \s，
    # 空格分隔的多个 MAC 会整串粘成一个，该终端永远命中不了 MAC 表。
    parts = re.split(r'[,;\s]+', str(value or ''))
    return {mac for mac in (normalize_mac(part) for part in parts) if mac}


def _endpoint_nodes(computers, servers, weak_current, with_details=True, reachability=None):
    nodes = []
    for computer in computers:
        node = _node(
            node_id=f'computers:{computer.pk}', kind='endpoint', role='computer',
            label=computer.computer_name, subtitle='PC', ip=computer.ip_addresses or '',
            vendor=computer.manufacturer, model=computer.model,
            # Computer 不在巡检 RECORD_PAGES 里（只有网络设备/服务器/弱电），
            # reachability 里没有 computers:* 的键，查出来恒为 None——用它判定
            # 会让每台 PC 永远显示「状态未知」。PC 在线的唯一凭据是自己的
            # is_active（客户端上报过即为 True），停用和失联在这里是同一件事。
            status='normal' if computer.is_active else 'disabled',
            url=reverse('asset_detail', args=['computers', computer.pk]),
            details=_details(computer, 'computers') if with_details else (),
            site=_site_hint(computer),
        )
        node['_addresses'] = address_hosts(computer.ip_addresses)
        # 终端的 MAC 是把它挂到接入交换机下面的唯一真凭据：PC 不发 LLDP，
        # 只能靠交换机 MAC 表里「谁在哪个口学到」来定位。
        node['_macs'] = _mac_set(computer.mac_addresses)
        nodes.append(node)
    for server in servers:
        node = _node(
            node_id=f'servers:{server.pk}', kind='endpoint', role='server',
            label=server.name or server.ip, subtitle=server.get_server_type_display(),
            ip=server.ip, vendor=server.manufacturer, model=server.model,
            status=_node_status(
                server.is_enabled, (reachability or {}).get('servers:%s' % server.pk)),
            url=reverse('asset_detail', args=['servers', server.pk]),
            details=_details(server, 'servers') if with_details else (),
            site=_site_hint(server),
        )
        node['_addresses'] = address_hosts(server.ip)
        node['_macs'] = _mac_set(server.mac_addresses)
        nodes.append(node)
    for monitor in weak_current:
        node = _node(
            node_id=f'weakcurrent:{monitor.pk}', kind='endpoint', role='weak_current_device',
            label=monitor.device_name or monitor.ip,
            subtitle=monitor.device_type or '弱电设备', ip=monitor.ip,
            vendor=monitor.vendor, model=monitor.model,
            status=_node_status(
                monitor.is_enabled, (reachability or {}).get('weakcurrent:%s' % monitor.pk)),
            url=reverse('asset_detail', args=['weakcurrent', monitor.pk]),
            details=_details(monitor, 'weakcurrent') if with_details else (),
            site=_site_hint(monitor),
        )
        node['_addresses'] = address_hosts(monitor.ip)
        nodes.append(node)
    return nodes


EXIT_ROLES = {'firewall', 'router'}


def _physical_parent(endpoint, backbone_by_id, physical_edges):
    """AP 的物理发现父节点：返回 (父节点, 证据)。

    LLDP/CDP 只能发现设备间链路，PC/服务器走不到这一级。出口设备也不能作为
    终端的父节点；AP 直连出口设备时继续找下一条已解析物理链路。
    """
    if endpoint['role'] != 'access_point':
        return None, None
    endpoint_pk = endpoint['id'].split(':', 1)[1]
    for edge in sorted(physical_edges, key=lambda row: str(row.get('id', ''))):
        if edge.get('resolution_status') != 'resolved':
            continue
        local_id = str(edge.get('local_device_id') or '')
        remote_id = str(edge.get('remote_device_id') or '')
        if local_id == endpoint_pk:
            parent = backbone_by_id.get(f'networks:{remote_id}')
            interface = edge.get('local_interface_name')
        elif remote_id == endpoint_pk:
            parent = backbone_by_id.get(f'networks:{local_id}')
            interface = edge.get('remote_interface_name')
        else:
            parent = None
            interface = None
        if parent is None or parent.get('role') in EXIT_ROLES:
            continue
        evidence = {'kind': 'physical'}
        if interface:
            evidence['interface'] = interface
        if edge.get('last_seen_at'):
            evidence['observed_at'] = edge['last_seen_at']
        return parent, evidence
    return None, None


def _merge_orphans(components, backbone_nodes):
    """没有同场地链路、自己成一块的设备和主体合并。

    纯结构分组会把「没采到邻居的孤立设备」判成独立场地，页面上就是一排
    只有一台机器的列。这里只在分量大小为 1 时，用它的名称前缀或 IP 网段
    去找主体分量——是兜底归并，不是分组依据。
    """
    by_id = {node['id']: node for node in backbone_nodes}
    groups = [list(members) for members in components]
    for index, members in enumerate(groups):
        if len(members) != 1:
            continue
        orphan = by_id.get(members[0])
        if orphan is None:
            continue
        hints = {value for value in (orphan.get('site'), orphan.get('_subnet')) if value}
        if not hints:
            continue
        for other, peers in enumerate(groups):
            if other == index or len(peers) <= 1:
                continue
            if any(
                by_id.get(peer, {}).get('site') in hints
                or by_id.get(peer, {}).get('_subnet') in hints
                for peer in peers
            ):
                groups[other].extend(members)
                groups[index] = []
                break
    return [members for members in groups if members]


def is_exit_node(node):
    return node.get('role') in EXIT_ROLES


def site_components(backbone_nodes, physical_edges, hints):
    """把主干设备分成若干场地，只看链路结构。

    出口设备之间的直连就是场地之间的隧道，先把它们摘掉；剩下的链路做连通
    分量，每个分量就是一块场地。同一场地的主备防火墙各自接核心，摘掉它们
    之间的心跳线仍然连通，不会被拆成两块。

    单场地时全部节点落进同一个分量，布局自然退化成「一棵树」。
    """
    by_pk = {node['id'].split(':', 1)[1]: node for node in backbone_nodes}
    adjacency = {node['id']: set() for node in backbone_nodes}
    for edge in physical_edges:
        if edge.get('resolution_status') != 'resolved':
            continue
        left = by_pk.get(str(edge.get('local_device_id') or ''))
        right = by_pk.get(str(edge.get('remote_device_id') or ''))
        if left is None or right is None or left is right:
            continue
        if is_exit_node(left) and is_exit_node(right):
            continue
        adjacency[left['id']].add(right['id'])
        adjacency[right['id']].add(left['id'])

    component_of = {}
    components = []
    for node in sorted(backbone_nodes, key=lambda item: (
            item['tier'] if item['tier'] is not None else 99, item['label'], item['id'])):
        if node['id'] in component_of:
            continue
        members = [node['id']]
        component_of[node['id']] = len(components)
        queue = deque([node['id']])
        while queue:
            current = queue.popleft()
            for neighbour in sorted(adjacency[current]):
                if neighbour in component_of:
                    continue
                component_of[neighbour] = len(components)
                members.append(neighbour)
                queue.append(neighbour)
        components.append(members)

    components = _merge_orphans(components, backbone_nodes)
    # 合并会改变分量数量，索引必须按最终结果重建。
    component_of = {
        member: index
        for index, members in enumerate(components)
        for member in members
    }

    labels = {}
    for index, members in enumerate(components):
        names = [hints.get(member, '') for member in members if hints.get(member)]
        labels[index] = Counter(names).most_common(1)[0][0] if names else ''
    for index in range(len(components)):
        if not labels[index]:
            # 没有可信名称就用位置编号，同一场地内共享同一个标签。
            labels[index] = '场地 %d' % (index + 1)
    for node in backbone_nodes:
        index = component_of[node['id']]
        node['site_id'] = index
        node['site'] = labels[index]
    return components, component_of


def _tier_of(node):
    return node['tier'] if node['tier'] is not None else 99


def backbone_parents(backbone_nodes, physical_edges):
    """把已解析链路收成树：从最靠近出口的设备出发做 BFS。

    链路本身是网状的，树只是一种呈现。先访问的一定更靠近出口（tier 更小），
    所以父节点的层号永远不大于子节点，画出来就是从出口往下走。

    同层之间直连（堆叠、冗余备份、或两台接入交换机对连）不算上下级。BFS 只
    知道访问顺序，不知道谁在谁上面：不加层级约束的话，先访问到的那台会凭空
    变成另一台的父节点，图上多出一条竖线，看起来像两台设备串成了一条链路。
    """
    by_pk = {node['id'].split(':', 1)[1]: node for node in backbone_nodes}
    by_id = {node['id']: node for node in backbone_nodes}
    adjacency = {node['id']: set() for node in backbone_nodes}
    for edge in physical_edges:
        if edge.get('resolution_status') != 'resolved':
            continue
        left = by_pk.get(str(edge.get('local_device_id') or ''))
        right = by_pk.get(str(edge.get('remote_device_id') or ''))
        if left is None or right is None or left is right:
            continue
        # 跨场地的链路是 VPN，不是上下级；把它算进树里会让一个场地挂到另一个
        # 场地下面。这里按结构分量判断，不看名字。
        if left.get('site_id') != right.get('site_id'):
            continue
        adjacency[left['id']].add(right['id'])
        adjacency[right['id']].add(left['id'])

    parent = {}
    visited = set()
    for root in sorted(backbone_nodes, key=lambda node: (
            _tier_of(node), node['label'], node['id'])):
        if root['id'] in visited:
            continue
        visited.add(root['id'])
        queue = deque([root['id']])
        while queue:
            current = queue.popleft()
            for neighbour in sorted(adjacency[current]):
                if neighbour in visited:
                    continue
                visited.add(neighbour)
                if _tier_of(by_id[neighbour]) > _tier_of(by_id[current]):
                    parent[neighbour] = current
                queue.append(neighbour)
    return parent


def _format_mac(value):
    """归一化过的 MAC 还原成冒号写法，给人看用，不参与匹配。"""
    if len(value) != 12:
        return value
    return ':'.join(value[index:index + 2] for index in range(0, 12, 2))


def _iso(value):
    """证据时间统一成 UTC ISO 串：数据库里是 aware datetime，前端要能直接显示。"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace('+00:00', 'Z')


def _ancestor_map(backbone_nodes, physical_edges, endpoint_nodes=()):
    """已解析物理链路树里，每个节点的全部上游祖先 id。

    级联时上游设备也会从上联口学到下游终端的 MAC。谁在上游只由链路决定：
    树是任意深度的（核心→接入、核心→汇聚→接入、两种混在一起都行），不能拿
    role/tier 猜。上游设备看到的只是「下游口下有这么一台」，不代表终端直连在
    它下面。

    AP 也进树：无线客户端的 MAC 会同时出现在 AP 和它的上联交换机上，上联那台
    必须是 AP 的祖先，否则这段级联穿透排除不掉。AP 节点自身没有 site_id，
    从已解析链路对端的主干设备继承；继承不到就不进树（宁可不排除，也不错排除）。
    """
    by_pk = {node['id'].split(':', 1)[1]: node for node in backbone_nodes}
    tree = list(backbone_nodes)
    for node in endpoint_nodes:
        if node['role'] != 'access_point':
            continue
        ap_pk = node['id'].split(':', 1)[1]
        for edge in sorted(physical_edges, key=lambda row: str(row.get('id', ''))):
            if edge.get('resolution_status') != 'resolved':
                continue
            if str(edge.get('local_device_id') or '') == ap_pk:
                other = by_pk.get(str(edge.get('remote_device_id') or ''))
            elif str(edge.get('remote_device_id') or '') == ap_pk:
                other = by_pk.get(str(edge.get('local_device_id') or ''))
            else:
                continue
            if other is not None and other.get('site_id') is not None:
                tree.append({**node, 'site_id': other['site_id']})
                break
    parent_of = backbone_parents(tree, physical_edges)
    ancestors = {}
    for node in tree:
        chain = set()
        current = parent_of.get(node['id'])
        while current and current not in chain:
            chain.add(current)
            current = parent_of.get(current)
        ancestors[node['id']] = chain
    return ancestors


def _mac_hits(value):
    """mac_locations 的取值：一台设备一条的列表；兼容升级前的单条元组。"""
    if not value:
        return ()
    if isinstance(value[0], (list, tuple)):
        return value
    return (value,)


def _mac_parent(endpoint, network_by_id, mac_locations, ancestors=None):
    """一块网卡（一个 MAC）接在哪台设备上：每个 MAC 只取最靠近终端的一台。

    交换机的 MAC 表是终端位置的真凭据，但级联时上游每台设备都会学到同一个
    MAC。一个 MAC 对应一块网卡、一根线，所以同一个 MAC 只产生一条边。排序：
    1. 叶子优先——已解析物理链路里位于另一候选上游的那台是从上联口学到的。
       树是任意深度的（核心→接入 / 核心→汇聚→接入 / 两种混合），谁在上游只看
       链路，不按 role 猜；
    2. 链路数据算不出上下游（没有链路）时，退回按 tier 粗排：越靠叶子的 tier
       越大（AP 没有 tier，按最深算）。这是降级，不是判据；
    3. 同场地优先；
    4. 观测时间新的优先。
    前面全平才用节点 id 收尾，只为输出稳定。出口设备（router/firewall）永远不
    做终端的父，哪怕它的 MAC 表里确实有这条记录。

    局限：learned_at 是巡检记录的创建时间，不是交换机 MAC 表项的 aging 时间。
    两台设备的 MAC 表通常不在同一次巡检里采到，跨设备比较时间等于在比「谁最后
    被巡检」，只能当同层同时段的弱参考，不能当「终端刚接在哪台」的证据。
    """
    ancestors = ancestors or {}
    site = endpoint.get('site') or ''

    def rank(item):
        return (
            # 实际链路算出来的上下游关系优先：上游那台只是学到了同一个 MAC。
            1 if item['upstream'] else 0,
            # 降级项：链路数据算不出上下游（没有任何链路）时，越靠叶子 tier 越大；
            # AP 没有 tier，按最深算。它只在前一项平手时才起作用。
            -_tier_of(item['parent']),
            0 if site and item['parent'].get('site') == site else 1,
            EPOCH - (item['observed_at'] or EPOCH),
            item['parent']['id'],
        )

    chosen = {}
    for mac in sorted(endpoint.get('_macs') or ()):
        options = []
        for hit in _mac_hits(mac_locations.get(mac)):
            parent = network_by_id.get(f'networks:{hit[0]}')
            if parent is None or parent.get('role') in EXIT_ROLES:
                # 出口设备不做终端的父，哪怕它的 MAC 表里确实有这条记录。
                continue
            observed_at = hit[2] if len(hit) > 2 else None
            evidence = {'kind': 'mac', 'mac': _format_mac(mac)}
            if hit[1]:
                evidence['interface'] = hit[1]
            if observed_at:
                evidence['observed_at'] = _iso(observed_at)
            options.append({
                'parent': parent,
                'observed_at': observed_at,
                'evidence': evidence,
            })
        if not options:
            continue
        for option in options:
            option['upstream'] = any(
                option['parent']['id'] in ancestors.get(other['parent']['id'], ())
                for other in options if other is not option
            )
        options.sort(key=rank)
        # 一个 MAC = 一块网卡 = 一根线：上游设备的证据不画成边。
        best = options[0]
        chosen.setdefault(best['parent']['id'], best)
    candidates = list(chosen.values())
    candidates.sort(key=rank)
    return candidates


def attach_endpoints(backbone_nodes, endpoint_nodes, physical_edges, mac_locations=None):
    """给每个终端连边：MAC 定位优先，IP 段只补 MAC 没覆盖到的线。

    判定矩阵（一个 MAC = 一块网卡 = 一根线，一个 IP 只落在一台设备服务的网段
    里才算一条线）：

    | MAC 证据 | IP 证据 | 结果 |
    | --- | --- | --- |
    | 1 个 MAC，只有一台设备学到 | — | 1 条边，mac_learned |
    | 1 个 MAC，多台设备都学到 | — | 仍 1 条边，取最靠近终端的那台（叶子） |
    | 多个 MAC（双网卡） | — | 每条线一条边，按父去重 |
    | 无 | 1 个 IP 命中网段 | 1 条边，inferred_subnet |
    | 无 | 多个 IP 命中不同网段 | 多条边，按父去重 |
    | 1 个 MAC 已定位 | 另有 IP 落在别的设备的网段 | MAC 的边 + IP 补的边（去重） |
    | 无 | 无 | unplaced，parent_id=None |
    | MAC 在 AP 上学到 | — | 边指向 AP（无线接入） |

    parent_id 只留排序第一的主父（布局用），parent_ids 记全部父。没有证据的
    终端不猜父节点：按 tier 最小兜底挂到出口设备，正是「终端直连路由器」的由来。
    终端可能挂在核心、汇聚、接入或 AP 下，层级由实际证据决定，不假设层数；
    出口设备（router/firewall）永远不作为终端的父。
    """
    backbone_by_id = {node['id']: node for node in backbone_nodes}
    network_by_id = dict(backbone_by_id)
    # MAC 表里的设备不一定是主干：无线客户端的 MAC 是在 AP 上学到的，AP 也要能当父。
    network_by_id.update(
        (node['id'], node) for node in endpoint_nodes if node['role'] == 'access_point')
    mac_locations = mac_locations or {}
    ancestors = _ancestor_map(backbone_nodes, physical_edges, endpoint_nodes)
    edges = []
    for endpoint in endpoint_nodes:
        parent, evidence = _physical_parent(endpoint, backbone_by_id, physical_edges)
        if parent is not None:
            attachments = [(parent, evidence, 'physical_discovered')]
        else:
            attachments = [
                (item['parent'], item['evidence'], 'mac_learned')
                for item in _mac_parent(endpoint, network_by_id, mac_locations, ancestors)
            ]
            covered = {parent['id'] for parent, _evidence, _source in attachments}
            # MAC 定位那台设备的上游链路是同一根线的路径：无线客户端的地址落在
            # AP 上联交换机的管理段里，不是第二根线。IP 补边只补链路之外的设备。
            for parent in [item[0] for item in attachments]:
                covered |= ancestors.get(parent['id'], set())
            subnet_attachments, ambiguous = _subnet_parents(
                endpoint, backbone_nodes, ancestors)
            for parent, evidence in subnet_attachments:
                if parent['id'] in covered:
                    # MAC 已经指向这台设备：不要用网段再补一条重复的边。
                    continue
                attachments.append((parent, evidence, 'inferred_subnet'))
                covered.add(parent['id'])
            if not attachments:
                # 有网段证据但多个候选并列：不是「没证据」，如实标 ambiguous。
                source = 'ambiguous' if ambiguous else 'unplaced'
        if attachments:
            source = attachments[0][2]
        endpoint['attachment_source'] = source
        endpoint['parent_ids'] = [item[0]['id'] for item in attachments]
        endpoint['parent_id'] = endpoint['parent_ids'][0] if endpoint['parent_ids'] else None
        endpoint['attachment_evidence'] = [item[1] for item in attachments]
        for parent, evidence, edge_source in attachments:
            parent['child_count'] += 1
            edges.append({
                'id': f'attachment:{parent["id"]}:{endpoint["id"]}',
                'kind': 'endpoint_attachment',
                'source': parent['id'],
                'target': endpoint['id'],
                'attachment_source': edge_source,
                'evidence': evidence,
            })
    return sorted(edges, key=lambda edge: edge['id'])


def build_enterprise_topology(*, network_devices, computers, servers, weak_current,
                              physical, asset_truncation=None, with_details=True,
                              reachability=None, mac_locations=None, served_networks=None):
    reachability = reachability or {}
    physical_edges = list(physical.get('links', []))
    linked_ids = set()
    for edge in physical_edges:
        for side in ('local_device_id', 'remote_device_id'):
            value = edge.get(side)
            if value:
                linked_ids.add('networks:%s' % value)
    # 停用且一条链路都不沾的设备不画：既不在用，也不在任何链路端点，画出来只剩
    # 噪音。停用但还有链路的仍要画（见下面的 disabled 状态）——那是「机器下架了、
    # 线还插着」，摘掉就跟断线看不出区别了。
    network_nodes = [
        node for node in (
            _network_node(device, reachability.get('networks:%s' % device.pk),
                          with_details=with_details, served_networks=served_networks)
            for device in network_devices)
        if node['status'] != 'disabled' or node['id'] in linked_ids
    ]
    backbone_nodes = [node for node in network_nodes if node['kind'] == 'backbone']
    endpoint_nodes = [
        *[node for node in network_nodes if node['kind'] == 'endpoint'],
        *_endpoint_nodes(computers, servers, weak_current, with_details=with_details,
                         reachability=reachability),
    ]
    hints = {node['id']: node.get('site', '') for node in backbone_nodes}
    components, component_of = site_components(backbone_nodes, physical_edges, hints)
    site_id_of = {node['id'].split(':', 1)[1]: node.get('site_id') for node in backbone_nodes}
    for edge in physical_edges:
        left = site_id_of.get(str(edge.get('local_device_id') or ''))
        right = site_id_of.get(str(edge.get('remote_device_id') or ''))
        # 两端场地不同的已解析链路就是场地之间的 VPN 隧道。
        edge['vpn'] = bool(
            left is not None and right is not None and left != right
            and edge.get('resolution_status') == 'resolved'
        )
    hierarchy = backbone_parents(backbone_nodes, physical_edges)
    hierarchy_edges = []
    for node in backbone_nodes:
        parent_id = hierarchy.get(node['id'])
        if not parent_id:
            continue
        node['parent_id'] = parent_id
        hierarchy_edges.append({
            'id': f'hierarchy:{parent_id}:{node["id"]}',
            'kind': 'backbone_hierarchy',
            'source': parent_id,
            'target': node['id'],
        })
    attachment_edges = attach_endpoints(
        backbone_nodes, endpoint_nodes, physical_edges, mac_locations,
    )
    nodes = backbone_nodes + endpoint_nodes
    # 没有证据的终端进单独的「未定位」分组：既不伪造一条到出口设备的连线，也不让
    # 它们在图上散着画。前端按 kind='group' 找这个节点，再把 parent_id 为空的成员
    # 归进去，所以后端只负责给出这个分组本身。
    unplaced = [
        node for node in endpoint_nodes
        if node.get('attachment_source') in ('unplaced', 'ambiguous')
    ]
    if unplaced:
        group = _node(
            node_id='group:unplaced', kind='group', role='unplaced',
            label='未定位', subtitle='没有 MAC 或网段证据，或候选不唯一',
            ip='', child_count=len(unplaced),
        )
        # 虚拟分组不是台账资产，没有详情接口；留空让前端跳过请求，而不是打一个 404。
        group['detailsUrl'] = ''
        nodes.append(group)
    # 终端的场地不再用父节点覆盖：那是把判断错误藏起来——挂错父的终端会跟着
    # 显示「有场地」，看不出它的归属其实没有证据。
    nodes.sort(key=lambda node: (
        0 if node['kind'] == 'backbone' else 1,
        node.get('site_id') if node.get('site_id') is not None else 999,
        node['tier'] if node['tier'] is not None else 99,
        node['label'], node['id'],
    ))
    sites = [
        {'id': index, 'label': next(
            (node['site'] for node in backbone_nodes if node.get('site_id') == index), ''),
         'node_ids': members}
        for index, members in enumerate(components)
    ]
    backbone_count = sum(node['kind'] == 'backbone' for node in nodes)
    has_physical_links = bool(physical_edges)
    for node in nodes:
        node.pop('_networks', None)
        node.pop('_addresses', None)
        node.pop('_macs', None)
    return {
        'mode': 'empty' if not backbone_count else ('hybrid' if has_physical_links else 'backbone'),
        'nodes': nodes,
        'sites': sites,
        'attachment_edges': attachment_edges,
        'hierarchy_edges': sorted(hierarchy_edges, key=lambda edge: edge['id']),
        'interfaces': list(physical.get('interfaces', [])),
        'physical_edges': physical_edges,
        'asset_truncation': dict(asset_truncation or {}),
        'has_physical_links': has_physical_links,
    }
