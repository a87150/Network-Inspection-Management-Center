const NODE_KIND_ORDER = { backbone: 0, group: 1, endpoint: 2, external: 3 };

/* 归属依据的文案只在这里定义。同一条边原来在三处各写一套：class 落到
   topology-edge--inferred、aria-label 说「网段推断」、抽屉里说「未知」，
   orphan 也是三处三个说法。 */
const ATTACHMENT_SOURCE_TEXT = {
  physical_discovered: '设备物理发现（LLDP/CDP）',
  mac_learned: 'MAC 地址表定位',
  inferred_subnet: '相同 IP 网段推断',
  unplaced: '未定位（没有可用证据）',
  orphan: '未定位（没有可用证据）',
  ambiguous: '网段多义，无法判定归属',
};

export function attachmentSourceLabel(source) {
  return ATTACHMENT_SOURCE_TEXT[text(source)] || '未知来源';
}

function text(value) {
  return String(value ?? '').trim();
}

/* 终端归谁：parentIds 是全部父（有线接入交换机 + 无线 AP），
   parentId 是布局用的主父，保持后端 parent_id 的语义。 */
function parentIdsOf(node) {
  if (Array.isArray(node.parentIds) && node.parentIds.length) return node.parentIds;
  return node.parentId ? [node.parentId] : [];
}

function compareText(left, right) {
  return text(left).localeCompare(text(right), 'zh-CN');
}

function slug(value, fallback = 'unknown') {
  const normalized = text(value).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  return normalized || fallback;
}

function externalNodeId(edge) {
  const identity = edge.remote_chassis_id
    || edge.remote_system_name
    || (edge.remote_management_addresses || [])[0]
    || edge.id;
  const port = edge.remote_port_id || edge.remote_port_description || 'port';
  return `external:${slug(identity)}:${slug(port)}`;
}

function protocolLabel(protocols) {
  const hasLldp = protocols.some((value) => value.includes('lldp'));
  const hasCdp = protocols.some((value) => value.includes('cdp'));
  if (hasLldp && hasCdp) return 'LLDP/CDP';
  if (hasCdp) return 'CDP';
  if (hasLldp) return 'LLDP';
  return '物理发现';
}

function statusLabel(status) {
  return status === 'current' ? '当前' : status === 'stale' ? '已过期' : '未知';
}

function deviceNodeId(deviceId, nodeIds) {
  const candidate = `networks:${text(deviceId)}`;
  return nodeIds.has(candidate) ? candidate : null;
}

function mergePhysicalEdge(existing, incoming) {
  const protocols = [...new Set([...existing.protocols, ...incoming.protocols])].sort(compareText);
  const isReciprocal = existing.observationCount + incoming.observationCount > 1;
  const status = existing.status === 'current' || incoming.status === 'current' ? 'current' : incoming.status;
  return {
    ...existing,
    protocols,
    protocolLabel: protocolLabel(protocols),
    evidenceDirection: isReciprocal || existing.evidenceDirection === 'bidirectional'
      || incoming.evidenceDirection === 'bidirectional' ? 'bidirectional' : incoming.evidenceDirection,
    status,
    statusLabel: statusLabel(status),
    confidence: Math.max(existing.confidence, incoming.confidence),
    lastSeenAt: [existing.lastSeenAt, incoming.lastSeenAt].filter(Boolean).sort().at(-1) || null,
    observationCount: existing.observationCount + incoming.observationCount,
  };
}

function nodeOrder(left, right) {
  return (NODE_KIND_ORDER[left.kind] ?? 9) - (NODE_KIND_ORDER[right.kind] ?? 9)
    || Number(left.tier ?? 99) - Number(right.tier ?? 99)
    || compareText(left.label, right.label)
    || compareText(left.id, right.id);
}

export function normalizeTopology(snapshot = {}) {
  const sourceNodes = Array.isArray(snapshot.nodes) ? snapshot.nodes : [];
  const baseNodes = sourceNodes
    .filter((node) => node && text(node.id))
    .map((node) => ({
      ...node,
      id: text(node.id),
      kind: text(node.kind) || 'endpoint',
      role: text(node.role) || 'unknown',
      site: text(node.site),
      siteId: node.site_id === null || node.site_id === undefined ? null : Number(node.site_id),
      tier: node.tier === null || node.tier === undefined ? null : Number(node.tier),
      parentId: text(node.parent_id) || null,
      parentIds: Array.isArray(node.parent_ids) ? node.parent_ids.map(text).filter(Boolean) : [],
      attachmentSource: text(node.attachment_source),
      // 依据原样透传：抽屉里要显示「哪条 MAC / 哪个网段 / 哪个接口 / 什么时候看到的」。
      attachmentEvidence: Array.isArray(node.attachment_evidence) ? node.attachment_evidence.map((item) => ({ ...item })) : [],
      evidence: node.evidence && typeof node.evidence === 'object' ? { ...node.evidence } : null,
      childCount: Number(node.child_count || 0),
    }))
    .sort(nodeOrder);
  const nodeIds = new Set(baseNodes.map((node) => node.id));

  const attachmentEdges = (Array.isArray(snapshot.attachment_edges) ? snapshot.attachment_edges : [])
    .filter((edge) => edge && nodeIds.has(text(edge.source)) && nodeIds.has(text(edge.target)))
    .map((edge) => {
      const source = text(edge.attachment_source);
      return {
        id: text(edge.id),
        kind: 'endpoint_attachment',
        source: text(edge.source),
        target: text(edge.target),
        attachmentSource: source,
        // 边自己的 protocolLabel / statusLabel 也走同一张文案表，aria-label
        // 与抽屉里的「下联依据」才不会各说各的。
        protocolLabel: attachmentSourceLabel(source),
        status: 'current',
        statusLabel: source === 'physical_discovered' ? '已发现'
          : source === 'mac_learned' ? '已学习'
            : source === 'unplaced' || source === 'orphan' || source === 'ambiguous' ? '未定位'
              : '推断关系',
        evidence: edge.evidence && typeof edge.evidence === 'object' ? { ...edge.evidence } : null,
      };
    })
    .sort((left, right) => compareText(left.id, right.id));

  /* 可见性与布局都从边派生父：一台终端现在可能同时有两条边（有线接入交换机
     + 无线 AP），parent_id 只留主父。没有边的老快照退回 parent_id。 */
  const edgeParents = new Map();
  for (const edge of attachmentEdges) {
    if (!edgeParents.has(edge.target)) edgeParents.set(edge.target, []);
    const list = edgeParents.get(edge.target);
    if (!list.includes(edge.source)) list.push(edge.source);
  }
  for (const node of baseNodes) {
    if (node.parentIds.length) continue;
    const derived = edgeParents.get(node.id) || [];
    node.parentIds = derived.length ? derived : (node.parentId ? [node.parentId] : []);
  }
  /* 一条父都没有的终端归到未定位分组：不补这一条，它既不可见也没法布局，
     后端把 parent_id 置空后整批终端就从图上消失了。按 kind 找分组而不是比对
     固定 id，后端给的分组 id 换了写法也不会静默失效。 */
  const unplacedGroup = baseNodes.find((node) => node.kind === 'group');
  if (unplacedGroup) {
    for (const node of baseNodes) {
      if (node.kind === 'endpoint' && !node.parentIds.length) node.parentIds = [unplacedGroup.id];
    }
  }
  /* 分组卡片的「N 终端 +」由成员数推出来，不依赖后端给 group 记 child_count：
     漏记时卡片上没有开关，整组终端就再也打不开。 */
  for (const node of baseNodes) {
    if (node.kind !== 'group') continue;
    const members = baseNodes.filter(
      (item) => item.kind === 'endpoint' && parentIdsOf(item).includes(node.id),
    ).length;
    if (members) node.childCount = members;
  }

  const interfaces = new Map(
    (Array.isArray(snapshot.interfaces) ? snapshot.interfaces : [])
      .filter((row) => row && text(row.id))
      .map((row) => [text(row.id), row]),
  );
  const externalNodes = new Map();
  const physicalByEndpoints = new Map();
  const sourceEdges = (Array.isArray(snapshot.physical_edges) ? snapshot.physical_edges : [])
    .filter((edge) => edge && edge.kind === 'physical_discovered')
    .sort((left, right) => compareText(left.id, right.id));

  for (const edge of sourceEdges) {
    const localNode = deviceNodeId(edge.local_device_id, nodeIds);
    if (!localNode) continue;
    let remoteNode = deviceNodeId(edge.remote_device_id, nodeIds);
    if (!remoteNode) {
      remoteNode = externalNodeId(edge);
      if (!externalNodes.has(remoteNode)) {
        externalNodes.set(remoteNode, {
          id: remoteNode,
          kind: 'external',
          role: 'unresolved_neighbor',
          tier: 4,
          label: text(edge.remote_system_name) || text(edge.remote_chassis_id) || '未解析邻居',
          subtitle: text(edge.remote_port_id) || text(edge.remote_management_addresses?.[0]),
          status: edge.status === 'stale' ? 'stale' : 'unknown',
          url: '', parentId: null, attachmentSource: '', childCount: 0,
        });
      }
    }
    if (localNode === remoteNode) continue;

    const localInterface = interfaces.get(text(edge.local_interface_id));
    const remoteInterface = interfaces.get(text(edge.remote_interface_id));
    const isExternal = remoteNode.startsWith('external:');
    const reverseResolved = !isExternal && compareText(localNode, remoteNode) > 0;
    const source = reverseResolved ? remoteNode : localNode;
    const target = reverseResolved ? localNode : remoteNode;
    const protocols = [...new Set(Array.isArray(edge.protocols) ? edge.protocols.map(text) : [])].sort(compareText);
    const currentStatus = text(edge.status) || 'unknown';
    const normalized = {
      id: `physical:${source}:${target}`,
      kind: 'physical_discovered', source, target,
      // 链路自己就带着两侧接口名，先看它。interfaces 数组在撞到 limit 被截断时
      // 查不到对应行，那时旧写法只剩一串 ID。
      localInterfaceLabel: reverseResolved
        ? (text(edge.remote_interface_name) || text(remoteInterface?.name) || text(edge.remote_port_id))
        : (text(edge.local_interface_name) || text(localInterface?.name) || text(localInterface?.stable_key)),
      remoteInterfaceLabel: reverseResolved
        ? (text(edge.local_interface_name) || text(localInterface?.name) || text(localInterface?.stable_key))
        : (text(edge.remote_interface_name) || text(remoteInterface?.name) || text(edge.remote_port_id) || text(edge.remote_port_description)),
      protocols,
      protocolLabel: protocolLabel(protocols),
      evidenceDirection: text(edge.evidence_direction) || 'unknown',
      resolutionStatus: text(edge.resolution_status) || (isExternal ? 'unresolved' : 'resolved'),
      status: currentStatus,
      statusLabel: statusLabel(currentStatus),
      vpn: Boolean(edge.vpn),
      speedBps: edge.speed_bps ?? localInterface?.speed_bps ?? null,
      vlanIds: Array.isArray(edge.vlan_ids) ? [...edge.vlan_ids] : (localInterface?.vlan_ids || []),
      confidence: Number(edge.confidence || 0),
      lastSeenAt: edge.last_seen_at || null,
      observationCount: 1,
    };
    const key = `${source}|${target}`;
    physicalByEndpoints.set(
      key,
      physicalByEndpoints.has(key)
        ? mergePhysicalEdge(physicalByEndpoints.get(key), normalized)
        : normalized,
    );
  }

  const nodes = [...baseNodes, ...externalNodes.values()].sort(nodeOrder);
  const physicalEdges = [...physicalByEndpoints.values()]
    .map(({ observationCount, ...edge }) => edge)
    .sort((left, right) => compareText(left.id, right.id));
  const hierarchyEdges = (Array.isArray(snapshot.hierarchy_edges) ? snapshot.hierarchy_edges : [])
    .filter((edge) => edge && nodeIds.has(text(edge.source)) && nodeIds.has(text(edge.target)))
    .map((edge) => ({
      id: text(edge.id),
      kind: 'backbone_hierarchy',
      source: text(edge.source),
      target: text(edge.target),
    }))
    .sort((left, right) => compareText(left.id, right.id));
  return { nodes, attachmentEdges, physicalEdges, hierarchyEdges };
}

export function reconcileExpandedIds(expandedIds, graph) {
  // 未定位分组也能展开/收起，和主干一样要留住展开状态。
  const valid = new Set(
    graph.nodes.filter((node) => node.kind === 'backbone' || node.kind === 'group')
      .map((node) => node.id),
  );
  return new Set([...expandedIds].filter((id) => valid.has(id)));
}

/* 要让这个节点出现在图上，需要展开哪些父；已经可见就返回空数组。
   终端只有在某个父展开时才进 visibleTopology，所以按 IP 定位到一台折叠起来的
   设备时必须把父展开。一个终端可能有多个父（有线接入交换机 + 无线 AP），到底
   该展开哪一个不知道——全部未展开的父都展开，不猜。 */
export function parentToExpand(node, expandedIds = new Set()) {
  if (!node || node.kind !== 'endpoint') return [];
  return parentIdsOf(node).filter((id) => !expandedIds.has(id));
}

export function visibleTopology(graph, expandedIds = new Set()) {
  const hasGroup = graph.nodes.some((node) => node.kind === 'group');
  // 未定位分组是虚拟节点，恒可见：它只是「没有证据的终端」的框。
  const visibleIds = new Set(
    graph.nodes
      .filter((node) => node.kind === 'backbone' || node.kind === 'group' || node.kind === 'external')
      .map((node) => node.id),
  );
  /* 终端逐轮放开：先看哪些父已被展开，再看哪些父自己刚刚变可见——终端挂 AP
     （AP 也是 endpoint）时，父在图上孩子就该跟着出来，否则 AP 画出来了却永远
     没有下挂终端。轮数上限兜住成环的父关系。 */
  const endpoints = graph.nodes.filter((node) => node.kind === 'endpoint');
  const kindById = new Map(graph.nodes.map((node) => [node.id, node.kind]));
  for (let round = 0; round < 8; round += 1) {
    let changed = false;
    for (const node of endpoints) {
      if (visibleIds.has(node.id)) continue;
      const parents = parentIdsOf(node);
      // 老快照没有分组节点时，未定位终端自己露出来，不能因为拿不到父就整批消失。
      // 只有「父自己也是终端」（AP）时才看它可见不可见；主干可见不代表展开了。
      const shown = parents.length
        ? parents.some((id) => expandedIds.has(id)
          || (kindById.get(id) === 'endpoint' && visibleIds.has(id)))
        : !hasGroup;
      if (shown) {
        visibleIds.add(node.id);
        changed = true;
      }
    }
    if (!changed) break;
  }
  const nodes = graph.nodes.filter((node) => visibleIds.has(node.id));
  const ids = new Set(nodes.map((node) => node.id));
  const attachmentEdges = graph.attachmentEdges.filter(
    (edge) => ids.has(edge.source) && ids.has(edge.target),
  );
  const attachmentPairs = new Set(attachmentEdges.map((edge) => `${edge.source}|${edge.target}`));
  const physicalEdges = graph.physicalEdges.filter((edge) => (
    ids.has(edge.source) && ids.has(edge.target)
    && !attachmentPairs.has(`${edge.source}|${edge.target}`)
    && !attachmentPairs.has(`${edge.target}|${edge.source}`)
  ));
  const hierarchyEdges = (graph.hierarchyEdges || []).filter(
    (edge) => ids.has(edge.source) && ids.has(edge.target),
  );
  return { ...graph, nodes, hierarchyEdges, attachmentEdges, physicalEdges };
}

function clamp(value, minimum, maximum) {
  return Math.min(Math.max(value, minimum), maximum);
}

/* 中文字与西文字宽度差一倍，按字符类型分别计宽，卡片不会被英文名撑长。 */
const WIDE_CHAR = /[ᄀ-ᅟ⺀-꓏가-힣豈-﫿︰-﹯＀-｠￠-￦]/;

function textWidth(text) {
  let total = 0;
  for (const char of String(text ?? '')) {
    total += WIDE_CHAR.test(char) ? 13 : 7.4;
  }
  return total;
}

/* 卡片宽度按设备名撑开，名字不再截断；宽度也决定同层间距。 */
export function cardWidthFor(node) {
  const minimum = node.kind === 'backbone' ? 148 : 116;
  return Math.max(minimum, Math.round(64 + textWidth(node.label)));
}

/* 一行内按真实宽度均分剩余空间，卡片之间至少留 40px。
   align='left' 时从左边排起而不是居中：一层折成两行时，居中的第二行会把第一个
   节点摆在第一行某个节点的正下方，那根竖线看上去就像一条串联连线。左对齐让每行
   的起点固定在列首，折行不再制造「垂直对齐」的假象。 */
function distribute(nodes, minX, maxX, y, align = 'center') {
  if (!nodes.length) return [];
  const widths = nodes.map(cardWidthFor);
  const total = widths.reduce((sum, value) => sum + value, 0);
  const span = maxX - minX;
  const gap = nodes.length > 1 ? Math.max(40, (span - total) / (nodes.length - 1)) : 0;
  const rowWidth = total + (gap * (nodes.length - 1));
  const start = align === 'left'
    ? minX
    : minX + Math.max(0, (span - rowWidth) / 2);
  let cursor = start;
  return nodes.map((node, index) => {
    const cardWidth = widths[index];
    const placed = { ...node, cardWidth, x: cursor + (cardWidth / 2), y };
    cursor += cardWidth + gap;
    return placed;
  });
}

/* 贪心装箱：按真实宽度决定一层放几张，放不下的换行，不会挤成一排。 */
function packRows(nodes, available, gap = 40) {
  const rows = [];
  let row = [];
  let used = 0;
  for (const node of nodes) {
    const width = cardWidthFor(node);
    const extra = row.length ? gap : 0;
    if (row.length && (used + extra + width) > available) {
      rows.push(row);
      row = [];
      used = 0;
    }
    row.push(node);
    used += (row.length > 1 ? gap : 0) + width;
  }
  if (row.length) rows.push(row);
  return rows;
}

/* 所有展开的终端统一排在主干各层之下，按上游设备分组，一组一行。
   早期版本把终端塞进主干行间空隙里避让，结果接入层和终端混成一片，
   横向也跟自己的上级对不上；分层到底反而更好读。

   父不再只有主干：未定位分组（kind='group'）是虚拟父，终端挂 AP 时 AP 自己
   也是父。一层一层往下扩，最多 MAX_ENDPOINT_LAYERS 层（终端挂终端），
   父到不了图的终端最后兜底画一行——宁可排得难看，也不能静默丢弃。
   ponytail: 不做真正的拓扑排序，不按层重排父的下标；环上的终端落兜底行。 */
const MAX_ENDPOINT_LAYERS = 4;

function layoutEndpointLayers(positionedBackbone, endpoints, box) {
  const { left, right, startY } = box;
  const available = Math.max(240, right - left);
  const unplaced = positionedBackbone.find((node) => node.kind === 'group');
  // 布局只认主父（parent_id）；未定位终端没有主父，挂在虚拟分组下。
  const parentIdOf = (node) => node.parentId || (unplaced ? unplaced.id : '');
  const placedById = new Map(positionedBackbone.map((node) => [node.id, node]));
  const placed = [];
  let pending = [...endpoints];
  let y = startY;
  let row = [];
  let used = 0;
  const flush = () => {
    if (!row.length) return;
    placed.push(...distribute(row, left, right, y));
    y += 74;
    row = [];
    used = 0;
  };
  const append = (groups) => {
    for (const group of groups) {
      for (const packed of packRows(group.children, available)) {
        const need = rowWidth(packed);
        // 只有一两个孩子的组占不满一行，攒到一行里再画，别让它们各占一行拉长画布。
        if (row.length && (used + need) > available) flush();
        row.push(...packed);
        used += need + (used ? 40 : 0);
      }
    }
  };
  for (let layer = 0; layer < MAX_ENDPOINT_LAYERS && pending.length; layer += 1) {
    const byParent = new Map();
    const next = [];
    for (const node of pending) {
      const parentId = parentIdOf(node);
      const parent = parentId ? placedById.get(parentId) : null;
      if (!parent) {
        next.push(node);
        continue;
      }
      if (!byParent.has(parentId)) byParent.set(parentId, { parent, children: [] });
      byParent.get(parentId).children.push(node);
    }
    if (!byParent.size) break;
    const groups = [...byParent.values()].sort((led, red) => led.parent.x - red.parent.x);
    const before = placed.length;
    append(groups);
    // 本层收了尾父才有坐标，下一层（终端挂 AP）才能照着它摆到下面。
    flush();
    for (const node of placed.slice(before)) placedById.set(node.id, node);
    pending = next;
  }
  if (pending.length) {
    append([{ parent: null, children: pending }]);
    flush();
  }
  return { nodes: placed, bottom: placed.length ? y : startY };
}


/* 端口名的自然序：XGE4/0/10 排在 XGE4/0/9 后面。直接比字符串会把 10 放到 2 前面。 */
function portSegments(name) {
  return String(name || '').match(/\d+|\D+/g) || [];
}

function comparePortNames(left, right) {
  const a = portSegments(left);
  const b = portSegments(right);
  for (let index = 0; index < Math.max(a.length, b.length); index += 1) {
    if (a[index] === undefined) return -1;
    if (b[index] === undefined) return 1;
    const x = a[index];
    const y = b[index];
    if (/^\d+$/.test(x) && /^\d+$/.test(y)) {
      if (Number(x) !== Number(y)) return Number(x) - Number(y);
    } else if (x !== y) {
      return x < y ? -1 : 1;
    }
  }
  return 0;
}

/* 同层的子设备按父设备在上一层的左右位置排序，同一棵子树因此挨在一起，
   顺着连线往下读不会左右跳。没有父的（多站点各自出口）排在本层最前。

   同一个父下面挂着好几台时，再按「父设备那一侧的端口号」排：1 号口在最左、
   24 号口在最右。不排的话左右顺序由设备名决定，端口 1 和 24 可能被摆到相邻位，
   连线横着交叉，看不出谁接谁。 */
function orderByParent(nodes, placed, edges = []) {
  const parentX = new Map(placed.map((node) => [node.id, node.x]));
  const portOf = new Map();
  for (const edge of edges) {
    if (!edge || !edge.source || !edge.target) continue;
    // localInterfaceLabel 已经是 source 这一侧的口，reverseResolved 在归一化时处理过。
    if (!portOf.has(edge.target)) portOf.set(edge.target, edge.localInterfaceLabel || '');
    if (!portOf.has(edge.source)) portOf.set(edge.source, edge.remoteInterfaceLabel || '');
  }
  return [...nodes].sort((left, right) => {
    const leftX = parentX.has(left.parentId) ? parentX.get(left.parentId) : -1;
    const rightX = parentX.has(right.parentId) ? parentX.get(right.parentId) : -1;
    if (leftX !== rightX) return leftX - rightX;
    if (left.parentId && left.parentId === right.parentId) {
      const byPort = comparePortNames(portOf.get(left.id), portOf.get(right.id));
      if (byPort) return byPort;
    }
    return compareText(left.parentId || '', right.parentId || '')
      || compareText(left.label, right.label)
      || compareText(left.id, right.id);
  });
}

function rowWidth(nodes, gap = 40) {
  return nodes.reduce((total, node) => total + cardWidthFor(node), 0)
    + Math.max(0, nodes.length - 1) * gap;
}

/* 一个场地占一列：列宽取该场地各层里最宽的一行，单场地时正好占满视口。

   终端的兄弟节点会并排在同一行，所以也要算进去，否则一列被压窄后终端只能
   竖着摞成一串。 */
function siteColumnWidth(members, terminals, available) {
  const byTier = new Map();
  for (const node of members) {
    const tier = Number(node.tier ?? 3);
    if (!byTier.has(tier)) byTier.set(tier, []);
    byTier.get(tier).push(node);
  }
  let widest = 260;
  for (const nodes of byTier.values()) {
    for (const row of packRows(nodes, available)) {
      widest = Math.max(widest, rowWidth(row));
    }
  }
  const siblings = new Map();
  for (const node of terminals) {
    const key = node.parentId || '';
    siblings.set(key, (siblings.get(key) || 0) + 1);
  }
  for (const count of siblings.values()) {
    widest = Math.max(widest, Math.min(count, 12) * 132);
  }
  return Math.min(widest, available);
}

export function layoutTopology(graph, viewport = {}) {
  const width = Math.max(320, Number(viewport.width) || 960);
  const height = Math.max(620, Number(viewport.height) || 620);
  const padding = width < 480 ? 48 : 72;
  // 未定位分组和主干走同一套列/层级机制：分组卡片摆进某一列，它的成员就由
  // layoutEndpointLayers 摆到它下面，未定位区自然算进 siteFrames 和 bounds。
  const backbone = graph.nodes.filter(
    (node) => node.kind === 'backbone' || node.kind === 'group',
  );
  const endpoints = graph.nodes.filter((node) => node.kind === 'endpoint');
  const external = graph.nodes.filter((node) => node.kind === 'external');
  const available = width - (padding * 2);

  const siteOf = (node) => (node.siteId === null || node.siteId === undefined
    ? 0 : Number(node.siteId));
  // 终端自己的场地也要算进来：某个场地只有终端（或只剩未定位终端）时，
  // 不建这一列它们就没有列可摆，等于又从图上消失。
  const siteIds = [...new Set([...backbone, ...endpoints].map(siteOf))]
    .sort((left, right) => left - right);
  const columns = siteIds.map((id) => {
    const members = backbone.filter((node) => siteOf(node) === id);
    /* 整列只有未定位分组时用分组名当列名；列里还有主干就说明它和主干同场地，
       不能因为这台终端没有父就给整个场地贴上「未定位」。 */
    const named = members.find((node) => node.site)?.site;
    const onlyGroup = !members.some((node) => node.kind === 'backbone');
    return {
      id,
      label: named || (onlyGroup ? (members.find((node) => node.kind === 'group')?.label || '') : ''),
      members,
      width: siteColumnWidth(
        members, endpoints.filter((node) => siteOf(node) === id), available,
      ),
    };
  });
  const gap = columns.length > 1 ? 56 : 0;
  let cursor = padding;
  for (const column of columns) {
    column.left = cursor;
    cursor += column.width + gap;
  }
  const canvasWidth = Math.max(width, cursor - gap + padding);

  const positionedBackbone = [];
  const positionedEndpoints = [];
  const siteFrames = [];
  // 所有场地从同一个顶部开始，并排展开；谁的树更深，画布就跟着长到哪。
  const topY = padding + 46;
  let bottomY = topY;
  for (const column of columns) {
    // 每个场地自己一棵树：从出口往下排到接入，和别的场地互不影响。
    let columnY = topY;
    const members = column.members;
    const tiers = [...new Set(members.map((node) => Number(node.tier ?? 3)))]
      .sort((left, right) => left - right);
    for (const tier of tiers) {
      const layerNodes = orderByParent(
        members.filter((node) => Number(node.tier ?? 3) === tier),
        positionedBackbone,
        graph.physicalEdges,
      );
      // 折行时每一行相对上一行横移，几行的节点不会落在同一条竖线上。
      // 只靠左对齐不够：每行都从列首起，第一张卡仍然上下对齐，各自到核心的
      // 上联就叠在同一条竖线上，看上去像一根线穿过中间那台。按行递增错开，
      // 封顶在列宽的四分之一，免得后面的行被挤出列外。
      let rowIndex = 0;
      for (const row of packRows(layerNodes, column.width)) {
        const shift = Math.min(rowIndex * 28, column.width * 0.4);
        positionedBackbone.push(
          ...distribute(
            row,
            column.left + shift,
            column.left + column.width - shift,
            columnY,
            'left',
          ),
        );
        // 行距要撑得住上下两层之间的车道：卡片上下各占 45px，剩下的才是连线能用的
        // 带宽。原来是 118，扣除卡片只剩 28px，24 条线每条只能隔 3px，放大也分不开。
        // 撑到 170 之后可用带宽到 80px，间隔能到 5px 以上。
        columnY += 170;
        rowIndex += 1;
      }
      columnY += 35;
    }
    const columnTerminals = endpoints.filter((node) => siteOf(node) === column.id
      || (node.parentId && positionedBackbone.some(
        (parent) => parent.id === node.parentId && siteOf(parent) === column.id,
      )));
    const laid = layoutEndpointLayers(
      positionedBackbone.filter((node) => siteOf(node) === column.id),
      columnTerminals,
      { left: column.left, right: column.left + column.width, startY: columnY + 20 },
    );
    positionedEndpoints.push(...laid.nodes);
    const columnBottom = Math.max(laid.bottom, columnY);
    siteFrames.push({
      id: column.id,
      label: column.label,
      left: column.left,
      right: column.left + column.width,
      top: topY - 34,
      bottom: columnBottom,
    });
    bottomY = Math.max(bottomY, columnBottom);
  }
  const tierY = bottomY;
  // 展开的终端可能超出一屏高度：画布跟着长高，别把它们压回去重叠。
  const contentBottom = Math.max(
    height - padding - 90,
    ...positionedBackbone.map((node) => node.y),
    ...positionedEndpoints.map((node) => node.y),
  );
  const positionedExternal = distribute(
    external, padding, Math.max(width, canvasWidth) - padding, contentBottom + 110,
  );
  const positioned = [...positionedBackbone, ...positionedEndpoints, ...positionedExternal]
    .map((node) => ({
      ...node,
      x: Math.round(clamp(node.x, padding, canvasWidth - padding)),
      y: Math.round(Math.max(node.y, padding)),
    }));
  const contentMaxY = Math.max(
    height - padding,
    ...positioned.map((node) => node.y + 44),
  );

  const placedById = new Map(positioned.map((node) => [node.id, node]));
  const sameTier = (edge) => {
    const source = placedById.get(edge.source);
    const target = placedById.get(edge.target);
    if (!source || !target) return false;
    // 同一层内多行时 y 会差一整行，所以按层号判断，不按 y。
    if (source.kind === 'backbone' && target.kind === 'backbone') {
      return Number(source.tier ?? 3) === Number(target.tier ?? 3);
    }
    return Math.abs(source.y - target.y) < 12;
  };
  return {
    nodes: positioned,
    hierarchyEdges: (graph.hierarchyEdges || []).map((edge) => ({ ...edge })),
    attachmentEdges: graph.attachmentEdges.map((edge) => ({ ...edge })),
    // 同层互联网线在树状图里只会横向切开画面，标出来交给样式淡化。
    physicalEdges: graph.physicalEdges.map((edge) => ({ ...edge, lateral: sameTier(edge) })),
    sites: siteFrames,
    legend: [
      { kind: 'physical', label: 'LLDP/CDP 物理链路' },
      { kind: 'vpn', label: '场地间 VPN' },
      { kind: 'mac', label: 'MAC 表定位终端' },
      { kind: 'inferred', label: '网段推断终端' },
      { kind: 'unplaced', label: '未定位终端' },
      { kind: 'external', label: '未解析邻居' },
      { kind: 'group', label: '未定位分组' },
    ],
    bounds: {
      minX: padding, minY: padding, maxX: canvasWidth - padding, maxY: contentMaxY,
    },
  };
}
