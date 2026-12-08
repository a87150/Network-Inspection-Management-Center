/* /alerts/ 的「结果条数提示」同步验证：岛内翻页/排序/换条数之后，工具栏里那条
   服务端渲染的 [data-result-summary] 必须跟着变，文案格式与首屏完全一致。

   这条断言依赖 demo 库里的真实数据，只能在「demo 起来 + 已登录」的环境跑，
   所以文件名不带 .test.cjs，CI 的 node --test "tests/browser/*.test.cjs" 不会收它。
   跑法（先 `python -m deploy.demo --port 8000` 起 demo）：

       node tests/browser/alert_result_summary_live.cjs

   DEMO_BASE_URL / DEMO_USER / DEMO_PASSWORD 可覆盖默认值。 */
'use strict';

const assert = require('node:assert/strict');
const {launchBrowser} = require('./_launch.cjs');

const BASE = process.env.DEMO_BASE_URL || 'http://127.0.0.1:8000';
const USER = process.env.DEMO_USER || 'demo';
const PASSWORD = process.env.DEMO_PASSWORD || 'demo-pass-123';

const clean = (text) => String(text || '').replace(/\s+/g, ' ').trim();

function report(step, {summary, pageLabel, rows}) {
    console.log(`[ok] ${step}: ${summary} ｜ 页码 ${pageLabel} ｜ 行数 ${rows}`);
}

async function snapshot(page) {
    // 分页组件是 v-if="pages > 1"：数据不足一页时整个 nav 不渲染，这里兜住。
    const pager = page.locator('#alert-list .page-pagination__page');
    return {
        summary: clean(await page.locator('[data-result-summary]').first().textContent()),
        pageLabel: (await pager.count()) ? clean(await pager.textContent()) : '(单页，无分页控件)',
        rows: await page.locator('#alert-list tbody tr').count(),
    };
}

async function waitSummary(page, expected) {
    await page.waitForFunction(
        (needle) => ((document.querySelector('[data-result-summary]') || {}).textContent || '').includes(needle),
        expected,
        {timeout: 15000},
    );
    return snapshot(page);
}

(async () => {
    const browser = await launchBrowser();
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    try {
        // 登录：demo 账号，表单是 index/templates/registration/login.html。
        await page.goto(`${BASE}/login/`, {waitUntil: 'domcontentloaded'});
        await page.locator('#id_username').fill(USER);
        await page.locator('#id_password').fill(PASSWORD);
        await Promise.all([
            page.waitForURL((url) => !url.pathname.startsWith('/login/'), {timeout: 20000}),
            page.locator('form button[type=submit]').click(),
        ]);

        await page.goto(`${BASE}/alerts/`, {waitUntil: 'domcontentloaded'});
        await page.waitForSelector('[data-result-summary]');
        // 等岛挂完：表体和翻页都来自 Vue。
        await page.waitForSelector('#alert-list tbody tr');

        const initial = await snapshot(page);
        const total = Number(initial.summary.match(/共 (\d+) 条/)[1]);
        const totalLabel = initial.summary.match(/共 \d+ 条/)[0];
        // 首屏范围按实际条数算，别写死 20：演示库的告警条目数不是固定的。
        const shown = Math.min(20, total);
        assert.match(initial.summary, new RegExp(`^共 \\d+ 条，当前显示第 1–${shown} 条$`));
        report('首屏', initial);

        // demo 库只有个位数告警时不足一页，上面的翻页/排序/跳转分支全都没有可点的控件。
        // 这不是失败，也不该硬造数据：如实说明跳过，只锁住首屏文案格式。
        if (total <= 20) {
            console.log(`[skip] 演示库只有 ${total} 条告警，不足一页（每页 20），分页控件不渲染`);
            console.log('[pass] 仅验证首屏条数提示格式；翻页/排序/跳转/换条数未覆盖');
            return;
        }

        // 1) 下一页：条数提示必须跟到 21–40
        await page.getByRole('button', {name: '下一页'}).click();
        const next = await waitSummary(page, '第 21–40 条');
        assert.match(next.summary, /^共 \d+ 条，当前显示第 21–40 条$/);
        assert.equal(next.rows, 20);
        report('下一页', next);

        // 2) 上一页：回到 1–20
        await page.getByRole('button', {name: '上一页'}).click();
        const prev = await waitSummary(page, '第 1–20 条');
        assert.match(prev.summary, /^共 \d+ 条，当前显示第 1–20 条$/);
        report('上一页', prev);

        // 3) 排序：从第 2 页点列头，岛会退回第 1 页，范围必须重写成 1–20，总条数不许被写坏
        await page.getByRole('button', {name: '下一页'}).click();
        await waitSummary(page, '第 21–40 条');
        await page.locator('#alert-list a.table-sort-link').filter({hasText: '严重级别'}).first().click();
        const sorted = await waitSummary(page, '第 1–20 条');
        assert.match(sorted.summary, /^共 \d+ 条，当前显示第 1–20 条$/);
        assert.equal(sorted.summary.match(/共 \d+ 条/)[0], totalLabel);
        report('按严重级别排序（从第 2 页）', sorted);

        // 4) 同一页再排序：范围不变，但提示不能被写坏（空串、0–0、串行都算坏）
        const beforeSamePage = await snapshot(page);
        const firstRowBefore = clean(await page.locator('#alert-list tbody tr').first().textContent());
        await page.locator('#alert-list a.table-sort-link').filter({hasText: '事件类型'}).first().click();
        await page.waitForFunction((previous) => {
            const sortedHeader = document.querySelector('#alert-list th[aria-sort]');
            const row = document.querySelector('#alert-list tbody tr');
            const text = row ? row.textContent.replace(/\s+/g, ' ').trim() : '';
            return sortedHeader
                && sortedHeader.getAttribute('data-column-key') === 'event_type'
                && text !== ''
                && text !== previous;
        }, firstRowBefore, {timeout: 15000});
        const samePageSort = await snapshot(page);
        assert.equal(samePageSort.summary, beforeSamePage.summary);
        assert.equal(samePageSort.rows, 20);
        report('同页再排序（事件类型，范围不变）', samePageSort);

        // 5) 页码输入跳转：第 3 页 → 41–60
        const jump = page.locator('#alert-list .page-pagination__input').first();
        await jump.fill('3');
        await jump.press('Enter');
        const jumped = await waitSummary(page, '第 41–60 条');
        assert.match(jumped.summary, new RegExp(`^${totalLabel}，当前显示第 41–60 条$`));
        report('页码输入跳转 3', jumped);

        // 6) 改每页条数 50：范围 1–50，总页数按新条数重算
        const expectedPages = Math.ceil(total / 50);
        await page.locator('[data-page-size]').selectOption('50');
        const resized = await waitSummary(page, '第 1–50 条');
        assert.match(resized.summary, new RegExp(`^${totalLabel}，当前显示第 1–50 条$`));
        assert.ok(
            resized.pageLabel.includes(`/ ${expectedPages} 页`),
            `总页数应为 ${expectedPages}，实际页码条是「${resized.pageLabel}」`,
        );
        assert.equal(resized.rows, Math.min(50, total));
        report('每页条数 50', resized);

        // 7) 换完条数再翻一页：条数提示的范围宽度必须和表体实际行数一致。
        //    这里不断言 51–100：alert_list 的 load() 一直不带 page_size（请求参数从
        //    地址栏来，而换条数走的是页内刷新、地址栏不动），所以翻页会退回 20 条/页。
        //    那是另一个问题，不在这次「条数提示」的修复范围内；这里只锁住提示与
        //    表体不脱节——将来那边修好了，这条断言照样成立。
        await page.getByRole('button', {name: '下一页'}).click();
        // 等提示真的换了一行文案：文案没变说明翻页没回写（就是这次修的 bug）。
        await page.waitForFunction(
            (previous) => ((document.querySelector('[data-result-summary]') || {}).textContent || '')
                .replace(/\s+/g, ' ').trim() !== previous,
            resized.summary,
            {timeout: 15000},
        );
        const resizedNext = await snapshot(page);
        const span = resizedNext.summary.match(/第 (\d+)–(\d+) 条$/);
        assert.ok(span, `条数提示格式不对：「${resizedNext.summary}」`);
        assert.equal(Number(span[2]) - Number(span[1]) + 1, resizedNext.rows);
        assert.equal(resizedNext.summary.match(/共 \d+ 条/)[0], totalLabel);
        report('换完条数再翻下一页', resizedNext);

        console.log('[pass] 服务端渲染的 [data-result-summary] 与岛内分页、跳转、排序、条目数全部同步');
    } finally {
        await browser.close();
    }
})().catch((error) => {
    console.error('[fail]', error && error.message ? error.message : error);
    process.exitCode = 1;
});
