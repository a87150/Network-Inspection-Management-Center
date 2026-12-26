# REST + Vue 架构

本文说明页面如何从"服务端渲染整页 + 表单 POST"迁到"REST 资源 + Vue 页面"，以及还剩哪些页没迁。

迁移是**逐页**进行的，不是整体重写：URL、外观、功能都不变，同一时刻新旧两种页可以共存。

## 三层

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 外壳 | `index/templates/` | 布局、导航、标题；只渲染容器和注水 JSON |
| 资源 | `common/api/` | DRF 视图集，JSON 读写；权限、分页、错误格式都在这一层定死 |
| 页面 | `static/app/vue/` | Vue 组件，读注水数据渲染首屏，之后所有读写走 REST |

Django 模板不再渲染表格行。行数据由视图算成 payload，同时喂给注水 JSON 和 REST 列表，两边同源。

## 一次页面请求

1. 浏览器 `GET /maintenance/` → 视图查库，把行 payload 塞进 `bootstrap`。
2. 模板渲染标题、`{% csrf_token %}`、`<div data-vue-page="maintenance-list" data-vue-bootstrap="maintenance-bootstrap">`，外加 `{{ bootstrap|json_script:"maintenance-bootstrap" }}`。
3. `boot.mjs` 扫 `[data-vue-page]`，按登记表动态 import 组件，用注水数据当 props 挂载。
4. 之后的筛选、翻页、删除都是 `fetch /api/v1/...`，页面不整页刷新，**地址栏也不动**：排序/筛选/翻页状态只活在组件里，不写回 URL。URL 只由外部入口（导航链接、服务端筛选表单）决定，所以刷新页面会回到服务端给的初始状态。

首屏不再额外请求，所以没有空白闪烁；关掉 JavaScript 会看到明确提示，而不是空白页。

## 约定

- **路由**：`/api/v1/<资源>/`，注册在 `common/api/urls.py`，不进 `common.urls`（那里只放页面）。
- **权限**：DRF 默认 `IsReader`（登录可读），写操作按需 `IsAdminOrReadOnly`。`AccessMiddleware` 对 `/api/` 前缀放行，理由写在中间件里——否则 JSON 客户端会收到 HTML 登录跳转。
- **错误**：统一 `{"message": "...", "errors": {...}}`，`EXCEPTION_HANDLER` 在 `common/api/exceptions.py`。前端 `ApiError.message` 直接可展示。
- **分页**：`?page=&page_size=`，`page_size` 只能取 `PAGE_SIZES` 里的值，和服务端表格同一套。
- **CSRF**：写请求带 `X-CSRFToken`，前端先找页面上渲染的 `csrfmiddlewaretoken`，回退到 cookie。
- **模块后缀**：前端 ESM 一律 `.mjs`。项目没有 `package.json` 的 `type` 字段，`.js` 在 Node 里按 CommonJS 解析，`node --test` 就没法直接 import。Django 静态服务对 `.mjs` 返回 `text/javascript`，浏览器照常加载。

## 目录

页面按业务分 app，一个功能一个顶层包，共享层在 `common`：

```
people/       人员（含接入渠道模板）
domain/       域控管理
pc/           PC 采集、日志、软件策略、上传配置
server/       服务器采集脚本
weakcurrent/  弱电设备（原 index/access）
network/      网络设备参数示例
inspections/  后台任务与巡检结果
alerts/       告警维护 + 维护窗口
topology/     网络拓扑 + IP 台账（视图在 topology/ipam.py，台账不占主导航）
assets/       四类资产的配置备份、导入/绑定与创建入口（共享列表/详情已迁 common）
common/       共享表现层：表格、鉴权、导出、审计、跨页面资产页、payload/overview、设备表单、维护窗口、api/、templatetags/、urls.py、page_views.py、dashboard.py
index/        外壳模板与兼容薄壳（urls.py、apps.py；原 views/、dashboard/views.py 已删除）
```

另有一个独立 app：`ai_assistant/`（AI 问答）。它自成一套
（会话、知识库、模型调用、原生 SQL 检索），接口挂在 `api/ai/` 而不是 `/api/v1/`，
前端是 `pages/ai_chat.mjs`。

每个 app 自带 `templates/<前缀>/`，模板路径（`{% include 'common/status_badge.html' %}`）不因搬迁而变。

```
common/api/
  permissions.py    IsReader / IsAdminOrReadOnly
  pagination.py     与表格同规则的 page_size
  exceptions.py     统一错误信封
  serializers.py    写侧校验 + 标签字段
  viewsets.py       每个聚合一个视图集
  urls.py           /api/v1/ 注册表
static/app/vue/
  api.mjs           fetch 封装：CSRF、查询串、ApiError
  boot.mjs          页面登记表 + 挂载器
  pages/*.mjs       每页一个组件
```

页面登记表在 `boot.mjs` 的 `pages` 对象里。没登记的 `data-vue-page` 会打一条 warn 并跳过，不会白屏报错。

## 新增一页的步骤

1. 把视图里的查询抽成函数，产出 payload（参照 `alerts/payloads.py` 的 `alert_event_payloads`）。
2. 在 `common/api/` 加视图集，复用同一个 payload 函数。
3. 写 `static/app/vue/pages/<page>.mjs`，在 `boot.mjs` 登记；模板改成容器 + 注水。

## 迁移状态

已迁成整页 Vue（Django 只出外壳与一份注水 JSON）：维护记录 `/maintenance/`、IP 管理 `/network/ip/`、AI 问答 `/ai/`（接口在 `api/ai/`，不走 `/api/v1/`）、首页仪表盘 `/`、PC / 网络设备 / 服务器 / 弱电设备 / 人员五个工作区、资产配置备份历史与差异、访客汇总与访客列表。B1 列表页是服务端骨架 + Vue 岛（见下表），表格由 `components/workspace_table.mjs` 渲染（告警页保留专属组件）。

按形状分批，已完成的批次划掉。

| 批次 | 页面 | 说明 |
| --- | --- | --- |
| ~~B1 列表页~~ 已迁 | 告警记录、巡检记录、错误记录、任务列表、域账户/域计算机/域分组列表、门禁记录、PC 日志列表、PC 错误列表 | 完成：`common/table_payload.py` 把 `TableDefinition` 的列/单元格/徽章/行动作压成 JSON，一份表格组件渲染 9 页（告警页保留专属组件；该组件后来收成 `components/workspace_table.mjs`，见下），翻页走 REST，筛选与排序仍是 URL 参数 |
| ~~B2 详情页~~ 已迁 | 资产详情、人员详情、任务详情、告警详情、记录详情、PC 日志详情、PC 分析详情、域对象详情 | 8 类详情页全部由 `common/detail_payload.py` + `static/app/vue/pages/resource_detail.mjs` 渲染。payload 是 `{title, eyebrow, description, actions, sections, disclosure, csrf}`；分区有 `fields` / `metrics` / `list` / `table` / `groups` / `text` / `code` / `alert` / `form` 九种，够覆盖现有全部详情页。`actions` 支持 `link` 与 `form`（带 `confirm`），表格单元格支持 `{text, badge, url, label, note}`，所以分级徽章、结果链接、脱敏摘要都不用另写模板。`GET /api/v1/alert-events/<pk>/detail/` 与页面共用同一个构造函数 |
| ~~B3 写操作~~ 已迁 | 资产新增/编辑、巡检配置、问题等级、告警渠道/策略/模板、导入、批量执行、维护窗口、PC 采集配置、人员平台与同步计划、门禁来源 | 模态框表单带 `data-form-ajax` 时用 fetch 提交，服务端按 `X-Form-Ajax` 决定回 JSON 还是重定向：失败 400 + `errors[]` 留在框里，成功 200 + `message/redirect` 就地提示。表单本身没改，禁用 JS 时照旧 POST + 重定向 |
| ~~B4 拓扑~~ 已改 | 网络拓扑 | 拓扑本来就是 Vue（`operations-overview/*.js`）。布局：后端按「摘掉出口之间的链路后剩下的连通分量」切场地，每块场地内部再按出口→核心→汇聚→接入分层，前端一个场地一列并排展开，场地之间的链路按 VPN 隧道单独上色。交互：这页是 Vue 岛，模板上的 `@click` 与工具栏的 document 级委托并存，两套跑同一份幂等逻辑。终端归属的三档证据见[设备巡检](device-inspection.md#终端挂在哪个设备下)。 |
| ~~B4 其余~~ 部分已迁 | 首页仪表盘、IP 管理台账、登录页 | 首页与 IP 管理台账后来也改成了整页 Vue；这一批里只剩登录页保持服务端渲染——单表单页，首屏更快、无 JS 依赖。原来例外的那张独立「人员统计」页已删除，口径并进人员工作区的两个方块 |
| AI 问答 | AI 助手 `/ai/` | 不在原批次里，是新增页：整页 Vue（`pages/ai_chat.mjs`），接口挂在 `api/ai/` 而不是 `/api/v1/`（问答不是资源 CRUD）。页面内自带服务配置、知识库维护、检索自检三块抽屉 |

B1 已完成：一个通用组件 + `RecordTableViewSet` 子类吃掉了 9 个页面。

表格组件后来收成了一套：这批页面原来用 `pages/resource_table.mjs`（内联的「表体 + 翻页」，列显隐靠读全页面 DOM），
现在统一走 `components/workspace_table.mjs`，外面套一层只改默认值的薄包装——`pages/domain_objects_table.mjs`（域控三张表）、
`pages/records_table.mjs`（巡检记录 / 错误记录 / 门禁记录 / PC 日志 / PC 错误 / 任务运行）、`pages/problem_rows.mjs`（问题明细）。
这些页面的工具栏一直是服务端渲染的（`common/table_workspace.html`），所以包装里把 `showToolbar` 默认设成 `false`，
否则组件自己那套会和服务端那份重复。行内的「查看详情 / 结束任务 / 成员管理 / BitLocker」由 payload 的 `actions` 描述（`link` / `form` / `modal` 三种），所以表单 POST 与模态框脚本照旧工作；域列表的分批选择列复用原 `data-domain-target-checkbox` 属性，`operation_modal.js` 无需改动。

### 写操作的两条通道

`common/form_json.py` 只有一个判断：请求带 `X-Form-Ajax: 1` 就回 JSON，否则回重定向。视图里只有失败分支要显式调用，成功分支用 `form_saved()` 给出消息和跳转目标。

前端 `static/app/js/common/form_ajax.js` 挂在 `form[data-form-ajax]` 上：响应是 JSON 就按 `ok` 决定把错误留在框里还是走后处理；不是 JSON 说明服务端已经重定向到带 flash 消息的页面，从响应里取出那条消息播报（非 2xx 按失败提示）。后处理会关窗，或按 `data-form-ajax-stay-open`/`data-keep-open` 留窗，并刷新表格、派发 `app:modal-updated`。同一个表单在禁用 JS 时行为完全不变。

提交后本来就要离开当前页的操作（创建任务、域控操作）没有挂 `data-form-ajax`——就地提示对它们没有意义。

## 弹窗的 URL 参数化

弹窗可以带参数打开，但这套参数**不是给用户手拼的深链**，而是表单状态回传机制。三个真实用途：

1. **POST/Redirect/GET 的落点**。表单提交失败或成功后必须 302（否则刷新重复提交），302 回来的 URL 要带上参数，页面才知道重开哪个弹窗、定位到哪条记录、用哪个 token 回填错误。
2. **no-JS 回退**。带参数的 `href` 和 `data-modal-load` 一起写，有 JS 时 `modal_transport.js` 拦截并按 URL 拉片段，无 JS 时服务端按参数渲染 `data-auto-open="true"`。
3. **弹窗内部导航**。点列表里不同条目的「编辑」时，弹窗内容靠 `navigate(modal, url.toString())` 用新 URL 刷新片段。

**跨页面深链不是主要用途**：仓库里跨页带这些参数的只有首页方块到资产页的「手动执行」（`/assets/<kind>/?task_modal=run`）和少数保存后的重定向；告警通知仍走独立详情页 `/alerts/<uuid>/`（见下「通知链接为什么不是弹窗」）。要加别的跨页深链属于新需求，不是这里欠的账。

### 可用的参数

| 参数 | 生效页面 | 说明 |
| --- | --- | --- |
| `alert_modal=policy` | `/alerts/` | 打开策略弹窗；配 `alert_policy=<id>` 定位某条，`alert_new=1` 开空表单，`alert_policy_scope` 选配置域 |
| `alert_modal=channel` | `/alerts/` | 打开渠道弹窗；配 `alert_channel_id=<id>` 定位某个渠道 |
| `task_modal=profile` | 资产页 | 打开巡检配置；配 `task_profile=<id>` 定位某套配置 |
| `task_modal=run` | 资产页 | 打开「手动执行巡检」 |
| `bulk_mode=filtered` | `/computers/logs/` | 打开批量分析弹窗（值必须为 `filtered`，`1` 之类不生效） |
| `object=<view>` | 资产页 | 切换页面视图，例如 `object=analyses` |

「资产页」指渲染 `inspections/profile_modal.html` 与 `run_modal.html` 的页面：PC、网络设备、服务器、弱电设备，以及它们的记录页。

### 不支持的组合是静默的

参数落在没有对应弹窗的页面上时**不报错、不跳错页**，只是什么都不发生：`/tasks/?task_modal=profile` 无效（该页只渲染 `taskHistoryModal` 等），`alert_modal=template` 无效（模板弹窗只有按钮入口），单独用 `alert_new=1` 无效（它是 `alert_modal=policy` 的子参数）。

### 失败回填长什么样

提交空名称的策略表单，实测：

```
POST /alerts/policies/save/            -> 302
Location /alerts/?alert_modal=policy&alert_new=1&alert_form_token=64181f62...
GET 该地址                             -> 200
alertPolicyModal data-auto-open="true"  页面显示「告警策略未保存，请检查配置。」
```

`alert_form_token` 对的是 session 里的 `alert_form_failure`：只认这一次提交，刷新后 token 不匹配就不再回放旧错误。保存成功走同一套，只是参数换成 `alert_policy=<新id>`，让弹窗停在新存的条目上而不是「新建」空表单。

### 通知链接为什么不是弹窗

告警通知里发出去的是 `/alerts/<uuid>/` 和 `/tasks/<uuid>/`，打开的是独立详情页（`resource_detail.mjs`，仍是 Vue，不是旧的服务端模板）。站内点「查看详情」则走 `data-detail-modal` 打开 `genericDetailModal`，URL 不变。

两条通道共用同一个 `detail_url`，是 `static/app/js/common/detail_modal.js` 里写明的设计：弹窗是页面内部行为，外部深链直接访问详情页。理由是要给邮件、钉钉、飞书的收件人一个能独立打开、能转发、不依赖先前页面状态的地址；弹窗式 URL 要求先登录再进列表页再拉数据，更慢也更脆。

## 已知取舍

- 迁移期间同一个功能可能同时存在表单 POST 与 REST 两条写路径（例如维护窗口建删）。两条路径共用 `create_windows` 这类 service 函数，不会各写一份校验；全部迁完后删掉表单路径。
- 注水 JSON 让首屏和数据来源是两份表达（模板注水 / REST 列表），但都由同一个 payload 函数产生，字段不会漂移。
- 暂不做前端路由（`vue-router`）。页面之间的跳转仍是整页导航；只有页内交互走 REST。理由：`common/urls.py` 里的 111 条路由多数依赖服务端权限与上下文，改成前端路由会把权限判断搬到客户端，得不偿失。

## IP 台账的入口

台账不再占主导航，入口在拓扑页工具栏的「IP 台账」：在页内抽屉打开，抽屉按
`/network/ip/?fragment=ledger` 取台账那一块，不再跳新标签。独立页 `/network/ip/`
仍可直接访问，是整页 Vue。

## IP 查询的两级来源

先在图上的节点里找（IP、名称），没命中再打 `/operations/ip-lookup/?q=`，
那里直接查四张资产表。图上只画主干和部分终端，未绘制不等于不存在；
ARP 台账来自巡检被动观察，没采到时是空的，不能当唯一依据。

## 表格的全选与勾选

`components/workspace_table.mjs` 是域对象、PC 日志、任务、记录等页共用的表格组件
（`pages/records_table.mjs`、`pages/domain_objects_table.mjs` 是它的薄包装）。
`selectAttr` 有值时渲染行首勾选框，「全选 / 反选」在工具栏里；`selectAttr` 为空
则整列不出现。工作区这类整页 Vue 的工具栏是客户端渲染的，检查要走 DOM；
服务端骨架页的工具栏由 `common/table_workspace.html` 渲染，按钮本来就在响应正文里。
