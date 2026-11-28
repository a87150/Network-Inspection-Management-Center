"""Package the Windows collector with a prebuilt, resource-validating host."""
from hashlib import sha256
from pathlib import Path
import os
import subprocess

from net.scripts import artifacts


HOST_DIRECTORY = artifacts.HOST_DIRECTORY
PREBUILT_HOST = HOST_DIRECTORY / 'PCCollectorHost.exe'
HOST_TEMPLATE = Path(__file__).with_name('templates') / 'PCCollectorHost.cs'
MAGIC = b'PCCOLV02'
# Updated by the reproducible Windows build command whenever the host changes.
PREBUILT_HOST_SHA256 = '22887c5443aa6734adc4b3524f6ee482995d1ef8078acec4bde8d622205978aa'



def _u64(value: int) -> bytes:
    return value.to_bytes(8, 'little', signed=False)


def package_collector(host: bytes, script: bytes, library: bytes) -> bytes:
    """Append a checksummed collector payload to the generic PE host.

    Windows PE loaders ignore an overlay, so a web server only appends public
    terminal configuration and never needs a C# compiler.
    """
    if not host.startswith(b'MZ'):
        raise ValueError('预构建采集宿主无效，请恢复官方 PCCollectorHost.exe。')
    payload = (_u64(len(script)) + _u64(len(library)) + sha256(script).digest()
               + sha256(library).digest() + script + library)
    return host + payload + MAGIC + _u64(len(payload)) + sha256(payload).digest()


def prebuilt_host() -> bytes:
    """Read the versioned generic host and reject a changed deployment artifact.

    本地缺失时由 artifacts 按 PC_COLLECTOR_BASE_URL 兜底拉取并校验摘要，
    与 manage.py fetch_pc_collector 用的是同一个地址与同一份固定摘要。
    """
    return artifacts.ensure(PREBUILT_HOST, PREBUILT_HOST_SHA256)


def build_prebuilt_host(output: Path = PREBUILT_HOST) -> str:
    """Windows release-maintenance command; never called by web downloads.

    Replacing the artifact also drops the in-process copy artifacts cached.
    """
    windows = Path(os.environ.get('WINDIR', r'C:\\Windows'))
    compiler = windows / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not compiler.is_file():
        compiler = windows / 'Microsoft.NET' / 'Framework' / 'v4.0.30319' / 'csc.exe'
    if os.name != 'nt' or not compiler.is_file():
        raise ValueError('构建通用 EXE 宿主需要 Windows 上的 .NET Framework 4 编译器。')
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run([str(compiler), '/nologo', '/target:exe', '/platform:anycpu',
                                 '/reference:System.IO.Compression.dll', '/out:' + str(output),
                                 str(HOST_TEMPLATE)],
                                capture_output=True, timeout=60,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('通用 EXE 宿主构建失败或超时，请检查编译环境。') from exc
    if result.returncode or not output.is_file():
        raise ValueError('通用 EXE 宿主构建失败，请检查 .NET Framework 编译器与宿主源文件。')
    artifacts.forget()
    return sha256(output.read_bytes()).hexdigest()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Build the generic PC collector host on Windows.')
    parser.add_argument('--build-host', action='store_true')
    arguments = parser.parse_args()
    if not arguments.build_host:
        parser.error('use --build-host')
    print(build_prebuilt_host())
