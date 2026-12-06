"""The net kernel must not import the index shell: dependencies point one way."""

import ast
from pathlib import Path

from django.test import SimpleTestCase

import net


NET_ROOT = Path(net.__file__).parent


def _imported_modules(path):
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            # Relative imports (level > 0) stay inside net even if a name looks
            # like the shell package; only absolute imports can cross the line.
            if node.level == 0 and node.module:
                yield node.lineno, node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name


class NetDependencyBoundaryTests(SimpleTestCase):
    def test_net_package_does_not_import_index(self):
        violations = []
        for path in sorted(NET_ROOT.rglob('*.py')):
            for line, module in _imported_modules(path):
                if module == 'index' or module.startswith('index.'):
                    violations.append(f'{path.relative_to(NET_ROOT)}:{line}: {module}')
        self.assertEqual(
            violations, [], 'net imports the index shell:\n' + '\n'.join(violations),
        )
