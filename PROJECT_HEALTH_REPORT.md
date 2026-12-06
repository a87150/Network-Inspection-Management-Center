# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-07（第八轮：2.54 全量复检） ｜ 版本 2.54 ｜ 基线提交 1c2d963 ｜ 方式：只读审查 + 实跑

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：PostgreSQL 为主库（CI 主档，pgvector 与 pg_trgm 按能力启用）· MariaDB/MySQL 兼容 · SQLite 演示
- 队列：自研 Worker + 租约（非 Celery）；可选 Redis 承载页面缓存、拓扑快照、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版 + Bootstrap；node:test 与 Playwright
- 部署：waitress 单进程 4 线程 + 独立 Worker，unit 由 install.sh 生成，日志走 journald

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 1,001 |
| Python | 699 文件 / 86,370 行（其中测试 274 文件） |
| JavaScript | 110 文件 / 16,120 行 |
| 数据库迁移 | 98 个 |
| 自定义 Django app | 14 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥，支持 _FILE 与 keyring；导出目录 0700、文件 0600。
- 配置：根 .env（NET_ENV_FILE）；.env.example 默认 DB_ENGINE=postgresql。
- 依赖：paramiko 5.1.0、psycopg 3.3.6、mysqlclient 2.2.8、multidict 6.9.1（本轮升级）；许可 MIT。
- CI：4 档矩阵（3.12+PG、3.14+PG、3.14+MySQL、3.14+SQLite）、覆盖率门禁、失败路径棘轮、依赖审计作业、Windows PowerShell 作业。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能完整、无遗留 TODO，2336 个用例全绿；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | ruff F+B+SIM 全绿；42 个长函数已逐个评审（拆 11 留 31），留的里 8 个分支密度是边界项 |
| 3 测试 | 4/5 | 2336 用例 + 覆盖率门禁 + 浏览器 + 失败路径棘轮；断言级失败路径合计 10.7% |
| 4 安全 | 4/5 | 鉴权、密钥、限速、HTTPS、CVE、库账号均处理；CSP 与 AI 私网为有记录的取舍 |
| 5 性能 | 4/5 | Worker 分批、拓扑缓存、trigram 索引落地；两字中文筛选仍全表扫 |
| 6 可维护性/文档 | 4/5 | 文档与 changelog 质量高；两处 CI 版本表述过期，部署向导仍以 MySQL 为默认 |
| 7 工程化 | 4/5 | 四档矩阵 + 覆盖率门禁 + 依赖审计 + PG 一键建库；发布流水线有意不做 |

综合：4.0 / 5。上一份报告列的 6 条 P3 中 4 条已落地（PG 一键建库、依赖审计、失败路径棘轮、长函数评审），2 条有据不做（两字中文检索阻塞于选型、ruff E 系列维持不启用）。可维护性从 5 降到 4 不是退步，是本轮核对出两处此前漏看的文档漂移（见 P3-04）和部署向导与主库不一致（见 P3-01）。

### 1.6 本轮验证结果（摘要）

| 检查 | 结果 |
| --- | --- |
| manage.py test（本机 MySQL 档） | Ran 2336 / OK / skipped=12 / EXIT=0（751 秒） |
| ruff check . | All checks passed（F+B+SIM） |
| manage.py check / --deploy | 2 条 MariaDB 专属 warning / 6 条（4 HTTPS + 2 模型） |
| makemigrations --check | No changes detected |
| 失败路径棘轮 | 脚本 EXIT=0；合计 931/8673 = 10.7%，tests/frontend 78/1369 = 5.7% |
| node --test（js / mjs / browser） | 179 / 89 / 17 全过 |
| 长函数统计（AST） | 42 → 31 个超过 80 行 |
| pip check | No broken requirements found |

### 1.7 阻塞与未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| 本机未复跑 PostgreSQL 档 | 数据库 | 本机 5432 端口开放但认证失败，PG 档只采信维护者记录与 CI 矩阵 |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务 |
| 压测与长稳 | 性能 | trigram 有 20000 行实测，其余仍只有空库 EXPLAIN |
| .env 实际内容 | 安全 | 读取被规则拦截 |
| 依赖 CVE 全量 | 安全 | 审计作业覆盖 lock 的传递依赖，但仅在有网络时产出报告 |

## 二、第七轮（2.54）落地核对

| 原条目 | 状态 | 复核结论 |
| --- | --- | --- |
| P3-01 一键部署 PG 建库 | 已修 | provision_database 按 vendor 分派；_provision_postgresql（setup.py:219-241）先查 owner 再动角色，owner 不符时零改动退出；GRANT ALL ON SCHEMA public 在 grant 步骤（:208）。tests/architecture/test_one_click_deployment.py 增 167 行 |
| P3-06 依赖审计 | 已修 | .github/workflows/dependency-audit.yml 独立 workflow，审计 requirements.lock.txt；本地 pip check 干净，multidict 由 6.7.1 升到 6.9.1 |
| P3-04 失败路径棘轮 | 已落地 | tests/architecture/failure_path_ratchet.py + 基线 json + tests.yml:169-171 一步；本地跑 EXIT=0，整数交叉相乘比较，无浮点 |
| P3-05 长函数 | 已评审 | 42 → 31；拆掉的 11 个含 complete_topology_batch 195→22、_enqueue_task 181→58、task_detail_payload 175→31、_execute_claimed_task 161→63、TaskRun.clean 156→80 |
| P3-02 两字中文检索 | 不做（有据） | 本机 PG 扩展列表只有 pg_trgm 与 vector，没有 pg_bigm；换 pg_bigm 或全文检索属选型变更 |
| P3-03 ruff E 系列 | 不做（有据） | E4/E7 315 处（E402 多为惰性 import）、E501 5614 处；重排会埋掉真实改动 |

顺带：requirements.lock.txt 的 multidict 升级后 aiohttp 仍兼容；2.54 的 changelog 记了完整取舍。

## 三、问题清单（4 条，全部 P3）

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-01 | P3 | 工程化 | deploy/setup.py:244-262；deploy/linux/install.sh:60；deploy/windows/environment.example.ps1:16 | 代码 | 交互式 configure() 写死 DB_ENGINE=mysql，提示仍是「MySQL/MariaDB host」、默认端口 3306；install.sh 装的是 default-libmysqlclient-dev / mariadb-connector-c-devel；Windows 环境样例默认 mysql。deploy/README 已写明「要 PG 就先写好含 DB_ENGINE=postgresql 的环境文件再跑 prepare」，根 README 未提 | 按根 README 首次部署（准备 PG → install.sh）会拿到 MySQL 配置，随后连接失败，报错与主库预期不符 | configure() 增加后端选择（或按 .env.example 的默认值写 postgresql），安装包按后端装头文件；根 README 补一句 | 一台只有 PG 的机器按 README 全流程跑通，无需手工改 .env |
| P3-02 | P3 | 性能 | net/migrations/0095_text_search_trigram_indexes.py:25-27 | 代码 + 实测 | pg_trgm 的 trigram 至少 3 字符，两字中文（研发、交换）仍走 Seq Scan | 两字中文筛选随数据量线性变慢 | 选型 pg_bigm 或全文检索，属独立变更 | 两字关键词 EXPLAIN 用上索引 |
| P3-03 | P3 | 工程化 | ruff.toml:1-30 | 代码 | E4/E7/E501 未启用（E501 5614 处、E4/E7 315 处） | 长行与部分风格问题不被拦 | 若启用，先定 line-length 再分批重排 | 规则可见且全量通过 |
| P3-04 | P3 | 可维护性 | README.md:28、README.md:183 | 代码 | 仍写「CI 以 3.14 运行测试」「Python 3.12+（CI 跑 3.14）」，而矩阵已是 3.12 与 3.14 双档（3.12 只配 PG） | 读者误判 3.12 不被 CI 覆盖 | 改成「CI 以 3.12 与 3.14 双档运行，3.12 只覆盖 PostgreSQL」 | 两处表述与 tests.yml 的 matrix 一致 |

## 四、分维度分析

### 4.1 功能性（4/5）

- 资产台账、采集与巡检、拓扑发现、域控与人员同步、门禁日志、告警、AI 问答、REST v1、导入导出均有实现与入口。
- 边界显式：上传 16MB 截断读取；导入限制 2MB/5000 行/64 列；XLSX 解压 20MB；XML 拒绝 DOCTYPE 与 ENTITY。
- 本轮实测：2336 个 Python 用例通过（skip 12），JS 179 + 89 通过，Playwright 17 通过。
- 不足：真实设备、AD、AI 端点未联调；PG 一键部署按维护者记录已验证，本机认证失败未能复跑。

### 4.2 代码质量（4/5）

- ruff F+B+SIM 全绿；11 个高复杂度函数拆到 22-80 行，拆分后每个函数职责单一。
- 31 个保留的超过 80 行的函数都写了理由：顺直数据装载（_seed_networks 161 行仅 4 分支）、单职责 context 组装、一次性运维脚本；其中 8 个分支密度不低，标为下一轮再议。
- 仍存在的：这 31 个函数与 8 个边界项。

### 4.3 测试（4/5）

- 2336 个 Python 用例、268 个 JS 用例（179 + 89）、17 个浏览器用例全部通过。
- 覆盖率门禁：7 个关键模块有行覆盖下限；CI 四档矩阵。
- 失败路径棘轮：按目录比对断言的失败路径占比，低于基线退出 1，新目录无基线也失败；本地跑 931/8673 = 10.7%，tests/frontend 从 4.1% 提到 5.7%（新增 17 条用例，覆盖 403、登录跳转、响应体非 JSON、fetch 抛异常等）。
- 两套口径不可直接比：报告此前用的 Django 用例级 15.7% 与棘轮的断言级 10.7% 不是同一分母，脚本 docstring 已写清。

### 4.4 安全（4/5）

- 鉴权默认拒绝；/api/ 自装饰器；就绪端点单独列入 HEALTH_VIEWS。
- 凭据 Fernet 加密、无明文降级；审计只记字段名；密钥导出目录 0700、文件 0600。
- 登录限速共享缓存优先；AI 出口只收 http/https、禁跟重定向、两个写入口共用校验。
- 输出与传输：无 safe 过滤器、CSV 公式转义、文件名百分号编码、CSP 与安全头实测下发。
- 依赖：multidict 漏洞已修，审计作业进 CI；paramiko 5.1.0。
- 有记录的取舍：CSP 允许 unsafe-inline/unsafe-eval；AI 网关允许私网；就绪端点在 Worker 停止时返回 200 并上报状态。

### 4.5 性能（4/5）

- Worker 键集分页（每批 200）+ deque；拓扑快照缓存（写入即失效，降级结果不入缓存）；台账文本列在 PG 上建 UPPER(col) 的 pg_trgm GIN 索引（维护者实测 20000 行 4.648ms → 0.072ms）。
- 此前的记录页 UNION、任务表索引、SQL 分页、认领 skip_locked、导出 select_related 均在。
- 边界：两字中文仍全表扫（P3-02）；除 trigram 外没有新压测数据。

### 4.6 可维护性与文档（4/5）

- changelog 质量是本仓库最强的部分：2.54 写了建库分派、幂等语义、owner 不符零改动、审计为何审 lock、棘轮的整数比较、长函数拆分前后的行数与分支数。
- docs 13 篇按读者分册；死链有测试守护；LICENSE（MIT）已在；systemd 只留生成路径；根目录干净。
- 扣分点：README 两处 CI 版本表述过期（P3-04）；部署向导与主库不一致（P3-01）。

### 4.7 工程化（4/5）

- CI 四档矩阵 + 覆盖率门禁 + 失败路径棘轮 + 独立依赖审计作业 + Windows PowerShell 作业。
- 部署单一入口，日志统一 journald，角色锁防重复 Worker；PG 建库按后端分派且幂等。
- 边界：发布流水线有意不做（无 Dockerfile、不打包自身，理由已写进 changelog）；配置向导仍只生成 MySQL 配置（P3-01）。

## 五、建议

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A | 配置向导支持后端选择 | 需要一个干净的 PG 环境复验 | 只有 PG 的机器按 README 一次跑通 |
| B | README CI 表述对齐 | 无 | 两处与 matrix 一致 |
| C | 两字中文检索选型 | 先定 pg_bigm 或全文检索 | 两字关键词用上索引 |
| D | 8 个分支密度边界的长函数 | 下一轮评审 | 每个有结论 |
| E | ruff E 系列（可选） | 先定 line-length | 规则可见、全量通过 |

## 六、附录

### 6.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| git diff --stat 69c68d0..HEAD | 29 文件，+2823 / -1128 |
| manage.py test | Ran 2336 / OK / skipped=12（751 秒） |
| ruff check . | All checks passed |
| manage.py check | 2 条 MariaDB 专属 warning |
| manage.py check --deploy | 6 条（4 HTTPS + 2 模型） |
| makemigrations --check --dry-run | No changes detected |
| python tests/architecture/failure_path_ratchet.py | EXIT=0，931/8673 = 10.7% |
| node --test tests/frontend（js / mjs） | 179 / 89 通过 |
| node --test tests/browser | 17 通过 |
| pip check | No broken requirements found |
| 长函数统计（AST） | 31 个超过 80 行（拆分前 42） |

### 6.2 未能覆盖的范围

1. 本机 PG 认证失败，PostgreSQL 档未复跑；只采信维护者记录与 CI。
2. 真实设备、AD、AI 端点未联调。
3. 压测与长稳未做。
4. .env 内容被安全规则拦截。
5. 依赖审计结果依赖网络，本机只跑了 pip check。

### 6.3 复现步骤

    # 全量测试（本机 MySQL 档）
    .venv/Scripts/python.exe manage.py test --verbosity 1

    # 静态检查、迁移漂移、失败路径棘轮
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py check
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run
    .venv/Scripts/python.exe tests/architecture/failure_path_ratchet.py

    # 前端与浏览器
    node --test "tests/frontend/**/*.test.js"
    node --test "tests/frontend/**/*.test.mjs"
    node --test "tests/browser/*.test.cjs"
