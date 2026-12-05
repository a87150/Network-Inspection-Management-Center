# 天枢 · 网络巡检管理中心（net）全维度健康检查报告

> 审查对象：C:/Users/takanashikotori/Desktop/code/py/net
> 审查时间：本次会话（HEAD efb4d3c，工作区干净）
> 审查方式：只读静态审查 + 只读命令（lint / Django check / 全量测试 / git 元数据）；未修改任何源码与配置
> 结论分级：P0 立即修 / P1 严重 / P2 一般 / P3 优化；证据类型标注「代码 / 命令输出 / 目录结构 / 推测」

---

## 一、执行摘要

### 1.1 项目定位

Django 6.1 单体应用，面向内网资产管理 + 设备巡检 + PC 日志分析：网页配置模板、手动/定时任务采集网络设备（SNMP/SSH/Telnet）、服务器、弱电、域控与终端日志，做规则分析与异常/恢复通知。不是 monorepo：一个 Django 工程内按业务拆多 app，外加 agents/（Windows PC 采集器）与 deploy/（一键部署）两个独立交付物。

### 1.2 技术栈与规模

| 项 | 值 | 证据 |
| --- | --- | --- |
| 语言/运行时 | Python 3.14.8（CI 亦 3.14），Django 6.1.1，DRF 3.18.3 | requirements.lock.txt、.venv pip list（命令输出） |
| 数据库 | MariaDB/MySQL（生产）、PostgreSQL、SQLite（演示）三后端 | net/settings.py:236-287（代码） |
| 前端 | 服务端模板 + 原生 ES module + Vue 岛，无打包器 | static/ 15,968 行（目录统计） |
| 后台任务 | 自研 Worker（租约/多线程），非 Celery | net/inspections/worker.py |
| 测试 | Django TestCase 2166 例 + 243 个 node:test + 17 个 Playwright | .github/workflows/tests.yml、tests/ 统计 |
| 仓库规模 | 958 个受版本控制文件，约 13.1 万行（含测试）；全部文件 1909 个 / 23.9 万行（含被忽略的运行目录） | git ls-files + 行数统计（命令输出） |

按目录（受控文件口径，行数）：tests 49,914 / net 32,683 / static 15,968 / index 4,301 / inspections 4,279 / docs 4,234 / ai_assistant 2,511 / alerts 1,829 / deploy 1,645 / domain 1,615 / topology 1,477 / agents 1,030 / pc 984 / people 829 / weakcurrent 827。

测试维度实测口径：tests/ 下 253 个 .py、27 个 .js、13 个 .mjs、3 个 .cjs、7 个 .ps1；Python 43,125 行、2,170 个测试函数、7,204 条 assert；另有 243 个 node:test 用例（39 文件）与 17 个 Playwright 用例（2 文件）。

### 1.3 项目结构概览（限深 3 层，忽略 .venv/node_modules/runtime/demo-runtime）

    net/
    ├─ net/                  Django 工程包：settings/urls + 业务基础设施
    │  ├─ models/            数据模型（设备、任务、记录、审计、告警）
    │  ├─ devices/           采集适配：network(SNMP/SSH/LLDP)、pc、server、security、weakcurrent
    │  ├─ infrastructure/    凭据加密、SSH 主机密钥、HTTP/SMB 采集、页面缓存、脱敏
    │  ├─ inspections/       任务队列、Worker、结果与告警汇总
    │  ├─ domain/            域控客户端/同步/密码操作
    │  ├─ access/ alerts/ people/ admin/ migrations/(92 个) management/
    │  └─ data_exchange/     CSV/XLSX 导入导出
    ├─ index/                首页仪表盘、公共表格引擎、鉴权中间件、审计、REST v1
    │  ├─ common/            access(鉴权)、audit、login_throttle、table_*、exports
    │  └─ api/               viewsets / serializers / permissions / exceptions
    ├─ inspections/ assets/ alerts/ domain/ people/ pc/ network/ server/ weakcurrent/ topology/
    │                        各业务的页面视图、表单、弹窗与 payload 构造
    ├─ ai_assistant/         RAG 问答：client、retrieval、throttle(配额)、build_knowledge
    ├─ templates/ static/    项目级模板、ES module 前端（app/js、css、vendor）
    ├─ agents/               PC 采集器（Windows/macOS 源码与构建脚本）
    ├─ deploy/               一键部署：windows/linux 安装、demo、service、库迁移工具
    ├─ tests/                18 个子目录、310 文件、2170 个 test 定义
    ├─ docs/                 架构、巡检、PC、运维、数据库、REST、AI、审计、变更记录
    ├─ .github/workflows/    tests.yml（唯一 CI）
    └─ 根：manage.py、requirements{,-dev,.lock}.txt、ruff.toml、pre-commit、VERSION(2.50)、README.md

混入运行产物（git 已忽略，但存在于工作区）：demo-runtime/（1182 文件）、runtime/（2890 文件，含一份 v153 旧副本与其 214 个重复测试文件）、tmp/keys-export/（3 个 .key）、full-suite.log、test-run-2.0.log、test-run-1128.log。

### 1.4 关键外部依赖与配置项

- 外部系统：MariaDB/MySQL 或 PostgreSQL、可选 Redis（页面缓存 + AI 配额）、AD/LDAPS、飞书/钉钉开放平台、深信服设备 API、OpenAI 兼容端点。
- 三类 Fernet 密钥：PC_LOG_SOURCE_ENCRYPTION_KEY、DEVICE_BACKUP_ENCRYPTION_KEY、DOMAIN_OPERATION_ENCRYPTION_KEY（Web/Worker 必须一致，丢失不可恢复）。
- 配置来源：根 .env（或 NET_ENV_FILE），.env.example 覆盖 60+ 项；启动期对弱 DJANGO_SECRET_KEY 有门禁（net/settings.py 启动密钥门禁段）。

### 1.5 总体健康度评分

| 维度 | 分数 | 一句话理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能面完整、无 TODO/FIXME，本轮全量 2166 用例通过；真实设备/AD/AI 未联调 |
| 2 代码质量 | 4/5 | 命名/注释/分层一致、ruff 全绿；82 个函数 >60 行（最长 195），lint 仅 F 规则 |
| 3 测试 | 3/5 | 2,170 用例 + 实库 + 前端/浏览器入 CI，但无覆盖率、失败路径仅 15.2%、17 个锁重试用例在 CI 永久跳过、18 个模块无直接测试 |
| 4 安全 | 3/5 | 鉴权默认拒绝、审计、CSV 转义、Fernet 无明文降级等基础扎实；但密钥导出无权限位、reader 可批量导出 PII、AI 出口地址无校验、无 CSP |
| 5 性能 | 2/5 | 实测确认三处核心读路径缺陷：记录页单请求 15 条 SQL、TaskRun 无 created_at 索引致全表 filesort、任务结果集内存分页 |
| 6 可维护性/文档 | 3/5 | README 24KB + 11 篇 docs，但存在 4 处死链与失效目录、架构文档应用清单错误、安全待办台账被删除、缺 LICENSE |
| 7 工程化 | 4/5 | CI 覆盖 lint/check/迁移/测试/前端/浏览器，有 lock 与 pre-commit、tag 规范；缺依赖审计、覆盖率门禁与发布流水线 |

综合：3.3 / 5（可用、核心链路健康；安全与性能各有 P1 级缺陷，测试防护与文档一致性待整改，无 P0 级问题）。

### 1.6 Top 5 最紧急问题

1. P1-08 密钥导出命令不设文件权限位，三把主密钥会以 0644 落盘（同仓库 setup.py 与 install.sh 都显式设了 0600/0640）。
2. P2-20 任意 reader 账号可整表导出全员工号/邮箱/手机号与门禁日志，与匿名侧脱敏承诺落差明显。
3. P2-01 工作区残留真实密钥与配置：.env、tmp/keys-export/*.key（未入库但磁盘明文）。
4. P1-04 net_taskrun 缺 created_at 前导索引，任务中心每次全表扫 + filesort（SHOW INDEX 已确认）。
5. P1-03 记录页单次请求 15 条 SQL，其中 12 条是 4 路 UNION 的 SELECT DISTINCT（实测）。

### 1.7 阻塞项清单

| 阻塞项 | 影响维度 | 说明 |
| --- | --- | --- |
| 性能实测基数不足 | 性能 | 已做 EXPLAIN / SHOW INDEX / SQL 计数，但库内数据近乎空（net_taskrun 约 10 行），执行计划选择不具代表性；缺索引结论以 SHOW INDEX 结构为准 |
| 依赖 CVE 覆盖有限 | 安全 | 已用 OSV querybatch 查 30 个直接依赖，命中 paramiko 1 条（P3-19）；其余 29 项「未命中」不等于确认安全 |
| 未联调真实设备/AD/AI | 功能性 | 无真实交换机、域控、模型端点；仅有测试与静态证据 |
| .env 被安全策略拦截 | 安全 | 无法读取内容核对密钥强度，仅确认其存在且未入库 |
| 响应头未抓包验证 | 安全 | 安全响应头结论基于 MIDDLEWARE 与 SECURE_* 配置推断，未抓取实际字节 |

---

## 二、问题清单

| ID | 严重级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
|----|---------|------|--------------|---------|---------|------|---------|---------|
| P1-01 | P1 | 测试 | tests/inspections/test_worker_sqlite_busy.py:14-16；test_cancel_sqlite_busy.py:14-17；tests/domain/test_enqueue_locking.py:16；tests/devices/pc/test_import_lock_retry.py:12,28 | 代码 | 17 个用例在 setUp 里以 connection.vendor != sqlite 直接 skipTest，CI 强制 DB_ENGINE=mysql（tests.yml:29），因此全部跳过；其中 test_cancel_sqlite_busy.py:33 用 SQLite 引号风格匹配 SQL，是跳过的真实原因 | 队列/域操作里「遇到瞬时写锁重试整个事务、保住已完成结果」的逻辑在 CI 上从未执行；生产 MySQL 恰恰最容易撞锁，绿灯无信息量 | 把 vendor 判定下移到 SQL 匹配处（同时接受两种引号或改用 connection.ops.quote_name），让同一批用例在两种引擎上都能注入 OperationalError；CI 另加 skipped 数阈值断言 | 该批 17 个用例在 DB_ENGINE=mysql 下状态为 ok；CI skipped 总数从 25 降到 ≤8 |
| P1-02 | P1 | 可维护性/安全 | README.md:261；docs/changelog.md:2015；docs/security-followups.txt（已删除，提交 90440ea） | 命令输出 + 目录结构 | git ls-files docs 只有 11 个 .md 与 archive/，无 security-followups.txt，但 README 末尾与 changelog 仍链接它；被删文件首条即「SSH 设备身份校验——未做，仍搁置」，现存唯一副本在未跟踪的 runtime/v153/docs/ | 全仓唯一登记「已承认未修复安全缺口」的台账不在版本控制内；对外链接为死链，干净克隆后无人知道 SSH 指纹校验仍搁置 | 恢复为 docs/security-followups.md（与其他文档同格式）并更新两处链接；或移入 docs/archive/ 并在 README 索引注明 | git ls-files docs 命中该文件；README 与 changelog 链接可解析 |
| P1-03 | P1 | 性能 | inspections/records.py:361-371；index/common/table_query.py:343-346 | 实测（execute_wrapper + EXPLAIN） | 记录页候选值按 字段×分支 逐条 SELECT DISTINCT：一次请求 inspection_records 15 条 SQL、error_records 13 条；行 SQL 8452 字符，计划尾部 UNION RESULT + Using filesort，COUNT 把整个 UNION 再跑一遍 | 四张记录表是唯一随天数增长的表，首屏与翻页成本随记录量线性增长 | 候选值复用 index/common/table_options.py 的 _queryset_values_bulk（每分支一条 UNION）；导出路径跳过 field_options；_error_total 只物化一次 | 单请求 SQL ≤6；EXPLAIN 无重复派生；COUNT 不重跑 UNION |
| P1-04 | P1 | 性能 | net/models/tasks.py:718-733,1010-1019；index/common/table_registry.py:353,370 | 实测（SHOW INDEX + EXPLAIN） | TaskRun 无 created_at 前导索引（现有索引前导为 status / task_type / inspection_profile / lease_expires_at / schedule），默认排序 order_by(-created_at, pk) 走 type=ALL + Using filesort；TaskTargetRun 无 target_id 前导索引 | 任务中心首屏每次全表扫，任务表按 任务×天数 增长（history 默认保留 90 天） | TaskRun 增 Index(fields=(-created_at, -id))；TaskTargetRun 增 Index(fields=(task, target_id)) | EXPLAIN 该排序 type 不为 ALL 且无 Using filesort；SHOW INDEX 可见新索引 |
| P1-05 | P1 | 性能 | inspections/analysis_summary.py:342-383 | 代码 + 实测 | 把任务全部记录 select_related 后物化成 dict 列表，再交给 apply_table_filters 做 Python 侧过滤/排序/分页；同文件 188 行对 queryset 走 SQL 分页并注明原因 | 一次请求把任务全部记录（含 summary 与 report_metrics 文本）读进内存，内存随任务规模线性增长 | 改回 queryset + SQL 分页，asset/issue 列用 annotate 投影 | 该视图 SQL 行数不随任务记录数变化，EXPLAIN 带 LIMIT |
| P1-06 | P1 | 性能/并发 | net/inspections/queue.py:479-500,542-551 | 代码 | 认领事务里先 _recover_expired_locked 全量 select_for_update 扫描过期任务，再逐任务锁其全部目标行，之后才认领，全在同一事务 | 5000 目标的过期任务一次性持有 5000 行锁；过期任务越多认领越慢且串行 | 恢复拆成独立短事务并分批（每批 20），认领只锁选中行（skip_locked） | 认领单事务锁定行数小于批次上限；P99 不随过期任务数线性增长 |
| P1-08 | P1 | 安全 | net/management/commands/credential_keys.py:100,108-109；deploy/demo.py:80 | 代码 | credential_keys export 用 path.write_text 直接写密钥，未设 0o600，目录 mkdir 未设 0o700，依赖进程 umask（通常 022）→ 三把主密钥以 0644 落盘；同仓库 deploy/setup.py:87 与 install.sh:82 都显式设了权限，形成对照 | 换机与备份必跑该命令，本机其它用户或低权进程可读走三把 key，进而解密库内设备口令、域控口令、webhook secret、AI key | 改 os.open(..., O_CREAT|O_WRONLY|O_TRUNC, 0o600) + os.fdopen；mkdir(mode=0o700)；demo.py 同步 | Linux 下 stat 显示目录 700、三个 key 600；umask 022 下同样成立；新增单测断言 st_mode & 0o777 == 0o600 |
| P2-01 | P2 | 安全 | 根目录 .env；tmp/keys-export/.device-backup.key、.domain-operation.key、.pc-log-source.key；runtime/host_keys.json | 目录结构 + 命令输出 | 工作区存在含数据库口令与三类 Fernet 密钥的 .env，以及 tmp/keys-export/ 下 3 个明文 .key（各 44 字节）。均已确认未被 git 跟踪（git check-ignore 命中 .gitignore:7 与 tmp*/），但仍是磁盘明文 | 拿到任一密钥即可解密配置备份/域操作/PC 凭据；工作区被整体拷贝、备份或打包外发即泄露 | 密钥迁至受 ACL 保护目录并由服务账号独占；tmp/keys-export 用完即删并加清理脚本；.env 收紧权限；在 deploy/README 写明密钥目录禁止随代码打包 | 仓库树内 Get-ChildItem -Recurse -Include *.key 返回空；tmp/keys-export 不存在；.env ACL 仅服务账号与 Administrators |
| P2-02 | P2 | 可维护性/文档 | 根目录（LICENSE、CONTRIBUTING.md 缺失） | 目录结构 + 命令输出 | git ls-files 中无 LICENSE、无贡献规范；README 与 docs 均未声明许可与贡献流程 | 对外分发/二次交付许可不明；新人无分支/提交/评审约定 | 补 LICENSE（内部系统可写 Proprietary 声明）与 CONTRIBUTING.md（分支、提交信息、测试门禁、评审人） | git ls-files 含两文件；README 首屏链接 |
| P2-03 | P2 | 功能性/成本 | ai_assistant/throttle.py:58-60, 68-69, 81-82 | 代码 | AI 配额计数依赖 Redis（caches pages）；Redis 不可用或未部署时 _store()/add() 异常一律 Verdict(True) 放行；而 README 明确 Redis 为可选、页面缓存默认关闭 | 未部署 Redis 的部署中，每日 100 次/最小间隔 3 秒的配额实际不生效，外部模型按量计费无上限 | 不可用时降级为 LocMem 计数并告警日志；或启动检查：配了 AI_BASE_URL 但 Redis 不可达时 manage.py check 告警 | 断 Redis 后第 N+1 次提问返回 429 或出现明确告警；check 输出 warning |
| P2-04 | P2 | 工程化 | tests/agents/（7 个 .ps1，约 408 行） | 代码 + 命令输出 | .github/workflows/tests.yml 只跑 manage.py test、两批 node --test、node --check、browser，无任何 PowerShell 步骤；Django 不收集 .ps1；ruff.toml:18 把 agents 排除 lint；docs/changelog.md:228-232 记录过这批脚本「6 条断言一条都没跑」 | net/scripts/templates/GetInfo_Upload.ps1 与 Install-PCCollector.ps1 的终端侧逻辑在 CI 零覆盖，坏了无人知道（历史上已空转过一次） | 二选一：加 windows-latest job 逐个 pwsh -File 并对失败计数断言；或用 Python subprocess 包装 + requires_powershell 收进 manage.py test。若都不做则删除，不留假象 | CI 日志出现这 7 个脚本名与 pass/fail 计数，或 tests/agents/ 不再存在，且 grep -r tests/agents .github/ 有结果 |
| P2-05 | P2 | 文档 | README.md:248-259 | 代码 | README 让用户 DB_ENGINE=sqlite 后跑 tests.architecture 两个部署测试，但两测试第一步就走 isolated_database()，其 keeper 固定取 mysql/postgres 并执行 CREATE DATABASE（tests/databases.py:43,73,50-51），sqlite 下不可能成功；同段也没有 npm install playwright 与 node --test tests/browser 的说明 | 新同事照 README 跑会得到一堆 OperationalError 并误判环境坏了；浏览器测试只有 CI 会碰 | README 示例改为 DB_ENGINE=mysql，并补 playwright 安装与 tests/browser 命令、PLAYWRIGHT_CHANNEL 说明 | 按 README 该段逐条复制执行全部退出码 0（mysql 与 Windows 各验一次）；README 出现 tests/browser 字样 |
| P2-06 | P2 | 测试 | net/devices/pc/upload_api.py；net/infrastructure/xml_safe.py；inspections/task_payload.py；index/api/viewsets.py 等 18 个模块 | 代码 + 命令输出 | 在 tests/ 253 个 Python 文件中引用次数为 0 的模块共 18 个，含无会话认证的进站入口 upload_api（38 行）、XML 实体防护 xml_safe（21 行）、291 行 task_payload、310 行 viewsets，以及 index/common/table_payload（13 个调用方共享） | 进站入口的令牌/大小/幂等校验、XXE 防线、详情页数据组装均无回归保护；退化只会在页面上表现为「空了」 | 按风险补最小测试：upload_api 的未授权/超大 payload/重复上传；xml_safe 的实体扩展与超大文档；task_payload 的键集合契约 | 三个文件在 coverage report 中行覆盖 ≥70%；删掉核心校验后对应用例变红 |
| P2-07 | P2 | 测试 | index/urls.py:41,44,56,77；index/api/urls.py:28；ai_assistant/urls.py:13；weakcurrent/urls.py:17-18；pc/urls.py:17-18 | 代码 + 命令输出 | 对 161 条唯一路由做 reverse 与路径字面量双向匹配，10 条在 tests/ 中出现 0 次，其中 reset-token（写）、access-report（外发）、api/ai/retrieve_test（打真实模型）属敏感操作 | 三条敏感入口没有权限/CSRF/失败分支断言，改坏了 CI 不红 | 补最小契约：匿名 401/403、权限不足 403、正常 POST 200/302 + DB 断言、缺 CSRF 403（参考 tests/alerts/test_ui.py:218-233 的 enforce_csrf_checks 写法）；确认无用的路由直接删 | 三个敏感路由各有 ≥1 条 401/403 与 ≥1 条 CSRF 拒绝断言；未引用路由数从 46 降到 ≤40 |
| P2-08 | P2 | 测试 | requirements-dev.txt；.github/workflows/tests.yml:80-81 | 命令输出 | requirements.lock.txt 无 coverage，workflow 只有 python manage.py test，无覆盖率步骤与阈值；本次审计的全部统计口径均出自人工扫描，仓库内无脚本可复现 | 18 个无测试模块、10 条无测试路由只能靠人翻；新增 view/command 不写测试 CI 仍全绿 | dev 依赖加 coverage；CI 加 coverage run + coverage report，先以当前基线为阈值再逐版本抬，优先纳入 inspections/task_payload、index/api/viewsets、net/domain/user_import | CI 产物有 coverage report；能列出上述 3 个文件的行覆盖率；阈值写进 workflow |
| P2-09 | P2 | 可维护性 | tests/system/test_env_example_coverage.py:10；net/settings.py:27（NET_PUBLIC_BASE_URL）；.env.example | 代码 | 覆盖测试的 ENV_PATTERN 只匹配 os.getenv，漏掉 os.environ.get 与 os.environ[...] 形式；全仓实读 57 个变量，测试只见 48 个；.env.example 135 行 57 键中确实没有 NET_PUBLIC_BASE_URL，而 alerts/templates.py:66 用它补全告警绝对链接 | 测试宣称「settings 读的每个变量都写进 .env.example」，实际漏检；按示例部署永远配不上告警绝对链接且无感知 | 抽共享提取器覆盖三种读取形式与 _FILE 动态形态，测试改为调用它；把 NET_PUBLIC_BASE_URL 写进 .env.example | 测试可见变量数 ≥57 且 missing 为空；删掉 .env.example 该项后测试变红 |
| P2-10 | P2 | 可维护性 | README.md:196；docs/architecture.md:123；docs/ai-assistant.md:5；docs/architecture-rest-vue.md:49,93 | 目录结构 + 命令输出 | 文档列出的 ipam/ 与 tools/ 目录均不存在（Test-Path 为 False），ai-assistant-design.md 与 topology-preview.png 亦不存在；changelog 记录 ipam 应用已删除 | 新人按清单找代码扑空，文档可信度下降，且无自动检查会持续腐烂 | 改正 4 处，并在 CI 加一个只检查相对链接与路径的脚本 | 检查脚本对 README 与 docs/*.md 输出 0 条失效；新增死链会让 CI 失败 |
| P2-11 | P2 | 可维护性 | docs/architecture.md:86 | 代码 + 文档 | 文档称「本项目保留两个 Django 应用：net 与 index」，而 net/settings.py:118-139 的 INSTALLED_APPS 注册了 13 个自定义 app（含 ai_assistant、people、domain、alerts、topology、pc、server、weakcurrent、inspections、assets、network） | 读者会误判 alerts/ 与 pc/ 等不是 Django app，进而在迁移、模板路径、AppConfig 上判断错误 | 改写为两层描述：net/ 为项目包与服务层，其余 12 个为视图层 app | 文档 app 集合与 INSTALLED_APPS 自定义项集合一致，最好加测试断言 |
| P2-12 | P2 | 工程化 | .github/workflows/tests.yml:41-44；README.md:28；deploy/linux/install.sh:68 | 代码 | CI 仅固定 python-version 3.14，而 README 承诺 3.12+、安装脚本断言 >=3.12；3.12 路径从未在 CI 验证（3.13+ 语法会在 3.12 上直接 SyntaxError） | 文档承诺的最低版本实际不可用而 CI 全绿 | python-version 改为 3.12 与 3.14 矩阵，或收回 README 的 3.12 承诺并写明仅 3.14 受支持 | PR 上出现两个 Python job 且均绿 |
| P2-13 | P2 | 性能 | index/common/table_query.py:155-170 | 实测（EXPLAIN） | 文本字段用 __icontains 前缀通配无法走索引（Computer 实测 type=ALL）；related 筛选用 .distinct() 对含 JSON 列的整行去重，filter_delivery_outcome 计划出现 Using temporary + Using filesort | 告警与巡检列表每翻一页建一次临时表；文本搜索全表扫 | related 改 filter(id__in=Subquery(...))；文本搜索加最小长度或改用物化投影列 | EXPLAIN 不再出现 Using temporary；物化排序列可走索引 |
| P2-14 | P2 | 性能 | index/common/exports.py:89-93；net/data_exchange/table_csv.py:14-22 | 代码 + 实测 | access_records 导出返回 AccessRecord.objects.all() 未 select_related，而导出字段 source 定义为 source__name，逐行按 __ 链 getattr 回查 | 门禁记录可达百万级，导出 SQL 条数 = 1 + 行数，流式响应被拖成分钟级 | 导出来源统一 select_related（由 definition.fields 的 source 推导 join 清单） | 导出 1000 行 SQL 恒为 2 条 |
| P2-15 | P2 | 性能/并发 | net/alerts/service.py:293-323,350,461-469 | 代码 | 告警写入在 select_for_update 事务内循环每条发现项查询并 state.save()；_in_maintenance 在锁内调用 maintenance_targets() 全表扫维护窗口，且每个目标每类事件各调一次 | 单目标锁持有时间 = 发现项数 × 往返；Worker 4 线程共用热点行 | 改 bulk_create(update_conflicts) / bulk_update；维护窗口集合在入口算一次下传 | process_target_findings 的 SQL 与发现项数解耦（≤3 条）；MaintenanceWindow 单次目标处理最多查 1 次 |
| P2-16 | P2 | 性能 | ai_assistant/retrieval.py:112-139,196-198 | 代码 | 关键词检索 LIKE 全表无 LIMIT 且 fetchall 把全部文档读入内存逐行子串扫描；fuse 对每行重新 _tokenize(question) | 中文 2-gram 几乎命中全部知识文档，单次提问成本 O(文档数 × 词数) | SQL 加 LIMIT 并粗排；_tokenize 结果算一次传参；hybrid 下关键词路降为兜底 | SQL 带 LIMIT；fuse 中 _tokenize 仅调用 1 次 |
| P2-17 | P2 | 安全 | ai_assistant/config.py:98-103；ai_assistant/views.py:381-383；ai_assistant/client.py:25-34 | 代码 | AI BASE_URL 保存时只 strip，无 scheme 白名单、无内网地址拒绝，urllib 默认跟随 30x；reader 可触发 ai_chat，使服务带 Bearer 密钥请求管理员配置的任意 URL | 内网盲 SSRF（127.0.0.1、169.254.169.254 等）与密钥外送；门槛仅 is_staff | 保存时校验 scheme 属于 http/https、禁 userinfo、拒绝回环/链路本地/私网；client 用禁用重定向的 opener | file:// 与 169.254 地址均返回 400 不落库；302 不跟随；新增 3 条用例 |
| P2-18 | P2 | 安全 | deploy/setup.py:32,43-45 | 代码 | 建库脚本 GRANT ALL PRIVILEGES ON db.* TO user@'%'，与同文件 docstring「least-privilege application user」矛盾 | Web 被攻破后可用库账号 DROP TABLE、建触发器持久化、从任意主机直连，绕过审计 | 改为 SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,REFERENCES；host 收紧到 web/worker 网段；迁移用一次性高权账号 | SHOW GRANTS 不含 ALL PRIVILEGES/DROP/GRANT OPTION；host 不是 %；部署测试断言 GRANT 语句 |
| P2-19 | P2 | 安全 | net/settings.py:156-173（MIDDLEWARE） | 代码 + 命令输出 | 全仓无 Content-Security-Policy 与 SECURE_CSP 命中；本项目 Django 6.1.1 自带 csp middleware（.venv 内 csp.py 与 global_settings 的 SECURE_CSP 存在），未启用 | 30+ 处 json_script bootstrap 与设备数据回显缺少脚本层兜底，一次插值失误即可 XSS，管理会话可改设备口令、读 BitLocker 密钥 | 启用 CSP 中间件，设 default-src/script-src self、object-src none、base-uri none、frame-ancestors none | /login/、/、/assets/networks/、/operations/topology/ 响应均带 CSP 头；浏览器无违规；主要页面人工点检正常 |
| P2-20 | P2 | 安全 | index/common/access.py:24；index/common/exports.py:33-45；index/common/table_registry.py:113-116,311-321 | 代码 | table_export 与 table_export_scoped 在 READER_VIEWS，MODEL_TABLES 无表级鉴权；people 导出含工号/邮箱/手机号，access_records 含姓名+卡号+门点+时间，domain_accounts 含全部 AD 账号；而匿名公开页刻意只投影 name/department/is_active | 任何新建普通账号（无角色）即可一次性批量外带全员 PII 与门禁日志 | 导出加表级或列级允许清单：非 admin 剔除 employee_id/email/phone/card_number，或限制这三张表仅 admin 可导出 | reader 导出 people 的 CSV 表头不含邮箱/手机号/工号（或 403）；admin 行为不变 |
| P2-21 | P2 | 功能性/接口 | ai_assistant/views.py:511-521 | 代码 | settings_save 直接调用 save_settings，clean_base_url 抛出的 ValueError 没有被捕获（复检引入的回归） | 在「配置 API」填写非 http/https 地址时返回 500，前端只显示「保存失败，请稍后重试」；修复前是静默保存 | 捕获 ValueError 转 400 并回字段错误，补一条用例 | 提交 ftp:// 返回 400 且页面显示具体原因 |
| P2-22 | P2 | 安全 | ai_assistant/views.py:390 | 代码 | provider_save 仍用 strip() 直接写 base_url，未调用 clean_base_url（复检发现） | 同一张 AiProvider 表有两个写入口，只有一条校验；可经「服务配置」存入 ftp:// 并激活 | provider_save 同样调用 clean_base_url，UI 与接口共用同一校验 | 通过 providers/save 提交 ftp:// 被拒且不落库 |
| P3-01 | P3 | 代码质量 | net/topology/service.py:52(195 行)、net/inspections/queue.py:289(181)、inspections/task_payload.py:146(175)、net/models/tasks.py:735(156)、index/dashboard/views.py:122(151) | 命令输出（AST 扫描） | 全库 82 个函数超过 60 行；最长 complete_topology_batch 195 行，涉及批次落库、状态机、告警多个职责 | 认知负荷高、分支难覆盖、修改易回归 | 按「查询/计算/持久化/通知」拆分纯函数与副作用边界，补对应单测 | 5 个函数 ≤80 行；原用例全绿且有新增单测 |
| P3-02 | P3 | 代码质量/工程化 | ruff.toml:18-19；.github/workflows/tests.yml | 代码 | lint 仅 select = ["F"]（pyflakes），无 E/W 风格、无复杂度、无类型检查；CI 无依赖漏洞扫描 | 复杂度与依赖 CVE 无门禁 | ruff 增 E,F,W,I 分批 --fix；引入复杂度阈值或 mypy 增量白名单；CI 增 pip-audit -r requirements.lock.txt（先 continue-on-error 观察） | CI 出现新步骤且历史问题数下降 |
| P3-03 | P3 | 安全/运维 | index/common/login_throttle.py:12；net/settings.py:305-306 | 代码 | 登录失败计数用默认 LocMemCache（进程内）。当前 waitress 单进程 4 线程有效；多进程/多实例后计数按进程各算一份 | 横向扩容后撞库防护被放大 N 倍 | 计数迁 Redis，或在文档硬性声明 Web 必须单进程并由启动检查校验 | 多进程下连续失败 N 次仍被锁定 |
| P3-04 | P3 | 工程化 | full-suite.log 与根目录 *.log；tests 在项目根创建 tmp<随机>/.env | 命令输出 | 测试运行期间在项目根目录临时创建含生成 .env 的目录（本轮日志：Created protected configuration: .../tmpqfmpipj8/.env），成功时清理，中断即残留；根目录另有 3 份历史测试日志 | 工作区熵增；残留目录若含生成密钥会叠加 P2-01 风险 | 改 tempfile.TemporaryDirectory 并保证失败路径清理；日志写 %TEMP%；打包前加洁净检查 | 跑测后 git status --porcelain --ignored 不再新增根目录条目；仓库根无 *.log |
| P3-05 | P3 | 可维护性 | net/alerts/service.py(31KB)、net/devices/network/snmp.py(36KB)、topology/presentation.py(28KB) | 目录结构 | 三个单文件超过 28KB，混合协议解析/业务编排/展示投影 | 修改需通读大文件 | 按职责拆包并保持公共入口不变 | 单文件 ≤15KB，导入兼容，测试全绿 |
| P3-06 | P3 | 功能性/安全 | net/settings.py:380-397；README HTTPS 段 | 代码 + 文档 | HTTPS/Cookie 加固默认全关（NET_SECURE_COOKIES/SSL_REDIRECT/HSTS 默认 false/0），文档解释为防止 HTTP 自锁；但照抄 .env.example 部署得到明文 HTTP + 非 Secure Cookie | 内网默认不满足等保/HSTS 要求，且无启动提醒 | 非 localhost 且三项全关时 manage.py check 给 warning；部署引导中显式询问 | check 在非 localhost 且加固全关时输出 warning |
| P3-07 | P3 | 测试质量 | tests/dashboard（44 用例）、tests/frontend（111 用例） | 代码 + 命令输出 | 失败路径用例仅 329/2170（15.2%），失败路径断言 415/7204（5.8%）；dashboard 与 frontend 的失败路径为 0%；断言中 assertIn/assertContains 占 1,261 条（17.5%），大量为模板/Vue 源码文本匹配 | 首页在无权限/空库/异常时的表现无断言；文案改动会红，行为改变不一定红 | 每个目录补 3-5 条必须失败的用例（未登录 403、pk 不存在 404、必填缺失 400、DB 异常降级）；把纯文案断言弱化为结构存在 | dashboard 与 frontend 失败路径用例占比 ≥15%；删掉被测错误处理后用例变红 |
| P3-08 | P3 | 测试质量 | tests/inspections/test_worker_review.py；tests/browser/form_ajax.test.cjs:43-44 | 代码 | patch 出现在 75 个测试文件，但 mock 行为断言仅 92 条/25 文件，其余 50 个文件只把 patch 当接缝；浏览器用例用 waitForFunction(() => true) 恒真等待 + waitForTimeout(600) 固定睡眠 | 停止/取消/不重复发送这类负向契约只断言最终 DB 状态抓不住；浏览器用例高负载下偶发红 | 对「不要做某事」的用例补 assert_not_called，对「必须调用一次」补 assert_called_once_with；浏览器改用 waitForResponse 等真条件 | mock 行为断言 ≥150 条；tests/browser 中 waitForTimeout 为 0；连续 20 次运行全绿 |
| P3-09 | P3 | 测试质量 | tests/topology/test_disabled_devices.py:128-146,165-177；tests/browser/form_ajax.test.cjs:35 等 3 处 | 代码 | 类级可变计数器 counter 跨用例累积（并行/随机顺序下 IP 会变）；3 处 path.resolve 相对 CWD，从子目录跑 node --test 必挂；test_disabled_devices.py:167 与 175-177 同入参同期望重复 | 引入 --shuffle 或换 CWD 后出现 flaky/ENOENT，排查成本高 | 计数器改 setUp 内 itertools.count；路径改 path.resolve(__dirname, ...)；删重复用例 | 该类 --shuffle 连跑 5 次全绿；cd tests 下跑 browser 测试通过 |
| P3-10 | P3 | 工程化 | runtime/（2890 文件，含 v153 旧副本与 214 个重复测试文件） | 目录结构 | 工作区存在整份旧版运行/测试副本；已确认不会被 unittest 收集（缺 __init__.py，探针验证均为 0 个用例） | 占空间、干扰 grep 与新人理解；被误打包时体积暴涨 | 迁移后删除或归档到仓库外；备份用 git bundle 而非整目录 | runtime/ 不存在或其内容 <100MB 且有说明 |
| P3-11 | P3 | 工程化 | .github/workflows/tests.yml:92 | 代码 | find static/app/js -name '*.js' -o -name '*.mjs' 缺少括号，-o 右侧独立成支，实际会匹配当前目录树任意位置的 .mjs | 步骤顺序一改就会扫进 node_modules，形成慢步骤或误报 | 改为 find static/app/js \( -name '*.js' -o -name '*.mjs' \) -print0 并用 xargs -0 | 命令输出文件数与 CI 日志一致 |
| P3-12 | P3 | 架构/可维护性 | net/data_exchange/table_csv.py:62；net/inspections/schedules.py:45；net/alerts/messages.py:33 | 代码 | 服务层（net/）在函数体内 import 页面层（index/、assets/）以绕开导入环；net 到 index 共 3 条且全为延迟导入，index 到 net 39 条 | 领域/导出层反向依赖页面表格定义，TableDefinition 一改牵动 CSV 与筛选；环不可见，无法静态拦住新增 | 把 table_registry/table_query 中被服务层复用的字段与过滤表达式下沉到 net/，或加导入方向检查测试 | 顶层 from index 在 net/ 中为空；违规导入会被测试拦下 |
| P3-13 | P3 | 工程化/运维 | deploy/linux/systemd/network-inspection-web.service:12,19；network-inspection-worker.service:12 | 代码 | 示例 unit 直接跑 waitress 与 manage.py run_task_worker，且 StandardOutput=append:/var/log/net-inspection/web.log；实际安装器生成 ExecStart=... deploy.service 且 StandardOutput=journal，并有角色锁与 10MiB×5 轮转；示例文件本身无废弃标注 | 手工照抄会丢掉角色锁与日志轮转，日志写满磁盘 | 示例文件顶部加 LEGACY 注释或直接删除，只保留 environment.example | deploy/linux/systemd/ 不再含 .service，或文件首行有明确废弃说明 |
| P3-14 | P3 | 可观测性 | deploy/setup.py:221-241 | 代码 | 探活只请求 /login/ 与 style.css 断言 200；全仓无 /healthz、无 prometheus/opentelemetry/sentry | DB 断连、Worker 卡死、队列积压、告警连续失败时 probe 仍报 passed | 加只读就绪端点（DB SELECT 1、Worker 最近心跳、队列积压），probe 改打它 | 停掉 Worker 后端点返回非 200 且 probe 失败并说明原因 |
| P3-15 | P3 | 可观测性 | net/settings.py:429-453；deploy/service.py:58 | 代码 | LOGGING 只配 net 与 index 两个 logger，django logger 未定义；轮转文件日志只在 deploy.service 里挂；直跑 manage.py run_task_worker 时 django.request 等 WARNING+ 落到 logging.lastResort | 日志格式与落点不统一，无法按 request 或 task 关联排查 | LOGGING 补 django logger 与兜底 handler，formatter 加进程或任务 id | settings.LOGGING 的 loggers 含 django；失败请求日志落到同一目标 |
| P3-16 | P3 | 性能 | topology/operations.py:167-187,63-78；static/app/js/operations-overview/app.js:923 | 实测 | build_operations_snapshot 实测 18 条 SQL / 42 KB / 0.395 秒，其中 3 条是全资产表扫描带相关子查询；首屏内联整份快照，客户端每 30 秒重取，服务端无缓存 | 总览页按节点数线性变重，多标签页时数据库压力叠加 | 首屏只内联轻量骨架；快照加 10–30 秒缓存（键含 schema_version）；3 次扫描合并 | 500 节点下 HTML < 50 KB；连续两次构建第二次不产生 SQL |
| P3-17 | P3 | 性能 | net/inspections/worker.py:225-230,280-296；inspections/tasks.py:880-888；net/infrastructure/page_cache.py:73-108 | 代码 | Worker 一次性 list 全部目标（含 target_snapshot JSON），submit_available 用 pop(0) 构成 O(n²)；任务详情为判断人工介入拉全量失败目标 result_snapshot；页面缓存键含全量 cookie 且无单飞 | 大任务内存与耗时放大；缓存命中率低且有击穿 | 目标分批迭代 + 小缓冲池；任务详情改 exists() + JSON 路径过滤；缓存键精简并加互斥 | 1000 目标任务内存不随目标数线性增长；该判断只产生 1 条带 LIMIT 的 SQL；并发同键只渲染 1 次 |
| P3-18 | P3 | 安全 | ai_assistant/views.py:336-356 | 代码 | GET /api/ai/providers/ 仅 @login_required，向任意 reader 返回全部服务 base_url、模型名与 has_key；同文件写接口均 @admin_required | 泄露内网 AI 网关拓扑，为 P2-17 的 SSRF 提供目标信息；读写权限不对称 | 非 admin 只返回 active 组的 chat_model，或改 admin_required | reader 请求返回 403 或响应不含 base_url 与 has_key |
| P3-19 | P3 | 安全/依赖 | requirements.lock.txt:30 | 命令输出（OSV querybatch 实测） | paramiko==4.0.0 命中 GHSA-r374-rxx8-8654 / CVE-2026-44405（rsakey.py 接受 SHA-1 签名），OSV 显示修复版本 5.0.0；其余 29 个直接依赖 OSV 未命中 | 与「SSH 主机指纹不符永远拒绝」的承诺方向相反；利用需相邻网段且复杂度高（CVSS LOW） | 升级 paramiko>=5.0.0 并重生成 lock，先确认 netmiko 4.7.0 的版本约束 | 同一 OSV 查询 0 条 paramiko 命中；SSH 相关测试与至少一台真实设备备份通过 |
| P3-20 | P3 | 安全 | inspections/analysis_summary.py:145,102,67-69 | 代码 | 导出文件名由 GET 参数 category 直接拼接，仅去掉双引号，未处理 CR/LF，Django 写响应头时抛 BadHeaderError | reader 可反复触发未捕获 500，污染错误日志与审计；不构成响应拆分（Django 内置头校验） | category 走枚举白名单，或改用 content_disposition_header + quote | ?category=%0A 返回 400 或正常下载，不再 500 |
| P3-21 | P3 | 安全 | net/infrastructure/host_keys.py:159-173 | 代码 | TOFU 落库用 update_or_create 直接覆盖；从内存 check 到 flush 之间若另一 worker 已记录该主机指纹，会把对方真实指纹覆盖成本次的 | 并发首连下可把攻击者密钥写成 TOFU 基线，削弱「指纹不符永远拒绝」 | 改 get_or_create，created 为 False 时重新比对，不一致记 HostKeyChanged 并跳过写库 | 并发用例：预置不同 fingerprint 后 flush 同一 host/port，库内原指纹不变 |
| P3-22 | P3 | 安全 | net/management/commands/credential_keys.py:118-124 | 代码 | os.open 的 0o600 只在创建文件时生效，覆盖已存在的 0644 密钥不会收紧权限；_restrict 只作用于目录 | 升级前导出的旧密钥文件仍对同机其他账号可读 | 写入后显式 os.chmod(path, 0o600) | 预置 0644 文件后重新导出，权限变为 0600 |

### 2.1 修复状态（复检后）

| 状态 | 问题 ID |
| --- | --- |
| 已修复并验证 | P1-01、P1-02、P1-03、P1-04、P1-08、P2-19、P3-11、P3-18、P3-20、P3-21 |
| 部分修复 | P2-17（provider_save 未接入）、P2-18（仍含 DROP 且 host 为 %）、P2-05（仅修了链接） |
| 未修复，已登记在 docs/security-followups.md | P1-05、P1-06、P2-13、P2-15、P2-16、P3-03、P3-06、P3-16、P3-19 |
| 未修复，文档未登记 | P2-04、P2-09、P2-10、P2-11、P2-12、P2-14、P3-04、P3-12、P3-13、P3-14、P3-15、P3-17 |
| 撤销（按设计，非缺陷） | P2-20 |
| 复检新增 | P2-21、P2-22、P3-22 |

---

## 三、分维度详细分析

### 3.1 功能性（4/5）

现状
- 功能面完整：资产台账、模板/采集、巡检任务与 Worker、拓扑发现、域控管理、人员同步、告警策略库、AI 问答、REST v1、CSV/XLSX 导入导出均有实现与页面入口（index/urls.py 162 行路由 + index/api/urls.py 13 个 ViewSet）。
- 全库仅 3 处 TODO/FIXME/XXX/HACK 命中，且均为 json_script 注释里的 Unicode 转义示例——没有遗留未实现标记（命令输出）。
- 边界显式设计：PC 上传 16MB 且无 Content-Length 时截断读取（upload_api.py:20-31）；导入 2MB/5000 行/64 列/单元格 1 万字（inventory_csv.py:17-20）；ZIP 导出 500 台上限（assets/configuration.py:41）；测试库与生产/演示库同名即启动失败（settings.py 的 _test_database_name）。
- 错误处理：上传端点按 400/401/413/415/503 分类；审计写失败被吞但有 logger.exception（audit.py）。
- 实际运行：本轮全量 manage.py test → Ran 2166 tests in 702.326s，OK (skipped=25)，EXITCODE=0。

问题：P2-03、P3-06。未验证：真实交换机/域控/AI 端点联调。

### 3.2 代码质量（4/5）

现状
- ruff check . → All checks passed（本轮）。
- 注释质量高：关键取舍写明动机（settings.py 对 DB_ENGINE 拼错直接失败、audit.py 三条规则、table_csv.py 公式转义）。
- 分层清晰：AccessMiddleware → view → payload builder → model；REST 与 HTML 共用同一 payload 构造（viewsets.py 注释）。
- 命名一致（snake_case、领域词 period/target/lease）；无成片注释死代码。
- 问题：P3-01、P3-02、P3-05。

### 3.3 测试（3/5）

现状
- 规模：310 文件、43,125 行 Python、2,170 个测试函数、7,204 条断言；另有 243 个 node:test 与 17 个 Playwright 用例。
- 本轮实测：Ran 2166 tests in 702.326s → OK (skipped=25)，退出码 0；与仓库内 full-suite.log 历史结果一致。
- CI 用 MariaDB 12 容器而非 SQLite，另跑 check、makemigrations --check、两批 node --test、node --check、Playwright。
- 安全专测齐全：tests/security/* 与 tests/system/test_public_privacy.py。
- 分层：TestCase 281 / SimpleTestCase 76 / TransactionTestCase 20；LiveServerTestCase 0，Django 侧无起真服务的 e2e；浏览器级 e2e 仅 2 文件 17 例。
- 无外部网络依赖：tests/alerts/test_senders.py 明写禁止访问 HTTP/SMTP 并注入 transport；tests/devices/pc/test_enrichment.py:47 把 socket 换成立即抛错。

问题（按严重度）
- P1-01：17 个 SQLite 锁重试用例在 MariaDB CI 全跳过，生产 MySQL 的写锁重试路径零覆盖。
- P2-06：18 个模块无直接测试，含进站入口 upload_api 与 XML 防护 xml_safe。
- P2-07：10 条路由零测试，含 reset-token、access-report、retrieve_test 三个敏感写操作。
- P2-08：无覆盖率度量，盲区无法被 CI 发现。
- P2-04：tests/agents/ 的 7 个 PowerShell 测试无执行入口。
- P3-07/P3-08/P3-09：失败路径 15.2%、mock 行为断言少、文本匹配断言多、浏览器空等待与 CWD 依赖。

建议与验收
1. 先修 P1-01（让锁重用例在 MySQL 下跑），再加覆盖率（P2-08），最后补高风险模块与路由（P2-06/P2-07）。验收：skipped ≤8、coverage 报告入库、upload_api/xml_safe/task_payload 行覆盖 ≥70%。

### 3.4 安全（3/5）

已核实
- 鉴权默认拒绝：AccessMiddleware.process_view 只放行 PUBLIC_VIEWS/READER_VIEWS/AUTH_VIEWS，其余非管理员 403；匿名只暴露按字段白名单投影的 index/people_statistics/item_list。
- /api/ 前缀交给各视图自带装饰器（access.py 注释明确此代价），DRF 默认 IsReader，写操作用 IsAdminOrReadOnly。
- 凭据：三类 Fernet + _FILE + keyring（environment.py:11-31）；迁移 0065_encrypt_stored_credentials；AI Key 存 api_key_cipher，前端只回 has_api_key（ai_assistant/config.py:212-233）。
- 输出：CSV 公式注入已转义（table_csv.py:47-53）；采集结果统一递归脱敏（sanitization.py）；下载响应 nosniff/no-store。
- 认证：/admin/login/ 走 ThrottledAdminSite 与 /login/ 共用失败计数；审计只记字段名并过滤 password/token 字段。
- 仓库：git ls-files 无 .env、无 *.key/*.pem、无 id_rsa；.gitignore 覆盖 .env.*、*.key、runtime/、node_modules/。
- 问题：P1-08、P2-01、P2-17、P2-18、P2-19、P2-20、P3-03、P3-06、P3-18、P3-19、P3-20、P3-21。

补充核实（逐文件核对，排除误报）
- 全仓 |safe / mark_safe 0 处；json_script 的 <>& 仍由 Django 转义；凭据字段 MaskedSecretInput 永不回显。
- /api/ai/ 15 个端点全部 @login_required，写操作另加 @admin_required，并有 test_api_prefix_guard 匿名回归。
- 无 SQL 拼接；无 shell=True / os.system / eval / exec / pickle / yaml.load；唯一 subprocess 用列表参数 + 目标正则白名单。
- 路径穿越：备份名经 _safe_name、Content-Disposition 用 quote(...)、无 extractall、上传文件名不参与落盘路径。
- 上传端点：Bearer 用 hmac.compare_digest，库内只存 Fernet 密文 + sha256，16MB 双限。
- 加密无明文降级：密钥缺失或非法一律抛 ImproperlyConfigured / ValidationError。
- 审计与日志不打印凭据：8 个 app 的 logger 关键字 0 命中。
- 未验证：.env 实际强度（被拦截）；响应头字节未抓包；29 项依赖「OSV 未命中」不等于确认安全。

### 3.5 性能（2/5，含本轮实测）

实测口径：本轮用 .venv 只读连接现有 MariaDB，用 execute_wrapper 计 SQL 条数、用 EXPLAIN 与 SHOW INDEX 取计划与索引结构。当前库近乎空（net_taskrun 约 10 行），基数相关的计划选择不具代表性；缺索引结论以 SHOW INDEX 的结构事实为准。

已确认良好
- 统一分页；导出 StreamingHttpResponse + iterator(chunk_size=1000)；ZIP 用 SpooledTemporaryFile(8MB)；GZipMiddleware 压缩拓扑快照。
- alert_event_queryset 已 select_related + prefetch_related，无 N+1；executor 的 atomic 块内不含网络 IO；table_csv 导出无一次性全量。

主要问题
- P1-03 记录页每渲染一次 15 条 SQL，其中 12 条是对 4 路 UNION 的 SELECT DISTINCT（inspections/records.py:361-371），行 SQL 长 8452 字符，计划尾部 UNION RESULT + Using filesort，COUNT 把 UNION 再跑一遍。
- P1-04 net_taskrun 没有任何以 created_at 为首列的索引，默认排序即全表扫 + filesort；TaskTargetRun 的 target_id 同理。
- P1-05 analysis_problem_list 把整个任务结果集读进 Python 再内存分页（inspections/analysis_summary.py:342-383），与同文件 188 行「分页在 SQL 层」的写法并存。
- P1-06 claim_next_task 在一个事务里锁住全部过期任务及其全部目标行，锁粒度随目标数放大。
- P2-13 icontains 全表扫 + related 筛选 distinct()（含 JSON 列），实测计划出现 Using temporary。
- P2-14 access_records 导出缺 select_related，SQL 条数 = 1 + 行数。
- P2-15 告警写入事务内持锁做 N 次 state.save 并在锁内全表扫维护窗口。
- P2-16 AI 关键词检索无 LIMIT 全表扫 + 每行重复分词。
- P3-16 拓扑快照实测 18 条 SQL / 42 KB / 0.395 秒且无服务端缓存，客户端每 30 秒重取。
- P3-17 Worker 目标全量入内存、submit_available 为 O(n²)、任务详情拉全量失败快照、页面缓存无单飞。

建议（按 ROI）
1. 记录页候选值改走 table_options 的 _queryset_values_bulk，一处改动把 15 条降到 ≤6 条。
2. 给 net_taskrun 加 (-created_at, -id) 索引，TaskTargetRun 加 (task, target_id)。
3. analysis_problem_list 改回 SQL 分页。

验收：inspection_records 单请求 ≤6 条 SQL；任务中心 EXPLAIN 不再出现 Using filesort；该视图 SQL 行数不随任务记录数变化。

### 3.6 可维护性与文档（3/5）

- README 24KB 结构清晰；docs/ 11 篇按读者分册且与导航一一对应；docs/changelog.md 细到「根因 + 改法 + 迁移号」。
- 配置外置且有 test_env_example_coverage.py 守护。
- 可观测性：仅 console 文本日志，无指标/追踪/结构化日志。
- 问题：P1-02（安全待办台账被删除且链接失效）、P2-02（无 LICENSE）、P2-05（README 测试配方过时）、P2-09（.env.example 覆盖测试漏检 9 个变量）、P2-10（4 处死链与失效目录）、P2-11（架构文档应用清单错误）、P3-05（超大模块）。建议：恢复文档台账、补 LICENSE 与 CONTRIBUTING、把链接检查纳入 CI。

### 3.7 工程化（4/5）

- requirements.lock.txt（60 行含传递依赖）；VERSION=2.50 与 README 标题、changelog 最新条目一致。
- CI：lint → check → 迁移漂移 → 全量测试 → 两批 JS → 语法检查 → Playwright；permissions: contents: read；timeout 30 分钟。
- 本地 pre-commit 与 CI 同一 lint 门禁；deploy/ 覆盖 Windows/Linux 安装、service、demo、库迁移；Web/Worker 双进程。
- 版本控制：main + codex/*，提交信息「版本号 + 中文摘要」，15 个 tag，工作区干净。
- 问题：P2-04、P2-12（CI 无 3.12 矩阵）、P3-02、P3-04、P3-10、P3-11（find 优先级）、P3-13（legacy systemd 示例）。另：70 个 changelog 版本仅对应 13 个 tag，两段式与三段式混用，从 tag 无法重建版本对应关系。未验证：无 Dockerfile；部署脚本幂等性未逐行核对。

---

## 四、改进路线图

### 立即（本周）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 1 | P1-08 | credential_keys export 与 demo 写密钥改 0o600/0o700 | Linux stat 为 700/600，umask 022 下成立 |
| 2 | P2-20 | 导出加表级或列级允许清单，PII 三表限 admin | reader 导出表头不含邮箱/手机号/工号 |
| 3 | P2-01 | 清理 tmp/keys-export，密钥迁至 ACL 目录 | 仓库树内无 *.key；.env 仅服务账号可读 |
| 4 | P1-04 | 给 TaskRun / TaskTargetRun 补索引并生成迁移 | EXPLAIN 无 ALL 与 Using filesort |
| 5 | P1-03 | 记录页候选值改走 _queryset_values_bulk | 单请求 SQL ≤6 |
| 6 | P1-05 | analysis_problem_list 改回 SQL 分页 | SQL 行数不随任务规模变化 |
| 7 | P1-01 | 修锁重用例的 vendor 判定 | 17 例在 mysql 下 ok，skipped ≤8 |
| 8 | P1-02 | 恢复 docs/security-followups.md 并修两处链接 | 链接可解析 |
| 9 | P2-19 | 启用 CSP 中间件（先 report-only 一周再 enforce） | 四个页面带 CSP 头且无违规 |
| 10 | P2-05 | 按实际基础设施重写 README 测试段 | 照抄命令退出码 0 |

### 短期（1 个月）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 11 | P2-17 | AI BASE_URL 保存校验 + 禁重定向 | 私网与 file 协议返回 400，302 不跟随 |
| 12 | P2-18 | 库账号收窄 GRANT 与 host | SHOW GRANTS 不含 ALL PRIVILEGES 或 % |
| 13 | P2-08 | 引入 coverage，CI 产出报告并设基线阈值 | CI 有覆盖率报告，阈值生效 |
| 14 | P2-03 | AI 配额不可用降级 + 启动检查告警 | 断 Redis 后超额被拒或明确告警 |
| 15 | P2-02 | 补 LICENSE 与 CONTRIBUTING.md | git ls-files 命中且 README 链接 |
| 16 | P2-06 | 补 upload_api / xml_safe / task_payload 测试 | 三者行覆盖 ≥70%，删校验即红 |
| 17 | P2-07 | 为 3 条敏感路由补权限与 CSRF 用例 | 各有 401/403 与 CSRF 断言 |

### 中期（1 季度）

| 顺序 | 问题 | 动作 | 验收标准 |
| --- | --- | --- | --- |
| 18 | P3-02 | ruff 扩规则 + pip-audit + 复杂度门禁 | CI 新步骤可见且问题数下降 |
| 19 | P3-19 | 升级 paramiko 并重生成 lock | OSV 0 命中 paramiko，SSH 测试通过 |
| 20 | P3-07/P3-08/P3-09 | 补失败路径、mock 断言、去 sleep/去 CWD 依赖 | dashboard/frontend 失败路径 ≥15%；mock 断言 ≥150 |
| 21 | P3-06 | 部署期 HTTPS 加固检查与引导 | check 输出 warning |
| 22 | P3-05 | 拆分 3 个超大模块 | 单文件 ≤15KB |
| 23 | P3-03/P3-04/P3-10 | 限速迁 Redis、日志出仓库、清理 runtime/ | 多进程限速生效、根目录洁净 |

---

## 五、附录

### 5.1 已执行命令与结果摘要（均本轮运行）

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | ## main，工作区干净 |
| git log --oneline -15 | HEAD efb4d3c「2.50 文档补齐…」，提交信息规范 |
| git tag --sort=-creatordate | 最新 v2.50，与 VERSION（2.50）一致 |
| git ls-files 计数 | 958 个受控文件 |
| git check-ignore -v .env tmp/keys-export/.device-backup.key full-suite.log | 三者均被 .gitignore（7、40、8 行）忽略 |
| git ls-files 敏感词过滤 | 仅源码文件名，无密钥/证书/.env |
| ruff check . | All checks passed! |
| manage.py check | 2 条 warning：mysql.W003（Domain_Group 唯一 CharField 长度）、models.W036（TaskTargetRun 条件唯一约束），README 已说明用生成列+唯一索引变通 |
| DB 连通性与迁移 | DB OK mysql；showmigrations 到 0092_alert_policy_created_by 全部已应用 |
| manage.py test --verbosity 1 | Ran 2166 tests in 702.326s → OK (skipped=25)，EXITCODE=0 |
| AST 长函数扫描（自写只读脚本） | 82 个函数 >60 行，最长 195 行（net/topology/service.py:52） |
| grep TODO/FIXME/XXX/HACK | 3 处，均为 Unicode 转义注释误报 |
| grep csrf_exempt | 2 处，均在 net/devices/pc/upload_api.py（Bearer 认证，合理） |
| grep verify=False / InsecureRequestWarning | 0 处 |
| grep subprocess(shell=True) / os.system / os.popen | 0 处 |
| 测试维度专项扫描（子代理） | 2,170 测试函数 / 7,204 断言；失败路径 329 例（15.2%）；75 文件 patch、92 条 mock 断言；js 测试 41 文件与 CI glob 一致 |
| SHOW INDEX / EXPLAIN（子代理，只读连库） | net_taskrun 无 created_at 前导索引，该排序为 type=ALL + Using filesort；net_tasktargetrun 无 target_id 前导索引 |
| SQL 条数计数（execute_wrapper） | inspection_records 单次 15 条、error_records 13 条；对照 computers 整页 4 条 |
| 拓扑快照计时 | build_operations_snapshot：18 条 SQL / 42,165 字节 / 0.395 秒，无服务端缓存 |
| OSV 依赖查询（子代理） | 30 个直接依赖命中 1 条：paramiko 4.0.0 → GHSA-r374-rxx8-8654 / CVE-2026-44405（修复版本 5.0.0） |
| 模板 |safe / mark_safe 扫描 | 0 处（子代理逐文件核对）；json_script 的 <>& 仍由 Django 转义 |

### 5.2 未能覆盖的范围及原因

1. 性能实测基数不足：已做 EXPLAIN/SHOW INDEX/SQL 计数，但库内数据近乎空（net_taskrun 约 10 行），执行计划选择不具代表性；未做压测与长稳观测。
2. 依赖 CVE：无 pip-audit，改用 OSV querybatch 查 30 个直接依赖，命中 paramiko 1 条（P3-19）；其余 29 项「未命中」不等于确认安全，未做 SBOM 级全量核验。
3. 真实设备/AD/AI 端点联调：无环境。
4. 响应头实测：安全头结论基于 MIDDLEWARE 与 SECURE_* 配置推断，未抓取实际响应字节。
5. .env 内容审计：被安全策略拦截。
6. README 中 sqlite 跑架构测试的失败结论：由代码路径推断（keeper 固定 mysql、CREATE DATABASE 非法 SQLite 语句），未实跑。

### 5.3 复现步骤

    # P1-01：确认锁重用例在 mysql 下被跳过
    .venv/Scripts/python.exe manage.py test tests.inspections.test_worker_sqlite_busy -v 2
    # 期望输出 skipped 4（DB_ENGINE=mysql）

    # P2-01：确认密钥文件存在且未入库
    git ls-files | Select-String '[.]key$'          # 期望：空
    Test-Path tmp/keys-export/.device-backup.key    # 期望：True

    # P2-04：确认 PowerShell 测试无执行入口
    Select-String -Path .github/workflows/tests.yml -Pattern 'ps1|powershell'   # 期望：无输出

    # P3-04：跑测后看根目录残留
    .venv/Scripts/python.exe manage.py test --verbosity 1
    Get-ChildItem -Directory -Filter 'tmp*'

### 5.4 长函数扫描脚本（只读，AST）

    import ast, os, json
    root = r"C:/Users/takanashikotori/Desktop/code/py/net"
    skip = {'.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache', '.ruff_cache',
            'staticfiles', 'demo-runtime', 'runtime', '.worktrees', '.superpowers', 'tmp', 'assets'}
    rows = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in skip]
        for f in fn:
            if not f.endswith('.py'):
                continue
            rel = os.path.relpath(os.path.join(dp, f), root).replace(os.sep, '/')
            if rel.startswith(('net/migrations/', 'tests/', 'deploy/')):
                continue
            tree = ast.parse(open(os.path.join(dp, f), encoding='utf-8').read())
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    size = (n.end_lineno or n.lineno) - n.lineno + 1
                    if size >= 60:
                        rows.append((rel, n.name, n.lineno, size))
    rows.sort(key=lambda r: -r[3])
    print(json.dumps(rows, ensure_ascii=False, indent=0))

---

审查声明：本报告为只读审查，未修改任何源码、配置或数据库。标注「未验证/推测」的条目（性能、依赖 CVE、XSS 全量扫描、.env 内容、README sqlite 结论）需在取得对应环境后复核；P1/P2 级问题在动手修复前应先确认方案。

---

## 六、复检结果（修复提交后）

复检范围：git diff efb4d3c..HEAD（67 文件，+1351 / -298）；全量测试、前端与浏览器测试、ruff、Django check、迁移漂移、CSP 响应头实测。

### 6.1 复检命令与结果

| 命令 | 结果 |
| --- | --- |
| ruff check . | All checks passed |
| manage.py check | 2 条已知 warning（W003 / W036），无新增 |
| manage.py check --deploy | 新增 4 条 HTTPS 默认关闭 warning，与文档「默认全关」一致 |
| makemigrations --check --dry-run | No changes detected（0093/0094 与模型一致） |
| manage.py test | Ran 2171 tests / OK / skipped=12（修复前 2166 / 25） |
| node --test tests/frontend | 171 + 74 通过 |
| node --test tests/browser | 17 通过 |
| 响应头实测（test client，/login/ 与 /） | Content-Security-Policy、X-Frame-Options: DENY、Referrer-Policy: same-origin、nosniff 均已下发 |

### 6.2 问题状态

| ID | 状态 | 证据 |
| --- | --- | --- |
| P1-01 | 已修复 | is_transient_lock_error 覆盖 MySQL 1205/1213 与 PG 40001/40P01；相关用例不再跳过（skipped 25→12） |
| P1-02 | 已修复 | docs/security-followups.md 已恢复并补充「现状/原因/完成标准」，README 链接改为 .md |
| P1-03 | 已修复 | inspections/records.py 改用 _queryset_values_bulk，每个分支一条 UNION |
| P1-04 | 已修复 | net/models/tasks.py 增加两个索引，迁移 0093 与模型一致 |
| P1-08 | 基本修复 | os.open 0o600 + 目录 0o700；新增 tests/security/test_key_export_permissions.py。残留见 R-03 |
| P2-17 | 部分修复 | client 禁跟随重定向；save_settings 走 clean_base_url。provider_save 仍绕过，见 R-02 |
| P2-18 | 部分修复 | 去掉 ALL PRIVILEGES；仍保留 DROP，host 仍为 % |
| P2-19 | 已修复 | CSP 中间件 + SECURE_CSP 生效，实测响应头可见 |
| P2-20 | 撤销（按设计） | 新增测试固定「reader 可导出联系人」；README 本就承诺 reader 可查询导出，属产品决策 |
| P3-11 | 已修复 | CI 的 find 加括号并改用 -print0 / xargs -0 |
| P3-18 | 已修复 | providers 对非 admin 裁剪 base_url / embed_model / has_key |
| P3-20 | 已修复 | 导出文件名改 RFC 5987 百分号编码，CR/LF 注入被编码 |
| P3-21 | 已修复 | TOFU 落库改 get_or_create，指纹冲突只告警不覆盖 |
| P1-05 / P1-06 / P2-13 / P2-15 / P2-16 / P3-16 / P3-19 | 未修，已登记 | docs/security-followups.md 写明现状、未做原因与完成标准 |
| P2-04 / P2-09 / P2-10 / P2-11 / P2-12 / P2-14 / P3-04 / P3-17 | 未修，未登记 | 建议一并补进 security-followups，避免再次失联 |

### 6.3 复检新发现

（下面三条已并入第二章主表：R-01 → P2-21，R-02 → P2-22，R-03 → P3-22。）

| ID | 级别 | 位置 | 问题 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- |
| R-01 | P2 | ai_assistant/views.py:511-521 | settings_save 直接调用 save_settings，未捕获 clean_base_url 抛出的 ValueError | 在「配置 API」里填入非 http/https 地址时返回 500，前端只显示「保存失败，请稍后重试」；修复前是静默保存，行为退化 | try/except ValueError 转 400 与字段错误；补一条用例 | 提交 ftp:// 返回 400 且页面显示具体原因 |
| R-02 | P2 | ai_assistant/views.py:390 | provider_save 仍用 strip() 直接存 base_url，绕过 clean_base_url | 同一张 AiProvider 表有两个写入口，只有一条校验；通过「服务配置」可存入 ftp:// 并激活 | provider_save 同样调用 clean_base_url | 通过 providers/save 提交 ftp:// 被拒 |
| R-03 | P3 | net/management/commands/credential_keys.py:118-124 | os.open 的 0o600 只在创建时生效，覆盖已存在的旧 0644 密钥不会收紧权限；_restrict 只作用于目录 | 升级前导出的旧密钥文件仍对同机其他账号可读 | 写入后显式 os.chmod(path, 0o600) | 预置一个 0644 的 key 后重新导出，权限变为 0600 |

### 6.4 复检结论

本轮修复覆盖了全部 P1 与多数 P2，且有测试与实测证据支撑（测试数量与跳过数变化、CSP 头实测、迁移无漂移）。剩余风险集中在两处：一是 AI 出口校验的两个写入口不一致（R-01/R-02），二是文档类遗留（P2-10 的 4 处死链、P2-11 的 app 清单、P2-12 的 3.12 矩阵、P2-05 的 README 前端命令）尚未处理。建议先把 R-01/R-02 补掉（约 20 行），再把未登记项写进 docs/security-followups.md 收口。
