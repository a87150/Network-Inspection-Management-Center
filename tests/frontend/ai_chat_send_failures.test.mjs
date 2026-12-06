/* 发送/清空/历史加载的失败路径：本地气泡要撤回、草稿要还原、错误要说出。
   以前这些分支没有前端断言：删掉 ai_chat.mjs 对应 catch 里的 pop/还原/赋值，
   下面的用例就会红。 */
import test from 'node:test';
import assert from 'node:assert/strict';

import page from '../../static/app/vue/pages/ai_chat.mjs';

function stubGlobals() {
    globalThis.window = {
        location: {origin: 'http://test.local'},
        setTimeout: () => 0,
        clearTimeout: () => {},
    };
    globalThis.document = {querySelector: () => null, cookie: ''};
}

function response(body, options = {}) {
    const status = options.status ?? 200;
    return {
        ok: options.ok ?? (status < 400),
        status,
        redirected: false,
        url: 'http://test.local/api/ai/chat/',
        headers: {get: () => 'application/json'},
        json: async () => body,
    };
}

function queueFetch(responses) {
    const calls = [];
    globalThis.fetch = async (url, options = {}) => {
        calls.push({url: String(url), method: options.method || 'GET'});
        const next = responses.shift();
        if (!next) throw new Error('没有预置的响应了：' + url);
        return next;
    };
    return calls;
}

function fixture(extra = {}) {
    const context = {
        ...page.data.call({}),
        $nextTick: (callback) => callback(),
        $refs: {},
        ...extra,
    };
    Object.entries(page.methods).forEach(([name, method]) => {
        context[name] = method.bind(context);
    });
    return context;
}

test('发送失败：撤回本地气泡、还原草稿、错误说清楚，不留下半条对话', async () => {
    stubGlobals();
    queueFetch([response({message: '模型服务超时'}, {status: 504})]);
    const context = fixture({draft: '请总结今天的巡检结果'});

    await context.send();

    assert.equal(context.messages.length, 0, '失败的气泡要撤回，否则用户以为发出去了');
    assert.equal(context.draft, '请总结今天的巡检结果', '草稿不还原，重试要把话再打一遍');
    assert.match(context.error, /模型服务超时/);
    assert.equal(context.sending, false);
});

test('清空历史失败：保留原消息并说出错误，不假装已清空', async () => {
    stubGlobals();
    queueFetch([response({message: '清空失败：写库错误'}, {status: 500})]);
    const context = fixture({messages: [{role: 'user', content: '旧消息'}]});

    await context.performReset();

    assert.equal(context.messages.length, 1);
    assert.equal(context.messages[0].content, '旧消息');
    assert.match(context.error, /写库错误/);
    assert.equal(context.resetting, false);
    assert.equal(context.confirmReset, false);
});

test('历史消息加载失败：说出错误并把 loading 复位', async () => {
    stubGlobals();
    queueFetch([response({message: '历史服务不可用'}, {status: 502})]);
    const context = fixture();

    await context.loadHistory();

    assert.match(context.error, /历史服务不可用/);
    assert.equal(context.loading, false, 'loading 不复位，重试按钮永远转圈');
});
