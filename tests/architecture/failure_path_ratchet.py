"""失败路径断言棘轮：改动模块的失败路径断言占比不得低于仓库基线。

口径
----
扫描 tests/ 下所有测试文件，按目录汇总：

* Python：test_*.py，用 ast 找断言语句/调用——assert 语句、
  self.assertXxx、self.fail()、pytest.raises / assertRaises。
* JavaScript：*.test.js / *.test.mjs / *.test.cjs。JS 没有标准库 AST，
  所以按 assert.<method>(...) 调用的括号配对取参数文本，再做同一套判定。

一条断言算「失败路径」的条件（Python 与 JS 用同一套语义）：

1. 断言本身就是在等异常：assertRaises / assertWarns / pytest.raises /
   assert.throws / assert.rejects / self.fail()；
2. Python 断言里出现 400-599 的整数字面量；JS 断言参数里出现 4xx/5xx 状态码；
3. 断言文本里出现失败语义的名字或字符串：error / fail / invalid / reject / denied /
   forbidden / timeout / missing / refused / unknown / degraded，或
   失败 / 错误 / 异常 / 无效 / 拒绝 / 超时 / 未找到 / 不存在 / 禁止 / 缺失 / 为空 /
   无法 / 重试 / 失效 / 冲突；
4. assertFalse(x.ok) / assert.equal(x.ok, false) 这类「失败标志」。

这是启发式口径，不追求把「空列表」「缺字段」这类边界分支全部认出来：只断言
assert.deepEqual(rows, []) 不会命中，断言 assert.match(error, /失败/) 会命中。
棘轮只关心同一条规则下占比有没有下降，规则本身不随改动漂移。

基线
----
基线存在本文件旁边的 failure_path_baseline.json，按目录记录
{"assertions": 断言总数, "failure": 失败路径断言数}。比较的是失败路径断言的
绝对条数：当前条数 >= 基线条数才算没有下降。不比占比——分母会因为正常新增测试
而变大，占比下降是开发的自然结果，不代表保护变弱；失败条数减少才是真的退步。
粒度选目录而不是单文件：单文件一改就要同步基线，会变成每天都要动的噪声。

更新
----
    python tests/architecture/failure_path_ratchet.py --update

只在「确实接受这个目录的失败路径占比下降」时跑 --update。基线变化会出现在
提交 diff 里，评审能看见。新增测试目录同样要先 --update 生成条目，
否则检查会报「基线里没有这个目录」。

反方向也要拦住：基线里有、当前却一条断言都没扫到的目录，说明这个目录的测试
整体消失了，报错而不是按 0/0 放行；一条断言都扫不到（空测试树）同样失败。
自检文件 test_failure_path_ratchet.py 测的是棘轮本身，不计入按目录统计。

用法
----
    python tests/architecture/failure_path_ratchet.py            # 检查，低于基线时退出码 1
    python tests/architecture/failure_path_ratchet.py --report   # 只打印每目录口径
    python tests/architecture/failure_path_ratchet.py --update   # 重写基线
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

# Windows 控制台默认按本地代码页解释输出，中文提示会变成乱码；CI 是 UTF-8。
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / 'tests'
BASELINE = Path(__file__).with_name('failure_path_baseline.json')
SELF_TEST = Path(__file__).with_name('test_failure_path_ratchet.py')

FAILURE_RE = re.compile(
    r'失败|错误|异常|无效|拒绝|超时|未找到|不存在|禁止|不允许|缺失|为空|无法|重试|失效|冲突|'
    r'\berror\b|\bfail(?:ed|ure)?\b|\binvalid\b|\breject|\bdenied\b|\bforbidden\b|'
    r'\bunauthor\w*\b|\btimeout\b|\bmissing\b|\brefused\b|\bunavailable\b|\bconflict\b|'
    r'\bunknown\b|\bdegraded\b|\bbroken\b|\bnot[_ ]found\b',
    re.IGNORECASE,
)
STATUS_RE = re.compile(r'(?<![\w.])[45]\d{2}(?![\w.])')
FAIL_FLAG_RE = re.compile(r'\b(?:ok|success)\s*[:,]\s*false\b')
FAILURE_ASSERT_CALLS = {
    'assertRaises', 'assertRaisesRegex', 'assertWarns', 'assertWarnsRegex',
    'raises', 'fail',
}


def _call_name(func):
    """self.assertRaises(...) 取 assertRaises，pytest.raises 取 raises。"""
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ''


def _python_assertion_text(source, node):
    return ast.get_source_segment(source, node) or ''


def _python_is_failure(text, node):
    if FAILURE_RE.search(text):
        return True
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, int) \
                and not isinstance(child.value, bool) and 400 <= child.value <= 599:
            return True
    return bool(FAIL_FLAG_RE.search(text))


def python_counts(path):
    source = path.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(path))
    total = failure = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            total += 1
            if _python_is_failure(_python_assertion_text(source, node), node):
                failure += 1
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if not (name.startswith('assert') or name in FAILURE_ASSERT_CALLS):
                continue
            total += 1
            if name in FAILURE_ASSERT_CALLS \
                    or _python_is_failure(_python_assertion_text(source, node), node):
                failure += 1
    return total, failure


JS_ASSERT_RE = re.compile(r'(?<![\w.])assert\s*(?:\.\s*([A-Za-z_$][\w$]*)\s*)?\(')


def _js_call_args(text, start):
    """从 start（左括号之后）取配对的实参文本；字符串与模板串里的括号不算。"""
    depth = 1
    index = start
    quote = ''
    while index < len(text):
        char = text[index]
        if quote:
            if char == '\\':
                index += 2
                continue
            if char == quote:
                quote = ''
        elif char in ('"', "'", '`'):
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth == 0:
                return text[start:index]
        index += 1
    return text[start:]


def javascript_counts(path):
    text = path.read_text(encoding='utf-8')
    total = failure = 0
    for match in JS_ASSERT_RE.finditer(text):
        method = match.group(1) or ''
        arguments = _js_call_args(text, match.end())
        total += 1
        if method in ('throws', 'rejects', 'fail') \
                or FAILURE_RE.search(arguments) \
                or STATUS_RE.search(arguments) \
                or FAIL_FLAG_RE.search(arguments):
            failure += 1
    return total, failure


def _test_files():
    for path in sorted(TESTS.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts:
            continue
        if path == SELF_TEST:
            # 自检断言的是棘轮自己的输出；算进 tests/architecture 会让「改自检」
            # 变成「同步基线」，统计口径反而跟着工具漂移。
            continue
        name = path.name
        is_python = name.startswith('test_') and name.endswith('.py')
        is_javascript = name.endswith(('.test.js', '.test.mjs', '.test.cjs'))
        if is_python or is_javascript:
            yield path


def collect():
    stats = {}
    for path in _test_files():
        try:
            if path.suffix == '.py':
                total, failure = python_counts(path)
            else:
                total, failure = javascript_counts(path)
        except (SyntaxError, UnicodeDecodeError) as error:
            print(f'跳过无法解析的测试文件 {path.relative_to(ROOT)}：{error}', file=sys.stderr)
            continue
        if not total:
            continue
        key = path.parent.relative_to(ROOT).as_posix()
        entry = stats.setdefault(key, {'assertions': 0, 'failure': 0})
        entry['assertions'] += total
        entry['failure'] += failure
    return stats


def _ratio(failure, total):
    return f'{(failure / total * 100) if total else 0:.1f}%'


def _load_baseline():
    if not BASELINE.exists():
        return {}
    return json.loads(BASELINE.read_text(encoding='utf-8'))


def _write_baseline(stats):
    payload = {key: stats[key] for key in sorted(stats)}
    BASELINE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )
    print(f'已写入 {BASELINE.relative_to(ROOT)}：{len(payload)} 个目录')


def report(stats):
    for key in sorted(stats):
        entry = stats[key]
        print(
            f"{key:<28} {entry['failure']:>4}/{entry['assertions']:<5}"
            f" {_ratio(entry['failure'], entry['assertions']):>6}",
        )
    failure = sum(entry['failure'] for entry in stats.values())
    total = sum(entry['assertions'] for entry in stats.values())
    print(f"{'合计':<26} {failure:>4}/{total:<5} {_ratio(failure, total):>6}")


def check(stats):
    baseline = _load_baseline()
    problems = []
    if not sum(entry['assertions'] for entry in stats.values()):
        problems.append('测试树为空：一条断言都没扫到，不能据此放行（检查测试目录是否被删）')
    else:
        for key in sorted(set(stats) | set(baseline)):
            current = stats.get(key, {'assertions': 0, 'failure': 0})
            base = baseline.get(key)
            if base is None:
                problems.append(
                    f'{key}：基线里没有这个目录，跑 --update 生成条目后再提交',
                )
                continue
            if not current['assertions']:
                problems.append(
                    f"{key}：基线记录 {base['failure']}/{base['assertions']}，"
                    f"当前一条断言都没扫到——该目录的测试消失了",
                )
                continue
            # 比绝对值，不比占比。分母（断言总数）会因为正常新增测试而变大，
            # 占比随之下降是开发的自然结果，不代表失败路径保护变弱；只有失败路径
            # 断言的条数真的减少才拦。
            if current['failure'] < base['failure']:
                problems.append(
                    f"{key}：失败路径断言 {current['failure']} 条，"
                    f"低于基线 {base['failure']} 条"
                    f"（当前 {current['failure']}/{current['assertions']}"
                    f"，基线 {base['failure']}/{base['assertions']}）",
                )
    report(stats)
    if not problems:
        print('失败路径棘轮：全部目录不低基线。')
        return 0
    print('\n失败路径棘轮未通过：')
    for problem in problems:
        print(' - ' + problem)
    print('确实要接受下降时跑 --update 并提交基线变更。')
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--update', action='store_true', help='按当前统计重写基线')
    parser.add_argument('--report', action='store_true', help='只打印口径，不与基线比较')
    options = parser.parse_args(argv)

    stats = collect()
    if options.update:
        _write_baseline(stats)
        report(stats)
        return 0
    if options.report:
        report(stats)
        return 0
    if not _load_baseline():
        print('缺少基线文件，先跑 --update。', file=sys.stderr)
        return 1
    return check(stats)


if __name__ == '__main__':
    raise SystemExit(main())
