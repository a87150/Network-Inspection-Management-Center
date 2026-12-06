# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-05（第三轮复检） ｜ 版本 2.51 ｜ 基线提交 2fdbb60 ｜ 方式：只读审查 + 实跑

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：MariaDB（生产与 CI 同构）· PostgreSQL · SQLite（演示）
- 队列：自研 Worker + 租约（非 Celery）；可选 Redis 承载页面缓存、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版（含模板编译器）+ Bootstrap；node:test 与 Playwright 覆盖交互
- 部署：waitress 单进程 4 线程 + 独立 Worker 进程，Windows/Linux 安装脚本，systemd 单元

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 979 |
| Python | 683 文件 / 83,712 行（其中测试 266 文件） |
| JavaScript | 106 文件 / 15,603 行 |
| 数据库迁移 | 96 个（最新 0094） |
| 自定义 Django app | 14 个 |
| docs 文档 | 13 篇 |

目录结构（深度 3，只列主干）

    net/                  项目配置、模型、基础设施、Worker
      settings.py         全部配置与安全开关（CSP、LOGGING、密钥门禁）
      models/             资产、任务、告警、凭据等领域模型
      inspections/        queue.py（认领/租约/分批恢复）、worker.py、executor.py
      infrastructure/     SSH 采集、凭据加密、页面缓存、XML 安全、HTTPS 检查
      devices/            各类设备采集实现
      data_exchange/      CSV/XLSX 导入导出
      management/commands 运维命令（密钥导出等）
    index/                外壳与共享层
      common/             access.py 鉴权、table_* 表格、exports、audit
      api/                DRF viewsets、权限、统一异常
      views/health.py     就绪端点
      templates/          基础模板与导航
    assets/ network/ server/ pc/ weakcurrent/    四类资产与网络、弱电页面
    domain/ people/ alerts/ topology/ inspections/ ai_assistant/ config/   业务 app
    static/app/           js 与 vue 页面脚本
    tests/                19 个子目录，含 api、security、browser、system
    deploy/               Windows/Linux 安装、systemd、探活
    docs/                 架构、数据模型、AI、变更记录等 13 篇

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥（PC 日志、设备备份、域操作），支持 _FILE 与 keyring；AI Key 加密存库，前端只回 has_api_key；导出密钥时目录 0700、文件 0600。
- 配置：根 .env 或 NET_ENV_FILE，60 余项；启动期拒绝弱 DJANGO_SECRET_KEY；.env.example 与代码读取的变量集合由测试守护。
- 依赖：paramiko 已升到 5.1.0（此前的 SHA-1 相关 CVE 已消除）。
- CI：Python 3.12 与 3.14 矩阵；MariaDB 12 服务；ruff、check、迁移漂移、覆盖率门禁、两批 JS 测试、语法检查、Playwright，另有 Windows job 跑 PowerShell 用例。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能面完整、无遗留 TODO，2265 个用例全绿；「配置 API」的 500 已修；真实设备、AD、AI 端点仍未联调 |
| 2 代码质量 | 4/5 | 分层与命名一致，ruff 全绿；仍有 3 个偏大的模块与反向依赖 |
| 3 测试 | 3/5 | 用例、实库、浏览器三层齐备，覆盖率门禁已进 CI；失败路径断言仍只有 15.2% |
| 4 安全 | 4/5 | 密钥权限、登录限速、HTTPS 检查、依赖 CVE 均已处理；CSP 保留内联执行是有意取舍 |
| 5 性能 | 4/5 | 记录页 SQL、任务表索引、内存分页、认领锁范围、导出 join 都已修；Worker 内存与拓扑快照仍是已知短板 |
| 6 可维护性/文档 | 4/5 | 死链与架构清单已修并加了链接守护测试，安全待办台账维护良好；仍缺 LICENSE |
| 7 工程化 | 4/5 | 双版本矩阵、覆盖率门禁、Windows 作业、文档引用检查；仍无依赖审计与发布流水线 |

综合：3.9 / 5。上一轮的 35 条问题中 24 条完整修复、2 条部分修复，剩余 12 条全部为 P3，无 P1、无 P2。项目已进入「可以给外部用户部署，但先补许可证与几处运维细节」的状态。

### 1.6 接下来最该做的 5 件事

1. P3-01 Worker 一次性把全部目标读进内存，且提交用 pop(0) 构成 O(n²)。
2. P3-02 拓扑快照无服务端缓存，客户端每 30 秒重取，每次 18 条 SQL。
3. P3-11 仓库缺 LICENSE，对外分发时授权不明。
4. P3-04 就绪端点只查数据库，Worker 停掉仍然返回 200。
5. P3-06 失败路径断言只占 15.2%，dashboard 与 frontend 目录为 0。

### 1.7 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务，只有测试桩与静态证据 |
| 压测与长稳 | 性能 | 只有空库 EXPLAIN 与 SQL 计数，未做并发压测 |
| .env 实际内容 | 安全 | 读取被规则拦截，只确认未被 git 跟踪 |
| 依赖 CVE 全量 | 安全 | 仅对直接依赖做过 OSV 查询，未做 SBOM 级核验 |
| 覆盖率数值 | 测试 | 门禁配置与阈值已在 CI 生效，本报告未在本机复跑全量覆盖率 |

## 二、问题清单（当前存在，共 12 条，全部为 P3）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 性能 | net/inspections/worker.py:225-230,269,280-296 | 代码 | Worker 一次性 list 全部目标（含 target_snapshot JSON），submit_available 用 pop(0) 逐个从列表头部取，构成 O(n²) | 大任务的内存与提交耗时随目标数放大 | 目标分批迭代加小缓冲池，提交改用下标或 deque | 1000 目标任务内存不随目标数线性增长，提交耗时近似线性 |
| P3-02 | P3 | 性能 | topology/operations.py:167-187；static/app/js/operations-overview/app.js:923 | 实测 | build_operations_snapshot 实测 18 条 SQL、42 KB、0.395 秒，其中 3 条是全资产表扫描带相关子查询；首屏内联整份快照，客户端每 30 秒重取，服务端无缓存 | 总览页按节点数线性变重，多标签页时数据库压力叠加 | 首屏只内联轻量骨架，快照加 10 到 30 秒缓存（键含 schema_version） | 500 节点下 HTML 小于 50 KB，连续两次构建第二次不产生 SQL |
| P3-03 | P3 | 性能 | index/common/table_query.py:155-175 | 实测（EXPLAIN） | 关联筛选已改子查询去重，但文本筛选仍是 icontains 前缀通配，Computer 实测 type=ALL 全表扫 | 台账类页面文本搜索随数据量线性变慢 | 加最小长度限制，或为高频搜索列建物化投影并建索引 | EXPLAIN 中文本筛选用上索引，或输入长度受限 |
| P3-04 | P3 | 可观测性 | index/views/health.py:16-26 | 代码 + 实测 | 就绪端点只执行 SELECT 1 判断数据库；Worker 停掉或队列积压时仍返回 200 | 部署探活看不出 Worker 挂了，任务堆积无人发现 | 端点增加 Worker 心跳与队列积压判定，失败时返回 503 | 停 Worker 后就绪返回 503 并给出原因 |
| P3-05 | P3 | 可观测性 | net/settings.py:462-486 | 代码 | LOGGING 只配 net 与 index，django 请求日志与直跑 run_task_worker 的 WARNING 落到 lastResort | 失败请求与告警没有统一落点，排查靠翻控制台 | 增加 django logger 与统一处理器 | 失败请求与告警走同一目标 |
| P3-06 | P3 | 测试质量 | tests/dashboard、tests/frontend | 实测 | 失败路径断言占 15.2%，dashboard 与 frontend 目录为 0；75 个文件用 patch 但只有 92 条 mock 断言 | 异常分支基本没有回归保护 | 补失败路径与断言 | 失败路径不低于 15%，mock 断言不少于 150 |
| P3-07 | P3 | 工程化 | ruff.toml:1-30 | 代码 + 文件 | ruff 只开 F 规则，刻意不引入复杂度与安全规则（注释写明了避免大范围重排的理由） | 长函数与可疑写法不会被拦 | 分批扩 E、B、SIM，先 per-file 豁免存量 | CI 规则可见且问题数下降 |
| P3-08 | P3 | 可维护性 | net/data_exchange/table_csv.py；net/inspections/schedules.py；index/common/table_query.py | 实测 | 3 个模块体积偏大，各自承担多种职责 | 改动面大、review 成本高 | 按职责拆分 | 单文件不超过 15 KB |
| P3-09 | P3 | 架构 | net/data_exchange/table_csv.py:99；net/inspections/schedules.py:45 | 代码 | 底层包反向 import 上层 index.common（函数内 import 规避循环，但依赖方向没变） | 分层被打破，改动 index 会波及 net | 把共享函数下移到 net.common 或由调用方注入 | net 包不再 import index |
| P3-10 | P3 | 工程化 | deploy/linux/systemd/ | 代码 | 仓库同时存在旧版独立 unit 与安装器生成的 deploy.service，日志去向也不一致 | 照旧文件部署会得到不同行为 | 删除旧 unit 或明确标注为示例 | 仓库只有一种服务定义 |
| P3-11 | P3 | 可维护性 | 仓库根 | 实测 | 无 LICENSE，对外分发时许可不明 | 使用者无法判断授权 | 补 LICENSE 并在 README 引用 | git ls-files 命中 LICENSE |
| P3-12 | P3 | 工程化 | 仓库根 | 实测 | 根目录残留 7 份历史测试日志（full-suite.log、ta*.log、test-run-*.log）与一个旧临时目录 tmplgnrcasu；测试运行期间还会在项目根创建 tmp 随机目录（本轮观察到内含导出密钥的 tmpo2lf61f7，正常退出会清理） | 工作区噪声大，密钥副本落在工作区容易被误提交 | 删除历史日志与旧目录；临时目录固定到系统 temp 并在 finally 清理；.gitignore 增加测试产物模式 | 跑任何子集后根目录无新增目录与日志 |

## 三、分维度分析

### 3.1 功能性（4/5）

- 资产台账、模板与采集、巡检任务与 Worker、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 问答、REST v1、CSV/XLSX 导入导出均有实现与页面入口。
- 边界显式：PC 上传 16MB 且无 Content-Length 时截断读取；导入限制 2MB、5000 行、64 列；XLSX 解压总量 20MB；XML 拒绝 DOCTYPE 与 ENTITY。
- 本轮修复：「配置 API」填非法 AI 地址由 500 改为 400 并给出原因；服务配置入口与配置 API 共用同一校验。
- 本轮实测：2265 个 Python 用例通过（skip 12），JS 测试 171 + 74 通过，Playwright 17 通过。
- 不足：真实设备、AD、AI 端点未联调。

### 3.2 代码质量（4/5）

- ruff 全绿；命名、注释、分层一致，注释解释「为什么」。
- 修复过程中新增的适配层（导出 join 推导、状态批量锁、分批恢复）都带注释说明取舍，没有为了省事写特例。
- 仍存在：3 个偏大模块（P3-08）、net 反向 import index（P3-09）、ruff 只开 F（P3-07）。

### 3.3 测试（3/5）

- 2265 个 Python 用例、245 个 JS 用例、17 个浏览器用例，全部通过。
- 覆盖率门禁已进 CI：coverage run 加 7 个关键模块的行覆盖下限（worker 70、queue 70、alerts 75、exports 30、upload_api 90、xml_safe 90、task_payload 70），阈值取自各测试包的实测下界。
- 新增针对性用例：上传端点、XML 安全、任务载荷、敏感路由权限、文档引用、环境变量覆盖、健康检查、HTTPS 加固、任务明细查询形态、告警服务。
- 仍存在的缺口：失败路径断言 15.2%（P3-06）；dashboard 与 frontend 目录的失败路径为 0；覆盖率门禁只覆盖 7 个模块，其余模块无下限。

### 3.4 安全（4/5）

已核实良好的部分

- 鉴权默认拒绝：AccessMiddleware 只放行白名单，其余非管理员 403；/api/ 前缀由各视图自带装饰器，DRF 默认只读。
- 凭据：Fernet 加密、缺失或非法一律抛 ImproperlyConfigured，无明文降级；审计只记字段名并过滤 password/token。
- 密钥导出：目录 0700、文件 0600，且对已存在的旧文件显式 chmod（本轮修复）。
- 登录限速：优先用共享缓存（与 AI 配额同一个 Redis），不可用时回落进程内缓存，多进程部署下计数不再按进程倍增。
- AI 出口：保存时只收 http/https，客户端禁止跟随重定向；两个写入口现在共用同一校验。
- 输出与传输：全仓无 safe 过滤器；CSV 公式前缀已转义；导出文件名走百分号编码；CSP、X-Frame-Options、Referrer-Policy、nosniff 实测下发。
- 依赖：paramiko 升到 5.1.0，此前的 GHSA-r374-rxx8-8654 不再命中。
- 部署：库账号不再用 ALL PRIVILEGES，host 改为可配置参数，默认 % 时打印告警；DROP 保留有明确理由（迁移里有 DeleteModel 与原生 DROP TABLE）。

有意保留的取舍

- CSP 允许 unsafe-inline 与 unsafe-eval：Vue 用完整版编译器（new Function），模板里有内联脚本。外域脚本与数据外发已被 default-src 与 connect-src 挡住，这条取舍写进了 settings.py 注释与 docs/security-followups.md。
- AI 网关允许私网地址：这是内网系统的主用法，拒绝私网等于挡掉正常部署。

### 3.5 性能（4/5）

本轮修复后已确认良好

- 巡检记录页候选值按分支 UNION 一次取回；任务表补了 (-created_at, -id) 与 (task, target_id) 索引（迁移 0093）。
- 任务明细改回 SQL 分页（Paginator 直接接收 queryset），不再把整任务结果集物化。
- 认领只锁选中行（支持 skip_locked），过期任务恢复按每批 20 条各自提交。
- 告警写入改为一次锁住目标全部状态行、bulk_update 落库，维护窗口判定改为带索引的单次存在性查询。
- 导出统一按字段推导 select_related，门禁记录导出不再逐行回查。
- AI 关键词检索加了 SQL 侧计数与 LIMIT，不再 fetchall 全部文档。
- 关联筛选改按主键子查询去重，不再对含 JSON 的整行 distinct()。

仍存在的问题

- P3-01 Worker 目标全量入内存且提交 O(n²)；P3-02 拓扑快照无缓存；P3-03 文本筛选仍 icontains。

### 3.6 可维护性与文档（4/5）

- README 与 docs 结构清晰，changelog 记到根因与迁移号；安全待办台账保持维护，本轮又收口了三条。
- 死链已清（README、architecture、architecture-rest-vue、ai-assistant 四处），架构文档的应用清单改成「13 个项目应用分三层」，并新增 tests/system/test_doc_references.py 做链接守护。
- README 的前端测试命令拆成 .js 与 .mjs 两条，和 CI 一致。
- 仍缺：LICENSE（P3-11）；3 个模块偏大（P3-08）；根目录历史日志（P3-12）。

### 3.7 工程化（4/5）

- CI：Python 3.12 与 3.14 矩阵，MariaDB 12 服务，lint、check、迁移漂移、覆盖率（含每模块下限）、两批 JS、语法检查、Playwright，外加 Windows 作业跑 tests/agents 下的 PowerShell 用例。
- 版本控制规范：main 分支、中文提交摘要、tag 与 VERSION 对应（当前 2.51）。
- 问题：P3-07 ruff 只开 F；P3-10 两套 systemd 定义；无依赖审计（pip-audit）与发布流水线。

## 四、改进路线图

### 立即（本周）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 1 | P3-11 | 补 LICENSE 并在 README 引用 | git ls-files 命中 LICENSE |
| 2 | P3-12 | 删除根目录历史日志与遗留 tmp 目录，补 .gitignore | 根目录只剩项目文件 |
| 3 | P3-04 | 就绪端点加 Worker 心跳与队列积压判定 | 停 Worker 后返回 503 |

### 短期（1 个月）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 4 | P3-01 | Worker 目标分批迭代，提交改 deque | 1000 目标任务内存不随目标数线性增长 |
| 5 | P3-02 | 拓扑快照加短缓存，首屏只内联骨架 | 连续两次构建第二次不产生 SQL |
| 6 | P3-06 | 补失败路径断言 | 失败路径不低于 15%，mock 断言不少于 150 |
| 7 | P3-05 | 增加 django logger | 失败请求与告警统一落点 |

### 中期（1 季度）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 8 | P3-03 | 文本筛选加最小长度或物化列 | EXPLAIN 用上索引或输入受限 |
| 9 | P3-08 | 拆分 3 个偏大模块 | 单文件不超过 15 KB |
| 10 | P3-09 | 共享函数下移，去掉 net 反向依赖 | net 包不再 import index |
| 11 | P3-07 | 分批扩 ruff 规则 | CI 规则可见且问题数下降 |
| 12 | P3-10 | 收敛 systemd 定义 | 仓库只有一种服务定义 |

## 五、附录

### 5.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| git diff --stat e3bb40e..HEAD | 55 文件，+2296 / -218 |
| ruff check . | All checks passed |
| manage.py check | 2 条已知 warning（mysql.W003、models.W036） |
| manage.py check --deploy | 4 条 HTTPS 默认关闭 warning，与文档一致 |
| manage.py makemigrations --check --dry-run | No changes detected |
| manage.py test | Ran 2265 tests / OK / skipped=12（744 秒） |
| node --test tests/frontend（js） | 171 通过 |
| node --test tests/frontend（mjs） | 74 通过 |
| node --test tests/browser | 17 通过 |
| git ls-files 计数 | 979 个受控文件 |
| pip 依赖 | paramiko 5.1.0（requirements.lock.txt） |

### 5.2 未能覆盖的范围

1. 性能只有空库 EXPLAIN 与 SQL 计数，未做并发压测；基数相关的计划选择不具代表性。
2. 真实设备、AD、AI 端点未联调。
3. .env 实际内容被安全规则拦截，未核验密钥强度。
4. 依赖 CVE 未做 SBOM 级全量核验。
5. 覆盖率门禁在 CI 生效，本机未复跑全量覆盖率数值。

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

    # 就绪端点（需数据库可用）
    curl -i http://127.0.0.1:8000/healthz/
