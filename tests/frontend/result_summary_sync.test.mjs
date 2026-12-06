/* 岛内翻页/排序只换表体，工具栏里那条「共 N 条」是服务端渲染的，得自己回写。
   这里锁三件事：文案与服务端一致、写的是工作区里的那一份、走 request()/load()
   真的会写（而不是只在某个分支里写）。 */
import test from 'node:test';
import assert from 'node:assert/strict';

import {summaryText, writeResultSummary} from '../../static/app/vue/composables/use_table.mjs';
import WorkspaceTable from '../../static/app/vue/components/workspace_table.mjs';
import AlertList from '../../static/app/vue/pages/alert_list.mjs';
import {api} from '../../static/app/vue/api.mjs';

/* 服务端首屏那份文案（index/templates/common/table_workspace.html）：
   有数据是「共 N 条，当前显示第 X–Y 条」，没数据是「共 0 条，当前无结果」。 */
const SERVER_WITH_ROWS = '共 222 条，当前显示第 21–40 条';
const SERVER_EMPTY = '共 0 条，当前无结果';

function summaryNode(text = '首屏的旧文案') {
    return {textContent: text};
}

function fakeRoot(summary) {
    const workspace = {
        querySelector: (selector) => (selector === '[data-result-summary]' ? summary : null),
    };
    return {
        closest: (selector) => (selector === '[data-table-workspace]' ? workspace : null),
    };
}

function withApiGet(payload, run) {
    const original = api.get;
    api.get = async () => payload;
    try {
        return run();
    } finally {
        api.get = original;
    }
}

test('条数文案与服务端首屏一字不差', () => {
    assert.equal(summaryText(222, 21, 40), SERVER_WITH_ROWS);
    assert.equal(summaryText(0, 0, 0), SERVER_EMPTY);
    // 页码边界：只有 1 行、共 1 行，也要按「第 1–1 条」的格式写。
    assert.equal(summaryText(1, 1, 1), '共 1 条，当前显示第 1–1 条');
});

test('写回的是所在工作区里的那条提示；找不到就静默不动', () => {
    const summary = summaryNode();
    writeResultSummary(fakeRoot(summary), {count: 222, from: 21, to: 40});
    assert.equal(summary.textContent, SERVER_WITH_ROWS);

    // 没有工具栏的页面（showToolbar=true / 详情页）不该炸。
    assert.doesNotThrow(() => writeResultSummary(fakeRoot(null), {count: 1, from: 1, to: 1}));
});

function requestContext(payload, {showToolbar, summary}) {
    const context = Object.assign(Object.create(null), WorkspaceTable.methods);
    Object.assign(context, {
        endpoint: '/api/v1/alert-events/',
        draftFilters: {},
        pageSize: 20,
        sortKey: '',
        sortOrder: 'desc',
        loading: false,
        error: '',
        selectedIds: ['9'],
        showToolbar,
        $el: fakeRoot(summary),
    });
    return context;
}

test('workspace_table 翻到第 2 页后回写条数提示', async () => {
    const summary = summaryNode();
    const context = requestContext({}, {showToolbar: false, summary});
    await withApiGet({
        results: [], count: 222, page: 2, pages: 12, page_size: 20,
        start_index: 21, end_index: 40,
    }, () => context.request({page: 2}));
    assert.equal(summary.textContent, SERVER_WITH_ROWS);
});

test('workspace_table 结果为空时写「当前无结果」而不是 0–0', async () => {
    const summary = summaryNode();
    const context = requestContext({}, {showToolbar: false, summary});
    await withApiGet({
        results: [], count: 0, page: 1, pages: 1, page_size: 20,
        start_index: 0, end_index: 0,
    }, () => context.request({page: 1}));
    assert.equal(summary.textContent, SERVER_EMPTY);
});

test('showToolbar=true 的页面上没有服务端那份提示，不许动别人的 DOM', async () => {
    const summary = summaryNode();
    const context = requestContext({}, {showToolbar: true, summary});
    await withApiGet({
        results: [], count: 222, page: 2, pages: 12, page_size: 20,
        start_index: 21, end_index: 40,
    }, () => context.request({page: 2}));
    assert.equal(summary.textContent, '首屏的旧文案');
});

test('告警岛的 load() 翻页后同样回写', async () => {
    globalThis.window = {location: {search: ''}};
    const summary = summaryNode();
    const context = Object.assign(Object.create(null), AlertList.methods);
    Object.assign(context, {
        endpoint: '/api/v1/alert-events/',
        loading: false,
        error: '',
        page: 1,
        jumpPage: 1,
        totalPages: 12,
        sortKey: 'occurred_at',
        sortOrder: 'desc',
        $el: fakeRoot(summary),
    });
    await withApiGet({
        results: [], count: 222, page: 2, pages: 12,
        start_index: 21, end_index: 40,
    }, () => context.load(2));
    assert.equal(summary.textContent, SERVER_WITH_ROWS);
    assert.equal(context.currentPage, 2);
});
