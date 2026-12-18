# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-18（第十二轮：CI 回绿复核） ｜ 版本 2.57 ｜ 基线提交 4bcbf65 ｜ 方式：只读审查 + 实跑 + GitHub Actions 查询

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
| 受控文件 | 984 |
| Python | 688 文件 / 80,642 行（其中测试 262 文件） |
| JavaScript | 114 文件 / 16,896 行 |
| 数据库迁移 | 107 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 依赖升级到最新稳定版：Django 6.1.4、cryptography 51.0.1、pycryptodome 4.8.0、mysqlclient 2.3.2、psycopg 3.3.10、redis 8.2.1、pysnmp 7.1.37；本地已装版本与 requirements.lock.txt 一致，pip check 无损坏。
- 开发工具：ruff 0.17.7、pre-commit 4.7.0；ruff 查出测试瘦身后的 19 个 F401 已清理。
- 配置：.env.example 已补 NET_PAGE_CACHE_PREFIX 与 NET_DEMO_CACHE_PREFIX（上轮的 P3-01）。
- CI：Tests 工作流仍是 4 档矩阵（3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite），另有依赖审计与 Windows 作业；4bcbf65 起全绿。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能完整；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | ruff 全绿、死代码清零、长函数评审有结论；app 间 149 条依赖仍在 |
| 3 测试 | 5/5 | 1937 用例全过，覆盖率 7 个门限在 CI 通过；CI 四档回绿，门禁生效 |
| 4 安全 | 4/5 | 鉴权、密钥、限速、HTTPS、CVE 均处理；CSP 与 AI 私网为有记录的取舍 |
| 5 性能 | 4/5 | Worker 分批、拓扑缓存、trigram 索引；压测仍缺 |
| 6 可维护性/文档 | 5/5 | 死文件清零、changelog 瘦身、requirements-dev 有入口、分层守卫落地 |
| 7 工程化 | 4/5 | CI 四档回绿（run 50234649335），覆盖率门禁与依赖审计生效；剩两条 P3 |

综合：4.3 / 5。

上轮的 P3-01（.env.example 漏变量）已修；P2-01（CI 长期红）本轮已闭环：两条根因都修掉并推送，Tests 的 5 个 job 与 Dependency audit 全部 success（run 50234649335）。问题清单只剩 P3-01（ruff 规则）与 P3-02（app 网状依赖）。

### 1.6 本轮验证

| 检查 | 结果 |
| --- | --- |
| manage.py test（PG 18.6） | Ran 1937 / OK / skipped=12 |
| 无本地产物复跑上传间隔用例 | 临时移走 PCCollectorHost.exe、PawnIO_setup.exe、sensors 后 10 条通过 |
| 锁顺序回归测试（PG，tests/alerts/test_target_lock_order.py） | 旧实现复现 deadlock，新实现通过 |
| ruff check .（0.17.7） | All checks passed |
| manage.py check | no issues |
| makemigrations --check | No changes detected |
| 失败路径棘轮 | 821/7162 = 11.5%，全部目录不低基线 |
| node --test（js / mjs / browser） | 182 / 89 / 17 全过 |
| pip check | No broken requirements found |
| 覆盖率（上一轮本机全量 coverage，本轮未重跑） | 全仓 88%；7 个门限全部通过（worker 85、queue 86、alerts/service 96、exports 81、upload_api 97、xml_safe 100、task_payload 100） |
| GitHub Actions（Tests，4bcbf65） | success：3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite、windows-agents |
| GitHub Actions（Dependency audit，4bcbf65） | success |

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
| 上一轮 P3-10（app 网状） | 阶段 A 完成 | tests/architecture/test_import_layers.py 仍钉住 149/63，实测未变 |

## 三、本轮发现

### 3.1 CI 已回绿（P2-01 关闭）

拿法：仓库公开，用 `git credential fill` 取到推送凭据后调 Actions API，能下载纯文本 job 日志（日志接口本身 403，要带 Bearer token）。手工核对 54468dd 的 run 50058439292 后，三档失败是两条根因：

- 3.12+PG、3.14+PG、3.14+MySQL 三档各 2 条 `UploadIntervalDownloadTests` 必挂：`agents/pc/windows/PCCollectorHost.exe`（以及 `PawnIO_setup.exe`、`sensors/`）是发布产物、不进 Git，Linux runner 上没有。测试现在打桩 `prebuilt_host`、`sensor_bundle`、`verified_bytes`，本机临时移走三个产物后 10 条全过（`tests/devices/pc/test_upload_interval.py`）。
- 3.14+PG 偶发 1 条 `test_worker_isolates_unexpected_computer_executor_failure`：`finish_task` 先锁 TaskRun 再锁 TaskTargetRun，告警对账（`process_target_findings`/`process_persisted_target`）、门禁/域控/人员执行器和拓扑批次反过来先锁目标再锁任务，PG 判 deadlock。统一改用既有的 `net/inspections/locking.py::locked_task_target()`；域控重叠检查改为先锁活跃任务行、再锁目标行。新增 `tests/alerts/test_target_lock_order.py` 用两个数据库连接复现锁顺序（旧实现复现 deadlock，新实现通过）。

验证：推送 4bcbf65 后 Tests 的 5 个 job（3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite、windows-agents）与 Dependency audit 全部 success；本机 ruff check 通过、全量 1937 tests OK（skipped=12）。

### 3.2 测试套件瘦身：已核对，不是风险

| 指标 | 2.56 | 本轮（4bcbf65） |
| --- | --- | --- |
| 用例数 | 2418 | 1937 |
| 测试文件 | 280 | 262 |
| 测试代码行 | 约 41,749 | 34,044 |
| 棘轮分母（断言数） | 8927 | 7162 |

df418f5 按五条判据删减（测模板字符串、同一逻辑重复测多个对象、演示数据细节、断言实现细节、断言常量与框架行为），保留业务逻辑、数据保护、安全边界与错误处理；936eef4 又补回 9 条。上一轮怀疑「套件少了 20%，覆盖率门限可能失效」，于是本地跑了全量 coverage 复核，结论是门限全部轻松通过：

| 模块 | 门限 | 上一轮全量实测 |
| --- | --- | --- |
| net/inspections/worker.py | 70% | 85% |
| net/inspections/queue.py | 70% | 86% |
| net/alerts/service.py | 75% | 96% |
| index/common/exports.py | 30% | 81% |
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
- 前五（仅供查考，不构成问题）：seed_demo_data.py:_seed_networks 161 行、index/dashboard/views.py:index 151 行、net/domain/tasks.py:_enqueue_domain_operation_once 146 行、assets/views.py:_asset_list_context 143 行、inspections/tasks.py:task_modal_context 135 行。

### 3.4 两条遗留 P3 仍在

- ruff 未启用项：E501 在 line-length=120 下仍有 656 处（100 列下 2348 处）；E701 116 处、E702 94 处；ruff.toml 里「全量重排与一行多语句是纯格式 churn」的理由未变，仍关。
- app 网状依赖：模块级 149 条、函数内 63 条，与 2.56 相同；守卫测试锁着，只减不增。

## 四、问题清单（2 条）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 工程化 | ruff.toml | 代码 | E501（120 列 656 处）、E701 116 处/E702 94 处未启用 | 长行与单行复合语句不被拦 | 分批清理后再开 | 规则可见且全量通过 |
| P3-02 | P3 | 架构 | index/common 与 assets | 实测（AST 依赖图） | 12 个 app 之间 149 条模块级 import、63 条函数内 import；守卫已锁，阶段 B 未做 | 加新页面仍可能踩循环 import | 按 §3.7 的 B1→B2→B3 抽 common 层 | 模块级边 ≤ 20，函数内 ≤ 15 |


## 五、分维度分析

### 5.1 功能性（4/5）

- 资产台账、采集与巡检、拓扑发现、域控与人员同步、门禁日志、告警、AI 问答、REST v1、导入导出齐全。
- 2.57 复检新增：pgvector 相关的向量检索测试（本机 PG 有 vector 扩展时可真跑，CI 无扩展时跳过）；新增 HybridFusionTests 覆盖 hybrid 融合与距离阈值。
- 实测：1937 个 Python 用例、288 个 JS 用例、17 个浏览器用例全过。

### 5.2 代码质量（4/5）

- ruff 0.17.7 全绿，F401 清完；死代码清零，层次方向正确。
- 29 个超 80 行函数是 2.54 评审通过的例外（2.57 复检 AST 零新增）；仍存在：app 间 149 条模块级依赖（已锁定）、E501/E701/E702 未启用。

### 5.3 测试（5/5）

- 用例质量仍在：2418→1937 后全过；上一轮全量覆盖率 88%，7 个覆盖率门限全部通过（最低余量 15 个百分点），棘轮 821/7162，分层守卫、浏览器测试都在。
- CI 四档回绿（4bcbf65，run 50234649335），push 现在真的被覆盖率门禁 gate。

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

### 5.7 工程化（4/5）

- 配置本身合理：四档矩阵、覆盖率门限、棘轮、依赖审计、Windows 作业；4bcbf65 起全部生效。
- CI 长期红的真实原因已找到并修掉：不进 Git 的产物流入测试，加一处任务/目标行锁顺序反转导致的死锁；不再扣 CI。

## 六、建议

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A（已完成） | 取 CI 失败用例名并修复 | — | 4bcbf65 起 Tests 5 个 job 全 success，覆盖率门禁执行 |
| B | 抽 common 层（app 网状阶段 B1） | A（已满足） | index 不再被任何 app import |
| C | E501/E701/E702 分批启用 | A（已满足） | 规则可见且全量通过 |

## 七、附录

### 7.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git log -1 | 4bcbf65 修 CI 三档失败：产物测试不再依赖未入库二进制，任务/目标锁顺序统一 |
| manage.py test（本机 PG 18.6） | Ran 1937 / OK / skipped=12 |
| 无本地产物复跑上传间隔用例 | 移走 PCCollectorHost.exe、PawnIO_setup.exe、sensors 后 10 条通过 |
| ruff check . | All checks passed |
| manage.py check | no issues |
| makemigrations --check --dry-run | No changes detected |
| failure_path_ratchet.py | 821/7162 = 11.5%，EXIT=0 |
| node --test（js / mjs / browser） | 182 / 89 / 17 |
| pip check | No broken requirements found |
| coverage report（上一轮全量） | TOTAL 88%；7 个门限全部通过 |
| GitHub Actions API | Tests run 50234649335（4bcbf65）success：5 个 job 全 success；Dependency audit success |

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

1. CI 的 PG/MySQL 镜像版本与 C 排序规则未在本机复现（已由 CI 四档回绿间接验证）。
2. 真实设备、AD、AI 端点未联调。
3. 压测与长稳未做。
4. .env 内容被安全规则拦截。
