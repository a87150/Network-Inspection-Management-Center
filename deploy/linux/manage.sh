#!/usr/bin/env bash
# Operate the deployed Web and Worker systemd units (status/start/stop/restart/probe/logs).
#
#   sudo bash deploy/linux/manage.sh status
#   sudo bash deploy/linux/manage.sh restart
#   sudo bash deploy/linux/manage.sh logs web 200
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PYTHON="$ROOT/.venv/bin/python"
ENV_FILE="${ENV_FILE:-$ROOT/.env}"

# --env-file 与 install.sh 同名同义：用自定义路径装出来的实例，这里也要能找到那个文件。
while [[ $# -gt 0 ]]; do
    case "$1" in
        --env-file) ENV_FILE="${2:?--env-file needs a path}"; shift 2 ;;
        --env-file=*) ENV_FILE="${1#*=}"; shift ;;
        *) break ;;
    esac
done

action="${1:-status}"
target="${2:-both}"
tail_n="${3:-80}"

case "$target" in
    both) roles=(web worker) ;;
    web|worker) roles=("$target") ;;
    *) echo "Unknown role: $target" >&2; exit 2 ;;
esac

unit() { printf 'network-inspection-%s.service\n' "$1"; }

status_one() {
    local u active enabled
    u="$(unit "$1")"
    if ! systemctl cat "$u" >/dev/null 2>&1; then
        printf '%-8s %-34s %s\n' "$1" "$u" 'missing'
        return 1
    fi
    active="$(systemctl is-active "$u" 2>/dev/null || true)"
    enabled="$(systemctl is-enabled "$u" 2>/dev/null || true)"
    printf '%-8s %-34s %-10s %s\n' "$1" "$u" "$active" "$enabled"
}

case "$action" in
    status)
        found=0
        for role in "${roles[@]}"; do
            status_one "$role" && found=1
        done
        if [[ "$found" == 0 ]]; then
            echo 'No deployment found. Run deploy/linux/install.sh first.' >&2
            exit 1
        fi
        ;;
    start)
        # 只按给定角色启动。start 不该顺带重启已经在跑的实例。
        for role in "${roles[@]}"; do systemctl start "$(unit "$role")"; done
        sleep 3
        for role in "${roles[@]}"; do status_one "$role" || true; done
        ;;
    restart)
        # 与 Windows 版一致：只重启第 2 个参数点名的角色，别把在线 Web 一起踢掉。
        for role in "${roles[@]}"; do systemctl restart "$(unit "$role")"; done
        sleep 3
        for role in "${roles[@]}"; do status_one "$role" || true; done
        ;;
    stop)
        # 按给定角色停；both 时先 Worker 后 Web，让排障时 Web 还能回一句「正在停」。
        for role in "${roles[@]}"; do systemctl stop "$(unit "$role")"; done
        ;;
    enable)
        for role in "${roles[@]}"; do systemctl enable "$(unit "$role")"; done
        ;;
    disable)
        for role in "${roles[@]}"; do systemctl disable "$(unit "$role")"; done
        ;;
    probe)
        "$PYTHON" -m deploy.setup probe --env-file "$ENV_FILE"
        ;;
    logs)
        # both 没有对应的日志文件，与 Windows 版一致落到 web，否则排障第一条命令就报错。
        which="$target"; [[ "$which" == both ]] && which=web
        log="$ROOT/runtime/deployment/logs/$which.log"
        [[ -f "$log" ]] || { echo "No log yet: $log" >&2; exit 1; }
        tail -n "$tail_n" "$log"
        ;;
    *)
        echo "Usage: manage.sh {status|start|stop|restart|enable|disable|probe|logs} [web|worker|both] [lines] [--env-file PATH]" >&2
        exit 2
        ;;
esac
