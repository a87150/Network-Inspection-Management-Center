"""`.env.example` 必须覆盖 settings 会读的每一个变量。"""

import re
from pathlib import Path

from django.test import SimpleTestCase


PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 三种读取风格都要认。只看 os.getenv 时，NET_PUBLIC_BASE_URL 用
# os.environ.get 读，于是「代码读了但 .env.example 没写」这件事查不出来。
ENV_PATTERN = re.compile(
    r"os\.(?:getenv|environ\.get)\(\s*['\"]([A-Z0-9_]+)['\"]"
    r"|os\.environ\[\s*['\"]([A-Z0-9_]+)['\"]\s*\]"
)
# OS 自己就有的变量，不是部署方的配置项：WINDIR 只用来在找不到采集器时
# 回退到系统目录，写进 .env.example 反而会让人以为它是可配的。
OS_PROVIDED = frozenset({'WINDIR'})


def read_env_names():
    names = set()
    for path in (PROJECT_ROOT / "net").rglob("*.py"):
        if "migrations" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for match in ENV_PATTERN.finditer(text):
            names.add(match.group(1) or match.group(2))
    return names - OS_PROVIDED


class EnvExampleCoverageTests(SimpleTestCase):
    def test_every_env_variable_settings_reads_is_documented(self):
        example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        declared = set(re.findall(r"^#?\s*([A-Z0-9_]+)=", example, re.M))

        missing = sorted(read_env_names() - declared)
        self.assertEqual(missing, [], "".join([
            "以下变量被代码读取但 .env.example 没有列出：",
            ", ".join(missing),
            "。部署时漏配会静默走默认值。",
        ]))

    def test_extractor_covers_every_read_style(self):
        """提取器本身要有下限：漏掉一种读取风格，上面那条断言就会静默放过。"""
        self.assertEqual(ENV_PATTERN.findall("os.getenv('A')"), [('A', '')])
        self.assertEqual(ENV_PATTERN.findall("os.environ.get('B', '')"), [('B', '')])
        self.assertEqual(ENV_PATTERN.findall("os.environ['C']"), [('', 'C')])
        self.assertEqual(
            [match.group(1) or match.group(2) for match in ENV_PATTERN.finditer(
                "x = os.getenv('A')\ny = os.environ.get('B')\nz = os.environ['C']"
            )],
            ['A', 'B', 'C'],
        )

    def test_the_example_is_the_only_place_variables_hide(self):
        """覆盖测试要求 .env.example 至少列出全部真实配置项；数量掉下去说明被删过。"""
        example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        declared = set(re.findall(r"^#?\s*([A-Z0-9_]+)=", example, re.M))
        self.assertGreaterEqual(len(declared), 57)

    def test_example_does_not_teach_the_test_database_collision(self):
        """.env.example 曾经建议 DB_TEST_NAME=net-test，那正是删演示库的写法。"""
        example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")

        self.assertNotIn("DB_TEST_NAME=net-test", example)
        self.assertIn("DB_DEMO_NAME=net-test", example)
