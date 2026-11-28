"""采集发布产物的统一取用入口。

三个二进制（PCCollectorHost.exe、PawnIO_setup.exe、传感器 DLL）不进 Git：每次重编译
都会膨胀且无法 diff。部署期由 `manage.py fetch_pc_collector` 按 PC_COLLECTOR_BASE_URL
一次补齐，这是正常情况下唯一的下载入口。

这里额外给一层运行时兜底：产物缺失时按同一个 PC_COLLECTOR_BASE_URL 拉取，并且照样
按固定 SHA256 校验。兜底不是为了替代那条命令——忘了跑命令的新部署点会在这里拿到
明确的中文提示，而不是一个空文件。地址永远来自运维配置，摘要永远是代码里的常量，
两者都不受请求内容影响。
"""
from hashlib import sha256
from pathlib import Path
import os
import urllib.request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit


HOST_DIRECTORY = Path(__file__).resolve().parents[2] / 'agents' / 'pc' / 'windows'
BASE_URL_ENVIRONMENT = 'PC_COLLECTOR_BASE_URL'
DOWNLOAD_TIMEOUT = 60
# 已下载且校验通过的字节，按 (相对路径) 缓存；同一进程内不重复拉取。
_CACHE = {}


def _base_url() -> str:
    value = os.environ.get(BASE_URL_ENVIRONMENT, "").strip()
    if value:
        return value.rstrip('/')
    try:
        from django.conf import settings

        return str(getattr(settings, 'PC_COLLECTOR_BASE_URL', '') or '').rstrip('/')
    except Exception:
        return ""


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(HOST_DIRECTORY.resolve()).as_posix()
    except ValueError:
        return path.name


def _download(path: Path, digest: str) -> bytes:
    base = _base_url()
    if not base:
        raise ValueError(
            '采集依赖缺失且未配置 PC_COLLECTOR_BASE_URL：本机缺少 %s。'
            '请先执行 manage.py fetch_pc_collector 补齐发布产物，'
            '或把该文件放回 %s。' % (path, HOST_DIRECTORY)
        )
    url = base + '/' + _relative(path)
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError(
            'PC_COLLECTOR_BASE_URL 不是可下载的 HTTP(S) 地址：当前值为 %r，'
            '请改成以 http:// 或 https:// 开头、带主机名的发布产物目录。' % base
        )
    try:
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT) as response:
            data = response.read()
    except HTTPError as exc:
        raise ValueError(
            '拉取采集依赖失败：%s 返回 HTTP %d，本机仍然缺少 %s。'
            '请确认该地址上存在这个文件，或直接执行 manage.py fetch_pc_collector。'
            % (url, exc.code, path)
        ) from exc
    except (URLError, OSError) as exc:
        raise ValueError(
            '拉取采集依赖失败：无法连接 %s（%s），本机仍然缺少 %s。'
            '请检查网络、代理与该地址的可达性，或执行 manage.py fetch_pc_collector。'
            % (url, exc, path)
        ) from exc
    actual = sha256(data).hexdigest()
    if actual != digest.lower():
        raise ValueError(
            '采集依赖校验失败：%s 的 SHA256 为 %s，与要求的 %s 不一致，已丢弃该内容。'
            '请确认地址指向与本版本配套的发布产物。' % (url, actual, digest)
        )
    return data


def ensure(path: Path, digest: str) -> bytes:
    """读本地产物并校验；本地缺失时按 PC_COLLECTOR_BASE_URL 拉取，仍然校验。"""
    if not digest:
        raise ValueError('采集依赖缺少校验值：%s' % path.name)
    key = _relative(path)
    if key in _CACHE:
        return _CACHE[key]
    try:
        data = path.read_bytes()
    except OSError:
        data = _download(path, digest)
        _CACHE[key] = data
    actual = sha256(data).hexdigest()
    if actual != digest.lower():
        raise ValueError('采集依赖校验失败：%s（期望 %s，实际 %s）' % (path.name, digest, actual))
    return data


def forget() -> None:
    """清掉进程内缓存；重建产物后调用，否则会继续用旧的字节。"""
    _CACHE.clear()
