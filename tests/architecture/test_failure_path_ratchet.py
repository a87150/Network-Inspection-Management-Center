"""failure_path_ratchet 的自检：目录整体消失与空测试树都不能被静默放行。

棘轮脚本的 check() 按 baseline 与 current 的并集比较。旧实现里 current 没有的
目录按 0/0 参与比较，0 < 0 为假就放行了——删掉整个 tests/frontend（1369 条断言、
78 条失败路径）也能保持绿色；空测试树同样会打印「全部目录不低基线」。

这里用 importlib 按路径载入脚本（它不是 test_*.py，Django 的模块级导入找不到），
把基线 patch 成内存里的固定值，只把 stats 字典喂给 check()，不建删真实测试文件。
"""
import contextlib
import importlib.util
import io
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

SCRIPT = Path(__file__).with_name('failure_path_ratchet.py')

BASELINE = {
    'tests/architecture': {'assertions': 472, 'failure': 60},
    'tests/frontend': {'assertions': 1369, 'failure': 78},
}


def _load_ratchet():
    spec = importlib.util.spec_from_file_location('failure_path_ratchet', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RATCHET = _load_ratchet()


class FailurePathRatchetTests(SimpleTestCase):
    def _check(self, stats):
        buffer = io.StringIO()
        with mock.patch.object(RATCHET, '_load_baseline', return_value=dict(BASELINE)), \
                contextlib.redirect_stdout(buffer):
            code = RATCHET.check(stats)
        return code, buffer.getvalue()

    def test_directory_missing_from_current_fails(self):
        # 目录被删：current 里没有 tests/frontend，旧实现按 0/0 放行。
        stats = {'tests/architecture': {'assertions': 500, 'failure': 65}}
        code, output = self._check(stats)
        self.assertEqual(1, code)
        self.assertIn('tests/frontend：基线记录 78/1369', output)

    def test_directory_with_zero_assertions_fails(self):
        stats = {
            'tests/architecture': {'assertions': 500, 'failure': 65},
            'tests/frontend': {'assertions': 0, 'failure': 0},
        }
        code, output = self._check(stats)
        self.assertEqual(1, code)
        self.assertIn('tests/frontend：基线记录 78/1369', output)

    def test_empty_test_tree_fails(self):
        code, output = self._check({})
        self.assertEqual(1, code)
        self.assertIn('测试树为空', output)
        self.assertNotIn('全部目录不低基线', output)

    def test_tree_matching_baseline_passes(self):
        stats = {key: dict(entry) for key, entry in BASELINE.items()}
        code, output = self._check(stats)
        self.assertEqual(0, code)
        self.assertIn('全部目录不低基线', output)
