# 操作审计与登录日志

[返回项目首页](../README.md)

一张表 `AuditLog`（`net/models/audit.py`）同时装两类记录，用 `category` 区分：

- `login`：登录成功、登录失败、账号或来源被锁时拦下（`login_success` / `login_failed` / `login_locked`）
- `operation`：所有带副作用的请求（POST / PUT / PATCH / DELETE）

放在同一张表里，是因为排查时总是一起看：这个 IP 刚才干了什么，既要看它登没登进来，也要看它进来之后改了哪些东西。

## 在哪看

Django admin → 审计日志（`/admin/net/auditlog/`）。列表支持按类别、结果、动作筛选，也能按账号、IP、路径、视图名搜索。**只读**：不能新增、编辑、删除——能改的审计日志等于没有审计。

前台没有页面，这是有意的：审计是运维取证手段，不是业务功能。

## 开关与保留期

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `NET_AUDIT_LOG_ENABLED` | 开 | 关掉后一条都不写，业务完全不受影响 |
| `NET_AUDIT_LOG_RETENTION_DAYS` | 180 | 超过这个天数的记录由 Worker 维护循环清理；填 0 表示不清理 |

对应 `settings.py` 的 `NET_AUDIT_LOG_ENABLED` / `NET_AUDIT_LOG_RETENTION_DAYS`。

## 只记字段名，不记值

审计表里存的是**提交字段的名字**（`fields` 列），不是值。表单里有账号密码、AI API 密钥、域控绑定口令、设备凭据——原本只有运维知道这些，抄进审计表等于让出事时翻日志的人也能看到。

名字里带 `password` / `secret` / `token` / `api_key` 之类的字段，连名字都不记。

代价是：知道有人改了巡检配置里的哪些字段，但不知道从 4 改成了 8。要拿到这种细节，得在具体视图里显式调 `audit.record(..., note=...)` 写业务语义。

## 审计失败不影响业务

`index/common/audit.py` 里所有异常都被吞掉，包括数据库不可用：审计是取证手段，不是登录或保存的前提。写失败会往 `index.audit` logger 记一条异常，便于发现审计本身坏了。

## 已知限制

- 中间件只记**结果**（哪个视图、状态码、成没成），不记业务语义。
- `login` / `logout` 由登录视图自己记，中间件跳过，避免一次登录落两条。
- AI 问答（`/api/ai/`）不进通用审计：问答是高频操作，问题内容属于对话，不是要审计的改动。
- PC 日志上传（`pc_log_upload`）用独立的上传令牌，没有会话用户，不在审计范围内。
- 只记 `REMOTE_ADDR`，不解析 `X-Forwarded-For`。反向代理后面所有记录都是代理地址——和登录限流用的是同一个来源，两者能对上。

## 时区表：admin 日期分组的前提

审计日志的 admin **没有**设 `date_hierarchy`。原因不在审计本身：`date_hierarchy` 挂 `DateTimeField` 时 MariaDB 会走 `CONVERT_TZ`，而数据库没装时区表时命名时区一律返回 NULL（启动时的 `net.W001` 警告），整个列表页直接 500。

`net/admin/` 下另有约 20 处同样写法（`tasks.py`、`domain.py`、`records.py`、`assets.py`），也受同一个前提影响。这件事正确的修法是给数据库装时区表，而不是逐个摘掉 `date_hierarchy`：

```bash
# Linux
mariadb-tzinfo-to-sql /usr/share/zoneinfo | mysql -u root mysql
```

**导入后必须重启数据库服务。** `FLUSH TABLES`、`FLUSH TABLES mysql.time_zone*`、`FLUSH STATUS` 都清不掉 mysqld 进程里那个「时区表不可用」的缓存状态——本项目实测过，插完 598 个时区、28364 个转换点、2662 种类型之后 `CONVERT_TZ` 依然返回 NULL，重启后才生效。

验证：

```sql
SELECT CONVERT_TZ('2026-01-01 12:00:00','UTC','Asia/Shanghai');
-- 期望 2026-01-01 20:00:00；返回 NULL 就是还没生效
```

Windows 版 MariaDB 自带的 `mariadb-tzinfo-to-sql` / `mysql_tzinfo_to_sql` 在实测中打不开任何时区文件（对每个文件报 `not regular file`，单文件模式和短路径同样失败）。Windows 上用项目自带的生成器：

```powershell
tmp\venv\Scripts\python.exe deploy/tzinfo_to_sql.py
mysql -u root -p mysql < tmp/tz_full.sql
```

它按 RFC 8536 解 `tzdata` 包里的 TZif。两个容易踩的点：`time_zone` 表是**每个时区一行** `(Time_zone_id, Use_leap_seconds)`，只插一行时 MariaDB 会在错误日志里报 `Can't find description of time zone '<id>'` 而导入本身是「成功」的；`tzdata` 是 slim 格式，未来夏令时规则在 footer 的 POSIX TZ 字符串里而 MariaDB 不解析，所以生成器会用 `zoneinfo` 把 2007 年之后的转换点补出来，否则有夏令时的时区在「现在」会差一小时。

若不想装时区表，另一条路是把 `settings.TIME_ZONE` 改成固定偏移 `+08:00`——固定偏移不走时区表，中国没有夏令时所以语义等价，但这是全局时区配置，改之前要确认没有别处依赖 `Asia/Shanghai` 这个名字。
