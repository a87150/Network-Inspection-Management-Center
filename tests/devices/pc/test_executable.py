import json
from pathlib import Path
import subprocess
import tempfile
import hashlib
import unittest
from unittest import TestCase
from unittest.mock import MagicMock, patch
import io
import os
from urllib.error import HTTPError, URLError
from tests.powershell import requires_powershell
from net.scripts import artifacts, executable, sensors
from net.scripts.sensors import sensor_bundle
from net.scripts.executable import PREBUILT_HOST, package_collector, prebuilt_host


# 发布产物不进仓库：干净克隆里没有二进制，这些用例跳过而不是判失败。
requires_prebuilt_host = unittest.skipUnless(
    PREBUILT_HOST.is_file(), '缺少发布产物：先执行 manage.py fetch_pc_collector',
)

class CollectorPackageTests(TestCase):
    def test_prebuilt_host_carries_verified_script_and_library_without_compiling(self):
        host = b'MZ-prebuilt-host'
        script = b'Write-Output preview'
        library = b'fixture-library'
        package = package_collector(host, script, library)

        self.assertTrue(package.startswith(host))
        self.assertEqual(package[-48:-40], b'PCCOLV02')
        self.assertEqual(int.from_bytes(package[-40:-32], 'little'), len(package) - len(host) - 48)
        self.assertEqual(package[-32:], hashlib.sha256(package[len(host):-48]).digest())
        self.assertIn(script, package)
        self.assertIn(library, package)


@requires_powershell
class ExecutableTests(TestCase):
    def run_host(self, path, *arguments):
        try:
            return subprocess.run([str(path), *arguments], capture_output=True, timeout=30)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 225:
                self.skipTest('Windows security blocked the generated test executable (WinError 225); protection was left enabled')
            raise

    @requires_prebuilt_host
    def test_real_host_preserves_preview_args_and_child_failure_without_collection(self):
        source = """[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'LibreHardwareMonitorLib.dll'))) { throw 'DLL missing' }
if ($args -contains '-Preview') { @{preview='ok';runtime=$PSVersionTable.PSEdition} | ConvertTo-Json -Compress; exit 0 }
if ($args -contains '-PackageSelfTest') { @{self_test='ok';runtime=$PSVersionTable.PSEdition} | ConvertTo-Json -Compress; exit 0 }
[Console]::Error.WriteLine('fixture failure'); exit 23
"""
        from net.scripts.executable import package_collector
        exe = package_collector(prebuilt_host(), source.encode('utf-8-sig'),
                                sensor_bundle())
        with tempfile.TemporaryDirectory(prefix='pc-host-test-') as directory:
            path = Path(directory) / 'collector with space.exe'
            path.write_bytes(exe)
            result = self.run_host(path, '-Preview')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'preview':'ok', 'runtime':'Desktop'})
            result = self.run_host(path, '--self-test')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'self_test':'ok', 'runtime':'Desktop'})
            self.assertEqual(list(Path(directory).iterdir()), [path])

    @requires_prebuilt_host
    def test_generated_collector_self_test_has_no_powershell_encoding_error(self):
        from types import SimpleNamespace
        from net.scripts.generator import generate_pc_script
        saved = SimpleNamespace(adding=False)
        profile = SimpleNamespace(_state=saved, pk=1, kms_servers=[])
        origin = SimpleNamespace(_state=saved, pk=1, endpoint_url='https://monitor.example.invalid/api/pc/logs/', get_token=lambda: 'test-token-with-at-least-thirty-two-characters')
        script = generate_pc_script(profile, origin, 'windows')
        library = sensor_bundle()
        with tempfile.TemporaryDirectory(prefix='pc-generated-self-test-') as directory:
            path = Path(directory) / 'PCCollector.exe'
            path.write_bytes(package_collector(prebuilt_host(), script.as_bytes(), library))
            result = self.run_host(path, '--self-test')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, b'')
            self.assertEqual(json.loads(result.stdout)['status'], 'ok')


    @requires_prebuilt_host
    def test_host_rejects_dependency_path_traversal(self):
        import zipfile
        from net.scripts.executable import prebuilt_host
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('../outside.dll', b'invalid')
        package = package_collector(prebuilt_host(), b'throw "must not execute"', bundle.getvalue())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'invalid.exe'
            path.write_bytes(package)
            result = self.run_host(path, '--self-test')
            self.assertEqual(result.returncode, 1)
            self.assertIn(b'Invalid sensor dependency path', result.stderr)


LOCAL_HOST_URL = 'https://mirror.example.invalid/pc/'
MIRRORED_HOST = b'MZ-prebuilt-host-from-mirror'


class ArtifactSourceTests(TestCase):
    """产物字节的来源顺序：本地文件优先，缺失才按 PC_COLLECTOR_BASE_URL 拉取并校验。

    拉取入口只有一个（net/scripts/artifacts.py），宿主和传感器依赖共用，
    所以这里也顺带锁住 verified_bytes 走的是同一条路。
    """

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='pc-artifact-source-')
        self.addCleanup(directory.cleanup)
        self.local = Path(directory.name) / 'PCCollectorHost.exe'
        artifacts.forget()
        self.addCleanup(artifacts.forget)
        patcher = patch('net.scripts.artifacts.HOST_DIRECTORY', Path(directory.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ensure(self, digest=None):
        return artifacts.ensure(self.local, digest or executable.PREBUILT_HOST_SHA256)

    def test_local_file_wins_over_configured_download(self):
        self.local.write_bytes(self.local_host())
        with patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': LOCAL_HOST_URL}), \
                patch('urllib.request.urlopen') as urlopen:
            self.assertEqual(self._ensure(), self.local_host())
        urlopen.assert_not_called()

    @staticmethod
    def local_host():
        # 用真实常量对应的字节没法伪造，这里直接读仓库里的真产物；缺了就跳过。
        if not executable.PREBUILT_HOST.is_file():
            raise unittest.SkipTest('本机没有 PCCollectorHost.exe')
        return executable.PREBUILT_HOST.read_bytes()

    def test_missing_file_without_base_url_reports_unconfigured_deployment(self):
        with (
            patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': ''}),
            self.assertRaises(ValueError) as caught,
        ):
            self._ensure()
        message = str(caught.exception)
        self.assertIn('未配置 PC_COLLECTOR_BASE_URL', message)
        self.assertIn('fetch_pc_collector', message)

    def test_missing_file_downloads_once_and_reuses_verified_bytes(self):
        payload = self.local_host()
        response = MagicMock()
        response.read.return_value = payload
        response.__enter__ = MagicMock(return_value=response)
        response.__exit__ = MagicMock(return_value=False)
        with patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': LOCAL_HOST_URL}), \
                patch('urllib.request.urlopen', return_value=response) as urlopen:
            self.assertEqual(self._ensure(), payload)
            self.assertEqual(self._ensure(), payload)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(urlopen.call_args.args[0], LOCAL_HOST_URL + 'PCCollectorHost.exe')
        self.assertEqual(urlopen.call_args.kwargs['timeout'], artifacts.DOWNLOAD_TIMEOUT)
        self.assertFalse(self.local.is_file(), '兜底下载不该把文件落盘')

    def test_unexpected_download_digest_is_rejected(self):
        response = MagicMock()
        response.read.return_value = MIRRORED_HOST
        response.__enter__ = MagicMock(return_value=response)
        response.__exit__ = MagicMock(return_value=False)
        with (
            patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': LOCAL_HOST_URL}),
            patch('urllib.request.urlopen', return_value=response),
            self.assertRaises(ValueError) as caught,
        ):
            self._ensure()
        self.assertIn('校验失败', str(caught.exception))

    def test_network_failure_reports_unreachable_mirror(self):
        with (
            patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': LOCAL_HOST_URL}),
            patch('urllib.request.urlopen', side_effect=URLError('boom')),
            self.assertRaises(ValueError) as caught,
        ):
            self._ensure()
        self.assertIn('无法连接', str(caught.exception))

    def test_http_error_reports_status_code(self):
        error = HTTPError(LOCAL_HOST_URL, 404, 'Not Found', None, None)
        with (
            patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': LOCAL_HOST_URL}),
            patch('urllib.request.urlopen', side_effect=error),
            self.assertRaises(ValueError) as caught,
        ):
            self._ensure()
        self.assertIn('404', str(caught.exception))

    def test_non_http_base_url_is_rejected_before_download(self):
        with (
            patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': 'file:///etc'}),
            patch('urllib.request.urlopen') as urlopen,
            self.assertRaises(ValueError) as caught,
        ):
            self._ensure()
        self.assertIn('HTTP(S)', str(caught.exception))
        urlopen.assert_not_called()

    def test_sensor_dependencies_take_the_same_path(self):
        # verified_bytes 以前是各自 read_bytes；现在和宿主共用 artifacts.ensure，
        # 缺文件时同样给出带 fetch_pc_collector 的提示，而不是裸 FileNotFoundError。
        missing = self.local.parent / 'sensors' / 'Absent.dll'
        with (
            patch.dict(os.environ, {'PC_COLLECTOR_BASE_URL': ''}),
            self.assertRaises(ValueError) as caught,
        ):
            sensors.verified_bytes(missing, 'a' * 64)
        self.assertIn('fetch_pc_collector', str(caught.exception))
