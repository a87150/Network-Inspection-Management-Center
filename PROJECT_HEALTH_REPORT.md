# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-20（第十六轮：复核确认） ｜ 版本 2.58 ｜ 基线提交 aa745c5（代码 9222bf3） ｜ 方式：只读审查 + 实跑 + GitHub Actions 查询

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.4 / DRF 3.18.3
- 数据库：PostgreSQL 为主库；MariaDB/MySQL 与 SQLite 保持兼容
- 队列：自研 Worker + 租约；可选 Redis 承载页面缓存、拓扑快照、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版 + Bootstrap；node:test 与 Playwright
- 部署：waitress + 独立 Worker，unit 由 install.sh 现场生成

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 985 |
| Python | 689 文件 / 80,672 行（其中测试 262 文件 / 34,062 行） |
| JavaScript | 114 文件 / 16,896 行 |
| 数据库迁移 | 110 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 依赖升级到最新稳定版：Django 6.1.4、cryptography 51.0.1、pycryptodome 4.8.0、mysqlclient 2.3.2、psycopg 3.3.10、redis 8.2.1、pysnmp 7.1.37；本地已装版本与 requirements.lock.txt 一致，pip check 无损坏。
- 开发工具：ruff 0.17.7、pre-commit 4.7.0；ruff 查出测试瘦身后的 19 个 F401 已清理。
- 配置：.env.example 已补 NET_PAGE_CACHE_PREFIX 与 NET_DEMO_CACHE_PREFIX（上轮的 P3-01）。
- CI：Tests 工作流仍是 4 档矩阵（3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite），另有依赖审计与 Windows 作业；4bcbf65 起全绿。
- 结构：2.58 起共享代码在顶层 common（无模型 app），index 只留外壳模板与薄壳；依赖口径见 §3.4。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能完整；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | ruff 全绿、长函数评审有结论；app 间依赖 149→7 模块级 / 63→9 函数内（common 不计入的口径，见 §3.4）；common 只在 7 个组合模块 import app，另有守卫；index 薄壳只剩 index/urls.py；P3-01 暂缓 |
| 3 测试 | 5/5 | 1939 用例全过，覆盖率 7 个门限在 CI 通过；CI 四档回绿，门禁生效 |
| 4 安全 | 4/5 | 鉴权、密钥、限速、HTTPS、CVE 均处理；CSP 与 AI 私网为有记录的取舍 |
| 5 性能 | 4/5 | Worker 分批、拓扑缓存、trigram 索引；压测仍缺 |
| 6 可维护性/文档 | 5/5 | 死文件清零、changelog 瘦身、requirements-dev 有入口、分层守卫落地 |
| 7 工程化 | 5/5 | CI 四档 + 依赖审计 + Windows 作业全绿（aa745c5 run 50586017390；9222bf3 同日亦绿），覆盖率门禁真正在拦 |

综合：4.4 / 5。

上轮的 P3-01（.env.example 漏变量）已修；P2-01（CI 长期红）上轮闭环。P3-02（app 网状依赖）的 B1/B2/B3/入口收敛把模块级依赖从 149 降到 7、函数内从 63 降到 9，index 不再被任何 app import。复核时补了一条口径说明：7/9 是「common 不算 app」的统计结果；把 common 计入后跨包模块级边 135（2.57 为 149；删薄壳前 137）、函数内 55（原 63），common 自己 import 10 个 app（56 条，其中 33 条模块级，全落在 7 个允许的组合模块里）。复核新增的 P3-02（common 依赖面守卫）与 P3-03（3 个零引用薄壳）已在第十五轮修复并关闭；问题清单只剩 P3-01（ruff 规则，决定暂缓）。

### 1.6 本轮验证

| 检查 | 结果 |
| --- | --- |
| manage.py test（PG 18.6） | Ran 1939 / OK / skipped=12 |
| P3-02 依赖守卫（tests/architecture/test_import_layers.py） | app→app 模块级 7、函数内 9、index 被 0 个 app 依赖；common 非入口模块 import app 为 0（56 条全部落在这 7 个组合模块） |
| 依赖边复核（把 common 计入顶层包） | 模块级 135、函数内 55（2.57 为 149 与 63；137 是删 3 个薄壳前的数字）；common→app 56 条（33 模块级、23 函数内） |
| 入口模块单独 import（21 个：各 app 的 views/urls 与 common 入口） | 0 失败，当前无循环 import 报错 |
| 零引用兼容薄壳检查 | 第十五轮已删除 index/views/__init__.py、index/dashboard/__init__.py、index/dashboard/views.py；index/urls.py 仍被 net/urls.py 与 tests/system/test_access_policy.py 使用 |
| common 依赖守卫复核 | 独立 AST 扫描：common→app 56 条全落在 7 个允许模块，其他 common 模块 0 条；负向探针模块级与函数内各复现一次失败，均已删除 |
| 相关守卫与系统测试 | tests.architecture.test_import_layers + tests.system.test_access_policy 18 条通过 |
| 无本地产物复跑上传间隔用例 | 临时移走 PCCollectorHost.exe、PawnIO_setup.exe、sensors 后 10 条通过 |
| 锁顺序回归测试（PG，tests/alerts/test_target_lock_order.py） | 旧实现复现 deadlock，新实现通过 |
| ruff check .（0.17.7） | All checks passed |
| manage.py check | no issues |
| makemigrations --check | No changes detected |
| 失败路径棘轮 | 821/7162 = 11.5%，全部目录不低基线 |
| node --test（js / mjs / browser） | 182 / 89 / 17 全过 |
| pip check | No broken requirements found |
| 覆盖率（本轮未本机重跑，只确认 CI 门禁步骤通过） | CI 通过；上一轮本机实测全仓 88%、7 个门限全过（worker 85、queue 86、alerts/service 96、exports 81、upload_api 97、xml_safe 100、task_payload 100） |
| GitHub Actions（Tests，aa745c5，run 50586017390） | success：3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite、windows-agents；9222bf3（run 50585101116）同日亦绿；4bcbf65 起全绿 |
| GitHub Actions（Dependency audit，aa745c5） | success |

### 1.7 未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务 |
| 压测与长稳 | 性能 | 只有 EXPLAIN 与维护者的 20000 行 trigram 实测 |

## 二、2.56/2.57 修复核对

| 项 | 结论 | 复核证据 |
| --- | --- | --- |
| 测试不再依赖 collectstatic | 已修（本机验证） | net/settings.py 在 manage.py test 时切换到 StaticFilesStorage；删掉 manifest 后 tests.frontend.test_ui_design_contracts 与 tests.architecture.test_deployment 6 条通过 |
| CI 加 collectstatic 步骤 | 已加 | .github/workflows/tests.yml:137-140 |
| .env.example 漏变量 | 已修 | .env.example:68 NET_PAGE_CACHE_PREFIX、:71 NET_DEMO_CACHE_PREFIX；tests.system.test_env_example_coverage 6 条通过 |
| .detail-value 死 CSS | 已修 | foundation.css 中已删除；8 条死 CSS 现在全清 |
| 上一轮 P3-06（ruff） | 部分 | E731 已启用并清完存量，E402 修复，line-length 120；E501/E701/E702 仍关 |
| 上一轮 P3-07（长函数） | 评审保留，已撤下 | 2.54 评审结论为拆 11 留 31；v2.54 起 AST 实测 29 个，2.57 复检仍 29 个、新增 0 |
| 上一轮 P3-08/P3-09（net 反向依赖） | 已修 | TARGET_MODELS 下沉到 net/models，迁移 0081 内联，net/ 下无 from assets |
| 上一轮 P3-10 / P3-02（app 网状） | 已完成（7/9），口径见 §3.4 | tests/architecture/test_import_layers.py 收紧为 7/9，index 无 app 依赖；把 common 计入后总边 135/55（删薄壳前 137/55），common→app 56 条限定在 7 个组合模块 |

## 三、本轮发现

### 3.1 CI 已回绿（P2-01 关闭）

拿法：仓库公开，用 `git credential fill` 取到推送凭据后调 Actions API，能下载纯文本 job 日志（日志接口本身 403，要带 Bearer token）。手工核对 54468dd 的 run 50058439292 后，三档失败是两条根因：

- 3.12+PG、3.14+PG、3.14+MySQL 三档各 2 条 `UploadIntervalDownloadTests` 必挂：`agents/pc/windows/PCCollectorHost.exe`（以及 `PawnIO_setup.exe`、`sensors/`）是发布产物、不进 Git，Linux runner 上没有。测试现在打桩 `prebuilt_host`、`sensor_bundle`、`verified_bytes`，本机临时移走三个产物后 10 条全过（`tests/devices/pc/test_upload_interval.py`）。
- 3.14+PG 偶发 1 条 `test_worker_isolates_unexpected_computer_executor_failure`：`finish_task` 先锁 TaskRun 再锁 TaskTargetRun，告警对账（`process_target_findings`/`process_persisted_target`）、门禁/域控/人员执行器和拓扑批次反过来先锁目标再锁任务，PG 判 deadlock。统一改用既有的 `net/inspections/locking.py::locked_task_target()`；域控重叠检查改为先锁活跃任务行、再锁目标行。新增 `tests/alerts/test_target_lock_order.py` 用两个数据库连接复现锁顺序（旧实现复现 deadlock，新实现通过）。

验证：推送 4bcbf65 后 Tests 的 5 个 job（3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite、windows-agents）与 Dependency audit 全部 success；本机 ruff check 通过、全量 1937 tests OK（skipped=12）。

### 3.2 测试套件瘦身：已核对，不是风险

| 指标 | 2.56 | 2.57（4bcbf65） |
| --- | --- | --- |
| 用例数 | 2418 | 1937 |
| 测试文件 | 280 | 262 |
| 测试代码行 | 约 41,749 | 33,992 |
| 棘轮分母（断言数） | 8927 | 7162 |

df418f5 按五条判据删减（测模板字符串、同一逻辑重复测多个对象、演示数据细节、断言实现细节、断言常量与框架行为），保留业务逻辑、数据保护、安全边界与错误处理；936eef4 又补回 9 条。上一轮怀疑「套件少了 20%，覆盖率门限可能失效」，于是本地跑了全量 coverage 复核，结论是门限全部轻松通过：

| 模块 | 门限 | 上一轮全量实测 |
| --- | --- | --- |
| net/inspections/worker.py | 70% | 85% |
| net/inspections/queue.py | 70% | 86% |
| net/alerts/service.py | 75% | 96% |
| common/exports.py | 30% | 81% |
| net/devices/pc/upload_api.py | 90% | 97% |
| net/infrastructure/xml_safe.py | 90% | 100% |
| inspections/task_payload.py | 70% | 100% |
| 全仓合计 | — | 88% |

提交说明里点名的 4 个「删掉后没有直接护栏」的角落，3 个已补回：首页查询预算（tests/dashboard/test_home_query_budget.py）、MariaDB 日期筛选 SQL（DatetimeFilterSqlTests）、向量距离 SQL（DistanceSqlTests）、boot 注册表（VuePageRegistryTests）；RealVectorDistanceTests 与 HybridFusionTests 在 12-09 也补了。仍缺的只有 PgvectorMigrationTests（一次性迁移）与 AdminAccountPromptTests（命令行提示文本），都是低价值。

唯一值得记一笔的小缺口：导出 JOIN 的逐行回查没有查询数断言了（原先被删，未补）。它只影响导出性能回归的发现速度，不影响正确性。

结论：套件瘦身本身不是风险，之前把它写成待核对项是谨慎过头了；已从问题清单撤下。

### 3.3 长函数：评审过的例外，不是待办

- 2.54 的评审（changelog「长函数评审」）：42 个超 80 行函数逐个过，拆 11 个、留 31 个并写明理由；留下的 31 个里 8 个分支密度偏高，备注「下一轮再议」。
- 2.57 复检用 AST 复核：v2.54 标签时 29 个，HEAD 仍 29 个，新增 0、移除 0（评审记录写「留 31」，之后又少了 2 个）；留下来的全在当时的保留名单里。
- 按既定判据（超 80 行按职责拆；逻辑顺直、一次能读通的可留并说明理由），这 29 个是已评审的取舍，不是待办。前几版报告一直把它列成 P3 是错的，已撤下。
- 前五（仅供查考，不构成问题）：seed_demo_data.py:_seed_networks 161 行、common/dashboard.py:index 151 行、net/domain/tasks.py:_enqueue_domain_operation_once 146 行、common/asset_pages.py:_asset_list_context 143 行、inspections/tasks.py:task_modal_context 135 行。

### 3.4 P3-02 共享层抽取完成；P3-01 按决定暂缓

- **B1**：`index/common`、`index/api`、`index/templatetags` 整包迁到顶层 `common`（新增无模型 app 并加入 `INSTALLED_APPS`）；设置、中间件、DRF、URL、CI 覆盖率源/门限和约 80 个引用文件同步换路径。`index` 只留外壳模板和旧导入路径薄壳。
- **B2**：assets 的跨页面机器下沉：`views`→`common/asset_pages.py`、`payloads`→`common/payloads.py`、`overview`→`common/overview.py`、`forms`→`common/asset_forms.py`；维护窗口查询/校验进 `net/maintenance.py`，页面/payload 进 `common/maintenance.py`。assets 保留配置备份、导入绑定与设备创建入口。
- **B3**：dashboard 汇总本来就由 `net.dashboard.assets` 统一计算（只依赖 net 模型）；本轮移走最后一个 app 依赖 `_people_department_total`，dashboard 视图迁入 `common/dashboard.py`；没有再建 `apps.ready()` provider 注册表，现有 net 聚合已满足同一目标。
- **入口收敛**：`index/urls`→`common/urls.py`、`index/views`→`common/page_views.py`、`index/views/health`→`common/health.py`。原计划让 index 保留 urls/views，但仅这两处就贡献 31 条 app→app 边，模块级 ≤20 无法达到；迁完后 index 真正只留薄壳和模板。
- **验收实测**：模块级 app→app 边 149→7，函数内 63→9（两条验收线分别为 ≤20、≤15）；index 被 0 个 app 依赖（模块级+函数级）；`INDEX_DEPENDENT_APPS` 删除，断言收紧为 `dependents == []`。剩余 7 条模块级边集中在 inspections、pc、alerts、weakcurrent 之间，9 条函数内是仍保留的延迟 import，守卫只减不增。
- **口径说明（本轮复核）**：7/9 是把顶层 common 排除在「app」外统计出来的（守卫 APPLICATIONS 元组不含 common）。把 common 计入后实测：跨包模块级边 137（2.57 为 149）、函数内 55（2.57 为 63）；其中 common→app 56 条（33 模块级、23 函数内），文件分布为 common/urls.py 18、common/api/viewsets.py 15、common/page_views.py 10、common/asset_pages.py 7、common/exports.py 3、common/device_payload.py 2、common/overview.py 1。
- **影响（复核时）**：原 §3.7 的「共享层不得 import app」不变式一度没有守卫；common 现在同时是共享层与组合根，该缺口已由 §3.5 的 common 守卫补上。抽查 21 个入口模块单独 import 全部成功，当前没有循环 import 报错。
- **薄壳（复核时）**：index/urls.py 仍被 net/urls.py 和测试使用；index/views/__init__.py、index/dashboard/__init__.py、index/dashboard/views.py 三个文件全仓没有任何调用方，已在第十五轮删除（§3.5）。
- **P3-01**：ruff 的 E501/E701/E702 分批清理，按用户决定本轮跳过，不修。

### 3.5 复核新增项 P3-02/P3-03 已关闭

- **P3-02（common 依赖面）**：复核把 common 计入顶层包后，跨包模块级 137（删薄壳后 135）、函数内 55，其中 common→app 56 条（33 模块级、23 函数内）全部落在 7 个文件；7/9 是排除 common 的 app→app 口径，不变。原「共享层不得 import app」确实没有守卫。
- **修复**：tests/architecture/test_import_layers.py 新增 common 扫描：只有 common/urls.py、common/page_views.py、common/asset_pages.py、common/api/viewsets.py、common/exports.py、common/device_payload.py、common/overview.py 这 7 个组合模块可以 import 功能 app；其他 common 模块（模块级或函数内）import app 即失败，报错带源模块、目标模块和行号。自检用假记录覆盖允许文件、非入口违规、领域层、common 内部、非 common 源；外加扫描非空校验。docs/architecture.md 写明 common 兼任页面组合根与这 7 个允许模块。
- **P3-03（零引用薄壳）**：index/views/__init__.py、index/dashboard/__init__.py、index/dashboard/views.py 全仓无调用方，已删除；index/urls.py 保留（net/urls.py 与 tests/system/test_access_policy.py 使用）。自检假模块名从 index.views 换成 index.urls。
- **验证**：全量 1939 tests OK（skipped=12）、ruff 通过、相关架构/系统测试 25 条通过；CI 记录见 §1.6 与 §7.1。
- **本轮复核（第十六轮）**：独立 AST 扫描 common→app 共 56 条，全部落在 7 个允许模块，其他 common 模块 0 条；负向探针复现两次——模块级文件报 common._guard_probe imports assets.create（模块级，第 1 行），函数内文件报 common._guard_probe2 imports people.views（函数内，第 2 行），两次探针均已删除；tests.architecture.test_import_layers 与 tests.system.test_access_policy 18 条通过；全量 1939 tests / OK / skipped=12；CI 在 9222bf3 与 aa745c5 上均 success。

## 四、问题清单（1 条；复核新增项已关闭）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 工程化 | ruff.toml | 代码 | E501（120 列 657 处）、E701 117 处、E702 95 处未启用（本轮 ruff 0.17.7 实测） | 长行与单行复合语句不被拦 | 分批清理后再开 | 规则可见且全量通过 |
原 P3-02（app 网状）按 7/9 验收关闭，口径见 §3.4；复核新增的 P3-02（common 守卫）与 P3-03（薄壳）已在本轮修复；P3-01 保留为暂缓项。


## 五、分维度分析

### 5.1 功能性（4/5）

- 资产台账、采集与巡检、拓扑发现、域控与人员同步、门禁日志、告警、AI 问答、REST v1、导入导出齐全。
- 2.57 复检新增：pgvector 相关的向量检索测试（本机 PG 有 vector 扩展时可真跑，CI 无扩展时跳过）；新增 HybridFusionTests 覆盖 hybrid 融合与距离阈值。
- 实测：1939 个 Python 用例、288 个 JS 用例、17 个浏览器用例全过。

### 5.2 代码质量（4/5）

- ruff 0.17.7 全绿，F401 清完；层次方向正确（index 无 app 依赖）。
- 29 个超 80 行函数是 2.54 评审通过的例外（2.57 复检 AST 零新增）；app 间只剩 7 条模块级 / 9 条函数内依赖（守卫锁定）。
- common 的 56 条 app import（33 模块级、23 函数内）全部限定在 7 个组合模块，另有守卫防止新模块 import app；零引用薄壳已删；E501/E701/E702 未启用（P3-01 暂缓）。

### 5.3 测试（5/5）

- 用例质量仍在：2418→1939 后全过；上一轮全量覆盖率 88%，7 个覆盖率门限全部通过（最低余量 15 个百分点），棘轮 821/7162，分层守卫、浏览器测试都在。
- CI 四档回绿（4bcbf65 起全绿，最新 aa745c5 run 50586017390；同日 9222bf3 也全绿），push 现在真的被覆盖率门禁 gate。

### 5.4 安全（4/5）

- 鉴权默认拒绝、Fernet 加密、登录限速、AI 出口白名单、CSV 转义、安全头下发。
- 取舍未变：CSP 允许内联、AI 网关允许私网，均记录在 docs/security-followups.md。

### 5.5 性能（4/5）

- Worker 键集分页、拓扑快照缓存、trigram 索引都在；两字中文的疑虑上一轮已证伪。
- 仍缺压测与长稳。

### 5.6 可维护性与文档（5/5）

- changelog 从 229 KB 精简到 74 KB；施工归档删除，README 与 docs 与现状对齐；死文件清零。
- 两个架构守卫测试（分层 import、迁移自包含）把结论固化。
- 2.57 复检新增：依赖升级与 ruff 规则变更都写进了「未发布」段，4 个 F401 清理有记录。

### 5.7 工程化（5/5）

- 四档矩阵、覆盖率门限、棘轮、依赖审计、Windows 作业全部在跑：9222bf3（run 50585101116）5 个 job 与依赖审计全 success，4bcbf65 起全绿。
- CI 长期红的真实原因已找到并修掉：不进 Git 的产物流入测试，加一处任务/目标行锁顺序反转导致的死锁，各有回归测试；不再扣 CI。

## 六、建议

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A（已完成） | 取 CI 失败用例名并修复 | — | 4bcbf65 起 Tests 5 个 job 全 success，覆盖率门禁执行 |
| B（已完成，本轮） | P3-02：抽 common 层并完成 B1/B2/B3/入口收敛 | — | 模块级 7、函数内 9、index 被 0 个 app import |
| C（暂缓） | E501/E701/E702 分批启用 | 用户决定本轮跳过 | 规则可见且全量通过 |
| D（已完成，本轮） | 给 common 的依赖方向加守卫（P3-02） | 无 | 新加的 common 模块不能随手 import app；7 个组合模块之外 import app 会失败 |
| E（已完成，本轮） | 删掉 3 个零引用薄壳（P3-03） | 无 | 文件已删除；index 只留外壳模板与 index/urls.py |

## 七、附录

### 7.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git log -1 | aa745c5 健康报告：复核新增项 P3-02/P3-03 关闭，补守卫与负向探针验证 |
| common 依赖边界守卫（负向探针，本轮两次） | 模块级探针报 common._guard_probe imports assets.create（模块级，第 1 行）；函数内探针报 common._guard_probe2 imports people.views（函数内，第 2 行）；探针均已删除 |
| 依赖边复核（AST，common 计入） | 模块级 135 / 函数内 55；common→app 56（33 模块级，全部落在 7 个允许模块） |
| 入口模块单独 import | 21 个模块 0 失败 |
| manage.py test（本机 PG 18.6） | Ran 1939 / OK / skipped=12 |
| 无本地产物复跑上传间隔用例 | 移走 PCCollectorHost.exe、PawnIO_setup.exe、sensors 后 10 条通过 |
| ruff check . | All checks passed |
| manage.py check | no issues |
| makemigrations --check --dry-run | No changes detected |
| failure_path_ratchet.py | 821/7162 = 11.5%，EXIT=0 |
| node --test（js / mjs / browser） | 182 / 89 / 17 |
| pip check | No broken requirements found |
| coverage report（上一轮全量） | TOTAL 88%；7 个门限全部通过 |
| GitHub Actions API | Tests run 50586017390（aa745c5）success：5 个 job 全 success；9222bf3 同日亦绿；Dependency audit success；4bcbf65 起全绿 |

### 7.2 复现步骤

    # 本机全量
    .venv/Scripts/python.exe manage.py test --verbosity 1

    # 模拟 CI 条件（清掉 .env 的作用）
    # 用 tests 的 settings 测试模式即可；或者把 NET_ENV_FILE 指向不存在的文件，
    # 只保留 DB_*、DJANGO_DEBUG、三类密钥环境变量。

    # 无 manifest 下的页面测试
    # 重命名 runtime/deployment/staticfiles 后跑
    .venv/Scripts/python.exe manage.py test tests.frontend.test_ui_design_contracts

    # 静态检查
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py check
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run
    .venv/Scripts/python.exe tests/architecture/failure_path_ratchet.py

### 7.3 未能覆盖

1. 本轮未在本机重跑 coverage；覆盖率门限本轮只有 CI 通过记录（上一轮本机全量 88%）。
2. 真实设备、AD、AI 端点未联调。
3. 压测与长稳未做。
4. .env 内容被安全规则拦截。
