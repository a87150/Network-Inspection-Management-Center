"""顶层 app 之间的依赖方向守卫（P3-10 阶段 A，P3-02 重构后收紧）。

P3-02 之前：12 个 app 之间 149 条模块级 import、63 条函数内 import，index 被 11 个
app 依赖。B1 把 index 的共享层抽成顶层 common，B2 把 assets 的跨页面机器下沉到
common/net，B3/入口收敛把 index 的页面聚合（urls、views 再导出、dashboard）迁入
common；现在实测 7 条模块级、9 条函数内，index 不再被任何 app import。

判定口径：模块路径的第一段是顶层 app 才算 app→app；net.* 是领域层、common.* 是
共享层，都不算；同一个 app 内部的 import 不算。相对 import 留在本包内，不参与
（与 §3.7 的 149/63 同一口径）。common 另有独立守卫：只有 7 个组合模块可以 import
功能 app，其余 common 模块（含函数内 import）不能 import app。

只减不增。改这里之前先想清楚：调高任何一个数字都是刻意放宽分层。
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

# 模块级 app→app 边数：键 = (源 app, 目标 app)，值 = 当前实测条数，合计 7。
# 用计数而不是逐条边列表：小重构（挪函数、拆文件）会改边名但不改依赖方向，
# 逐条列表会在那种改动里失败，而计数表达的意图就是「这个方向的依赖只许变少」。
MODULE_LEVEL_BASELINE = {
    ('inspections', 'alerts'): 1,
    ('inspections', 'pc'): 2,
    ('pc', 'inspections'): 3,
    ('weakcurrent', 'inspections'): 1,
}

# 函数内 app→app 边数：合计 9。不禁止，只钉住；P3-02 后从 63 降到 9
# （报告 §3.7 的验收线是 ≤ 15），继续只减不增。
FUNCTION_LEVEL_BASELINE = {
    ('assets', 'network'): 1,
    ('inspections', 'alerts'): 1,
    ('inspections', 'network'): 2,
    ('inspections', 'pc'): 1,
    ('inspections', 'people'): 2,
    ('topology', 'inspections'): 1,
    ('weakcurrent', 'inspections'): 1,
}

# common 中对功能 app 有依赖的 7 个组合模块（页面聚合面）。其余 common 模块是共享层，
# 不得 import 功能 app；它们允许 import net.*，但不能再把 app 拉回共享层。
COMMON_APP_IMPORT_MODULES = frozenset({
    'common.api.viewsets',
    'common.asset_pages',
    'common.device_payload',
    'common.exports',
    'common.overview',
    'common.page_views',
    'common.urls',
})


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


def common_import_records():
    """common 包的全部 import 记录（与 app 记录相同的形状）。"""
    records = []
    for path in sorted((BASE_DIR / 'common').rglob('*.py')):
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


def common_app_import_violations(records, allowed):
    """common 中不在 allowed 里的模块 import 功能 app 的记录。

    纯函数、不读盘：自检用例直接把假记录喂进来。
    """
    violations = []
    for src_module, dst_module, line, in_function in records:
        if src_module.split('.')[0] != 'common':
            continue
        if application_root(dst_module) is None or src_module in allowed:
            continue
        scope = '函数内' if in_function else '模块级'
        violations.append(f'{src_module} imports {dst_module}（{scope}，第 {line} 行）')
    return sorted(violations)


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
        cls.common_records = common_import_records()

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
        # 刻意不禁止函数内 import：剩余 9 条还是让系统能跑起来的手段。
        # 但它们是绕环的补丁，同样只减不增。
        self._assert_within_baseline(
            self.function_level,
            FUNCTION_LEVEL_BASELINE,
            self.function_details,
            '函数内 app→app import',
        )

    def test_index_is_not_imported_by_any_app(self):
        # P3-02 后 index 只剩薄壳和外壳模板，app 之间不应再出现到 index 的边。
        dependents = sorted(
            {src for (src, dst) in self.module_level if dst == 'index'}
            | {src for (src, dst) in self.function_level if dst == 'index'},
        )
        self.assertEqual(
            dependents,
            [],
            '依赖 index 的 app：' + '、'.join(dependents)
            + '。index 已不是共享层，共享代码请放 common，别再让 app import index。',
        )

    def test_common_only_entry_modules_import_apps(self):
        # common 同时是共享层与页面组合根：只允许 7 个组合模块 import 功能 app。
        self.assertGreater(len(self.common_records), 0, '没有扫到 common 的 import')
        app_import_count = sum(
            1 for _src, dst, _line, _in_function in self.common_records
            if application_root(dst) is not None
        )
        self.assertGreater(
            app_import_count,
            0,
            '一条 common→app 的 import 都没扫到，守工会静默放行',
        )
        violations = common_app_import_violations(
            self.common_records, COMMON_APP_IMPORT_MODULES,
        )
        self.assertEqual(
            violations,
            [],
            'common 非入口模块不得 import 功能 app（只有这 7 个组合模块可以：'
            + '、'.join(sorted(COMMON_APP_IMPORT_MODULES)) + '）：\n'
            + '\n'.join(violations),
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
            ('index.urls', 'assets.create', 10, False),
            ('index.urls', 'assets.create', 11, False),
            ('assets.create', 'index.urls', 20, False),
            ('people.views', 'net.models', 12, False),        # 领域层不算 app→app
            ('people.views', 'people.payloads', 13, False),    # 同 app 内部不算
            ('index.urls', 'assets.create', 40, True),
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
        self.assertIn('index.urls imports assets.create（同文件 2 处）', message)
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

    def test_self_check_flags_common_imports_outside_entry_modules(self):
        # common 的守卫不碰真文件：只有非入口模块 import app 才失败。
        records = [
            ('common.urls', 'assets.create', 10, False),           # 组合模块允许
            ('common.helpers', 'alerts.views', 12, False),         # 非入口、模块级
            ('common.helpers', 'inspections.records', 13, True),   # 非入口、函数内
            ('common.helpers', 'net.models', 14, False),           # 领域层不算 app
            ('common.helpers', 'common.asset_pages', 15, False),   # common 内部
            ('people.views', 'alerts.views', 16, False),           # 源不是 common
        ]
        self.assertEqual(
            common_app_import_violations(records, COMMON_APP_IMPORT_MODULES),
            [
                'common.helpers imports alerts.views（模块级，第 12 行）',
                'common.helpers imports inspections.records（函数内，第 13 行）',
            ],
        )
