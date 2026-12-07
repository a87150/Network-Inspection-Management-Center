"""`.env.example` 必须覆盖代码会读的每一个部署变量。"""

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
# environment.py 用 name + '_FILE' 动态拼出 <KEY>_FILE，字面量正则看不见。
# 这里把「循环变量 + 后缀」这种写法也收进来，否则 DOMAIN_OPERATION_ENCRYPTION_KEY_FILE
# 这种只经由 _FILE 家族暴露的配置项永远不会被这条测试要求。
DYNAMIC_SUFFIX_PATTERN = re.compile(
    r"os\.(?:getenv|environ\.get)\(\s*(\w+)\s*\+\s*['\"]([A-Z0-9_]+)['\"]\s*\)"
)
FOR_LOOP_PATTERN = re.compile(r"for\s+(\w+)\s+in\s+\(([^)]*)\)", re.S)
STRING_LITERAL_PATTERN = re.compile(r"['\"]([A-Z0-9_]+)['\"]")
# 部署脚本也读环境变量，只扫 net/ 会漏掉 deploy/ 里的读取。
SOURCE_DIRECTORIES = ("net", "deploy")
# 不是部署方可配置的变量：WINDIR 是 OS 提供的采集器回退目录；
# DJANGO_SETTINGS_MODULE 由 manage.py / 部署脚本自己设置。
NOT_DEPLOYMENT_CONFIG = frozenset({'WINDIR', 'DJANGO_SETTINGS_MODULE'})


def read_env_names_from_text(text):
    names = set()
    for match in ENV_PATTERN.finditer(text):
        names.add(match.group(1) or match.group(2))
    for variable, suffix in DYNAMIC_SUFFIX_PATTERN.findall(text):
        for loop_variable, items in FOR_LOOP_PATTERN.findall(text):
            if loop_variable != variable:
                continue
            names.update(item + suffix for item in STRING_LITERAL_PATTERN.findall(items))
    return names


def read_env_names():
    names = set()
    for directory in SOURCE_DIRECTORIES:
        for path in (PROJECT_ROOT / directory).rglob("*.py"):
            if "migrations" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            names.update(read_env_names_from_text(text))
    return names - NOT_DEPLOYMENT_CONFIG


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

    def test_extractor_sees_computed_file_suffix(self):
        """environment.py 的 name + '_FILE' 是动态拼接，字面量正则抓不到。"""
        text = "for name in ('ALPHA_KEY', 'BETA_KEY'):\n    os.getenv(name + '_FILE')"
        self.assertEqual(
            read_env_names_from_text(text),
            {'ALPHA_KEY_FILE', 'BETA_KEY_FILE'},
        )

    def test_deploy_scripts_are_scanned_too(self):
        """deploy/ 里的读取也要进集合，否则只改部署脚本的变量漏配查不出来。"""
        self.assertIn('WORKER_POLL_SECONDS', read_env_names())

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
