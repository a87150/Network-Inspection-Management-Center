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
if ((INSTALL_PACKAGES)); then
    if command -v apt-get >/dev/null; then
        apt-get update
        apt-get install -y python3 python3-venv python3-dev build-essential pkg-config default-libmysqlclient-dev iputils-ping
    elif command -v dnf >/dev/null; then
        dnf install -y python3 python3-devel python3-pip gcc pkgconf-pkg-config mariadb-connector-c-devel iputils
    else
        echo 'Install Python 3.12+, venv, development headers, pkg-config, MariaDB client headers and ping; rerun with --skip-system-packages.' >&2
        exit 1
    fi
fi
"$PYTHON" -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required (Ubuntu 24.04+/Debian 13+, or use --python)."'
"$PYTHON" -m deploy.setup processes
if [[ ! -x .venv/bin/python ]]; then "$PYTHON" -m venv .venv; fi
.venv/bin/python -c 'import sys; assert sys.version_info >= (3,12), "Existing .venv is too old; choose a fresh checkout/compatible environment."'
.venv/bin/python -m pip install -r requirements.lock.txt
ARGS=(--env-file "$ENV_FILE")
((NON_INTERACTIVE == 0)) || ARGS+=(--non-interactive)
.venv/bin/python -m deploy.setup configure "${ARGS[@]}"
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
