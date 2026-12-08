/* 全站页面 smoke：登录后逐页打开，抓 HTTP 状态、JS 异常、console error 和失败的网络请求。
   和 alert_result_summary_live.cjs 一样依赖 demo 起来 + 已登录，所以不带 .test 后缀：
      node tests/browser/page_smoke_live.cjs
   DEMO_BASE_URL / DEMO_USER / DEMO_PASSWORD 可覆盖默认值。 */
'use strict';
const {launchBrowser} = require('./_launch.cjs');

const BASE = process.env.DEMO_BASE_URL || 'http://127.0.0.1:8000';
const USER = process.env.DEMO_USER || 'admin';
const PASSWORD = process.env.DEMO_PASSWORD || 'admin';

const PAGES = [
    '/', '/alerts/', '/tasks/', '/records/inspections/', '/records/errors/',
    '/assets/networks/', '/assets/computers/', '/assets/servers/', '/assets/weakcurrent/',
    '/assets/people/', '/domain/accounts/', '/domain/computers/', '/domain/groups/',
    '/operations/topology/', '/ai/', '/maintenance/', '/network/ip/', '/inspections/issue-severity/',
];

(async () => {
    const browser = await launchBrowser();
    const failures = [];
    let checked = 0;
    try {
        const context = await browser.newContext();
        const page = await context.newPage();
        page.setDefaultTimeout(20000);

        await page.goto(`${BASE}/login/`, {waitUntil: 'domcontentloaded'});
        await page.locator('#id_username').fill(USER);
        await page.locator('#id_password').fill(PASSWORD);
        await Promise.all([
            page.waitForURL((url) => !url.pathname.startsWith('/login/'), {timeout: 20000}),
            page.locator('form button[type=submit]').click(),
        ]);

        for (const path of PAGES) {
            const errors = [];
            const badRequests = [];
            const onPageError = (e) => errors.push('pageerror: ' + e.message);
            const onConsole = (m) => { if (m.type() === 'error') errors.push('console: ' + m.text().slice(0, 120)); };
            const onResponse = (r) => {
                if (r.status() >= 400 && !r.url().includes('/favicon')) {
                    badRequests.push(r.status() + ' ' + new URL(r.url()).pathname);
                }
            };
            page.on('pageerror', onPageError);
            page.on('console', onConsole);
            page.on('response', onResponse);
            try {
                const resp = await page.goto(BASE + path, {waitUntil: 'domcontentloaded'});
                await page.waitForTimeout(600);
                const status = resp ? resp.status() : 0;
                checked += 1;
                const problems = [];
                if (status !== 200) problems.push('HTTP ' + status);
                if (errors.length) problems.push(errors.join(' | '));
                if (badRequests.length) problems.push('bad requests: ' + badRequests.join(', '));
                if (problems.length) {
                    failures.push(path + ' -> ' + problems.join(' ; '));
                    console.log('[FAIL] ' + path + ' :: ' + problems.join(' ; '));
                } else {
                    console.log('[ok] ' + path);
                }
            } catch (e) {
                failures.push(path + ' -> ' + e.message.split('\n')[0]);
                console.log('[FAIL] ' + path + ' :: ' + e.message.split('\n')[0]);
            } finally {
                page.off('pageerror', onPageError);
                page.off('console', onConsole);
                page.off('response', onResponse);
            }
        }
    } finally {
        await browser.close();
    }
    console.log('');
    console.log('checked ' + checked + ' pages, failures ' + failures.length);
    if (failures.length) {
        for (const f of failures) console.log('  - ' + f);
        process.exitCode = 1;
    }
})();