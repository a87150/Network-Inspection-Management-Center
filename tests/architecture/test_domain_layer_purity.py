"""领域层（net/）不 import 顶层 app；历史迁移自包含（P3-08 / P3-09）。"""

import ast
import importlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.test import SimpleTestCase

import net


BASE_DIR = Path(settings.BASE_DIR)
NET_ROOT = Path(net.__file__).parent
MIGRATION_0081 = NET_ROOT / 'migrations' / '0081_network_role_for_topology.py'


def _application_roots():
    """Repository-local Django apps: INSTALLED_APPS entries with a top-level dir."""
    roots = set()
    for entry in settings.INSTALLED_APPS:
        root = entry.split('.')[0]
        if root != 'net' and (BASE_DIR / root).is_dir():
            roots.add(root)
    return roots


APPLICATION_ROOTS = _application_roots()


def _imported_modules(path):
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            # 相对 import 留在本包内，不可能指向别的顶层 app。
            if node.level == 0 and node.module:
                yield node.lineno, node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name


class NetLayerPurityTests(SimpleTestCase):
    def test_net_does_not_import_application_apps(self):
        violations = []
        for path in sorted(NET_ROOT.rglob('*.py')):
            for line, module in _imported_modules(path):
                if module.split('.')[0] in APPLICATION_ROOTS:
                    violations.append(f'{path.relative_to(NET_ROOT)}:{line}: {module}')
        self.assertEqual(
            violations, [],
            'net 依赖了顶层 app，依赖方向反了：\n' + '\n'.join(violations),
        )

    def test_worker_alert_path_does_not_load_assets(self):
        # 子进程从零导入：测试进程里别的用例可能先 import 过 assets，本进程内
        # 看 sys.modules 不够独立。django.setup() 本来就会加载每个已安装 app 的
        # apps.py（assets.apps），所以只比较调用前后的增量——回归形态是新多出
        # assets.maintenance 与它拉进来的视图依赖。调用点选「未知 target_type」，
        # 只走映射查找、不查库，所以这条证明不依赖数据库内容。
        code = (
            "import os, sys;"
            "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'net.settings');"
            "import django; django.setup();"
            "before = set(sys.modules);"
            "from net.alerts.messages import _asset_identity;"
            "_asset_identity('unknown-target-type', '00000000-0000-0000-0000-000000000000');"
            "print('|'.join(sorted("
            "name for name in sys.modules if name not in before "
            "and (name == 'assets' or name.startswith('assets.')))))"
        )
        result = subprocess.run(
            [sys.executable, '-c', code],
            capture_output=True, text=True, timeout=120, cwd=str(BASE_DIR),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), '',
            'Worker 的告警路径仍然加载了 assets 模块：' + result.stdout.strip(),
        )

    def test_maintenance_view_reexports_the_shared_mapping(self):
        from assets.maintenance import TARGET_MODELS as maintenance_targets
        from net.models import TARGET_MODELS as shared_targets

        self.assertIs(maintenance_targets, shared_targets)


class MigrationSelfContainmentTests(SimpleTestCase):
    def test_0081_does_not_import_application_code(self):
        violations = [
            f'{MIGRATION_0081.name}:{line}: {module}'
            for line, module in _imported_modules(MIGRATION_0081)
            if module.split('.')[0] in APPLICATION_ROOTS | {'net'}
        ]
        self.assertEqual(
            violations, [],
            '历史迁移 import 了应用代码，换库重放时行为会跟着现行实现变：\n'
            + '\n'.join(violations),
        )

    def test_inline_network_role_matches_the_snapshot(self):
        inline = _inline_network_role()
        devices = (
            ('', '核心交换机', 'CORE-1', 'core_switch'),
            ('', '演示-园区汇聚交换机', 'AGG-1', 'distribution_switch'),
            ('', '接入交换机', 'A-2F', 'access_switch'),
            ('', 'POE交换机', 'POE-1', 'access_switch'),
            ('', '防火墙', 'FW-1', 'firewall'),
            ('', '路由器', 'R-1', 'router'),
            ('', '无线控制器', 'WLC-1', 'wireless_controller'),
            ('', 'AP', 'AP-1', 'access_point'),
            ('', '交换机', 'SW-1', 'access_switch'),
            ('', '未知型号', 'X-1', 'network_other'),
        )
        for explicit, device_type, name, expected in devices:
            with self.subTest(device=name):
                device = SimpleNamespace(
                    device_type=device_type, device_name=name, model='',
                    network_role=explicit,
                )
                self.assertEqual(inline(device), expected)

    def test_explicit_network_role_wins_in_the_inline_snapshot(self):
        inline = _inline_network_role()
        device = SimpleNamespace(
            device_type='接入交换机', device_name='A-2F', model='',
            network_role='core_switch',
        )
        self.assertEqual(inline(device), 'core_switch')

    def test_inline_snapshot_agrees_with_current_presentation(self):
        # 0081 内联的是 fc3764a 的 network_role；截至本测试写就时
        # topology.presentation 的实现与它逐字一致，所以两者对同一批输入的
        # 输出必须相同。将来 presentation 有意改口径时，这条会红——那时把它
        # 改成纯历史快照断言（只钉上面两个用例），不要改内联函数去追新实现。
        from topology.presentation import network_role as current_network_role

        inline = _inline_network_role()
        devices = (
            SimpleNamespace(device_type='核心', device_name='CORE-1', model='', network_role=''),
            SimpleNamespace(device_type='switch', device_name='接入-01', model='', network_role=''),
            SimpleNamespace(device_type='firewall', device_name='', model='', network_role=''),
            SimpleNamespace(device_type='switch', device_name='Core-01', model='', network_role='core_switch'),
            SimpleNamespace(device_type='', device_name='', model='AP-360', network_role=''),
        )
        for device in devices:
            with self.subTest(device=device.device_name or device.model):
                self.assertEqual(inline(device), current_network_role(device))


def _inline_network_role():
    migration = importlib.import_module(
        'net.migrations.0081_network_role_for_topology',
    )
    return migration._network_role

