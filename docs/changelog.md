## 2.59（2026-12-26）

### 文档：清理 2.58 共享层迁移残留与采集方式口径

- README 与 `docs/architecture-rest-vue.md` 纠正共享层迁移后的旧描述：共享表现层在 `common/`，`index/` 只保留外壳模板、`urls.py`、`apps.py` 与兼容入口；原 `index/views/`、`index/dashboard/views.py` 已删除。
- `docs/device-inspection.md` 与 README 按表单实际标签统一称“Windows 采集方式”，并区分 Linux 固定 SSH 与 Windows 的 Agent / SSH 两种采集方式；`docs/topology.md` 换掉已不存在的测试引用，改正双侧发现会刷新协议、解析状态、置信度与最后发现时间的描述。
- 仅文档调整，不改运行行为。

### 新增：Windows 服务器支持 SSH 主动采集

Windows 服务器在保留原有 Agent（HTTP 拉取）的同时，新增 SSH 主动采集。服务器表单新增“Windows 采集方式”，可在 Agent 与 SSH 之间切换；Linux 固定 SSH。存量数据与导入路径保持一致：迁移把已有 Linux 服务器回填为 SSH，Windows 仍默认 Agent。

- **模型与任务**：`Server.connection_type` 取值为 `http_agent` / `ssh`，默认 `http_agent`；迁移 `0097_server_connection_type` 增加字段并回填 Linux。任务入队快照、连接配置变更拦截、台账创建接口都纳入连接方式；任务执行期间改连接方式会要求重新执行。
- **表单与前端**：服务器弹窗按“Windows 采集方式”显示 SSH 或 Agent 字段，Linux 只显示 SSH，SSH 端口/账号/密码只渲染一份；旧页面编辑不带新字段时保留原连接方式，切换方式不清空另一套已保存配置。Agent 的令牌明文 HTTP 校验只对 Agent 生效，Windows SSH 不再需要令牌。
- **执行分流**：Linux 始终走现有 SSH；Windows Agent 仍走原 HTTP 拉取；Windows SSH 走新采集器，缺少账号密码时明确失败。两种 Windows 方式共用 `net/infrastructure/windows_collection.py` 的字段校验、部分成功口径和脱敏逻辑，避免证据规则分叉。
- **Windows SSH 采集器**：新增 `net/infrastructure/windows_ssh.py`（`net/devices/server/windows_ssh.py` 负责导出）。复用现有 Paramiko 主机密钥策略和连接入口，通过 stdin 执行一次性 PowerShell 脚本，结果以 base64 UTF-8 JSON 返回；只采集所选项目，字段错误写入 `collection_errors`，退出码、stderr、无效输出和 SSH 异常均转为受控失败并脱敏密码。
- **台账与配置入口**：清单导入/导出和模板新增“连接方式”，模板同时给出 Linux SSH、Windows Agent、Windows SSH 三行示例；导入时 Linux 只接受 `ssh`，Windows 未填写保持 Agent 默认。服务器表格新增可筛选、可导出的“连接方式”列，后台列表、总览统计、巡检设置文案和演示数据同步；模板仍按 Linux/Windows 匹配，不按连接方式拆分。
- **文档**：README、`docs/device-inspection.md`、`docs/architecture.md` 与 Windows Agent README 补充连接方式、OpenSSH 前提、权限与字段口径。

验证：实现阶段相关回归 1070 条通过（`tests.devices`、`tests.inspections`、`tests.frontend`、`tests.common`、`tests.dashboard`、`tests.system.test_application`、`tests.system.test_access_policy`、演示数据与文档引用；跳过 10 条既有用例），随后焦点用例 24 条在全新测试库通过；发布前全量 `manage.py test --noinput` Ran 1959 / OK (skipped=12)。`node --test tests/frontend/conditional_fields.test.js` 8 条通过；`manage.py check`、`makemigrations --check --dry-run`、`ruff check .` 通过。另在本机 Windows PowerShell 5.1 实际执行脚本并用共用校验器校验，采集结果为 `success`。

### 修复：AP 物理父边也排除出口设备

`topology/presentation.py` 的 `_physical_parent()` 原本只判断 AP 角色并遍历已解析链路，没有套用出口设备排除；上一轮核对拓扑文档时发现这一差异，当时只按实际行为记录并作为待确认口径。现在统一为出口设备不作为任何终端的父节点：AP 直连出口时跳过该链路，继续找下一个已解析物理父边；找不到且没有其它证据就按 `unplaced`。

- 新增测试：AP 唯一上游是路由器时不生成父边；同时连路由器和接入交换机时跳过路由器、选接入交换机。
- 同步删除 `docs/device-inspection.md`、`docs/topology.md` 中的 AP 例外表述，文档与实现统一。

验证：`ruff check .` All checks passed；相关测试（拓扑、总览快照、文档引用）115 条通过。

### 复核修复：common 组合根守卫与 3 个零引用薄壳清理

2.58 复核时发现，7/9 的统计不含 common；把 common 算进去后跨包模块级 137、函数内 55，其中 common→app 56 条（33 模块级、23 函数内）全部落在 7 个文件；原「共享层不得 import app」无守卫。同时 `index/views/__init__.py`、`index/dashboard/__init__.py`、`index/dashboard/views.py` 已无任何调用方。

- **P3-02（新）**：`tests/architecture/test_import_layers.py` 增加 common 扫描：只有 7 个组合模块（`common/urls.py`、`common/page_views.py`、`common/asset_pages.py`、`common/api/viewsets.py`、`common/exports.py`、`common/device_payload.py`、`common/overview.py`）可以 import 功能 app；其他 common 模块在模块级或函数内 import app 都会失败，报错带源模块、目标模块与行号。自检用假记录覆盖允许/不允许/领域层/common 内部/非 common 源；另加扫描非空校验。app→app 的 7/9 口径不变。
- **P3-03（新）**：删除 `index/views/__init__.py`、`index/dashboard/__init__.py`、`index/dashboard/views.py`；`index` 只留外壳模板与 `index/urls.py`，后者仍被 `net/urls.py` 与 `tests/system/test_access_policy.py` 使用。自检假模块名从 `index.views` 改为 `index.urls`。
- **文档**：`docs/architecture.md` 说明 common 兼任页面组合根，并列出唯一允许 import app 的 7 个模块；index 说明去掉已删薄壳。

验证：`ruff check .` All checks passed；相关测试（`tests.architecture.test_import_layers`、`tests.system.test_doc_references`、`tests.system.test_access_policy`、`tests.system.test_version_source`）25 条通过；全量 `manage.py test --noinput` Ran 1939 / OK (skipped=12)。

### 文档：补齐拓扑识别流程，修正端口状态与多父表述

- `docs/topology.md` 新增 §10：按执行顺序串起 `lldp_neighbors` 巡检触发与批次、SNMP/SSH 证据合并、邻居解析（chassis MAC → 管理 IP → 设备名）、接口/链路稳定键、双侧合并、权威批次与陈旧、请求时成图（场地/主干层级/显示上限）；§9.1 注明“有线 + 无线两条边”仍是阶段 4 目标，当前多父只来自已落库的多 MAC/多 IP 等证据。
- `docs/device-inspection.md` 修正三处与实现不一致的表述：远端设备已解析但端口未解析时 `resolution_status` 仍可为 `resolved`；某层多候选是 `conflict`、全部落空是 `unresolved`；多父不能写成阶段 4 已支持的“有线 + 无线各一条边”。同时发现 AP 物理父边当时不套用“出口设备不作父”的排除规则，先按实际行为记录；该例外已另行修复。
- 仅文档调整，不改拓扑行为。验证：`tests.system.test_doc_references` 4 条通过。

## 2.58（2026-12-18）

### P3-02：抽 common 共享层，app 间依赖降到 7 条模块级 / 9 条函数内

按健康报告 §3.7 的 B1→B2→B3 完成共享层抽取。原计划保留 index 的 urls/views，但仅它们就贡献 31 条 app→app 边，模块级 ≤20 无法达标；因此把页面聚合也迁入 common，index 只留外壳模板与兼容薄壳。

- **B1**：`index/common/` → `common/`（access、table_*、exports、audit 等），`index/api/` → `common/api/`，`index/templatetags/` → `common/templatetags/`；`common` 作为无模型应用加入 `INSTALLED_APPS`，`ThrottledAdminConfig`、REST、中间件、上下文处理器、`net/urls.py`、CI 的 `COVERAGE_SOURCE` 与 `COVERAGE_FLOORS` 全部换新路径；约 80 个文件机械替换。
- **B2**：assets 的跨页面机器下沉：`views`→`common/asset_pages.py`（`asset_list`/`_asset_list_context`/`asset_detail_json` 及配套 `AssetPage`/`project_task_metrics` 等）、`payloads`→`common/payloads.py`（含 `asset_table_payload`）、`overview`→`common/overview.py`、`forms`→`common/asset_forms.py`；`assets/maintenance.py` 拆为 `net/maintenance.py`（查询/校验）与 `common/maintenance.py`（表单/payload/页面）。network、pc、server、weakcurrent、people、domain、alerts、inspections、common API/URL 的调用方同步改位置；assets 保留备份、导入绑定、设备创建入口。
- **B3**：dashboard 汇总仍由 `net.dashboard.assets` 计算（不依赖 app）；移走 dashboard 最后一个 app 依赖 `_people_department_total`（改用 `common/overview.py`），dashboard 视图迁到 `common/dashboard.py`。没有新增 `apps.ready()` provider 注册表：现有 net 聚合已把 app 依赖反转，再叠一层注册机制没有第二个实现需要。
- **入口收敛**：`index/urls.py`→`common/urls.py`、`index/views/__init__.py`→`common/page_views.py`、`index/views/health.py`→`common/health.py`；`index/urls.py`、`index/views/`、`index/dashboard/views.py` 保留指向 common 的薄壳，`net/urls.py` 入口和既有导入路径不变。
- **守卫**：`tests/architecture/test_import_layers.py` 基线从 149/63 收紧为 7/9；删除 `INDEX_DEPENDENT_APPS`，断言模块级和函数级都没有 app import index；自检用例换成当前仍存在的模块名。`tests/architecture/test_domain_layer_purity.py` 的 maintenance 映射断言改看 `net.maintenance`，`tests/system/test_healthz.py` 的 patch 目标改 `common.health`，各测试的 import 与 patch 路径同步。
- **文档**：`docs/architecture.md` 应用数 13→14、应用清单补 `common`、路由入口与新增页面指引改为 `common/urls.py`；REST 架构、审计、AI 接口、集成手工检查里的旧路径同步。

验证：`ruff check .` All checks passed；`manage.py check` no issues；`makemigrations --check --dry-run` No changes detected；全量 `manage.py test --noinput` Ran 1937 / OK (skipped=12)；node 前端 182 / 89 / 17 全过；Tests run 50304662889（77d3ced）5 个 job 全 success，Dependency audit success。P3-01 按用户决定跳过。

### CI 长期失败修复：产物测试与任务/目标锁顺序

Tests 自 11/19 起在三个跑套件的档位失败（3.12+PG、3.14+PG、3.14+MySQL）。用 Actions API 拿到失败日志（`/actions/jobs/<id>/logs`，需 Bearer token）后定位到两条根因：

- `tests/devices/pc/test_upload_interval.py` 的两条安装包间隔用例要读 `agents/pc/windows/PCCollectorHost.exe` 等发布产物；这些二进制不进 Git，Linux runner 上没有。测试改为打桩 `prebuilt_host`、`sensor_bundle`、`verified_bytes`，本机移走三个产物后 10 条全过。
- 3.14+PG 偶发 `test_worker_isolates_unexpected_computer_executor_failure` 死锁：`finish_task`/`cancel_task` 按「TaskRun → TaskTargetRun」加锁，而告警对账的 `process_target_findings`/`process_persisted_target`、门禁/域控/人员执行器、拓扑批次反过来先锁目标。统一改用既有的 `net/inspections/locking.py::locked_task_target()`；域控重叠检查改为先锁活跃任务行、再锁目标行。新增 `tests/alerts/test_target_lock_order.py`，用两个数据库连接复现旧顺序。

验证：Actions Tests run 50234649335（4bcbf65）5 个 job 全 success、Dependency audit success；本机 `ruff check .` 通过、全量 1937 tests OK（skipped=12）；无本地产物跑上传间隔用例 10 条通过。

### 依赖升级到当前最新稳定版

运行时依赖：Django 6.1.1 → 6.1.4、cryptography 50.0.1 → 51.0.1、pycryptodome 3.23.0 → 4.8.0、mysqlclient 2.2.8 → 2.3.2、psycopg[binary] 3.3.6 → 3.3.10、redis 8.1.0 → 8.2.1、python-dotenv 1.2.3 → 1.2.4、pysnmp 7.1.29 → 7.1.37。

锁文件随干净 venv 重算，传递依赖一并到最新：asgiref 3.14.0、bcrypt 5.1.0、certifi 2026.11.20、charset-normalizer 3.5.3、idna 3.22、markdown-it-py 4.4.0、more-itertools 11.2.1、multidict 7.3.0、ntc_templates 9.4.1、propcache 0.5.4、pycparser 3.12、PyYAML 6.0.5、scp 0.16.2、sqlparse 0.6.1、textfsm 2.1.2、tzdata 2026.6、urllib3 2.8.1。`typing_extensions` 与 `ruamel.yaml` 已没有包需要，从锁里消失。

开发工具：ruff 0.16.10 → 0.17.7、pre-commit 4.5.0 → 4.7.0；CI 的 ruff pin 与 `.pre-commit-config.yaml` 的 rev 同步（ruff-pre-commit v0.17.7、pre-commit-hooks v6.0.0）。新版 ruff 查出测试瘦身后遗留的 19 个未用 import（全为 F401），已清理。

验证：`pip check` 无冲突、`manage.py check` 无问题、`makemigrations --check --dry-run` 无变更、`ruff check .` 通过、全量 1936 tests OK（skipped=12）。

### 前端 vendored 库升级

- Vue 3.5.43 → 3.5.47，Bootstrap 5.3.8 → 5.3.9（当前 latest 稳定版；Vue 3.6 与 Bootstrap 6.0 仍是 alpha/rc）。文件取自官方 npm 包（`vue-3.5.47.tgz`、`bootstrap-5.3.9.tgz`），`static/vendor/vue/README.md` 同步了版本、来源与 SHA-256（0C38FCE8…0BD）。
- Bootstrap 5.3.9 的 dist 带 `sourceMappingURL` 注释，而仓库没有 `.map` 文件；按旧版做法剥掉这两行，否则 `collectstatic` 会因找不到 `bootstrap.min.css.map` 失败（`DemoLauncherTests` 已抓出）。

验证：前端 node 测试 271 + 17 条全过；18 页浏览器烟测 0 失败；`tests.frontend`、`tests.architecture.test_deployment`、`tests.api.test_vue_page_contract` 共 28 条通过。

## 2.57（2026-12-08）

### 演示环境：缓存键空间与正式隔离

演示进程（`python -m deploy.demo`）原来只隔离了数据库名（强制 `net-test`），但 `NET_REDIS_URL` 完全继承 `.env`，于是和正式环境共用同一个 Redis 键空间，三样东西会互相踩：

- `index/common/login_throttle.py`：登录失败计数共享，演示里试错几次会把正式环境同 IP 锁掉。
- `ai_assistant/throttle.py`：AI 每日配额共享，演示聊天吃掉正式额度。
- `net/infrastructure/page_cache.py`：页面缓存代际共享，演示改数据 bump 代际会让正式缓存整体失效。

改成 `CACHES['pages']['KEY_PREFIX']` 可被 `NET_PAGE_CACHE_PREFIX` 覆盖（空值回落 `net-inspection`），演示进程设成 `net-inspection-demo`（可用 `NET_DEMO_CACHE_PREFIX` 再改）。选键前缀而不是换 Redis db 编号：换 db 会把用户在 `.env` 里配的自定义 Redis 地址一起换掉，前缀不会。

另外修正 `deploy/demo.py` 一处过时注释：它写着「SQLite is refused」，但代码实际支持 `DB_ENGINE=sqlite`（落到 `demo-runtime/demo.sqlite3`）。

测试：`tests/system/test_runtime_environment.py` 新增 3 条（演示前缀固定、可被覆盖、settings 的回落表达式）。实测设 `NET_PAGE_CACHE_PREFIX=demo-verify` 时 `KEY_PREFIX` 为 `demo-verify`，不设时为 `net-inspection`。

### 测试不再依赖 collectstatic 产物（CI 长期全红的修复）

复检发现 Tests 自 11/25 起连续 81 次全红。根因：`STORAGES['staticfiles']` 固定为 `CompressedManifestStaticFilesStorage`，manifest 缺失时每个 `{% static %}` 抛 `ValueError`，而 CI 与新克隆都没有 collectstatic 步骤。本机一直绿只是因为部署过的机器上残留着旧的 `staticfiles.json`。

- `net/settings.py`：`manage.py test` 时切回不带 manifest 的 `StaticFilesStorage`。
- `.github/workflows/tests.yml`：跑套件前加一步 `collectstatic`，顺带在干净环境里验证它本身可用。

验证：删掉 `staticfiles/` 与 `runtime/` 后跑全量，2418 tests OK（skipped=12）。

### 其他

- `.env.example` 补 `NET_PAGE_CACHE_PREFIX` 与 `NET_DEMO_CACHE_PREFIX`——2.56 加缓存前缀隔离时漏了这两条说明。
- 删掉 `foundation.css` 里用不到的 `.detail-value` 选择器。它和 `.interactive-list__meta` 共用一条 `overflow-wrap` 规则，后者保留。
- 文档清理：删除 `docs/archive/workspace-redesign.md`（Vue 化施工方案，B1–B4 已迁完）、`device-inspection.md` 末尾的演示环境附录（引用的 `runtime/build_real_topology.py` 已不存在，且含明文口令）、`database.md` 的一次性迁移记录；修正十几处过时描述（域控同步的告警口径、终端挂载层级、Windows 服务的 PowerShell 版本要求等）。changelog 本身从 2513 行压到 636 行，把刷版本号期间的小版本合并成要点。


## 2.56（2026-12-08）

### 健康报告 10 条 P3 的落地，含两处报告自身更正

按 `PROJECT_HEALTH_REPORT.md` 的第四节逐条处理，详细结论写回该报告新增的 §4.1-§4.3。

- **P3-02**：`requirements-dev.txt` 保留并在 `README.md` 与 `docs/architecture.md` 写明用法（原来是全仓零引用的孤儿文件，新人不知道开发环境该装什么）。
- **P3-04**：`deploy/linux/install.sh` 的 MySQL 客户端头文件改为按 `DB_ENGINE` 条件安装。主库已是 PostgreSQL，`psycopg` 用二进制 wheel、不需要本地头文件，PG-only 机器不该装 `default-libmysqlclient-dev` / `mariadb-connector-c-devel`；环境文件尚未生成时按默认 postgresql 处理，配置阶段真选了 mysql 再补装。
- **P3-05 是报告的误判，已更正**：报告与迁移 `0095` 的 docstring 都说「pg_trgm 两字中文仍走 Seq Scan、`show_trgm('交换')` 是空的」。实测 `show_trgm('研发')` 与 `show_trgm('交换')` 都返回 3 个 trigram，`SET enable_seqscan = off` 下两字、三字、单字查询全部走 `Bitmap Index Scan on net_people_name_trgm`。**索引一直有效，不需要换 pg_bigm**。先前观察到的全表扫来自只有 7 行的小表，是优化器的正常选择。已改迁移注释（索引定义未动）。
- **P3-06**：启用 `E731`（14 处 lambda 赋值改成 `def`），`E402` 的 66 处误置 import 移到文件顶部、`net/settings.py` 那处刻意的（`connection_created` 注册）进 per-file-ignores，`line-length` 显式定为 120。**E701/E702/E501 刻意不启用**——理由与实测数字写在 `ruff.toml` 头注释里：E7 的 228 处里 73 处集中在 `assets/collection_profiles.py` 的密集配置表；E501 全仓 5698 处（120 列时仍有 688 处），全量重排是纯格式 churn。
- **P3-08**：`TARGET_MODELS` 从 `net/admin/alerts.py`（会 import `django.contrib.admin`）下沉到 `net/models/alerts.py` 并由 `net.models` re-export。`net/alerts/messages.py` 与 `assets/maintenance.py` 接线到新位置，旧定义删除避免漂移。现在 `git grep 'from assets' -- net/` 为空，Worker 发告警不再加载 HTTP 层。
- **P3-09**：迁移 `0081` 内联 `network_role`，现在只 import `re` 与 `django.db`。迁移不再依赖应用代码，「presentation 一改、历史迁移行为跟着变」的隐患消除。
- **P3-07 保留**：31 个超 80 行的函数是 2.54 评审后逐个确认保留的（顺直数据装载、单职责 context 组装），本次不动。是有结论的取舍，不是遗漏。
- **P3-10 阶段 A**：见上一条。阶段 B（抽 common 层）未做，那是 75 个文件、172 处引用的替换，需要独立窗口。

另更正报告一处计数：`index` 实测被 **11** 个 app 依赖（报告写 10）。

验证：PostgreSQL 与 MariaDB 各 `Ran 2415 tests` / `OK (skipped=12)`；`ruff check .` 全绿；失败路径棘轮不低基线；无头浏览器 13 个页面全 200、0 页面错误、0 资源 4xx。
### 测试：app 间分层守卫（P3-10 阶段 A）

- 新增 `tests/architecture/test_import_layers.py`：用 AST 扫 12 个顶层 app 的模块级与函数内 `import`，按 `(源 app, 目标 app)` 计数后与白名单比较，断言「实测 ≤ 白名单」，只减不增。当前基线：模块级 33 个方向 149 条、函数内 23 个方向 63 条，与报告 §3.7 的实测一致；`net.*` 是领域层不算 app→app，同一 app 内部与相对 import 不参与。
- 新增的边会失败并打印 `源模块 imports 目标模块`、当前条数与白名单条数；条数下降通过；某条白名单归零时打印「可以删掉这些白名单条目了」但不判失败。自检用例把构造的假 import 记录喂给同一个聚合/比较函数，断言超限确实抛 `AssertionError`、报错含模块名——白名单被改成全放行时自检先红。
- 反向指标：依赖 `index` 的 app 数 ≤ 11（报告写 10，全量扫描实测 11，按实测钉住）。阶段 B1 抽完 common 层后应降到 0，届时删掉该常量并把断言收紧成「没有 app import index」。
- 只新增测试文件，不改生产代码。验证：`manage.py test tests.architecture.test_import_layers --noinput` Ran 6 / OK；故意在 `ai_assistant/views.py` 加一条 `from assets import maintenance` 后该用例变红并报出 `ai_assistant.views imports assets`，随即复原；`ruff check .` All checks passed。

### PC 采集器：发送间隔改为可配置（1-24 小时）

- `net/models/tasks.py` 的 `ComputerAnalysisProfile` 新增 `upload_interval_hours`（`PositiveSmallIntegerField`，默认 2，validator 1-24；迁移 `net/migrations/0096_add_upload_interval_hours.py`）。安装脚本里写死的「每 2 小时」现在跟着分析配置走。
- `inspections/forms.py` 的 `ComputerAnalysisProfileConfigForm` 加同名字段（1-24，留空保留原值），`profile_values()` 经 `_configured_value` 落库；弹窗 `pc/templates/pc/config_modal.html` 在「配置名称与执行参数」那排的「并发数」后新起一个输入框，帮助文字写明范围；新库无默认配置时 `inspections/tasks.py` 用模型默认值 2 预填。
- `net/scripts/templates/Install-PCCollector.ps1` 的首次延迟、重复间隔、任务描述与 `Write-Host` 文案全部改用脚本级 `$IntervalHours`，全文只留一个占位符 `__PC_UPDATE_INTERVAL_HOURS__`；`net/scripts/generator.py` 的 `generate_pc_download()` 在装箱 zip 前替换该占位符，值不在 1-24 时直接 `ValueError`（`pc/scripts.py` 接成 400，绕过 full_clean 也有边界）。
- `GetInfo_Upload.ps1` 不改：采集一次即退出，重复执行一直由任务计划控制。
- 测试：`tests/devices/pc/test_upload_interval.py` 覆盖默认值、1/24 与 0/25 边界（模型 validator + 表单）、zip 内脚本不含占位符且 `$IntervalHours = 5`、越界 `ValueError`、`/assets/computers/?task_modal=profile` 渲染出新输入框；`tests/agents/test_pc_task_install.ps1` 显式设 `$IntervalHours=5` 并断言重复间隔为 5，证明变量确实被任务计划用上。
- 验证：`manage.py test tests.devices.pc tests.inspections` 在 PostgreSQL 与 MariaDB 均通过；`ruff check .` 通过。

### 清理：死 CSS 与空壳 style.css（P3-01 / P3-03）

**P3-01：7 条疑似死 CSS，删 6 条、保留 1 条**

- 删除前逐条 `git grep` 全仓核实零命中，删后同批选择器再扫一遍（除保留项外零命中）：
  - `.topology-toolbar__link`（`static/app/css/operations-overview.css`）：选择器组与 `:hover` 两处。
  - `.metric-card__domain-status`（`static/app/css/foundation.css`）：本体与 `strong` 子规则。
  - `.interactive-list__aside`（`static/app/css/foundation.css`）：桌面规则与 `max-width: 767.98px` 媒体查询各一处（同一选择器重复定义两次）。
  - `.table-toolbar__actions`、`.page-pagination__links`、`.ai-chat__bubble__head`：均从选择器组里摘除，同步去掉悬空逗号。
- **`.status-badge--info` 保留**：它是动态拼出来的，静态扫描看不到。`assets/backups.py:_diff_bootstrap` 在两版内容一致时产出 `change_badge = {"tone": "info"}`，`static/app/vue/pages/configuration_diff.mjs` 用 `'status-badge--' + state.change_badge.tone` 渲染；`assets/maintenance.py` 的 `PHASE_BADGES` 也有 `"pending": "info"`，`maintenance_list.mjs` 同样拼接。删了会让「两版内容一致」与「未开始」徽章失去配色。

**P3-03：删除空壳 style.css**

- `static/app/css/style.css`（83 B，只有一行注释）删除；`index/templates/common/base.html` 与 `templates/admin/base_site.html` 两处 `<link>` 一并删除，每页少一次空请求。
- 固定断言改成守护「不存在」：`tests/frontend/test_ui_design_contracts.py` 的共享外壳用例断言 base 模板不再 link 该文件、`finders.find('app/css/style.css') is None`，`@import` 检查改扫 4 个真实入口；admin 登录页与 admin 首页用例改成 `assertNotIn`；`tests/architecture/test_deployment.py` 的收集清单移除该文件并断言 `/static/app/css/style.css` 返回 404；`tests/architecture/test_one_click_deployment.py` 改为断言 `staticfiles/app/css/foundation.css` 被收集且 `style.css` 不存在；`tests/architecture/test_application_contracts.py` 的静态定位清单换成 `app/css/tokens.css`。
- `deploy/setup.py` 的部署探针原来 GET `/static/app/css/style.css` 证明静态服务可用，改探 `/static/app/css/foundation.css`（`collectstatic` 照常收集）。已清掉 `runtime/deployment/staticfiles/app/css/` 里的旧副本（不入 git）。
- 验证：`node --test "tests/frontend/**/*.test.js"` 187 通过 0 失败；`manage.py test tests.frontend tests.architecture --noinput` 通过；`ruff check .` All checks passed。

## 2.55（2026-12-07）

### 清理：删除死依赖、死代码、死模板与死样式

**死依赖：`smbprotocol` 及只服务于它的两个传递依赖**
- 从 `requirements.txt` 与 `requirements.lock.txt` 删除 `smbprotocol==1.17.0`。证据：全仓库零 `import smbprotocol/smbclient`；`.venv` 里没有任何已装包的 `Requires-Dist:` 指向它（叶子）；SMB/FTP 远程日志拉取功能已删，`git grep smb` 只剩迁移里的历史 `choices`；`deploy/README.md` 也写明「旧共享盘/FTP 脚本应停止分发」。
- lock 里同步删除只服务于它的 `pyspnego==0.12.2`、`sspilib==0.6.0`。`pip show` 交叉验证：`smbprotocol` 的 Required-by 为空，`pyspnego` 的 Required-by 只有 `smbprotocol`，`sspilib` 的 Required-by 只有 `pyspnego`。
- 删后 `pip-audit -r requirements.lock.txt` 仍能解析，输出 `No known vulnerabilities found`（EXIT=0）。

**死函数、死模板、死查询与死 CSS（全部零引用）**
- `alerts/policy_ops.py`：删 5 个零调用函数 `scope_for_profile` / `policy_for_profile` / `channels_for_picker` / `templates_by_trigger` / `channel_rows`；`net/alerts/service.py` 的 `_channels_for_task` 与 `inspections/forms.py` 的 `target_filter_fields` 一并删除（均无调用方）。
- 前端删 52 条零命中 CSS 规则、`use_table.mjs` 的 `fetchPage`、空的 `syncUrl` 实现、`public_summary.mjs` 的死分支与悬空 ARIA 引用。
- 4 个死模板与 1 处死查询：
  - `index/templates/dashboard/card.html`（38 行）：首页方块改由 `data-vue-page="dashboard-index"` + `static/app/vue/pages/dashboard_index.mjs` 渲染后，全仓零 include/extends/render/render_to_string，也没有测试再读它。上面「因有测试断言依赖，未删」的记录随之更正。
  - `index/templates/common/workspace_actions.html`（11 行）：整份是一个 `{% comment %}` 块，渲染输出恒为空。按钮 class 规则的设计说明搬到 `static/app/css/operations.css` 顶部；`tests/frontend/test_workspace_button_style.py` 的 `test_shared_layer_keeps_only_the_class_rule` 与 `test_ui_design_contracts.py` 的 `test_shared_button_style_note_no_longer_carries_page_buttons` 改为读样式表。原「页面不许 include 共享片段」那条断言随文件一起作废——片段已不存在，再 include 会直接 TemplateDoesNotExist，渲染类用例会先失败。
  - `alerts/templates/alerts/event_row.html`（33 行）：告警行由 `data-vue-page="alert-list"` + `/api/v1/alert-events/` 渲染。徽章契约改成断言 `alerts/payloads.py` 的 `status_badge`/`severity_badge` 生产、`static/app/vue/pages/alert_list.mjs` 的 `status-badge` 渲染，以及 `operations.css` 的 `.status-badge--*` 规则。
  - `domain/templates/domain/sync_task_list.html`（12 行）与 `domain/views.py:_render_domain_settings` 里只喂给它的 `domain_sync_tasks` 分页上下文：域控设置页每次渲染都白跑一次 `SELECT COUNT(*) FROM net_taskrun WHERE task_type = 'domain_sync'`。test client 实测设置页查询数 31 → 30，`net_taskrun` 查询 2 → 1（剩下那条是同步计划要的 `MAX(finished_at)`）。
  - **未删**：`index/api/viewsets.py` 的 `meta` action（`/api/v1/maintenance-windows/meta/`）原计划一并删除——前端确实 0 请求、0 reverse，页头选项已由 `assets/maintenance.py:maintenance_list` 通过 `data-vue-bootstrap` 注入。但 `tests/api/test_maintenance_api.py::test_meta_lists_states_and_kinds` 仍请求它，「0 测试」的初判不成立，按「不确定的宁可留着」先保留；要删得连同这条测试一起删。

**配置缺口**
- `.env.example` 补 `DOMAIN_OPERATION_ENCRYPTION_KEY_FILE`：`net/infrastructure/environment.py` 的 `<KEY>_FILE` 循环显式支持三个密钥，示例里只有 `PC_LOG_SOURCE_ENCRYPTION_KEY_FILE` 和 `DEVICE_BACKUP_ENCRYPTION_KEY_FILE`；顺手把后者从说明文字补成可照抄的赋值行。
- `tests/system/test_env_example_coverage.py` 原来只认字面量 `os.getenv`、只扫 `net/**.py`：现在把 `name + '_FILE'` 动态拼接的键名、`deploy/**.py` 里的读取都纳入扫描，并补自检用例（漏掉动态后缀或漏扫 `deploy/` 会红）。

**失效文档**
- `docs/topology.md`：§1-§6 标注为 2.54 及以前的诊断与方案，顶部指向 `docs/changelog.md` 的 2.55 段与 §9 现行方案；§4 的 `overlaps` / UUID 决胜与 §5 的「四级回退全断」改成历史描述，§8 的测试名换成现行用例。§9 的现行判定矩阵与数据契约原样保留。
- `docs/device-inspection.md`：终端归属从「四档证据、只落第一档」改为三档 + 多父，`orphan` 兜底改为 `unplaced` / `ambiguous`；MAC 取父从「观测时间最新」改为链路上下游优先（无链路才退 tier / 同场地 / 时间）。
- `README.md` 两处与 `docs/architecture-rest-vue.md` 一处同步改为「三档证据」「不再兜底挂接」。

**保留不删**
- `topology/views.py` 的 `topology_data` / `topology_interfaces` / `topology_links` / `topology_batches` / `topology_evidence` 五连：有 URL 与文档契约，拓扑页和证据接口在用。
- `net.devices.pc.analysis.analyze_log`：被大量测试直接调用，是测试依赖。
- `backfill_computer_snapshots` / `backfill_pc_disk_capacity` / `purge_orphan_backups`：没有代码调用方，但都是运维工具，删了会让对应故障失去恢复入口。
- `static/app/css/style.css`：原判「保留不删」，现已删除——理由与改动见下方「清理：死 CSS 与空壳 style.css」条目。
- `index/api/viewsets.py` 的 `meta` action（`/api/v1/maintenance-windows/meta/`）：前端零请求，但 `tests/api/test_maintenance_api.py::test_meta_lists_states_and_kinds` 仍在请求它，不是零引用；要删得连同测试一起删，先保留。

**验证**：`tests/system/test_env_example_coverage.py`、`tests/system/test_dependencies.py`、`tests/system/test_doc_references.py` 通过；`ruff check` 通过；`pip-audit -r requirements.lock.txt` 无已知漏洞。


### 人员：删除独立「人员统计」页，部门维度统计并进部门方块

- 删掉「人员统计」整条链：页头按钮（`people/templates/people/_actions_people.html`）、路由 `people/statistics/`（`index/urls.py`）、视图 `assets/views.py:people_statistics`、模板 `people/templates/people/statistics.html`、Vue 页 `static/app/vue/pages/people_statistics.mjs`（含 `boot.mjs` 登记）、`people/payloads.py:statistics_bootstrap`、`index/views/__init__.py` 导出、`index/common/access.py` 的 `PUBLIC_VIEWS`、`net/infrastructure/page_cache.py` 的 `DISPLAY_ROUTES`。`/people/statistics/` 现在 404，访客入口一起没了。
- 口径函数 `assets/overview.py` 的 `people_overview()` / `department_totals()` 原样保留，人员方块与部门方块继续共用。
- 部门方块从两行变三行，与人员方块并排等高：新增「在职 A 人（Y%）· 离职 B 人」，A/B/Y 由 `department_totals()` 汇总；部门为空时平均每部门人数与在职率都退回 0（不除零）。方块不再重复人员方块的当年入职/离职与平均司龄。
- 访客汇总页（`index/common/public_views.py`）只剩首页一种形态：标题固定「资产概览」，不再 `reverse('people_statistics')`，部门表与「人员统计」链接一并删除；`public_summary.mjs` 同步收窄。
- 测试：`tests/people/test_statistics.py` 换成 `tests/people/test_overview.py`（在职率/司龄/部门归并断言改成直接调函数，并新增部门方块三行与空库防除零断言）；公开隐私用例只把 `people_statistics` 从循环里去掉，`index` 的两条断言原样保留；路由契约改成断言 `/people/statistics/` 解析 404。

### 拓扑：服务网段改从路由表推导（不再依赖管理地址）

拓扑判断终端归属用的「主干网段」原来只有 `device.ip`，也就是设备的管理地址。真实网络的管理 VLAN 与业务 VLAN 不重合（实测 557 个终端地址里 0 个落在任何设备的管理网段），IP 定位全线落空。

- `net/devices/network/observations.py` 新增 `served_networks()`：从最近 `LOOKBACK_DAYS` 天成功巡检的 `details['routing_table']['records']` 里筛直连记录（`protocol` 归一后属于 `direct` / `c` / `connected`），`destination` 归一成网段并排除 `/32`、`/128` 主机路由；华为/华三的 `destination` 与思科/锐捷的 `network` + `prefix_length` 两种形状都认。单条记录格式不对只跳过那一条，一台设备一条直连网段都解析不出就不出现在结果里（不塞空集合）。
- `topology/operations.py`：`_build_topology()` 按 `mac_locations` 的写法把 `served_networks` 当可选区域传入，区域失败降级为空 dict，不换整张图。
- `topology/presentation.py`：`_network_node` 的 `_networks` 优先用路由表推导的服务网段，没有路由表证据的设备退回管理地址网段（旧行为不变，不会因为没采路由表就全掉进未定位）。`_subnet_hint` / 场地标签仍只看管理地址——业务网段每换一个 VLAN 就换 IP 前两段，拿它当场地标签会把同一场地的设备拆开。
- `net/devices/network/default_profiles.py`：`FUNCTION_SCOPES['switch']` 加 `routing_table`；思科/锐捷的路由表解析器补 `empty_pattern`（`Gateway of last resort is not set` / `Default gateway is not set`）。二层接入交换机没有 IP 路由表，空回显归一成 `{'records': [], 'count': 0}` 而不是 partial；`empty_pattern` 只在解析结果为 0 条时才作为旁证，**有路由但没有默认路由**的正常路由表不会被吞（有回归测试钉住）。
- 验证：四厂商真实路由表回显经 `collect_network_ssh()` 落库后，`served_networks()` 都能读出直连网段并排除 /32；一台服务 `10.15.103.0/24` 的设备会把 `10.15.103.50` 的终端挂到 `inferred_subnet`，而同设备管理段的地址不再被认领；四厂商二层交换机空表均为 `success` + `count=0`。

### 拓扑：自动判定重做（MAC 优先 → 网段兜底 → 未定位）

**判定链换成三条，删掉了「挂到出口设备」那条。** 原来四级回退的最后一级 `_orphan_parent` 按 `tier` 最小兜底，而 `firewall/router` 的 tier 是 0（出口层），于是所有没有证据的终端全挂到路由器——MariaDB 真实库 96 个终端 100% 挂在同一台演示路由器上。现在没有证据就是未定位，不伪造连线。

判定矩阵（写进 `attach_endpoints` docstring）：

| MAC 证据 | IP 证据 | 结果 |
| --- | --- | --- |
| 一个 MAC，一台设备学到 | — | 1 条边，`mac_learned` |
| 一个 MAC，多台设备学到（级联穿透） | — | 仍 1 条边，取链路树上最靠近终端的叶子 |
| 多个 MAC（双网卡） | — | 多条边，一块网卡一条 |
| 无 | IP 命中网段 | 1 条边，`inferred_subnet` |
| 无 | 多个 IP 命中不同设备 | 多条边，按父去重 |
| 已定位 | 另有 IP 落在链路之外的网段 | MAC 边 + IP 补边 |
| 无 | 无 | `unplaced`，进「未定位」分组 |
| MAC 在 AP 上学到 | — | 边指向 AP |

几个关键实现：
- **级联排除用实际链路树，不用 role/tier**：`_ancestor_map` 从已解析物理链路建任意深度的树（核心→接入两层、核心→汇聚→接入三层、混合都行），同一 MAC 在多台设备学到时只保留叶子。没有链路数据才退回 tier，注释里写明这是降级。
- **IP 判据从 `overlaps` 改成「主机地址 in 网段」**：`10.200.1.5/8` 不再被 `10.8.0.0/16` 的交换机认领。打分只用主干网段前缀，同分返回不明确（`ambiguous`），不再用 UUID 决胜。
- **`_site_hint` 支持 Computer**：原来只读 `device_name`/`ip`，而 Computer 这两个字段都没有，所以 PC 的场地恒为空、场地过滤是死代码。
- **`child_count` 记到每个父**，终端 `site` 不再被父节点覆盖。

### 拓扑：MAC 证据终于能读出来了

四厂商的 MAC/ARP 解析器本来就写好了（`default_profiles.py` 生成 ntc_templates 的 textfsm），断在三处：
- `_template_network_data` 直接透传模板记录，四厂商键名不一致（华为/思科/锐捷 `destination_address`+`destination_port`，H3C `mac_address`+`interface`），而读取侧只认后者——**实测只有 H3C 能读出来**。新增收口函数统一成 `{mac_address, vlan_id, interface, type, age}`，思科的 list 端口展开成每口一条记录（MAC 学到多口本身是环路证据，不能丢）。
- `observations._MAC_KEYS` / `_INTERFACE_KEYS` 兼容旧记录。
- `TYPE_ALIASES` 补英文/中文别名：`access switch` / `接入` / `poe交换机` → `switch`。原来 PG demo 的 `device_type='access switch'` 认不出，`mac_table` 被从 `supported_collection_items` 剔掉，配置页勾选直接报「所选设备不支持部分巡检项目」。

实测四厂商 MAC 表同时喂进去：改前只有 H3C 的 2 条被读出，改后 8 条全在。

### 拓扑：未定位分组与前端
- 后端在没有证据的终端存在时下发 `kind='group'` 的虚拟节点 `group:unplaced`（`detailsUrl` 留空，避免前端打 404）。
- 前端把可见性与布局从「`node.parent_id` 单值」改成从 `attachment_edges` 派生：一个终端有多个父时任一父展开即可见，布局仍摆在主父之下；新增 group 桶；`layoutEndpointLayers` 支持多层（终端可挂 AP 之下）。
- 边与抽屉都能显示判定依据（依据哪个 MAC / 哪个网段 / 哪个接口 / 观测时间）。顺手修掉一处三标不一致：`orphan` 在边 class、aria-label、抽屉里被读成三种不同说法。

### 已知边界：真实数据下大部分终端仍是「未定位」

MariaDB 真实库（914 台 PC）实测：101 个画出来的终端里 **96 个是 unplaced**。这不是代码没生效，是**没有可用于定位的数据**：
- MAC 表：巡检配置里没勾 `mac_table`/`arp_table`，17 条巡检的 details 里一条都没有；
- 服务网段：`IpSubnet` 两库都是 0 行，而终端的 IP 与设备**管理网段**不交集（管理 VLAN 与数据 VLAN 本来就不同）。

要让自动判定生效，需要在运维侧补两样：① 在巡检配置里给交换机/AC 勾上 MAC 与 ARP 表采集；② 在「IP 管理」页登记业务网段。这两样都不需要改代码。

### 阶段 1：MAC/ARP 证据归一化（四厂商统一键名）
- `net/infrastructure/ssh_collectors.py` 新增 `_canonical_table_record()`：`destination_address → mac_address`、`destination_port → interface`、`state → type`、`aging/expire → age`。思科/锐捷的 `destination_port` 是 list（一个 MAC 学到多个口）时**每个口一条记录**，环路/双上联证据不再被截掉。
- `net/devices/network/observations.py` 读取侧兼容旧记录：`_MAC_KEYS` 加 `destination_address`、`_INTERFACE_KEYS` 加 `destination_port`，取到 list 时取首元素。
- `net/devices/collection_profiles.py:TYPE_ALIASES` 补 `access switch / core switch / distribution switch / 接入 / 核心 / 汇聚 / poe交换机 → switch`、`边界网关 / 边界路由器 → router`。
- 效果：四厂商真实 MAC 表回显经 `collect_network_ssh()` 后，`mac_locations()` 改前只读出 H3C 的 2 条，改后四家 8 条全部可读；PG demo 的 `device_type='access switch'` 现在能在巡检配置里勾选 `mac_table`。

### 健康检查第七轮复查：6 条新问题

以下全部有复现命令与原始输出，来源是对 `main` 做完这一轮之后的复查。

- **N-01（数据丢失级）PG 分支绕过测试库撞名保护**：`net/settings.py` 的 MySQL 分支用 `_test_database_name()`，PG 分支却直接读环境变量。`DB_ENGINE=postgresql` + `DB_TEST_NAME=net` 时 `TEST.NAME=net` 不报错，而 Django runner 在非交互时 `autoclobber=True`，`manage.py test --noinput` 会把生产库 DROP 重建。PG 现在是默认后端，等于这条保护默认失效。修：PG 分支也走同一个函数，三种后端都有断言。
- **N-02 一键部署生成 PG 引擎 + 3306 端口**：上一轮只把 `configure()` 的 `DB_ENGINE` 改成 `postgresql`，提示文案和默认端口仍是 MySQL 的，全默认写出的配置是 `DB_ENGINE='postgresql'` + `DB_PORT='3306'`，`prepare` 必失败。修：先问后端再按后端给主机提示与端口（复用 `database_vendor()`），新增 `DATABASE_DEFAULTS` 一张表，全仓库不再有第二份后端端口字面量；测试补断言 `DB_PORT` 与提示文本。
- **N-03 PG 没有 connect_timeout，且 statement_timeout 卡住迁移**：PG 侧没有连接超时（MySQL 有 5 秒），库不可达时按 OS TCP 超时挂住；`statement_timeout=30000` 只在 `manage.py test` 时豁免，`migrate` 和 `deploy.setup prepare` 都带它——0095 建 51 个 GIN 索引在大表上超过 30 秒会被 `QueryCanceled 57014` 取消并整事务回滚。修：加 `connect_timeout: 5`；豁免范围扩到 `test`/`migrate`/`makemigrations`，读不到 argv 时不豁免（waitress 形态仍保留上限）；`prepare()` 在迁移前显式 `SET statement_timeout = 0`。
- **N-04 失败路径棘轮对「整目录消失」静默放行**：基线里有的目录从当前结果消失时按 `0/0` 比较，`0 < 0` 为假 → 放行。删掉 `tests/frontend`（1369 条断言）能让棘轮保持绿色，而新增目录没基线反而会红，两个方向不对称。修：目录消失或断言数为 0 判失败；空测试树直接判失败；补 4 条自检。
- **N-05 依赖审计把「审计自身崩溃」吞成绿色**：`continue-on-error` 的初衷是 CVE 不阻塞主矩阵，实现上把 pip-audit 崩溃/网络失败也一起放过，审计长期失效时 CI 仍全绿。修：拆成两步，第一步只跑并写退出码，第二步判 job——审计没跑完就红，查出 CVE 仍绿。判据不能用「报告非空」，因为干净时报告就是 0 字节而崩溃可能留半截报告，改成解析漏洞表格。
- **N-06 demo 默认引擎与文档三处互相矛盾**：`deploy/demo.py` 默认 `mysql` 而 settings 默认 `postgresql`，docstring 还写「永远是 SQLite 演示库」，README 又说演示库要先设 `DB_ENGINE=sqlite`。修：`demo_engine()` 与 settings 对齐，docstring 与 README 改成真实行为。

### 失败路径棘轮的判据修正
- 原来比占比（交叉相乘），会因为**正常新增测试**稀释分母而误报：这轮 `tests/architecture` 失败路径断言从 60 涨到 61，但新增的成功路径断言更多，占比从 12.7% 降到 12.6%，被判成退步。
- 改成比**绝对条数**：分母增长是开发的自然结果，只有失败路径断言真的减少才拦。基线已同步。

### 拓扑：查清「终端连在路由器上」的成因（方案见 docs/topology.md）
- `_orphan_parent` 用 `tier` 最小兜底，而 `firewall/router` 的 tier 是 0（出口层）→ 所有没有证据的终端都挂到路由器。方向反了：孤儿应找最靠近它的接入层。
- `_site_hint` 只读 `device_name` / `ip`，而 `Computer` 这两个字段都不存在 → PC 的场地恒为空，场地过滤对 PC 是死代码，`_orphan_parent` 退化成全库挑。
- 网段推断比较的是设备的**管理 IP 段**，真实企业网管理 VLAN 与数据 VLAN 不同，交集为空；`overlaps` 也不等价于「地址在网段内」。
- MAC 表证据为 0：17 条巡检的 details 里没有 `mac_table` / `arp_table`，采集器根本没采。
- 本轮只做诊断与方案，未改拓扑代码。详见 `docs/topology.md`。

### 默认数据库后端改为 PostgreSQL
- `net/settings.py` 的 `DB_ENGINE` 默认值从 `sqlite` 改成 `postgresql`：主线已经是 PG，漏设这一项时不该静默落到 SQLite。写错值仍然直接启动失败（`ImproperlyConfigured`），不会降级。
- `deploy/setup.py` 的 `configure` 生成的新环境文件默认 `DB_ENGINE=postgresql`，与 `.env.example` 和上面的默认值对齐；`deploy/README.md` 相应改成「要 MySQL 就自己改这一项」。
- 本机开发环境的根 `.env` 已切到 PG（`DB_ENGINE=postgresql` / `DB_PORT=5432` / `DB_USER=postgres`），`deploy.demo` 现在默认连 PG 的 `net-test`。
- `.env` 里 `DB_USER` 与后端绑定：`root` 是 MySQL 的管理员账号，PG 上不存在，切后端时要一并改。

### 依赖审计：崩溃不再算绿
- `.github/workflows/dependency-audit.yml` 拆成两步：第一步只负责跑 pip-audit 并把退出码写进 `$GITHUB_OUTPUT`（自身 `continue-on-error`），第二步读退出码和报告给 job 下结论。审计没跑完（崩溃/网络失败，报告里没有可解析的漏洞表格）→ 第二步 `exit 1`，job 红；跑完了（干净或查出 CVE）→ job 绿，结论写进 job summary。
- 判据从「报告文件非空」改成「报告里能解析出漏洞表格」（`Name | Version | ID |` 表头 + 至少一行数据）：pip-audit 的 markdown 格式在干净时报告就是 0 字节（`No known vulnerabilities found` 只打到 stderr），而崩溃也可能留下非空半截报告，用文件大小两种都会判错。

## 2.54（2026-12-06）

### PostgreSQL 一键建库
- `provision_database()` 按 vendor 分派，MySQL 语句原样保留，PG 走新增的 6 个函数：`CREATE ROLE`（存在则 `ALTER ROLE`）、`CREATE DATABASE ... OWNER ... TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'`、用应用账号连回目标库执行 `GRANT ALL ON DATABASE` + `GRANT ALL ON SCHEMA public`（PG 15+ 起 public schema 不再默认可建表，缺这条迁移会失败）。
- 幂等：角色/库已存在时重跑输出 `Reusing`；owner 不是应用账号时在改动任何东西之前停下并给出 `ALTER DATABASE ... OWNER TO` 的具体命令。管理员提问按后端切换（PG 问 `postgres` 且不问来源主机），失败提示区分「缺 CREATEROLE」「服务连不上」「owner 不符」。
- 真机验证过建号建库授权、新账号 CREATE TABLE/INSERT/SELECT、幂等重跑、三条失败路径。

### 依赖审计
- 新增 `.github/workflows/dependency-audit.yml`：push 与 workflow_dispatch 触发，独立文件所以手动跑只跑审计本身；`continue-on-error` 不阻塞主测试矩阵，结果写 job summary，并用「有没有报告文件」区分「查出漏洞」和「pip-audit 崩了」两种退出码 1。
- **审计对象是 `requirements.lock.txt` 而不是 `requirements.txt`**：CI 实际安装、生产实际部署的都是 lock，审计它才覆盖传递依赖的精确版本。换过来之后立刻查出 `multidict 6.7.1` 的 `PYSEC-2026-4244`，已升到 6.9.1（`pip check` 无破损）。
- 不加发布流水线：仓库没有 Dockerfile 也没有把自身打包的配置，部署是现场放代码再跑 `deploy/setup.py`，CI 里加 release 只能把 tag 回显一遍。

### 失败路径棘轮
- 新增 `tests/architecture/failure_path_ratchet.py` 与基线 json：按目录统计失败路径断言占比，低于基线退出 1，新目录没有基线也失败；`--update` 更新基线且变化会进 diff。比较用整数交叉相乘，不用浮点。
- 补 17 条前端失败路径用例（`collection_preview` 5、`people_modal` 3、Vue 页面加载 6、AI 对话 3），覆盖 403/登录跳转、响应体非 JSON、非 2xx、fetch 抛异常、`finally` 复位提交态、删除失败复位等。每条都验证过「删掉对应 catch 会红」。
- `tests/frontend` 按断言口径 4.1% → 5.7%（JS 部分 6.0% → 8.2%）。注意两套口径不可直接比：报告的 15.7% 是 Django 用例级，棘轮是断言级且含 JS 用例（全仓 10.7%）。

### 长函数评审
42 个超 80 行函数逐个过：**拆 11 个**，**留 31 个**并写明理由。

| 函数 | 文件 | 行数/分支 | 拆分后 |
| --- | --- | --- | --- |
| `complete_topology_batch` | net/topology/service.py | 195/31 | 22/3 |
| `_enqueue_task` | net/inspections/queue.py | 181/30 | 58/3 |
| `task_detail_payload` | inspections/task_payload.py | 175/21 | 31/3 |
| `_execute_claimed_task` | net/inspections/worker.py | 161/33 | 63/9 |
| `TaskRun.clean` | net/models/tasks.py | 156/68 | 80/23 |
| `import_csv` | net/data_exchange/inventory_csv.py | 139/31 | 24/4 |
| `_execute`（域控客户端） | net/domain/client.py | 127/26 | 27/8 |
| `_run_target` | net/inspections/worker.py | 114/23 | 24/5 |
| `device_form` | assets/forms.py | 110/24 | 16/3 |
| `evaluate_device_issues` | net/inspections/device_issues.py | 105/29 | 26/6 |
| `domain_group_members` | domain/memberships.py | 93/26 | 36/7 |

留下的 31 个是「顺直数据装载」（`_seed_networks` 161 行只有 4 分支）、单职责 context 组装、一次性运维脚本。其中 8 个分支密度不低，标为下一轮再议（`CollectionSettingsForm.__init__` 25 分支列在首位）。

## 2.53（2026-12-06）

### PostgreSQL 上启用向量检索（pgvector）
- 之前 embedding 是硬编码 MariaDB 专有：迁移只有 mysql 建 `VECTOR(1536)`，探测第一行就是 `if connection.vendor != "mysql": return False`。装好 pgvector 也不会自动启用。
- 改成按能力探测：后端是 mysql/postgresql + 表里真的有 `embedding` 列（introspection）+ 距离算子可用（PG 查 `pg_extension` 里有 vector，MariaDB 要 `mysql_is_mariadb`）三条同时成立。SQLite 永远 False。
- 新增 `ai_assistant/migrations/0009_pgvector_embedding.py`：PG 上先查 `pg_available_extensions` 有没有 vector，有就 `CREATE EXTENSION IF NOT EXISTS vector` 再建 `vector(1536)` 列；扩展不可用时在 migrate 输出里打提示并说明装好后的补列命令，不静默成功。反向只 DROP 自己建的列，不动扩展（服务器级能力，可能别的库共用）。0001 未改。
- 距离表达式按后端分派：MariaDB 保持 `VEC_DISTANCE_COSINE(embedding, VEC_FromText(%s))` 一字不改；PG 用 `embedding <=> %s::vector`。写入同理。`_column_dims()` 补了 PG 分支。
- 已在真 PG 18.6 + pgvector 0.8.7 上实测：`embedding <=> '[...]'::vector` 对同向向量距离 0.000000、正交 1.000000；回滚 `migrate ai_assistant 0008` 再前滚也通过。

### 台账文本搜索加 pg_trgm 索引
- 8 张台账表 51 个文本搜索列建 GIN 索引。**索引必须建在 `UPPER(col)` 表达式上**：Django 的 `icontains` 在 PG 上生成 `UPPER("col"::text) LIKE UPPER('%x%')`，左值是表达式，裸列索引根本不会被考虑（实测 4.648ms → 4.491ms，没快）。
- 改成表达式索引后 20000 行实测：`Seq Scan 4.648ms / buffers 805` → `Bitmap Index Scan 0.072ms / buffers 8`。
- 已知边界：pg_trgm 的 trigram 至少 3 个字符才存在，所以「研发」「交换」这类**两字中文筛选仍然全表扫**（实测 5.732ms）；几百行的小表优化器仍选 Seq Scan，那是按成本选的正确行为。要覆盖两字查询得换 pg_bigm 或全文检索，属独立选型。
- 迁移只在 postgresql 执行，MariaDB/SQLite 一句 SQL 都不发；`CREATE EXTENSION` 失败时抛带「用有权限账号执行后重跑」提示的错误，不静默降级成「跳过索引也算成功」。
- 索引写放大的取舍：`net_computer` 每次上报会更新多列，11 个 GIN 索引跟着更新。当前库是 0 行所以成本为零，上量后如需收窄只删 `TRIGRAM_COLUMNS` 里的条目即可。

### 翻页/排序后结果条数提示同步
- 工具栏的「共 N 条，当前显示第 X–Y 条」是服务端渲染的，和 Vue 岛的宿主是兄弟节点；岛翻页/排序只换表体，那条提示永远停在首屏。通用表格页更彻底——`showToolbar: false` 让岛根本不渲染工具栏，同一个 bug。
- 修法：把 JS 那份文案提成 `summaryText()` 单一实现（服务端模板的格式不变，不写第三份 copy），新增 `writeResultSummary()` 通过 `closest('[data-table-workspace]')` 找到本工作区的提示并写回，`showToolbar=false` 的页面和告警页各自在状态落地后调用。
- 浏览器实测：下一页 21–40、上一页回 1–20、排序后总条数不变、页码跳转 41–60、每页 50 条显示 1–50 且总页数变 /5，全部同步。

### PostgreSQL 一键建库建号
- `deploy/setup.py` 的 `provision_database()` 原来不管后端都发 MySQL 语法（`CREATE USER ... IDENTIFIED BY`、`GRANT ... TO user@host`、`FLUSH PRIVILEGES`），PG 上只能停在一句「手工建库」。现在按 `database_vendor()` 分派到 `_provision_mysql` / `_provision_postgresql`，两条路径各写各的方言，不共用模板。
- PG 路径：`CREATE ROLE ... LOGIN PASSWORD`、`CREATE DATABASE ... OWNER ... ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C'`（与 docs/database.md 的排序规则一致），建库后用应用账号连回目标库执行 `GRANT ALL ON DATABASE` 与 `GRANT ALL ON SCHEMA public`。PG 15+ 的 public schema 默认不给普通角色建表权限，缺最后一条 `migrate` 会直接失败。
- 幂等：角色已存在改走 `ALTER ROLE ... LOGIN PASSWORD` 重设密码，库已存在则复用 owner，重跑输出 `Reusing ...`；库存在但 owner 不对时在动角色之前就停下，并给出 `ALTER DATABASE ... OWNER TO ...` 的修法。权限不足（SQLSTATE 42501）与服务不可达各有指向具体下一步的报错。
- 工具语句不接受 psycopg 的绑定参数（`PASSWORD $1` 会语法错误），标识符和密码字面量统一用 `psycopg.sql.Identifier`/`Literal` 在客户端引用。
- `ensure_database_interactively()` 的提问按后端切换：PostgreSQL 默认管理员 `postgres`、不问 MySQL 的「来源主机」；`prepare()` 连不上时的提示也不再让人手工建库。
- 已在真 PG 18.6 上跑通建号+建库+授权+新账号 `CREATE TABLE`，并验证幂等重跑、owner 不符、缺 CREATEROLE、服务不可达四条路径；探针库 `net_deploy_probe*` 用完即删，`net` / `net-test` 未动。

## 2.52（2026-12-06）

### 拓扑快照缓存，资产写入即失效
- `/operations/overview/` 与 `/operations/overview/data/` 每次请求都重建整张拓扑（18 条 SQL、42 KB、0.3 秒），而前端在轮询同一个接口。新增 `topology/snapshot_cache.py`：缓存展开后的 `topology` 部分，`generated_at` 仍每次重算。
- 失效不走「查最大更新时间」——四个资产表都没有 `updated_at` 之类的版本列，签名做不出来。改成 `post_save`/`post_delete` 上直接清 key，再留 15 秒 TTL 兜底 `bulk_create`/`bulk_update` 与进程外写入。降级快照（`_safe_region` 接住的 `DatabaseError`）绝不进缓存。
- 两个实现细节：信号的 receiver 必须 `weak=False`，否则它是 `connect()` 的局部函数，返回后就被 GC 掉、信号静默失效；探测失败的后端在进程内不再重试，否则每次资产保存都要吃满 Redis 的 0.2 秒连接超时。

### Worker 取目标改成分批
- 原实现把队列里所有目标一次性读进内存，再对每个目标做一次「已提交集合」的线性检查，队列长时是 O(n²) 扫描。提交循环的 `list.pop(0)` 也换成 `deque.popleft()`。
- 取目标改成键集分页（`created_at` + `pk` 上界），每批 `TARGET_BATCH=200`，峰值内存降到 O(批大小 + 并发)；域控任务保留一次性物化，因为「同一个 DN 不能并发两个目标」的判定需要看到全部候选。
- 没有用 `QuerySet.iterator()`：未消费完的 SELECT 会占着 SQLite 的共享锁，挡住采集线程的写入。

### 失败路径测试补齐 dashboard
- `tests/dashboard` 原来 191 条断言里只有 1 条在测失败路径。新增 `test_operations_failure_paths.py`：三个 region 各自降级只影响自己、数据接口与页面在拓扑降级时仍是 200、快照缓存的 `get`/`put`/`delete` 失败都 fail open 且日志与响应不含 DSN、IP 查询的空值与纯空白、节点详情的三个 404 分支。每条都验证过「把实现里对应的 `except` 删掉就会红」。
- 顺带修：`/operations/overview/node/<id>/` 对格式非法的 pk 返回 500 —— pk 来自 URL，四个模型主键都是 `UUIDField`，非法值在查询求值阶段抛 `ValidationError`，而视图只对 `model is None` / `not pk` / `asset is None` 抛 `Http404`。现在一律 404。

### 告警策略保存后落在刚保存的策略上
- 「保存后停在刚才那条」只在 keep-open 分支生效；带 `data-form-ajax-stay-open` 的表单保存成功直接 return，把服务端 JSON 里的 `redirect` 丢掉，于是新建策略保存后弹窗仍停在「新建」，再点一次保存会重复建一条同名策略（`AlertPolicy.name` 不唯一）。
- 现在 stay-open 分支会用 `AppModalTransport.navigate(..., {force: true})` 跳到 `redirect`，`force` 绕过草稿复用，否则弹窗会拿回保存前那份内容。

### 任务列表的行操作与行 id
- 任务行接口 `/api/v1/task-runs/` 一渲染就 500：`_task_actions` 要的是 user，视图却把 `is_admin()` 的布尔值传进去，`can_cancel_task` → `user.is_authenticated` 直接 `AttributeError`。排序和翻页都走这个接口，所以点表头或翻页都会「请求失败（500）」。
- 任务、PC 日志、PC 异常三页的 `row_payloads` 都没传 `row_id`，行渲染出来没有 `id`，勾选框变成 `value=on`（影响批量操作），「查看详情」也点不动。
- 任务详情的动作标了 `detail_modal: True`，但任务表没有 `detailBase`，前端 `openDetail` 拿不到就静默 return。任务详情本来就是独立页面，去掉这个标记改回跳转。

### 代码质量收拾
- ruff 规则从只开 F 扩到 F + B + SIM，存量 172 处清零（SIM117 49、B023 33、B905 19 等），只留 1 处 `noqa: SIM115`。E 系列故意不开：单 E501 就有 5586 行超长。
- `table_query.py`（377 行）按职责拆成 `table_query_params.py`（117 行，从 request 读输入）与 `table_query_apply.py`（237 行，把状态作用到数据），原文件留 43 行 re-export；`schedules.py` 拆出 `target_rules.py`（21 行）。
- 消除 `net` 对 `index` 的反向依赖：`table_registry` 下沉到 `net/infrastructure/table_definitions.py`（旧路径 re-export），`table_csv` 只留纯导出 `export_csv(rows, filename)`，过滤与选列回到 `index` 侧。新增 AST 测试断言 `net` 不再 import `index`。
- 删掉 `deploy/linux/systemd/` 里会和 `install.sh` 生成的 unit 漂移的两份参考 unit，README 改为说明生成的 unit 长什么样。
### lint 从只查 pyflakes 扩到 B 与 SIM
- `ruff.toml` 的 `select` 从 `["F"]` 扩成 `["F", "B", "SIM"]`：这几类才是这个仓库真正回归过的地方（flask8-bugbear 的循环变量闭包、assertRaises 过于宽泛、raise 丢失原始异常；flake8-simplify 的可合并判断与 suppressible-exception）。
- 存量 172 处一次清完：SIM117 把嵌套 `with` 合并成单个括号形式 49 处、B023 把循环内闭包改成默认参数绑定 33 处、B905 补 `strict=` 19 处、B904 补 `from exc` 5 处、B017 按被测代码实际抛出的类型收窄 4 处，其余为 SIM102/B018/B025/B007/SIM105 等。只有一处保留 `# noqa: SIM115`（`SpooledTemporaryFile` 交给 `FileResponse` 持有，包进 `with` 会在返回前关掉它，响应体变空）。
- E 系列（E4/E7/E501）仍然不开：E501 一项就有 5586 处长行，全量修会重排超过 5000 行，把真实改动埋掉。这条取舍写在 `ruff.toml` 的注释里。

### 数据库主线改为 PostgreSQL，MySQL/SQLite 保持兼容
- 维护者决定以 PostgreSQL 为主库，MariaDB/MySQL 与 SQLite 继续兼容，切换仍只改 `DB_ENGINE`。`net/settings.py` 的 postgresql 分支从「能运行但没有任何测试覆盖」变成 CI 主档。
- `deploy/setup.py` 的 `database_ready()` 按后端分派：PostgreSQL 用 psycopg 探测（连接超时 3 秒，不让准备阶段卡死），MySQL 保持 MySQLdb，不可达或 SQLite 一律返回 False；`ensure_database_interactively()` 不再把非 MySQL 后端直接判成不可用。准备阶段连不上 PG 时提示手工建库建号后重跑，不去执行 MySQL 的建库语句。建库/授权 SQL 仍是 MySQL 专属，未在真 PG 上验证。
- `.env.example` 默认值改成 `DB_ENGINE=postgresql`、`DB_PORT=5432`，MySQL/MariaDB 段改为注释备选；`DB_DEMO_NAME` 与测试库的说明跟着改成两种引擎都适用。
- CI 改成数据库矩阵：PostgreSQL 18（带 healthcheck，集群按 `LC_COLLATE 'C'` + UTF8 初始化）跑 3.12/3.14 完整套件；MariaDB 12 保留 3.14 一档；SQLite 3.14 一档只验证配置与迁移状态——`net.0044_access_records` 在 SQLite 上建表重建会失败，迁移落不了地，套件暂时跑不起来。
- 文档同步：README 的部署前置条件、`DB_ENGINE` 说明和依赖表，以及 docs/database.md、docs/architecture.md、deploy/README.md。

### 就绪端点补上 Worker 与队列状态
- `/healthz/` 原来只 `SELECT 1`，Worker 挂着时照样返回 200，任务只会一直排队。现在响应里带 `worker`（running / stopped / unknown，按角色锁判断）与 `backlog`（排队超过 15 分钟的目标数）。
- Worker 停止**不改变 HTTP 状态**：Web 与 Worker 可以分开部署，把 Web 的就绪绑到 Worker 上会让负载均衡摘掉还能正常用数据库的节点。要告警就按 `worker` 字段告警。

### 日志补上 Django 与 Worker
- `LOGGING` 原来只配了 `net` 与 `index`，`django.request`（4xx/5xx）和 `django.security` 没有 handler，会掉到 Python 的 lastResort（只到 stderr、没有格式），和业务日志不在同一个落点。现在接同一个 console，级别 WARNING。
- 直接 `run_task_worker`（不经部署脚本的日志重定向）时，`net.inspections.worker` 也接上同一个 handler。

### 许可
- 补 MIT LICENSE，README 增加「许可」一节。

## 2.51（2026-12-05）

### 配置弹窗交互统一
- 告警策略、巡检配置、PC 分析配置三个多记录弹窗统一成「配置下拉 + 删除在右 + 默认不可删 + 取消/清空/保存」：默认配置取该项目最早创建的那条，不传参数时也落在它上面，避免「看到的那条」和「不能删的那条」是两个。
- 弹窗底部按钮统一为 取消 / 清空 / 保存。PC 弹窗原先的「保存 API 配置」「重置采集令牌」下沉到 01 区块内部，「保存分析与定时配置」就是底部的「保存」。
- 「清空」清的是字段、不清「在编辑哪一条」：配置下拉保持当前选中，csrf / policy_id / profile_id 这些 hidden 字段保留，清完还得点「保存」才写库。清空后不退出弹窗。
- 保存后不再关闭弹窗，直接在弹窗内提示成功或失败。
- 去掉配置方块上的序号。PC 弹窗原来排成 01 → 04 → 05，中间断档（02/03 的字段早并进别的方块），序号本身不带信息。
- 修掉巡检配置弹窗的一个老问题：删除表单原来嵌在弹窗标题栏里，会把保存表单提前闭合，导致底部「保存」不属于任何表单。

### 告警策略支持多选渠道
- 具名策略和默认策略一样可以勾多个通知方式，每个渠道各配一套模板与等级。原来保存入口写死「一条策略只能选一个通知方式」，同一个模型两套规则。
- 「继承默认模板」改称「用默认模板」，行为不变：某渠道模板不选就用默认策略里的通用模板，选「不发」才是关掉这一类通知。巡检/PC 配置里的「继承默认告警策略」同步改称「使用默认告警策略」。

### 修掉两个让配置存不上的问题
- 巡检项目在「全部设备」范围下被整组禁用：定时目标范围的联动按所选设备算「适用项目」，范围是全部设备时没有具体设备、适用集合为空，于是把表单里所有巡检项目设成 disabled。disabled 的复选框不随表单提交，保存必然报「巡检项目：该字段是必填项」，怎么勾都没用。现在只在「指定设备」时收窄。
- 配置保存失败时说明是哪个字段。原来只拼错误消息、不带字段名，二十多个字段全靠猜。

### 键鼠不可见处：告警页与部署
- 告警页入口按钮「默认告警策略」改名「告警策略配置」，与弹窗标题一致。
- 告警策略下拉切换不再整页刷新（列表、滚动位置、筛选条件不再被冲掉）。
- 新增匿名只读 `/healthz/` 就绪端点（数据库不可用时回 503），一键部署的探活改为请求它并额外检查 Worker 角色锁——原来只请求登录页，登录页不查库，数据库挂了探活照样 200。

### 安全
- AI 服务地址校验统一到两个写入口（配置页与提供商页），非法地址回 400 字段错误而不是 500；`ftp://` 之类的协议不再能存进去并激活。
- 密钥导出文件写完后显式设 0600（原来只在创建时生效，覆盖已有文件会保留旧权限）。
- 建库脚本的应用账号默认 `localhost` 而不再 `@'%'`，并交互询问来源主机。
- 登录失败计数改用共享缓存（Redis），取不到时回落进程内缓存，本地无 Redis 行为不变。
- HTTPS 加固开关漏开由 `net.W002` 检查项告警（`NET_PUBLIC_BASE_URL` 是 https 却漏开安全 Cookie / SSL 重定向 / HSTS，或只开了一部分）。默认值不变，本地 demo 不受影响。
- paramiko 5.1.0 / netmiko 4.8.0（修 GHSA-r374-rxx8-8654）。

### 性能
- 设备巡检问题明细改为在 SQL 里筛选排序分页，页面只读当页，CSV 导出不再只导当前页（原来超过 20 条会丢数据）。
- 任务认领恢复过期任务改成每 20 条一批独立提交，认领事务里只留候选查询；支持的后端用 `SKIP LOCKED`，锁范围不再随目标数放大。
- 表格导出按实际列推导 `select_related`，外键列不再逐行回查。
- 告警状态读写改成一次锁读 + `bulk_update`，维护窗口每目标只查一次。
- AI 关键词检索在 SQL 里算命中数并 `LIMIT`，不再把全表正文拉进内存。
- 告警投递结果筛选的去重只落在主键上，不再把整行塞进临时表。
- 任务详情的人工介入判断改为带 JSON 路径过滤的存在性查询。

### 测试与工程
- CI 接入覆盖率统计，并对 worker / queue / alerts / exports / pc upload / xml_safe / task_payload 设模块级下限。
- CI 增加 Python 3.12 矩阵档（原来只测 3.14，README 承诺 3.12+）。
- 7 个 PowerShell 脚本接入 CI（`tests/agents/*.ps1` 通配执行，新增脚本自动纳入）。
- 补上 PC 上传端点异常分支、XML 外部实体、三条敏感路由的权限与 CSRF、任务详情 payload 的用例。
- 新增文档链接自检：README 与 `docs/**/*.md` 里的相对链接必须真实存在；架构文档的应用清单与实际 `INSTALLED_APPS` 对齐。
- README 的前端测试命令与 CI 拆开的两步一致。

## 2.50（2026-12-05）

### 策略弹窗的渠道联动与二次确认表单不再整页刷新
- 策略弹窗里「模板与等级」原来把每个渠道各渲染一组输入框、全部同时显示：选了钉钉，邮件和飞书的模板框也摆在那里，不知道该填哪一组。现在只显示所选通知方式那一组，其余隐藏并禁用（不会连带提交）。
- 保存策略后停在「新建」空表单，看不到刚存的那条。现在保存后落在刚保存的策略上。
- 保存/删除策略后策略库列表不更新，得刷新页面才看得到。现在这一块就地更新。
- 带二次确认的表单（策略删除等）确认后走的是原生提交，整页刷新。根因在 confirm_dialog 提交后 form_ajax 会跳过带 data-confirm-message 的表单；现在确认框给表单打标记，ajax 接手。这一条影响所有带二次确认的删除操作，不只策略。

### 告警策略的归属权限与两处体验修复
- 告警策略新增「创建人」：管理员只能修改自己建的策略，超级管理员不受限；老策略没有归属人，只有超级管理员能改。删除仍然只有超级管理员可以做（默认策略永远不能删）。新增迁移 `0092_alert_policy_created_by`。
- 不是自己建的策略，列表里标注「由谁创建，只有创建人或超级管理员能改」，弹窗变成只读：控件禁用、保存按钮不显示。
- 通知模板补上「设为默认」按钮。原来只有「默认模板不能删除，先把别的模板设为默认」这句提示，却没有把模板设为默认的入口——那条路是死的。现在可以把任一模板提升为默认，同类的其他模板自动让位。
- 切换通知模板时，如果当前模板有没保存的修改，先弹确认再切；取消则下拉拨回原来那条。原来是直接换内容，改了半天的正文会静默丢失。

### 告警策略改成「先配策略，任务选策略」
- 告警页新增策略库，一条策略 = 一个或多个通知方式 + 每个渠道的汇总模板和单设备模板（各一个，都可以留空）+ 单设备起始等级；可以新建、编辑、删除。删除前二次确认，删完留在页面上；默认策略不能删，只能改。
- 默认告警策略变成「全局通用模板 + 默认渠道」：它给出两套通用模板和等级，同时决定「没单独选策略的任务默认发到哪些渠道」。
- 具名策略里模板留空表示继承默认策略的通用模板；显式选「不发」才是关掉这一类通知。三者（继承 / 自定义 / 不发）在库里有三种不同状态，不会互相混淆。
- 巡检配置、PC 分析配置弹窗的「告警方式」从「勾渠道 + 每个渠道各选模板」改成「从策略库里选一条」，留空 = 继承默认策略。
- 方向反转：告警策略不再挂在配置上，改成配置持有可空的 `alert_policy` 外键，多条配置可以共用同一条策略。原 `AlertPolicy.inspection_profile` / `analysis_profile` 及其唯一约束删除，新增迁移 `0090_alert_policy_on_profile`、`0091_alert_policy_default_templates`。
- 入队快照在入队时就把继承解析好，只记录真正要发出去的「渠道 + 模板」；改用快照后，策略再改也不会影响已入队任务。
- 顺带修掉 `AlertEvent._validate_scope` 仍读已删除的 `AlertPolicy.profile_id` 导致的崩溃：只要配置上选了策略，设备告警和任务汇总就会抛 `AttributeError`。现在按「默认策略，或该配置自己选中的策略」判定。

### 单设备告警可以按问题等级过滤
- 告警策略里每个渠道的「单设备告警模板」旁边新增「从什么等级开始发」：提示及以上 / 警告及以上 / 仅严重。低于所选等级的单设备告警不建投递，也就不发。
- 判定看这一轮要发的最高等级：一批里只要有一条严重就会发，全是提示就不发。汇总报告不受影响，它仍然按配置直接发。
- 新字段 `AlertPolicyRoute.min_severity`（默认「提示及以上」，老策略行为不变），入队时跟随路由快照一起冻结，改策略不影响已入队任务。新增迁移 `0089_alert_route_min_severity`。

### 配置与任务的权限管理
- 巡检配置、PC 分析配置新增「创建人」：管理员只能修改自己创建的配置，超级管理员不受限；老数据没有归属人，只有超级管理员能改。
- 巡检配置与 PC 分析配置弹窗新增「删除」按钮，删除前二次确认、删完留在弹窗里。删除只有超级管理员可以做。
- 任务新增「发起人」：中断任务时，超级管理员可以中断所有任务，其他管理员和普通用户只能中断自己发起的；定时和命令行发起的任务没有发起人，只有超级管理员能停。任务详情和列表里的「结束任务」按钮按同一规则显示。
- 新增迁移 `0087_profile_created_by`、`0088_task_run_requested_by`。

## 2.00 – 2.49（2026-11-23 ~ 2026-11-29）

这 47 个版本是密集的小版本迭代（多数一天内连发多个，版本号跟着每个小改动走），逐条细节见 git 历史与各自的提交信息。要点：

- **2.47** 每日提问上限与提问最小间隔原来只能改环境变量并重启：NET_AI_DAILY_QUESTIONS、NET_AI_MIN_INTERVAL_SECONDS…
- **2.46** 全部 sh / ps1 脚本的逐行审查（16 个文件，两轮只读审查 + 本机双引擎实测），修掉会挂的、会静默丢配置的、和测试自身失效的。
- **2.45** 健康检查报告（2026-11-28）三条 P1 与版本滞后的修复。
- **2.44** MAC 归属的归一化正则写成 r'[,s;]+'（s 而非 \s），空格分隔的多个 MAC 整串
- **2.43** 终端挂接原来只有两级证据：LLDP 物理发现的直连，和「同网段猜一个」。中间那一级——
- **2.42** 「停用」原来的语义是空的：它只在设备列表的默认筛选和总览计数里生效，拓扑照样
- **2.41** 上一版把库存的脏值洗了，但洗只解决存量——新写入还是能塞进任何字符串。这一版把入口堵上。
- **2.40** h3 和「配置备份」两条线索追下去，根子是同一件事：台账的厂商、设备类型一直是自由
- **2.39** 发布 2.38 之后发现的两处。
- **2.38** 前端全量审查：一个 P0、九条 P1、三十余条 P2，共 45 处。
- **2.37** 运维总览的两处界面问题。
- **2.36** 这一版是域控流程的专项：四路并行审查覆盖了连接、同步、写操作、成员关系、
- **2.35** config_info 是入队时强制加的每日配置备份，但原生配置只支持 Cisco 和 H3C。
- **2.34** 收窄目录搜索范围不再误停用范围外账号。原来 Domain_Account.objects.exclude(
- **2.33** 「能力不支持」不再降级巡检状态：弱电、sangfor、未注册厂商返回
- **2.32** API 配置弹窗的「模型服务」和「服务端点」合并成一张通栏卡片，不再左右并列；
- **2.31** 用户提问靠右、蓝边框；AI 回答靠左、灰边框；被拦截换警示色。
- **2.30** fmtTokens 带参数却放进了 computed，Vue 渲染直接报错，
- **2.29** Message 加 latency_ms，client.chat() 用 time.monotonic() 记往返耗时。
- **2.28** .ai-chat__composer-bar 只有 371px 宽，整条缩在右边，统计跟着跑到右侧。
- **2.27** 输入区左侧下拉直接列出所有已配置的模型服务，选中即切换，
- **2.26** 新表 AiProvider：名字、Base URL、密钥密文、对话模型、向量模型、
- **2.25** 新接口 POST /api/ai/retrieve_test/，管理员专用。传一句查询，
- **2.24** Message 加 prompt_tokens / completion_tokens。client.chat() 改成
- **2.23** AiSetting 加 models_text：可用模型列表，一行一个。设置弹窗里
- **2.22** 消息区与页面同底色，去掉了那块浅灰圆角背板。
- **2.21** 去掉卡片外层：消息区不再画边框、铺底色、加圆角，内容直接落在页面上。
- **2.20** 表格导入改成选文件：<input type="file"> 上传 CSV / TXT / TSV，
- **2.19** RAG_BACKEND 增加 hybrid，并设为默认：向量路与关键词路都跑，
- **2.18** 页面从拓扑页的深色壳换成普通页面风格：header.page-heading + card surface-card，
- **2.17** 新 app ai_assistant：Conversation / Message / KnowledgeDoc 三张表，
- **2.16** 这一轮是拓扑页的一次连续改造，按改动性质归为一条，不再拆成多个版本号。
- **2.15** IP 台账弹窗里的 iframe 显示禁止图标：Django 默认 X-Frame-Options: DENY，
- **2.14** 拓扑工具栏的放大、缩小、适应屏幕、重置、IP 查询全部失效：app.js 里一条
- **2.13** 拓扑工具栏「IP 查询」是粗体、「IP 台账」是常规体：两个元素的字号和高度
- **2.12** IP 查询结果卡片只在 DOM 里、肉眼看不到：它按文档流排在拓扑面板内，
- **2.11** 拓扑工具栏「IP 台账」与「IP 查询」字号、高度不一致：两条规则分别作用在
- **2.10** IP 台账并入网络拓扑页：工具栏「IP 台账」就地展开抽屉，内容仍是原来那份
- **2.08** 拓扑页工具栏的两个入口补齐并统一成按钮样式：「IP 查询」（按 IP 定位设备，
- **2.07** 任务·异常页切换方块后表格只有表头没有行：task_center_tabs.js 用 fetch 换掉
- **2.06** 域控页出现两份「批量目录操作」：上一版把操作栏插进每个面板，却没删掉
- **2.05** 任务详情弹窗的「任务结果记录」没有导出入口：table_section 的 export_url
- **2.04** 域控页的批量目录操作不跟方块走：操作栏原本只有一份、放在三个面板外面，
- **2.03** 拓扑页工具栏加「按 IP 定位」：输入 IP 回车或点「定位」，命中节点居中并高亮描边。
- **2.02** 工作区表格缺勾选列：workspace_table 的 selectAttr 默认值就是
- **2.01** 干净克隆里「下载 PC 采集器」会 500：发布产物不进仓库后，agents/pc/windows
- **2.00** 生产库补上遗漏的三个迁移（0073 outcome_key / 0074 device_type 中文 / 0075 access_report_con…

## 1.1.0 – 1.60（2026-11-17 ~ 2026-11-19）

项目早期的 16 个版本，逐条细节见 git 历史。要点：

- **1.60** 人员页按确认下来的形态重排：统计卡片在上，下面两个按钮切「人员列表 / 部门列表」，详情从右侧抽屉展开。
- **1.59** 人员页的三块内容真的并排了——上一版只是把它们堆在一起。
- **1.58** 修掉资产列表整片空白，并把同屏多表的分页筛选做全。
- **1.57** 同一实体的列表、统计、详情与专属操作面收进一个页面。
- **1.56** 域控对象与 PC 的分散入口收成页内页签。
- **1.55** 列表页加指标条，详情深链直接落在工作区里。
- **1.54** 资产列表改成 REST 驱动的 Vue 岛，并把详情收进右侧面板——点行不再跳页。
- **1.53** Windows 采集端填了巡检令牌、地址留空时，用的是内置 http://<IP>:9180/inspection——令牌在抓包里是明文，拿到就能伪造上…
- **1.52** inspection_task_queryset() 用 .defer() 排除了 parameters_snapshot 这个大 JSON 字段，而…
- **1.51** 健康检查报告里「立即」一档的七项。
- **1.50** 品牌标题改成「天枢」，下面一行小字是「网络巡检管理中心」。标题统一由 common/base.html 拼成「页面名 · 天枢」，页面只写自己的名字；登…
- **1.4.0** 原先在设备详情页单台新建，等于把"批量变更"拆成点开一台、填一次表。现在入口在列表页：勾选若干资产，点「加入维护窗口」，弹窗填一次起止时间与备注，就为每…
- **1.3.1** 只做一件事：域分组成员弹窗的选择状态迁到 Vue 岛屿（见下）。页面外观与提交行为不变。
- **1.3.0** IP 定位原先只是一个查询框。现在和台账合成一页：上面查“这个地址在哪台设备的哪个口被看到”，下面是对照表——网段、用途、VLAN、网关、DHCP 地址…
- **1.2.0** 巡检配置里的 concurrent_workers 只约束一个任务。两个巡检同时跑、或单个配置设得很高，就会把被巡检交换机的 VTY 打满，现场表现是大…
- **1.1.0** 命令行会话有 SSH 与 Telnet 两种传输，由设备的「命令行协议」二选一，互斥：同一个 Netmiko 会话只换传输层，命令表、分页处理和解析完全…

## 2026-10-05

### 设备与告警凭据加密存储

这些列此前是**明文**：网络设备 SSH 口令、SNMP 团体字与 SNMPv3 密钥、深信服 AC 共享密钥、
服务器与弱电设备口令令牌、域控绑定口令、告警 SMTP 口令与 webhook secret、飞书/钉钉 app_secret。
一次数据库读取泄露——备份被拷、账号权限过宽、一次 SQL 注入、运维导出一份库——就等于同时
交出整份清单。项目另外 5 处密钥早已用 Fernet，这里补上缺的部分。

复用 `DEVICE_BACKUP_ENCRYPTION_KEY`，未新增独立密钥。读写经 `EncryptedCharField` /
`EncryptedJSONField` 自动完成，界面与调用方无感知；JSON 只加密字符串叶子，保留文档形状。
迁移 0064 改列类型、0065 转存量明文为密文（可逆）。

> 注意：这把密钥因此从「只保护配置备份」升级为「能解开全网设备凭据」。**丢失即永久无法恢复**，
> 必须离线独立备份；Web 与 Worker 必须一致。轮换它会同时作废配置备份，如需分开轮换应改用独立密钥。

### 登录失败限速

按账号与来源双计数，登录成功立即清零，计数存在缓存里，不引入 `django-axes`。来源阈值默认 20、
故意宽于账号阈值 5：整个办公室通常共用一个 NAT 地址，等值阈值会让几个人输错密码就锁死所有人。
所有缓存读写都包了异常，缓存故障时放行而不是把所有人锁在门外。

### HTTPS 与 Cookie 加固开关

`NET_SECURE_COOKIES`、`NET_SECURE_SSL_REDIRECT`、`NET_SECURE_HSTS_SECONDS` **默认全部关闭**：
直连 HTTP 的部署一旦开启 SSL 重定向，整个站点会跳到自己无法服务的地址；浏览器对 `Secure` Cookie
是丢弃而不是降级；HSTS 客户端无法撤回。确认证书与代理转发就位后再逐项开启。

### MariaDB 时区表缺失告警

日期筛选一律用半开区间而非 `__date`，所以当前没有故障；但以后在 `DateTimeField` 上用 `TruncMonth`
或 `ExtractHour`，Django 会生成 `CONVERT_TZ(列, UTC, Asia/Shanghai)`，时区表为空时求值为 `NULL`，
筛选不报错、直接返回空。新增 `net.W001` 系统检查提示并给出导入命令；官方 `mariadb:12` 镜像同样不导入。

### 清理与工程卫生

- 删除 3 个死模板（无 view 渲染、无 include，唯一引用来自断言它们存在的测试）及对应断言。
- 清理 `runtime/`、`.task6-artifacts/`、`.worktrees/`、`demo-runtime/` 等磁盘垃圾约 374 MB。
- 修复 ACL 损坏的临时目录，`ruff check` 此前静默吞掉 `os error 5`、`ruff format --check` 直接 panic。
- 最低 Python 回到 3.12（Django 6.1 自身支持的最低版本）；CI 与 ruff 目标仍为 3.14。
- 与 `origin/main` 建立共同祖先，两条历史此前无共同祖先，一次 `push --force` 会抹掉远端提交。
## 1.0.0（2026-10-04）

### MariaDB / PostgreSQL 双数据库

`DB_ENGINE` 取 `mysql` 或 `postgresql`，正式环境和模拟环境共用同一份 `.env`，改一个值即可整体换库。
两种后端跑同一套迁移、同一套测试。`psycopg[binary]==3.3.6` 进入 `requirements.txt` 与锁文件。

为了让同一份代码在两个后端上行为一致，修掉了这些后端差异：

- `JsonKeyType` 补齐 PostgreSQL（`JSONB_TYPEOF(JSONB_PATH_QUERY_FIRST)`）和 SQLite 分支。
  用 `_FIRST` 是因为 `JSONB_PATH_QUERY` 是集合返回函数，放进 `CASE` 会报类型不匹配。
- 去掉三处 `select_for_update()` + 可空外键 `select_related()` 的组合（`DomainOperation.task`、
  `Schedule.people_source`、`Schedule` 的四个档案字段）。PostgreSQL 拒绝在外连接可空侧加锁。
- 设备配置备份的文件名在落库前剔除 NUL：MariaDB 收得下，PostgreSQL 报 `DataError`，Windows 本身也不允许。
- 告警策略的 upsert 按后端能力决定是否传 `unique_fields`。

### 域控同步纳入告警

域控同步失败此前不产生任何告警：告警白名单只认巡检和日志分析两种任务类型，而域控同步按 DC 配置分作用域，
既没有档案也没有可映射的外键。现在 `result_type='domain_sync'` 会生成 `execution.failure` critical 告警，
并在同步结果落库后立即评估，不用等 worker 下一轮。

### 人员自动同步纳入告警

和域控同步同样的漏网：`ALERTED_TASK_TYPES` 里没有 `people_sync`，人员自动同步失败不产生任何告警。
现在按同步源分作用域（`people_source`），同步结果落库后立即评估，不用等 worker 下一轮。

### 界面

域控连接设置页的「启用定时同步」改用与右侧间隔输入框一致的开关卡片样式。

## 2026-10-03

### 巡检项目按设备动态备注采集方式

巡检项目标签会显示该项目在**当前所选设备**上实际使用的采集方式，例如 `实时接口流量（SNMP）`、
`CPU（SNMP/SSH）`。备注随勾选设备变化，一台没选时清空。

口径跟着采集器走：网络用 `_network_item_plan`，服务器按 `server_type`，
弱电取 `_collect_auto` 的 SNMP → HTTP API → Ping 回退链首选，避免界面与实际路径不符。

### 设备类型标签统一中文

台账里存的是代码（`switch`/`camera`）或历史自由文本，弱电设备在列表、筛选、巡检配置、导入四处
显示不一致。现统一由 `device_type_label` 翻译，来源为 `SUBTYPES`。

### 折叠区块嵌在卡片里的白块

`foundation.css` 的裸 `details { background: #fafbfc }` 会在「SNMP 高级参数」这类玻璃卡片内部
刷出不透明底色。加 `.config-section-card > details { background: transparent }` 精准覆盖，不影响
其余 14 处独立 `details`。

### 巡检项目按所选设备动态显示

一台设备都没选时不再回退显示全部项目的并集，直接不显示任何巡检项目。

### 巡检配置「测试回显解析」不再刷新页面

改为 AJAX 提交并就地回显/报错，两处入口（模板配置、单设备覆盖）都已处理。

### 服务器巡检配置工具栏与代码整理

- 服务器不渲染厂商筛选，五列工具栏会拉伸「全选」按钮，补 `.target-device-picker__toolbar--no-vendor`。
- 删除 `index/devices/network/`、`index/devices/security/` 两个空壳包（零引用）。
- 弱电设备默认模板与网络设备对齐，并统一列表、分析、巡检页面的操作按钮顺序。

### 文档整理

把 15 份现役文档合并为 7 份（架构 / 设备巡检 / PC 采集 / 人员与域控 / 数据库 / 部署 / 本文件），
删除 45 份历史实施计划与设计规格、30 份 SDD 任务记录、5 份评审报告。

## 2026-10-01

### PostgreSQL 支持

`DB_ENGINE` 增加取值校验，拼错直接启动失败。**这是刻意的**：早前拼错会静默连上根目录 SQLite 空库，
看起来像数据全没了。阶段 1 迁移评估见上表。

### 后台批量删除与设备停用

管理后台支持批量删除设备并带连带清理；前端改为停用而非删除，避免误删台账。

### 弱电设备扩充

「安防设备」更名为「弱电设备」，新增打印机与温湿度计类型，默认模板对齐网络设备。

## 2026-09

### 一键部署与双服务

Windows 计划任务 / Linux systemd 各起 Web 与 Worker 两个服务，支持重启。
完整步骤见 [一键部署](../deploy/README.md)。

### MariaDB / Redis

从 SQLite 切到 MariaDB，Redis 仅用于页面缓存（默认关闭），不承担任务队列。
回退边界与迁移校验见 [数据库与维护](database.md)。

### 网络设备 SNMP/SSH 混合采集

默认 auto（SNMP 优先、缺项 SSH 补充），项目可显式指定协议。深信服 AC 走独立 Open API。
详见 [设备巡检](device-inspection.md)。

### 企业网络拓扑与运维总览

自顶向下的骨干拓扑，物理链路只来自真实 LLDP/CDP 采集结果，端点按证据再按网段挂接；
演示数据为推断链路，生产不生成模拟设备。

### PC 日志采集与远程分析

Windows/macOS 采集器每两小时本地覆盖 `latest.json` 后直传 Web API，分析从数据库冻结最新日志。
详见 [PC 采集与分析](pc-collection.md)。

### 表格工作区与前端整合

统一筛选、排序、分页、导出与列偏好；Vue 仅用于运维总览页，其余为服务端模板 + 原生 JS。
