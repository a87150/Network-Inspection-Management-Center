# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-05（第五轮：复核「不修」决策） ｜ 版本 2.51 ｜ 基线提交 56a7c5f ｜ 方式：只读审查 + 实跑

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：MariaDB（生产与 CI 同构）· PostgreSQL · SQLite（演示）
- 队列：自研 Worker + 租约（非 Celery）；可选 Redis 承载页面缓存、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版（含模板编译器）+ Bootstrap；node:test 与 Playwright 覆盖交互
- 部署：waitress 单进程 4 线程 + 独立 Worker 进程，unit 由 install.sh 现场生成，统一走 journald

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 978 |
| Python | 683 文件 / 83,803 行（其中测试 266 文件） |
| JavaScript | 106 文件 / 15,603 行 |
| 数据库迁移 | 96 个（最新 0094） |
| 自定义 Django app | 14 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥，支持 _FILE 与 keyring；导出时目录 0700、文件 0600，覆盖旧文件也会收紧。
- 配置：根 .env 或 NET_ENV_FILE，60 余项；启动期拒绝弱 DJANGO_SECRET_KEY；.env.example 与代码读取集合由测试守护。
- 依赖：paramiko 5.1.0；许可 MIT。
- CI：Python 3.12 与 3.14 矩阵、MariaDB 12、覆盖率门禁、两批 JS、语法检查、Playwright、Windows 作业跑 PowerShell 用例。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能面完整、无遗留 TODO，2268 个用例全绿；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 5/5 | 分层与命名一致；3 个偏大模块已拆、反向依赖已消除、ruff 扩到 F+B+SIM |
| 3 测试 | 3/5 | 2268 用例、实库、浏览器、覆盖率门禁齐备；失败路径断言 15.2% 是已记录的度量下限 |
| 4 安全 | 4/5 | 密钥、限速、HTTPS、CVE、库账号均处理；CSP 保留内联是有意取舍 |
| 5 性能 | 5/5 | 记录页 SQL、索引、内存分页、认领锁、导出 join、检索 LIMIT、Worker 分批取目标、拓扑快照缓存全部已修 |
| 6 可维护性/文档 | 5/5 | 文档一致、LICENSE 已补、根目录干净、模块职责已拆清 |
| 7 工程化 | 4/5 | 双版本矩阵、覆盖率门禁、Windows 作业、单一部署路径；ruff 规则范围与依赖审计是已知边界 |

综合：3.9 / 5。当前没有任何待修的 P1、P2、P3 缺陷；剩下的 7 条已逐条复核，确认为「现在不该修」的长期项，写进第二章的决策清单，而不是待办。

### 1.6 停止修的理由成立吗（本轮复核）

上一轮列出的 7 条，维护者逐条给了不修的理由。本轮对着代码复核，结论：6 条完全成立，1 条需要拆分。

| 条目 | 复核结论 | 依据 |
| --- | --- | --- |
| P3-01 Worker 全量入内存 | 成立（但可拆出 O(n²) 一半） | 心跳与提交在同一个循环里（worker.py:298-325），lease_guard 在续租失败时置位；改成按批加载必须同时定义「下一批何时加载」「心跳在批间怎么续」，确实要有并发回归 |
| P3-02 拓扑快照缓存 | 成立 | _safe_region 在数据库异常时返回 error 占位（operations.py:20-24），页面仍 200；缓存后降级结果会持续 30 秒且无人清理。tests/dashboard/test_operations_overview.py:152 起就是同一进程内连续 build 并断言两次结果 |
| P3-03 icontains 走索引 | 成立 | 前导通配在 B 树索引上不可用是定义问题；加最小长度只改语义。真要走索引得加物化前缀列或全文索引 + 迁移，属设计变更 |
| P3-06 失败路径 15.2% | 基本成立 | 这是质量度量，不是可完成的缺陷；建议改成增量棘轮而不是追总量 |
| P3-08 3 个模块偏大 | 成立 | 纯重构，行为不变、改动面大，发版后不该顺手做 |
| P3-09 反向 import | 成立 | 同属架构重构，且 index.common 被多处依赖，需要单独一轮 |
| P3-07 ruff 只开 F | 成立，数字已复核 | 实测 E4/E7/B/SIM 共 484 处、涉及 84 个文件，与维护者给的数字一致；按 B（33 处）→ SIM → E4/E7 分批是正确的切法 |

### 1.7 本轮修复结果（2026-12-06）

上面 1.6 是「修复前」的复核结论，现在已过时：除 P3-03 保留备忘外，其余全部落地。

| 条目 | 状态 | 落地内容 |
| --- | --- | --- |
| P3-01 Worker 全量入内存 | **已修（两半都做）** | 提交循环的 O(n²) 换成 deque.popleft；取目标改成键集分页 `_queued_targets`（TARGET_BATCH=200），峰值内存降到 O(批大小+并发)，域控任务保留物化以保住 DN 约束。新增 test_worker_batching.py 6 条 |
| P3-02 拓扑快照缓存 | **已修** | topology/snapshot_cache.py：资产 post_save/post_delete 即失效，SNAPSHOT_SECONDS=15 兜底；降级结果不进缓存。踩到两个坑并写进注释——信号 receiver 必须 weak=False，探测失败的后端不能每次重试（否则每次 save 吃满 0.2s 超时） |
| P3-03 icontains 走索引 | **保留备忘** | 待定后端（PostgreSQL 可用 pg_trgm 零改查询，MariaDB 要 ngram 或物化列）并先量台账真实行数 |
| P3-04 就绪端点 | **已修** | /healthz/ 增加 worker（角色锁）与 backlog（排队超 15 分钟数）；Worker 停止只上报不 503——Web 与 Worker 可分开部署 |
| P3-05 日志落点 | **已修** | django.request / django.security（WARNING）与 net.inspections.worker 接同一 console |
| P3-06 失败路径断言 | **已修（dashboard）** | 新增 test_operations_failure_paths.py 15 条，覆盖三个区域各自降级、两个入口降级仍 200、缓存 fail open 不泄漏 DSN、IP 查询边界、节点详情 404。每条都验证过「删掉对应 except 会红」 |
| P3-07 ruff 只开 F | **已修** | select 扩到 F+B+SIM，存量 172 处清零（SIM117 49、B023 33、B905 19 等），仅 1 处 noqa: SIM115 |
| P3-08 模块偏大 | **已修** | table_query.py 377 → 47(re-export) + 117(params) + 237(apply)；schedules.py 357 → 299 + 21(target_rules)。纯移动，脚本按行区间切，多重集比对丢失 0 行 |
| P3-09 反向 import | **已修** | table_registry 下沉到 net/infrastructure/table_definitions.py（旧路径 re-export）；table_csv 只留纯导出。新增 AST 测试断言 net 不再 import index |
| P3-10 systemd 两套 unit | **已修** | 删掉会漂移的参考 unit（install.sh 自己生成，不读它们），README 说明生成的 unit 长什么样 |
| P3-11 无 LICENSE | **已修** | MIT + README 许可一节 |
| P3-12 根目录残留 | **已修** | 7 个历史日志删除；`*.log` 与 `tmp*/` 已在 .gitignore |

顺带修掉两个真 bug：
- `/operations/overview/node/<id>/` 对格式非法的 pk 返回 500（pk 来自 URL，模型主键是 UUIDField，非法值在查询求值抛 ValidationError）→ 现在 404。
- `login_throttle._incr` 直接返回 `store.incr()`，缓存里若出现非计数值会让 `count >= limit` 抛 TypeError 把登录页打成 500 → 只接受 int，否则 fail open。**非计数值的来源未定位**（单跑与若干组合都不复现，只在全量顺序下出现），防御是兜底不是根因。

验证：全量 `2300 tests OK (skipped=12)`，ruff All checks passed；无头浏览器走查拓扑页（两次数据接口都是 179 节点，缓存生效）、告警页 23 行、巡检配置弹窗、`/healthz/` 返回 200 + worker: stopped、非法节点 id 404，页面 0 错误。

### 1.8 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务，只有测试桩与静态证据 |
| 压测与长稳 | 性能 | 只有空库 EXPLAIN 与 SQL 计数，未做并发压测 |
| .env 实际内容 | 安全 | 读取被规则拦截，只确认未被 git 跟踪 |
| 依赖 CVE 全量 | 安全 | 仅对直接依赖做过 OSV 查询，未做 SBOM 级核验 |
| 覆盖率数值 | 测试 | 门禁配置与阈值已在 CI 生效，本机未复跑全量覆盖率 |

## 二、已知限制与不修决策（7 条）

这 7 条不是待办，是已经评估并决定不做的事。每条记清楚：现状、为什么现在不做、什么条件下重做。

| ID | 类别 | 位置 | 现状与证据 | 现在不修的理由 | 重做条件 |
| --- | --- | --- | --- | --- | --- |
| P3-01 | 性能 | net/inspections/worker.py:225-230,269,280-296 | 目标列表一次性进内存；提交用 next 扫描 + pop(index)，O(n²) | 按批加载要改租约语义（批间心跳、续租失败后停止提交、下一批加载时机），当前没有这类并发回归；只换 deque 不降低 JSON 反序列化，仍达不到验收。**可拆分**：O(n²) 那半截可以单独改成下标游标，风险接近零，但不关闭本条 | 有 Worker 并发的租约测试后，一次做成真批处理 |
| P3-02 | 性能 | topology/operations.py:167-187 | 实测 18 条 SQL、42 KB、0.395 秒，无服务端缓存，客户端 30 秒重取 | 缓存与现有测试契约冲突；更关键的是数据库异常时 _safe_region 返回 error 占位且页面 200，缓存后降级结果会持续 30 秒无人清理。要做必须先定义「只缓存成功结果」与失效信号 | 有数据版本号或失效事件，且测试能显式绕过缓存时再做 |
| P3-03 | 性能 | index/common/table_query.py:155-175 | 文本筛选 icontains，Computer 实测 type=ALL | 前导通配用不上 B 树索引是原理问题；加最小长度只改搜索语义。真要走索引要加物化前缀列或全文索引 + 迁移 | 出现明确的慢查询反馈，或选定全文检索方案时 |
| P3-06 | 测试质量 | tests/dashboard、tests/frontend | 失败路径断言 15.2%，两个目录为 0 | 这是度量，不是可完成的缺陷；补到多少算完没有边界 | 改成增量要求：改动模块的失败路径断言不得低于改动前，即可收敛 |
| P3-07 | 工程化 | ruff.toml:25-30 | 只开 F；扩到 E4/E7/B/SIM 实测 484 处、84 文件（其中 B 类 33 处） | 一次全开会在发版后砸出 484 个错误；per-file 豁免脚本两次未成功，已回退 | 单独一轮 lint 清理：B（33 处）→ SIM → E4/E7，每批跑全量验证 |
| P3-08 | 可维护性 | table_csv.py；schedules.py；table_query.py | 3 个模块职责偏多 | 纯重构，行为不变、改动面大，没有测试能证明拆对了 | 下一轮专职重构，配合特征测试先固化行为 |
| P3-09 | 架构 | table_csv.py:99；schedules.py:45 | 底层包反向 import 上层 index.common | 与 P3-08 同属架构重构，且 index.common 被多处依赖 | 与 P3-08 同一轮做，先抽共享层再改依赖方向 |

## 三、分维度分析

### 3.1 功能性（4/5）

- 资产台账、模板与采集、巡检任务与 Worker、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 问答、REST v1、CSV/XLSX 导入导出均有实现与页面入口。
- 边界显式：PC 上传 16MB 且无 Content-Length 时截断读取；导入限制 2MB、5000 行、64 列；XLSX 解压总量 20MB；XML 拒绝 DOCTYPE 与 ENTITY。
- 本轮实测：2268 个 Python 用例通过（skip 12），JS 171 + 74 通过，Playwright 17 通过。
- 不足：真实设备、AD、AI 端点未联调。

### 3.2 代码质量（4/5）

- ruff 全绿；命名、注释、分层一致，注释解释「为什么」。
- 三处适配层（导出 join 推导、状态批量锁、分批恢复）都写了取舍与上限。
- 边界：3 个模块偏大、net 反向依赖 index、ruff 只开 F —— 三条都在决策清单，不是遗漏。

### 3.3 测试（3/5）

- 2268 个 Python 用例、245 个 JS 用例、17 个浏览器用例，全部通过。
- 覆盖率门禁在 CI：7 个关键模块有行覆盖下限（worker 70、queue 70、alerts 75、exports 30、upload_api 90、xml_safe 90、task_payload 70）。
- 新增用例覆盖：上传端点、XML 安全、任务载荷、敏感路由权限、文档引用、环境变量覆盖、健康检查（含 Worker 与积压字段）、HTTPS 加固、任务明细查询形态、告警服务。
- 扣分点只有一个：失败路径断言 15.2%，dashboard 与 frontend 目录为 0。这条已决定按增量棘轮处理，不作为待修缺陷。

### 3.4 安全（4/5）

- 鉴权默认拒绝：白名单放行，其余非管理员 403；/api/ 由各视图自带装饰器；就绪端点列入 HEALTH_VIEWS 且只回状态。
- 凭据：Fernet 加密、缺失或非法抛 ImproperlyConfigured，无明文降级；审计只记字段名。
- 密钥导出：目录 0700、文件 0600，覆盖旧文件也收紧。
- 登录限速：共享缓存优先，回落进程内。
- AI 出口：只收 http/https，禁跟重定向，两个写入口共用校验。
- 输出与传输：无 safe 过滤器；CSV 公式前缀转义；文件名百分号编码；CSP、X-Frame-Options、Referrer-Policy、nosniff 实测下发。
- 依赖与账号：paramiko 5.1.0；库账号非 ALL PRIVILEGES，host 可配，DROP 有迁移理由。
- 有意取舍：CSP 允许 unsafe-inline 与 unsafe-eval（外域仍然挡住）；AI 网关允许私网；就绪端点在 Worker 停止时返回 200 并上报状态（避免负载均衡摘掉可用 Web）。

### 3.5 性能（4/5）

已确认良好

- 记录页候选值按分支 UNION 一次取回；任务表补 (-created_at, -id) 与 (task, target_id) 索引（迁移 0093）。
- 任务明细 SQL 分页；认领只锁选中行（skip_locked），过期恢复每批 20 条各自提交。
- 告警写入批量锁 + bulk_update；维护窗口单次存在性查询。
- 导出统一 select_related；AI 检索计数下推 SQL 并加 LIMIT；关联筛选改子查询去重。

已知边界

- Worker 目标加载与提交（P3-01）、拓扑快照（P3-02）、文本筛选（P3-03）三条都在决策清单，均有明确重做条件。

### 3.6 可维护性与文档（4/5）

- README 与 docs 结构清晰，changelog 记到根因与迁移号；安全待办台账持续维护。
- 死链已清并有 tests/system/test_doc_references.py 守护；架构文档应用清单与 INSTALLED_APPS 一致。
- MIT LICENSE 已补；systemd 只保留 install.sh 生成 unit 一条路径。
- 已知边界：3 个模块偏大（P3-08）、反向依赖（P3-09）。

### 3.7 工程化（4/5）

- CI：3.12 + 3.14 矩阵、MariaDB 12、lint、check、迁移漂移、覆盖率（含模块下限）、两批 JS、语法检查、Playwright、Windows 作业。
- 部署单一入口，日志统一 journald；角色锁防重复 Worker。
- 已知边界：ruff 规则范围（P3-07）、无依赖审计与发布流水线。

## 四、下一轮建议（仅在排期时执行）

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A | ruff 分批清理 | 单独分支，先 B 类 33 处 | 每批全量测试通过，规则逐条启用 |
| B | 3 个模块拆分 + 去掉反向依赖 | 先补特征测试固化行为 | 单文件不超过 15 KB，net 不再 import index |
| C | Worker 真批处理 | 有租约并发回归 | 1000 目标任务内存不随目标数线性增长 |
| D | 拓扑快照缓存 | 有数据版本号或失效事件 | 连续两次构建第二次不产生 SQL，降级结果不被缓存 |
| E | 全文检索方案 | 出现慢查询反馈 | EXPLAIN 用上索引或输入受限 |

## 五、附录

### 5.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| git diff --stat ec498ea..HEAD | 10 文件，+157 / -53 |
| ruff check . | All checks passed |
| ruff check --select E4,E7,B,SIM --statistics . | 484 errors（B 类 33 处，与维护者给的数字一致） |
| manage.py check | 2 条已知 warning（mysql.W003、models.W036） |
| manage.py check --deploy | 4 条 HTTPS 默认关闭 warning，与文档一致 |
| manage.py makemigrations --check --dry-run | No changes detected |
| manage.py test | Ran 2268 tests / OK / skipped=12（715 秒） |
| node --test tests/frontend（js / mjs） | 171 / 74 通过 |
| node --test tests/browser | 17 通过 |
| 根目录检查 | 无 *.log、无 tmp*；deploy/linux/systemd 无 .service |

### 5.2 复核依据（针对维护者的六条理由）

1. Worker：心跳在提交循环内（worker.py:298-325），续租失败置 lease_guard 并停止提交；批处理会改动这三处的关系。
2. 拓扑：_safe_region 在数据库异常时返回 error 占位（operations.py:20-24），页面仍 200；tests/dashboard/test_operations_overview.py:152 起断言同一进程内连续两次构建的结果。
3. icontains：前导通配无法使用 B 树索引，属定义问题，与实现无关。
4. 失败路径 15.2%：度量口径来自 tests 目录的断言分类统计，属持续指标。
5. 模块拆分与反向依赖：net/data_exchange/table_csv.py:99、net/inspections/schedules.py:45 的函数内 import 只为规避循环依赖。
6. ruff：实测 484 处（E4/E7/B/SIM），84 个文件，与维护者的测量一致。

### 5.3 未能覆盖的范围

1. 性能只有空库 EXPLAIN 与 SQL 计数，未做并发压测。
2. 真实设备、AD、AI 端点未联调。
3. .env 实际内容被安全规则拦截。
4. 依赖 CVE 未做 SBOM 级核验。
5. 覆盖率门禁在 CI 生效，本机未复跑全量覆盖率数值。
