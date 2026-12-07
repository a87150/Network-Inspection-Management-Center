"""顶层 app 之间的依赖方向守卫（P3-10 阶段 A，见 PROJECT_HEALTH_REPORT.md §3.7）。

现状：12 个 app 之间 149 条模块级 import、63 条函数内 import。环现在能存在，只因为
index/__init__.py 是空的、环只经过 index.common 子模块——一旦有人写
`from index import X`，启动就会失败。

阶段 A 只固化形状，不重构：

- 记下 app → app 的模块级边，按 (源 app, 目标 app) 计数，只许减少；
- 函数内 import 单独计数。它们是当前维持可运行的手段，禁止会让用例立刻全红，
  但同样只许减少——函数内 import 只是把编译期错误推迟到运行期，环并没有消失；
- index 被依赖的 app 数，是阶段 B1 的进度指标。

判定口径：模块路径的第一段是顶层 app 才算 app→app；net.* 是领域层，不算；同一个
app 内部的 import 不算。相对 import 留在本包内，不参与（与 §3.7 的 149/63 同一口径）。

改这里之前先想清楚：调高任何一个数字都是刻意放宽分层。白名单只减不增。
"""
import ast
from collections import Counter, defaultdict
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

BASE_DIR = Path(settings.BASE_DIR)

APPLICATIONS = (
    'ai_assistant',
    'alerts',
    'assets',
    'domain',
    'index',
    'inspections',
    'network',
    'pc',
    'people',
    'server',
    'topology',
    'weakcurrent',
)

# 模块级 app→app 边数：键 = (源 app, 目标 app)，值 = 当前实测条数，合计 149。
# 用计数而不是逐条边列表：小重构（挪函数、拆文件）会改边名但不改依赖方向，
# 逐条列表会在那种改动里失败，而计数表达的意图就是「这个方向的依赖只许变少」。
MODULE_LEVEL_BASELINE = {
    ('ai_assistant', 'index'): 1,
    ('alerts', 'index'): 8,
    ('assets', 'alerts'): 1,
    ('assets', 'index'): 17,
    ('assets', 'inspections'): 1,
    ('domain', 'assets'): 1,
    ('domain', 'index'): 9,
    ('index', 'ai_assistant'): 1,
    ('index', 'alerts'): 4,
    ('index', 'assets'): 11,
    ('index', 'domain'): 4,
    ('index', 'inspections'): 7,
    ('index', 'pc'): 5,
    ('index', 'people'): 1,
    ('index', 'server'): 1,
    ('index', 'topology'): 3,
    ('index', 'weakcurrent'): 1,
    ('inspections', 'alerts'): 1,
    ('inspections', 'index'): 23,
    ('inspections', 'pc'): 2,
    ('network', 'assets'): 1,
    ('network', 'index'): 2,
    ('pc', 'assets'): 3,
    ('pc', 'index'): 11,
    ('pc', 'inspections'): 3,
    ('people', 'assets'): 3,
    ('people', 'index'): 4,
    ('server', 'assets'): 1,
    ('server', 'index'): 1,
    ('topology', 'index'): 4,
    ('weakcurrent', 'assets'): 3,
    ('weakcurrent', 'index'): 10,
    ('weakcurrent', 'inspections'): 1,
}

# 函数内 app→app 边数：合计 63。不禁止，只钉住；阶段 B 抽完 common 层后应降到 ≤ 15
# （报告 §3.7 的验收指标），届时同步调低。
FUNCTION_LEVEL_BASELINE = {
    ('alerts', 'assets'): 1,
    ('assets', 'index'): 8,
    ('assets', 'inspections'): 5,
    ('assets', 'network'): 1,
    ('assets', 'people'): 1,
    ('index', 'alerts'): 1,
    ('index', 'assets'): 4,
    ('index', 'domain'): 3,
    ('index', 'inspections'): 11,
    ('index', 'pc'): 1,
    ('index', 'people'): 1,
    ('inspections', 'alerts'): 1,
    ('inspections', 'assets'): 1,
    ('inspections', 'index'): 10,
    ('inspections', 'network'): 2,
    ('inspections', 'pc'): 1,
    ('inspections', 'people'): 2,
    ('pc', 'assets'): 1,
    ('pc', 'index'): 3,
    ('people', 'assets'): 1,
    ('topology', 'inspections'): 1,
    ('weakcurrent', 'index'): 2,
    ('weakcurrent', 'inspections'): 1,
}

# index 被其他 app 依赖的 app 数。报告 §3.7 写的是 10，全量扫描实测是 11
# （11 个 app 都 import 了 index.common，含只用了 1 处的 ai_assistant / network / server），
# 棘轮按实测值钉住。阶段 B1 完成后这里应降到 0：届时删掉这条常量，把断言收紧成
# 「dependents == []」，而不是继续调低这个数字。
INDEX_DEPENDENT_APPS = 11


def application_root(module):
    """模块路径的第一段是顶层 app 时返回它，否则 None（net.*、django.* 等）。"""
    first = module.split('.')[0]
    return first if first in APPLICATIONS else None


def _collect_imports(node, in_function, found):
    """递归收集 import 语句，产出 (目标模块, 行号, 是否在函数内)。

    函数体里的 import 算函数内；类体、if/try 里的 import 仍在模块级——它们在
    import 时就执行，是真正会触发循环 import 的那种边。
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _collect_imports(child, True, found)
        elif isinstance(child, ast.ImportFrom):
            # 相对 import 留在本包内，不可能指向别的顶层 app。
            if child.level == 0 and child.module:
                found.append((child.module, child.lineno, in_function))
        elif isinstance(child, ast.Import):
            for alias in child.names:
                found.append((alias.name, child.lineno, in_function))
        else:
            _collect_imports(child, in_function, found)


def file_import_records(path):
    """一个文件的全部 import：[(本文件模块路径, 目标模块, 行号, 是否函数内)]。"""
    rel = path.relative_to(BASE_DIR)
    parts = list(rel.parts[:-1])
    if path.stem != '__init__':
        parts.append(path.stem)
    src_module = '.'.join(parts)
    found = []
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    _collect_imports(tree, False, found)
    return [(src_module, module, line, in_function) for module, line, in_function in found]


def repository_import_records():
    records = []
    for app in APPLICATIONS:
        for path in sorted((BASE_DIR / app).rglob('*.py')):
            records.extend(file_import_records(path))
    return records


def app_edges(records):
    """把 (源模块, 目标模块, 行号, 是否函数内) 聚合成 app→app 计数。

    纯函数、不读盘：自检用例直接把假记录喂进来，不碰真文件。
    """
    module_level = Counter()
    function_level = Counter()
    module_details = defaultdict(Counter)
    function_details = defaultdict(Counter)
    for src_module, dst_module, _line, in_function in records:
        src_app = application_root(src_module)
        dst_app = application_root(dst_module)
        if src_app is None or dst_app is None or src_app == dst_app:
            continue
        edge = (src_module, dst_module)
        if in_function:
            function_level[(src_app, dst_app)] += 1
            function_details[(src_app, dst_app)][edge] += 1
        else:
            module_level[(src_app, dst_app)] += 1
            module_details[(src_app, dst_app)][edge] += 1
    return module_level, function_level, module_details, function_details


def edge_violations(counts, baseline, details, label):
    """超出白名单的边；每条都带模块名，能直接定位到 import。"""
    problems = []
    for key, count in sorted(counts.items()):
        allowed = baseline.get(key, 0)
        if count <= allowed:
            continue
        src, dst = key
        lines = [f'{label} {src} -> {dst}：当前 {count} 条，白名单 {allowed} 条（多 {count - allowed} 条）']
        for (src_module, dst_module), occurrences in sorted(details[key].items()):
            suffix = f'（同文件 {occurrences} 处）' if occurrences > 1 else ''
            lines.append(f'    {src_module} imports {dst_module}{suffix}')
        lines.append('    要加边就先想清楚：这是刻意放宽分层，确认后把上面这条白名单调高再提交。')
        problems.append('\n'.join(lines))
    return problems


def stale_baseline_entries(counts, baseline):
    """白名单里有、实测已归零的条目：[(源 app, 目标 app, 白名单条数)]。"""
    return [
        (src, dst, allowed)
        for (src, dst), allowed in sorted(baseline.items())
        if not counts.get((src, dst))
    ]


class AppImportLayerTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        (
            cls.module_level,
            cls.function_level,
            cls.module_details,
            cls.function_details,
        ) = app_edges(repository_import_records())

    def _assert_within_baseline(self, counts, baseline, details, label):
        problems = edge_violations(counts, baseline, details, label)
        self.assertEqual(
            problems,
            [],
            f'{label}：实测 {sum(counts.values())} 条，白名单 {sum(baseline.values())} 条。\n'
            + '\n'.join(problems),
        )

    def test_module_level_app_imports_stay_within_baseline(self):
        # 只拦增量，不拦存量：搬家/删除让条数下降时通过。
        self._assert_within_baseline(
            self.module_level,
            MODULE_LEVEL_BASELINE,
            self.module_details,
            '模块级 app→app import',
        )

    def test_function_level_imports_stay_within_baseline(self):
        # 刻意不禁止函数内 import：63 条是当前让系统能跑起来的手段，禁了立刻全红。
        # 但它们是绕环的补丁，同样只减不增。
        self._assert_within_baseline(
            self.function_level,
            FUNCTION_LEVEL_BASELINE,
            self.function_details,
            '函数内 app→app import',
        )

    def test_index_is_depended_on_by_at_most_baseline_apps(self):
        # 阶段 B1 把 index.common / index.api / templatetags 抽成顶层 common 后，
        # index 不应再被任何 app import。届时删掉 INDEX_DEPENDENT_APPS 这条，
        # 把断言收紧成 self.assertEqual([], dependents)。
        dependents = sorted({src for (src, dst) in self.module_level if dst == 'index'})
        self.assertLessEqual(
            len(dependents),
            INDEX_DEPENDENT_APPS,
            f'依赖 index 的 app 数从 {INDEX_DEPENDENT_APPS} 涨到 {len(dependents)} 个：'
            + '、'.join(dependents)
            + '。阶段 B1 完成后 index 应不再被任何 app import，别再加新的依赖方。',
        )

    def test_whitelisted_entries_that_reached_zero_are_suggested_for_removal(self):
        # 提示，不是失败：某条白名单已经归零时，留着它只会让棘轮越来越松。
        stale = (
            stale_baseline_entries(self.module_level, MODULE_LEVEL_BASELINE)
            + stale_baseline_entries(self.function_level, FUNCTION_LEVEL_BASELINE)
        )
        if not stale:
            return
        print(
            '\n可以删掉这些白名单条目了（实测已归零）：\n  '
            + '\n  '.join(f'{src} -> {dst}（白名单 {allowed} 条）' for src, dst, allowed in stale),
        )

    def test_scanner_actually_sees_the_repository(self):
        # 扫描器静默返回空时，上面的棘轮会全绿——这里把「什么都没扫到」变成红。
        self.assertEqual(12, len(APPLICATIONS))
        for app in APPLICATIONS:
            with self.subTest(app=app):
                self.assertTrue((BASE_DIR / app / 'apps.py').is_file(), f'{app}/apps.py 不存在')
        self.assertGreater(
            sum(self.module_level.values()),
            0,
            '一个 app→app 的模块级边都没扫到，守卫会静默放行',
        )

    def test_self_check_flags_edges_above_a_fake_baseline(self):
        # 不碰真文件：把构造出来的 import 记录直接喂给扫描聚合函数。
        records = [
            ('index.dashboard.views', 'assets.overview', 10, False),
            ('index.dashboard.views', 'assets.overview', 11, False),
            ('assets.views', 'index.common.access', 20, False),
            ('people.views', 'net.models', 12, False),        # 领域层不算 app→app
            ('people.views', 'people.payloads', 13, False),    # 同 app 内部不算
            ('index.dashboard.views', 'assets.views', 40, True),
        ]
        module_level, function_level, module_details, function_details = app_edges(records)
        self.assertEqual({('index', 'assets'): 2, ('assets', 'index'): 1}, dict(module_level))
        self.assertEqual({('index', 'assets'): 1}, dict(function_level))

        # 超出白名单必须红，且报错要指出是哪两个模块之间多出来的。
        with self.assertRaises(AssertionError) as caught:
            self._assert_within_baseline(
                module_level,
                {('index', 'assets'): 1, ('assets', 'index'): 1},
                module_details,
                '模块级',
            )
        message = str(caught.exception)
        self.assertIn('index -> assets：当前 2 条，白名单 1 条', message)
        self.assertIn('index.dashboard.views imports assets.overview（同文件 2 处）', message)
        self.assertIn('要加边就先想清楚', message)

        # 计数等于或低于白名单要放行：棘轮拦增量，不拦存量。
        self._assert_within_baseline(
            module_level,
            {('index', 'assets'): 2, ('assets', 'index'): 5},
            module_details,
            '模块级',
        )
        # 白名单里没有的 (源 app, 目标 app) 按 0 条比较。
        with self.assertRaises(AssertionError):
            self._assert_within_baseline(module_level, {}, module_details, '模块级')
        # 函数内 import 用同一套比较，新增同样会红。
        with self.assertRaises(AssertionError) as caught:
            self._assert_within_baseline(function_level, {}, function_details, '函数内')
        self.assertIn('index -> assets：当前 1 条，白名单 0 条', str(caught.exception))
        # 归零条目只提示删除，不算失败。
        self.assertEqual(
            [('pc', 'alerts', 4)],
            stale_baseline_entries(module_level, {('index', 'assets'): 2, ('pc', 'alerts'): 4}),
        )
