"""Pinned official CPU sensor dependencies."""
import io
import json
from pathlib import Path
import zipfile

from net.scripts import artifacts

DIRECTORY = artifacts.HOST_DIRECTORY

def manifest():
    return json.loads((DIRECTORY / 'sensors.json').read_text(encoding='utf-8'))

def verified_bytes(path, expected):
    """读本地产物并按固定摘要校验；缺失时走 artifacts 的统一兜底。"""
    return artifacts.ensure(path, expected)

def sensor_bundle():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, digest in sorted(manifest()['files'].items()):
            if Path(name).name != name or not name.endswith('.dll'):
                raise ValueError('硬件依赖文件名无效')
            entry = zipfile.ZipInfo(name, (2026, 2, 14, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, verified_bytes(DIRECTORY / 'sensors' / name, digest))
    return buffer.getvalue()
