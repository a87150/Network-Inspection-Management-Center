# Linux / systemd 部署

在固定的项目目录（例如 `/opt/net-inspection`）执行：

```bash
sudo bash deploy/linux/install.sh
```

脚本安装系统和项目依赖，复用配置，以低权限账号运行两个 systemd 服务。准备 PostgreSQL 或 MariaDB/MySQL 数据库；需要发行版提供 Python 3.12+，或通过 `--python` 指定已安装解释器。

安装后用 `deploy/linux/manage.sh` 做日常运维（`status` / `start` / `stop` / `restart` / `probe` / `logs`），用法见[一键部署说明](../../README.md#linux--systemd)。

本目录的 `environment.example` 是配置样例；unit 由安装脚本按实际 checkout 目录现场生成，仓库里不再保留固定路径的 `.service` 副本——那种副本会绕过 `deploy.service` 的角色锁（重复 Worker 会抢同一批任务）、把日志写到 `/var/log` 而不是 `runtime/deployment/logs`，还会随脚本改动悄悄漂移。已有手工 unit 不会被静默替换。

安装脚本生成的 unit 长这样（路径与账号取自本次安装）：

```
ExecStart="<checkout>/.venv/bin/python" -u -m deploy.service web|worker --env-file "<checkout>/.env"
StandardOutput=journal
```
