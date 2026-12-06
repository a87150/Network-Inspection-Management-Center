# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-05（第四轮复检） ｜ 版本 2.51 ｜ 基线提交 56a7c5f ｜ 方式：只读审查 + 实跑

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

目录结构（深度 3，只列主干）

    net/                  项目配置、模型、基础设施、Worker
      settings.py         配置、CSP、LOGGING、密钥门禁
      models/             资产、任务、告警、凭据等领域模型
      inspections/        queue.py（认领/租约/分批恢复）、worker.py、executor.py
      infrastructure/     SSH 采集、凭据加密、页面缓存、XML 安全、HTTPS 检查
      devices/            各类设备采集实现
      data_exchange/      CSV/XLSX 导入导出
      management/commands 运维命令（密钥导出等）
    index/                外壳与共享层
      common/             access.py 鉴权、table_* 表格、exports、audit
      api/                DRF viewsets、权限、统一异常
      views/health.py     就绪端点（数据库 + Worker + 队列积压）
      templates/          基础模板与导航
    assets/ network/ server/ pc/ weakcurrent/    四类资产与网络、弱电页面
    domain/ people/ alerts/ topology/ inspections/ ai_assistant/ config/   业务 app
    static/app/           js 与 vue 页面脚本
    tests/                19 个子目录，含 api、security、browser、system
    deploy/               Windows/Linux 安装、环境样例、探活
    docs/                 架构、数据模型、AI、变更记录等 13 篇

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥（PC 日志、设备备份、域操作），支持 _FILE 与 keyring；AI Key 加密存库；导出密钥时目录 0700、文件 0600，覆盖旧文件也会收紧。
- 配置：根 .env 或 NET_ENV_FILE，60 余项；启动期拒绝弱 DJANGO_SECRET_KEY；.env.example 与代码读取的变量集合由测试守护。
- 依赖：paramiko 5.1.0（此前的 SHA-1 相关 CVE 已消除）。
- 许可：MIT（LICENSE 加 README 引用）。
- CI：Python 3.12 与 3.14 矩阵；MariaDB 12；ruff、check、迁移漂移、覆盖率门禁、两批 JS、语法检查、Playwright，另有 Windows 作业跑 PowerShell 用例。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能面完整、无遗留 TODO，2268 个用例全绿；真实设备、AD、AI 端点仍未联调 |
| 2 代码质量 | 4/5 | 分层与命名一致，ruff 全绿；仍有 3 个偏大模块与反向依赖 |
| 3 测试 | 3/5 | 2268 用例、实库、浏览器、覆盖率门禁齐备；失败路径断言仍只有 15.2%，dashboard 与 frontend 为 0 |
| 4 安全 | 4/5 | 密钥权限、登录限速、HTTPS 检查、依赖 CVE、库账号权限均已处理；CSP 保留内联执行是有意取舍 |
| 5 性能 | 4/5 | 记录页 SQL、任务表索引、内存分页、认领锁、导出 join、检索 LIMIT 都已修；Worker 内存与拓扑快照仍是短板 |
| 6 可维护性/文档 | 4/5 | 文档一致且有链接守护、LICENSE 已补、根目录干净；3 个模块偏大、存在反向依赖 |
| 7 工程化 | 4/5 | 双版本矩阵、覆盖率门禁、Windows 作业、单一部署路径；仍无依赖审计与发布流水线 |

综合：3.9 / 5。前一轮的 12 条 P3 中 5 条已修（LICENSE、systemd、就绪检查、日志、根目录），剩余 7 条全部是性能与测试质量的长期项，无 P1、无 P2、无安全缺陷。

### 1.6 接下来最该做的 5 件事

1. P3-01 Worker 一次性把任务全部目标读进内存，提交时逐个扫描并弹出，整体 O(n²)。
2. P3-02 拓扑快照无服务端缓存，客户端每 30 秒重取，每次 18 条 SQL、42 KB。
3. P3-04 失败路径断言只占 15.2%，dashboard 与 frontend 目录为 0。
4. P3-06 三个模块体积偏大，net 包还反向 import index。
5. P3-03 台账文本筛选仍是 icontains 全表扫。

### 1.7 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务，只有测试桩与静态证据 |
| 压测与长稳 | 性能 | 只有空库 EXPLAIN 与 SQL 计数，未做并发压测 |
| .env 实际内容 | 安全 | 读取被规则拦截，只确认未被 git 跟踪 |
| 依赖 CVE 全量 | 安全 | 仅对直接依赖做过 OSV 查询，未做 SBOM 级核验 |
| 覆盖率数值 | 测试 | 门禁配置与阈值已在 CI 生效，本机未复跑全量覆盖率 |

## 二、问题清单（当前存在，共 7 条，全部为 P3）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 性能 | net/inspections/worker.py:225-230,269,280-296 | 代码 | 目标列表一次性 list 进内存（含 target_snapshot JSON）；submit_available 每次用 next 扫描剩余目标再 pop(index)，n 个目标整体 O(n²) | 大任务的内存与提交耗时随目标数超线性增长 | 目标分批迭代（每批 200），提交队列改用 deque，域控互斥只保留一个待执行槽 | 1000 目标任务内存不随目标数线性增长，提交耗时近似线性 |
| P3-02 | P3 | 性能 | topology/operations.py:167-187；static/app/js/operations-overview/app.js:923 | 实测 | build_operations_snapshot 实测 18 条 SQL、42 KB、0.395 秒，其中 3 条是全资产表扫描带相关子查询；首屏内联整份快照，客户端每 30 秒重取，服务端无缓存 | 总览页按节点数线性变重，多标签页时数据库压力叠加 | 首屏只内联轻量骨架，快照加 10 到 30 秒缓存（键含 schema_version），合并 3 次扫描 | 500 节点下 HTML 小于 50 KB，连续两次构建第二次不产生 SQL |
| P3-03 | P3 | 性能 | index/common/table_query.py:155-175 | 实测（EXPLAIN） | 关联筛选已改按主键子查询，但文本筛选仍是 icontains 前缀通配，Computer 实测 type=ALL 全表扫 | 台账类页面文本搜索随数据量线性变慢 | 加最小长度限制，或为高频搜索列建物化投影并建索引 | EXPLAIN 中文本筛选用上索引，或输入长度受限 |
| P3-04 | P3 | 测试质量 | tests/dashboard、tests/frontend | 实测 | 失败路径断言占 15.2%，dashboard 与 frontend 目录为 0；75 个文件用 patch 但只有 92 条 mock 断言 | 异常分支基本没有回归保护 | 补失败路径与断言 | 失败路径不低于 25%，mock 断言不少于 150 |
| P3-05 | P3 | 工程化 | ruff.toml:25-30 | 代码 | ruff 只开 F 规则，刻意不引入复杂度与安全规则（文件里写明了避免大范围重排的理由） | 长函数与可疑写法不会被拦 | 分批扩 E、B、SIM，先 per-file 豁免存量 | CI 规则可见且问题数下降 |
| P3-06 | P3 | 可维护性 | net/data_exchange/table_csv.py；net/inspections/schedules.py；index/common/table_query.py | 实测 | 3 个模块体积偏大，各自承担多种职责；其中 2 个还反向 import 上层 index.common | 改动面大、review 成本高，分层被打破 | 按职责拆分，共享函数下移到 net.common | 单文件不超过 15 KB，net 包不再 import index |
| P3-07 | P3 | 架构 | net/data_exchange/table_csv.py:99；net/inspections/schedules.py:45 | 代码 | 底层包反向 import 上层 index.common（函数内 import 只为规避循环，依赖方向没变） | 改 index 会波及 net，容易再引出循环依赖 | 把 apply_table_filters 与表定义注册表下移到 net.common，或由调用方注入 | 依赖图里 net 不再指向 index |

## 三、分维度分析

### 3.1 功能性（4/5）

- 资产台账、模板与采集、巡检任务与 Worker、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 问答、REST v1、CSV/XLSX 导入导出均有实现与页面入口。
- 边界显式：PC 上传 16MB 且无 Content-Length 时截断读取；导入限制 2MB、5000 行、64 列；XLSX 解压总量 20MB；XML 拒绝 DOCTYPE 与 ENTITY。
- 本轮实测：2268 个 Python 用例通过（skip 12），JS 测试 171 + 74 通过，Playwright 17 通过。
- 不足：真实设备、AD、AI 端点未联调。

### 3.2 代码质量（4/5）

- ruff 全绿；命名、注释、分层一致，注释解释「为什么」。
- 新增的三处适配层（导出 join 推导、状态批量锁、分批恢复）都有注释说明取舍与上限，没有为省事写特例。
- 仍存在：3 个偏大模块（P3-06）、net 反向 import index（P3-07）、ruff 只开 F（P3-05）。

### 3.3 测试（3/5）

- 2268 个 Python 用例、245 个 JS 用例、17 个浏览器用例，全部通过。
- 覆盖率门禁在 CI：coverage run 加 7 个关键模块的行覆盖下限（worker 70、queue 70、alerts 75、exports 30、upload_api 90、xml_safe 90、task_payload 70）。
- 新增用例覆盖：上传端点、XML 安全、任务载荷、敏感路由权限、文档引用、环境变量覆盖、健康检查（含 Worker 与积压字段）、HTTPS 加固、任务明细查询形态、告警服务。
- 仍差的：失败路径断言 15.2%（P3-04），dashboard 与 frontend 两个目录的失败路径为 0；覆盖率门禁只覆盖 7 个模块。

### 3.4 安全（4/5）

已核实良好的部分

- 鉴权默认拒绝：AccessMiddleware 只放行白名单，其余非管理员 403；/api/ 前缀由各视图自带装饰器，DRF 默认只读；就绪端点单独列入 HEALTH_VIEWS 并注明只回状态。
- 凭据：Fernet 加密、缺失或非法一律抛 ImproperlyConfigured，无明文降级；审计只记字段名并过滤 password/token。
- 密钥导出：目录 0700、文件 0600，覆盖旧文件也会显式收紧。
- 登录限速：优先共享缓存，不可用时回落进程内，多进程部署不再按进程倍增。
- AI 出口：只收 http/https，客户端禁止跟随重定向，两个写入口共用同一校验。
- 输出与传输：全仓无 safe 过滤器；CSV 公式前缀已转义；导出文件名走百分号编码；CSP、X-Frame-Options、Referrer-Policy、nosniff 实测下发。
- 依赖与数据库账号：paramiko 5.1.0；库账号不再 ALL PRIVILEGES，host 可配置，默认 % 时打印告警，DROP 保留有迁移理由。
- 许可：MIT。

有意保留的取舍

- CSP 允许 unsafe-inline 与 unsafe-eval（Vue 完整版编译器与模板内联脚本），外域脚本与数据外发已被 default-src 与 connect-src 挡住，理由写在 settings.py 与 docs/security-followups.md。
- AI 网关允许私网地址：内网自建是主用法。
- 就绪端点在 Worker 停止时返回 200 并上报 worker: stopped：Web 与 Worker 可分开部署，503 会让负载均衡摘掉仍可用的 Web 节点，改由监控按字段告警。

### 3.5 性能（4/5）

已确认良好

- 巡检记录页候选值按分支 UNION 一次取回；任务表补了 (-created_at, -id) 与 (task, target_id) 索引（迁移 0093）。
- 任务明细改回 SQL 分页；认领只锁选中行（skip_locked），过期任务恢复每批 20 条各自提交。
- 告警写入一次锁住目标全部状态行、bulk_update 落库，维护窗口判定改单次存在性查询。
- 导出统一按字段推导 select_related；AI 关键词检索把计数下推 SQL 并加 LIMIT；关联筛选改子查询去重。

仍存在的问题

- P3-01 Worker 目标全量入内存且提交 O(n²)；P3-02 拓扑快照无缓存；P3-03 文本筛选仍 icontains。

### 3.6 可维护性与文档（4/5）

- README 与 docs 结构清晰，changelog 记到根因与迁移号；安全待办台账持续维护。
- 死链已清并加了 tests/system/test_doc_references.py 守护；架构文档应用清单与 INSTALLED_APPS 一致。
- 本轮补了 MIT LICENSE 与 README 许可段；删掉了两份固定路径的 systemd 参考 unit（会绕过角色锁、日志落到 /var/log、路径漂移），目录里只留环境样例与说明。
- 仍存在：3 个模块偏大（P3-06）、net 反向依赖 index（P3-07）。

### 3.7 工程化（4/5）

- CI：Python 3.12 与 3.14 矩阵、MariaDB 12、lint、check、迁移漂移、覆盖率（含每模块下限）、两批 JS、语法检查、Playwright，另有 Windows 作业跑 tests/agents 下的 PowerShell 用例。
- 部署只有一条路径：install.sh 生成 unit，标准输出走 journald，Worker 用角色锁防重复。
- 版本控制规范：main 分支、中文提交摘要、tag 与 VERSION 对应（当前 2.51）。
- 问题：P3-05 ruff 只开 F；无依赖审计（pip-audit）与发布流水线。

## 四、改进路线图

### 立即（本月）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 1 | P3-01 | Worker 目标分批迭代，提交改 deque，域控互斥保留单槽 | 1000 目标任务内存不随目标数线性增长，提交耗时近似线性 |
| 2 | P3-02 | 拓扑快照加短缓存，首屏只内联骨架 | 连续两次构建第二次不产生 SQL，500 节点下 HTML 小于 50 KB |
| 3 | P3-04 | 补 dashboard 与 frontend 的失败路径断言 | 失败路径占比不低于 25%，mock 断言不少于 150 |

### 短期（1 季度）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 4 | P3-06 / P3-07 | 拆分 3 个偏大模块，共享函数下移到 net.common | 单文件不超过 15 KB，net 不再 import index |
| 5 | P3-03 | 文本筛选加最小长度或物化投影列 | EXPLAIN 用上索引或输入受限 |
| 6 | P3-05 | 分批扩 ruff 规则，先 per-file 豁免存量 | CI 规则可见且问题数下降 |

### 持续

| 顺序 | 事项 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 7 | 发布流水线 | 加 pip-audit 与版本发布作业 | CI 有依赖审计与发布记录 |

## 五、附录

### 5.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| git diff --stat ec498ea..HEAD | 10 文件，+157 / -53 |
| ruff check . | All checks passed |
| manage.py check | 2 条已知 warning（mysql.W003、models.W036） |
| manage.py check --deploy | 4 条 HTTPS 默认关闭 warning，与文档一致 |
| manage.py makemigrations --check --dry-run | No changes detected |
| manage.py test | Ran 2268 tests / OK / skipped=12（715 秒） |
| node --test tests/frontend（js） | 171 通过 |
| node --test tests/frontend（mjs） | 74 通过 |
| node --test tests/browser | 17 通过 |
| 根目录检查 | 无 *.log、无 tmp* 目录；deploy/linux/systemd 无 .service |
| LICENSE | MIT，README 有「许可」段 |

### 5.2 未能覆盖的范围

1. 性能只有空库 EXPLAIN 与 SQL 计数，未做并发压测；基数相关的计划选择不具代表性。
2. 真实设备、AD、AI 端点未联调。
3. .env 实际内容被安全规则拦截，未核验密钥强度。
4. 依赖 CVE 未做 SBOM 级全量核验。
5. 覆盖率门禁在 CI 生效，本机未复跑全量覆盖率数值。
6. 就绪端点的 Worker 判定依赖 runtime/deployment/worker.lock，只在单机部署下验证过。

### 5.3 复现步骤

    # 全量测试
    .venv/Scripts/python.exe manage.py test --verbosity 1

    # 静态检查与迁移漂移
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py check
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run

    # 前端与浏览器
    node --test "tests/frontend/**/*.test.js"
    node --test "tests/frontend/**/*.test.mjs"
    node --test "tests/browser/*.test.cjs"

    # 就绪端点（数据库可用时返回 200 与 worker 状态）
    curl -s http://127.0.0.1:8000/healthz/
