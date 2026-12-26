# 拓扑：数据流、判定规则与已知缺陷

面向要改拓扑代码的人。先说清楚现在的数据从哪来、按什么规则连边、以及为什么某些连接是错的。

> **现状入口**：现行判定方案（三档判定、`parent_ids` 多父、`unplaced` / `ambiguous`、服务网段从路由表推导）见 §9，从采集、落库到请求时成图的完整流程见 §10；变更背景见 `docs/changelog.md` 的 2.55 段。本文 §1-§6 保留为 2.54 及以前的诊断与方案记录；其中的四级回退、`_orphan_parent` 按 `tier` 兜底、PC 的 `site` 恒为空、UUID 决胜都已在 2.55 改掉，不要按这些段落判断当前行为。

## 1. 数据流（2.54 及以前的历史诊断）

```
资产台账 (Network_Device / Computer / Server / WeakCurrentDevice)
   │
   ├── 物理链路  net/topology/read_model.py  ←  LLDP/CDP 采集结果 (NetworkTopologyLink)
   │             端点只能是 Network_Device
   ├── MAC 位置  net/devices/network/observations.py:mac_locations()
   │             从最近 7 天成功巡检的 details 里取 mac 表，当时实际返回 0 条
   └── IP        device.ip（单个管理地址）/ computer.ip_addresses（自由文本，可多个）
                ↓
        topology/presentation.py:build_enterprise_topology()
                ↓
        attach_endpoints()  —— 四级回退决定每个终端挂谁下面（2.55 起改为三档）
                ↓
        /operations/overview/data/  → 前端拓扑图
```

## 2. 终端挂载的四级回退（2.54 及以前）

当时 `attach_endpoints()` 按顺序尝试，第一个给出父节点的就采用，并把来源写进边的 `attachment_source`：

| 顺序 | 函数 | 来源值 | 适用对象 | 当时的状态 |
| --- | --- | --- | --- | --- |
| 1 | `_physical_parent` | `physical_discovered` | **仅 access_point** | LLDP 只能发现设备间链路，PC/服务器走不到这一级 |
| 2 | `_mac_parent` | `mac_learned` | 全部终端 | 数据源当时为空（见 §4） |
| 3 | `_subnet_parent` | `inferred_subnet` | 全部终端 | 比较的是管理 IP 段，真实网络里几乎不命中 |
| 4 | `_orphan_parent` | `orphan` | 全部终端 | **按 `tier` 最小兜底 = 路由器/防火墙** |

2.55 起改为三档（`physical_discovered` → `mac_learned` → `inferred_subnet`），没有证据标 `unplaced`、并列标 `ambiguous`，一个终端可以有多条边（`parent_ids`）。现行口径见 §9。

## 3. 缺陷一：终端直接连在路由器上（2.54 及以前的历史诊断）

### 成因

`ROLE_TIERS` 的值是：

```python
ROLE_TIERS = {'firewall': 0, 'router': 0, 'core_switch': 1,
              'distribution_switch': 2, 'access_switch': 3, ...}
```

`tier` 描述的是**主干设备离出口有多远**（0 = 出口），它只对「画主干树」有意义。而 `_orphan_parent` 拿它当「该挂哪个父节点下面」用：

```python
return min(pool, key=lambda node: (node.get('tier'), str(node.get('id'))))
```

tier 最小的正是路由器和防火墙。于是**所有没有证据的终端都挂到出口设备上**。方向恰好反了：孤儿终端应该找最靠近它的接入层，不是最上层。

### 为什么 PC 连场地过滤都没有

`_site_hint()` 只读 `device_name` 和 `ip` 两个属性：

```python
name = str(getattr(device, 'device_name', '') or '').strip()   # Computer 没有这个字段
address = str(getattr(device, 'ip', '') or '').strip()        # Computer 也没有
```

而 `Computer` 只有 `computer_name` / `ip_addresses`。所以 PC 的 `site` 恒为 `''`，`_orphan_parent` 的「同场地」池子为空，退化成**全库**挑 tier 最小——分部 PC 可以挂到总部防火墙。实测 914 台 PC 的 site hint 全部为空。

### 实测证据

| 库 | orphan 边 | 父节点 | 说明 |
| --- | --- | --- | --- |
| PG `net-test` | 8 / 14 | 全部 `演示-边界路由器` | 3 台服务器 + 5 台弱电 |
| MariaDB `net-test` | 96 / 101 | 全部 `演示-边界路由器` | 79 台 PC + 4 服务器 + 13 弱电 |

路由器战胜两台防火墙只是因为 UUID 字典序最小（`0abc… < 73f8… < ab7e…`），不是因为更合理。

### 另一个放大问题

挂完父节点后还会用父节点的 `site` 覆盖终端自己的 `site`（`presentation.py:623-629`）。结果 101 个终端节点全部显示「演示」场地，包括真实的麓谷/新长海 PC——界面上看起来「有场地」，把判断错误藏起来了。（2.55 起终端 `site` 不再被父节点覆盖。）

## 4. 缺陷二：多 IP 终端怎么判断连接（2.54 及以前）

### 当时的做法

`address_networks()` 把 `computer.ip_addresses` 按逗号分号空格切开，每个地址转成网段（没写掩码就按 /24），放进 set 再排序。然后 `_subnet_candidates()` 拿终端的**每一个**网段去和主干节点的网段求 `overlaps`，任一个命中就算候选，取重叠前缀最长的。

### 当时的三处问题

**没有主 IP 概念。** 台账里 `10.8.0.9/16, 192.168.1.5/24`（VPN + 有线）还是反过来写，得到的网段集合完全一样，没有「哪个是当前在用的」语义。

**`overlaps` 不等于地址在网段内。** `ip_interface('10.200.1.5/8').network` 是 `10.0.0.0/8`，它与 `10.8.0.0/16` 重叠，于是这台 PC 会被挂到 `10.8.0.0/16` 的交换机上——但它的地址根本不在那台交换机的 /16 里。正确判据是 `ip in network`，不是 `overlaps`。

**同分时由 UUID 决定。** 候选按 `(重叠前缀, 角色优先级, tier, id)` 排序，前几项相同时最终由节点 UUID 字符串决胜。同一管理段里并列的设备数量很可观（实测 10.4.0.0/24 有 17 台、10.2.0.0/24 有 15 台），任何落进这些段的次要 IP 都会静默挂到 UUID 最小的那台，主 IP 所在 VLAN 完全不参与决定。

2.55 已按 §9 改掉这三点：判据改为「终端主机地址 in 网段」，同分标 `ambiguous` 不再用 UUID 决胜；多 IP 分别找父，按父去重后可以有多条边。

### 当时数据里实际发生了什么

914 台 PC 中 269 台有多个 IP（253 台两个、16 台三个以上），但**没有一台因为次要 IP 挂错**——因为真实终端的 /24 与所有设备的管理 /24 交集为空，网段推断 0 命中，它们当时全是 orphan。也就是说「多 IP 判断」当时根本没生效过；当时看到的连接是缺陷一的结果。

### 台账数据本身的脏度

| 情况 | 台数 |
| --- | --- |
| 完全没有 IP | 642 |
| 2 个 IP | 253 |
| 3 个及以上 | 16 |
| 含 169.254.x APIPA | 49 |
| 含 192.168.x | 63 |
| 分隔符混用（逗号/分号） | 268 / 1 |

## 5. 缺陷三：证据链本身是空的（2.54 及以前）

2.54 的四级回退之所以全断，根子在数据：

| 证据 | 当时的状态 |
| --- | --- |
| LLDP | 只有 10 条真链路（`snmp_lldp`）；MariaDB 另有 62 条是 `inferred_from_inventory`（台账推断，不是采集），且无 observation/batch 背书 |
| MAC 表 | **0 条**。17 条巡检的 details 里只有 cpu/memory/config_info/interface_status/issue_findings，没有一条含 `mac_table` 或 `arp_table`——采集器根本没采 |
| 巡检时间窗 | 7 天。MariaDB 最新成功巡检在 8 天前，窗口内 0 条 |
| 服务网段 | 台账没有这个字段。`IpSubnet` 模型（有 `purpose` 管理/办公/服务器、`gateway`、`vlan`）已经存在，但拓扑代码一次都没用过 |

> 以上是 2.54 的数据快照。2.55 起服务网段改从路由表直连推导（§9.7），MAC 证据的读取也已修好（changelog 2.55）；能否真正定位仍取决于巡检配置里是否勾了 MAC/ARP 以及设备是否有数据。

## 6. 修复方案（2.54 时的草案）

分三阶段。阶段一不依赖新数据，改的是判断语义；阶段二补数据；阶段三是呈现。

> 实际落地的是 §9 的四阶段方案，本节保留为当时的草案。

### 阶段一：语义修正（不改模型、不依赖采集）

| # | 位置 | 改什么 |
| --- | --- | --- |
| 1.1 | `_site_hint` | 支持 `Computer`（读 `computer_name` / `ip_addresses`），让场地过滤对 PC 真正生效 |
| 1.2 | `_orphan_parent` | 不再用 `tier`。按「同场地 → access_switch → wireless_controller → distribution_switch → core_switch」选；**出口设备（router/firewall）永远不作为终端的父节点**；一个都没有时标记 `unplaced` |
| 1.3 | `_subnet_candidates` | 判据从 `network.overlaps()` 改成 `终端主机地址 in 主干网段`；打分只用主干网段前缀，终端自身前缀不参与 |
| 1.4 | `_subnet_candidates` | 同分不再用 UUID 决胜，返回「不明确」，交给 MAC 证据或标 `ambiguous` |
| 1.5 | `attach_endpoints` | 不再用父节点的 `site` 覆盖终端 `site` |

### 阶段二：数据层

| # | 位置 | 改什么 |
| --- | --- | --- |
| 2.1 | 采集器 | 解析模板补 `mac_table` / `arp_table` 采集（这是拓扑准确度的上限） |
| 2.2 | `observations.mac_locations` | 保留每台设备各自的证据，不跨设备取最大时间戳；把接口 id 带出来 |
| 2.3 | `_mac_parent` | 用已解析的物理链路排除「从上联口学到」的上游设备，优先叶子设备；时间只做同层 tie-break |
| 2.4 | `mac_locations` | 加小时级证据年龄上限（现在是 7 天，旧快照会被当现状） |

### 阶段三：呈现

| # | 位置 | 改什么 |
| --- | --- | --- |
| 3.1 | 前端 `topology.js` | 增加「未定位」分组。注意 `layoutEndpointLayers` 当时只给「父在主干里」的终端布局，`parent_id=None` 的终端会**直接不画**——必须同时改前端，否则节点静默消失 |
| 3.2 | 边 | 记录判定依据（哪条 IP、哪个 MAC、哪个接口），抽屉里显示，而不是只写「未知」 |

## 8. 与 2.54 已发版行为的关系

- 演示数据是「平网」（PC 与接入交换机同 /24），所以 2.54 的 demo 里网段推断看起来能用；真实企业网管理 VLAN 与数据 VLAN 不同，推断直接落空——这是为什么同一套代码在 demo 正常、在现场全是 orphan（2.55 起改标 `unplaced`）。
- 2.55 跨出这一步时同步改了前端「未定位」分组：`_orphan_parent` 已删除，没有证据的终端不再挂路由器，而是进 `group:unplaced`。
- 现行判定由 `tests/topology/test_topology_payload_contracts.py::test_attaches_to_the_switch_sharing_its_subnet_not_to_the_router`、`test_exit_device_never_becomes_a_parent`、`test_access_point_does_not_attach_to_exit_device` 与 `tests/dashboard/test_operations_overview.py::test_invalid_endpoint_address_is_unplaced` 钉住，改判定时要一起更新。

## 9. 现行方案（2026-12-06 拍板，2.55 落地）

### 9.1 三个决策

1. **没有证据的终端** → 进单独的「未定位」分组，不再挂到出口设备。
2. **多 IP 终端** → 有证据的优先挂到对应网段的交换机；**同时有线和无线的，两条边都画**（一条接接入交换机、一条接 AP）。
3. **判定优先级** → MAC 精准定位优先，IP 段模糊定位兜底。

> 第 2 条里的“同时有线和无线两条边”是阶段 4 的目标。阶段 4 尚未实施；当前的多父来自多块网卡、多个 IP 等已经落库的证据，不会仅凭 AC 的无线客户端记录或 IP 段推断自动补一条无线边。见 §9.3。

### 9.2 数据契约（前后端必须同时改）

节点新增/变更：

```json
{
  "parent_id": "networks:<uuid> | null",   // 保留：布局用的主父。未定位时为 null
  "parent_ids": ["networks:<uuid>", ...],  // 新增：全部父，含无线 AP
  "attachment_source": "mac_learned | inferred_subnet | physical_discovered | unplaced | ambiguous",
  "attachment_evidence": [{                 // 新增：每条边凭什么连上的，抽屉里显示
    "kind": "mac | subnet | physical",
    "mac": "aa:bb:cc:dd:ee:ff",             // kind=mac 时
    "ip": "192.168.1.5",                     // kind=subnet 时
    "network": "192.168.1.0/24",
    "interface": "GE1/0/1",
    "observed_at": "2026-12-06T20:16:00Z"
  }]
}
```

边新增：

```json
{
  "id": "attachment:<parent>:<endpoint>",
  "kind": "endpoint_attachment",
  "source": "<parent id>",
  "target": "<endpoint id>",
  "attachment_source": "mac_learned | inferred_subnet | physical_discovered | unplaced",
  "evidence": { ... }                       // 新增：与节点上的条目同构
}
```

**兼容性**：`parent_id` 保留为主父，老前端不受影响；`parent_ids` 是新字段，新前端用它算可见性与布局。

### 9.3 分四阶段实施

#### 阶段 1：让 MAC 证据真正可用（数据层，不改拓扑语义）

| # | 位置 | 改什么 |
| --- | --- | --- |
| 1.1 | `net/infrastructure/ssh_collectors.py:_template_network_data` | 新增 `_canonical_table_record()`：`destination_address → mac_address`、`destination_port → interface`（是 list 时**每个口一条记录**，那是环路证据不能丢）、`state → type`、`aging/expire → age`。这是唯一收口，四厂商四类项目一起受益 |
| 1.2 | `net/devices/network/observations.py` | `_MAC_KEYS` / `_INTERFACE_KEYS` 兼容旧记录里的 `destination_address` / `destination_port` |
| 1.3 | `net/devices/collection_profiles.py:TYPE_ALIASES` | 补 `access switch / core switch / distribution switch → switch`、`接入/核心/汇聚 → switch`、`poe交换机 → switch`、`边界网关/边界路由器 → router` |

验收：模拟四厂商 MAC 表回显 → `mac_locations()` 能读出全部四家的 MAC。

#### 阶段 2：后端判定（拓扑语义）

| # | 位置 | 改什么 |
| --- | --- | --- |
| 2.1 | `_site_hint` | 支持 `Computer`（读 `computer_name` / `ip_addresses`），让场地过滤对 PC 生效 |
| 2.2 | `_subnet_candidates` | 判据从 `network.overlaps()` 改成 `终端主机地址 in 主干网段`；打分只用主干网段前缀；同分不再用 UUID 决胜，返回不明确 |
| 2.3 | `_mac_parent` | 允许返回**多个**父（一台终端可能同时被多台设备学到），按「直连优先」排序；用物理链路排除上联口学到的上游设备 |
| 2.4 | `_orphan_parent` | 删除。没有证据 → `unplaced`，`parent_id = null` |
| 2.5 | `attach_endpoints` | 返回多条边；`parent_ids` 记录全部父；`child_count` 记到每个父；每条边带 `evidence` |
| 2.6 | 终端 `site` | 不再用父节点覆盖 |

#### 阶段 3：前端

| # | 位置 | 改什么 |
| --- | --- | --- |
| 3.1 | `topology.js:visibleTopology` | 新增 `kind='group'` 恒可见；无父终端进「未定位」组，不依赖 `expandedIds` |
| 3.2 | `topology.js:layoutEndpointLayers` | 分组来源从 `positionedBackbone` 扩到「主干 + group 虚拟父」；`parent_ids` 任一个被展开即可见 |
| 3.3 | `topology.js:layoutTopology` | 加 group 桶；`bounds.maxY` / `sites` 把未定位区算进去 |
| 3.4 | `app.js` | `toggleNode` / `nodeKindLabel` / `roleLabel` / `loadNodeDetails` / `drawerDetails` 支持 group 与 evidence |
| 3.5 | 模板 + CSS | group 卡片文案、`.topology-edge--unplaced`、`.topology-node.is-group`、`attachmentSourceLabel` 补 `unplaced` / `ambiguous` |

验收：`kind='group'` 的未定位分组能画出来、成员不丢；一个终端两条边时两条线都在、终端只摆一次；点边能看到「依据哪条 MAC / 哪个网段」。

#### 阶段 4：有线 / 无线区分（**依赖外部数据，当前不能做**）

要「有线连交换机 + 无线连 AP 两条线」，必须先有「这个 IP 是无线获取的」的证据。当前三条路都是空的：

| 证据源 | 现状 | 要做什么 |
| --- | --- | --- |
| `IpSubnet.purpose='wireless'` | 两库 **0 行** | 在「IP 管理」页登记无线业务网段（声明式，最快） |
| AC 的 `wireless_clients` | 采集项与 H3C 解析器**已有**，数据 **0 条** | 在巡检配置里给 AC 勾上，并确认设备可达 |
| PC 网卡名 | 只在 `ComputerLogFile.network_info`（MariaDB 165 条里 1 条有），快照里已丢弃 | 要做得改造快照流程，把网卡类型带进台账 |

没有上述任一数据时不猜：终端只按 MAC / 网段连一个父，`attachment_source` 如实标注。

### 9.4 阶段 1-3 的实现顺序与耦合

阶段 2 与阶段 3 强耦合（数据契约同时改），必须同一批提交——后端一旦把 `parent_id` 置空而前端不改，整批终端会从图上消失（实测：`layoutEndpointLayers` 只给「父在主干里」的终端布局，其余静默丢弃）。

阶段 1 独立，可以先做先验。

### 9.5 判定矩阵（必须逐条实现并测试）

优先级：**MAC 精准定位 > IP 段定位 > 未定位分组**。多父是通用能力（双网卡接两台交换机也要两条线）。

| # | MAC 证据 | IP 证据 | 期望结果 |
| --- | --- | --- | --- |
| 1 | 1 个 MAC，只有一台设备学到 | — | 1 条边，`mac_learned` |
| 2 | 1 个 MAC，多台设备都学到（级联穿透） | — | **仍 1 条边**，取最靠近终端的叶子设备 |
| 3 | 多个 MAC（双网卡） | — | **多条边**，按父去重（同一台交换机只留一条） |
| 4 | 无 | 1 个 IP 命中网段 | 1 条边，`inferred_subnet` |
| 5 | 无 | 多个 IP 命中不同网段 | 多条边，按父去重 |
| 6 | 1 个 MAC 已定位 | 另有 IP 落在 MAC 未覆盖的网段 | MAC 的边 + IP 补的边（去重） |
| 7 | 无 | 无 | `unplaced`，`parent_id=None` |
| 8 | MAC 在 AP 上学到 | — | 边指向 AP（无线接入） |

三个容易做错的点：

**级联穿透要排除（情况 2）**：一个终端只接一根线，但它上游每台交换机都会学到同一个 MAC。不能用「谁最后被巡检」当依据——那会把终端挂到核心交换机。要用物理链路算出树，判断候选设备之间谁是谁的祖先，A 是 B 的上游时只留 B。**同一个 MAC 只产生一条边。**

**双网卡是多个 MAC，不是多个 IP（情况 3）**：一个 MAC = 一块网卡 = 一根线。`mac_addresses` 是逗号拼接的要拆开逐个定位。这和「同一 MAC 被多台设备学到」是两件完全不同的事。

**IP 补边按父去重（情况 5/6）**：多个 IP 落在同一台交换机的不同网段仍然只有一条边。MAC 已精确定位的设备不要再用 IP 补一条指向别处的边，除非那个 IP 确实落在另一台设备服务的网段里——那才是真的第二根线。

### 9.6 证据字段

每条边都要能回答「凭什么连这条」：`{kind: 'mac'|'subnet'|'physical', mac, ip, network, interface, observed_at}`。情况 3 的两条边要能分别说明是哪块网卡（哪个 MAC）连的。抽屉里显示出来。

### 9.7 服务网段改从路由表推导（2026-12-07）

`_subnet_candidates` 用的主干网段原来只有设备管理地址（`device.ip`）。真实网络的管理 VLAN 与业务 VLAN 不重合，实测 557 个终端地址里 0 个落在任何设备的管理网段，网段推断全线落空。

现在的主来源是设备最近一次成功巡检的路由表（默认回看 7 天）里 `protocol` 归一为 `Direct` / `C` / `connected` 的直连路由：`destination`（思科/锐捷的 textfsm 拆成 `network` + `prefix_length`）就是这台设备有接口所在的网段；`/32` 与 `/128` 主机路由是设备自己的接口地址，要排除。

- `observations.served_networks()` 返回 `{设备 pk: {网段, ...}}`，解析不出直连网段的设备不出现（不塞空集合），单条坏记录只跳过那一条。
- `operations._build_topology()` 把 `served_networks` 和 `mac_locations` 一样当可选区域传入，失败降级为空 dict，不换整张图。
- `presentation._network_node` 的 `_networks` 优先用服务网段；没有路由表证据的设备退回管理地址网段，保持旧行为。
- `_subnet_hint` / `_site_hint` 仍只看管理地址：业务网段每换一个 VLAN 就换一个 IP 前两段，拿它当场地标签会把同一场地的设备拆开。
- `FUNCTION_SCOPES['switch']` 加 `routing_table`，二层接入交换机的空路由表按空表（`count=0`）处理，不是采集失败。

## 10. 现行识别流程（2.55 起）

§9 是终端判定矩阵；本节按执行顺序串起物理链路的采集、解析、落库和请求时成图。总览页只读已保存的结果，不会因为打开页面而触发采集。

### 10.1 触发与批次

- `lldp_neighbors` 是网络巡检项目。只有网络设备 target 且本次巡检的 `selected_items_snapshot` 包含它时，`execute_target` 才在采集前创建 `TopologyDiscoveryBatch`；`source_target` 一对一，重复开始返回已有批次。
- 设备连接类型默认 `auto`，该采集项的默认方法也是 `auto`，SNMP 与 SSH 都会进入采集计划并合并；显式指定 SNMP 或 SSH 时按指定协议。
- 采集结束后由 `_topology_payload` → `build_discovery_payload` 解析，再由 `complete_topology_batch` 落库。没有 `lldp_neighbors` 可解析结构时批次标 `failed`，其他不完整证据按 `partial` / `failed` 收尾；取消或租约失效标 `cancelled`。拓扑保存失败只把错误追加到普通巡检的 `collection_errors`，不丢巡检记录。

### 10.2 协议证据

- SNMP 只采 LLDP-MIB 的三组表：本地端口、邻居、远端管理地址，共 7 个 OID；三组全成功且无畸形记录才算 `complete`。
- SSH 按厂商执行 LLDP 命令，Cisco 模板额外执行 CDP；优先用模板记录，解析不出时再用有边界的原始回显兜底，产出 `ssh_lldp` / `ssh_cdp`。
- `merge_topology_results` 按接口和邻居的完整内容去重并合并协议；只有每份证据都 `complete`，合并结果才 `complete`，否则为 `partial` / `failed`。
- 普通巡检结果与拓扑批次是两套结果：普通巡检仍按原流程保存 `lldp_neighbors` 的解析结果和原始回显；拓扑链路另存于批次、接口、链路、观测四张表。

### 10.3 邻居解析与稳定键

- `known_devices` 只取 `Network_Device(id, ip, device_name)`；`known_interfaces` 取此前已落库的 `NetworkTopologyInterface(device, stable_key, name, mac_address)`。远端邻居必须能匹配到台账里的网络设备；未登记的设备不会被自动创建。
- 匹配顺序：chassis MAC 对照已知接口 MAC → 管理 IP 对照设备 IP → 远端系统名对照设备名。某一层出现多个候选记 `conflict`，全部落空记 `unresolved`；唯一命中设备为 `resolved`（置信度 0.75），远端端口名再唯一匹配到接口时为 0.90。没有匹配到接口时仍可为 `resolved`，只是 `remote_interface` 为空。
- 只有 `resolved` 链路参与场地、主干父子树和 AP 物理父边；`unresolved` / `conflict` 仍保留观测和证据，但不参与结构计算。
- 接口稳定键按 `ifindex` → MAC → 接口名 → 提示哈希的优先级生成；链路稳定键是两端身份（或未解析邻居身份）的 SHA-256。稳定键让重复发现命中同一行，也让两侧发现合并成同一条链路。

### 10.4 落库、双侧合并与陈旧

- 接口按 `(device, stable_key)` upsert；链路按 `stable_link_key` upsert；观测按 `(batch, evidence_sha256)` 去重。证据先脱敏，超过 64 KiB 存为带 `truncated / sha256 / bytes` 的信封。
- 第一次发现的一侧决定链路的 local/remote 方向；另一侧发现同一条链路时保留首次方向，把 `evidence_direction` 改成 `bidirectional`，刷新协议、解析状态、置信度和最后发现时间，不重复建边。
- 只有权威批次（拓扑 payload 完整且整次巡检成功）才推进链路陈旧：本设备本轮没看到的 current 链路 `missing_complete_batches += 1`，连续两个权威批次未看到才转 `stale`；重新观察到会恢复 `current`。失败、取消、部分采集不增加缺失次数。

### 10.5 请求时成图

- 总览通过 `operations._build_topology()` 读取物理链路，默认 `include_stale=True, limit=5000`；`topology/snapshot_cache.py` 缓存 topology 部分 15 秒。资产保存/删除会清缓存，发现结果最多等一个 TTL。
- 网络设备角色优先取台账 `network_role`，留空才按设备类型、名称和型号推断；AP 作为终端节点，不进入主干 tier。
- 场地按 resolved 物理链路的结构算：出口设备之间的直连先摘掉，剩下的连通分量即场地；只有一个设备的孤立分量才按名称前缀或 IP 网段提示归并。
- 主干父子树从每块场地中层级最靠近出口的设备开始 BFS；只有邻居的 tier 更大才建立父子，同层互联只保留物理边、不生成层级边；跨场地的 resolved 链路按 VPN 处理，不参与父子树。
- 每类资产默认最多画 80 个节点；链路端点强制保留，未画出的数量通过 `asset_truncation` 说明。
- 终端挂载规则见 §9，MAC 位置和服务网段来自普通巡检结果而不是拓扑批次。其中 AP 的父边由已解析物理链路产生，同样排除出口设备；AP 唯一上游是出口设备时不会生成父边，无其它证据则进入未定位。

操作侧的默认采集范围、节点状态、接口和权限口径见 [device-inspection.md](device-inspection.md) 的「物理拓扑发现」。
