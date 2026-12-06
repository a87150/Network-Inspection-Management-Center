/* 列表/对比/查询页的加载失败：必须说出错误、复位 loading、保留上一份内容。
   这几个页面此前只有服务端渲染的首屏，前端请求失败没有用例保护：
   删掉对应 catch 里的赋值或 finally 里的 loading 复位，下面的用例就会红。 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { api, ApiError } from '../../static/app/vue/api.mjs';
import configurationDiff from '../../static/app/vue/pages/configuration_diff.mjs';
import publicList from '../../static/app/vue/pages/public_list.mjs';
import maintenanceList from '../../static/app/vue/pages/maintenance_list.mjs';
import ipManagement from '../../static/app/vue/pages/ip_management.mjs';

function stubGlobals() {
    globalThis.window = {
        location: {
            origin: 'http://test.local',
            href: 'http://test.local/maintenance/',
            pathname: '/maintenance/',
        },
    };
}
stubGlobals();

function fixture(page, props = {}, extra = {}) {
    const context = {...page.data.call({...props, $props: props}), ...extra};
    Object.entries(page.methods || {}).forEach(([name, method]) => {
        context[name] = method.bind(context);
    });
    return context;
}

async function withApiFailure(method, failure, body) {
    const original = api[method];
    api[method] = async () => { throw failure; };
    try {
        await body();
    } finally {
        api[method] = original;
    }
}

test('版本对比失败：显示服务端消息，loading 复位，已选版本不回滚', async () => {
    const context = fixture(
        configurationDiff,
        {against_id: 'v2', rows: [{key: 'hostname'}]},
        {selected: 'v9'},
    );
    const before = context.state;

    await withApiFailure('get', new ApiError('要对比的版本已被删除', 410),
        () => context.switchTo());

    assert.match(context.error, /要对比的版本已被删除/);
    assert.equal(context.loading, false, 'loading 不复位，切换按钮就永久禁用');
    assert.equal(context.selected, 'v9');
    // 失败不能把已有的对比结果换成半份数据。
    assert.equal(context.state, before);
});

test('公共列表加载失败：保留上一页数据，说出错误，loading 复位', async () => {
    const context = fixture(publicList, {
        q: '', filter_name: '', rows: [{name: '上一页的行'}],
        page: {number: 1, pages: 1},
    });

    await withApiFailure('get', new ApiError('列表服务暂时不可用', 503),
        () => context.load({q: 'x'}));

    assert.equal(context.error, '列表服务暂时不可用');
    assert.equal(context.state.rows[0].name, '上一页的行');
    assert.equal(context.loading, false);
});

test('公共列表的异常没有 message 时用兜底文案，而不是显示空白错误条', async () => {
    const context = fixture(publicList, {q: '', filter_name: '', rows: [], page: {number: 1}});

    await withApiFailure('get', new Error(''), () => context.load({q: 'x'}));

    assert.equal(context.error, '加载失败');
    assert.equal(context.loading, false);
});

test('维护记录加载失败：ApiError 用服务端文案，非 ApiError 用兜底文案', async () => {
    const context = fixture(maintenanceList, {
        endpoint: '/api/v1/maintenance-windows/',
        rows: [{id: 1}], page: 1, pages: 1,
    });

    await withApiFailure('get', new ApiError('维护窗口服务暂不可用', 502),
        () => context.load(1));

    assert.equal(context.error, '维护窗口服务暂不可用');
    assert.equal(context.loading, false);
    assert.equal(context.items[0].id, 1);

    await withApiFailure('get', new TypeError('boom'), () => context.load(2));

    assert.equal(context.error, '列表加载失败。');
    assert.equal(context.currentPage, 1, '加载失败不该把页码跳过去');
});

test('删除维护记录失败：说出错误、deleting 复位、列表不动', async () => {
    const context = fixture(maintenanceList, {
        endpoint: '/api/v1/maintenance-windows/',
        rows: [{id: 7}], page: 1, pages: 1,
    }, {can_administer: true});

    await withApiFailure('delete', new ApiError('当前账号没有删除权限', 403),
        () => context.remove({id: 7}));

    assert.match(context.error, /没有删除权限/);
    assert.equal(context.deleting, '', 'deleting 不复位，删除按钮永久锁住');
    assert.equal(context.items[0].id, 7);
});

test('IP 查询失败：保留上一次结果，说出错误，loading 复位', async () => {
    const previous = {label: '上一次结果', rows: []};
    const context = fixture(
        ipManagement,
        {query: '10.0.0.1', lookup: previous},
        {result: previous, term: '10.0.0.99'},
    );

    await withApiFailure('get', new ApiError('查询服务暂时不可用', 500),
        () => context.run());

    assert.equal(context.error, '查询服务暂时不可用');
    assert.equal(context.result, previous);
    assert.equal(context.loading, false);
});
