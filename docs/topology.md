# 拓扑：数据流、判定规则与已知缺陷

面向要改拓扑代码的人。先说清楚现在的数据从哪来、按什么规则连边、以及为什么某些连接是错的。

## 1. 数据流

```
资产台账 (Network_Device / Computer / Server / WeakCurrentDevice)
   │
   ├── 物理链路  net/topology/read_model.py  ←  LLDP/CDP 采集结果 (NetworkTopologyLink)
   │             端点只能是 Network_Device
   ├── MAC 位置  net/devices/network/observations.py:mac_locations()
   │             从最近 7 天成功巡检的 details 里取 mac 表，当前实际返回 0 条
   └── IP        device.ip（单个管理地址）/ computer.ip_addresses（自由文本，可多个）
                ↓
        topology/presentation.py:build_enterprise_topology()
                ↓
        attach_endpoints()  —— 四级回退决定每个终端挂谁下面
                ↓
        /operations/overview/data/  → 前端拓扑图
```

## 2. 终端挂载的四级回退

`attach_endpoints()` 按顺序尝试，第一个给出父节点的就采用，并把来源写进边的 `attachment_source`：

| 顺序 | 函数 | 来源值 | 适用对象 | 现状 |
| --- | --- | --- | --- | --- |
| 1 | `_physical_parent` | `physical_discovered` | **仅 access_point** | LLDP 只能发现设备间链路，PC/服务器走不到这一级 |
| 2 | `_mac_parent` | `mac_learned` | 全部终端 | 数据源当前为空（见 §4） |
| 3 | `_subnet_parent` | `inferred_subnet` | 全部终端 | 比较的是管理 IP 段，真实网络里几乎不命中 |
| 4 | `_orphan_parent` | `orphan` | 全部终端 | **按 `tier` 最小兜底 = 路由器/防火墙** |

## 3. 缺陷一：终端直接连在路由器上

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

挂完父节点后还会用父节点的 `site` 覆盖终端自己的 `site`（`presentation.py:623-629`）。结果 101 个终端节点全部显示「演示」场地，包括真实的麓谷/新长海 PC——界面上看起来「有场地」，把判断错误藏起来了。

## 4. 缺陷二：多 IP 终端怎么判断连接

### 现在的做法

`address_networks()` 把 `computer.ip_addresses` 按逗号分号空格切开，每个地址转成网段（没写掩码就按 /24），放进 set 再排序。然后 `_subnet_candidates()` 拿终端的**每一个**网段去和主干节点的网段求 `overlaps`，任一个命中就算候选，取重叠前缀最长的。

### 三个问题

**没有主 IP 概念。** 台账里 `10.8.0.9/16, 192.168.1.5/24`（VPN + 有线）还是反过来写，得到的网段集合完全一样，没有「哪个是当前在用的」语义。

**`overlaps` 不等于地址在网段内。** `ip_interface('10.200.1.5/8').network` 是 `10.0.0.0/8`，它与 `10.8.0.0/16` 重叠，于是这台 PC 会被挂到 `10.8.0.0/16` 的交换机上——但它的地址根本不在那台交换机的 /16 里。正确判据是 `ip in network`，不是 `overlaps`。

**同分时由 UUID 决定。** 候选按 `(重叠前缀, 角色优先级, tier, id)` 排序，前几项相同时最终由节点 UUID 字符串决胜。同一管理段里并列的设备数量很可观（实测 10.4.0.0/24 有 17 台、10.2.0.0/24 有 15 台），任何落进这些段的次要 IP 都会静默挂到 UUID 最小的那台，主 IP 所在 VLAN 完全不参与决定。

### 当前数据里实际发生了什么

914 台 PC 中 269 台有多个 IP（253 台两个、16 台三个以上），但**没有一台因为次要 IP 挂错**——因为真实终端的 /24 与所有设备的管理 /24 交集为空，网段推断 0 命中，它们全是 orphan。也就是说「多 IP 判断」目前根本没生效过；现在看到的连接是缺陷一的结果。

### 台账数据本身的脏度

| 情况 | 台数 |
| --- | --- |
| 完全没有 IP | 642 |
| 2 个 IP | 253 |
| 3 个及以上 | 16 |
| 含 169.254.x APIPA | 49 |
| 含 192.168.x | 63 |
| 分隔符混用（逗号/分号） | 268 / 1 |

## 5. 缺陷三：证据链本身是空的

四级回退之所以全断，根子在数据：

| 证据 | 现状 |
| --- | --- |
| LLDP | 只有 10 条真链路（`snmp_lldp`）；MariaDB 另有 62 条是 `inferred_from_inventory`（台账推断，不是采集），且无 observation/batch 背书 |
| MAC 表 | **0 条**。17 条巡检的 details 里只有 cpu/memory/config_info/interface_status/issue_findings，没有一条含 `mac_table` 或 `arp_table`——采集器根本没采 |
| 巡检时间窗 | 7 天。MariaDB 最新成功巡检在 8 天前，窗口内 0 条 |
| 服务网段 | 台账没有这个字段。`IpSubnet` 模型（有 `purpose` 管理/办公/服务器、`gateway`、`vlan`）已经存在，但拓扑代码一次都没用过 |

## 6. 修复方案

分三阶段。阶段一不依赖新数据，改的是判断语义；阶段二补数据；阶段三是呈现。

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
| 3.1 | 前端 `topology.js` | 增加「未定位」分组。注意 `layoutEndpointLayers` 目前只给「父在主干里」的终端布局，`parent_id=None` 的终端会**直接不画**——必须同时改前端，否则节点静默消失 |
| 3.2 | 边 | 记录判定依据（哪条 IP、哪个 MAC、哪个接口），抽屉里显示，而不是只写「未知」 |

## 7. 需要拍板的三个设计选择

这三个不定，改完还是会「一堆问题」，因为它们是语义分歧不是 bug。

**决策 1：没有证据的终端怎么画？**

- A：挂到同场地接入层（图完整，但那根线是猜的，可能误导）
- B：单独「未定位」分组（诚实，但图会散，需要前端改动）
- C：挂到接入层但用明显的虚线 + 标注「推断」

**决策 2：多 IP 终端以哪个为准？**

- A：模型加 `primary_ip` 字段（唯一正解，但要改模型 + 迁移 + 导入导出 + 页面）
- B：定义确定性排序规则（MAC 证据优先 → 排除 APIPA/链路本地 → 前缀更长 → 私网优先 → 台账顺序），并用「所有 IP 指向同一父节点才认」兜底
- C：保持现状（全部当候选）但记录命中证据，让 UI 能解释

**决策 3：主干设备的「服务网段」从哪来？**

- A：用已有的 `IpSubnet` 模型（`purpose != management`），让台账维护「这个网段在哪个交换机的 VLAN 上」——需要人维护，但这是唯一有据的静态来源
- B：只靠 MAC/ARP 证据（准确，但依赖阶段二采集落地）
- C：两者结合：`IpSubnet` 提供候选，MAC/ARP 提供确认

## 8. 与已发版行为的关系

- 附录 `#7` 的演示数据是「平网」（PC 与接入交换机同 /24），所以 demo 里网段推断看起来能用；真实企业网管理 VLAN 与数据 VLAN 不同，推断直接落空——这是为什么同一套代码在 demo 正常、在现场全是 orphan。
- 改 `_orphan_parent` 会改变 demo 图面（8 个 orphan 不再挂路由器），需要同步改前端「未定位」分组，否则节点消失。
- `tests/dashboard/test_operations_overview.py::test_endpoint_attachment_prefers_access_and_is_stable` 与 `test_invalid_endpoint_address_falls_back_to_orphan_attachment` 依赖当前行为，改的时候要一起更新。