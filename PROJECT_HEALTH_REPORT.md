# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-07（第九轮：2.55 复检 + 死代码专项） ｜ 版本 2.55 ｜ 基线提交 dbe58f9 ｜ 方式：只读审查 + 实跑

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：PostgreSQL 为主库（settings 默认值已改为 postgresql）；MariaDB/MySQL 与 SQLite 保持兼容
- 队列：自研 Worker + 租约；可选 Redis 承载页面缓存、拓扑快照、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版 + Bootstrap；node:test 与 Playwright
- 部署：waitress + 独立 Worker，unit 由 install.sh 现场生成

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 1,000 |
| Python | 704 文件 / 87,811 行（其中测试 278 文件） |
| JavaScript | 109 文件 / 16,397 行 |
| 数据库迁移 | 99 个 |
| 自定义 Django app | 14 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥；导出目录 0700、文件 0600。
- 配置：根 .env；.env.example 与代码读取集合双向核对一致（无缺项、无冗余项）。
- 依赖：paramiko 5.1.0、psycopg 3.3.6、multidict 6.9.1；smbprotocol 已移除（全仓零 import）。
- CI：4 档矩阵、覆盖率门禁、失败路径棘轮、依赖审计作业、Windows PowerShell 作业。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能完整，2402 个用例全绿；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | ruff F+B+SIM 全绿，死代码已清；31 个超 80 行函数与 8 条死 CSS 仍在 |
| 3 测试 | 4/5 | 2402 用例 + 覆盖率门禁 + 浏览器 + 失败路径棘轮（936/8896） |
| 4 安全 | 4/5 | 鉴权、密钥、限速、HTTPS、CVE 均处理；CSP 与 AI 私网为有记录的取舍 |
| 5 性能 | 4/5 | Worker 分批、拓扑缓存、trigram 索引；两字中文仍全表扫 |
| 6 可维护性/文档 | 4/5 | changelog 精确、模块边界清晰；requirements-dev.txt 无人引用、style.css 空壳 |
| 7 工程化 | 4/5 | 四档矩阵 + 覆盖率 + 棘轮 + 依赖审计；install.sh 仍装 MySQL 客户端头 |

综合：4.0 / 5。上一轮的 P3-01（向导只生成 MySQL 配置）与 P3-04（README 的 CI 表述）都已修；2.55 的死代码清理（模板 4、CSS 52、Python 55 行、JS 若干、smbprotocol）经独立扫描确认没有留下悬空引用。本轮结构审计另查出 2 处真实的层次反向依赖（P3-08、P3-09），与「两个 topology」的命名无关——命名只是读起来容易误会，依赖方向才是问题。应用之间的网状依赖（P3-10，149 条模块级边）记在 3.7，给了「先加守卫测试、再抽 common 层」的两段式方案，属于结构债而非当前缺陷。

### 1.6 本轮验证

| 检查 | 结果 |
| --- | --- |
| manage.py test | Ran 2402 / OK / skipped=12 / EXIT=0（839 秒） |
| ruff check . | All checks passed |
| manage.py check | System check identified no issues（默认库已切 PostgreSQL） |
| manage.py check --deploy | 4 条 HTTPS 默认关闭 warning |
| makemigrations --check | No changes detected |
| 失败路径棘轮 | 936/8896 = 10.5%，全部目录不低基线 |
| node --test（js / mjs / browser） | 187 / 89 / 17 全过 |

### 1.7 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务 |
| 压测与长稳 | 性能 | 只有空库 EXPLAIN 与维护者的 20000 行 trigram 实测 |
| .env 实际内容 | 安全 | 读取被规则拦截 |
| 动态类名判定 | 死代码审计 | CSS 类若由 JS 运行期拼接（BEM 修饰符、is-*）无法静态判定，已人工排除 |

## 二、2.55 落地核对

| 项 | 状态 | 复核 |
| --- | --- | --- |
| 死代码清理 | 已做 | 模板 4 个、CSS 52 条、Python 55 行、JS 若干、smbprotocol 依赖全删；独立扫描未发现悬空引用 |
| 拓扑重做（网段自动判定） | 已做 | topology/presentation.py 520 行改动，新增 test_served_networks / test_endpoint_mac_attachment |
| PC 采集间隔可配置 | 已做 | test_upload_interval 116 行 |
| 删除人员统计页 | 已做 | 测试改名 test_statistics.py → test_overview.py |
| 上轮 P3-01 向导只生成 MySQL | 已修 | configure() 现在写 DB_ENGINE=vendor |
| 上轮 P3-04 README CI 表述 | 已修 | 第 28 与 183 行都改成「CI 在 3.12 与 3.14 各跑一轮」 |

## 三、专项：死页面 / 死代码 / 死文件

### 3.1 判据

1. 路由：递归展开 Django urlpatterns，按「模板 {% url %} 引用 / Python reverse 引用 / JS 与 HTML 里的路径前缀 / 测试命中」四路判定；/api/ 与 admin 自动生成的路由排除。
2. 模板、JS、静态资源：全仓文本引用（含 include/extends/script src/import）。
3. Python：AST 收集全部顶层函数与类，按全仓 token 计数判定；再人工排除装饰器注册（admin.register、receiver）、settings 字符串加载（EXCEPTION_HANDLER、default_site）、INSTALLED_APPS 自动发现。
4. 配置：.env.example 与代码读取双向核对；settings 里自定义项的消费方核对。
5. 死链：docs 与 README 的本地链接逐一存在性检查。

### 3.2 死页面：0

路由全部有引用。扫描中出现的 184 条「无引用」全是 Django admin 自动生成的路由（changelist/add/change/delete/history），属于框架产物，不是本项目的页面。

### 3.3 死代码：8 条 CSS 规则

| 选择器 | 位置 |
| --- | --- |
| .topology-toolbar__link | static/app/css/operations-overview.css:562,573 |
| .metric-card__domain-status | static/app/css/foundation.css:675,685 |
| .interactive-list__aside | static/app/css/foundation.css:365,948（同一选择器定义两次） |
| .table-toolbar__actions | static/app/css/foundation.css:966 |
| .page-pagination__links | static/app/css/operations.css:1374 |
| .status-badge--info | static/app/css/operations.css:385 |
| .ai-chat__bubble__head | static/app/css/ai-chat.css:498 |
| .detail-value | static/app/css/foundation.css:873（与 .interactive-list__meta 同组，删这一条即可） |

Python 侧未发现死函数：此前疑似孤儿的 admin_site（settings 字符串加载）、_guard_event_state_scope（@receiver 注册）、index/api/exceptions（EXCEPTION_HANDLER）都确认在用。JS 模块、模板、静态资源均无零引用项，也没有「只被测试引用」的文件。

### 3.4 死文件：1 个确定、1 个已知

- requirements-dev.txt：全仓零引用（文档、CI、pre-commit 配置都没有提到它）。CI 是显式 pip install ruff/coverage，pre-commit 自带环境，所以这个文件目前没有任何入口。
- static/app/css/style.css：1 行注释的空壳，但被 base.html 用 link 引入，每页多一次请求；changelog 已记录「删除要同时改两个 base 模板与多处测试，成本高于收益」。属已知取舍，不算遗漏。

### 3.5 其他核对结果

- .env.example 与代码读取的变量集合完全一致，无未使用项、无未声明项。
- docs 与 README 的本地链接没有死链。
- fixtures（lldp_*.txt）、tests/agents/*.ps1、licenses 文本看起来「无引用」，实际由 glob 或打包脚本使用，非死文件。

### 3.6 层次依赖：2 处真实反向（附带发现）

规则：net/ 是领域层（models、迁移、采集器、服务），顶层 12 个目录是表现层（apps.py、views、templates）。表现层 import 领域层是对的，反过来不对。实测全仓只有 2 处违反：

| 位置 | 引用 | 后果 |
| --- | --- | --- |
| net/alerts/messages.py:33 | from assets.maintenance import TARGET_MODELS | assets/maintenance.py 是完整视图模块（django.forms、messages、Paginator、render、redirect、admin_required 全在），Worker 发告警的路径会把 HTTP 层拉进进程 |
| net/migrations/0081_network_role_for_topology.py:14 | from topology.presentation import network_role | 迁移不是自包含的，presentation 的口径一变，这条历史迁移在新库上的行为跟着变 |

其余方向都是对的：topology/views.py:12 与 topology/operations.py:14 import net.topology.read_model；12 个 app 全部 import net.*。名称重复（net/topology 与 topology/）不构成依赖问题，只是读起来容易误会，改名收益低，不建议动。

### 3.7 应用间依赖：两个 hub 撑着的网状（方案见第五节）

实测：**149 条模块级 app→app import、63 条函数内 import**（后者基本就是用来绕环的）。

| 角色 | 是什么 | 量 |
| --- | --- | --- |
| Hub A | index.common（22 模块）+ index.api（7）+ templatetags | 被 10 个 app 引用；index.common 被 75 个文件、172 处引用（access 22 次，table_query / table_registry / table_payload 各 13 次） |
| Hub B | assets 的 views / payloads / overview / maintenance / forms | 被 7 个 app、75 处引用（asset_detail_json 6 次、_asset_list_context 5 次、asset_table_payload 4 次） |
| 聚合点 | index/dashboard 直接 import 8 个 app 的 summary | index 顶层 import 10 个 app |

环的实例：index 顶层 import assets.views，assets 顶层 import index.common.access，包级上就是 index ↔ assets。现在能跑，只因为 index/__init__.py 是空的、环只经过 index.common 子模块；一旦有人写 from index import X，或往 index/__init__ 里放代码，启动即失败。

修复分两段：先止血，再搬家。

| 阶段 | 动作 | 成本 |
| --- | --- | --- |
| A（半天） | 把共享层写成规则：允许 app → index.common / index.api / net；禁止 app → app、index.common → app、net → app。用 tests/architecture/test_import_layers.py 固化，白名单就是当前 149 条边，只减不增 | 一个新测试文件 |
| B1 | index/common + index/api + templatetags → 顶层 common/（无模型 Django app，templatetags 才能被模板发现），172 处引用机械替换；index 只留 urls、dashboard、views、外壳模板 | 75 个文件、172 处，一次全量测试可验 |
| B2 | assets 的跨页面机器下沉：asset_list / _asset_list_context / asset_detail_json → common/asset_pages.py；asset_table_payload → common/payloads.py；overview 聚合 → common/overview.py；maintenance 的查询进 net、payload 进 common | 影响 7 个 app 的 75 处引用 |
| B3 | dashboard 聚合反转：各 app 在 apps.ready() 里注册 summary provider，index/dashboard 只遍历注册表 | 约 30 行 |

明确不做的：用函数内 import 消除环。现有 63 处就是这么来的，它只是把编译期错误推迟到运行期，环本身没消失。

验收指标：模块级 app→app 边 149 → ≤ 20；函数内 import 63 → ≤ 15；index 被依赖数 10 → 0；新增的 app→app import 让测试直接失败。

## 四、问题清单（10 条，全部 P3）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 代码质量 | 见 3.3 表 | 实测（全仓引用扫描） | 8 条 CSS 规则无人使用，其中 .interactive-list__aside 还重复定义两次 | 样式表噪声，改配色时容易误改死规则 | 删除这 7 条（含重复定义） | 扫描结果为空 |
| P3-02 | P3 | 可维护性 | requirements-dev.txt | 实测（全仓零引用） | 开发依赖清单没有任何入口引用；CI 与 pre-commit 都自带安装 | 新人不知道它是否存在有效的开发环境 | 在 README 或 docs 里写一句怎么用，或删除 | 文件被文档引用或不存在 |
| P3-03 | P3 | 性能/可维护性 | static/app/css/style.css；index/templates/common/base.html:13 | 代码 | 1 行注释的空壳样式表仍被 link 引入 | 每页一次空请求 | 删掉 link 与文件，同步改 tests/architecture/test_deployment.py 等固定断言 | 页面无该请求且测试通过 |
| P3-04 | P3 | 工程化 | deploy/linux/install.sh:60 | 代码 | 安装脚本仍装 default-libmysqlclient-dev / mariadb-connector-c-devel，而主库已是 PostgreSQL | PG-only 机器装无用开发包；迁移到 MySQL 时才需要 | 按后端选择安装包，或把 MySQL 头文件挪进 MySQL 部署说明 | PG 机器安装不装 MySQL 头文件 |
| P3-05 | P3 | 性能 | net/migrations/0095_text_search_trigram_indexes.py:25-27 | 代码 + 实测 | pg_trgm 的 trigram 至少 3 字符，两字中文仍走 Seq Scan | 两字中文筛选随数据量线性变慢 | 选型 pg_bigm 或全文检索 | 两字关键词用上索引 |
| P3-06 | P3 | 工程化 | ruff.toml:1-30 | 代码 | E4/E7/E501 未启用（E501 5614 处） | 长行与部分风格问题不被拦 | 若启用先定 line-length 再分批 | 规则可见且全量通过 |
| P3-07 | P3 | 代码质量 | 见 2.54 评审记录 | 实测（AST） | 31 个函数超过 80 行（评审后保留） | 其中 8 个分支密度不低 | 下一轮逐个评审 | 每个有结论 |
| P3-08 | P3 | 架构 | net/alerts/messages.py:33 | 代码 | 领域层 import 表现层模块 assets.maintenance（内含 forms、messages、Paginator、render、redirect、admin_required），Worker 发告警的路径因此加载 HTTP 层 | 分层被打破，Worker 启动与告警路径多加载视图依赖 | 把 KIND_TARGET_TYPES / TARGET_MODELS 下沉到 net/models 或 net/infrastructure，assets 侧反向 import | net/** 不再 import 顶层 app |
| P3-09 | P3 | 架构 | net/migrations/0081_network_role_for_topology.py:14 | 代码 | 迁移从 topology.presentation 取 network_role，不是自包含的 | presentation 的口径一变，历史迁移在新库上的行为跟着变 | 把该函数内联进迁移 | 迁移文件不 import 顶层 app |
| P3-10 | P3 | 架构 | index/common 与 assets / index/dashboard（见 3.7） | 实测（AST 依赖图） | 12 个 app 之间 149 条模块级 import、63 条函数内 import；index 被 10 个 app 依赖、assets 被 7 个依赖，环靠 index/__init__ 为空维持 | 加新页面时容易踩循环 import；错误会推迟到启动或运行期才暴露 | 先加分层守卫测试（白名单只减不增），再按 B1→B2→B3 抽 common 层 | 模块级 app→app 边 ≤ 20，函数内 import ≤ 15，新增反向 import 让测试失败 |

### 4.1 本轮处理结果（2.56，2026-12-08）

10 条 P3 逐条落地。结论分三类：**已修**、**判定为误判并更正报告自身**、**保留并写明理由**。

| ID | 结论 | 实际改动 |
| --- | --- | --- |
| P3-01 | 已修（6/7） | 删 6 条零引用规则（`.topology-toolbar__link`、`.metric-card__domain-status`、`.interactive-list__aside` 的两处重复定义、`.table-toolbar__actions`、`.page-pagination__links`、`.ai-chat__bubble__head`）。**`.status-badge--info` 不是死规则**：`assets/maintenance.py:35` 的 `PHASE_BADGES` 有 `"pending": "info"`，`maintenance_list.mjs:144` 会拼成 `status-badge--info`。报告只做了静态 grep，漏了动态拼接。 |
| P3-02 | 已修 | `requirements-dev.txt` 保留（开发依赖清单有价值），在 `README.md:262` 与 `docs/architecture.md:133` 各加一句怎么用，并与 CI 的安装清单对齐。 |
| P3-03 | 已修 | 删 `static/app/css/style.css` 与两处 `<link>`（`index/templates/common/base.html`、`templates/admin/base_site.html`），同步改 4 处固定断言。浏览器实测 13 个页面均无 `css/style.css` 请求。 |
| P3-04 | 已修 | `deploy/linux/install.sh` 的 MySQL 头文件改为按 `DB_ENGINE` 条件安装（`NEED_MYSQL_CLIENT`）；环境文件尚未生成时按默认 `postgresql` 处理，向导里真选了 mysql 再补装。apt 与 dnf 的包名分支都已覆盖。 |
| P3-05 | **误判，已更正** | 见下方 4.2。 |
| P3-06 | 已修（有取舍） | 启用 `E731` 并改完存量 14 处；`E402` 66 处误置的 import 移到顶部、1 处刻意的（`net/settings.py` 的 `connection_created` 注册）进 per-file-ignores；`line-length` 显式定为 120。**E701/E702/E501 刻意不启用**，数字与理由写进 `ruff.toml` 头注释：E7 的 228 处里 73 处集中在 `assets/collection_profiles.py` 的密集配置表，拆行会让配置表难以对照；E501 全仓 5698 处（=120 时 688），全量重排是纯格式 churn。 |
| P3-07 | 保留 | 31 个长函数是 2.54 评审后逐个确认保留的（顺直数据装载、单职责 context 组装），本次未动。这是**有结论的取舍**，不是遗漏；真要拆需要单独一轮，且拆完要重新验证行为。 |
| P3-08 | 已修 | `TARGET_MODELS` 从 `net/admin/alerts.py` 下沉到 `net/models/alerts.py` 并由 `net.models` re-export，`net/alerts/messages.py` 与 `assets/maintenance.py` 双向接线。`net/admin/alerts.py` 的旧定义已删除（否则两处会漂移）。`git grep 'from assets' -- net/` 现在为空，Worker 发告警不再加载 HTTP 层。 |
| P3-09 | 已修 | `net/migrations/0081_network_role_for_topology.py` 内联 `network_role`，现在只 import `re` 与 `django.db`。迁移不再依赖应用代码，历史行为可复现。 |
| P3-10 | 阶段 A 完成 | 新增 `tests/architecture/test_import_layers.py`：把当前 149 条模块级 app→app import（33 个方向）与 63 条函数内 import（23 个方向）固化成白名单，断言「实测 ≤ 白名单」，**只减不增**；另有 `index` 被依赖数的进度指标与一条自检用例（证明超限真的会红）。**阶段 B（抽 common 层）未做**——那是 75 个文件、172 处引用的机械替换，需要独立窗口。 |

### 4.2 报告自身的两处更正

**P3-05 是误判。** 报告与 `net/migrations/0095_text_search_trigram_indexes.py` 的 docstring 都写「pg_trgm 的 trigram 至少 3 个字符，两字中文仍走 Seq Scan，`show_trgm('交换')` 是空的」。实测：

```
show_trgm('研发') -> 3 trigrams ['0x8ef3e2', '0x295798', '0x3d87aa']
show_trgm('交换') -> 3 trigrams
SET enable_seqscan = off;
  LIKE '%研发%'   -> Bitmap Index Scan on net_people_name_trgm
  LIKE '%研发部%' -> Bitmap Index Scan on net_people_name_trgm
  LIKE '%研%'    -> Bitmap Index Scan on net_people_name_trgm
```

pg_trgm 对中文两字会生成 3 个 trigram（首尾 padding 也算一个），GIN 索引对两字甚至单字查询都可用。**索引一直是有效的，不需要换 pg_bigm**。已把迁移 docstring 改成实测结论（只改注释，索引定义未动）。先前「两字走 Seq Scan」的观察来自小表（7 行），PG 优化器对小表本来就会选全表扫，与索引能力无关。

**P3-10 的计数偏小。** 报告写「`index` 被 10 个 app 引用」，全量 AST 扫描实测是 **11**（11 个 app 都 import 了 `index.common`）。守卫测试按实测值 11 钉住。

### 4.3 本轮验证

| 项 | 结果 |
| --- | --- |
| PostgreSQL 全量 | `Ran 2415 tests` / `OK (skipped=12)` / EXIT=0 |
| MariaDB 全量 | `Ran 2415 tests` / `OK (skipped=12)` / EXIT=0 |
| ruff | `All checks passed!` |
| 失败路径棘轮 | 全部目录不低基线 |
| 无头浏览器（msedge） | 13 个页面全部 200，0 页面错误、0 资源 4xx；无 `css/style.css` 请求 |

页面覆盖：首页、人员·部门、PC、网络设备、服务器、弱电设备、告警·维护、AI 助手、任务·异常、巡检与分析记录、IP 管理、域控管理、网络拓扑。

## 五、分维度分析

### 5.1 功能性（4/5）

- 资产台账、采集与巡检、拓扑发现、域控与人员同步、门禁日志、告警、AI 问答、REST v1、导入导出齐全。
- 拓扑这轮重做：MAC 优先、网段兜底、未定位分组，新增两个契约测试文件。
- 本轮实测：2402 个 Python 用例、293 个 JS 用例、17 个浏览器用例全过。

### 5.2 代码质量（4/5）

- ruff F+B+SIM 全绿；死代码清理四路扫描后没有留下悬空引用。
- 层次方向基本正确：12 个 app 都 import net.*，net 侧只有 2 处反向（P3-08、P3-09）。
- 仍存在：8 条死 CSS（P3-01）、31 个超 80 行函数（P3-07）、2 处反向依赖（P3-08、P3-09）、app 之间 149 条模块级 import（P3-10）。

### 5.3 测试（4/5）

- 2402 用例、覆盖率门禁、失败路径棘轮 936/8896 = 10.5%。
- 新增：拓扑网段判定、PC 上传间隔、失败路径棘轮自测（test_failure_path_ratchet 70 行）、环境变量一致性。

### 5.4 安全（4/5）

- 鉴权默认拒绝、Fernet 加密、登录限速、AI 出口白名单、CSV 转义、安全头下发，均与上一轮一致。
- 取舍未变：CSP 允许内联、AI 网关允许私网。

### 5.5 性能（4/5）

- Worker 键集分页、拓扑快照缓存、trigram 索引都在。
- 边界：两字中文（P3-05）；本轮拓扑重做后未做新压测。

### 5.6 可维护性与文档（4/5）

- changelog 依旧是最强的部分：2.55 逐条写了删除理由与「删除后查询数从 31 降到 30」这种可验证的收益。
- 扣分点：requirements-dev.txt 无入口（P3-02）、style.css 空壳（P3-03）。

### 5.7 工程化（4/5）

- 四档矩阵、覆盖率门禁、棘轮、依赖审计、Windows 作业齐备。
- 扣分点：install.sh 仍按 MySQL 装头文件（P3-04）；ruff E 系列未启用（P3-06）。

## 六、建议

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A | 删 8 条死 CSS | 无 | 引用扫描为空 |
| B | requirements-dev.txt 二选一 | 定「留还是删」 | 文档引用存在或文件删除 |
| C | style.css 空壳收口 | 同步改 3 处固定断言 | 页面少一次请求、测试通过 |
| D | install.sh 按后端装包 | 需要一个 PG-only 发行版验证 | PG 机器不装 MySQL 头文件 |
| E | 两字中文检索选型 | 定 pg_bigm 或全文检索 | 两字关键词用上索引 |
| F | TARGET_MODELS 下沉到 net | 无 | net/** 不再 import 顶层 app，并加一条守护测试 |
| G | 迁移 0081 内联 network_role | 无 | 迁移不 import 应用代码 |
| H | 加分层守卫测试（路径 A） | 无 | 新增 app→app import 直接失败，白名单只减不增 |
| I | 抽 common 层（路径 B1） | 需要一次全量测试窗口 | index 不再被任何 app import |

## 七、附录

### 7.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| manage.py test | Ran 2402 / OK / skipped=12（839 秒） |
| ruff check . | All checks passed |
| manage.py check | no issues |
| manage.py check --deploy | 4 条（HTTPS 默认关闭） |
| makemigrations --check --dry-run | No changes detected |
| failure_path_ratchet.py | 936/8896 = 10.5%，EXIT=0 |
| node --test（js / mjs / browser） | 187 / 89 / 17 |
| 死代码扫描 | 死页面 0、死 CSS 7、死文件 1 |

### 7.2 未能覆盖的范围

1. 真实设备、AD、AI 端点未联调。
2. 压测与长稳未做。
3. .env 内容被安全规则拦截。
4. 动态拼接的类名（BEM 修饰符、is-*）无法静态判定，已人工排除。
5. PostgreSQL 档本机未复跑，只采信 CI 与维护者记录。

### 7.3 复现步骤

    # 全量测试
    .venv/Scripts/python.exe manage.py test --verbosity 1

    # 静态检查
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py check
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run
    .venv/Scripts/python.exe tests/architecture/failure_path_ratchet.py

    # 前端
    node --test "tests/frontend/**/*.test.js"
    node --test "tests/frontend/**/*.test.mjs"
    node --test "tests/browser/*.test.cjs"
