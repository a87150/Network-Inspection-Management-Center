#!/usr/bin/env bash
# Production deployment for systemd Linux. Run from a stable checkout, e.g. /opt/net-inspection.
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
ENV_FILE="$ROOT/.env"
PYTHON="python3"
SERVICE_USER="net-inspection"
INSTALL_PACKAGES=1
NON_INTERACTIVE=0
PREPARE_ONLY=0
usage() {
    echo "Usage: sudo bash deploy/linux/install.sh [--env-file /path/.env] [--python python3] [--skip-system-packages] [--non-interactive] [--prepare-only]"
}
while (($#)); do
    case "$1" in
        --env-file|--python)
            (($# >= 2)) || { usage; exit 2; }
            if [[ "$1" == --env-file ]]; then ENV_FILE="$2"; else PYTHON="$2"; fi
            shift 2 ;;
        --skip-system-packages) INSTALL_PACKAGES=0; shift ;;
        --non-interactive) NON_INTERACTIVE=1; shift ;;
        --prepare-only) PREPARE_ONLY=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage; exit 2 ;;
    esac
done
[[ $EUID == 0 ]] || { echo 'Run with sudo/root.' >&2; exit 1; }
[[ -d /run/systemd/system ]] || { echo 'This script requires systemd; containers/WSL without systemd are unsupported.' >&2; exit 1; }
ENV_FILE="$(realpath -m -- "$ENV_FILE")"
if [[ "$ROOT$ENV_FILE" =~ [\"\%\$\\] || "$ROOT$ENV_FILE" == *$'\n'* ]]; then
    echo 'Deployment paths must not contain quotes, backslashes, $, % or newlines.' >&2; exit 1
fi
cd -- "$ROOT"
exec 9>/run/lock/net-inspection-deploy.lock
flock -n 9 || { echo 'Another installation is running.' >&2; exit 1; }
OWNER="# Managed by NetInspection installer: $ROOT"
UNITS=(network-inspection-web.service network-inspection-worker.service)
# 所有权校验看文件本身，不看 systemctl show。后者只反映已加载的 unit：运维手工放的
# 同名 unit，或从备份恢复后还没 daemon-reload 的，FragmentPath 返回空 → 旧写法跳过校验 →
# 下面直接截断覆盖，唯一一份手工配置没了。
UNIT_DIR="/etc/systemd/system"
for unit in "${UNITS[@]}"; do
    path="$UNIT_DIR/$unit"
    if [[ -e "$path" ]] && ! grep -Fxq -- "$OWNER" "$path"; then
        echo "Existing unit $path belongs to another/manual deployment. Move it aside before installing." >&2; exit 1
    fi
done
# Only stop units owned by this installer; never kill an unrelated process.
for unit in network-inspection-worker.service network-inspection-web.service; do
    if [[ -e "$UNIT_DIR/$unit" ]]; then systemctl disable "$unit" || true; systemctl stop "$unit" || true; fi
done
# 记下安装前的开机自启状态，装完按原样恢复运维手工做过的决定（比如为排障停用了 Worker）。
declare -A WAS_ENABLED=()
for unit in network-inspection-web.service network-inspection-worker.service; do
    if systemctl is-enabled --quiet "$unit" 2>/dev/null; then WAS_ENABLED[$unit]=1; else WAS_ENABLED[$unit]=0; fi
done
# 系统包按数据库后端选：只有 mysql 后端才要 MySQL/MariaDB 的客户端开发头文件。
# Linux 上 mysqlclient 只发布源码包（只有 Windows 有轮子），缺头文件 pip 编不出来；
# postgresql 走 psycopg 的二进制 wheel，sqlite 用标准库，都不碰本地头文件。
# DB_ENGINE 的读法和 deploy/setup.py 一致：环境变量优先，其次是环境文件。
# 全新安装这一刻环境文件还没生成（人机配置在下面、装包之后才跑），此时按 settings
# 的默认值 postgresql 处理；向导里真选了 mysql，配置写完之后再补装（见下面）。
engine_from_env_file() {
    [[ -f "$ENV_FILE" ]] || { printf 'postgresql\n'; return 0; }
    local engine
    # 只认真正的赋值行：.env.example 里那种 `# DB_ENGINE=mysql` 注释行不算。
    engine="$(sed -n "s/^[[:space:]]*DB_ENGINE[[:space:]]*=[[:space:]]*['\"]\{0,1\}\([A-Za-z]*\).*/\1/p" "$ENV_FILE" | tail -n 1)"
    engine="${engine,,}"
    printf '%s\n' "${engine:-postgresql}"
}

db_engine() {
    local engine="${DB_ENGINE:-}"
    [[ -n "$engine" ]] || { engine_from_env_file; return 0; }
    printf '%s\n' "${engine,,}"
}

# 头文件的包名在 apt 与 dnf 上不同；调用前已确认装的是哪个包管理器。
install_mysql_client_devel() {
    if command -v apt-get >/dev/null; then
        apt-get install -y default-libmysqlclient-dev
    else
        dnf install -y mariadb-connector-c-devel
    fi
}

NEED_MYSQL_CLIENT=0
[[ "$(db_engine)" != mysql ]] || NEED_MYSQL_CLIENT=1
if ((INSTALL_PACKAGES)); then
    if command -v apt-get >/dev/null; then
        PACKAGES=(python3 python3-venv python3-dev build-essential pkg-config iputils-ping)
        ((NEED_MYSQL_CLIENT == 0)) || PACKAGES+=(default-libmysqlclient-dev)
        apt-get update
        apt-get install -y "${PACKAGES[@]}"
    elif command -v dnf >/dev/null; then
        PACKAGES=(python3 python3-devel python3-pip gcc pkgconf-pkg-config iputils)
        ((NEED_MYSQL_CLIENT == 0)) || PACKAGES+=(mariadb-connector-c-devel)
        dnf install -y "${PACKAGES[@]}"
    else
        MESSAGE='Install Python 3.12+, venv, development headers, pkg-config and ping'
        ((NEED_MYSQL_CLIENT == 0)) || MESSAGE='Install Python 3.12+, venv, development headers, pkg-config, MySQL/MariaDB client headers and ping'
        echo "$MESSAGE; rerun with --skip-system-packages." >&2
        exit 1
    fi
fi
"$PYTHON" -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required (Ubuntu 24.04+/Debian 13+, or use --python)."'
"$PYTHON" -m deploy.setup processes
if [[ ! -x .venv/bin/python ]]; then "$PYTHON" -m venv .venv; fi
.venv/bin/python -c 'import sys; assert sys.version_info >= (3,12), "Existing .venv is too old; choose a fresh checkout/compatible environment."'
ARGS=(--env-file "$ENV_FILE")
((NON_INTERACTIVE == 0)) || ARGS+=(--non-interactive)
# 先配置再装 Python 依赖：全新安装的 .env 是这一步交互写出来的，装包时只知道默认
# 后端；这里读到最终的后端，才能决定要不要为 mysqlclient 补头文件。
.venv/bin/python -m deploy.setup configure "${ARGS[@]}"
FINAL_ENGINE="$(engine_from_env_file)"
if [[ "$FINAL_ENGINE" == mysql ]]; then
    if ((NEED_MYSQL_CLIENT == 0)); then
        if ((INSTALL_PACKAGES)); then
            install_mysql_client_devel
        else
            echo 'DB_ENGINE=mysql: mysqlclient needs MySQL/MariaDB client headers (default-libmysqlclient-dev / mariadb-connector-c-devel); the pip step below fails without them.' >&2
        fi
    fi
    .venv/bin/python -m pip install -r requirements.lock.txt
else
    # postgresql/sqlite 不装 mysqlclient：它在 Linux 上只有源码包，装了就得连带上面
    # 刚跳过的头文件和编译器。锁文件里的其它条目照旧全量安装。
    TRIMMED_LOCK="$(mktemp)"
    trap 'rm -f -- "$TRIMMED_LOCK"' EXIT
    grep -v '^mysqlclient' requirements.lock.txt >"$TRIMMED_LOCK"
    .venv/bin/python -m pip install -r "$TRIMMED_LOCK"
fi
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin "$SERVICE_USER"
fi
[[ "$(id -u "$SERVICE_USER")" != 0 ]] || { echo "Refusing a service account with UID 0." >&2; exit 1; }
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
chown root:"$SERVICE_GROUP" "$ENV_FILE"
chmod 640 "$ENV_FILE"
install -d -m 0750 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$ROOT/runtime/deployment" "$ROOT/runtime/deployment/logs" "$ROOT/runtime/deployment/staticfiles"
# Run setup as the real service user: validates file/key/DB access before enabling services.
runuser -u "$SERVICE_USER" -- "$ROOT/.venv/bin/python" -m deploy.setup preflight "${ARGS[@]}"
runuser -u "$SERVICE_USER" -- "$ROOT/.venv/bin/python" -m deploy.setup prepare "${ARGS[@]}"
if ((PREPARE_ONLY)); then
    # 只是演练时不该把生产留在 disabled：把刚才停掉的两个角色按原状恢复。
    for unit in network-inspection-web.service network-inspection-worker.service; do
        if [[ "${WAS_ENABLED[$unit]:-0}" == 1 ]]; then systemctl enable "$unit" || true; fi
    done
    echo 'Prepared. No systemd units started; enabled state restored to what it was before.'
    echo 'Start them with: systemctl enable --now network-inspection-web network-inspection-worker'
    exit 0
fi
for role in web worker; do
    unit="/etc/systemd/system/network-inspection-$role.service"
    kill_signal=SIGTERM
    [[ "$role" != web ]] || kill_signal=SIGINT
    # 内容即将改变时留一份副本：这个文件是运维排障时的第一手材料。
    if [[ -e "$unit" ]] && ! grep -Fxq -- "$OWNER" "$unit"; then
        echo "Refusing to overwrite an unowned unit at $unit." >&2; exit 1
    fi
    if [[ -e "$unit" ]]; then cp -p -- "$unit" "$unit.bak"; fi
    cat >"$unit" <<EOF
$OWNER
[Unit]
Description=Network Inspection $role
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_GROUP
WorkingDirectory="$ROOT"
Environment=PYTHONUTF8=1
Environment=PYTHONUNBUFFERED=1
ExecStart="$ROOT/.venv/bin/python" -u -m deploy.service $role --env-file "$ENV_FILE"
Restart=on-failure
RestartSec=5
KillSignal=$kill_signal
KillMode=control-group
TimeoutStopSec=120
UMask=0077
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
    chmod 644 "$unit"
done
systemctl daemon-reload
# On any failed start, leave both roles stopped; avoid an unnoticed live worker.
trap 'rc=$?; systemctl disable network-inspection-worker network-inspection-web || true; systemctl stop network-inspection-worker network-inspection-web || true; echo "Deployment failed. Inspect journalctl -u network-inspection-web and runtime/deployment/logs." >&2; exit "$rc"' ERR
systemctl start network-inspection-web
runuser -u "$SERVICE_USER" -- "$ROOT/.venv/bin/python" -m deploy.setup probe "${ARGS[@]}"
systemctl start network-inspection-worker
sleep 3
systemctl is-active --quiet network-inspection-web
systemctl is-active --quiet network-inspection-worker
# 装完按安装前的状态恢复自启：运维为排障手工 disable 过 Worker 的话，重跑安装不该把这个决定覆盖掉。
for unit in network-inspection-web.service network-inspection-worker.service; do
    if [[ "${WAS_ENABLED[$unit]:-0}" == 1 ]]; then
        systemctl enable "$unit"
    else
        echo "Left $unit disabled (it was disabled before this run)."
        echo "  enable it with: systemctl enable $unit"
    fi
done
trap - ERR
echo "Deployment complete. Configuration: $ENV_FILE"
echo "Logs: $ROOT/runtime/deployment/logs"
echo 'Allow the configured web port only for the intended network; no firewall rules were changed.'
