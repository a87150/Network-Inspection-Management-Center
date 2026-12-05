# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-05（修复后复检版） ｜ 版本 2.50 ｜ 基线：e949704 及本轮修复提交 ｜ 方式：只读审查 + 实跑

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：MariaDB（生产与 CI 同构）· PostgreSQL · SQLite（演示）
- 队列：自研 Worker + 租约（非 Celery）；可选 Redis 承载页面缓存与 AI 配额
- 前端：原生 ES module + Vue 完整版（含模板编译器）+ Bootstrap；node:test 与 Playwright 覆盖交互
- 部署：waitress 单进程 4 线程 + 独立 Worker 进程，Windows/Linux 安装脚本，systemd 单元

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 968 |
| Python | 672 文件 / 82,079 行（其中测试 257 文件） |
| JavaScript | 106 文件 / 15,603 行 |
| 模板与样式 | 103 个 HTML / 9 个 CSS |
| 数据库迁移 | 96 个（最新 0094） |
| 自定义 Django app | 14 个 |
| docs 文档 | 13 篇 |

目录结构（深度 3，只列主干）

    net/                  项目配置、模型、基础设施、Worker
      settings.py         全部配置与安全开关
      models/             资产、任务、告警、凭据等领域模型
      inspections/        queue.py（认领/租约）、worker.py、executor.py
      infrastructure/     SSH 采集、凭据加密、页面缓存、XML 安全
      devices/            各类设备采集实现
      data_exchange/      CSV/XLSX 导入导出
      management/commands 运维命令（密钥导出、迁移辅助等）
    index/                外壳与共享层
      common/             access.py 鉴权、table_* 表格、exports、audit
      api/                DRF viewsets、权限、统一异常
      templates/          基础模板与导航
    assets/ network/ server/ pc/ weakcurrent/    四类资产 + 网络、弱电页面
    domain/ people/ alerts/ topology/ inspections/ ai_assistant/ config/   业务 app
    static/app/           js 与 vue 页面脚本
    tests/                19 个子目录，含 api、security、browser、system
    deploy/               Windows/Linux 安装、systemd、探活
    docs/                 架构、数据模型、AI、变更记录等 13 篇

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥（PC 日志、设备备份、域操作），支持 _FILE 与 keyring；AI Key 加密存库，前端只回 has_api_key。
- 配置：根 .env 或 NET_ENV_FILE，60 余项；启动期拒绝弱 DJANGO_SECRET_KEY，生产缺少主密钥直接报错。
- CI：MariaDB 12 服务，依次跑 ruff、check、迁移漂移、全量测试、两批 JS 测试、语法检查、Playwright。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能面完整、无遗留 TODO，本轮 2171 个用例全绿；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | 分层与命名一致，ruff 全绿；仍有 3 个超大模块与 82 个超 60 行的函数 |
| 3 测试 | 3/5 | 用例数量与实库覆盖到位，锁重试用例已在 MySQL/PG 上真跑；但无覆盖率门禁，失败路径仅 15.2% |
| 4 安全 | 3/5 | 鉴权默认拒绝、审计、CSP、Fernet 无明文降级；AI 地址校验两个入口不一致，库账号权限偏宽 |
| 5 性能 | 3/5 | 记录页 15 条 SQL 与任务表缺索引已修；任务明细内存分页、认领锁范围、导出缺 join 仍在 |
| 6 可维护性/文档 | 3/5 | README 与 docs 结构清晰，安全待办台账已恢复；仍有 4 处死链、架构文档 app 清单过期、无 LICENSE |
| 7 工程化 | 4/5 | CI 覆盖完整、提交与 tag 规范；缺 3.12 矩阵、覆盖率门禁、依赖审计与发布流水线 |

综合：3.4 / 5。核心链路健康，无 P0；剩余风险集中在 AI 出口校验的两处不一致、两条任务侧 P1 性能问题，以及一批文档与工程欠账。

### 1.6 最紧急的 5 件事

1. P2-01 在「配置 API」填非法地址返回 500，前端只显示「保存失败，请稍后重试」。
2. P2-02 同一张表两个写入口，只有一条做了地址校验，另一条可存入 ftp:// 并激活。
3. P1-02 认领事务锁住全部过期任务及其全部目标行，锁范围随目标数放大。
4. P1-01 任务明细把整任务结果集读进内存后再分页。
5. P2-07 应用库账号虽已去掉 ALL PRIVILEGES，但仍含 DROP 且 host 为 %。

### 1.7 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务，仅有测试桩与静态证据 |
| 压测与长稳 | 性能 | 只有空库 EXPLAIN 与 SQL 计数，未做并发压测 |
| .env 实际内容 | 安全 | 读取被规则拦截，只确认未被 git 跟踪 |
| 依赖 CVE 全量 | 安全 | 仅对 30 个直接依赖做 OSV 查询，未做 SBOM 级核验 |

## 二、问题清单（当前存在，共 35 条）

编号沿用前几轮报告，已修复的条目不再列出。

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P1-01 | P1 | 性能 | inspections/analysis_summary.py:342-383 | 代码 + 实测 | analysis_problem_list 把任务全部记录 select_related 后物化成 dict 列表，再交给 apply_table_filters 做 Python 侧过滤、排序、分页；同文件 188 行对 queryset 走 SQL 分页 | 一次请求把任务全部记录（含 summary 与 report_metrics 文本）读进内存，内存随任务规模线性增长 | 改回 queryset + SQL 分页，asset 与 issue 列用 annotate 投影 | 该视图 SQL 行数不随任务记录数变化，EXPLAIN 带 LIMIT |
| P1-02 | P1 | 性能/并发 | net/inspections/queue.py:479-500,542-551 | 代码 | 认领事务里先 _recover_expired_locked 全量 select_for_update 扫描过期任务，再逐任务锁其全部目标行，之后才认领，全在同一事务 | 5000 目标的过期任务一次性持有 5000 行锁；过期任务越多认领越慢且串行 | 恢复拆成独立短事务并分批（每批 20），认领只锁选中行（skip_locked） | 认领单事务锁定行数小于批次上限，P99 不随过期任务数线性增长 |
| P2-01 | P2 | 功能性/接口 | ai_assistant/views.py:511-521 | 代码 + 实测（clean_base_url 抛错） | settings_save 直接调用 save_settings，clean_base_url 抛出的 ValueError 没人接 | 在「配置 API」填非 http/https 地址返回 500，页面只显示「保存失败，请稍后重试」 | 捕获 ValueError 转 400 并回字段错误，补一条用例 | 提交 ftp:// 返回 400 且页面显示具体原因 |
| P2-02 | P2 | 安全 | ai_assistant/views.py:390 | 代码 | provider_save 仍用 strip() 直接写 base_url，未调用 clean_base_url | 同一张 AiProvider 表两个写入口只有一条校验，可经「服务配置」存入 ftp:// 并激活 | provider_save 同样调用 clean_base_url，两个入口共用同一校验 | 通过 providers/save 提交 ftp:// 被拒且不落库 |
| P2-03 | P2 | 性能 | index/common/exports.py:89-93；net/data_exchange/table_csv.py:14-22 | 代码 | access_records 导出返回 AccessRecord.objects.all() 未 select_related，而导出列是 source__name，逐行按 __ 链回查 | 门禁记录可达百万级，导出 SQL 条数等于 1 加行数，流式响应被拖成分钟级 | 导出来源统一 select_related，join 清单由 definition.fields 推导 | 导出 1000 行时 SQL 条数恒为 2 |
| P2-04 | P2 | 性能/并发 | net/alerts/service.py:293-323,350,461-469 | 代码 | 告警写入在 select_for_update 事务内逐条查询并 state.save()；_in_maintenance 在锁内全表扫维护窗口，且每个目标每类事件各调一次 | 单目标锁持有时间等于发现项数乘以往返；4 个 Worker 线程共用热点行 | 改 bulk_create(update_conflicts) 与 bulk_update，维护窗口集合入口算一次下传 | 单目标处理的 SQL 与发现项数解耦（不超过 3 条），维护窗口单次目标最多查 1 次 |
| P2-05 | P2 | 性能 | ai_assistant/retrieval.py:112-139,196-198 | 代码 | 关键词检索 LIKE 全表无 LIMIT 且 fetchall 全部文档逐行子串扫描；fuse 对每行重新 _tokenize(question) | 中文 2-gram 几乎命中全部知识文档，单次提问成本是文档数乘词数 | SQL 加 LIMIT 并粗排，_tokenize 算一次传参，hybrid 下关键词路降为兜底 | SQL 带 LIMIT，fuse 中 _tokenize 仅调用 1 次 |
| P2-06 | P2 | 性能 | index/common/table_query.py:155-170 | 实测（EXPLAIN） | 文本字段用 icontains 前缀通配无法走索引（Computer 实测 type=ALL）；related 筛选用 distinct() 对含 JSON 列的整行去重，filter_delivery_outcome 出现 Using temporary | 告警与巡检列表每翻一页建一次临时表，文本搜索全表扫 | related 改 filter(id__in=Subquery(...))，文本搜索加最小长度或改用物化投影列 | EXPLAIN 不再出现 Using temporary，物化排序列可走索引 |
| P2-07 | P2 | 安全 | deploy/setup.py:43-45 | 代码 | 建库脚本已去掉 ALL PRIVILEGES，但仍授予 DROP，host 仍是 % | Web 被攻破后仍可删表，且可从任意主机直连，绕过反向代理与审计 | 收敛 host 到明确网段，DROP 只在迁移账号上保留 | SHOW GRANTS 不含 % 与多余 DROP |
| P2-08 | P2 | 安全/依赖 | requirements.lock.txt:30 | 命令输出（OSV querybatch 实测） | paramiko==4.0.0 命中 GHSA-r374-rxx8-8654 与 CVE-2026-44405（rsakey.py 接受 SHA-1 签名），修复版本 5.0.0；其余 29 个直接依赖未命中 | 与「SSH 主机指纹不符永远拒绝」的承诺方向相反，利用需相邻网段且复杂度高 | 升级 paramiko 到 5.x 并重生成 lock，先确认 netmiko 的版本约束 | 同一查询 0 条 paramiko 命中，SSH 用例与一台真实设备备份通过 |
| P2-09 | P2 | 测试 | .github/workflows/tests.yml | 代码 | CI 只跑测试不统计覆盖率，关键模块（worker、queue、alerts、exports）的行覆盖无基线 | 回归只能靠用例恰好覆盖，重构时没有安全网 | 引入 coverage，产出报告并对关键模块设阈值 | CI 有覆盖率报告且阈值生效 |
| P2-10 | P2 | 测试 | net/devices/pc/upload_api.py；net/infrastructure/xml_safe.py；inspections/task_payload.py | 代码 | 三个模块没有直接测试引用，只靠间接路径覆盖 | 上传鉴权、XML 炸弹防护、任务载荷校验被改坏时测试不会红 | 各补一组针对性用例 | 三者行覆盖不低于 70%，删掉校验即变红 |
| P2-11 | P2 | 测试 | tests/api；index/urls.py | 代码 | reset-token、access-report、api/ai/retrieve_test 三条敏感路由没有权限与 CSRF 用例 | 鉴权装饰器被误删时无人发现 | 每条补匿名、读者、管理员三档断言 | 三条路由各有 401/403 与 CSRF 断言 |
| P2-12 | P2 | 可维护性 | README.md:258 | 代码 | README 把 .js 与 .mjs 放同一次 node --test，CI 已拆成两步（CI 注释说明混跑会提前退出） | 照 README 执行时 .mjs 那批实际没跑到 | 按 CI 改成两条命令 | 照 README 执行，两批测试都有输出且退出码 0 |
| P2-13 | P2 | 可维护性 | README.md:196；docs/architecture.md:123；docs/architecture-rest-vue.md:49,93；docs/ai-assistant.md:5 | 代码 + 路径实测 | 4 处引用已不存在的路径：ipam/（README 与 architecture-rest-vue）、tools/（architecture）、ai-assistant-design.md、topology-preview.png | 新人按文档找目录会扑空，文档可信度受损 | 删除或补回对应内容，并把相对链接检查加进 CI | 4 处修正，CI 的相对链接检查通过 |
| P2-14 | P2 | 可维护性 | docs/architecture.md:86 | 代码 + 实测 | 文档称「本项目保留两个 Django 应用」，而 INSTALLED_APPS 有 14 个自定义 app | 架构说明与代码结构对不上，误导分层判断 | 区分项目包与服务层、视图层 app 后重写该段 | 文档 app 集合与 INSTALLED_APPS 一致 |
| P2-15 | P2 | 工程化 | net/settings.py:27；.env.example；tests/system/test_env_example_coverage.py:10 | 代码 + 实测 | 覆盖测试只匹配 os.getenv，NET_PUBLIC_BASE_URL 用 os.environ.get 读取且不在 .env.example 中 | 新增配置项可能既没文档也不被测出 | 抽共享提取器，两处读取风格归一，补齐 .env.example | 可见变量不少于 57 且 missing 为空，删掉某项后测试变红 |
| P2-16 | P2 | 工程化 | .github/workflows/tests.yml:43 | 代码 | CI 只测 Python 3.14，README 承诺 3.12 及以上 | 用户按 README 用 3.12 部署时无 CI 保障 | 加 3.12 与 3.14 双版本矩阵 | 两个版本都跑通 |
| P2-17 | P2 | 测试 | tests/agents/*.ps1（7 个） | 代码 | 7 个 PowerShell 脚本没有任何执行入口，CI 与 unittest 都不收集 | 这批用例长期失效却看起来在 | 加 Windows job 逐个执行，或删除 | CI 出现脚本名与通过计数，或目录消失 |
| P3-01 | P3 | 安全 | net/management/commands/credential_keys.py:118-124 | 代码 | os.open 的 0o600 只在创建文件时生效，覆盖已存在的 0644 密钥不会收紧；_restrict 只作用于目录 | 升级前导出的旧密钥文件仍对同机其他账号可读 | 写入后显式 os.chmod(path, 0o600) | 预置 0644 文件后重新导出，权限变为 0600 |
| P3-02 | P3 | 性能 | net/inspections/worker.py:225-230,280-296 | 代码 | Worker 一次性 list 全部目标（含 target_snapshot JSON），submit_available 用 pop(0) 构成 O(n²) | 大任务的内存与耗时随目标数放大 | 目标分批迭代加小缓冲池 | 1000 目标任务内存不随目标数线性增长，提交耗时近似线性 |
| P3-03 | P3 | 性能 | topology/operations.py:167-187；static/app/js/operations-overview/app.js:923 | 实测 | build_operations_snapshot 实测 18 条 SQL、42 KB、0.395 秒，其中 3 条是全资产表扫描带相关子查询；首屏内联整份快照，客户端每 30 秒重取，服务端无缓存 | 总览页按节点数线性变重，多标签页时数据库压力叠加 | 首屏只内联轻量骨架，快照加 10 到 30 秒缓存（键含 schema_version），合并 3 次扫描 | 500 节点下 HTML 小于 50 KB，连续两次构建第二次不产生 SQL |
| P3-04 | P3 | 性能 | inspections/tasks.py:880-888 | 代码 | 任务详情为判断人工介入，用 any() 拉全量失败目标的 result_snapshot | 单个详情请求可能反序列化大量 JSON | 改 exists() 加 JSON 路径过滤 | 该判断只产生 1 条带 LIMIT 的 SQL |
| P3-05 | P3 | 安全 | index/common/login_throttle.py:12 | 代码 + 文档 | 登录失败计数用默认 LocMemCache，当前单进程 4 线程下有效 | 改多进程部署后上限按进程倍增，锁定也会漏 | 迁到共享 cache，或在部署文档硬性声明单进程 | 多进程下计数仍统一 |
| P3-06 | P3 | 安全 | net/settings.py:380-397 | 代码 | HTTPS 加固（安全 Cookie、SSL 重定向、HSTS）默认全关 | 部署方漏开时全站明文 | 部署检查项与文档引导 | check 输出「走 HTTPS 却没开这几项」 |
| P3-07 | P3 | 安全 | net/settings.py:415-428 | 代码 | CSP 已启用但保留 unsafe-inline 与 unsafe-eval（Vue 完整版编译器与内联脚本） | 挡住外域脚本与数据外发，但 XSS 仍能在页内执行 | 模板去内联后收成 nonce，或写进部署说明 | 无内联可执行脚本，或文档明确该取舍 |
| P3-08 | P3 | 可观测性 | deploy/setup.py:221-241 | 代码 | 探活只请求 /login/ 与静态文件断言 200，全仓无 /healthz 与指标端点 | 停掉 Worker 或数据库不可用时探活仍然成功 | 增加就绪端点，覆盖 DB、Worker 心跳、队列积压 | 停 Worker 后就绪返回非 200 并说明原因 |
| P3-09 | P3 | 可观测性 | net/settings.py:429-453 | 代码 | LOGGING 只配 net 与 index，直跑 run_task_worker 时 WARNING 以上落到 lastResort | 失败请求与告警没有统一落点 | 增加 django logger 与统一处理器 | 失败请求与告警走同一目标 |
| P3-10 | P3 | 工程化 | 跑测期间的项目根 | 实测 | 跑测时在项目根创建 tmp 随机目录并写 .env，根目录还留着 3 份历史测试日志与 3 个缓存目录 | 工作区被污染，git status --ignored 噪声大 | 统一用 tempfile，历史产物纳入清理脚本 | 跑测后不再新增根目录条目 |
| P3-11 | P3 | 测试质量 | tests/dashboard、tests/frontend | 实测 | 失败路径断言占 15.2%，dashboard 与 frontend 目录为 0；75 个文件用 patch 但只有 92 条 mock 断言 | 异常分支基本没有回归保护 | 补失败路径与断言 | 失败路径不低于 15%，mock 断言不少于 150 |
| P3-12 | P3 | 工程化 | pyproject.toml 或 ruff 配置 | 代码 | ruff 只开 F 规则，没有复杂度与安全规则 | 长函数与可疑写法不会被拦 | 扩 E、B、SIM 等规则并处理存量 | CI 规则可见且问题数下降 |
| P3-13 | P3 | 可维护性 | net/data_exchange/table_csv.py；net/inspections/schedules.py；index/common/table_query.py | 实测 | 3 个模块体积偏大（各自承担多种职责） | 改动面大、review 成本高 | 按职责拆分成小模块 | 单文件不超过 15 KB |
| P3-14 | P3 | 架构 | net/data_exchange/table_csv.py:62；net/inspections/schedules.py:45 | 代码 | 底层包反向 import 上层 index.common | 分层被打破，循环依赖风险 | 把共享函数下移到 net.common 或由调用方注入 | net 包不再 import index |
| P3-15 | P3 | 工程化 | deploy/linux/systemd/*.service | 代码 | 仓库同时存在旧版独立 unit 与安装器生成的 deploy.service，日志去向也不一致 | 照旧文件部署会得到不同行为 | 删除旧 unit 或标注为示例 | 仓库只有一种服务定义 |
| P3-16 | P3 | 可维护性 | 仓库根 | 代码 | 无 LICENSE，对外分发时许可不明 | 使用者无法判断授权 | 补 LICENSE 并在 README 引用 | git ls-files 命中 LICENSE |

## 三、分维度分析

### 3.1 功能性（4/5）

- 资产台账、模板与采集、巡检任务与 Worker、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠通知、AI 问答、REST v1、CSV/XLSX 导入导出均有实现与页面入口。
- 边界显式：PC 上传 16MB 且无 Content-Length 时截断读取；导入限制 2MB、5000 行、64 列；XLSX 解压总量 20MB；XML 拒绝 DOCTYPE 与 ENTITY。
- 错误处理分类清晰：上传端点返回 400/401/413/415/503；审计写失败被吞但有 logger.exception。
- 本轮全量测试 2171 个用例通过（skip 12），JS 测试 171 + 74 通过，Playwright 17 通过。
- 不足：真实设备、AD、AI 端点未联调；P2-01 让「配置 API」的非法输入表现为 500。

### 3.2 代码质量（4/5）

- ruff 全绿；命名、注释、分层一致；中文注释解释「为什么」而不是「做了什么」。
- 仍有 82 个函数超过 60 行（最长 195），3 个模块体积偏大（P3-13）。
- 底层包反向依赖上层（P3-14）是分层里的真实裂缝。

### 3.3 测试（3/5）

- 2171 个 Python 用例、245 个 JS 用例、17 个浏览器用例；CI 用 MariaDB 12 跑，接近生产。
- 本轮修复后，写锁重试用例不再只在 SQLite 跑：is_transient_lock_error 覆盖 MySQL 1205/1213 与 PostgreSQL 40001/40P01，跳过数从 25 降到 12。
- 缺口：无覆盖率门禁（P2-09）；失败路径 15.2%（P3-11）；18 个源码模块无直接测试引用（P2-10 列了最关键的 3 个）；3 条敏感路由无权限用例（P2-11）；7 个 PowerShell 脚本从没跑过（P2-17）。

### 3.4 安全（3/5）

已核实良好的部分

- 鉴权默认拒绝：AccessMiddleware 只放行白名单，其余非管理员 403；/api/ 前缀由各视图自带装饰器，DRF 默认只读。
- 凭据：Fernet 加密、缺失或非法一律抛 ImproperlyConfigured，无明文降级；审计只记字段名并过滤 password/token。
- 输出安全：全仓无 safe 过滤器与 mark_safe；json_script 的尖括号仍被转义；CSV 公式前缀已转义；导出文件名走百分号编码。
- 传输与响应头：CSP、X-Frame-Options、Referrer-Policy、nosniff 均已实测下发（本轮 test client 验证）。
- 上传与命令执行：唯一 csrf_exempt 端点用 Bearer 加 hmac.compare_digest；唯一 subprocess 用列表参数加目标正则白名单。

仍存在的问题

- P2-02 两个写入口校验不一致；P2-01 非法输入返回 500。
- P2-07 库账号仍含 DROP 且 host 为 %。
- P2-08 paramiko 4.0.0 命中 SHA-1 相关 CVE。
- P3-01 密钥导出对已存在文件不收紧权限；P3-05 登录限速进程内；P3-06 HTTPS 默认关；P3-07 CSP 保留 unsafe-inline 与 unsafe-eval。
- 按设计保留：reader 可导出联系人（README 承诺读者可查询导出，匿名侧才做字段裁剪）。

### 3.5 性能（3/5）

本轮修复后已确认良好

- 巡检记录页的候选值改为按分支 UNION 一次取回，不再按字段乘分支逐条 DISTINCT。
- net_taskrun 增加 (-created_at, -id) 索引，net_tasktargetrun 增加 (task, target_id) 索引，迁移 0093 已随附。
- 列表统一分页，导出流式（iterator 1000），ZIP 用 SpooledTemporaryFile，压缩由 GZipMiddleware 承担。

仍存在的问题

- P1-01 任务明细内存分页；P1-02 认领锁范围过大。
- P2-03 门禁导出缺 join；P2-04 告警写入持锁做 N 次更新；P2-05 AI 关键词检索无 LIMIT；P2-06 文本筛选与 distinct。
- P3-02 Worker 目标全量入内存且提交 O(n²)；P3-03 拓扑快照无缓存；P3-04 任务详情拉全量失败快照。

### 3.6 可维护性与文档（3/5）

- README 结构清晰，docs 按读者分册，changelog 细到根因与迁移号；安全待办台账已恢复并写明完成标准。
- 问题：P2-12 README 前端测试命令过时；P2-13 四处死链；P2-14 架构文档 app 清单过期；P3-16 无 LICENSE；P3-13 模块偏大。

### 3.7 工程化（4/5）

- CI 链路完整：lint、check、迁移漂移、全量测试、两批 JS、语法检查、Playwright；permissions 只读，超时 30 分钟。
- 版本控制规范：main 分支、中文提交摘要、15 个 tag 与 VERSION 对应。
- 问题：P2-15 配置覆盖测试漏检；P2-16 只有 3.14；P3-10 跑测污染根目录；P3-15 两套服务定义；无依赖审计与发布流水线。

## 四、改进路线图

### 立即（本周）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 1 | P2-01 | settings_save 捕获 ValueError 转 400 | 提交 ftp:// 返回 400 并显示原因 |
| 2 | P2-02 | provider_save 接 clean_base_url | providers/save 提交 ftp:// 被拒 |
| 3 | P3-01 | 导出写完后 chmod 0600 | 覆盖旧 0644 文件后仍为 0600 |
| 4 | P2-07 | 收敛 host，DROP 只给迁移账号 | SHOW GRANTS 不含 % |

### 短期（1 个月）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 5 | P1-02 | 恢复分批短事务，认领用 skip_locked | 锁行数小于批次上限 |
| 6 | P1-01 | 改回 SQL 分页 | SQL 行数不随任务规模变化 |
| 7 | P2-03 | 导出统一 select_related | 1000 行导出恒 2 条 SQL |
| 8 | P2-09 | 引入 coverage 与阈值 | CI 有覆盖率报告 |
| 9 | P2-10 / P2-11 | 补 3 个模块与 3 条路由的用例 | 覆盖不低于 70%，鉴权被删即红 |
| 10 | P2-12 / P2-13 / P2-14 | 修 README 命令、死链与架构 app 清单 | 照抄命令通过，链接检查通过 |

### 中期（1 季度）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 11 | P2-04 / P2-05 / P2-06 | 告警批量写、检索加 LIMIT、筛选去 distinct | 热点 SQL 与发现项数脱钩，EXPLAIN 无临时表 |
| 12 | P3-02 / P3-03 / P3-04 | Worker 分批、快照缓存、详情 exists() | 内存不随目标数线性增长，连续构建无 SQL |
| 13 | P2-16 | CI 加 3.12 矩阵 | 双版本通过 |
| 14 | P2-17 | 给 PowerShell 测试加 windows job 或删除 | CI 可见通过计数 |
| 15 | P3-08 / P3-09 | 就绪端点与 django logger | 停 Worker 探活失败，日志统一落点 |
| 16 | P3-13 / P3-14 / P3-15 / P3-16 | 拆模块、去反向依赖、清理旧 unit、补 LICENSE | 单文件不超过 15 KB，net 不 import index |

## 五、附录

### 5.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| git diff --stat efb4d3c..HEAD | 67 文件，+1351 / -298 |
| ruff check . | All checks passed |
| manage.py check | 2 条已知 warning（mysql.W003、models.W036） |
| manage.py check --deploy | 4 条 HTTPS 默认关闭 warning，与文档一致 |
| manage.py makemigrations --check --dry-run | No changes detected |
| manage.py test | Ran 2171 tests / OK / skipped=12（712 秒） |
| node --test tests/frontend | 171 + 74 通过 |
| node --test tests/browser | 17 通过 |
| CSP 响应头实测 | /login/ 与 / 均返回 CSP、DENY、same-origin、nosniff |
| clean_base_url 单测探针 | ftp:// 与 file:// 抛 ValueError，http://127.0.0.1:6379 通过（按设计放行私网） |
| OSV querybatch | 30 个直接依赖命中 1 条 paramiko |
| git ls-files 计数 | 968 个受控文件 |

### 5.2 未能覆盖的范围

1. 性能只有空库 EXPLAIN 与 SQL 计数，未压测；基数相关的计划选择不具代表性。
2. 真实设备、AD、AI 端点未联调。
3. .env 实际内容被安全规则拦截，未核验密钥强度。
4. 依赖 CVE 仅覆盖 30 个直接依赖，「未命中」不等于确认安全。
5. 响应头为 test client 实测，未经过反向代理抓包。

### 5.3 复现步骤

    # 1) 非法 AI 地址保存（P2-01）
    #    页面：AI 问答 → 配置 API → 服务地址填 ftp://x → 保存
    #    期望 400，实际 500

    # 2) 服务配置绕过（P2-02）
    #    POST /api/ai/providers/save/  body 含 "base_url": "ftp://x"
    #    期望被拒，实际落库并可在切换后生效

    # 3) 迁移与测试
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run
    .venv/Scripts/python.exe manage.py test --verbosity 1
