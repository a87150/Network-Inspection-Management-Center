## 未发布

### 演示环境：缓存键空间与正式隔离

演示进程（`python -m deploy.demo`）原来只隔离了数据库名（强制 `net-test`），但 `NET_REDIS_URL` 完全继承 `.env`，于是和正式环境共用同一个 Redis 键空间，三样东西会互相踩：

- `index/common/login_throttle.py`：登录失败计数共享，演示里试错几次会把正式环境同 IP 锁掉。
- `ai_assistant/throttle.py`：AI 每日配额共享，演示聊天吃掉正式额度。
- `net/infrastructure/page_cache.py`：页面缓存代际共享，演示改数据 bump 代际会让正式缓存整体失效。

改成 `CACHES['pages']['KEY_PREFIX']` 可被 `NET_PAGE_CACHE_PREFIX` 覆盖（空值回落 `net-inspection`），演示进程设成 `net-inspection-demo`（可用 `NET_DEMO_CACHE_PREFIX` 再改）。选键前缀而不是换 Redis db 编号：换 db 会把用户在 `.env` 里配的自定义 Redis 地址一起换掉，前缀不会。

另外修正 `deploy/demo.py` 一处过时注释：它写着「SQLite is refused」，但代码实际支持 `DB_ENGINE=sqlite`（落到 `demo-runtime/demo.sqlite3`）。

测试：`tests/system/test_runtime_environment.py` 新增 3 条（演示前缀固定、可被覆盖、settings 的回落表达式）。实测设 `NET_PAGE_CACHE_PREFIX=demo-verify` 时 `KEY_PREFIX` 为 `demo-verify`，不设时为 `net-inspection`。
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

## 2.47（2026-11-29）

### AI 运行参数改成页面可配
- 每日提问上限与提问最小间隔原来只能改环境变量并重启：`NET_AI_DAILY_QUESTIONS`、`NET_AI_MIN_INTERVAL_SECONDS`。现在 AI 问答页 →「配置 API」→ 对话参数里多了两个输入框，保存即生效。
- 请求超时 `AI_TIMEOUT` 同样进了这个弹窗。它必须能改：换模型在弹窗里就能做，而接本地或慢模型时 60 秒往往不够，超时若只能改环境变量重启，就会出现「模型换了、每条提问都超时」。
- 取值顺序由新增的 `config.ai_limits()` 统一裁决：「页面保存值 → 环境变量 → 默认」。`throttle` 和弹窗回显都调它，不会出现「页面显示 50、实际按 100 限」这种两处不一致。
- 页面留空 = 不覆盖，回落环境变量；`0` 是明确的不限，不会被环境变量盖回去——两个字段在库里都是 `IntegerField(null=True)`，`None` 与 `0` 分得开。
- `tests/ai/test_ai_quota.py` 从 `SimpleTestCase` 换成 `TestCase`：配额现在先读 `AiSetting`，要查库。补齐三条用例覆盖「页面值压过环境变量」「页面 0 压过有限的环境变量」「页面留空回落环境变量」。
- 环境变量名没变，原来写在 `.env` 里的值继续生效，只是现在能被页面覆盖。

### 全局 SSH/Telnet 会话上限改成页面可配
- `NET_SSH_CONCURRENCY` 原来只能改环境变量并重启。现在「巡检配置」弹窗的「并发数」旁边多了「全局会话上限」（1–200），保存后写进全局任务配置 `TaskHistoryConfig.ssh_concurrency`（`PositiveSmallIntegerField(null=True)`，`None` = 没在页面上设过）。
- 取值顺序由 `net.inspections.budget.limit()` 统一裁决：「页面保存值 → `NET_SSH_CONCURRENCY` → 默认 10」。信号量、超时文案和弹窗回显都走它，不会出现「页面显示一个数、实际按另一个数限流」。
- 页面留空、非整数或越界（含 0）都按「没填」处理，回落环境变量；保存会话上限不会把任务保留天数一起改掉。
- 已知限制：信号量在 Worker 进程里只建一次，页面改值要等巡检 Worker 下次重启才生效（原来改环境变量也要重启）。
- 新增 `tests/inspections/test_session_limit.py`；`test_connection_budget.py` 随 `limit()` 开始读库从 `SimpleTestCase` 换成 `TestCase`。

### 环境变量示例与代码默认值对齐
- `.env.example` 有 5 处默认值和代码对不上，照示例填会得到与文档相反的行为：`NET_SESSION_COOKIE_AGE`（示例两周、代码 10 小时）、`AI_KEYWORD_MAX_DISTANCE`（0.75 / 1.0）、`NET_SQLITE_TIMEOUT`（20 / 5）、`NET_PAGE_CACHE_ENABLED`（示例未注释为 `true`、代码 `false`，照抄会在没有 Redis 的机器上打开页面缓存）、`AI_RAG_BACKEND`（示例 `vector`、代码 `hybrid`）。全部以代码为准改正。
- `DJANGO_SECRET_KEY` 的占位符只有 28 字符，而启动检查要求 ≥32，照抄会直接起不来。占位符保留（这样失败是明确的而不是静默弱密钥），补注释说明必须用 `deploy/setup.py` 生成。
- 补上 5 个一键部署会写入、示例里却完全没提的运行参数：`WEB_LISTEN`、`WEB_THREADS`、`WORKER_THREADS`、`WORKER_POLL_SECONDS`、`WORKER_LEASE_SECONDS`。手工照示例部署的人以前会漏掉整组。
- 删掉两个已经不成立的环境变量：`NET_SSH_KNOWN_HOSTS`（全仓零读取，主机指纹实际存在数据库 `SSHHostKey` 表）、`MIN_WINDOWS_RELEASE`（`checks.py` 的 `os.getenv` 兜底永远走不到——唯一调用方传的是采集配置页面上的值，默认 `23H2`，而示例写的是 `10`，连格式都不对）。`check_system_version()` 的 `minimum_release` 参数保留，只是不再读环境变量。

### 向量维度校验改为读数据库列
- `build_knowledge` 以前拿 `settings.AI_CONFIG["EMBED_DIMS"]` 校验 embedding 的维度。那个常量与迁移里 `VECTOR(1536)` 是两份独立的事实，谁改了另一个没跟着改，报错就会指着一个不存在的约定。
- 现在直接查 `information_schema` 里 `embedding` 列的定义（`vector(1536)`），报错文案改成「embedding 列是 VECTOR(1536)」。读不到列定义时（比如跑在 sqlite 上的测试）才回落到那个常量。
- 注意 `--rebuild` 只清数据、不改列：换用维度不同的模型要改迁移或 `ALTER TABLE` 重建列，不是改一个环境变量就能解决的。

### 巡检配置的越权防护补了回归用例
- `inspection_profile_configure` 本身没有 `@admin_required`，权限由 `AccessMiddleware` 兜底（非安全方法且不在 `READER_VIEWS` 即 403）。这个假设没有任何用例守着，补了「普通账号 POST 被拒」和「匿名跳登录」两条，防止哪天把路由加进 `READER_VIEWS` 或改成 GET 时无人发现。

### 操作审计与登录日志
- 新增 `AuditLog` 表（`net/models/audit.py`）与只读 admin（`/admin/net/auditlog/`），前台没有页面。
- 登录三种结果都落库：成功（绑到用户）、密码不匹配、账号或来源已锁定时被拦下。之前 `login_throttle` 一个 logger 都没有，账号被锁、IP 被限流不留任何痕迹。
- 所有带副作用的请求（POST / PUT / PATCH / DELETE）经 `index.common.audit.AuditMiddleware` 记录视图名、方法、路径、状态码、成败、账号与 IP。
- **不记提交的值，只记字段名**：表单里有账号密码、AI API 密钥、域控绑定口令。名字里带 `password` / `secret` / `token` / `api_key` 的连名字都不记。代价是看不到「从 4 改成 8」，要那个得在视图里显式写 `note`。
- 审计写库失败一律吞掉：取证手段坏了不能连累登录和保存，只往 `index.audit` logger 留一条异常。
- 开关 `NET_AUDIT_LOG_ENABLED`（默认开）与保留期 `NET_AUDIT_LOG_RETENTION_DAYS`（默认 180，填 0 不清理），清理挂在 Worker 维护循环里。
- 中间件写成裸类但带 `process_response` 时那个方法一次都不会被调用，审计会静默全空——改成 `MiddlewareMixin`（与 `AccessMiddleware` 一致），`tests/security/test_audit_log.py` 守着这条。
- 审计 admin 刻意不设 `date_hierarchy`：MariaDB 未装时区表时它会让列表页 500（详见 `docs/audit-log.md`）。

- 审计 admin 刻意不设 `date_hierarchy`：MariaDB 未装时区表时它会让列表页 500（详见 `docs/audit-log.md`）。

### 拓扑页一进去就弹出台账
- `topo-ledger` 那层是 `v-if="ledgerOpen"`，但 `v-if` 是 Vue 指令：`app.js`（51 KB）下载执行完之前，它作为普通 DOM 参与渲染，而 CSS 给的是 `position:fixed; inset:0; z-index:60` 加一层暗色遮罩——整屏盖住，看起来就是「一进拓扑页自动弹出台账」。
- 改法：挂载完成后给 `<html>` 打 `data-topology-ready`，CSS 用 `html:not([data-topology-ready]) .topo-ledger { display:none }` 把这一层压住。没用整页 `v-cloak`，因为那会把整个拓扑页藏到脚本执行完，脚本一挂就是全白，等于把问题藏起来。
- 前端测试补了一条就绪标记断言（`tests/frontend/operations_overview_app.test.js`），假 DOM 也补上了 `documentElement`。

### `tests/security/` 的测试以前根本没跑过
- 这个目录缺 `__init__.py`，Django 的 test discovery 不会进没有包标记的子目录，所以 `test_ssh_host_keys.py`、`test_stored_credentials.py` 这些安全测试**从来没进过全量测试**。补上后全量从 2058 条变成 2084 条，26 条全绿。

### 数据库时区表
- MariaDB 没装时区表时 `CONVERT_TZ()` 对命名时区返回 NULL，`net/admin/` 下约 20 处按 `DateTimeField` 分组的列表页（`tasks.py`、`domain.py`、`records.py`、`assets.py`）会直接 500，启动时的 `net.W001` 也一直在报警。
- 这次在本机装了：598 个时区、42158 个转换点、2668 种类型写进 `mysql.time_zone` / `time_zone_name` / `time_zone_transition` / `time_zone_transition_type`。绕过数据库缓存直接读表逐点核对（2765 个采样、覆盖 2026–2043），0 处偏差。
- **导入后必须重启数据库服务才生效**：MariaDB 把时区数据缓存在进程内存里，`FLUSH TABLES`、`FLUSH TABLES mysql.time_zone*`、`FLUSH STATUS` 实测都清不掉。改完表不重启，`CONVERT_TZ` 用的还是旧快照。
- `time_zone` 表是**每个时区一行** `(Time_zone_id, Use_leap_seconds)`。第一版只插了一行 `'N'`，MariaDB 报 `Can't find description of time zone '<id>'`，所有命名时区一律返回 NULL——这个错误只会出现在数据库错误日志里，SQL 导入本身是成功的。
- Windows 版 MariaDB 自带的 `mariadb-tzinfo-to-sql` / `mysql_tzinfo_to_sql` 打不开任何时区文件（每个文件都报 `not regular file`），所以 `deploy/tzinfo_to_sql.py` 按 RFC 8536 自己解 tzdata 包里的 TZif。踩过的坑：TZif header 的计数区在 20–44 字节（不是 5–29，中间隔着 15 字节 reserved）；`Offset` 在 MariaDB 12.3 是保留字要加反引号；tzdata 是 slim 格式，未来夏令时规则在 footer 的 POSIX TZ 字符串里而 MariaDB 不解析，得用 zoneinfo 补出 2007 年之后的转换点（否则有夏令时的时区在「现在」会差一小时）。
- 部署要求写进 `deploy/README.md` 第 5 条，排障细节写进 `docs/audit-log.md`。

### 密钥导出与密文校验
- 三个 Fernet 密钥（设备备份、PC 日志来源、域控操作）可能来自 `.env`、`*_KEY_FILE`、Windows 凭据管理器或进程环境变量，换机器时手工清点容易漏。新增 `python manage.py credential_keys export --to <目录>`，按固定文件名写出三个密钥并打印 SHA256 指纹。
- 新增 `python manage.py credential_keys check`：扫描库里所有 `EncryptedCharField` / `EncryptedJSONField`，报告哪张表哪一条的密文用当前密钥解不开。密钥对不上时不会自动降级——`from_db_value` 直接抛 `ValueError`，整张表的列表页打不开，而报错里看不出是哪张表。
- 这次就是这么撞上的：演示运行时的 `.device-backup.key` 被重建过，数据库是持久的，于是 `PeopleSyncSource.credentials` 里一条旧密文解不开，`/admin/net/peoplesyncsource/` 直接 500。`check` 现在能在一条命令里说清「哪张表第几条」，而不是等某个页面炸。
- 换回原密钥，或清掉这些记录的凭据字段重新填写；已丢失密钥加密的数据无法恢复，这是对称加密的前提，不是可以绕过的实现细节。

### 告警配置入口收拢，汇总报告可关闭

- PC 的分析配置弹窗补上了「告警方式」区块（序号 08，PC 弹窗里 06 已经是「分析项目」）。上一版把资产页的告警配置按钮删掉后，PC 一度没有配通知的入口——PC 走的是分析策略（`analysis_profile`），和巡检配置不是同一类，所以单独接了一条保存路径。告警区块抽成 `inspections/_alert_policy_section.html`，巡检配置与 PC 分析配置共用。


- 网络/服务器/弱电/PC/记录页头部的「告警配置」按钮全部移除——每个任务自己的告警方式已经在巡检配置弹窗的 06 区块里配，页头那个入口编辑的是同一份数据，留着只会让人在两处改同一个东西。告警页的按钮改名「通知配置」，「默认策略」改名「默认告警策略」。
- 「不发汇总报告」：以前留空只表示「用默认模板」，删掉路由又会被默认模板兜底，汇总报告实际上关不掉。现在路由的模板列可空，留空是「不选模板」，明确选「不发」才会写一条模板为空的路由，发送时跳过它。
- 删除统一成「先确认、删完留在弹窗里」：表单带 `data-confirm-message` 就走确认框（`confirm_dialog` 全局生效），带 `data-keep-open` 则成功后重载弹窗而不是关掉。告警模板的删除已按这个约定改好；以后新增的删除入口照此声明即可。
- 告警模板弹窗的「插入变量」改成单个菜单：原来在同一个 `.dropdown` 里放了两个 `.dropdown-menu`，Bootstrap 只认第一个，选「单设备告警」后菜单点开是空的，还会提示「请使用下方列出的变量」却没有变量可选。
- 「告警方式」选「继承默认告警策略」时隐藏下面的渠道与模板选择，并给出说明；按本配置发送时才显示。
- 告警模板的汇总下拉去掉了「用默认模板」选项：默认模板本来就会自动用，列出来只会让人以为还得手选一次。没绑定路由时默认选中带默认标记的那套，要关闭就选「不发汇总报告」。
- PC 采集包补充整机序列号（`Win32_ComputerSystemProduct`）：之前只采 `BIOS序列号`（主板编号），换过主板的机器就和标签对不上。快照取值整机优先，老采集包没有该字段时仍回落 BIOS 序列号。
- 保存或删除告警模板后刷新页面：模板列表在页面加载时就渲染进各个弹窗，不刷新的话新建的模板在「默认告警策略」和巡检配置里都看不到。刷新放在弹窗**关闭之后**——不能监听 `app:modal-updated`，弹窗换内容时也会派发它，跟着刷新会变成「弹窗闪一下就关」。
- `?template=` 指向已删除或不存在的模板时回落到默认模板并提示，不再 500、也不再直接 404 把整个弹窗打不开；同时不会让人不知道自己编辑的是哪一条。

### 审计修复：表单提交、确认框、模板删除、预览一致性

- ajax 表单的提交地址会读成 `[object HTMLInputElement]`：表单里出现同名控件（如 `<input name="action">`）时，`form.action` 会被那个控件遮蔽。告警模板的「删除」正是这种表单，点下去必然 404。改为一律走 `getAttribute('action')`。
- 需要二次确认的表单被抢先提交：`form_ajax` 和 `modal_transport` 都会在 `confirm_dialog` 之前发 POST，而 `confirm_dialog` 又不看 `defaultPrevented`，结果「结束任务」未经确认就发出去，确认框成了装饰。三者现在各自让路：需确认的表单交给确认框，已 `preventDefault` 的不再重复处理。
- ajax 错误框塞进表单内部：`.modal-body` 是表单的祖先，`form.querySelector` 查不到，一直 fallback 到表单自己。删除按钮那种 flex 行会把错误提示挤成一个小方块。
- 弹窗关闭后残留上一次的 ajax 错误块（`[data-form-ajax-errors]` 没被重置逻辑清理）。
- 模板弹窗重渲染时，变量列表用的是**提交前**的「通知时机」：改成单设备再预览，列表还是汇总那套。
- 删除被告警策略或历史通知引用的模板直接 500。`PROTECT` 拦下后改为提示「先解除引用」。
- 预览与真实发送不一致：表单已无 `mode` 字段，预览一律按简洁兜底；`detailed` 模板在标题正文留空时预览简洁、实发详细。
- 邮件末尾的 `Details:` 永远是相对路径，即使配了 `NET_PUBLIC_BASE_URL` 也点不开。
- PC 分析的单设备告警把设备名渲染成 UUID：`computer` 不在资产映射表里，字段名也和其它三类不同。
- 巡检配置的「告警方式」单选无条件预勾，导致每次保存都写策略；库里没有默认策略时，`inherit` 校验失败还会把整次巡检配置保存一起拖回滚。

### 告警方式并入巡检配置

- 每个巡检配置现在可以在自己的「巡检配置」弹窗里直接选告警渠道和模板（06 区块），不用再跳到告警页的独立弹窗。后端本来就支持按 profile 配策略，缺的只是这个入口。
- 抽取 `alerts/policy_ops.py`：告警页弹窗和巡检配置保存共用同一套 `save_policy` + 路由同步，两条路径的落库结果不会漂移。
- 没提交 `alert_mode` 时完全不动现有策略，避免每次改巡检参数都顺手建一条空策略、把「继承默认」变成「自定义但没渠道」。
- 切回「继承默认」会清空渠道和模板路由；没有默认策略时模型校验会拒绝，并在弹窗里提示。

### 告警模板弹窗：变量跟随通知时机、示例模板、完整链接

- 「插入变量」之前只按打开弹窗时的通知时机渲染一份，切到「单设备告警」后列表不变，选到的 `{task_name}` 在设备模板里是未知变量，保存被拒。现在两套变量都渲染，前端跟着「通知时机」切显隐。
- 去掉「展示模式」：它是一个看不见效果的开关（填了自定义内容就完全失效）。改成「简洁示例 / 详细示例」两个按钮，点一下把内容直接填进标题和正文，填进去的就是最终会发出去的东西。模型上的 `mode` 列保留，不再从表单写入。
- 预览给标题加了「标题」标签，和正文分开，之前两者挤在一起看不出哪个是标题。
- 通知里的详情链接原来是相对路径（`/tasks/<id>/`），在飞书、钉钉、邮件里点不开。新增 `NET_PUBLIC_BASE_URL` 配置，渲染时补成完整地址；没配置时保持原样。模板预览用当前站点的完整地址，能看到收件人真正点开的样子。

### CI 纳入浏览器测试

- `.github/workflows/tests.yml` 新增「Install browser test dependencies」和「Run browser tests」两步：`npm install playwright --no-save --no-package-lock` + `npx playwright install --with-deps chromium`，然后 `node --test "tests/browser/*.test.cjs"`。之前这 15 个用例在 CI 上一律不跑。
- 新增 `tests/browser/_launch.cjs`：本地 Windows 用系统 Edge（不额外下载浏览器），Ubuntu 用 Playwright 自带 chromium，也可用 `PLAYWRIGHT_CHANNEL` 显式指定。原先两个测试文件硬编码 `channel: 'msedge'`，搬到 Ubuntu 上会启动失败。
- 仓库仍不引入 `package.json`，Playwright 只在这个 job 里存在。

### 浏览器测试：补 formaction 用例并修好测试环境

- `tests/browser/modal_transport.test.cjs` 的 setup 只加载了 `modal_transport.js`，没有 `modal_feedback.js`，导致 `window.AppModalFeedback` 为 undefined，一进报错分支就抛异常、弹窗卡在 `aria-busy`，13 个用例全部超时。现在先加载依赖再加载 transport。
- 新增 `tests/browser/form_ajax.test.cjs`，在真实 Edge 里验证「保存并测试连接」按 `formaction` 提交、普通保存按钮仍走表单 action。把修复回退掉跑过一次，确认它会失败（实际打到 `/access/sources/save/`），测试确实抓得住这个 bug。
- `.gitignore` 补上 `node_modules/`：Playwright 只用于本地跑这层测试，CI 不装。

### 修复 ajax 表单忽略按钮的 formaction

- 门禁平台弹窗的「保存并测试连接」靠 `formaction` 把提交地址改到 `access_source_test`，但 `static/app/js/common/form_ajax.js` 只读 `form.action`，实际打到的是保存接口——按钮叫"保存并测试"，测试却从未执行。现在优先取点击按钮的 `formaction`。
- `modal_transport.js` 本来就支持 `formaction`，只有这条 ajax 路径漏了；全仓库仅有这一处 `formaction` 用法，正好落在它上面。
- 补 `tests/frontend/test_frontend_consistency.py` 的契约测试，锁住"按钮用 formaction 改道时必须跟着走"。

### 告警模板预览不再冲掉已填内容
- 预览以前是 `<a href="?preview=1">` 的 GET 跳转，服务端读数据库里的旧模板重新渲染整块弹窗，用户刚敲进去的正文被原样覆盖。现在预览是表单的 POST 提交（`action=preview`），服务端用提交上来的值渲染，框不关，填的内容留着。
- 弹窗主表单从 `data-form-ajax` 改成交给 `modal_transport`：`data-form-ajax` 成功一律关窗，预览和保存都需要“换内容但别关”。
- 列表里新增 `data-template-section="variables"` 从一块只读的变量清单，改成标题和正文字段旁的「插入变量」下拉，选中后按光标位置插入（有选中段就替换，没有就追加）。
- 删掉 `alerts/templates.py` 里读数据库旧值的 GET 预览分支，以及 `modal-workflows.css` 里随之失效的 `.alert-template-variables` 两条规则。

## 2.46（2026-11-28）

全部 sh / ps1 脚本的逐行审查（16 个文件，两轮只读审查 + 本机双引擎实测），修掉会挂的、会静默丢配置的、和测试自身失效的。

### 记录类列表页的表格组件收成一套
- 域控三张表与 6 个记录页（巡检记录 / 错误记录 / 门禁记录 / PC 日志 / PC 错误 / 任务运行）原来用 `pages/resource_table.mjs`，现在统一走 `components/workspace_table.mjs`，外面套一层只改默认值的薄包装：`pages/domain_objects_table.mjs`、`pages/records_table.mjs`。
- 那批页面的工具栏一直是服务端渲染的（`common/table_workspace.html`），所以包装里把 `showToolbar` 默认设成 `false`——否则组件自己那套会和服务端那份重复出两条工具栏。这个开关是这轮给 `workspace_table` 新加的。
- `resource_table.mjs:114` 的列显示开关读的是 `document.querySelectorAll`（全页面），一页多表时靠「全页面列 key 不重名」这个没写下来的假设才不串。`workspace_table` 用组件级绑定，这个假设不再需要。
- 域控详情迁到 Vue 弹窗需要 JSON，新增 `domain/{accounts,computers,groups}/<pk>/detail.json`，和整页详情共用 `_domain_detail_context()`，两边不会漂。记录类页面的详情仍是普通链接（`kind: 'link'`，跳独立详情页），不受影响。
- 顺手更正两处与实现不符的文档：`docs/architecture-rest-vue.md` 说地址栏靠 `history.replaceState` 同步，实际 `use_table.mjs` 的 `syncUrl()` 是空函数，筛选/排序/翻页只活在组件里；`boot.mjs` 里「旧页面阶段 5 再删」的说法仓库里从来没有对应计划。

### 装了 PowerShell 7 的机器装不上巡检 Agent
- `agents/server/windows/InspectionHttpService.ps1` 在 5.1 下发现 pwsh 7 就无条件切过去，切过去之后 `Add-Type` 编译服务宿主必然失败：.NET Core 把 `System.ServiceProcess` 的类型转发到 `System.ServiceProcess.ServiceController`，报 `CS1069`；`-OutputType WindowsApplication` 在 .NET Core 上也不支持。报出来的是 C# 编译信息，运维看不出该干什么。
- 本机实测：pwsh 7.6.10 报 `CS1069: 未能在命名空间 System.ServiceProcess 中找到类型名 ServiceBase`；同一段在 5.1 通过。
- 服务模式（`-Install` / `-RunService`）现在固定留在 5.1，不切换；在 pwsh 7 下直接跑服务模式会明确要求改用 `powershell.exe`。
- 顺带补齐 `-Install` / `-Console` / `-RunService` 三选一互斥。原来只校验了 `-Console`，同时传 `-Install -RunService` 会静默走 `RunService` 分支去读 `settings.json`，读不到就报「配置有问题」。

### install.sh 会覆盖不属于自己的 systemd unit
- 所有权校验原来靠 `systemctl show --property=FragmentPath`，而后者只反映**已加载**的 unit。手工放的、或从备份恢复后还没 `daemon-reload` 的，返回空 → 跳过校验 → heredoc 直接截断覆盖，唯一一份手工配置没了，也没有副本。
- 改成校验文件本身（`/etc/systemd/system/<unit>` 存在就必须带所有权标记），并在内容将要改变时先写 `.bak`。
- `--prepare-only` 演练一次会把生产 unit 停在 disabled 且不自启。现在记录安装前的 enabled 状态，演练结束按原状恢复，并打印恢复命令。
- 重跑安装会无条件 `enable` 两个角色，把运维为排障手工停用的 Worker 静默重新启用。现在按安装前的状态恢复，被跳过的会明确说明。

### manage.sh 三条运维命令不可用
- `logs` 不带参数时 `$target` 默认 `both`，拼出 `logs/both.log`，该文件永不存在 → 直接报错退出。排障第一条命令就断。改成与 Windows 版一致落到 `web`。
- `stop` / `enable` / `disable` 硬编码 `for role in worker web`，忽略角色参数：想单独停 Web 做维护，实际把正在跑巡检的 Worker 一起停了。改成与 `start` / `restart` 一致走 `${roles[@]}`。
- 新增 `--env-file`，与 `install.sh` 同名同义。用 `--env-file /etc/...` 装出来的实例，之前 `probe` 会去读不存在的 `$ROOT/.env`，错误指向错误的文件。

### 行尾与编码
- `.gitattributes` 只给 `install.sh` 定了 `eol=lf`，`manage.sh` 和 `systemd/*.service` 没有。在 Windows 上重新 checkout 后落到 CRLF，拷到 Linux 直接 `$'\r': command not found`；`.service` 的 `EnvironmentFile=` 行尾多一个 `\r` 就指向不存在的文件。改成 `deploy/linux/**` 与 `*.service` 统一 `eol=lf`。
- `deploy/windows/Manage-NetInspection.ps1` 与 `environment.example.ps1` 补成 UTF-8 BOM + CRLF。无 BOM 的 ps1 在 5.1 下按 ANSI 解码中文注释会字节错位，解析报错的位置与文件实际内容对不上——排查时极难定位。

### Windows 管理脚本
- `Manage-NetInspection.ps1` 缺提权断言：`Enable-ScheduledTask` 抛的是裸 `Access is denied`，运维不知道要重开管理员会话。`start` / `stop` / `restart` / `enable` / `disable` 现在先断言，`status` / `logs` / `probe` 不需要提权。
- `restart` 先停 Web 后停 Worker，与 `deploy/README.md` 写的「停 Worker → 停 Web」相反，用户侧先看到 502 而 Worker 还在跑当前巡检。停机顺序改成先 Worker，起机顺序反过来。

### 采集端脚本（下发到终端的那两个模板）
- `GetInfo_Upload.ps1` 的核心 WMI 查询原来裸露在 `$ErrorActionPreference = 'Stop'` 下，外层只有 `finally` 没有 `catch`：`Win32_LogicalDisk` 超时、WMI 仓库损坏、或 `LastBootUpTime` 为 `$null` 时调 `.ToString()`，任意一条就让 `Get-PCPayload` 整体抛，不写 `latest.json`、不上传、整轮采集全空。现在四条 CIM 查询、两处时间字段都走 `Read-Optional` / `Format-PCDate`。同文件的 BIOS 早就用了这个模式。
- `Read-Optional` 失败原本 `return $null`，而 `@($null).Count == 1`——「没采到」被当成「采到一个空对象」，磁盘总量会算成 `0.00GB`。改成失败时不输出。
- `latest.json` 的写入原来是先 `Delete` 再 `Move`，强杀落在两行之间文件就没了。改成写同目录临时文件后 `[IO.File]::Replace`，非 NTFS/SMB 位置抛异常时退到 Copy+Delete。顺带在拿到锁之后清理超过一小时的 `latest.*.tmp`（宿主 15 分钟超时会 Kill，落在写盘与 `finally` 之间就永久残留）。
- **区域设置会让字段静默消失**：`'{0:N2}GB' -f` 走当前区域，德语/法语下产出 `12,50GB`，而后端 `_optional_gib('12,50GB')` 实测返回 `None`——内存与磁盘两个字段不是显示成逗号，是被整条丢掉。改用文件的 `$invariantCulture`。
- `[string]::Format($c,'{0}MHz',$null)` 在 5.1 下抛 `ArgumentNullException`，CPU 采不到时同样带走整轮采集；先取值再格式化，采不到就给 `$null` 而不是渲染成字面 `MHz`。核数保持 `$null` 而不是 0——`_optional_integer(0)` 会把「未知」落库成「0 核」。
- 「当前登录用户姓名」原来与「工号」同赋 `$computerSystem.UserName`，姓名栏永远等于工号。拆 `DOMAIN\user` 也解决不了：拆出来的仍是账号，`checks.py` 的人事匹配会据此伪造一条姓名证据。改成 `未采集`（已在 `unknown_values` 里）。
- 两个扫描时间都为 `$null` 时 `$null -eq $null` 为真，从未扫描的机器报「全盘扫描」。改成 `未扫描` / `全盘扫描` / `快速扫描` 三态。
- 事件日志 System 成功、Application 失败时，`throw` 在 `$events +=` 之前，已采到的 System 事件整批丢弃。改成各自累加 + 诊断。
- `gpresult.exe` 无超时，DC 不可达可挂数十秒到数分钟，挤占宿主 15 分钟预算；`$LoggedInUser` 含空格时参数被拆。改用 `ProcessStartInfo` 自行加引号 + 20 秒硬超时。
- 网络字段原来只留 IPv4，IPv6 全丢，与 macOS 侧不一致。改成两者都留，只滤掉回环。

### 「未采集」被当成标识符（既有 bug）
- `normalize_login('未采集')` 返回 `'未采集'`，不是空。于是 `match_person` 认为工号有效，跳过计算机名回退，直接拿这个占位符去名册里查 → 空结果 → 结论 `unmatched`（有证据但不匹配）。正确答案是 `missing`（没有证据）。界面上这是两种不同结论，前者会把「没采到」报成「采到了但对不上人」。
- 抽出一个 `known()` 与共享的 `UNKNOWN_VALUES`（`checks.py` 里本来有一份私有的同名集合），`match_person` 三个来源（工号 / 姓名 / 计算机名）都先过一遍。
- 顺带：`checks.py` 那份集合原本是函数内局部变量，改成从 `matching.py` 导入，两处不再各维护一份。
### macOS 采集脚本
- 一次 `sysctl` 查多个 key 且 `check=True`，任一 key 在该版本不存在就整段返回空 → 核数 0、内存 `0.00GB`。改成逐 key 取值。
- `top -l 1` 的第一帧 CPU 是开机以来累计平均，不是瞬时值。取第二帧。
- `df -kP` 在 APFS 上对同一容器的多个卷各报一行且容量相同，累加导致磁盘总量虚高数倍。按容器去重（`/dev/disk3s1s1` 与 `/dev/disk3s5` 都归到 `/dev/disk3`）。
- `id -un` 与 `Path.home()` 指向的是执行者，以 LaunchDaemon 跑时上报 `root`。改成取 `/dev/console` 的真实登录用户，取不到标 `未采集`。
- `系统详细版本` 原来直接塞 `system_profiler` 整段多行文本，含 Serial Number 与 Hardware UUID——这两个是设备标识，不该进上报。改成只解析 `ProductVersion` / `BuildVersion`，`system_profiler` 调用整个删掉。
- `flock` 失败抛 `BlockingIOError` 未捕获，第二个实例直接 traceback 退出。改成打印 `PC_COLLECTOR_SKIPPED` 后干净返回。
- 3xx / 401 / 403 这类确定性错误也会重试 3 次；`if not 200 <= status < 300` 是死代码（非 2xx 早就在 `open` 阶段抛了）。改成只有 `408` / `429` / `5xx` 才重试。对应地，`test_script_generator.py` 里「302 重试 3 次」的断言改成 1 次——那个次数是旧行为的观测值，不是契约；不跟跳转、保留 `latest.json` 这两条语义没变。
- 删掉永远不可达的 `os.name == 'nt'` 分支，但保留 `fcntl` 的导入守卫：`test_script_generator.py` 会在 Windows 上 `exec` 这段 python，模块级 `import fcntl` 会让它直接 `ModuleNotFoundError`。

### 测试脚本本身失效
- `test_pc_collection.ps1` 的 fixture 写 `CPUEnabled`，生产代码写 `IsCpuEnabled`。属性名不同 → PSCustomObject 赋值抛异常 → 静默走 catch → 返回 `$null` → 断言失败。CPU 温度回退这条唯一的覆盖一直没生效。
- `test_pc_task_install.ps1` 只提取了 `Install-PCCollector` 一个函数，调用时撞上不在作用域的 `Install-PCSensorDriver`，`CommandNotFoundException` 让 6 条断言一条都没跑。补齐依赖函数并用 stub 计数，断言「默认安装驱动一次、更新后两次」。
- `test_windows_service_host.ps1` 在两条运行时上都跑不了：pwsh 7 对 `-OutputType WindowsApplication` 和 `ConsoleApplication` 都报「当前不支持程序集类型」，5.1 的 `LoadFile` 对仓库路径下的 exe 抛 `loadFromRemoteSources`。改成 7 用 `csc.exe /target:winexe`、5.1 用 `Add-Type`，加载一律走 `Assembly.Load(ReadAllBytes())`（`LoadFrom` 会锁住 exe，失败路径删不掉）。Crash 模式原来在进程内断言，而宿主崩溃走的是 `Environment.Exit(1)`，进程内断言和 `finally` 都执行不到——改成子进程包装。
- 三个测试把产物写进仓库的 `.task6-artifacts` 且没有 `finally`，实测一次留下 4 个含 `settings.json` 的目录（里面有 token 字段）。全部迁到 `%TEMP%` + 递归清理。
### 日期过滤的隐式时区约定
- `index/common/table_query.py` 的日期区间过滤用 `datetime.combine(date, time.min)` 得到 **naive** datetime 再塞进 `filter()`。行为是对的——`USE_TZ=True` 下 Django 把它按 `TIME_ZONE` 解读，正好是「本地日期的 0 点」——但依赖隐式约定，每次筛选都抛 `RuntimeWarning`，读代码的人得去查文档才知道按哪个时区解释。
- 改成显式 `timezone.make_aware()`：结果完全一致，警告消失，意图写在代码里。`-W error::RuntimeWarning` 下 `tests.devices.pc.test_operator_workflows` 与 `tests.inspections` 共 314 项全过。

### runtime/ 体积
- 目录从 680 MB 降到 36 MB。主要是 `runtime/probe/edgeprof`（611.7 MB）——本地渲染验证时 Edge 留下的配置目录，一直没人清。它本来就在 `.gitignore:35` 的 `runtime/` 之下，不进仓库，但会一直占盘。

### 两套表格架构的分工写进代码
- 健康检查报告把 `pages/resource_table.mjs`（7 个列表页）与 `components/workspace_table.mjs` 并存列为「改一处要改两遍」。核实后不是：前者是**服务端渲染 + DOM 增强**（行勾选框由服务端写进 DOM，Vue 只读 DOM 算三态全选），后者是**客户端渲染**（bootstrap JSON + 自己发请求、自己分页）。
- 合并等于把这 12 个核心业务页从服务端渲染改成客户端渲染，是架构迁移，不是去重。两个文件头部现在写明了这一点，`boot.mjs` 里那条「旧页面阶段 5 再删」也换成了能看懂的现状说明——那句话从 2.00 留到 2.46，没有任何地方定义过「阶段 5」是什么。
### 文档与实现对齐
- `deploy/README.md` 说 `DB_ENGINE` 只接受 `mysql` 和 `sqlite`，还说不支持 `postgresql` 时会「提示尚未实现」。实际上 `setup.py` 与 `settings.py` 都把 `postgresql` 列为合法值，而那句提示根本不存在。改成说清分层：运行时 `settings.py` 有完整的 postgresql 分支，一键部署只生成 `mysql`、`database_ready()` 也用 `MySQLdb` 连接，所以 PostgreSQL 属于「手工建库后可运行」。
- 两个手工部署示例补上 `NET_PAGE_CACHE_ENABLED` / `NET_TRUST_PROXY_HEADERS` 的说明（一键部署会写这两个键，示例里没有）。
## 2.45（2026-11-28）

健康检查报告（2026-11-28）三条 P1 与版本滞后的修复。

### 采集产物在干净克隆里断链
- 三个二进制（`PCCollectorHost.exe`、`PawnIO_setup.exe`、传感器 DLL）被 `.gitignore` 排除，
  而 web 请求路径只 `read_bytes()`，所以在没有产物的机器上点「下载 PC 采集器」直接抛
  `ValueError`。`manage.py fetch_pc_collector` 本来就能补齐，问题是没人强制走它，
  报错也不指向它。
- 新增 `net/scripts/artifacts.py` 作为唯一取用入口：`ensure(path, digest)` 先读本地并校验
  摘要，本地缺失才按已有的 `PC_COLLECTOR_BASE_URL` 拉取一次，拉回来照样按固定 SHA256 校验。
  `prebuilt_host()` 与 `sensors.verified_bytes()` 都改走它，宿主、驱动、传感器 DLL 三处是
  同一套逻辑，不再各写一份。
- 地址只来自运维配置、摘要只来自代码常量，两者都不受请求内容影响；兜底不落盘，只在该进程内
  缓存。它的作用是把手写报错换成一句能照着做的中文提示，不是部署手段的替代品。

### AI 提问没有成本上限
- `ai_chat` 只有 `@login_required`，而 `READER_VIEWS` 含 `ai_page`/`ai_chat`，任何 reader
  账号都能无限次调用按量计费的外部模型。
- 新增 `ai_assistant/throttle.py`：每用户每日提问数与最小间隔双限额，计数走 Redis
  （`CACHES['pages']`）而非默认的 LocMemCache——后者是进程内的，部署几个 worker 就各自
  计一份，实际额度翻成 N 倍等于没限。
- 缓存不可用时一律放行：配额是控成本的手段，不是授权手段，Redis 抖一下不该让问答页瘫掉。
  超额那次不留在计数里，避免当天剩余时间一直虚高。
- 配置项 `NET_AI_DAILY_QUESTIONS`（默认 100，0 不限）、`NET_AI_MIN_INTERVAL_SECONDS`（默认 3）。

### `/api/` 前缀的放行假设
- `AccessMiddleware` 对 `/api/` 整段放行，注释写的是「DRF 自带权限规则」，但 `ai_assistant`
  的 13 个端点是普通函数视图。
- 改成「只放行 DRF」是行不通的：`ai_chat` 是 POST 且 reader 可用，落到「非安全方法必须管理员」
  那条会被 403，问答页直接坏掉。所以保留放行，把注释改写成明确的责任约定，并用
  `tests/api/test_api_prefix_guard.py` 兜住——匿名把每个 `/api/` 端点打一遍，任何一个返回 200
  就说明漏了装饰器；另有反向用例断言 reader 仍能打开问答页。

### 版本号
- `VERSION` 与 `README.md` 首行从 2.42 补到 2.44，本轮再随提交进到 2.45。
  （`net.__version__` 不是硬编码，它读 `VERSION`，改一处就够。）
## 2.44（2026-11-28）

### 拓扑页全量排查后的修复
- MAC 归属的归一化正则写成 `r'[,s;]+'`（`s` 而非 `\s`），空格分隔的多个 MAC 整串
  粘成一个，该终端永远命中不了交换机 MAC 表。改为 `[,;\s]+` 并复用
  `observations.normalize_mac`，不再各写一份。
- `_mac_parent` 原来按字典序取第一个命中的交换机。同一个 MAC 会被级联的上游设备
  一起学到，字典序等于随机。改为同场地优先、其次取学到时刻最新的那台；
  `mac_locations` 相应把 `created_at` 一起返回。
- PC 节点的状态恒为 `unknown`：`_reachability` 只遍历 `RECORD_PAGES` 里的
  networks/servers/weakcurrent，`Computer` 不在其中，那个键永远是 None。改用
  `Computer.is_active` 判定。
- `_subnet_parent` 在全体主干里选父节点、不按场地过滤，分支 VPN 复用同一个
  /24 时终端会挂到外地交换机。改为同场地优先，跨场地只在唯一候选时放行。
- 画布内所有绑在 SVG 元素上的点击原本被判定为失效，复查后确认是排查方法错误：
  `hierarchyEdges` 的 path 先渲染且 class 同样含 `topology-edge`，测试点在了这条
  没有绑定事件的对照元素上。实际点击正常，无代码改动。

### 查询与索引
- `read_model` 新增 `_bounded_limit()`，`?limit=abc` 原来直接 500，现在回落默认值
  并钳到 [1, 5000]。
- 证据列超过 65536 字符时原来对 JSON 字符串直接切片，切在中间就是半截 JSON，
  前端 `JSON.parse` 必炸。改为返回 `{truncated, sha256, bytes, preview}` 的合法信封。
- `latest_inspections` 先按 `created_at` 全局取前 5000 条再按设备分组，设备数乘
  采集次数超过上限时排在后面的设备一条记录都没有，MAC/ARP 证据静默消失。改为在
  数据库侧每设备取最新。
- 三张巡检表补 `(资产, -created_at)` 与 `(status, -created_at)` 联合索引（迁移 `0083`）。
- 接口列表去掉多余的 `select_related('device')`；链路列表的 `qs1 | qs2` 加
  `distinct()` 生成 `COUNT(*) FROM (SELECT DISTINCT 整行)`，改成单个 `Q()` 后派生表消失。

### 前端
- 暂停刷新的提示文案取的是旧值：先调 `setManualPaused` 再读还没更新的
  `this.manualPaused`，点「暂停」状态栏写「已恢复」。改为先算 `next` 再用。
- 画布高度写死 720，不量容器实际高度，布局按 720 排、画布更高就上下留白。改量
  `shell.clientHeight`，量不到才退回常量。
- 节点详情缓存永不失效，快照更新后抽屉仍是旧资料。按 `generated_at` 清空。
- Esc 关台账时不判断网段表单是否开着，填了一半的 cidr 会被一起关掉。改为先收表单。
- 「IP 查询」空输入静默返回，按钮看起来坏了。改为给出提示并聚焦输入框。
- `asset_truncation` 里的说明性字符串（链路超上限、端点顶破上限）被前端丢掉，
  那几句永远不显示。新增 `truncationNotes`，与计数一起渲染。

### 接口形状与测试断言
- 节点 `details` 字段恒为数组。省掉首屏的详情计算时给空数组，不是把这个键去掉——
  接口形状不该随请求方式变，前端 `node.details || []` 掩盖不了契约本身。
- `tests/frontend/test_ui_design_contracts.py` 里断言服务端正文含 `topology-edge--inferred`，
  而这三个分色 class 是 `attachmentEdgeClass` 在渲染时拼出来的，模板里只有 `:class` 绑定
  表达式。这条断言从实现上就不可能成立，改成检查 `app.js` 里的定义。

### 清掉的冗余
- `net/devices/network/ipam.py` 的 `classify()`、`net/models/ipam.py` 的
  `IpSubnet.contains()`、`app.js` 的 `edgePortLabel()` 与 `closeLookup()` 及配套的
  `lookupOpen`/`lookupQuery`/`lookupRows`，全部确认无调用方。

### 测试
- 后端 70 项（新增 `test_endpoint_mac_attachment.py` 7 项、`test_read_paths.py` 10 项、
  `test_topology_payload_contracts.py` 12 项），前端 167 项。
## 2.43（2026-11-28）

### 终端归属：从交换机 MAC 地址表算出终端挂在哪台设备下
- 终端挂接原来只有两级证据：LLDP 物理发现的直连，和「同网段猜一个」。中间那一级——
  交换机自己学到的 MAC 表——一直没用上，于是大量真实在线的主机落在 `inferred_subnet`
  里，看着像猜的。
- 新增 `mac_locations()`（`net/devices/network/observations.py`）：按回看窗口汇总每条
  MAC 出现在哪些交换机、哪些端口，取最近一次出现的位置作为归属依据。
- `Server` 增加 `mac_addresses` 字段（迁移 `0082`），服务器也能参与 MAC 匹配；
  `attach_endpoints(..., mac_locations=)` 据此产出 `mac_learned` 一档。
- 证据强度顺序固定为 `physical_discovered` → `mac_learned` → `inferred_subnet` →
  `orphan`，前端按档位分色，档位之间不再混用样式。

### 拓扑图：连线两端的端口、设备错开、画布铺满
- 连线两端各标自己的端口（`edgePortLabels`），靠哪个设备就是哪个设备的口，source
  在下方时上下两端方向跟着翻；之前是把两侧拼成一行挂在连线中点，读不出方向。
- 同一台设备上引出多条线时按对端横向位置排开（`edgeAnchors`，最多 ±8px），双上联
  的两条线不再收成同一个点、缩小时并成一根。
- 设备按行递增右移（每行 +28px，上限为列宽的 40%），相邻两行不同设备的连线不再
  压在同一条垂线上。
- 行间距 118 → 170，卡片之间不再挤在一起。
- 标签显示条件从「只看选中和悬停」放宽到「放大到 1.2 倍以上也显示」，边多时仍不常驻。

### 运维总览版式
- 工具栏去掉最外层那圈框，三个分组（IP 定位 / 视图控制 / 刷新）各留自己的框；
  原本是竖排三层，改成同一行靠右。
- 「暂停刷新 / 立即刷新」从底部控制条并进工具栏，底部 `control-rail` 整条删除。
- 拓扑面板去掉 `glass-panel` 的渐变底、阴影和 18px 模糊，画布和面板都不再画底板和
  圆角，图直接落在页面背景上。
- `.topology-canvas-shell` 去掉 `max-height: 82vh`：画布被压在屏幕 82% 高，图超出
  的部分被 `overflow: hidden` 裁掉，底部那排设备卡片一直是半截的。
- 图例与「另有 N 个设备未绘制」提示拆成左右两个独立浮层，各带一个框，不再连成一条。
- 图例的 VPN 改成琥珀虚线、MAC 表定位改成绿色细实线，与各自在图上的画法一一对应；
  之前这两项都落在默认青色上，五条线看着没有区别。

### 测试
- 前端 167 项、拓扑后端 41 项。新增覆盖：两端端口标签的方向、放大后才出标注、
  双上联两端错开、MAC 表归属、层级约束。
## 2.42（2026-11-27）

### 停用的设备：拓扑画灰不可点，巡检不拉
- 「停用」原来的语义是空的：它只在设备列表的默认筛选和总览计数里生效，拓扑照样
  画、巡检照样拉。一台已经拆掉的设备会因为连不上而留下一串失败告警，而它本来
  就不该被扫。
- 拓扑上的取舍分两种：停用但还有链路的一律画出来、标成 `disabled`（整块降到
  42% 不透明度、描边改虚线、不接收指针事件）——那是「机器下架了、线还插着」，
  摘掉就跟断线看不出区别；停用且一条链路都不沾的直接不画，既不在用也不在任何
  链路端点，画出来只剩噪音。
- 巡检的两个入口都排除：任务目标的「全部资产」（`inspections/tasks.py`）和「按
  筛选」（`_filtered_queryset`）。两处口径必须一致，否则同一批资产会给出不同的
  可执行集合。
- 配置备份由巡检任务产生，堵住上游就一并覆盖了，没有单独的入口要改。
- `Computer` 不在这套里——它用 `is_active` 表达另一件事（主机是否上报过），
  语义不同。
- 历史巡检记录、配置备份、拓扑链路都保留在库里，只是不再产生新的。恢复启用之后
  一切照旧。

### 拓扑节点状态：异常终于有了来源
- 节点 `status` 之前只有 `normal`（启用）和 `disabled`（停用），前端 `nodeStatusLabel`
  里虽然写着 `abnormal: '异常'`，但代码里没有任何一处产生它。结果是连不上的设备在
  拓扑图上看不出任何区别，得点进详情翻巡检记录才知道失联了。
- 现在接上巡检记录：取每台资产最近一条记录的 `is_reachable`，失败标 `abnormal`、
  成功标 `normal`、从来没有记录标 `unknown`。用 Subquery 让数据库取最新一条，
  不把历史记录拉回内存。
- 优先级固定：停用最高（停用的设备即使上次巡检失败也不报异常——它本来就不该被扫），
  其次看可达性。
- 视觉上两者必须能分开：停用是 42% 不透明 + 点不动，异常是红色描边 + 虚线更疏，
  仍然可以点开看记录。黑白打印也能靠虚线疏密区分。

### 拓扑角色成为独立字段
- `Network_Device` 新增 `network_role`：核心交换机 / 汇聚交换机 / 接入交换机 / 防火墙 /
  路由器 / 无线 AP / 无线控制器 / 其他。空值表示没标注，回退到按名称和类型识别。
- 背景是 `device_type` 只说得出「这是台交换机」，分不出它在网络里的位置，而拓扑分层
  要的正是位置。之前在 `topology/presentation.py` 里按名称里的「核心」「汇聚」「接入」
  猜：设备叫 `Core-01` 或 `SW-CORE` 就猜不出，会悄悄从核心层掉到接入层，而且不报错，
  只是画错位置。
- 迁移 `0081` 加字段并按现有识别结果回填，所以升级后拓扑图和之前完全一致，用户再按
  现场实际逐台确认即可。
- `network_role()` 优先读字段，没标注才回退旧逻辑。名称匹配留作兜底，旧数据和自动
  导入的设备不会因为少填一栏就画错。
- 台账表单与 CSV 导入都认「拓扑角色」这一列，代码 `core_switch` 和中文「核心交换机」
  都能填。

## 2.41（2026-11-27）

上一版把库存的脏值洗了，但洗只解决存量——新写入还是能塞进任何字符串。这一版把入口堵上。

### 枚举字段的写入校验
- 网络设备与弱电设备的 `vendor`、`device_type` 是自由文本（两个类别的取值集合不
  同，挂不了模型级 `choices`），所以拦截放在 `clean()`：表单和 CSV 导入都走
  `full_clean()`，是同一条路。
- `resolve_enum(kind, field, value)` 三态返回：空串是没填（放行），代码是认得
  （可能是别名归一来的），`None` 是填了但不认识（拒绝）。拒绝时 `enum_error()`
  把可选值列出来，用户知道该填什么。
- 认得出的别名顺手改写成代码，写入的就是标准值：`H3C`、`华三` 都落成 `h3c`，
  `核心交换机` 落成 `switch`。`hikvision` 这类跨类别的品牌在网络设备上会被拒。
- `Server.server_type` 本来就有 `choices`，不在这套里。

### 关于为什么不用数字 ID
- 数字在数据库、日志和导出的 CSV 里都不可读，排查时要先查映射表；而防错能力
  与字符串代码完全一样（都靠校验），所以没有理由牺牲可读性。
- 中文标签由后端生成 payload 时映射，前端只负责显示。放到前端就得再维护一份
  JS 映射表，和后端重复，迟早对不上。
## 2.40（2026-11-27）

`h3` 和「配置备份」两条线索追下去，根子是同一件事：台账的厂商、设备类型一直是自由
文本，同一个东西存了两三种写法。先把库洗干净，再把为兼容脏值加的代码收掉。

### 数据迁移：厂商与设备类型统一成代码
- `net/migrations/0080_normalize_device_enum_values.py` 一次性把网络设备、弱电设备、
  采集模板的 `vendor` 与 `device_type` 归成代码。实测库里原本是 `Huawei` / `H3C` /
  `Hikvision` 这种首字母大写，设备类型则是 `核心交换机` / `接入交换机` / `汇聚交换机` /
  `硬盘录像机` / `无线接入点` 这类中文，其中好几种连别名表里都没有。
- 认不出的值保留原样——那是用户真正的自由文本，不该被抹掉。反向迁移是空操作：
  `H3C` 和 `华三` 都归成 `h3c`，原始写法没有留存。
- 清洗之后，筛选下拉、表单、采集模板匹配、CLI 驱动家族四处用的是同一套值，
  不会再出现「表单里有华三、筛选里查不到」这种事。

### 顺带修掉的六处
- `assets/forms.py` 把 choices 的厂商值换成归一后的代码却没同步 `form.initial`，
  两边对不上会让 `<select>` 退回「请选择」，编辑一次就把厂商清空。
- `net/devices/network/configuration.py` 自己维护着第二张品牌别名表（只有 cisco/h3c），
  `h3`、`华为` 在这一侧全退化成 generic 驱动：采集模板下 `display version`、netmiko 却
  用 `terminal length 0`，配置备份还会被判 unsupported。统一走 `normalize_vendor`。
- 导出链接整体覆盖 `url.search`，把服务端拼的 `?category=…&format=csv` 冲掉，
  问题明细导出 100% 落 404。改成以自带 query 为基线叠加。
- 设备页「巡检记录」页签没有表格：后端 payload 和 `logsView` 都在算，模板里没人用。
- 问题明细 CSV 吃的是当前页，21 条问题只导出 20 条。
- 告警详情是独立页，却被 `detail_payload` 按弹窗规则过滤掉 `kind='link'`，三个导航
  按钮一个都不渲染。加 `allow_links` 由调用方说明自己是谁。
## 2.39（2026-11-27）

发布 2.38 之后发现的两处。

### 厂商下拉框里多出一条 `h3`
- 台账表单会把记录里已有的厂商值原样追加成选项，标签也照抄原值。于是库里存过
  一次 `h3`（`h3c` 被截断的写法）之后，每一台设备的厂商下拉都会在「其他」后面
  多挂一条裸的 `h3`，看起来像另一个品牌。
- 根因有三层，一起改：别名表缺 `h3`（现在 `h3`/`H3C` 都归一成 `h3c`，`其他` 也认）；
  `vendor_choices` 追加前先归一化，归一得出已知选项就不再追加；台账表单同样先归一化，
  归一不出来的自由文本仍保留（台账允许自由文本），但会标成「xxx（已有值）」，
  不再是和已知品牌并排的裸值。

### 「配置备份」按钮还是跳页
- 行内按钮指向的是备份历史列表。要拿一份配置得点两下、翻一页再点「下载原文」。
- 下载视图的响应本来就带 `Content-Disposition: attachment`，直接指过去就是下载。
  现在指向该设备最新一份备份的下载；一条备份都没有时才退回历史页，让用户看到为什么空。
## 2.38（2026-11-27）

前端全量审查：一个 P0、九条 P1、三十余条 P2，共 45 处。

### 前端专项审查：剩下六条 P1

- **挂载 Vue 岛会清空表格勾选**。`mountPages` 结束时无条件广播 `app:modal-updated`，
  而 `workspace_table` 把它当成「数据变了，重取」的信号——于是打开问题明细、切任务中心
  页签、保存任意弹窗，都会让勾选的行被清空、批量按钮回落「请先选择设备」，还白打一次请求。
  广播带上 `detail.mount`，挂载不再算数据变化。
- **排序与翻页在请求未返回时点会错位**。`alert_list` 的 `sortBy` 先写 `sortKey/sortOrder`
  再 `load()`，而 `load()` 开头在 `loading` 时早退——箭头和 `aria-sort` 变了、数据没重取；
  再点同一列还会基于已改的状态反向，两个方向都拿不到想要的顺序。`jumpTo` 同样。加闸门。
- **表格请求乱序互相覆盖**。`workspace_table.request()` 没有序号也没有取消，连点两个列头
  会出现表头指向新列、表体还是旧列的排序结果，`loading` 也被先回来的那次提前置 false。
  加请求编号，只有最后一次有权写状态。
- **图表的 `role="img"` 把内部交互元素全吞了**。SVG 根上的 `role="img"` 会让所有节点的
  `role="button"`/`aria-label` 变成 presentational，读屏读不出；同时每条边都是 `tabindex="0"`，
  几十到几百个无名 Tab 停靠点。根改成 `role="group"`，边改成 `tabindex="-1"`（点击与读屏仍可用）。
- **每次刷新都让整棵 SVG 重渲染**。`syncControllerState` 每个 tick 都换新的 `expandedNodeIds`
  Set，而它参与 `visibleTopology` 等 computed——滚动、缩放、拖拽期间每个 tick 都跑一次
  全量 normalize + visible + layout（实测 80 主干 / 320 终端时 12ms 一次）。内容没变就复用旧引用。
- **滚轮与 resize 没有节流**。拖动平移早有 rAF 合帧，这两条漏了：滚轮一秒上百个事件、
  拖窗口一次上百个 resize，每个都改写状态触发重渲染。都改成合帧一次，卸载时收掉句柄。
### 前端专项审查：30 余处 P2 一次清完

**表格与弹窗**
- 改每页条数、取消筛选触发的局部刷新没有在飞行守卫，并发时先回来的响应赢，后一次操作落在已经离场的节点上。公共出口 `refreshTableWorkspaces` 加请求编号，只让最后一次落 DOM，替换目标改成响应时重新查实时 DOM。
- 详情弹窗 `open()` 无并发保护，连点两条记录后返回者覆盖前面的。加请求序号 + `AbortController` 8 秒超时（原先挂住时骨架永久转圈）。
- 捕获阶段的点击委托不看修饰键，Ctrl/⌘+点击详情被拦成弹窗内重载，不能在新标签打开。补 `button`/`ctrlKey`/`metaKey`/`shiftKey` 判断；弹窗内链接的同类问题一并修。
- 全部取消勾选后下载链接仍留着上一次的 `target_ids`，中键或右键「在新标签页打开」能下到那批已经取消的设备配置。空选择时移除 `href`，再选回来用留底还原。
- 列宽手柄是 `role=separator` 却不能聚焦、没有键盘处理，键盘用户完全调不了列宽。补 `tabindex`/`aria-valuenow` 和左右方向键，`common/table_resize.js` 与 `vue/components/data_table.mjs` 两边步长与下限对齐。
- 翻页后焦点掉回 `body`，要重新 Tab 穿越整页才能回到表格。焦点恢复扩展到分页与重置类控件。
- 服务端工具栏的「全选/反选/下载所选配置」在 Vue 表格页上永久无效：原来在挂载前同步快照选择目标，那时 Vue 复选框还没渲染。改成用时再查 + `change` 事件委托。
- 关闭弹窗只清内存草稿不复位 DOM，下次打开还显示上次的输入和上次的「保存失败」。关闭时 `form.reset()` 并清掉各类错误块。

**运维总览**
- 缩放只改 `scale` 不补偿平移，连点「＋」几次视野被甩出画布（实测 8 次漂移 1284px）。改成与滚轮一致的定点公式，锚点取画布中心。
- 按 IP 定位用 `topologyWidth/2` 当居中目标，但 `translate` 在 viewBox 坐标系，多场地或展开终端后命中节点不在视口中心（实测落在 550 而画布中心是 1000）。改用 `canvasWidth/canvasHeight`。
- 拖拽缺 `buttons` 校验：窗口外松手后回到页面不按键移动鼠标也会平移，每次漏 `pointerup` 就在 `window` 上多留一组监听。改为主动收尾 + 拆上一轮残留。
- 新增网段失败只读 `detail.detail`，DRF 的字段级错误 `{cidr: [...]}` 被丢掉，只剩「保存失败（HTTP 400）」。现在三种错误形状统一压成一行，字段键换中文。
- 节点详情非 2xx 直接 return、异常只 `console.error`，抽屉停在「未配置」且无提示；忙碌态是单例布尔，A/B 交错时先完成的会清掉 B 的。改为按 id 记状态 + 请求序号。
- 抽屉与台账不迁移焦点、无 Esc。补焦点移入/回位（回位目标存模块级 `WeakMap`，避免 DOM 节点进 `data()` 被代理后 `focus()` 抛错），Esc 按层级先关台账再关抽屉。

**任务与人员**
- 点任务行换结果区后不重新初始化表格工作区，列显示偏好和整排控件失效。换完补初始化。
- `selectTask` 把失败彻底吞掉，结果区保持旧内容无提示，用户会以为是新任务的结果。
- 人员导入的状态轮询失败一次就永久停止，导入完成后页面再也不自己发现。补退避重试，并在页面重新可见、网络恢复时续上。
- 一轮里多个导入任务进入终态时只弹一个，其余本次会话再也看不到。改成都能被看到。
- 结果弹窗里的链接拦截不去重也不显示 loading，双击并发两请求且后到的旧响应覆盖新的。加序号。
- 任务中心与任务详情没有任何状态轮询，运行中的任务不会自己变成完成。加 `task_status_poll.js`，只在有排队/运行中任务时轮，页面隐藏时停，拿到终态就停；后端补 `task_pending` 标记让模板决定。
- 任务中心两张卡片用 `role=tab` 但面板没有 `role=tabpanel`/`aria-controls`，也没实现左右方向键。补齐语义与键盘切换。
- 域分组工具栏的「已选 N / 可选 M」是服务端静态文本，勾选后永远停在「已选 0」，与页脚实时计数矛盾。两处接到同一个状态上。
- `static/app/js/devices/view_tabs.js` 整块死代码：`[data-view-tab]`/`data-view-url` 在全部模板里零出现，`fragment=pane` 的返回结构也没有对应的包裹层。删掉文件、模板引用和两个 `data-view-pane` 属性。

**Vue 岛**
- 表头全选框绑的是 `methods` 不是 `computed`，模板拿到函数对象恒真，「全选本页」永远显示已勾选。改成派生状态并维护三态。
- `innerHTML` 覆盖已挂载的岛前不 `unmount`，旧 Vue 实例仍挂在 `document` 的 `app:modal-updated` 上，之后每次弹窗保存都让这些已离场的实例再发一次请求。新增 `unmountPages()` 并在替换前调用。
- `pc_workspace` 与 `dashboard_index` 的 `selectTask`/`goTaskPage` 用裸 `fetch` 且无 `catch`：会话过期 302→登录页 HTML 时 `response.ok` 为真、`json()` 抛错被吞，点了毫无反应。补 `!ok` 判定、异常提示与请求序号。
- AI 问答页 `loadProviders` 失败就把 `providers` 置空，下拉显示「未配置」，用户会以为配置丢了。失败保留原值只报错；切换提供方失败时把下拉拨回服务端仍生效的那个。
- 详情弹窗 `loading` 期间第二次点击被整条丢弃，弹窗最终显示第一次点的行；第一次请求挂死则后续点击永久失效。改成请求序号，后者赢。
- 自绘的 IP 段弹窗没有焦点转移、没有 Esc、没有焦点圈闭，键盘用户 Tab 会走到遮罩后的表格里。补 Esc 关闭、打开聚焦首个控件、Tab 圈闭、关闭回位。
### 前端专项审查：详情页与详情弹窗里的表格完全点不动（P0）
- `static/app/vue/pages/resource_detail.mjs` 从 `this.$el.dataset.vueBootstrap` 取
  bootstrap id，而 `$el` 是 Vue 自己创建的节点——宿主 `[data-vue-page]` 上的
  `data-vue-bootstrap` 不会继承下来，永远是 `undefined`。于是排序、翻页、筛选、
  重置发出请求后拿不到新分区，抛「响应里没有详情数据」，只 `console.error`
  就没了，界面零反馈。中键在新标签打开反而正常，所以看起来时好时坏。
  改成先从宿主上找。原有的测试给 `$el` 手工塞了 `dataset.vueBootstrap`，
  正好把这个 bug 掩盖住了。
- Vue 侧的两个详情弹窗（`components/detail_modal.mjs`、`asset_workspace.mjs`）
  都不写 `[data-detail-url]`，只有旧的 `detail_modal.js` 写。`detailBase()` 因此回落到
  `window.location.pathname`，也就是列表页地址——即使 id 取对了，请求也会打到列表页。
  在弹窗打开时把详情地址写上。

### 前端专项审查：域分组勾选会跨模式残留（P1）
- `static/app/js/domain/group_members_island.js` 的勾选暂存只按页码分桶。
  「现有成员」和「添加成员」是两个完全不同的对象集合，账户与域计算机也是，
  搜索词变了更是——翻页回来沿用勾选还算烦人，跨模式沿用就是事故：
  新页面里主键撞上的行会被 Vue 预勾上，用户点「移除选中成员」就把没选过的人
  从组里摘掉了。这是目录写操作，没有撤销。
  暂存现在跟 `member_mode | candidate_type | member_query` 绑在一起，
  换了上下文就不复用。

### 前端专项审查：问题明细弹窗永远空白（P1）
- `static/app/js/inspections/analysis_problems.js` 只用 `innerHTML` 塞入片段。
  片段里是一块空的 `data-vue-page` 岛，行要客户端渲染，而 `innerHTML` 插入的
  `<script>` 按 HTML 规范不会执行——不重挂就只剩「共 N 条」和一片空白，还不报错。
  同一片段在任务详情里走的是 `device_workspace` 的 `mountPages` 路径，只修了那一条。

### 前端专项审查：其余已修的小项
- 台账弹窗「保存网段」成功后先清空 rows 再刷新，刷新失败列表永久停在空状态。
- 工具栏 `document` 级点击委托补了幂等守卫，处理器改成每次取最新实例。
### 前端专项审查：修掉的五处
- **IP 台账弹窗每一格都是空的**（`topology/ipam.py` + `operations_overview.html`）。
  后端给的是 `{cells: {key: {text, sub, code, href}}}`，模板却直接写 `row[column.key]`，
  插值出来的是整个对象。弹窗能打开、表头正常、行数也对，唯独每一格空着——这种
  「看着有数据却读不出来」比报错更难被发现，而且只要台账非空就 100% 复现。
  补了 `cell(row, key)` 取值函数，模板按 `cells[key].text` 渲染，顺带支持 `code`/`href`/`sub`。
- **保存失败被当成保存成功**（`static/app/js/common/form_ajax.js`）。原来按 content-type
  二分：不是 JSON 就一律走 `afterSave`。但视图未捕获异常是 500 HTML、CSRF 拒绝是 403 HTML、
  反代错误是 502 HTML——三种失败都会关弹窗、丢掉用户填的内容、刷新表格，一句提示都没有。
  现在先看 `response.ok`，非 2xx 一律显示具体状态码并保留输入。
- **外置保存按钮的防重复提交完全失效**（`static/app/js/common/form_ajax.js`）。原来取
  `form.querySelector('[type="submit"]')`，而告警模板、PC 配置、巡检项设置三处真模板的
  保存按钮在 form 之外、靠 `form=` 属性关联——这时拿到 null，双击就发两份 POST；
  表单内还有别的 submit（比如「测试发送」）时，被禁用的是没在提交的那个。改用 `event.submitter`。
- **弹窗保存后表格变空白**（`static/app/js/common/modal_transport.js`）。`updateTables`
  换完 DOM 只调 `initializeWorkspace`，没重挂 Vue 岛。表格主体是岛的页面（告警列表、
  资产列表、PC 日志、巡检记录、任务中心）换完只剩工具栏和空表头。
  `refreshTableWorkspaces` 那条路径早就补了 `mountPages`，这里漏了。
- **降级快照被当成成功**（`static/app/js/operations-overview/app.js`）。后端把局部查询失败
  降级成 `200 + {topology: {error}}`（`operations.py` 的 `_safe_region`），前端直接当成功：
  图上空着却显示「数据已同步」，还顺带报「尚未采集到物理链路」，三处提示互相打脸。
  现在识别出来当刷新失败处理，保留上一份快照并置 stale。

### 前端专项审查：又一处数据失真
- **「另有 N 个设备未绘制」整块不显示**（`static/app/js/operations-overview/app.js`）。
  `truncationCount` 把 `Object.values(asset_truncation)` 全用 `Number()` 相加，
  而 `operations.py:82` 会往同一个字典里写 `links: '链路超过显示上限…'` 这种字符串，
  `Number()` 得到 NaN 一路传染，`v-if` 判假。链路被截断时提示反而不出现。
  改成只累加真正的数字。

### 前端专项审查：表格与弹窗
- 台账弹窗「保存网段」成功后先把 rows 清空再刷新，刷新失败时列表永久停在空状态，
  看起来像数据被清掉了。`loadLedger` 本来就会整体覆盖，清空那步是多余且有害的。
- 工具栏的 `document` 级点击委托没有防重入守卫。虽然 `app.js` 是 `type="module"`、
  ESM 有模块缓存不会重跑，但把守卫补上更稳，且处理器改成每次取最新实例。

## 2.37（2026-11-27）

运维总览的两处界面问题。

### 运维总览：台账下拉框与按 IP 定位
- **IP 台账的表单下拉框样式突兀**。`.topo-ledger__form input` 只覆盖了 `input`，
  `<select>` 完全裸着，于是「用途」那一栏是浏览器默认的白底黑字，在一片深色面板里
  格外扎眼。现在 `input` 和 `select` 共用同一套外观（底色、边框、圆角、聚焦环），
  下拉箭头用内联 SVG 自绘成同色——原生黑三角在深色底上几乎看不见。
- **按 IP 定位跳不到折叠起来的设备**。`locateByIp` 只在 `this.topology` 里找，而那是
  经过 `visibleTopology` 过滤的可见图：终端只有在父节点展开时才进得去，所以挂在
  未展开主干下的设备永远找不到，直接落到台账兜底——打开一个侧边详情，而不是在图上
  看到它。现在先查完整图，命中后把父节点展开、等一次渲染让布局重算，再按新坐标定位。
  不展开就取坐标的话，视口会平移到一个基于旧布局的空位置。
- 展开判定抽成 `topology.js` 的 `parentToExpand(node, expandedIds)` 纯函数，加了两条
  测试：一条验返回的父节点正确（含已展开、主干节点、空输入三种边界），一条验展开后
  该终端确实进了可见图。

## 2.36（2026-11-27）

这一版是域控流程的专项：四路并行审查覆盖了连接、同步、写操作、成员关系、
BitLocker、统计和 Web 层，改掉的问题里有四处会让功能整体不可用或误伤数据。
另修了表格工作区一处让两个前端测试长期为红的实现问题。

### 域控：同步范围收窄不再误停用账号
- 停用判定的依据从「base_dn 以内外都没见到」改成「本次 filter 与上次成功同步一致」。
  原来只挡了 base_dn 收窄；`user_filter` 改成带条件、或绑定账号只对部分 OU 有读权限时，
  实际命中集合变小而 base_dn 没变，一次同步就会把范围内没见到的账号整批写成
  `is_active=False`，首页的「正常/异常」计数直接反转。
- 同步任务现在把 `base_dn` / 三个 filter 存进 `parameters_snapshot`，执行时与上一次
  成功同步比对；不一致就只更新见到的对象，不推断谁被停用。

### 域控：三处会让功能整体不可用的问题
- **添加成员的候选范围**从 `distinguished_name__iendswith=base_dn` 改成按规范化 DN 在
  Python 侧比对。MariaDB 把它编译成 `LIKE '%base_dn'`，大小写取决于列排序规则
  （这套库是 `utf8mb4_bin`），而配置里的 base_dn 与 AD 返回的 DN 在大小写、逗号后空格
  上常常不一致——一旦不一致，候选列表恒空，「添加成员」这条路走不通且不报错，
  因为 DN 校验走的是 casefold 比较，配置本身合法。
- **组快照为空时跳过成员关系发布**。原来是拿到空快照就全删重建：`group_filter` 改成
  匹配不到、或绑定账号被裁掉 `member` 属性读权限（AD 静默省略属性，结果码仍为 0）时，
  `DomainMembership` 与全部 `group_names` 被清空，之后移出操作又被「不是已同步的直接
  成员」拒掉，界面上没法自救。
- **OU 归属的 DN 切分**只按未转义逗号切，不再用裸 `split(',')`。AD 里 CN 可以带逗号
  （改名成 `Smith, John`），裸切会把 `' John,OU=Sales,...'` 当 OU 写进库，PC 的组织
  归属从此一直是错的，而且每次同步都重写一遍错值。

### 域控：导入表格的两处资源耗尽
- xlsx 的列位置来自上传者可控的单元格 `r` 属性，写成 `r="AAAAAAAAAAAAAAAAAAAA1"` 就能
  让无界 append 吃掉几 GB 内存，而 20 MB 检查限的是解压后总大小、触发只要 30 字节。
  现在列号超出表格实际列数直接判解析失败，`_column_index` 对缺失/非法坐标返回 None，
  不再把 `str(None)` 的字母算成列号。
- CSV 分支补上与 xlsx 对齐的字节上限，先卡大小再 `read()`。原来一次读全量再逐行建 dict，
  100 MB 的表格能把 Web 进程打掉，而行数上限要等全部解析完才检查。

### 域控：批量操作的上限
- `MAX_DOMAIN_OPERATION_TARGETS` 从 500 提到 5000，与入队侧对齐。域账户上千是常态
  （批量停用离职账号、批量移 OU），500 会让这类操作直接拒绝且没有替代路径。
### 域控：第二批（安全、重试语义与导入）
- **明文绑定默认拒绝**。新增 Domain_Controller_Config.allow_insecure_bind（迁移 0079）。
  没开 SSL 又没勾这个开关时 connect() 直接拒绝——SIMPLE/NTLM 绑定会把域账号口令
  明文送上网络，而这个账号的权限通常远大于普通用户。存量现场能显式续命，且这个
  决定留在配置里可审计。
- **新建用户成功后回写本地镜像**。_update_local_mirror 原来对 create_user 直接跳过，
  导致导入阶段「登录名/DN 是否已存在」的检查对新建用户恒为假，同一份表格导两次会
  得到两批失败任务而拿不到任何冲突提示。现在用 get_or_create 落一行（is_active=False，
  AD 新建默认禁用），不覆盖已有行。
- **中断重试区分两种后果**。abort_password_domain_task 原来把 QUEUED 和 RUNNING 写成
  同一个 interrupted 标记，而重试门禁只认 stage 键，于是执行中的也能重放。
  现在排队中写 not_started（重放安全）、执行中写 manual_intervention_required（禁止重放），
  因为执行中被打断时 AD 侧可能已经 add 成功、只是密码没设。
- **写操作结果不确定时禁止自动重试**。move_ou 这类操作如果在读结果时抛异常，
  AD 里很可能已经生效，但原来记为普通 FAILED 并允许拿旧 DN 再发一次。现在标记
  write_result_unknown，重试门禁拦住并提示重新同步核对。目录明确返回错误码的情况
  仍按可重试处理——那是确定的失败。
- **批量操作上限 500 提到 5000**，与入队侧对齐。

### 域控：表单与前端
- **表单错误不再被压成一句话**。批量操作和导入校验失败时，字段级原因（缺密码、
  不能选既有账号、两次密码不一致）现在会拼进提示，而不是只回「参数无效」。
- **计算机页签的动作不再被账户页签覆盖**。三个面板各有一份动作下拉框且共用同一个
  弹窗，JS 用 querySelector 只拿到第一个，导致计算机页签提交的永远是账户下拉框的值
  ——实际效果是计算机批量操作完全不可用。改用 show.bs.modal 的 relatedTarget
  定位触发面板。
- **must_change_password / password_never_expires 的目标状态改成三态下拉**
  （请选择 / 启用 / 取消）。原来是 checkbox，漏勾等于「取消策略」且对整批账号生效，
  无法区分用户意图。不选会被表单拦下。

### 域控：统计口径
- 「域分组」总数只算 is_available=True 的行。publish_memberships 对消失的组只标不可用
  不删行，把这些行算进来会让总数永久偏大，而这些组在成员管理里又被判不可用——
  两处口径必须一致。

### 实机验证备忘
- 新增 docs/domain-manual-checks.md：这一版有十条改动只能在真实 AD / LDAPS / BitLocker
  环境里确认。逐条写了怎么验、通过判据、以及已知的风险点（比如 AD 新建用户的默认状态
  被 GPO 改过时 is_active=False 会与实际不符）。开发机上没有这些环境，所以这些改动
  目前只有单测覆盖。
### 表格工作区：Vue 岛重挂改用注入的 window
- `refreshTableWorkspaces` 里重挂 Vue 岛的那行直接引用了全局 `window`，而整个函数
  的其他部分都用传进来的 `browserWindow`。在没有 `window` 的环境里这行会抛
  ReferenceError，被外层 catch 吞掉后走整页跳转兜底，顺带把后面的焦点恢复也跳过。
- 浏览器里 `browserWindow` 就是 `window`（`table_workspace.js:21` 就是那么传的），
  所以实际浏览行为没有变化；改的是依赖变成显式的，测试环境也能跑通。
- 这条修完 `tests/frontend/table_workspace.test.js` 的排序与筛选两条从红转绿，

  前端 109 项全过。

### 导入与外部连接：专项审查后修掉的五处
- **XML 防线可以绕过**（`net/infrastructure/xml_safe.py`）。原来只取前 4096 字节查
  `<!doctype`，而 XML 允许根元素之前出现任意长的注释——把 DOCTYPE 放在第 4096 字节
  之后就大摇大摆走过去。实测 5 KB 的 payload 能被 `ElementTree` 展开成上百万字符，
  四层嵌套即可撑爆 Worker。改成全文扫描（响应体本身已有 4 MiB 上限，代价可接受）。
- **人员回岗后离职日期永不清除**（`net/people/directory/sync.py`）。停用分支只在字段为空时
  写当天日期，而回到在职的路径不主动清，于是留下「在职 + 有离职日期」的自相矛盾记录。
  更麻烦的是 `_person_matches_record` 只在 record 带该键时才比较，这条脏数据之后每次
  同步都判 unchanged，永远自愈不了。现在在职且快照未带该字段时置空。
- **人员同步没有停用规模守卫**（`net/people/directory/sync.py`）。原来一次同步可以把大半个
  花名册标记离职，而这种批量停用几乎总是「范围被收窄」而不是「这批人一起离职」：
  收窄可能来自 `root_department_ids` 改动，也可能来自管理员在飞书/钉钉后台取消某个部门的
  应用可见范围——后者本系统零配置变更、没有任何痕迹，而定时同步又不经人工预览直接落库。
  现在停用数超过本地在职 50%（且在职 ≥5 人）时整份快照判为无效，提示核对根部门设置。
- **空采集项记成功**（`net/devices/network/snmp.py`、`net/infrastructure/http_collectors.py`）。
  `selected_items=[]` 时 `missing` 恒为空集，SNMP 与弱电 API 两条路径都落到 `success` + 空 data，
  巡检台因此虚增成功台数——与 `collector.py` 里「空请求不能记 success」的注释直接冲突。
  API 侧还会真的发一次 `?fields=` 空参数。现在显式空列表判 failed。
- **ifHighSpeed=0 丢掉有效的 ifSpeed**（`net/devices/network/snmp.py`）。RFC 2863 允许
  `ifHighSpeed` 返回 0 表示未知或小于 1Mbps，原来把 0 当有效读数，带宽显示 0 并连带把
  traffic 的利用率退化成 None。同一对 OID 在 `traffic.py` 里用的是「0 就回退」，两处语义
  相反，现在统一为回退。

### 导入与外部连接：审查发现但未修的问题
四路并行审查（导入链路、告警投递、人员目录、设备采集与门禁）共报出 2 条 P1 和 6 条 P2
尚未处理，都记在这里而不是悄悄放过：

- 告警投递泵零限流：worker 每轮 4 条、轮间隔 5 秒，约 47 条/分钟，是钉钉单机器人
  20 条/分钟上限的 2.3 倍。超限返回 130101 被判可重试，但重试固定 30 秒且所有重试行同秒
  齐发，三次之后写 FAILED，告警内容永久丢失且没有任何丢失提示。
- 告警重试窗口总共 60 秒，FAILED 之后没有任何重驱入口：`_claim_deliveries` 只领
  pending/retry/租约过期的 sending，`AlertDeliveryAdmin` 的 `has_change_permission` 恒为
  False，人工恢复只能改库。webhook 故障超过一分钟，这段时间的告警就等于全丢。
- Excel 模板的日期单元格被当成序列号原文。用下载的 xlsx 模板在「入职日期」里输入
  2026-01-15，Excel 存成 `<v>46037</v>`，导入报「time data '46037' does not match format」，
  整份文件被拒。模板样例行走的是 inlineStr，所以「模板样例可直接导入」那条测试恰好绕过。
- 更新式导入时，日期与数值列的空单元格会被当成「清空」：同一份 CSV 里文本列空着保留旧值，
  `hire_date`/`memory_total_gb`/`cpu_*_count` 却被写成 NULL，界面仍提示「更新 1 条」。
- 域账户导入把行级错误全部压成一句「域账户表格校验失败」，500 行的表只能人工二分。
- 上传体积上限在文件已完整落盘之后才生效，框架层与部署层都没有请求体上限。

这几条的共同点是改动会碰到语义（清空 vs 保留、限流阈值、模板日期格式），需要先定下来
再动手，不适合夹在本次修复里一起做。
### 导入与外部连接：又修掉七处
- **弱电设备告警渲染成 UUID**（`net/alerts/messages.py`）。`_asset_identity` 里有个
  `if target_type != 'monitor' else None`，把 `WeakCurrentDevice` 整个排除在外——
  而它本来就在 `TARGET_MODELS` 里。弱电设备告警永远显示「设备异常：5a175cc6-…」，
  设备名和 IP 全丢，值班人看不出是哪台机器。
- **恢复通知标题写成「设备异常」**（`net/alerts/templates.py`）。两种预设的标题都写死
  「设备异常：{device_name}」，状态行又是英文枚举，于是恢复通知和新故障长得一模一样。
  新增 `status_label` 变量，预设改用 `{status_label}：{device_name}`；用户自定义模板里
  写死的字段不受影响。
- **门禁 HTTP 状态码坍缩成一句话**（`net/access/adapters.py`）。`raise_for_status()` 抛的是
  `requests.HTTPError`，而调用方只把 `ValidationError` 当可读原因、其余记成
  「门禁平台采集失败（HTTPError）。」——401/403/500 和路径写错全是一句话。
  统一走 `_http_get`，连接错误和状态码都翻成可读的 `ValidationError`。
- **SNMP 配置错误被归成设备异常**（`net/devices/network/snmp.py`）。
  `validate_collection_settings` 原来在 try 之外，`ValidationError` 一路逃到
  `except Exception`，被归成 `response`，报「SNMP response error」且 `reachable=True`——
  运维会去查设备协议，而真正要改的是模板里的 scale 或 OID 名。现在归到
  `invalid_configuration` 通道（那个通道本来就有，只是没接上）。
- **厂商温度 OID 的 0/1 状态码被当成温度**（`net/devices/network/snmp.py`）。代码注释
  声称要挡「十分之一度和 0/1 状态码」，但判据只有 `-273.15 <= v <= 1000`——0 和 1
  恰好都落在里面，实测 0→0.0℃、1→1.0℃。现在单独排除这两个值。
  十分之一度那种没法从代码判断，已记进备忘。
- **设备 API 的失败原因被覆盖**（`net/infrastructure/http_collectors.py`）。只要状态不是
  success，message 就被改写成固定串「部分巡检项未成功；请查看各项证据。」，
  底层已经写好的 HTTP 401、超时、未配置 api_url 全部丢失。现在只在 message 为空时才填默认值。
- **认证失败被伪装成权限不足**（`net/people/directory/dingtalk.py`）。名字解析阶段的
  `except DirectoryAdapterError` 捕获了整个基类，认证过期和限流也被改写成
  「请检查通讯录可见范围及读取权限」——运维照着去后台开权限，而真正该做的是重新授权。
  现在 `DirectoryAuthenticationError` 和 `DirectoryRateLimitError` 原样抛出。

### 导入与外部连接：两处导入缺陷
- **域账户导入表头带空格就整列读空**（`net/domain/user_import.py`）。校验用 strip 后的
  名字、取数却用原始名字，于是「登录名 」能通过必填列检查，随后整列读成空串，
  报「第 2 行存在空的必填字段」，用户对着一列填满的登录名找不到问题。
  现在校验和取数共用同一套名字。
- **导入报错行号不是文件真实行号**（`net/data_exchange/inventory_csv.py`）。
  `enumerate(reader, start=2)` 数的是 csv 记录数，而 `DictReader` 会静默跳过空行，
  空行之后的行号全部偏小。改用 `reader.line_num`。

### 需要实机验证的清单
- 新增 `docs/integration-manual-checks.md`：九条只能在对端环境里定论的问题（飞书入职时间
  字段、根部门 ID 的形态、两家的业务错误码、十分之一度的温度 OID、Excel 日期单元格式、
  告警渠道真实限流阈值、目录限流的实际触发点、门禁事件量量级、设备 API 响应体积）。
  每条写了怎么验、以及验完要改哪里。这些在验之前，相关行为是未知而不是正常。

## 2.35（2026-11-27）

### 采集状态不再被「本就不支持」拉低
- `config_info` 是入队时强制加的每日配置备份，但原生配置只支持 Cisco 和 H3C。
  以前不支持的厂商（华为、锐捷、通用交换机，以及非大华的弱电设备）会被判
  `partial`，接着写一条 `Error_*`、记一次异常、每轮再补一条 critical 采集告警。
  现在 `unsupported` 算「本就不适用」，不参与缺失判定（`ssh_collectors.py`、
  `http_collectors.py`）。这类设备终于能显示正常。

### 「数据不足」从「正常」里分出来
- 采到回显但算不出结论时，以前判 `unknown` + `info`，健康度只认「非 info」，
  于是首页显示绿色、写不进 Error、也不会告警。新增 `health_status="incomplete"`，
  汇总里单列 `incomplete_count`，既不进正常也不进异常——它既不是好也不是坏。

### 后台作业不再被一条异常打死
- `worker.run_forever` 以前只 catch `OperationalError`，主线程里的清理、对账、
  排计划调用只捕获 `ValidationError`。任一条 `IntegrityError` 或 `ValidationError`
  冒出来就整个进程退出，队列和告警一起停。现在维护段逐块包边界，主循环兜底
  记日志后继续。

### 库存回写失败不再吞掉采集结果
- `refresh_asset_inventory` 跑在采集事务里，它抛异常会把巡检记录、Error 行、
  target 终态一起回滚，target 停在 `RUNNING`，重试三次后只留下一条「租约过期」。
  现在与配置备份用同一层隔离，库存写失败只记日志。

### 模板与计划
- 弱电模板匹配补了通配回退：精确 → 同厂商任意类型 → 任意厂商同类型 → 通配。
  以前只回退到 `(vendor, "")`，而种子模板一律 `vendor=""`，填了厂商的设备
  拿不到种子的采集项和阈值。
- 停用的父模板不再继续被继承（`template_settings` 沿父链检查 `is_enabled`）。
- 计划里被停用的设备只从本轮范围剔除，不再让整个计划永久抛错；配置错误的
  计划按正常节奏推进 `next_run_at`，不再每个 poll 重试一次。

### 目标级执行互斥
- 同一台设备同一时刻只允许一个活动任务采集它。以前 task 级 `scope_key` 含
  目标 id 列表，目标集合一变就换键，「A+B」和「A+C」能同时跑，A 被采两次，
  落两条记录、发两条告警。
- 目标级互斥本身一直是有效的：`0040_mariadb_active_target_scope` 用 `STORED` 生成列
  `net_active_execution_scope`（活跃态取 `execution_scope_key`、终态为 NULL）加唯一索引
  `net_target_active_scope_mysql`，补上了 MariaDB 不支持条件唯一约束（`W036`）的缺口，
  数据库层真实生效。这轮加的是入队时的**显式预检**，价值在于把「数据库拒绝」换成
  能指名设备的提示，不是补一个漏洞。

### 告警保留
- `AlertEvent` 不再列为任务清理的 blocker：每个终态巡检任务都会建一条 summary
  事件，把它当 blocker 的结果是所有任务都删不掉、历史无限增长、清理每轮空转。
  现在任务过期时连它的告警一起删（投递行是 CASCADE）。

### 其他
- 配额等待超时写进 `error_message`，不再只留进程日志，也不会被笼统记成「租约过期」。
- `traffic` 里没有端口带宽的接口不再让整项卡在「数据不足」：只要还有接口能判且
  没超阈，这一项就是正常。
- `alert_items` 不再被无条件丢弃，「按设备关闭告警项」真正生效；空列表视为未配置。
- 无适用项判空时排除强制的 `config_info`，模板把指标全标为不适用时任务不再静默空转。
### AI 助手页（此前只在方案文档里，现已落地）
- `ai_assistant/` app 七个迁移：会话与消息、知识库条目（向量列走原生 SQL）、
  单例 `AiSetting`、可切换的 `AiProvider`，以及 token/延迟/思考开关三个补充列。
- 检索是向量 + 关键词双路，向量路用 `VEC_DISTANCE_COSINE`，融合用 RRF 排名；
  向量路失败自动退化成纯关键词，不用手工切。
- 单页前端 `static/app/vue/pages/ai_chat.mjs`，接口挂在 `api/ai/`。
- 方案之外多做四块：多服务切换（页面上增删改、切当前服务，不必改环境变量重启）、
  用量观测（prompt/completion token 与往返毫秒）、`retrieve_test` 检索自检接口、
  知识库的列表/新增/表格导入/删除。
- `docs/architecture-rest-vue.md` 的「已迁」从 3 补到 4，批次表与目录补上 AI 问答页：
  整页 Vue（`pages/ai_chat.mjs`），接口挂 `api/ai/` 而不是 `/api/v1/`，因为它不是资源 CRUD。
- 新增 `docs/ai-assistant.md`：写已实现的行为——一次提问的链路、五张表、三层配置、
  RRF 融合与两个阈值、阈值标定怎么看、知识库维护、六种拒答的分工、已知边界。
  原 `docs/ai-assistant-design.md` 保持「设计」身份不动。
### 第二批：判定、队列与清理的边角
- **采集未完整成功的兜底分支**补上显式 `severity`：原来靠 `data_state=partial`
  推到 `info`，在新增 `incomplete` 态之后会被误判成「数据不足」而不是异常。
- **温度读数**加范围校验（-273.15–1000℃）：厂商 OID 常返回十分之一度或 0/1
  状态码，以前会直接当 ℃ 用，得到假读数或假超阈。
- **严重级别**改按 `analysis_item` 判关键项（`domain_trust`、`cpu_health`、
  `temperature`），不再只认 PC 侧的两个中文标题——同一种物理风险在设备侧和 PC 侧
  以前会拿到两个级别。
- **空目标集**不再判成功：`0 == 0` 会让一个什么都没跑的任务显示 100% 正常。
- **清理头部饥饿**：先切片再过滤会让最老一批被拦住的记录永久堵住入口，现在多扫
  几倍并删够即停。
- **没有 task_target 的记录**不再静默泄漏：它匹配不上任何 join 条件，以前既不
  受保护也永远删不掉。
- **计划 DST 兜底**：`make_aware` 遇到不存在的本地时刻不再让整个计划抛错。
- **任务总结**里对同一条查询的重复求值收敛为一次。
- 渠道停用的说明文案从英文改为「渠道已停用，未发送。」，与「发送失败」区分。

### 复查后撤回的三条
- 「`RETRY` 显示成 `PENDING`」不成立：`AlertEvent.Status` 本来就没有 `RETRY`，
  投递行在重试时事件仍是待发送，语义正确。
- 「收尾与续约时钟不一致」不成立：两者都用 `timezone.now()`；`renew_lease` 里
  那个 `Now()` 是刻意的锁内 fence，注释已写明。
- 「持续故障每轮重复通知」不成立：`get_or_create` 按 `target_run` 去重，每个任务
  最多一条事件，一轮巡检通知一次是应有的。
### 上千台设备不再被入队上限拒绝
- 单任务目标数上限从 500 提到 5000。上千台设备是常态，原来一个「全量」计划
  在超过 500 台时会直接抛 `ValidationError`，而计划侧不推进 `next_run_at`，
  结果是一个永远不会成功的计划，每 5 秒重试一次、写一条错。
- 目标行改成 `bulk_create` 分批写入（每批 200）。原来是一条条 `save()`，
  在一个事务里发 N 条 INSERT——注释里写着「5 万条能把 worker 卡住」，但那个
  逐条 save 一直没改成批量，上限只是把症状挡在了 500。
- 域控任务仍走逐条 `save()`：`TaskTargetRun.save` 里对域控快照的敏感值检查
  是唯一做这件事的地方，`bulk_create` 会绕过它。
- 入队前的「目标是否正被别的任务采集」预检改成按批查，避免一条几公里长的
  `IN (...)`。
- 新增测试：1200 台设备进一个任务（`total_targets` 与目标行数一致、每个目标
  都有互斥键），以及超过 5000 会被拒。

## 2.34（2026-11-26）

### 域同步的停用范围
- 收窄目录搜索范围不再误停用范围外账号。原来 `Domain_Account.objects.exclude(
  login_name__in=seen_accounts).update(is_active=False)` 是全表操作，搜索起点改成
  某个 OU 之后，「范围内没见到」等于「该停用」，范围外的账号会被整批标成本地停用
  （不会去 AD 禁用，但统计、活跃账号列表、缺失登录判定全部跟着错）。
  现在只在 `base_dn` 子树内停用，`base_dn` 为空时一律不动。计算机同规则。

### 维护窗口的抑制口径
- 维护窗口改成「剔除」语义：汇总通知照发，但维护中那台设备不再计入
  `total/normal/abnormal/failed/cancelled/skipped/info` 七个计数，也不出现在
  「故障示例」和「恢复示例」里。
- 删掉投递层那段永不生效的 `exclude`：summary 事件的 `target_type` 恒为
  `'task'`，与 `MaintenanceWindow.TargetType` 的三个资产类型永不相交，
  它从上线起就没有拦下过任何一条。

### 告警通知模板可以有多套
- `AlertNotificationTemplate` 去掉单行锁死（`key` 主键 + `CheckConstraint`），
  改成用 `id` 主键的命名模板，带 `trigger`（`summary` 任务汇总 / `device`
  单设备告警）与「每种 trigger 一个默认」的唯一约束。迁移把原来那一行转成
  「默认任务汇总」，数据不丢。
- 新增 `AlertChannelTemplate` 绑定表：模板和渠道之间多一层，一个渠道可以绑多套
  模板，`(channel, trigger)` 唯一。这样同一个 webhook 只配一次地址和密钥，
  想发两种内容就挂两条绑定，不用把 webhook 抄两遍。

### 单设备告警
- 补上单设备通知链路。原来 `abnormal` / `recovery` 事件只写 `status='recorded'`，
  **从不创建投递行** —— 系统里只有任务结束后的汇总，没有任何「某台设备出问题了
  就通知」的路径。
- 判定条件：该渠道绑了 `trigger='device'` 的模板才发；没绑就不发，不会因为
  建了个渠道就把每台设备的异常都推一遍。设备在维护窗口内时同样不发。
- 发送时按渠道模板渲染：`build_alert_message(event, channel)` 现在会用
  `resolve_template(channel, 'device')` 渲染标题和正文，变量集是设备维度
  （`{device_name}` `{device_ip}` `{target_type}` `{status}` `{occurred_at}`
  `{tasks_name}` `{issues}` `{recovered_count}` `{details_url}`）。
- 任务汇总也改成按渠道渲染：同一份汇总发给两个渠道时，两个渠道各用自己绑的模板。

### 告警投递与资产写入
- 邮件渠道的投递租约从 30 秒延长到 300 秒。SMTP 握手 + TLS + 大附件经常超过
  30 秒，租约到期后另一个 worker 会把同一条重新领走，用户收到两封一样的邮件。
  webhook 仍是 30 秒。
- 入队加目标数上限（500）。原来逐条校验、逐条 save 且没有上限。
- 停用/启用改成幂等：表单带目标状态而不是让服务端「反过来」，重放同一个请求
  不会把设备又切回去。老调用方只传 pk 时仍按翻转处理。
- 设备编辑加乐观锁：表单带 `form_revision`（`updated_at`），提交时与库里比对，
  不一致就拒绝保存。两个人同时改同一台设备时，后保存者过去会整体覆盖前者，
  还会把巡检刚刷新的 `os_version` 改回旧值。
- CSV 导入的主键冲突单独提示。以 IP 为主键时是「先查后插」，两人同时导入同一批
  数据会撞唯一约束，原来一律报「数据库写入失败」，用户会反复重试同一个文件。

### 界面
- **模板和渠道的配对挪到了告警策略上**。策略里每个渠道各配「任务汇总模板」和
  「单设备告警模板」，配对随策略一起冻结进任务，任务跑起来之后再改策略不会
  影响已经在路上的通知。渠道本身只管地址和凭据。
- 投递行新增 `template`：建行时就定下用哪套模板，发送时直接用它渲染。
- 「模板配置」改成「告警通知模板」，弹窗里多了模板列表：按「任务汇总 / 单设备告警」
  分组，点名字切换编辑对象，底部可以新建和删除。默认模板不可删除，要先把别的
  设为默认。
- 表单多了「模板名称」和「通知时机」两个字段。通知时机决定可用变量集：任务汇总
  用任务维度变量，单设备告警用设备维度变量；填错会直接报在对应字段上。
- 渠道编辑里多了「任务汇总模板」和「单设备告警模板」两个下拉。前者留空是「使用
  默认模板」，后者留空是「不发送单设备告警」——建了渠道不等于订阅了设备告警。

### 拓扑绘制
- IP 解析不出网段的终端不再静默消失：没有物理父节点也推断不出子网时，兜底挂到
  本场地 tier 最小的主干节点上，`attachment_source` 标成 `orphan`。原来这种终端
  直接跳过，节点没有 `parent_id` 前端就不画，而顶部「另有 N 个设备未绘制」只统计
  被截断的资产，数字对不上。
- 链路读取上限从 1000 提到 5000，payload 增加 `links_truncated`；超限时在
  `asset_truncation` 里给出提示，不再只画出一排孤立单机。
- 画布拖动改成每帧提交一次（`requestAnimationFrame` + `pendingPan`）。原来每个
  `pointermove` 都整体替换 `viewport`，整棵 SVG 跟着重渲染。

### 其它
- 配置备份的对比页、ZIP 提示、manifest 列语义、差异表截断（见 2.33 节）。
- 服务器端口留空的报错不再指向 IP。
- 配置 ZIP 导出改成写 `SpooledTemporaryFile`（超过 8 MB 落盘）再用
  `FileResponse` 分块发送，几百台设备的压缩包不再整个留在内存里。
- 域同步刷新 `group_names` 时只更新真正变化的行。
- 新增 `manage.py purge_orphan_backups`：列出设备已不存在的配置备份行，
  加 `--delete` 才真删。设备删掉后这些密文行没有外键约束会永久留着，
  但清理不可逆，所以做成手动命令而不是删除钩子。

## 2.33（2026-11-25）

### 巡检采集口径
- 「能力不支持」不再降级巡检状态：弱电、sangfor、未注册厂商返回
  `status='unsupported'` 时，过去会把 success 降成 partial（data 只有
  config_info 时直接 failed），这些机器每天第一次巡检必然 partial。
  「不支持完整配置备份」这条 finding 保留，但不再算失败。
- 空请求或不可达不再记 success：弱电、sangfor、网络设备三个采集入口在
  `selected_items` 为空时都返回 success，而实际既没连上也没采到任何东西。
- 入队拒绝空 `selected_items`：过去能建出任务，服务器会正常连一次 SSH、
  循环为空、记 success。
- Linux 的命令级错误不再丢：原因写在 `raw['command_errors']`，而落库只认
  `collection_errors`，exit code 和 stderr 进不了 details。
- 拓扑批次创建移进采集 try：`begin_topology_batch` 抛错会把一次没跑的采集
  记成 FAILED；`payload is None` 的路径也补上错误留痕。

### 维护窗口与资产写入
- 批量建窗口下沉校验：REST 侧过去完全不校验 `target_ids` 存在性，可写孤儿
  窗口；同一资产同一时段可重复登记。现在存在性校验 + 区间去重都在共用的
  `create_windows` 里，用事务包住。
- 维护方块四桶相加等于总数：停用且未结束的窗口过去落在三块之外。
- 停用/启用接口非法 pk 返回 404 而不是 500。
- 服务器端口留空的错误提示不再指向 IP。

### 配置备份
- 历史 / 对比 / 下载三个页补上入口：视图功能完整但全仓零反链，用户只能手打 URL。
- 对比页候选收窄为「比当前更旧」：选中更新的版本会让旧/新标签和 +/- 行数
  整个反转。手工构造 `?against=<更新版本>` 会明确 404。
- ZIP 超 500 台时报告实际台数，不再统一回「请选择有效的设备」。
- manifest.csv 拆列：一列过去既写 scope 又写错误文案，现在拆成 `scope` + `notice`。
- 差异表截断优先保留变更行：差异靠后时用户看到「新增 N 行」却找不到变化。

### 告警投递
- 钉钉 / 飞书的限流被记成永久失败：两个适配器对响应体里的 `errcode != 0` /
  `code != 0` 一律判不可重试，但限流是 **HTTP 200 + 响应体错误**（文字是
  「send too fast」），5 次上限内一次都不重试，突发时直接丢告警。改成按响应体
  里的限流措辞判定，不硬编码错误码。
- 一行坏数据让整条投递队列停摆：取行和渲染原来在 `try` 外面，channel.settings
  解密失败或事件序列化异常会逃出 for 循环，本批剩余行不处理；claim 按创建时间
  排序，坏行每轮都在队头。移进 `try`，单行失败只记 warning。

### 设备表单与维护窗口
- 服务器「SSH 端口」留空必然保存失败：`port` 统一改成非必填，但 `Server.port`
  是 NOT NULL，None 一路落到 INSERT，最后被翻译成「请检查 IP 是否已存在」。
  改成按模型列是否允许 NULL 决定必填性。
- 删除维护窗口的 `next` 是开放重定向：收到外部地址会原样 302 出去。已加
  `url_has_allowed_host_and_scheme` 校验。

### 知识库与检索
- 长文档切段会重复一整段：`split_chunks` 追加后没清空缓冲，进入按行切的分支时
  旧内容被重新拼进去，同一段入库两次、检索时占两个结果位。
- 表格导入吞掉正文换行：先 `splitlines()` 再喂 csv，跨行引号字段的分隔符插不回去。
  改成 `csv.reader(io.StringIO(text))` 直接吃原始文本。
- 知识库删除接口读 `request.POST` 而前端发 JSON，永远取到空 id；非法 id 还会让
  `filter(pk='')` 抛 ValidationError 变成 500。改成解析 JSON 并把非法 id 挡成 404。
- 向量检索故障被当成「越权提问」：所有异常都吞成空列表，连「没配 AI 服务」也一样。
  现在没配单独上抛，其余降级并记 warning。
- AI 接口的错误原因前端看不到：后端用 `error` 字段，前端只读 `message`，
  提示全退化成「请求失败（400）」。两边的字段名现在都认。

### 列表与权限
- 只读账号在首页任务栏翻页、拓扑页 IP 查询都 403：两个纯 GET 视图漏在
  `READER_VIEWS` 外面。
- 告警列表切列排序方向相反：`sortBy` 先记列名再算方向，导致「同一列」判断恒真，
  切到新列会沿用上一列的方向取反，提示文字也跟着说反。
- 首页卡片可能重复出现同一个按钮：`detail_url` 的判断写了两遍，第二个分支没有保护。
- 维护页 `can_administer` 写死 True，非管理员看到删除按钮点了才被拒。
- 任务栏的「获取成功」恒为 0（`_outcome_expression` 根本不产出这个桶），
  异常中心的「未处理」恒为 0（常量占位）。两个死字段一起删掉。
- 网络/服务器/弱电页的勾选列只给管理员，只读账号无法反选或导出所选；
  PC 日志页的筛选控件不跟随地址栏，筛选生效但控件显示未勾选。

### 资产与巡检口径
- 巡检方块的「正常/异常 N 台」数的是记录条数：同一台设备巡检 3 次算 3 台，
  数字随重跑次数虚高。改成台数取资产表、异常按每台最新一条记录的严重级别算。
- 采集结果的接口表 / VLAN 表把「部分成功」标记丢了，一条命令失败仍判 success，
  巡检结论把不完整当正常。现在顶层带 `status: partial`，完成度判定能识别。
- 端口总数 / VLAN 数量永远填不上：采集器不产出这两个键，现在从表长度回填，
  并且只认完整的表。
- 生产路径的 SNMP 采集没有总超时，慢设备单台能跑几分钟、占死 worker 池。
- 失败状态写入本身出错时被静默吞掉，设备会永远停在 RUNNING、最后被误判成
  「租约过期」。现在记日志。
- 等待命令行并发配额超时被当成「采集失败」计入异常率且不重试，实际根本没连过设备。

### 记录页与任务栏
- 巡检记录页点历史任务时，标题换成所选任务、表格却还是最近一次的记录，
  导出也一起错。后端现在解析 `task` 参数。
- 任务栏翻页后行点击失效：点击处理器绑在任务栏元素上，翻页是整块换节点。
  改成委托到 document。

### 删除与凭证
- 有拓扑数据的设备在 admin 里删不掉：拓扑外键是 `PROTECT`，Django 的
  `delete_selected` 只要看到 protected 非空就直接拒绝，`delete_queryset`
  里那套「先删观测→链路→接口→批次」的清理永远轮不到。现在在确认页阶段
  就把设备独占的拓扑行算作「一起删掉」，其余受保护关联照旧按原样拦。
- 以 `gAAAA` 开头的明文口令不会被加密：`encrypt` 原来只按 Fernet 前缀判断
  「已加密」，命中就原样入库。这类口令之后再读出来会抛 `ValueError`，
  那台设备的详情、巡检、编辑全部报错且用户自己修不了。改成先试着用当前 key
  解密，解得开才算真密文。

### 会话与缓存
- 会话过期后所有 AJAX 静默返回 `null`：页面视图回 302 → `/login/`，
  fetch 跟随后变成 200 的 HTML，`readPayload` 返回 `null` 却被当成功载荷，
  调用方接着在 `payload.results` 上抛 `TypeError`。现在识别重定向到登录页
  和 HTML 响应，统一抛「登录已失效，请重新登录」。
- 页面缓存对真实浏览器完全不生效：`GZipMiddleware` 排在缓存中间件之后，
  `process_response` 反向执行时先给响应加了 `Vary: Accept-Encoding`，
  而 Vary 允许集合里没这一项，带 gzip 的浏览器响应永远判不合格、一次都不写。
  把 `accept-encoding` 加进允许集合，并纳入缓存身份，不同编码偏好分开存。

### AI 配置读写
- 上下文压缩一启用就 500：`call_model` 返回的是 `(正文, 用量)` 二元组，
  摘要那行把整个元组当字符串拼接，消息超过 20 条后每轮提问都报错。
  改成只取正文，并把写回摘要的动作圈进 `try`，压缩失败的旁路不该带崩提问。
- 保存配置会清空没提交的字段：输入区切一次模型（只发 `chat_model` 和
  `reasoning_effort`）会把接口地址、模型名列表、Embedding 模型、检索方式、
  两个阈值、保留条数全部写成空。`save_settings` 改成只改 payload 里出现过的键。
- 切换提供方看起来成功、实际没换：`ai_config()` 先用激活的那组覆盖，随后
  又被 `AiSetting` 里的旧值盖回去。改成提供方优先，`AiSetting` 只补它没给的项。
- 弹窗的「保留最近消息」「压缩触发条数」「思考模式」三个控件存不进去 ——
  表单里有、控件也在，但保存时没提交。补上这三个字段。
- 切换或删除提供方后，把生效那组的端点/密钥/模型镜像回 `AiSetting`。
  不镜像的话，切到一组只填了模型名的配置时，地址会沿用上一组的值；
  删光所有组后也清不掉旧地址。

## 2.32（2026-11-25）

### API 配置弹窗
- API 配置弹窗的「模型服务」和「服务端点」合并成一张通栏卡片，不再左右并列；
  已保存的那几组收进「提供方」下拉，选中即切换并回填地址，旁边就地删除。
- 去掉重复的「Chat 模型」输入框：聊天输入区的下拉本来就会即时保存当前模型，
  弹窗里再填一遍只会两处打架。保存时若还没选过，取模型名列表的第一项。
- 「检索参数」和「会话与思考」合并成 01「对话参数」，检索方式/阈值一排，
  上下文压缩与思考模式一排。

### 两个弹窗的分区顺序
- 知识库弹窗的「测试检索」原本 DOM 里排在最前，编号 03 却顶在 00 上面；
  挪到「表格导入」之后，顺序回到 00 → 01 → 02 → 03。

### 静态资源长缓存
- 配置 CompressedManifestStaticFilesStorage，`{% static %}` 引用的资源在
  collectstatic 时生成带 hash 的副本并预压缩。WhiteNoise 对带 hash 的文件设
  `max-age=315360000, immutable`，bootstrap 那条 227KB 的 CSS 一次下载后不再请求。
- ES module 用的是相对路径 import，没有 hash，仍是 `max-age=0` 每次回源校验，
  改完立刻生效，不受长缓存影响。
- 顺带清掉 bootstrap.min.css 和 bootstrap.bundle.min.js 末尾悬空的
  sourceMappingURL 注释（对应的 .map 文件本来就不存在，严格模式下会让
  collectstatic 直接失败）。

### 移动端适配
- 页头操作按钮窄屏改成三列网格，原来每个按钮 width: 100% 各占一行，
  网络设备页六个按钮就吃掉一屏。
- 表格筛选区从单列 grid 改成三列，七个筛选按钮由七行压到三行。
- 小按钮（.btn-sm）和表头排序链接在 991px 以下撑到 40px，原来只有 22 到 27px。
- 分页三个控件在 375 视口下合计 376px，超出视口被父级裁掉「下一页」，
  收窄间距和页码最小宽度后塞得下。
- AI 页输入区发送按钮被两个下拉挤成 0 宽，手机上发不出消息；
  加 flex: 0 0 auto 并让窄屏工具条换行。下拉高度撑到 40px。
- 知识库弹窗 dialog 只有 max-height 没有 height，内容按内容撑到 796px，
  把底部按钮顶到视口外 7px；给 content 直接算高度。
### 测试跟随静态指纹
- manifest 给资源加 hash 后，一批断言源文件名的用例失效。在 tests/payloads.py 加
  unhashed()，比对前去掉指纹，断言仍然校验"加载了哪个文件"。
- 登录限流的 test_successful_login_clears_the_counter 原本做满 3 次失败
  （正好等于上限）还期望登录成功，是条与时序相关的 flaky 用例。改成 2 次，
  清计数失效时累计仍会触到上限。已用变异测试确认它还抓得到问题。

## 2.31（2026-11-25）

### 消息条改白底加边框
- 用户提问靠右、蓝边框；AI 回答靠左、灰边框；被拦截换警示色。
- 去掉原来的整块填色底，改成白底加一道边框。

## 2.30（2026-11-25）

### 修信息条渲染失败
- `fmtTokens` 带参数却放进了 `computed`，Vue 渲染直接报错，
  整条工具条是空的。挪到 `methods` 后恢复。

## 2.29（2026-11-25）

### token 计数与输出速度
- `Message` 加 `latency_ms`，`client.chat()` 用 `time.monotonic()` 记往返耗时。
- `/api/ai/history/` 的 `usage` 多返回 `tokens_per_second`（总 completion
  token ÷ 总耗时秒数）和 `latency_ms`。
- 输入区信息条常驻显示累计 token（0 也显示，不再被 v-if 藏掉）和
  输出速度。token 过千按 k/M 缩写。
- 实测：1200 prompt + 350 completion / 4200ms → 1550 tok，83.3 tok/s。

## 2.28（2026-11-25）

### 修输入区工具条不撑满
- `.ai-chat__composer-bar` 只有 371px 宽，整条缩在右边，统计跟着跑到右侧。
  根因是父容器没让它撑满（`align-self: stretch` 缺失）。补上
  `width: 100%` 后统计回到 x=52。
- 末尾那个空 `.ai-chat__spacer` 关掉，它只在抢宽度。

### 说明
- 之前的浏览器截图连续三轮返回同一份字节，DOM 变了截图没变。
  视觉结论一律以 `getBoundingClientRect()` 的坐标为准，截图只作参考。

## 2.27（2026-11-25）

### 输入区切换模型服务
- 输入区左侧下拉直接列出所有已配置的模型服务，选中即切换，
  不用回设置弹窗。设置只负责增删改，不负责日常切换。
- 统计（消息条数、累计 token、知识库条数）与下拉、发送按钮同一排，
  统计靠最左。

### 服务端点按参考布局重做
- 提供方下拉（DeepSeek / OpenAI / 阿里百炼 / 本地 Ollama / 自定义），
  选中自动填 Base URL。
- API Key 标注「留空表示不修改」，旁边是「清除已存 Key」。
- 模型名改成逗号分隔的单行输入，中英文逗号都认。

## 2.26（2026-11-25）

### 多组模型服务配置
- 新表 `AiProvider`：名字、Base URL、密钥密文、对话模型、向量模型、
  是否当前生效。可以存多组，点一下就切换。
- `ai_config()` 优先读当前激活的 provider，没有 provider 才回落
  `AiSetting` 与环境变量。老配置不用迁移就能继续用。
- 新接口：`GET /api/ai/providers/`、`POST providers/save/`、
  `activate/`、`delete/`。写操作仅管理员。
- 第一条自动激活；删掉当前生效那条会自动把剩下第一条顶上，
  否则配置全空。
- 设置弹窗顶部加「模型服务」卡片列表：当前那组带蓝色标记，
  其余有「切换到此」和「删除」。四块统一编号 00–03。

## 2.25（2026-11-25）

### 测试检索
- 新接口 `POST /api/ai/retrieve_test/`，管理员专用。传一句查询，
  直接跑 `retrieve()`，返回每条命中的标题、分类、距离、融合得分、
  命中来源（语义 / 字面 / 两路）。
- 知识库弹窗顶部加了「测试检索」块：输入框 + 试一下 + 结果表格。
  调阈值不该靠猜，看得见每条为什么进、为什么没进才有意义。

### 长文本自动切分
- 单条内容超过 500 字按段落切开，标题加「- 第N段」。
  整篇几千字塞成一个向量，语义会被平均掉，检索时既不像这段也不像那段。
- 切点优先空行，其次单换行，最后退化到按长度硬切——宁可切断一句，
  也不能超过 embedding 输入上限。
- 单条新增和表格导入都走这套切分。

### 分类改下拉
- 分类从自由输入改成固定枚举：设备手册 / 故障案例 / 模板说明 /
  告警规则 / 巡检规范 / 其他。自由输入会让「故障」「故障案例」
  「fault_case」各自成类，将来按分类做元数据过滤就失效了。
- 后端 `CATEGORY_CHOICES` 校验，前端下拉同源。

## 2.24（2026-11-25）

### token 用量
- `Message` 加 `prompt_tokens` / `completion_tokens`。`client.chat()` 改成
  返回 `(文本, usage)`，视图把 usage 记到回答那条消息上（提问那条记 0，
  避免一轮算两次）。
- `/api/ai/history/` 多返回 `usage` 累计值，输入区信息条显示总 token。
- 信息条与工具条同一排：统计靠左，模型下拉、思考下拉、发送在右。

### 关键词阈值默认改成不卡
- `KEYWORD_MAX_DISTANCE` 默认 0.75 → 1.0。
  打分是「命中词数 / 查询词数」，0.75 等于要求命中 25%；中文 2-gram 切出的
  词多，短查询容易整条掉下去，混合检索会退化成纯向量。
  初期靠 `RETRIEVAL_MAX_DISTANCE` 兜底，看实际命中再决定收紧。

### CSV 导入改用标准库
- 原来手写状态机处理引号，字段内含换行时 `splitlines()` 会先切碎，
  再怎么配对都晚了。改用 `csv` 模块 + `Sniffer` 自动判分隔符。

## 2.23（2026-11-25）

### 多模型配置
- `AiSetting` 加 `models_text`：可用模型列表，一行一个。设置弹窗里
  「模型与检索」多一个「可用模型」多行框。
- 输入区的模型下拉从这份列表取，选完立即 POST 保存，不用回设置弹窗。
- 页面加载时预拉一次设置（`loadSettings({silent: true})`），
  否则下拉拿不到当前值。

### 设置界面统一
- 「会话与思考」原来用自造的 `ai-chat__fieldset`，与前两块
  `config-section-card` 样式对不上，看着是散的。改成同一套卡片 + 编号 03。

### 修复
- `masked_summary()` 里引用了不存在的 `row`，`/ai/` 直接 500。
  改成从已合并的 config 取，`ai_config()` 负责写，`masked_summary()` 只读。

## 2.22（2026-11-25）

### AI 助手输入区重做
- 消息区与页面同底色，去掉了那块浅灰圆角背板。
- 输入区改成浮起来的一层：白底、圆角、投影，里面依次是多行输入、
  工具条、信息条。
- 工具条里有对话模型下拉、思考模式下拉，发送按钮在右端。
- 信息条显示消息条数、当前字数、知识库条目数。
- 修掉发送按钮被挤成竖排的问题。

## 2.21（2026-11-25）

### AI 助手页视觉重做
- 去掉卡片外层：消息区不再画边框、铺底色、加圆角，内容直接落在页面上。
- 去掉「知识库问答」标题与「只依据知识库作答」提示——与页头描述重复。
  页面标题保留在左上，两个按钮在右上，中间整块是对话区。
- 输入区改成一个整体容器：多行输入框无边框无底色，发送按钮嵌在右下角。
- 修掉 `.ai-chat__empty` 那条 1px 虚线边框——空态提示看着像个输入框。

## 2.20（2026-11-25）

### AI 助手
- **表格导入改成选文件**：`<input type="file">` 上传 CSV / TXT / TSV，
  服务端按 utf-8-sig / utf-8 / gb18030 依次试编码（Excel 在中文 Windows 上
  导出的 CSV 是 GBK）。.xlsx 是二进制格式，页面提示另存为 CSV。
- **设置加三项**：保留最近消息条数、压缩触发条数、思考模式
  （不传 / low / medium / high）。思考模式为空时不发这个参数，
  不是每个 OpenAI 兼容端点都认它，传错值直接 400。
- **提示词约束加固**：写明五类职责范围 + 明确列出范围外请求（写代码、翻译、
  常识问答、角色扮演等）+ 判定依据是「用户要办的事」而非用到的词。
  原来只有一句「不输出与运维网络无关的内容」，模型会把「写个批量改配置的脚本」
  解释成运维自动化。统一拒答话术改成「这个问题不在我的工作范围内」。

### 全屏对话窗口
- 聊天区按视口高度撑满（`calc(100vh - 19rem)`），消息区 flex 分配，
  输入框钉在底部。去掉卡片的边框、圆角和白底，内容直接铺在页面底色上，
  视觉上就是一个对话窗口而不是页面里的盒子。
- 踩到的坑：`position: fixed` 版本布局更干净，但会把页头连同「配置 API」
  「添加知识库条目」两个按钮一起盖住，所以退回受限高度方案。

## 2.19（2026-11-24）

### 检索改成混合模式（默认）
- `RAG_BACKEND` 增加 `hybrid`，并设为默认：向量路与关键词路都跑，
  用 RRF 融合排名（k=60）。原来只能在 `vector` / `keyword` 之间二选一。
- 加标题强匹配加权：标题命中查询词六成以上额外加 0.05，
  让「S5735 端口排查」这类带型号的字面条目压过语义近邻。
- 向量路失败（没配 API、上游超时）时自动退化成纯关键词，不连累关键词路。
- 页面的「检索方式」下拉改成三项，默认混合。

### 修复
- `search` / `search_keyword` 读出的主键没做归一化：MariaDB 把 UUIDField
  存成 `char(32)`（无横线），裸 SQL 读回来和 ORM 的 `str(uuid)`（36 位带横线）
  对不上，同一条记录在融合时被当成两条，`via` 永远算不出 `both`。
  统一过 `uuid.UUID()` 规范化。
- 页面的来源标签不再显示「余弦距离」：混合检索下向量距离和关键词得分
  量纲不同，混在一个列表里显示会让人以为能横向比较。改成显示命中方式
  （语义命中 / 字面命中 / 两路命中）。

## 2.18（2026-11-24）

### AI 助手改为普通页面 + 页面内配置
- 页面从拓扑页的深色壳换成普通页面风格：`header.page-heading` + `card surface-card`，
  配色取 `tokens.css` 的 `--color-*`，不再用 `--overview-*`。
- 删掉「AI 服务尚未配置，请联系管理员」那条提示。能进这页的本来就有权限配。
- 右上角两个按钮：
  - **配置 API**：Base URL / API Key / 对话模型 / 向量模型 / 检索方式 / 两个阈值。
    存进新表 `AiSetting`，**立即生效不用重启**；API Key 走项目的 Fernet 加密，
    只回「有没有」，不回明文。
  - **添加知识库条目**：单条（标题/分类/内容）+ 表格导入（Excel 复制或 CSV，
    首行表头自动跳过，重复标题跳过并列出原因）。
- 新接口：`/api/ai/settings/`、`/api/ai/settings/save/`、
  `/api/ai/knowledge/`、`add/`、`import/`、`delete/`。写操作仅管理员。
- `ai_config()` 合并 settings 与数据库：页面上填的覆盖环境变量，
  留空的回落环境变量，所以两种配置方式能共存。

## 2.17（2026-11-24）

### 新增 AI 助手
- 新 app `ai_assistant`：`Conversation` / `Message` / `KnowledgeDoc` 三张表，
  UUID 主键，`embedding` 列由迁移里的 `RunSQL` 建成 MariaDB 原生 `VECTOR(1536)`。
- 页面 `/ai/`，接口 `/api/ai/chat|history|reset/`。导航栏加「AI 助手」。
- 检索两条路径：`vector` 调 embedding + `VEC_DISTANCE_COSINE` 排序，
  `keyword` 不调模型、纯 SQL。用 `AI_RAG_BACKEND` 切换，接口与返回值不变。
- 知识库从零建：`manage.py build_knowledge` 从模型自省和
  `ai_assistant/data/troubleshooting.md` 抽出 34 条（设备字段 6 / 巡检模板 10 /
  告警规则 7 / 故障处置 11），每批 32 条算向量。
- `manage.py calibrate_retrieval` 打印工作类与无关类问题的 top-1 距离，给阈值建议。

### 与旧方案的差异
- 旧文档假设 PostgreSQL + pgvector，本项目是 MariaDB 12.3.3。
  实测 `VECTOR(1536)` + `VEC_FromText` + `VEC_DISTANCE_COSINE` 可用，不需第二个数据库。
- 旧文档的降级方案是「jieba + SQLite FTS5」，两处都不成立：本项目没有 SQLite；
  MariaDB 的 ngram 分词器本机未编译（`ADD FULLTEXT ... WITH PARSER ngram`
  报 1128 `Function 'ngram' is not defined`）。降级路径改成纯 Python 2-gram
  分词 + LIKE + 命中率打分，不引依赖。
- 两套量纲不共用阈值：vector 用 0.55，keyword 用 0.75。
  关键词的 `1 - 命中率` 在问句稍长时天然偏高，共用阈值会把有效召回全滤掉。

### 修复
- AI 页复用了拓扑页的 `.operations-overview` 壳，但那个壳是「100dvh 固定高 +
  padding 0 + header 绝对定位浮在画布上」，直接套用会让 header 变成压在正文上的
  一块黑底。`ai-chat.css` 里把 header 还原成正常流，并放开高度。

## 2.16（2026-11-24）

这一轮是拓扑页的一次连续改造，按改动性质归为一条，不再拆成多个版本号。

### 拓扑页
- 工具栏按钮全部失效：`app.js` 里一处未闭合的 `/*` 把后续代码吞掉了，
  放大、缩小、适应屏幕、重置全部无响应。模块级事件委托改为在 `mount` 之后
  用 `document` 监听，`zoom` / `fit` / `reset` / `ip-lookup` / `ip-ledger` 统一分发。
- IP 查询一律开侧边栏：图上画了的直接命中节点并居中；图上没画的用
  `kind:pk` 走同一个抽屉（`/operations/overview/node/<kind:pk>/`）。
  接口补 `kindKey` 字段供前端拼 id，不再退化成弹结果卡片。
  此前 `v-model` 在这页没同步，`this.ipQuery` 恒为空，`locateByIp` 首行就返回；
  改为直接读 `#topology-ip-search` 的值，并让 `locateByIp` 等异步台账查询。
- IP 台账改成弹窗，用拓扑页自己的 Vue 组件渲染，不嵌 iframe；
  外观沿用拓扑页的深色变量。
- 「增加 IP 段」在弹窗内完成：表单字段对齐 `IpSubnet` 模型
  （`cidr` / `purpose` 五枚举 / `vlan` / `gateway` / `pool_start` / `pool_end` / `note`），
  POST 到 `/api/v1/ip-subnets/`，成功后原地刷新台账。
- 顶部导航当前页标记改成极轻的一层底色，去掉边框和下划线。
- 占比条从 16px 亮蓝改为 4px 低对比。

### 拓扑页独立成 app
- `index/dashboard/operations.py` → `topology/operations.py`
- `index/dashboard/topology_presentation.py` → `topology/presentation.py`
- `index/dashboard/ipam.py` → `topology/ipam.py`
- 两个模板移到 `topology/templates/topology/`
- `ipam/` 这个 app 删除（从来没有模型，只有 130 行视图和 463 字节模板壳），
  `INSTALLED_APPS` 去掉 `'ipam'`
- `index/dashboard/` 只剩首页的 `views.py`

### 功能失效修复
- 「导出配置」永远禁用：`table_workspace.js` 查 `[data-configuration-target]`，
  实际属性是 `data-device-selection-target`。
- 维护窗口保存后列表不刷新：`json_script` 写在 `[data-table-workspace]` 容器外。
- 域控页保存天数后计数不更新：模板缺 `data-domain-stale` 属性。
- 任务页签切换后表格行为不重绑：引用了不存在的 `AppTableTools` / `AppModalWorkflows`。
- 表格排序翻页后只剩表头：替换片段后没重挂 Vue 岛。

### 合并与删除
- `network/payloads.py` 与 `server/payloads.py` 的装配逻辑合并到
  `index/common/device_payload.py`，两份各 210 行缩成 15 行薄壳。
- 删除 11 个零引用定义、5 个零引用模板、`is-embed` 整块 89 行 CSS。
- `workspace_actions.html`、`card.html` 当时因有测试断言依赖未删；相关测试已改到样式表与 Vue 组件上，两个文件后续删除（见「未发布」）。

### 遗留
- `weakcurrent/payloads.py` 的控制流结构（`only` 支持字符串、三张表、
  快捷返回）与另两份不同，保留独立实现，重复约 150 行记为已知债。
- `topology/views.py` 的 5 个 REST 端点前端 0 次请求，未删。

## 2.15（2026-11-24）

### 修复
- IP 台账弹窗里的 iframe 显示禁止图标：Django 默认 `X-Frame-Options: DENY`，
  同源也嵌不进来。给 `ip_management` 加 `@xframe_options_sameorigin`，
  其余页面仍是 `DENY`。
- IP 台账按钮同时挂了声明式 `data-bs-toggle` 和 JS 委托，点一次触发两次；
  去掉 JS 那条，只留声明式。
- 删除 IP 查询的结果卡片（模板、CSS、`describeNode`/`ipStatusText`/`clearIpResult`
  三个方法）：命中图上设备时开完整侧边栏，图上没有则弹台账弹窗，卡片是多余的一层。
- 清掉 `bindToolbarFallback` 死方法（定义在、无调用方），工具栏事件统一走
  `.mount()` 之后的 `document` 委托。
- 状态文案错别字：「图上来绘制」→「图上没有这台设备」。

## 2.14（2026-11-24）

### 修复
- 拓扑工具栏的放大、缩小、适应屏幕、重置、IP 查询全部失效：`app.js` 里一条
  删代码时残留的未闭合 `/*` 注释，把紧随其后的 `clearIpResult` 和 `zoomBy`
  整段吞掉了。`node --check` 能过（注释到文件末尾才闭合），运行时则该方法的
  引用直接消失。删掉那行注释后 `scale` 从 1 → 1.15 正常变化。
- 工具栏事件改为 `document` 级委托：模板上的 `@click` 在本环境没有绑上，
  按钮加 `data-toolbar-act`，在 `.mount()` 之后统一监听，不依赖组件生命周期。

### 变更
- IP 定位与拓扑控制分成两个带边框的分组，中间留白隔开。
- 顶部导航加当前页高亮（`.nav-link.is-current`：下沉底色 + 上边高亮字色），
  拓扑页命中「网络拓扑」，台账页也归入该项。
- IP 台账改成弹窗（Bootstrap modal + `?embed=1` 的 iframe），不再跳页面；
  按钮用声明式 `data-bs-toggle`，不依赖 `window.bootstrap` 是否就绪。
- IP 查询命中图上设备时直接开完整信息侧边栏（设备资料、端口、VLAN、拓扑关系）；
  图上没有的设备改为弹出台账弹窗并带上查询词。

## 2.13（2026-11-24）

### 修复
- 拓扑工具栏「IP 查询」是粗体、「IP 台账」是常规体：两个元素的字号和高度
  一致，但 `font-weight` 一个继承浏览器给的 600、一个走 `<a>` 的默认 400。
  显式写死 600，并把 `font-style`、`letter-spacing` 一起固定；`<select>`
  也纳入同一条规则。六个控件加下拉框实测同为 13.12px / 600 / 44px。

## 2.12（2026-11-24）

### 修复
- IP 查询结果卡片只在 DOM 里、肉眼看不到：它按文档流排在拓扑面板内，
  被绝对定位的画布和左上角标题区轮番盖住。改成固定在右上角的浮动卡片
  （`position: fixed` + `z-index: 40` + 自身滚动），从结构上不再和它们争位置。
- 左上角标题卡盖住首排节点的「详情」按钮：给它 `pointer-events: none`，
  只做视觉装饰，不再吃掉点击。

### 补充
- IP 查询的核对口径：图上命中就居中高亮；图上没有则打
  `/operations/ip-lookup/?q=` 查四张资产表，卡片里写明「未绘制在图上」。

## 2.11（2026-11-24）

### 修复
- 拓扑工具栏「IP 台账」与「IP 查询」字号、高度不一致：两条规则分别作用在
  链接和按钮上，外加一层后置样式覆盖。现在合并成一条，六个控件实测同为
  44px 高、13.12px 字号。
- IP 查询查不到图上没画出来的设备：原逻辑只在已绘制的节点里找。新增
  `/operations/ip-lookup/?q=` 直接查资产表（PC / 网络设备 / 服务器 / 弱电），
  图上没画也能定位到设备与类别。ARP 台账没采集时是空的，不能当唯一来源。
- 拓扑节点卡片的两行文字贴在一起：名称 y=2、IP y=12，字号 12.8px，行距不足。
  IP 行下移到 16（骨干 19），并给两行加描边，压在连线上也能读。

### 变更
- 「IP 台账」按钮保持在工具栏内，样式与相邻按钮一致，点击在新标签打开台账页。
  抽屉方案（fetch 片段塞进页面）没能可靠挂载 Vue 岛，回退到独立页而不是留个
  半残的抽屉。

## 2.10（2026-11-24）

### 变更
- IP 台账并入网络拓扑页：工具栏「IP 台账」就地展开抽屉，内容仍是原来那份
  台账与取证（`/network/ip/`），主导航里的「IP 管理」入口移除，不再单开一页。
- 拓扑工具栏的按钮尺寸统一：台账入口从链接改成按钮，与「IP 查询」「＋/－」
  「适应屏幕」「重置」同为 44px 高、同一套边距与字号。
- IP 查询现在会把命中设备摊开显示：名称、IP、状态、图上坐标，以及连出去的
  物理口与 VLAN 对照表；原来只把视口平移过去、状态栏闪一行字。

### 修复
- 网络设备 / 服务器 / 弱电设备的「巡检记录」方块补上设备侧口径：正常台数、
  异常台数与整体异常率，和 PC 页「分析记录」方块一致；原先只有任务数与成功率。

### 测试
- 主导航用例去掉「IP 管理」一项。

## 2.08（2026-11-24）

### 变更
- 拓扑页工具栏的两个入口补齐并统一成按钮样式：「IP 查询」（按 IP 定位设备，
  命中后视口居中并高亮）与「IP 台账」（打开 `/network/ip/` 的完整台账与取证页）。

### 测试
- 三个面板都渲染在同一份 DOM 里（点方块只切 `hidden`），过去按整页 HTML
  断言域控动作的用例会撞到隐藏面板的选项。`test_bitlocker` 与
  `test_permissions_ui` 改成只断言 `data-domain-operation-controls="computers"`
  那一段，判据从「页面里有没有」收紧到「这个面板里有没有」。

## 2.07（2026-11-24）

### 修复
- 任务·异常页切换方块后表格只有表头没有行：`task_center_tabs.js` 用 fetch 换掉
  `#task-center-pane` 后只重绑了表格工具和弹窗，新片段里的 Vue 岛从未挂载。
  `boot.mjs` 现在把 `mountPages` 挂到 `window`，切签后对该面板重新挂岛。

## 2.06（2026-11-24）

### 修复
- 域控页出现两份「批量目录操作」：上一版把操作栏插进每个面板，却没删掉
  `operation_modal.html` 里原来那一份，属于同一功能两处渲染。删掉旧的那份，
  操作栏只在当前面板里出现一次。
- 任务详情弹窗的导出按钮放到筛选栏最右，并加 `download` 让浏览器存盘。
  `table_export` 本来就返回 `text/csv` 加 `attachment`，写盘正常，
  之前只是按钮位置和属性没定好。

## 2.05（2026-11-24）

### 修复
- 任务详情弹窗的「任务结果记录」没有导出入口：`table_section` 的 `export_url`
  参数与 `_result_export_href` 都已就位，但调用点漏传，`export` 字段始终为空，
  前端 `v-if="section.export"` 因此永远不成立。补上调用后
  `computer_analysis` 任务导出到 `/tables/computer_inspections/export/`，
  巡检任务导出到 `/tables/inspection_records/<kind>/export/`。

## 2.04（2026-11-24）

### 修复
- 域控页的批量目录操作不跟方块走：操作栏原本只有一份、放在三个面板外面，
  所以停在域分组时下拉仍是「新增用户」等账户动作。改成每个面板各带一份操作栏，
  下拉选项取该面板自己的 action 清单——分组页没有批量动作，因此不显示操作栏。
- 域控三个面板都没有勾选列：`can_select` 原本排除了 groups，且 `resource_table`
  本身没有全选能力。放开 groups 的勾选，并给 `resource_table` 补表头三态全选框
  与「全选 / 反选」按钮。

### 拓扑
- 连线悬停或选中时在连线中点显示「本地口 → 对端口」与 VLAN，其余时刻不铺文字。
- 工具栏加「IP 台账」入口指向 `ip_management`。

## 2.03（2026-11-24）

### 新增
- 拓扑页工具栏加「按 IP 定位」：输入 IP 回车或点「定位」，命中节点居中并高亮描边。
  先按 IP 精确匹配，再按 IP 包含、最后按名称包含；没命中只提示、不动视口。

### 已知未做
- IP 查询与 IP 台账仍是独立页面，尚未并入拓扑页。
- 拓扑图上的连线只画线，端口与 VLAN 仅在点选连线后的详情面板里显示
  （`localInterfaceLabel → remoteInterfaceLabel` 与 `vlanIds` 早已在数据层算好）。

## 2.02（2026-11-24）

### 修复
- 工作区表格缺勾选列：`workspace_table` 的 `selectAttr` 默认值就是
  `data-device-selection-target`，但 `assets/views.py` 用空字符串覆盖了它，
  PC 与人员页因此没有选择框、也没有全选/反选。改为始终传默认值，只让
  `formId` 跟随 `task_allow_target_selection`；`pc/payloads.py` 与
  `people/payloads.py` 补传 `selectAttr`。
- 详情弹窗的表格没有导出入口：`table_section` 新增 `export_url`，
  任务结果记录用 `result_context` 已有的 `table_export_path` 加当前筛选拼地址，
  `resource_detail.mjs` 在筛选栏右侧露出「导出筛选结果」。

### 核查未改动
- 域控页方块切换实测正常：三个面板都在 DOM 里，`panel_switch.js` 只切显隐、
  不改写地址栏，切换后目标面板 20 行数据完整。
- 域控页的动作下拉本来就按当前对象类型区分：账户有新增用户与重置，
  计算机有移动 OU 与启用停用，分组有安全组与通讯组，不存在动作错配。

## 2.01（2026-11-24）

### 修复
- 干净克隆里「下载 PC 采集器」会 500：发布产物不进仓库后，`agents/pc/windows`
  只剩文本文件，`prebuilt_host()` 读不到 `PCCollectorHost.exe` 就抛错。
  新增 `manage.py fetch_pc_collector`，按固定 SHA256 拉取宿主、PawnIO 驱动与传感器
  DLL，支持 `--check` 只校验；web 请求路径仍然只读本地文件，下载只在部署期发生。
  `settings.PC_COLLECTOR_BASE_URL` 配置产物目录。
- `tests/devices/pc/test_executable.py` 三个用例改为 `skipUnless(PREBUILT_HOST.is_file())`，
  干净环境跳过而不是判失败。

### 文档
- `access.py` 补注 `item_list` 为何仍在公开面：它按 `PUBLIC_INVENTORIES`
  字段白名单投影，不是 `asset_list` 的匿名别名。
- `architecture.md` 的「页面与静态资源」补前端指引；Vue 化施工方案移入
  `docs/archive/workspace-redesign.md`，主文档只指向 `architecture-rest-vue.md`。
- `.gitignore` 里指向已删规则的孤儿注释换成采集产物说明。

## 2.00（2026-11-23）

### 修复
- 生产库补上遗漏的三个迁移（0073 outcome_key / 0074 device_type 中文 / 0075 access_report_config）。
  之前 `net_accessreportconfig` 表不存在，弱电工作区与报表配置保存直接 500。
- 网络模板解析在 Windows 上必然超时：spawn 子进程重建解释器要 200-600ms，
  而默认预算只有 250ms。平台是 Windows 时给足 2 秒上限，解析仍在隔离进程里跑。
- `device_workspace.mjs` 写了两个 `computed` 键，后者覆盖前者，
  `logsView` / `accessView` 全部丢失，弱电「门禁记录」页签读 `accessView.*` 抛 TypeError。
- `assets/views.py` 的 `cached['latest'] = cached if latest else None` 把指标字典写回自己，
  `request._project_task_metrics` 成自环，PC 分析记录方块的「最新任务」分支形同虚设。
- `/api/v1/access-report/` 匿名可取门禁报表（平台名、通过/拒绝数、按天通行量）。补 `@login_required`。
- `dashboard_tasks` 不在 `READER_VIEWS`，只读账号在设备页点任务栏翻页 403。已入白名单。
- 设备问题明细的「等级」筛选恒空：行里存中文标签，choices 是英文枚举，比对不上。改存枚举值。
- 统计面板的「其他」类点开必空：面板按兜底归到「其他」，明细侧查分组表拿不到。改为反向排除。
- `stats.profile_label` 未脱敏：只读账号能读到巡检配置名。按 `is_admin` 清空。
- `server/` 的 `pane in ('logs','access')` 从弱电抄来，服务器页没有 access 块，`?pane=access` 回空 payload。
- 问题明细 bootstrap 的 `endpoint` 手工拼 category，含 `&`/`#` 时断裂。改 `quote()`。

### 变更
- PC 首页方块顺序改为 PC 资产 / 分析记录 / 日志。
- PC 与三个设备页的六格统计改为并排小卡片（`col-6 col-xl-2` + `card`）。
- 设备页长条可点开问题明细，走独立路由 `inspection_problem_list`，
  与 PC 共用 `_problem_rows_response`，翻页/排序/筛选/导出都回到自己的地址。
- 设备检查项按大类归并出面板（网络 24 项 → 6 类，服务器 9 → 4，弱电 6 → 5），
  记录表列与问题明细仍用细项名。
- 设备任务栏默认选中最新任务；只有选中的不是最新那条才显示「当前选择任务统计」。

### 清理
- 删 `apply_queryset_table` / `_legacy_definition`（全项目零调用）、`_queryset_values`（已被 bulk 版取代）。

# 更新记录

[返回项目首页](../README.md)

本文件只记录**已经生效的变更**和**仍待处理的问题**。
系统当前是什么样，请看导航里的架构、设备巡检、人员与域控、数据库文档，本文件不重复描述。

## 1.60（2026-11-19）

人员页按确认下来的形态重排：统计卡片在上，下面两个按钮切「人员列表 / 部门列表」，详情从右侧抽屉展开。

详情原来是一列 `col-lg-4`，选中行会把表格从满宽挤到 8/12——拓扑页的 `topology-drawer` 是覆盖式，不用推挤布局。这里照同一套思路做 `.asset-drawer`：`position: absolute` 贴在列表右侧、`z-index: 9`、`box-shadow` 做层次，`max-width: 767px` 时改成底部上滑的 `position: fixed` 面板。

部门表从 `<details>` 折叠块改成组件内的第二个 pane。`departments` 随 bootstrap 一起下发，切换纯前端，不发请求；无部门数据时（其它四类资产）整组按钮不渲染。

## 1.59（2026-11-19）

人员页的三块内容真的并排了——上一版只是把它们堆在一起。

指标条原来是一串裸 `<section>` + 自定义类名，项目里根本没有 `metric-strip` 的样式，所以在页面上呈现为八行未加样式的文本（`总人数926` / `在职82589.1%` 挤成一片）。改成复用仪表盘已有的 `card metric-card` + `metric`，六个 `col-xl-2` 卡片一行排开。

详情栏原来挂 `v-if="detail || detailLoading || detailError"`，进页面没有选中项时整列不存在，表格吃掉满宽——所谓「三页合一」在视觉上根本没成立。现在右栏常驻，空态给一句「点左侧任意一行」，选中后 `resource-detail` 原地展开。

部门分布的 `<details>` 也套回 `card surface-card`，跟指标卡同一套外壳。

## 1.58（2026-11-19）

修掉资产列表整片空白，并把同屏多表的分页筛选做全。

### 空白页的根因

`list.html` 的 `page_scripts` 块在 1.54 改模板时丢了 `<script type="module" src="app/vue/boot.mjs">`。浏览器拿不到 boot 模块，Vue 岛永远不挂载，表格区就是一片空白——服务端 payload 里躺着 20 行 926 条，页面上一个也看不见。补回该标签后五类资产列表恢复正常。

这个 bug 是测试抓不到的：断言全在服务端，DOM 挂载属于浏览器行为。教训记在这里——改挂载点所在模板时，`page_scripts` 也要一起看。

### 表查询层的前缀已经有了，只是没用

`index/common/table_query.py` 本就支持 `prefix`：`apply_table_filters(..., prefix='accounts')` 会读 `accounts_filter_*` / `accounts_page` / `accounts_sort`，`table_state['parameter_names']` 也已经按前缀生成，`common/table_workspace.html` 用的正是这套名字。所以这次没有改查询层，只是把它用起来。

域控三个页签各用 `accounts` / `computers` / `groups` 前缀，PC 的采集异常用 `errors` 前缀，各自的分页、排序、筛选互不干扰。旧的无前缀链接由 `_alias_legacy_parameters()` 补成别名，书签不会失效。

### PC 分析记录不是表格

原以为 `/computers/analyses/` 是表格页，实际它是任务与统计视图，字段来自分析结果而非资产快照——`computer_logs` 表定义对应的是 `ComputerLogFile`，套到 `ComputerAnalysis` 上直接 `FieldError: Cannot resolve keyword 'platform'`。所以「分析记录」页签给的是最近八次分析与总数，完整视图仍在 `/computers/analyses/`。「采集异常」是真正的表格，带完整筛选与分页。

## 1.57（2026-11-19）

同一实体的列表、统计、详情与专属操作面收进一个页面。

### 域控对象：三个视图同屏

`domain/object_list.html` 原来一个 URL 一份表。现在 `_domain_panel()` 给每个 object_type 构造独立 payload，模板用 Bootstrap tab 渲染三个 pane——账、计算机、分组的表、工具栏、导出、分页并列在同一页，页签只切显示。打开 `/domain/accounts/` 和 `/domain/groups/` 落的是同一页，只是当前页签不同。

三个表字段各不相同，共用一套 `filter_*` 会让互不认识的键互相误伤，所以 `_without_filters()` 让非当前页签取默认排序与首页。这是刻意的：同一页里三套筛选如果互相串，比切页更糟。

### PC：资产 + 分析 + 异常同屏

`/assets/computers/` 现在带三个 pane：资产工作区（完整筛选、分页、详情栏）、分析记录、采集异常。后两个是首屏预览，各带一条「打开完整列表」的链接——它们和资产表分属不同的表与分页，硬塞进同一套 query 参数只会互相覆盖。

### 人员：部门分布并入

`department_totals()` 把原来只在 `/people/statistics/` 上的部门分布搬到人员工作区顶部，收在指标条下方的折叠面板里。看人数和看部门构成不再需要跳页。

### 未改动的

巡检记录（`record_detail`）和 PC 分析详情（`computer_analysis_detail`）仍是独立页——它们不是资产实体，走自己的 `detail-bootstrap`。

## 1.56（2026-11-19）

域控对象与 PC 的分散入口收成页内页签。

域账户、域计算机、域分组原本是三个平级入口，要对照就得反复进出；`domain/object_tabs.html` 把它们放在同一组页签下，`aria-current` 标出当前视图。PC 同理：资产、分析记录、采集异常现在共享 `pc/tabs.html`，第三个页签正好接上「这台机器为什么采不到数据」那条链路。

切换仍是整页请求，没有把三份数据塞进同一个 payload——它们分属不同表、不同分页、不同权限，硬合成一份只会让其中两处先腐烂。页签解决的是位置感，不是数据耦合。

## 1.55（2026-11-19）

列表页加指标条，详情深链直接落在工作区里。

### 指标条

人员、服务器、网络设备、弱电、PC 列表顶部现在有一行数字，数据来自 `assets/overview.py`。原来这些只出现在独立的统计页，看规模要单开一页再回来；现在和列表同屏。

人员沿用 `people_statistics` 的口径（总数、在职、离职、当年入职/离职、平均司龄），设备是总数/启用/厂商数；服务器没有 `vendor`，第三格换成采集方式。

### 深链合并

`/assets/<kind>/<pk>/` 和 `/people/<pk>/` 不再渲染独立详情页，而是渲成工作区，选中项就是路径里的那条记录：`asset_detail` 转调 `entity_workspace`，把 `initialDetail` 塞进 bootstrap，`selectedId` 由路径给出。

于是在列表里点行（`replaceState` 换成 `?selected=`）和从收藏夹打开 `/people/<pk>/`，落的是同一个页面同一处状态。原来那条“点进详情再退回来”的往返没有了。

`NET_ENTITY_WORKSPACE` 控制生效范围：默认 `all` 全开，设成 `networks,servers` 逐类生效，留空全部回退到旧详情页。出问题时不用改代码。

### 边界

巡检记录详情（`record_detail`）和 PC 分析详情（`computer_analysis_detail`）不走工作区——它们不是资产，`detail-bootstrap` 照旧。

## 1.54（2026-11-19）

资产列表改成 REST 驱动的 Vue 岛，并把详情收进右侧面板——点行不再跳页。

### 五类资产列表 Vue 化

`assets/templates/devices/list.html` 里的服务端表格换成 `asset-workspace` 挂载点，行数据由新增的 `GET /api/v1/asset-rows/<kind>/` 提供。该端点复用页面自己的 `apply_table_filters` 与 `table_row_payloads`，所以首屏和翻页看到的列、筛选、排序、行动作是同一套代码算出来的，不会各自漂移。

列定义仍以服务端 `table_registry.py` 为唯一来源，通过 bootstrap 传给前端；列偏好开关继续走 `data-column-toggle`，组件监听 change 事件同步可见性。

### 右侧详情面板

`static/app/vue/pages/asset_workspace.mjs` 负责表格 + 分页 + 详情栏。点行时取一次 `GET /assets/<kind>/<pk>/detail.json`，右栏直接嵌 `resource_detail.mjs` 渲染，URL 用 `replaceState` 记下 `?selected=`。宽屏两侧分栏，窄屏详情落在列表下方。

详情 JSON 由新视图 `asset_detail_json` 提供，与整页详情共用同一个 `_asset_detail_context`，两边字段不会分叉。它按普通读者放行（进了 `READER_VIEWS`）——同一份数据、同一套判定，多一层白名单只会让两处规则漂开。

### 渲染契约测试跟着搬家

表格结构现在归组件所有，所以约二十条断言从「grep HTML」改成读 bootstrap JSON（`tests.payloads.asset_table` / `asset_table_text`）。少数纯前端的约定（选择列在第一列、`role="region"`、分页控件）改成断言组件源码。

### 尚未做的

`改装方案.md` 里的 `/people/<pk>/` 深链合并、PC 与域对象的页内 tab、人员统计并入工作区，都还没动。本次只覆盖五类资产列表与它的详情面板。

## 1.53（2026-11-19）

### 巡检令牌走明文 HTTP（SEC-04）

Windows 采集端填了巡检令牌、地址留空时，用的是内置 `http://<IP>:9180/inspection`——令牌在抓包里是明文，拿到就能伪造上报、污染分析结论。表单现在拒绝「令牌 + 明文地址」这个组合：地址改成 `https://`，或者清空令牌只做只读采集（这种情况仍然允许，现场不少脚本就跑在隔离网里）。

### 前端 ESM 测试从未在 CI 上跑过（TST-02）

`tests/frontend/*.test.mjs` 里是 Vue 岛的逻辑核心（成员选择、API 客户端共 15 条用例），CI 的 glob 只匹配 `.test.js`。现在分两步跑；两种扩展名塞进同一次 `node --test` 会静默丢掉 `.mjs` 那一批，所以没有合成一步。

## 1.52（2026-11-19）

### 首页 SQL 随历史任务线性增长（PERF-01）

`inspection_task_queryset()` 用 `.defer()` 排除了 `parameters_snapshot` 这个大 JSON 字段，而 `_frozen_roster_ids()` 每读一次就补一条 SELECT——实测首页 25 条 SQL 里有 10 条是逐个任务回查同一个字段，历史任务越多越慢。现在一次批量取回并回填，只给真正需要名册的人员模式任务查。首页降到 15 条，且不随任务数增长。

新增 `tests/dashboard/test_home_query_budget.py`：10 个任务和 30 个任务的首页 SQL 上限相同。

### 版本号三处不一致（DOC-05）

`net/__init__.py` 写死 1.4.0、README 写 1.50、`VERSION` 文件又是第三个数。现在 `net.__version__` 直接读 `VERSION`，改版本只改一处；测试同时断言 README 首行与 `VERSION` 一致，且没有模块再硬编码版本串。

### .env.example 缺 15 个变量（DOC-02）

补到与代码读取的 36 个变量完全覆盖，包括登录限速四项、SQLite 三项、HTTPS 与静态目录。新增 `tests/system/test_env_example_coverage.py` 守住这条。

顺带修掉示例里 `# DB_TEST_NAME=net-test` 这行——它教的正是 1.51 修掉的那个删库写法，现在改为 `DB_DEMO_NAME=net-test` 并加注释说明两者不能重名。

### 未在本轮处理

PERF-02（拓扑写入持锁逐条 N+1）需要重排双向链路的规范化逻辑与 stale 计数，改动面覆盖整段 `complete_topology_batch` 事务，单独排一期；Q-02/Q-03（视图直连 ORM、11 组循环依赖）同理。

## 1.51（2026-11-19）

健康检查报告里「立即」一档的七项。

### DB_TEST_NAME 与演示库重名会删数据（ENG-01）

`deploy/demo.py` 优先读 `DB_TEST_NAME` 决定演示库名，而 settings 又用它推导测试库名——`.env` 里写了 `DB_TEST_NAME=net-test` 时，`manage.py test` 会把演示库当成测试库 DROP 重建。现在演示库只认 `DB_DEMO_NAME`，settings 在测试库名撞上生产库或演示库时直接抛 `ImproperlyConfigured`，启动就失败而不是跑到一半删库。

### admin 登录没有限速（SEC-05）

`/login/` 早就有失败计数，`/admin/login/` 一直裸奔，而 admin 能改全部设备口令。改用 `ThrottledAdminConfig.default_site` 挂自定义 `AdminSite`，锁定期间即使密码正确也拒绝，成功登录清零计数。

### 模板解析超时预算恒为 2 秒（F-01）

`max(2.0, min(timeout, 2.0))` 对任何输入都等于 2.0，调用方传的 250ms 快速放弃预算完全没起作用。改成 `min(max(timeout, 0.05), 2.0)`，并把计时起点挪到进程启动之后——Windows 上 spawn 冷启动要 200-600ms，算进预算会让每次解析都判超时。

### 依赖升级（SEC-01）

按 OSV 通告升级：aiohttp 3.14.5、certifi 2026.10.23、djangorestframework 3.18.3、dnspython 2.9.2、pyasn1 0.6.5、urllib3 2.8.0、yarl 1.25.1。`requirements.txt` 与 lock 同步更新。

### 依赖测试不再钉版本号（SEC-02）

`tests/system/test_dependencies.py` 原先把 19 个依赖的最新版本写成常量双向断言，任何升级都会被判成契约破坏。现在只保证 requirements ↔ lock ↔ 已安装三方对齐。

### manage.sh 忽略角色参数（ENG-05）

`start` 和 `restart` 共用一支分支，且都遍历写死的 `web worker`，传 `restart worker` 照样把在线 Web 重启一遍。拆成两支，各自只操作 `roles` 数组里点名的角色。

### 空目录（Q-01）

删掉 `net/api`、`net/exports/adapters`、`net/services/collectors`、`net/tasks/executors`、`net/integrations/people`、`index/forms` 等 10 个零文件目录。

## 1.50（2026-11-19）

### 更名为天枢

品牌标题改成「天枢」，下面一行小字是「网络巡检管理中心」。标题统一由 `common/base.html` 拼成「页面名 · 天枢」，页面只写自己的名字；登录页、拓扑页、admin 之前各自硬拼了后缀，一并去掉。GitHub 仓库改为 `Network-Inspection-Management-Center`。

### 域账号统一叫域账户

同一个对象在模型 choices、消息文案、导航、表头里有「域账号」「域账户」两种写法。现在统一成「域账户」，导航项、下拉选项、错误提示、导出表头跟着改，迁移 0071 只更新 choices 文本。

### 拓扑按场地分行

原先所有设备平铺在四层里，几个场地通过防火墙 VPN 互联时，看不出哪台跟哪台是一伙的。现在后端按「摘掉出口之间的链路后剩下的连通分量」切场地——只看链路结构，不看设备名；同场地的主备防火墙经核心仍然连通，不会被拆开；单场地时全部落进一个分量，布局自动退化成一棵树。前端一个场地一列并排展开，场地内仍是出口→核心→汇聚→接入，场地之间的链路按 VPN 隧道单独上色。展开的终端统一沉到各场地底部，不再和接入层混在一起。

### 清理

删掉无引用的 `index/templatetags/custom_filters.py`、`inspections/task_row.html`、`inspections/task_target_row.html`、`common/empty_state.html`，以及仓库里的临时目录、备份包和旧 `.env` 副本。

## 1.4.0（2026-11-18）

### 维护窗口改成列表页批量登记

原先在设备详情页单台新建，等于把"批量变更"拆成点开一台、填一次表。现在入口在列表页：勾选若干资产，点「加入维护窗口」，弹窗填一次起止时间与备注，就为每个选中项各建一条窗口。设备详情页的维护区块和相关路由一并删除。

维护窗口从"只认网络设备"扩到三类资产：网络设备、服务器、弱电设备。`MaintenanceWindow.device_id` 改名 `target_id` 并新增 `target_type`（取值与 `AlertEvent.target_type` 对齐），迁移 0070。这样同一个 UUID 在不同资产类型下不会互相压制告警。

### 维护记录页

新增「维护记录」页，列出全部窗口：资产名、类型、开始、结束、状态（进行中/未开始/已结束）、备注，可按状态筛选、逐条删除。导航里的「告警记录」改成「告警维护」下接「告警记录」与「维护记录」两项。

### 内存总量、磁盘总量支持大于/小于/等于

这两个数值列原先有输入框但筛选不生效：`_filter_queryset` 只处理 text/choice/boolean/date 四类，number 落空。现在改成"操作符下拉 + 数值框"，`gt`/`lt`/`eq` 走同一条查询路径（`NUMBER_LOOKUPS` 把 `eq` 映射到裸 lookup）。数值非法或被篡改时静默忽略，不会 500。

### 筛选栏整理

删掉列表页那排"已选筛选"chip——它显示的条件和下方筛选面板完全重复，且没有可用的撤销动作，只剩一个不起作用的 ×。同时把筛选栏按钮改为右对齐，和表格工具区其他操作同一视觉起点。

## 1.3.1（2026-11-18）

只做一件事：域分组成员弹窗的选择状态迁到 Vue 岛屿（见下）。页面外观与提交行为不变。

## 1.3.0（2026-11-17）

### IP 台账与 IP 管理页

IP 定位原先只是一个查询框。现在和台账合成一页：上面查“这个地址在哪台设备的哪个口被看到”，下面是对照表——网段、用途、VLAN、网关、DHCP 地址池、登记数与巡检实际观察数。

两张表：`IpSubnet` 存网段、网关、VLAN 和 DHCP 池；`IpAddress` 存登记（状态、主机名、MAC、使用人）。迁移 0069。录入在运维管理台的「IP 网段」，网段表单里带内联的地址登记。

四类提示，都在同一页顶部列出来：同一 IP 被观察到多个 MAC（冲突）、登记 MAC 与巡检看到的不一致（漂移）、静态地址落在 DHCP 池内（会被池发出去）、网段互相重叠（统计重复计数）。同时列出“观察到但没登记”的地址，方便补台账。

### 配置备份历史改版

两张说明卡换成一条提示，页面顶部加摘要（版本数、合计大小、累计变更、最近采集时间）。变更列拆成绿 `+N` 和红 `-M` 两个 chip，首个版本单独标注。

### 维护窗口进入设备详情

以前只能在运维管理台建窗口。现在网络设备详情页有「维护窗口」区块：列表显示开始、结束、状态（进行中/未开始/已结束）、备注，右上角「新建窗口」展开内联表单，默认填当前时间到一小时后，每行可删除。接口与 admin 共用同一张表。

### 域分组成员弹窗改为 Vue 岛屿

成员选择（全选/反选/清空、已选计数、提交按钮禁用）原先靠 87 行命令式 DOM 操作，分布在 document 级事件监听里。现在改为 Vue 岛屿：纯逻辑（`nextSelection`/`summaryLabel`/`submitDisabled`）抽成 `member_selection.mjs`，可在 Node 下直接测；组件只负责把选中数组映射到界面。

表格仍由服务端渲染，只给 checkbox 加 `v-model`，没有引入 SFC、构建步骤或新依赖。挂载是幂等的（检查 `__vue_app__`），因为弹窗内容在分组列表页是 fetch 后注入的，脚本要在 `app:modal-updated` 时对注入的 DOM 重新挂载。表单失败回填仍然有效：初始选中从服务端渲染的 `checked` 读取。

### 网络拓扑全屏

拓扑页改成满屏：画布占满视口高度，标题与说明、刷新控制、链路筛选与缩放、图例、链路详情、文字列表全部浮在画布上方，不再占据纵向空间。窄屏（<992px）自动退回流式布局，避免浮层互相遮挡。

## 1.2.0（2026-11-17）

### 设备命令行并发上限

巡检配置里的 `concurrent_workers` 只约束一个任务。两个巡检同时跑、或单个配置设得很高，就会把被巡检交换机的 VTY 打满，现场表现是大面积登录失败，排查方向会被带到"凭据错误"上去。

新增 `NET_SSH_CONCURRENCY`（默认 10）与进程内信号量，在任务线程进入执行前占位，超时按"等待并发配额超时"记录，不无限阻塞。网络设备与服务器同池——两者都可能开 SSH 会话；弱电设备走 SNMP/HTTP，不进池。

信号量是进程内的，N 个 Worker 进程就是 N 倍预算。这条天花板有意保留并写在代码注释里，升级路径是换 Redis 计数。

### 配置版本对比与变更行数

配置备份一直有 10 个历史版本，但没有任何对比入口，只能下载两份到本地用其他工具比。新增按行对比：`difflib.SequenceMatcher`、`autojunk=False`（配置里重复短行多，开启popularity 启发式会错位整块）。对比页只有管理员可见，**不做脱敏**——打掉 `enable secret` 那几行，正好藏住运维要找的改动。

同时修掉一个契约冲突：备份历史页有一项既有测试断言"历史页绝不解密"。变更行数改在**写入时**算好，落库为 `change_added` / `change_removed` 两列，列表页直接显示 `+N / -M`，不再解密。迁移 0067。

### 告警维护窗口

给单台网络设备设定计划变更时间段，窗口内的告警**照常生成、照常入库，只是不投递**：投递行保持 pending，历史里能看到"当时确实告警了、被窗口压住"。窗口结束若仍在重试范围内会自动发出。

判断点在 `_claim_deliveries` 抢占之前，因此摘要类与单目标类两条投递路径都生效。区间为半开 `[start, end)`，全部在 Python 侧按 `settings.TIME_ZONE` 计算——`net.W001` 未解决，数据库时区函数会求值为 NULL。迁移 0068，录入入口在运维管理台。

### IP 定位

ARP、MAC、LLDP、路由表本来就是交换机/路由器/AC/AP 的默认巡检项，证据每天都在采，只是没有查询入口。新增按 IP 或 MAC 反查：返回哪台设备的哪个接口、哪个 VLAN、哪次巡检、什么时候。

不改采集、不加扫描：只读各设备最近一次成功巡检结果，默认回看 7 天，MAC 比较忽略分隔符（`aa:bb:cc`、`aabb.ccdd.eeff`、`aabbccddeeff` 等价）。页面明确标注 ARP/MAC 是被动观察，只证明某次巡检见过，不证明此刻在线。

### 未包含

IP 台账与 Vue 岛屿按约定放到 1.3.0。

## 1.1.0（2026-11-17）

### 网络设备新增 Telnet 传输

命令行会话有 SSH 与 Telnet 两种传输，由设备的「命令行协议」二选一，互斥：同一个 Netmiko 会话只换传输层，命令表、分页处理和解析完全复用，没有第二套采集实现。Netmiko 对每个已映射厂商都提供 `_telnet` 驱动（Cisco、H3C、Huawei、Ruijie 与通用终端），切换传输不需要改模板、命令或解析。

没有做成「SSH / Telnet / SNMP 三个独立勾选」：SSH 与 Telnet 属于同一个命令行会话，同时勾选没有意义；系统又已按巡检项选择协议（`snmp` / `ssh` / `auto`），再加一层开关会与项目级设置互相矛盾。因此拆成两个维度——`connection_type` 决定命令行与 SNMP 的分工，新增的 `cli_protocol` 决定命令行走哪种传输，实际组合全部可达。

### 设备端口改为留空取默认值

`port` 与 `snmp_port` 不再是必填项：留空时命令行端口按协议取 SSH 22 / Telnet 23，SNMP 端口取 161；填写即覆盖，非标准端口只需改这一项。表单占位符随协议切换，CSV 导入与导出新增「命令行协议」列。任务快照一并记录 `cli_protocol`，入队后改协议会被判定为配置变更，不会拿旧快照跑新协议。

Telnet 是明文协议，账号口令与采集内容在链路上可读，只用于确实没有 SSH 的老设备。

### 部署不再丢失默认设备模板

`deploy/setup.py` 与 `deploy/demo.py` 在迁移后调用 `create_network_templates`：新机器安装完即带 31 个默认模板（网络 20、弱电 9、深信服 2），不必再手工执行命令。该命令幂等，跳过已有同范围模板，不覆盖人工修改。

### CI 修复

CI 的 MariaDB 服务镜像只创建库用户、不建应用库，`manage.py check` 报 `(1049, "Unknown database 'net'")`；改为在跑检查前显式 `CREATE DATABASE`。

> 本版本同时包含 1.0.0 之后记录在下方日期小节里的变更：凭据加密存储、登录失败限速、HTTPS 与 Cookie 加固开关、MariaDB 时区表告警、工程清理。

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
## 当前待处理

| 事项 | 说明 |
| --- | --- |
| 门禁平台兼容性 | V6600 需部署实例核实端点与认证，当前按 V6000 2.11 兼容格式处理；海康/大华仅为占位，不承诺可用 |
| SSH 主机身份校验 | 已实现 TOFU：首次连接记指纹，之后不符一律拒绝；`NET_SSH_HOST_KEY_STRICT=1` 时不认未知主机。未做的是批量导入既有 known_hosts 的工具，见 [安全待办](security-followups.md) |
| 数据库口令存储 | 数据库密码依赖系统凭据库，跨主机迁移需重新配置（设备凭据已改为应用层加密，见 2026-10-05） |
| PC 采集器 HTTPS 与双向认证 | 当前仅 Bearer Token，无客户端证书 |
| `index/access/adapters.py` 方向与结果字段 | 目前固定回填 `unknown`，已知问题 |
| H4 无障碍项 | 部分弹窗与表格控件缺少完整键盘与读屏语义 |
| `static/app/css/style.css` | 1 行注释空壳，仍被两个 base 模板 `<link>`，每页浪费一次请求 |
| `sync_domain` / `policy_snapshot` | 仅被测试引用的函数 |
| 拓扑批量删除 | 关联 PROTECT 保护缺失（D2），删除前需确认级联范围 |
| PostgreSQL 排序规则 | 库必须按 `LC_COLLATE 'C'` 建，locale 排序会让中文名先后与 MariaDB 相反 |
| PC 采集宿主自测 | 3 个用例在受限令牌下会因目录 ACL 报「访问被拒绝」，已用 `@requires_powershell` 跳过。采集器本身在管理员与普通桌面会话下均已实测可用；`PCCollectorHost.exe` 现优先 PowerShell 7，找不到才退回 5.1 |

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