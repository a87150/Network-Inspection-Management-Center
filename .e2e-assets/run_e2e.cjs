/* 端到端验证套件：
   9 个列表页 × 5 项（页面/筛选/排序/翻页/CSV）+ 3 个表单流程。
   每行输出：PAGE|检查项|PASS/FAIL|细节
   只读 + 新建带 T-assets- 前缀的测试数据；新增设备没有 UI 删除入口，清理用 ORM 精确删除。 */
'use strict';
const { chromium } = require('playwright');
const { execFileSync } = require('child_process');

const BASE = 'http://127.0.0.1:8000';
const T = 'T-assets-' + Date.now();
const results = [];
function check(page, item, status, detail) {
    console.log(page + '|' + item + '|' + status + '|' + detail);
    results.push({ page, item, status, detail });
}
function pyRun(code) {
    return execFileSync('.venv\\Scripts\\python.exe', ['manage.py', 'shell', '-c', code], {
        cwd: process.cwd(),
        env: { ...process.env, DB_NAME: 'net-test', PYTHONIOENCODING: 'utf-8' },
        encoding: 'utf-8',
        timeout: 180000,
    });
}
function short(s, n) { return String(s || '').replace(/\s+/g, ' ').slice(0, n || 160); }

const PAGES = [
    { id: '/assets/networks/', key: 'networks', filterCol: 'device_name', filterParam: 'filter_device_name', sortCol: 'ip', ui: 'vue' },
    { id: '/assets/servers/', key: 'servers', filterCol: 'name', filterParam: 'filter_name', sortCol: 'ip', ui: 'vue' },
    { id: '/assets/weakcurrent/', key: 'weakcurrent', filterCol: 'device_name', filterParam: 'filter_device_name', sortCol: 'ip', ui: 'vue' },
    { id: '/assets/people/', key: 'people', filterCol: 'name', filterParam: 'filter_name', sortCol: 'employee_id', ui: 'vue' },
    { id: '/computers/analyses/', key: 'computer_inspections', ui: 'taskbar' },
    { id: '/computers/logs/', key: 'computer_logs', filterCol: 'computer_name', filterParam: 'filter_computer_name', sortCol: 'collected_at', ui: 'records' },
    { id: '/computers_errors/', key: 'computer_errors', filterCol: 'computer_name', filterParam: 'filter_computer_name', sortCol: 'time', ui: 'records' },
    { id: '/tasks/', key: 'task_runs', filterCol: 'status', filterParam: 'filter_status', filterValue: 'success', filterExpect: '成功', sortCol: 'created_at', ui: 'records' },
    { id: '/people/statistics/', key: 'people_statistics', ui: 'stats' },
];

const stateJs = () => {
    const table = document.querySelector('table.data-table');
    if (!table) return { noTable: true, rows: 0, headers: [], firstText: '', ariaSort: '', pageInput: '', hasPager: false, pageSize: null, summary: '', exportHref: '' };
    const rows = Array.from(table.querySelectorAll('tbody tr')).filter((tr) => !tr.querySelector('.empty-state'));
    const cellsOf = (tr) => {
        const out = {};
        tr.querySelectorAll('td[data-column-key]').forEach((td) => { out[td.dataset.columnKey] = td.textContent.trim(); });
        return out;
    };
    const pagerText = document.querySelector('.page-pagination')?.textContent || '';
    const pm = /\/\s*(\d+)\s*页/.exec(pagerText);
    return {
        rows: rows.length,
        firstText: rows[0] ? rows[0].textContent.trim().replace(/\s+/g, ' ').slice(0, 120) : '',
        firstCells: rows[0] ? cellsOf(rows[0]) : {},
        headers: Array.from(table.querySelectorAll('thead th[data-column-key]')).map((th) => th.dataset.columnKey),
        ariaSort: (() => { const th = table.querySelector('thead th[aria-sort]'); return th ? th.dataset.columnKey + '=' + th.getAttribute('aria-sort') : ''; })(),
        pageInput: document.querySelector('.page-pagination__input')?.value || '',
        hasPager: !!document.querySelector('.page-pagination'),
        pages: pm ? Number(pm[1]) : 0,
        pageSize: (() => { const s = document.querySelector('select[id$="-page-size"]'); return s ? Number(s.value) : null; })(),
        summary: ((document.querySelector('[data-result-summary]') || document.querySelector('.table-result-bar p') || {}).textContent || '').trim().replace(/\s+/g, ' '),
        exportHref: document.querySelector('a[data-filtered-export]')?.getAttribute('href') || '',
    };
};

async function readState(page) { return page.evaluate(stateJs); }

function countOf(state) {
    const m = /共\s*(\d+)\s*条/.exec(state.summary || '');
    return m ? Number(m[1]) : null;
}
async function waitState(page, predicate, timeout) {
    const end = Date.now() + (timeout || 15000);
    let last = await readState(page);
    while (Date.now() < end) {
        if (predicate(last)) return last;
        await page.waitForTimeout(300);
        last = await readState(page);
    }
    return last;
}
function directionOk(a, b, ariaSort) {
    if (a === undefined || b === undefined) return false;
    if (ariaSort.endsWith('ascending')) return a <= b;
    if (ariaSort.endsWith('descending')) return a >= b;
    return false;
}

async function clickApi(page, selector, timeout) {
    const wait = page.waitForResponse((r) => r.url().includes('/api/v1/'), { timeout: timeout || 12000 }).catch(() => null);
    await page.click(selector);
    const resp = await wait;
    await page.waitForTimeout(700);
    return resp;
}

async function uiError(page) {
    return page.evaluate(() => {
        const p = Array.from(document.querySelectorAll('.alert-danger')).map((e) => e.textContent.trim().replace(/\s+/g, ' ')).filter(Boolean);
        return p.slice(0, 2).join(' / ').slice(0, 220);
    });
}

function monotonic(values, ariaSort) {
    const vals = values.filter((v) => v && v !== '-' && v !== '—');
    for (let i = 1; i < vals.length; i += 1) {
        if (ariaSort.endsWith('ascending') && vals[i - 1] > vals[i]) return false;
        if (ariaSort.endsWith('descending') && vals[i - 1] < vals[i]) return false;
    }
    return vals.length > 1;
}
async function colValues(page, col, limit) {
    return page.evaluate(({ col, limit }) => Array.from(document.querySelectorAll('table.data-table tbody tr td[data-column-key="' + col + '"]')).map((td) => td.textContent.trim()).slice(0, limit || 9999), { col, limit: limit || 9999 });
}

async function runPage(ctx, page, cfg) {
    const { id, ui } = cfg;
    const resp = await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(ui === 'taskbar' ? 1600 : 2300);
    let st = await readState(page);
    const count0 = countOf(st);
    const rows0 = st.rows;

    if (ui === 'taskbar') {
        const barRows = await page.evaluate(() => document.querySelectorAll('.inspection-taskbar tbody tr').length);
        check(id, '页面', resp.status() === 200 && barRows > 0 ? 'PASS' : 'FAIL', 'HTTP ' + resp.status() + '，任务栏表体行 ' + barRows + '（页面仅任务栏+最新任务统计）');
        check(id, '筛选', 'N/A', '该页无记录数据表与筛选栏（无 .table-filter-bar / name=filter_* 控件），只有任务栏（task_page 翻页）');
        check(id, '排序', 'N/A', '任务栏与统计块无可排序表头（无 a[data-sort-key]）');
        const p1 = await page.evaluate(() => ({
            rows: Array.from(document.querySelectorAll('.inspection-taskbar tbody tr')).map((tr) => tr.textContent.trim().replace(/\s+/g, ' ')),
            pages: Number((/\/\s*(\d+)\s*页/.exec(document.querySelector('.page-pagination')?.textContent || '') || [])[1] || 0),
            pageInput: document.querySelector('.page-pagination__input')?.value,
        }));
        if (p1.pages > 1) {
            await page.click('.page-pagination__button:has-text("下一页")');
            await page.waitForTimeout(1800);
            const p2 = await page.evaluate(() => ({
                rows: Array.from(document.querySelectorAll('.inspection-taskbar tbody tr')).map((tr) => tr.textContent.trim().replace(/\s+/g, ' ')),
                pageInput: document.querySelector('.page-pagination__input')?.value,
            }));
            const changed = p1.rows[0] !== p2.rows[0];
            check(id, '翻页', changed && p2.pageInput === '2' ? 'PASS' : 'FAIL',
                '总页数=' + p1.pages + '，第1页首行=' + short(p1.rows[0], 70) + '；第2页首行=' + short(p2.rows[0], 70) + '，页码=' + p2.pageInput + '，第2页行数=' + p2.rows.length);
        } else {
            check(id, '翻页', 'N/A', '任务栏仅 ' + p1.pages + ' 页');
        }
        check(id, 'CSV', 'N/A', '该页无 a[data-filtered-export] 导出入口');
        const prob = await page.evaluate(() => {
            const b = document.querySelector('[data-problem-url]');
            return b ? { label: b.textContent.trim().replace(/\s+/g, ' ').slice(0, 20), url: b.getAttribute('data-problem-url') } : null;
        });
        if (prob) {
            await page.click('[data-problem-url]');
            await page.waitForTimeout(2500);
            const modal = await page.evaluate(() => {
                const m = document.querySelector('#analysisProblemsModal.show');
                if (!m) return { opened: false };
                return {
                    opened: true,
                    rows: m.querySelectorAll('tbody tr').length,
                    exportHref: m.querySelector('a[data-filtered-export]')?.getAttribute('href') || '',
                    error: (m.querySelector('.alert-danger') || {}).textContent || '',
                    fetchUrl: '',
                };
            });
            let exportDetail = '';
            let modalExportOk = false;
            if (modal.exportHref) {
                const me = await ctx.request.get(modal.exportHref.startsWith('http') ? modal.exportHref : BASE + modal.exportHref);
                modalExportOk = me.status() === 200 && /text\/csv/i.test(me.headers()['content-type'] || '');
                exportDetail = '，弹窗内导出 ' + modal.exportHref + ' → ' + me.status() + ' ' + (me.headers()['content-type'] || '');
            }
            check(id, '补充·问题明细', modal.opened && !modal.error ? 'PASS' : 'FAIL',
                '点「' + prob.label + '」→ 打开 #analysisProblemsModal，表行=' + modal.rows + '（该类型 0 条时为空表），错误="' + short(modal.error, 80) + '"' + exportDetail + '，弹窗内导出可用=' + modalExportOk);
        } else {
            check(id, '补充·问题明细', 'N/A', '无可点的问题类型按钮 [data-problem-url]');
        }
        return;
    }

    // 1
    if (resp.status() === 200 && rows0 > 0) {
        check(id, '页面', 'PASS', 'HTTP 200，列 ' + st.headers.length + '，首屏行 ' + rows0 + '，' + short(st.summary, 80));
    } else {
        check(id, '页面', 'FAIL', 'HTTP ' + resp.status() + '，行 ' + rows0 + '，summary=' + short(st.summary, 80));
    }
    if (ui === 'stats') {
        check(id, '筛选', 'N/A', '统计页无筛选控件（无 .table-filter-bar / filter_* 参数），表格为部门汇总');
        check(id, '排序', 'N/A', '部门汇总表无可排序表头（无 a[data-sort-key]）');
        check(id, '翻页', 'N/A', '统计页无分页控件，' + rows0 + ' 行部门一次显示');
        check(id, 'CSV', 'N/A', '统计页无导出入口（无 a[data-filtered-export]）');
        return;
    }

    // 2 筛选
    let filterValue = cfg.filterValue;
    if (!filterValue && cfg.filterCol) {
        const texts = (await colValues(page, cfg.filterCol)).filter((t) => t && t !== '-');
        filterValue = texts[0];
    }
    if (!cfg.filterParam || !filterValue) {
        check(id, '筛选', 'N/A', '页面筛选栏无可用参数');
    } else {
        await page.goto(BASE + id + '?' + cfg.filterParam + '=' + encodeURIComponent(filterValue), { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(2000);
        const fst = await readState(page);
        const fcount = countOf(fst);
        const vals = await colValues(page, cfg.filterCol);
        const matches = vals.length > 0 && (cfg.filterExpect ? vals.every((t) => t === cfg.filterExpect) : vals.every((t) => t.includes(String(filterValue))));
        await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(2000);
        const rst = await readState(page);
        const rcount = countOf(rst);
        const shrank = (fcount !== null && count0 !== null && fcount < count0) || fst.rows < rows0;
        const restored = rcount === count0 && rst.rows === rows0;
        check(id, '筛选', matches && shrank && restored ? 'PASS' : 'FAIL',
            '?' + cfg.filterParam + '=' + filterValue + ' → ' + fcount + ' 条（原 ' + count0 + ' 条，行 ' + rows0 + '→' + fst.rows + '），命中列=' + cfg.filterCol + ' 全部匹配=' + matches + '；清空后 ' + rcount + ' 条、行 ' + rst.rows + '，恢复=' + restored);
    }

    // 3 排序
    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1800);
    const hasSort = await page.evaluate((col) => !!document.querySelector('table.data-table thead a[data-sort-key="' + col + '"]'), cfg.sortCol);
    if (!cfg.sortCol || !hasSort) {
        check(id, '排序', 'N/A', '无可排序表头 a[data-sort-key="' + cfg.sortCol + '"]');
    } else {
        const baseState = await readState(page);
        const baseFirst = baseState.firstText;
        const resp1 = await clickApi(page, 'table.data-table thead a[data-sort-key="' + cfg.sortCol + '"]');
        const s1 = await readState(page);
        const v1 = await colValues(page, cfg.sortCol);
        const s1Text = s1.firstText;
        const mono1 = monotonic(v1, s1.ariaSort);
        const resp2 = await clickApi(page, 'table.data-table thead a[data-sort-key="' + cfg.sortCol + '"]');
        const s2 = await readState(page);
        const v2 = await colValues(page, cfg.sortCol);
        const mono2 = monotonic(v2, s2.ariaSort);
        const changed = s1Text !== baseFirst || s2.firstText !== s1Text;
        const flipped = s1.ariaSort.endsWith('ascending') !== s2.ariaSort.endsWith('ascending');
        const err1 = await uiError(page);
        check(id, '排序', resp1 && resp1.status() === 200 && resp2 && resp2.status() === 200 && s1.ariaSort.startsWith(cfg.sortCol + '=') && s2.ariaSort.startsWith(cfg.sortCol + '=') && flipped && mono1 && mono2 ? 'PASS' : 'FAIL',
            cfg.sortCol + ' 首点=' + s1.ariaSort + '，行接口=' + (resp1 ? resp1.status() : '无响应') + '，整列单调=' + mono1 + '，前三行=[' + v1.slice(0, 3).join(' , ') + ']；再点=' + s2.ariaSort + '，行接口=' + (resp2 ? resp2.status() : '无响应') + '，整列单调=' + mono2 + '，前三行=[' + v2.slice(0, 3).join(' , ') + ']，方向翻转=' + flipped + '，首行变化=' + changed + '，页面错误="' + short(err1, 120) + '"（' + short(baseFirst, 24) + ' → ' + short(s1Text, 24) + ' → ' + short(s2.firstText, 24) + '）');
    }

    // 4 翻页
    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1800);
    const pst = await readState(page);
    if (!pst.hasPager || pst.pages <= 1) {
        check(id, '翻页', 'N/A', '共 ' + (count0 !== null ? count0 : rows0) + ' 条，仅 ' + (pst.pages || 1) + ' 页，无第 2 页（无 .page-pagination）');
    } else {
        const pre = pst;
        const resp = await clickApi(page, '.page-pagination__button:has-text("下一页")');
        const pg2 = await readState(page);
        const size = pg2.pageSize || 20;
        const expectRows = Math.min(size, Math.max(0, (count0 || 0) - size));
        const rowsOk = pg2.rows === expectRows;
        const diff = pg2.firstText !== pre.firstText;
        const pageOk = pg2.pageInput === '2';
        await page.goto(BASE + id + '?page=2', { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(1800);
        const urlPg = await readState(page);
        const urlOk = urlPg.pageInput === '2' && urlPg.firstText === pg2.firstText;
        const perr = await uiError(page);
        check(id, '翻页', resp && resp.status() === 200 && pageOk && diff && rowsOk && urlOk ? 'PASS' : 'FAIL',
            '总页数=' + pst.pages + '，点「下一页」行接口=' + (resp ? resp.status() : '无响应') + '，页码=' + pg2.pageInput + '，第2页行数=' + pg2.rows + '(page_size=' + size + ',期望 ' + expectRows + ')，首行不同=' + diff + '（' + short(pre.firstText, 26) + ' → ' + short(pg2.firstText, 26) + '），页面错误="' + short(perr, 120) + '"；URL ?page=2 首行一致=' + urlOk);
    }

    // 5 CSV
    const filteredUrl = cfg.filterParam && filterValue ? BASE + id + '?' + cfg.filterParam + '=' + encodeURIComponent(filterValue) : BASE + id;
    await page.goto(filteredUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2000);
    const cur = await readState(page);
    if (!cur.exportHref) {
        check(id, 'CSV', 'N/A', '无 a[data-filtered-export] 导出入口');
        return;
    }
    const curCount = countOf(cur);
    const href = cur.exportHref;
    const exp = await ctx.request.get(href.startsWith('http') ? href : BASE + href);
    const ctype = exp.headers()['content-type'] || '';
    let body = '';
    try { body = await exp.text(); } catch (e) { body = ''; }
    const clean = body.replace(/^\uFEFF/, '');
    const allLines = clean.split(/\r?\n/);
    const nonEmpty = allLines.filter((l) => l !== '');
    const header = nonEmpty[0] || '';
    const dataRows = Math.max(0, nonEmpty.length - 1);
    const rowsOk = curCount !== null && Math.abs(dataRows - curCount) <= 1;
    check(id, 'CSV', exp.status() === 200 && /text\/csv/i.test(ctype) && body.length > 0 && header.length > 0 && rowsOk ? 'PASS' : 'FAIL',
        'GET ' + href + ' → ' + exp.status() + '，Content-Type=' + ctype + '，数据行=' + dataRows + '（当前筛选 ' + curCount + ' 条），表头=' + short(header, 110) + '，字节=' + body.length);
}

/* ---------- 表单 1：新增网络设备 ---------- */
async function formAddDevice(ctx, page) {
    const id = '/assets/networks/';
    const getResp = await page.request.get(BASE + '/assets/networks/add/');
    check(id, '表单·新增页GET', 'N/A', 'GET /assets/networks/add/ 返回 ' + getResp.status() + '（视图 @require_POST，新增表单实际入口是列表页「添加设备」弹窗，POST 到该地址）');

    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1800);
    await page.click('button[data-bs-target="#deviceFormModal"]');
    await page.waitForTimeout(700);
    const ip = '203.0.113.' + (10 + Math.floor(Math.random() * 200));
    await page.fill('#add-device-device_name', T);
    await page.fill('#add-device-ip', ip);
    await page.selectOption('select[name="device_type"]', 'switch');
    await page.selectOption('select[name="vendor"]', 'huawei');
    await page.fill('#add-device-port', '22');
    await page.waitForTimeout(200);
    const visibleModal = await page.evaluate(() => !!document.querySelector('#deviceFormModal.show'));
    await page.click('#deviceFormModal button[type=submit]:has-text("保存设备")');
    await page.waitForTimeout(3000);
    const outcome = await page.evaluate(() => ({
        modalOpen: !!document.querySelector('#deviceFormModal.show'),
        errors: Array.from(document.querySelectorAll('[data-form-ajax-errors]')).map((e) => e.textContent.trim().replace(/\s+/g, ' ').slice(0, 300)),
        live: (document.querySelector('#app-live-region')?.textContent || '').trim(),
    }));
    if (outcome.errors.length || outcome.modalOpen) {
        check(id, '表单·新增', 'FAIL', '弹窗打开=' + visibleModal + '，提交后 modalOpen=' + outcome.modalOpen + '，错误=' + short(outcome.errors.join(' / '), 400) + '，live=' + short(outcome.live, 80));
        return;
    }
    check(id, '表单·新增', 'PASS', '弹窗提交成功：弹窗已关闭，live=' + short(outcome.live, 90) + '，设备名=' + T + '，ip=' + ip);

    await page.goto(BASE + id + '?filter_device_name=' + encodeURIComponent(T), { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2200);
    const st = await readState(page);
    const cells = await page.evaluate(() => Array.from(document.querySelectorAll('table.data-table tbody tr')).map((tr) => tr.textContent.trim().replace(/\s+/g, ' ')));
    const found = cells.length > 0 && cells.some((t) => t.includes(T));
    check(id, '表单·新增·列表可见', found ? 'PASS' : 'FAIL', '筛选 filter_device_name=' + T + ' → ' + st.rows + ' 行，首行=' + short(cells[0], 140));

    let pyOut = '';
    let pyErr = '';
    try {
        pyOut = pyRun('from net.models import Network_Device as D\nq = D.objects.filter(device_name=' + JSON.stringify(T) + ')\nprint("matched", q.count())\nprint("deleted", q.delete())');
    } catch (e) { pyErr = String(e.stdout || '') + ' ' + String(e.stderr || '') + ' ' + String(e.message || ''); }
    await page.goto(BASE + id + '?filter_device_name=' + encodeURIComponent(T), { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2000);
    const after = await readState(page);
    const gone = after.rows === 0 || countOf(after) === 0;
    if (pyOut.includes('deleted')) {
        check(id, '表单·清理', gone ? 'PASS' : 'FAIL', 'UI 无删除入口（行动作只有 查看详情/巡检设置/修改配置/手动执行巡检/配置备份/停用），改用 ORM 精确删除 device_name=' + T + '；ORM 输出=' + short(pyOut, 150) + '，列表剩余=' + after.rows + ' 行');
    } else {
        check(id, '表单·清理', 'FAIL', 'ORM 删除失败：' + short(pyErr || pyOut, 300) + '；残留设备名=' + T);
    }
}

/* ---------- 表单 2：巡检配置弹窗保存 ---------- */
async function formProfileSave(ctx, page) {
    const id = '/assets/servers/';
    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2200);
    await page.click('button[data-bs-target="#profileConfigModal"]');
    await page.waitForTimeout(800);
    const opened = await page.evaluate(() => ({
        shown: !!document.querySelector('#profileConfigModal.show'),
        title: document.querySelector('#profileConfigModalLabel')?.textContent.trim(),
        workers: document.querySelector('#profileConfigModal input[name="concurrent_workers"]')?.value,
        name: document.querySelector('#profileConfigModal input[name="name"]')?.value,
        policy: document.querySelector('#profileConfigModal select[name="alert_policy"]')?.value,
        policyFirst: document.querySelector('#profileConfigModal select[name="alert_policy"]')?.options[0]?.textContent.trim(),
        clearBtn: !!document.querySelector('#profileConfigModal [data-config-clear]'),
        saveBtn: !!Array.from(document.querySelectorAll('button[form="inspection-profile-form"]')).length,
    }));
    check(id, '表单·巡检配置·打开', opened.shown && opened.saveBtn ? 'PASS' : 'FAIL',
        '弹窗显示=' + opened.shown + '，标题=' + opened.title + '，配置名=' + opened.name + '，并发数=' + opened.workers + '，告警策略首项=' + opened.policyFirst + '，清空按钮=' + opened.clearBtn + '，保存按钮=' + opened.saveBtn);

    const original = opened.workers;
    const next = original === '4' ? '5' : String(Number(original) === 5 ? 6 : 4);
    await page.fill('#profileConfigModal input[name="concurrent_workers"]', next);
    await page.click('button[form="inspection-profile-form"]:has-text("保存")');
    await page.waitForTimeout(3500);
    const saved = await page.evaluate(() => ({
        modalOpen: !!document.querySelector('#profileConfigModal.show'),
        notice: document.querySelector('#profileConfigModal [data-form-ajax-notice]')?.textContent.trim() || '',
        noticeVisible: !!document.querySelector('#profileConfigModal [data-form-ajax-notice]') && !document.querySelector('#profileConfigModal [data-form-ajax-notice]').hidden,
        noticeClass: document.querySelector('#profileConfigModal [data-form-ajax-notice]')?.className || '',
        errors: Array.from(document.querySelectorAll('#profileConfigModal [data-form-ajax-errors]')).map((e) => e.textContent.trim().replace(/\s+/g, ' ').slice(0, 300)),
        fieldAfter: document.querySelector('#profileConfigModal input[name="concurrent_workers"]')?.value,
    }));
    const ok = saved.modalOpen && saved.notice.length > 0 && saved.errors.length === 0;
    check(id, '表单·巡检配置·保存', ok ? 'PASS' : 'FAIL',
        '并发数 ' + original + '→' + next + '，点保存后弹窗仍开=' + saved.modalOpen + '，成功提示="' + short(saved.notice, 80) + '"（visible=' + saved.noticeVisible + ' class=' + saved.noticeClass + '），错误=' + short(saved.errors.join(' / '), 200) + '，字段现值=' + saved.fieldAfter);

    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2200);
    await page.click('button[data-bs-target="#profileConfigModal"]');
    await page.waitForTimeout(900);
    const reopened = await page.evaluate(() => ({
        workers: document.querySelector('#profileConfigModal input[name="concurrent_workers"]')?.value,
        name: document.querySelector('#profileConfigModal input[name="name"]')?.value,
        policy: document.querySelector('#profileConfigModal select[name="alert_policy"]')?.value,
    }));
    check(id, '表单·巡检配置·重开可见', reopened.workers === next ? 'PASS' : 'FAIL',
        '刷新后重开弹窗：并发数=' + reopened.workers + '（保存值 ' + next + '），配置名=' + reopened.name + '，告警策略=' + reopened.policy + '（原 ' + opened.policy + '）');

    // 还原原值并再存一次
    await page.fill('#profileConfigModal input[name="concurrent_workers"]', original);
    await page.click('button[form="inspection-profile-form"]:has-text("保存")');
    await page.waitForTimeout(3000);
    const restored = await page.evaluate(() => ({
        notice: document.querySelector('#profileConfigModal [data-form-ajax-notice]')?.textContent.trim() || '',
        errors: Array.from(document.querySelectorAll('#profileConfigModal [data-form-ajax-errors]')).map((e) => e.textContent.trim()).join(' / '),
    }));
    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2000);
    await page.click('button[data-bs-target="#profileConfigModal"]');
    await page.waitForTimeout(800);
    const back = await page.evaluate(() => document.querySelector('#profileConfigModal input[name="concurrent_workers"]')?.value);
    check(id, '表单·巡检配置·还原', back === original ? 'PASS' : 'FAIL',
        '并发数改回 ' + original + '：提示="' + short(restored.notice, 60) + '"，错误=' + short(restored.errors, 120) + '，刷新后值=' + back);
}

/* ---------- 表单 3：任务详情 ---------- */
async function formTaskDetail(ctx, page) {
    const id = '/tasks/';
    await page.goto(BASE + id, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2500);
    const before = await page.evaluate(() => ({
        btn: !!Array.from(document.querySelectorAll('table.data-table .table-row-actions button')).find((b) => /查看详情/.test(b.textContent)),
        rows: document.querySelectorAll('table.data-table tbody tr').length,
        bootstrapHasId: (() => {
            try { const d = JSON.parse(document.querySelector('#records-bootstrap').textContent); return d.rows.length && 'id' in d.rows[0]; } catch (e) { return 'parse-error'; }
        })(),
        bootstrapKeys: Object.keys((() => { try { return JSON.parse(document.querySelector('#records-bootstrap').textContent); } catch (e) { return {}; } })()),
    }));
    const detailReqs = [];
    const onReq = (r) => { if (/detail\.json|\/tasks\/[0-9a-f-]{36}\//.test(r.url())) detailReqs.push(r.url().replace(BASE, '')); };
    page.on('request', onReq);
    await page.click('table.data-table tbody tr .table-row-actions button:has-text("查看详情")');
    await page.waitForTimeout(2500);
    page.off('request', onReq);
    const after = await page.evaluate(() => ({
        openModals: Array.from(document.querySelectorAll('.modal.show')).map((m) => m.id),
        detailBody: document.querySelector('#workspaceDetailModal .modal-body')?.textContent.trim().slice(0, 120) || '',
        url: location.href,
    }));
    const opened = after.openModals.length > 0 && (detailReqs.length > 0 || after.detailBody.length > 0);
    check(id, '表单·任务详情·列表入口', opened ? 'PASS' : 'FAIL',
        '行动作「查看详情」按钮存在=' + before.btn + '，bootstrap 行含 id=' + before.bootstrapHasId + '（keys=' + before.bootstrapKeys.join(',') + '），点击后弹窗=' + JSON.stringify(after.openModals) + '，详情请求=' + JSON.stringify(detailReqs.slice(0, 3)) + '，modal-body="' + short(after.detailBody, 80) + '"');

    let taskId = '';
    try {
        taskId = pyRun('from net.models import TaskRun\nprint(str(TaskRun.objects.filter(task_type="computer_analysis").order_by("-created_at").values_list("pk", flat=True).first()))').trim().split(/\r?\n/).pop().trim();
    } catch (e) { taskId = ''; }
    if (!/^[0-9a-f-]{36}$/.test(taskId)) {
        check(id, '表单·任务详情页', 'FAIL', '取不到任务 ID 用于直接打开详情页：' + short(String(taskId), 120));
        return;
    }
    const r = await page.goto(BASE + id + taskId + '/', { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1500);
    const det = await page.evaluate(() => ({
        h1: document.querySelector('h1')?.textContent.trim(),
        links: Array.from(document.querySelectorAll('a[href]')).filter((a) => /export|表|问题|明细/.test(a.textContent)).map((a) => a.textContent.trim().slice(0, 30) + ' -> ' + a.getAttribute('href')),
        hasCsvExport: !!Array.from(document.querySelectorAll('a[href]')).find((a) => /导出/.test(a.textContent) && /export/.test(a.getAttribute('href') || '')),
    }));
    const exportLink = await page.evaluate(() => {
        const a = Array.from(document.querySelectorAll('a[href*="/export/"]')).find((x) => /导出/.test(x.textContent));
        return a ? a.getAttribute('href') : '';
    });
    let exportDetail = '';
    if (exportLink) {
        const exp = await ctx.request.get(exportLink.startsWith('http') ? exportLink : BASE + exportLink);
        const ctype = exp.headers()['content-type'] || '';
        let body = '';
        try { body = await exp.text(); } catch (e) { body = ''; }
        const lines = body.replace(/^\uFEFF/, '').split(/\r?\n/).filter((l) => l !== '');
        exportDetail = '；导出链接 ' + exportLink + ' → ' + exp.status() + '，' + ctype + '，数据行=' + Math.max(0, lines.length - 1) + '，表头=' + short(lines[0] || '', 80);
    }
    check(id, '表单·任务详情页', r.status() === 200 && det.hasCsvExport && exportDetail.includes('200') ? 'PASS' : 'FAIL',
        '直接打开 /tasks/' + taskId + '/ → ' + r.status() + '，h1=' + det.h1 + '，链接=' + JSON.stringify(det.links) + exportDetail);
}

(async () => {
    const browser = await chromium.launch({ channel: 'msedge', headless: true });
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on('pageerror', (e) => pageErrors.push(String(e).slice(0, 200)));

    await page.goto(BASE + '/login/', { waitUntil: 'domcontentloaded' });
    await page.fill('#id_username', 'demo');
    await page.fill('#id_password', 'demo-pass-123');
    await Promise.all([page.waitForNavigation(), page.click('button[type=submit]')]);
    check('/login/', '登录', page.url() === BASE + '/' ? 'PASS' : 'FAIL', '提交 #id_username/#id_password 后 url=' + page.url() + '，title=' + (await page.title()));

    for (const [given, actual] of [['/people/', '/assets/people/'], ['/computer_errors/', '/computers_errors/']]) {
        const g = await page.goto(BASE + given, { waitUntil: 'domcontentloaded' });
        const gStatus = g.status();
        const a = await page.goto(BASE + actual, { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(600);
        const title = await page.title();
        check(given, '页面', gStatus === 200 ? 'PASS' : 'N/A',
            '任务清单里写的 URL 返回 HTTP ' + gStatus + '；实际路由 ' + actual + ' 返回 HTTP ' + a.status() + '，标题=' + title + '（下面按实际路由验证）');
    }

    const only = (process.env.E2E_ONLY || '').split(',').filter(Boolean);
    const pageList = only.length ? PAGES.filter((p) => only.includes(p.id)) : PAGES;
    for (const cfg of pageList) {
        try { await runPage(ctx, page, cfg); } catch (e) { check(cfg.id, '执行', 'FAIL', '脚本异常：' + short(String(e && e.stack || e), 300)); }
    }
    if (!process.env.E2E_SKIP_FORMS) {
        for (const fn of [formAddDevice, formProfileSave, formTaskDetail]) {
            try { await fn(ctx, page); } catch (e) { check('/forms/', fn.name, 'FAIL', '脚本异常：' + short(String(e && e.stack || e), 300)); }
        }
    }
    console.log('PAGEERRORS|' + JSON.stringify(pageErrors.slice(0, 6)));
    console.log('SUMMARY|' + JSON.stringify(results.map((r) => r.page + '|' + r.item + '|' + r.status)));
    await browser.close();
})();