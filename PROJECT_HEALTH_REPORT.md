# 天枢 · 网络巡检管理中心（net）健康检查报告

检查时间：2026-12-08（第十轮：2.56 复检 + CI 实际结论核对） ｜ 版本 2.56 ｜ 基线提交 d2245d7 ｜ 方式：只读审查 + 实跑 + GitHub Actions 查询

## 一、执行摘要

### 1.1 项目定位

面向内网运维的一体化平台：资产台账（网络设备、服务器、PC、弱电、IPAM）、采集与巡检任务、拓扑发现、域控与人员同步、门禁日志、告警策略与多渠道通知、AI 知识问答，以及 REST v1 与 CSV/XLSX 导入导出。服务端渲染为主，前端是原生 ES module 加少量 Vue 岛，不引入打包器。

### 1.2 技术栈

- 后端：Python 3.14.8 / Django 6.1.1 / DRF 3.18.3
- 数据库：PostgreSQL 为主库；MariaDB/MySQL 与 SQLite 保持兼容
- 队列：自研 Worker + 租约；可选 Redis 承载页面缓存、拓扑快照、AI 配额与登录失败计数
- 前端：原生 ES module + Vue 完整版 + Bootstrap；node:test 与 Playwright
- 部署：waitress + 独立 Worker，unit 由 install.sh 现场生成

### 1.3 规模（本轮实测）

| 项 | 数值 |
| --- | --- |
| 受控文件 | 1,001 |
| Python | 706 文件 / 88,326 行（其中测试 280 文件） |
| JavaScript | 109 文件 / 16,397 行 |
| 数据库迁移 | 99 个 |
| docs 文档 | 13 篇 |

### 1.4 关键依赖与配置

- 凭据：三类 Fernet 主密钥；导出目录 0700、文件 0600。
- 配置：根 .env；.env.example 与代码读取集合本轮核对出 2 个漏项（见 P3-01）。
- 依赖：paramiko 5.1.0、psycopg 3.3.6、multidict 6.9.1；smbprotocol 已移除。
- CI：Tests 工作流 4 档矩阵、覆盖率门禁、失败路径棘轮、Windows PowerShell 作业；另有依赖审计工作流。

### 1.5 评分

| 维度 | 分数 | 理由 |
| --- | --- | --- |
| 1 功能性 | 4/5 | 功能完整；真实设备、AD、AI 端点未联调 |
| 2 代码质量 | 4/5 | ruff 全绿、死代码已清；29 个超 80 行函数、app 间 149 条依赖仍在 |
| 3 测试 | 3/5 | 用例本身可跑（2418 个），但依赖 collectstatic 产物，且 CI 上 81 次未见绿 |
| 4 安全 | 4/5 | 鉴权、密钥、限速、HTTPS、CVE 均处理；CSP 与 AI 私网为有记录的取舍 |
| 5 性能 | 4/5 | Worker 分批、拓扑缓存、trigram 索引；两字中文的疑虑本轮已证伪 |
| 6 可维护性/文档 | 5/5 | 死文件清零、changelog 瘦身、开发依赖有入口、分层守卫落地 |
| 7 工程化 | 3/5 | 四档矩阵名义存在，实际自 11/25 起全部失败；依赖审计单项正常 |

综合：3.9 / 5。

本轮的结论分三块：2.56 把上一版 10 条 P3 里 8 条修掉、1 条证伪、1 条保留；同时查出一个更重的问题——**CI 自 11/25 起连续 81 次 Tests 运行全部失败，最近一次成功是 11/19**，而前几版报告把「四档矩阵 + 覆盖率门禁」当成加分项，只读了 workflow 文件、没核对 Actions 结论，这是审计方法上的漏洞，本版更正。

### 1.6 本轮验证

| 检查 | 结果 |
| --- | --- |
| manage.py test（先 collectstatic） | Ran 2418 / OK 除 1 个失败 / skipped=12 / 759 秒 |
| manage.py test（无 manifest） | Ran 2418 / failures=7 errors=640，根因 Missing staticfiles manifest entry |
| ruff check . | All checks passed |
| manage.py check | no issues |
| manage.py check --deploy | 4 条 HTTPS 默认关闭 warning |
| makemigrations --check | No changes detected |
| 失败路径棘轮 | 941/8927 = 10.5%，全部目录不低基线 |
| node --test（js / mjs / browser） | 187 / 89 / 17 全过 |
| GitHub Actions（Tests） | 连续 81 次 failure；最近成功 11/19 974a27e |

### 1.7 未验证

| 项 | 影响维度 | 说明 |
| --- | --- | --- |
| PostgreSQL 本机档 | 测试 | 本机 PG 认证失败，只采信 CI 与维护者记录 |
| 真实设备 / AD / AI 端点 | 功能性 | 无真实交换机、域控与模型服务 |
| 压测与长稳 | 性能 | 只有 EXPLAIN 与维护者的 20000 行 trigram 实测 |

## 二、2.56 落地核对（上一版 10 条 P3）

| ID | 结论 | 复核证据 |
| --- | --- | --- |
| P3-01 死 CSS | 已修（2.56 漏了一条，本轮补齐） | 2.56 的 1596032 实际删了 6 条（含 `.interactive-list__aside` 的重复定义），但 `.detail-value` 没删。报告当时写成「8 条含 `.detail-value`」，与提交信息里的 6 条对不上——这是把没做的写成了已做。本轮删掉 `foundation.css:873` 分组里的它（`d2245d7`）。现在两个类名在全仓代码与模板里都是 0 引用 |
| P3-02 requirements-dev | 已修 | README.md:262 与 docs/architecture.md:133 写明 pip install -r requirements-dev.txt 与 CI 清单对齐 |
| P3-03 style.css 空壳 | 已修 | 文件删除、两处 link 删除；tests/architecture/test_deployment.py:33 断言 /static/app/css/style.css 为 404，test_ui_design_contracts.py:228 断言模板不再 link |
| P3-04 install.sh | 已修 | 改为 NEED_MYSQL_CLIENT 条件安装（第 92、97 行），并把 mysqlclient 从锁文件里按后端裁掉 |
| P3-05 两字中文 | 撤回并证伪 | pg_trgm 对两字中文会因首尾 padding 生成 3 个 trigram，GIN 对两字与单字都可用；迁移 docstring 已改为实测结论，新增 tests/architecture/test_trigram_text_indexes.py |
| P3-06 ruff E 系列 | 部分修 | E731 已启用并清完存量；E402 修复 66 处、1 处刻意保留进 per-file-ignores；line-length 明确 120；E501/E701/E702 仍关，理由写在注释里 |
| P3-07 长函数 | 保留 | 本轮实测 29 个（2.54 评审时 31 个），逐个确认保留，属有结论的取舍 |
| P3-08 net → assets | 已修 | TARGET_MODELS 下沉到 net/models；net/ 下已无 from assets 的 import，Worker 发告警不再加载 HTTP 层 |
| P3-09 迁移 import 应用 | 已修 | 0081 内联 network_role，现在只 import re 与 django.db |
| P3-10 app 网状 | 阶段 A 完成 | tests/architecture/test_import_layers.py 把 149 条模块级、63 条函数内 import 钉成只减不增；index 被依赖数按实测 11 钉住 |

另外，上一版报告里「index 被 10 个 app 引用」是少算了一个，实测 11，守卫测试按 11 记录。

## 三、本轮新发现

### 3.1 CI 已连续失败 81 次（P2，最重要）

证据：

- GitHub Actions API：最近 81 次 Tests 运行（11/27 至今）全部 failure；再往前翻，最近一次 success 是 11/19 的 974a27e。
- 每次失败的档位一致：3.12+PG、3.14+PG、3.14+MySQL 三档都挂在 Run test suite under coverage；SQLite 档是 success（它只跑 check 与迁移漂移，不跑套件）。
- 本机复现：删掉 runtime/deployment/staticfiles 后跑全量，得到 failures=7 errors=640，第一条错误的根因是 ValueError: Missing staticfiles manifest entry for 'vendor/bootstrap/css/bootstrap.min.css'。
- 补一次 collectstatic 后，页面测试恢复，只剩 1 个真实失败（见 3.2）。

根因链条：

1. net/settings.py:393 把 staticfiles 后端固定为 whitenoise.storage.CompressedManifestStaticFilesStorage，manifest_strict 默认为真。
2. 任何 {% static %} 在 manifest 缺失时直接抛 ValueError，模板渲染失败。
3. CI 与新检出都没有 collectstatic 步骤（工作流里只有 pip install、check、migrate、test），所以每次都在页面测试处炸。
4. 本机一直绿，是因为部署过的机器上 runtime/deployment/staticfiles 残留着旧的 staticfiles.json；这不是干净环境的行为。
5. 时间吻合：引入 manifest storage 的提交是 11/25 的 dde7c50（2.32），最后一次 CI 成功是 11/19。

影响：四档矩阵、覆盖率门禁、棘轮步骤在 CI 上实际从未被这套代码执行通过；所有 push 都没有被 gate 拦住。覆盖率门禁（floors）在失败步骤之后，等于没生效。

修复方案（两条建议都做，成本合计几行）：

1. 让测试不依赖构建产物：在测试环境把 staticfiles 后端换成 django.contrib.staticfiles.storage.StaticFilesStorage（例如专用 test runner 在 setup_test_environment 里 override STORAGES，或 net/settings.py 里按 manage.py test 切换）。测试不该要求先 collectstatic。
2. CI 里显示兜底：Run test suite 之前加一步 python manage.py collectstatic --noinput，并在 README 的本地测试段写清这个前置条件。

验收标准：干净检出（无 runtime/）直接跑 manage.py test，0 error 0 failure；CI 四档回绿；覆盖率门禁真正执行。

### 3.2 .env.example 漏了两个变量（P3）

tests/system/test_env_example_coverage.py 的本意是「settings 读的每个环境变量都必须在 .env.example 里有说明」，现在它失败了：

- 实测缺失：NET_PAGE_CACHE_PREFIX、NET_DEMO_CACHE_PREFIX（net/settings.py:340 与 deploy/demo.py:67 在读）。
- 根因：0b17414 加演示缓存前缀隔离时只改了代码与 changelog，没同步 .env.example。

修复：在 .env.example 的缓存段（第 64、65 行附近）补两行说明，写明默认值与用途。验收：该测试转绿。

### 3.3 报告自身的更正

上一版把「4 档矩阵 + 覆盖率门禁 + 依赖审计」整体当作工程化加分项，依据只是 workflow 文件里写了这些步骤。实际去查 Actions 后发现 Tests 自 11/25 起没绿过。这是本次审计方法的漏洞：配置存在不等于流程在跑，以后工程化维度一律以最近一次真实运行的结论为准。

## 四、问题清单（剩余 3 条）

本轮修掉的两条记在这里，结论留在本节前面：

- **P2-01（已修）**：测试环境在 `manage.py test` 时把 `STORAGES[staticfiles]` 换成不带 manifest 的 `StaticFilesStorage`（`net/settings.py`），CI 在跑套件前加一步 `collectstatic`（`.github/workflows/tests.yml:139`）。验证：删掉 `staticfiles/` 与 `runtime/` 后跑全量，**2418 tests OK（skipped=12）**，与 CI 的干净检出同条件。
- **P3-01（已修）**：`.env.example` 在缓存段补 `NET_PAGE_CACHE_PREFIX` 与 `NET_DEMO_CACHE_PREFIX`。验证：`tests.system.test_env_example_coverage` 6 条通过。

| ID | 级别 | 维度 | 位置(文件:行) | 证据类型 | 问题描述 | 影响 | 修复建议 | 验收标准 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P3-02 | P3 | 代码质量 | 见 2.54 评审记录 | 实测（AST） | 29 个函数超过 80 行（评审后保留） | 其中 8 个分支密度不低 | 下一轮逐个评审 | 每个有结论 |
| P3-03 | P3 | 工程化 | ruff.toml | 代码 | E501（120 列仍有 688 处）、E701/E702 未启用 | 长行与单行复合语句不被拦 | 分批清理后再开 | 规则可见且全量通过 |
| P3-04 | P3 | 架构 | index/common 与 assets | 实测（AST 依赖图） | 12 个 app 之间 149 条模块级 import、63 条函数内 import；已用守卫测试锁定只减不增，阶段 B 未做 | 加新页面仍可能踩循环 import | 按报告 §3.7 的 B1→B2→B3 抽 common 层 | 模块级边 ≤ 20，函数内 ≤ 15 |

## 五、分维度分析

### 5.1 功能性（4/5）

- 资产台账、采集与巡检、拓扑发现、域控与人员同步、门禁日志、告警、AI 问答、REST v1、导入导出齐全。
- 拓扑这轮之前就重做过：MAC 优先、网段兜底、未定位分组。
- 本轮实测：2418 个 Python 用例、293 个 JS 用例、17 个浏览器用例可跑。

### 5.2 代码质量（4/5）

- ruff 全绿，死代码清零，层次方向修复（net 不再 import 顶层 app）。
- 仍存在：29 个超 80 行函数、app 间 149 条模块级依赖（已锁定）、E501/E701/E702 未启用。

### 5.3 测试（3/5）

- 用例密度与质量都在：2418 个用例、覆盖率门禁脚本、失败路径棘轮 941/8927、浏览器测试、分层守卫。
- 但测试套件对 collectstatic 产物有隐式依赖，干净检出必红；CI 因此长期失效。这是从 4 降到 3 的原因。

### 5.4 安全（4/5）

- 鉴权默认拒绝、Fernet 加密、登录限速、AI 出口白名单、CSV 转义、安全头下发。
- 取舍未变：CSP 允许内联、AI 网关允许私网，均记录在 docs/security-followups.md。

### 5.5 性能（4/5）

- Worker 键集分页、拓扑快照缓存、trigram 索引都在。
- 上一版关于「两字中文走 Seq Scan」的判断已撤回：pg_trgm 的 padding 会为两字中文生成 3 个 trigram，EXPLAIN 显示 Bitmap Index Scan；该索引一直有效。
- 仍缺：压测与长稳。

### 5.6 可维护性与文档（5/5）

- changelog 从 229 KB 精简到 74 KB，并把「未发布」段与版本段分开；过时文档（施工归档）删除，README 与 docs 的描述与现状对齐。
- 死文件清零：style.css 删除、requirements-dev 有入口、.env.example 与代码读取集合基本一致（仅剩 3.2 的 2 个漏项）。
- 新增两个架构守卫测试（分层 import、迁移自包含），把结论固化成可执行检查。

### 5.7 工程化（3/5）

- 强项：四档矩阵的配置本身合理、覆盖率门禁口径宽严合适、棘轮与依赖审计都有设计。
- 硬伤：Tests 自 11/25 起未成功过，配置没被执行。扣分主要在这里。

## 六、建议

| 优先级 | 事项 | 前置条件 | 验收标准 |
| --- | --- | --- | --- |
| A | 修 CI：测试环境换非 manifest storage，或 CI 加 collectstatic | 无 | 干净检出跑测试全绿，CI 四档回绿 |
| B | .env.example 补 2 个缓存前缀变量 | 无 | test_env_example_coverage 转绿 |
| C | 长函数逐个评审（29 个） | 无 | 每个有结论 |
| D | 抽 common 层（app 网状阶段 B1） | 全量测试先绿 | index 不再被任何 app import |
| E | E501/E701/E702 分批启用 | 先做 A | 规则可见且全量通过 |

## 七、附录

### 7.1 本轮命令与结果

| 命令 | 结果 |
| --- | --- |
| git status --short --branch | main，工作区干净 |
| manage.py collectstatic --noinput | 生成 manifest，页面测试恢复 |
| manage.py test | Ran 2418 / failures=1 / skipped=12（有 manifest）；无 manifest 时 failures=7 errors=640 |
| ruff check . | All checks passed |
| manage.py check | no issues |
| manage.py check --deploy | 4 条 |
| makemigrations --check --dry-run | No changes detected |
| failure_path_ratchet.py | 941/8927 = 10.5%，EXIT=0 |
| node --test（js / mjs / browser） | 187 / 89 / 17 |
| GitHub Actions API | 81 次 Tests 连续失败；最近成功 11/19 974a27e |

### 7.2 复现步骤

    # 干净环境下测试会红在哪
    Remove-Item -Recurse -Force runtime/deployment/staticfiles
    .venv/Scripts/python.exe manage.py test tests.ai.test_assistant
    # 预期：ValueError: Missing staticfiles manifest entry

    # 补上产物后
    .venv/Scripts/python.exe manage.py collectstatic --noinput
    .venv/Scripts/python.exe manage.py test

    # 其余
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run
    .venv/Scripts/python.exe tests/architecture/failure_path_ratchet.py
    node --test "tests/frontend/**/*.test.js"
    node --test "tests/browser/*.test.cjs"

### 7.3 未能覆盖

1. 本机 PostgreSQL 档（认证失败），PG 行为只采信 CI 与维护者记录。
2. 真实设备、AD、AI 端点未联调。
3. 压测与长稳未做。
4. .env 内容被安全规则拦截。
