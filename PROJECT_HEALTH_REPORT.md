# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-06（第七轮：6 条 P3 处理 + 长函数评审） ｜ 版本 2.54 ｜ 基线提交 b253318 ｜ 方式：只读审查 + 改码 + 实跑

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈（本轮变化：数据库主线改为 PostgreSQL）

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：PostgreSQL 为主库（CI 主档，pgvector 与 pg_trgm 按能力启用）· MariaDB/MySQL 兼容 · SQLite 演示
- 队列：自研 Worker + 租约（非 Celery）；可选 Redis 承载页面缓存、拓扑快照、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版 + Bootstrap；node:test 与 Playwright
- 部署：waitress 单进程 4 线程 + 独立 Worker，unit 由 install.sh 生成，日志走 journald

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 994 |
| Python | 698 文件 / 85,590 行（其中测试 273 文件） |
| JavaScript | 107 文件 / 15,748 行 |
| 数据库迁移 | 98 个（最新 0095 为 pg_trgm 索引） |
| 自定义 Django app | 14 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥，支持 _FILE 与 keyring；导出目录 0700、文件 0600。
- 配置：根 .env（NET_ENV_FILE），60 余项；.env.example 默认 DB_ENGINE=postgresql；启动期拒绝弱 SECRET_KEY。
- 依赖：paramiko 5.1.0；psycopg（PG）；许可 MIT。
- CI：4 档矩阵（3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite）。其中 3.12 只有 PG 一档，且只跑 Python 侧（check、迁移漂移、全量测试与覆盖率门禁）；lint、JS、语法检查、Playwright 只在 3.14+PG 跑一次；SQLite 档只跑 check 与迁移漂移（迁移 0044 在 SQLite 建表失败）。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能完整、无遗留 TODO，2327 个用例全绿；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | ruff 已扩到 F+B+SIM 且全绿；42 个超 80 行函数已逐个评审，拆 11 留 31 并写明理由 |
| 3 测试 | 4/5 | 2336 用例 + 覆盖率门禁 + 浏览器 + 失败路径棘轮（按目录，低于基线即失败） |
| 4 安全 | 4/5 | 鉴权、密钥、限速、HTTPS、CVE、库账号均处理；CSP 与 AI 私网为有记录的取舍 |
| 5 性能 | 4/5 | Worker 分批、拓扑缓存、trigram 索引均落地；两字中文筛选仍全表扫 |
| 6 可维护性/文档 | 5/5 | 文档一致、LICENSE、changelog 精确、模块边界清晰、根目录干净 |
| 7 工程化 | 4/5 | 四档矩阵 + 覆盖率门禁 + 依赖审计作业；PG 一键建库已通 |

综合：4.2 / 5。上一份报告列的 6 条 P3 本轮处理了 4 条（PG 一键建库、失败路径棘轮、长函数评审、依赖审计），剩 2 条明确不做并写清理由：两字中文检索阻塞于选型（本机无 pg_bigm），ruff E 系列维持不启用（E501 单项 5614 处长行，重排会埋掉真实改动）。依赖审计改成审 lock 后立刻查出 `multidict` 的真实漏洞并修掉，这是本轮最直接的收益。

### 1.6 本轮落地情况（对照上一份报告）

| 原条目 | 状态 | 落地方式 |
| --- | --- | --- |
| P3-01 Worker 全量入内存 | 已修 | 键集分页（created_at + pk 上界），每批 200，deque 取代 list 扫描；域控任务保留物化并注明原因 |
| P3-02 拓扑快照无缓存 | 已修 | topology/snapshot_cache.py：资产 post_save/post_delete 清键 + 15 秒 TTL；降级结果不入缓存 |
| P3-03 icontains 走索引 | 已修 | PG 上 51 个文本列建 UPPER(col) 的 pg_trgm GIN 索引（实测 4.648ms → 0.072ms），MC/SQLite 空操作 |
| P3-04 失败路径断言 | 改善 | 新增 dashboard 失败路径用例，该目录 0% → 16.7%；全局 15.7% |
| P3-05 ruff 规则范围 | 已修 | select 扩到 F+B+SIM，存量 172 处清零，E501 明确不启用 |
| P3-06 模块偏大 | 已修 | table_query 拆成 params/apply/re-export，schedules 拆出 target_rules，table_csv 只留纯导出 |
| P3-07 反向依赖 | 已修 | table_registry 下沉到 net/infrastructure/table_definitions.py，AST 测试断言 net 不再 import index |

顺带修掉的线上问题（2.52 记录）：任务行接口 500、任务详情弹窗无响应、告警策略保存后重复新建、拓扑节点非法 pk 返回 500。

### 1.7 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 本机只在 MySQL 上跑过全量测试 | 数据库 | 本机 DB_ENGINE=mysql；PG 档位与 pgvector/pg_trgm 只在 CI 矩阵中验证 |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务 |
| 压测与长稳 | 性能 | trigram 有 20000 行实测，其余仍只有空库 EXPLAIN |
| .env 实际内容 | 安全 | 读取被规则拦截 |
| 依赖 CVE 全量 | 安全 | 仅对直接依赖做过 OSV 查询 |

## 二、第七轮（2.54）落地情况

上一份报告列的 6 条 P3 与 5 条建议，本轮处理结果：

| ID | 条目 | 状态 | 落地方式 / 不做的理由 |
| --- | --- | --- | --- |
| P3-01 | 一键部署 PG 建库 | **已修** | `provision_database()` 按 vendor 分派，新增 `_provision_postgresql` 等 6 个函数：`CREATE ROLE`/`CREATE DATABASE ... OWNER ... TEMPLATE template0 LC_COLLATE 'C'`/`GRANT ALL ON DATABASE` + `GRANT ALL ON SCHEMA public`（PG 15+ 迁移能建表的门槛）。幂等重跑走 `ALTER ROLE`。真机验证：建号建库授权、新账号 CREATE TABLE、重跑、三条失败提示（owner 不符零改动 / 缺 CREATEROLE / 连不上）全部实测 |
| P3-02 | 两字中文检索 | **未做（阻塞于选型）** | 本机 PG 的 `pg_available_extensions` 里只有 `pg_trgm` 与 `vector`，**没有 pg_bigm**。要覆盖两字中文需先定选型（pg_bigm 需另装扩展，或换全文检索），属设计变更，不在本轮擅自装 |
| P3-03 | ruff E 系列 | **未启用（维持决定）** | 实测 E4/E7 共 315 处（E701 128、E702 106、E402 67、E731 14），E501 5614 处。E402 多为刻意的惰性 import，E501 重排会埋掉真实改动。这条在 `ruff.toml` 注释里已有论证，本轮复核结论不变 |
| P3-04 | 失败路径断言 | **已落地（棘轮）** | 新增 `tests/architecture/failure_path_ratchet.py` + 基线 json，按目录比对、低于基线退出 1，CI 加一步。补 17 条前端失败路径用例（5 个模块）。`tests/frontend` 按断言口径 4.1% → 5.7%（JS 部分 6.0% → 8.2%）；按 Django 用例口径仍是 0.8%，两套口径不可直接比，已在脚本 docstring 写清 |
| P3-05 | 42 个长函数 | **已评审** | 逐个过一遍：**拆 11 个**（`complete_topology_batch` 195→22、`_enqueue_task` 181→58、`task_detail_payload` 175→31、`_execute_claimed_task` 161→63、`TaskRun.clean` 156→80、`import_csv` 139→24、`_execute`(域控) 127→27、`_run_target` 114→24、`device_form` 110→16、`evaluate_device_issues` 105→26、`domain_group_members` 93→36），**留 31 个**（顺直数据装载如 `_seed_networks` 161 行仅 4 分支、单职责 context 组装、线性运维脚本）。留的里面 8 个是分支密度边界项，标为下一轮再议 |
| P3-06 | 依赖审计与发布流水线 | **审计已加，发布流水线不做** | 新增 `.github/workflows/dependency-audit.yml`（push + workflow_dispatch，独立文件所以手动触发只跑审计），`continue-on-error` 不阻塞主矩阵，结果写 job summary。**改审计 `requirements.lock.txt` 而非 `requirements.txt`**——CI 实际安装、生产实际部署的都是 lock，审计它才覆盖传递依赖的精确版本；这一改立刻查出真漏洞：`multidict 6.7.1` 有 `PYSEC-2026-4244`，已升到 6.9.1 并复验干净。发布流水线不做：仓库没有 Dockerfile、也没有把自身打包成 wheel 的配置，部署是现场放代码再跑 `deploy/setup.py`，CI 里加 release 只能把 tag 回显一遍 |

顺带：`requirements.lock.txt` 的 `multidict` 从 6.7.1 升到 6.9.1（`pip check` 无破损，aiohttp 3.14.5 兼容）。

### 本轮验证

| 命令 | 结果 |
| --- | --- |
| `manage.py test`（MariaDB 默认档） | Ran 2336 / OK / skipped=12 / EXIT=0 |
| `manage.py test`（DB_ENGINE=postgresql） | Ran 2336 / OK / skipped=12 / EXIT=0 |
| `ruff check .` | All checks passed |
| 无头浏览器 7 项 | 全过，0 页面错误（拓扑 179 节点、任务详情 2 表 1575 字、资产新增弹窗 25 字段含 ip/device_name/vendor、域控分组 60 行、告警模板弹窗 200、healthz 200） |

## 三、问题清单（6 条 P3，本轮状态见上一节）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 工程化 | deploy/setup.py；docs/changelog.md 2.52 段 | 代码 + 文档 | 一键部署的 database_ready 已按后端分派（PG 用 psycopg 探测），但建库与授权 SQL 仍是 MySQL 专属，PG 上只能提示手工建库建号 | 按 README 在 PG 上跑一键部署会停在准备阶段 | 为 PG 增加 CREATE ROLE/DATABASE 与 GRANT 分支，或把「需手工准备」写进部署前置条件 | 干净的 PG 实例上一次跑通，无需手工 SQL |
| P3-02 | P3 | 性能 | net/migrations/0095_text_search_trigram_indexes.py:25-27 | 文档 + 实测 | pg_trgm 的 trigram 至少 3 字符，两字中文（研发、交换）仍走 Seq Scan | 中文两字筛选在 20000 行上约 5.7ms 全表扫，随数据量增长 | 需要时换 pg_bigm 或全文检索方案 | 两字关键词 EXPLAIN 用上索引 |
| P3-03 | P3 | 工程化 | ruff.toml:1-30 | 代码 | E4/E7/E501 未启用；仅 E501 就有 5586 处长行 | 长行与部分风格问题不被拦 | 若启用，先定 line-length 再分批重排 | 规则可见且全量通过 |
| P3-04 | P3 | 测试质量 | tests/frontend；全局断言分类 | 实测（AST 统计） | 失败路径断言 15.7%；dashboard 已从 0 到 16.7%，frontend 目录仍为 0 | 前端契约的异常分支没有回归保护 | 按增量棘轮：改动模块的失败路径断言不低于改动前 | 新改动的模块失败路径不下降 |
| P3-05 | P3 | 代码质量 | net/topology/service.py:complete_topology_batch 等 | 实测（AST） | 42 个函数超过 80 行，最长 195 行（依次为 complete_topology_batch 195、_enqueue_task 181、task_detail_payload 175、_seed_networks 161、_execute_claimed_task 161） | 单函数承担多种职责时，review 与复用成本高；但行数本身不是缺陷，把顺直的线性流程硬拆只会把状态拆散 | 80 行只作提醒线，不做硬门禁：逐个评审，职责混杂的拆，结构清晰的保留并在评审记录里写明理由（例如序列化的数据装载、单一流水线）；新增函数超过 80 行时同样在评审中说明 | 每个超 80 行的函数要么已拆分，要么有书面保留理由；新增超长函数在评审记录里可见理由，不追求「超 80 行函数为 0」 |
| P3-06 | P3 | 工程化 | .github/workflows；requirements | 代码 | 仍无 pip-audit 与发布流水线 | 依赖漏洞与发版记录靠人工 | 加依赖审计作业与发布流程 | CI 有审计与发布记录 |

## 四、分维度分析

### 4.1 功能性（4/5）

- 资产台账、采集与巡检、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 问答、REST v1、导入导出均有实现与入口。
- 边界显式：上传 16MB 截断读取；导入限制 2MB/5000 行/64 列；XLSX 解压 20MB；XML 拒绝 DOCTYPE 与 ENTITY。
- 2.52 修掉四个真实缺陷：任务行接口 500、任务详情弹窗失效、告警策略保存后重复新建、拓扑节点非法 pk 500。
- 本轮实测：2327 个 Python 用例通过（skip 12），JS 171 + 80 通过，Playwright 17 通过。

### 4.2 代码质量（4/5）

- ruff 从只开 F 扩到 F+B+SIM，存量 172 处清零（SIM117 49、B023 33、B905 19 等），只留 1 处 noqa 且写明理由。
- table_query 拆成 params/apply/re-export，schedules 拆出 target_rules，table_csv 只留纯导出；net 不再 import index，并有 AST 测试守住。
- 仍存在：42 个函数超过 80 行（最长 195），E501/E4/E7 未启用（P3-03、P3-05）。行数口径按「超过 80 行长」处理，但只作提醒线：结构清晰、职责单一的可以保留，评审时说明理由即可，不追求清零。此前 60 行的口径不再使用。
- 行数长不等于该拆。实测分支数：_seed_networks 161 行但只有 4 个分支、_seed_computers 123 行 2 个分支、_seed_servers 102 行 2 个分支，属「顺直的数据装载」，适合评审后保留（seed_demo_data 里这样的函数有 6 个）；而 complete_topology_batch 195 行 31 个分支、_enqueue_task 181 行 30 个分支、_execute_claimed_task 161 行 33 个分支，才是优先该拆的几个。
- 超过 80 行的函数分布：net/ 27 个、inspections/ 3 个、assets/ 3 个、index/ 2 个、alerts/ 2 个、domain/ 2 个、deploy/ 2 个、topology/ 1 个。

### 4.3 测试（4/5）

- 2327 个 Python 用例、251 个 JS 用例（171 + 80）、17 个浏览器用例全部通过。
- 覆盖率门禁：7 个关键模块有行覆盖下限；CI 四档矩阵（3.12/PG、3.14/PG、3.14/MySQL、3.14/SQLite）。
- 新增针对性用例：Worker 分批（test_worker_batching）、快照缓存（test_operations_snapshot_cache）、dashboard 失败路径（test_operations_failure_paths）、trigram 索引（test_trigram_text_indexes）、net 边界（test_net_boundaries）、向量后端（test_vector_backends）。
- 缺口：失败路径 15.7%，frontend 目录为 0（P3-04）。

### 4.4 安全（4/5）

- 鉴权默认拒绝；/api/ 自装饰器；就绪端点单独列入 HEALTH_VIEWS。
- 凭据 Fernet 加密、无明文降级；审计只记字段名；密钥导出目录 0700 文件 0600。
- 登录限速共享缓存优先；AI 出口只收 http/https、禁跟重定向、两个写入口共用校验。
- 输出与传输：无 safe 过滤器、CSV 公式转义、文件名百分号编码、CSP 与安全头实测下发。
- 依赖与账号：paramiko 5.1.0；库账号非 ALL PRIVILEGES、host 可配、DROP 有迁移理由。
- 有记录的取舍：CSP 允许 unsafe-inline/unsafe-eval（外域仍挡住）；AI 网关允许私网；就绪端点在 Worker 停止时返回 200 并上报状态。

### 4.5 性能（4/5）

本轮新增

- Worker 取目标改键集分页（每批 200），提交改 deque；峰值内存从 O(全部目标) 降到 O(批大小 + 并发)。
- 拓扑快照缓存：命中即返回，资产写入即失效，降级结果不入缓存，15 秒 TTL 兜底。
- 台账文本搜索在 PG 上建 UPPER(col) 的 pg_trgm GIN 索引：20000 行实测 4.648ms → 0.072ms，buffers 805 → 8。
- 记录页候选值 UNION、任务表索引、任务明细 SQL 分页、认领 skip_locked、导出 select_related、检索 LIMIT 均已在此前落地。

已知边界

- 两字中文筛选仍全表扫（P3-02）；除 trigram 外没有新的压测数据。

### 4.6 可维护性与文档（5/5）

- docs 13 篇按读者分册，changelog 记到根因、实测数字与迁移号（2.52/2.53 两段尤其完整，含失败与回退记录）。
- 死链已清并有测试守护；架构文档与 INSTALLED_APPS 一致；LICENSE（MIT）已补；systemd 只留生成路径。
- 模块边界清晰：net 不再依赖 index，并有 AST 测试；table_query 拆分后单文件职责单一。
- 根目录干净：无测试日志、无临时目录。

### 4.7 工程化（4/5）

- CI 四档矩阵 + 覆盖率门禁 + Windows PowerShell 作业；部署单一入口、日志统一 journald、角色锁防重复 Worker。
- 问题：无依赖审计与发布流水线（P3-06）；E 系列规则未启用（P3-03）。

## 五、建议

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A | PG 一键建库 | 需要一个干净的 PG 实例做验证 | 一条命令完成建库、建号、授权 |
| B | 两字中文检索 | 选型 pg_bigm 或全文检索 | 两字关键词用上索引 |
| C | 失败路径棘轮 | 先定口径 | 改动模块的失败路径断言不下降 |
| D | 长函数评审 | 80 行作提醒线，逐个过一遍：职责混杂的拆，结构清晰的留并写理由 | 每个超 80 行的函数都有结论（拆了或留了+理由） |
| E | 依赖审计与发布流水线 | 无 | CI 有审计报告与发版记录 |

## 六、附录

### 6.1 上一轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| git diff --stat 9b00994..HEAD | 139 文件，+4652 / -2246 |
| ruff check . | All checks passed（F+B+SIM） |
| manage.py check | 2 条已知 warning（mysql.W003、models.W036，MariaDB 特有） |
| manage.py check --deploy | 6 条（4 条 HTTPS 默认关闭 + 2 条模型 warning） |
| manage.py makemigrations --check --dry-run | No changes detected |
| manage.py test | Ran 2327 tests / OK / skipped=12（766 秒，本机 MySQL 档） |
| node --test tests/frontend（js / mjs） | 171 / 80 通过 |
| node --test tests/browser | 17 通过 |
| 失败路径统计（AST） | 2331 个用例中 367 条含失败路径断言，15.7%；dashboard 16.7%，frontend 0% |
| 长函数统计（AST） | 42 个函数超过 80 行，最长 195（口径：函数体行数，不含装饰器；80 行为提醒线，不是硬门禁） |
| 根目录检查 | 无 *.log、无 tmp*；deploy/linux/systemd 无 .service |
| LICENSE | MIT |

### 6.2 未能覆盖的范围

1. 本机 DB 是 MySQL，PG 档与 pgvector/pg_trgm 只在 CI 验证，本地未复跑。
2. 真实设备、AD、AI 端点未联调。
3. 压测与长稳未做；除 trigram 的 20000 行实测外，性能数据来自空库 EXPLAIN。
4. .env 内容被安全规则拦截，未核验密钥强度。
5. 依赖 CVE 未做 SBOM 级核验。

### 6.3 复现步骤

    # 全量测试（本机 MySQL 档）
    .venv/Scripts/python.exe manage.py test --verbosity 1

    # 静态检查与迁移漂移
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py check
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run

    # 前端与浏览器
    node --test "tests/frontend/**/*.test.js"
    node --test "tests/frontend/**/*.test.mjs"
    node --test "tests/browser/*.test.cjs"
