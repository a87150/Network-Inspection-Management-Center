/* 测试回显的就地失败路径：登录失效、响应不是 JSON、非 2xx、网络断。
   这些分支以前被整页提交掩盖，改成 fetch 之后每条都要有自己的说法：
   删掉 collection_preview.js 里对应的 throw / catch，下面的用例就会红。 */
const test = require('node:test');
const assert = require('node:assert/strict');

const handlers = {};
globalThis.document = {
    addEventListener(type, handler) { handlers[type] = handler; },
};
globalThis.FormData = class {
    constructor(form, submitter) {
        this.form = form;
        this.submitter = submitter;
    }
};
require('../../static/app/js/devices/collection_preview.js');

let fetchImpl = async () => ({ok: true, status: 200, json: async () => ({})});
globalThis.fetch = (...args) => fetchImpl(...args);

function page() {
    const result = {textContent: '上一次结果', hidden: false};
    const error = {textContent: '', hidden: true};
    const submitter = {
        name: 'preview_item',
        value: '1',
        disabled: false,
        closest: () => ({
            querySelector: selector => (
                selector === '[data-preview-result]' ? result : error
            ),
        }),
    };
    const form = {id: 'collectionSettingsForm', action: '/devices/collection/preview/'};
    const event = {submitter, target: form, defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; }};
    return {event, submitter, result, error};
}

test('登录跳转或 403 说的是重新登录，不把登录页当解析结果', async () => {
    fetchImpl = async () => ({redirected: true, status: 200});
    const p = page();

    await handlers.submit(p.event);

    assert.equal(p.event.defaultPrevented, true);
    assert.match(p.error.textContent, /登录已失效或无管理员权限/);
    assert.equal(p.error.hidden, false);
    // 结果区不能留着上一次的旧回显，让人以为这次也解析成功了。
    assert.equal(p.result.textContent, '');
    assert.equal(p.result.hidden, true);
    assert.equal(p.submitter.disabled, false);
});

test('响应体不是 JSON 时说「服务端未返回解析结果」', async () => {
    fetchImpl = async () => ({
        ok: true, status: 200,
        json: async () => { throw new SyntaxError('Unexpected token <'); },
    });
    const p = page();

    await handlers.submit(p.event);

    assert.match(p.error.textContent, /服务端未返回解析结果/);
    assert.equal(p.result.hidden, true);
    assert.equal(p.submitter.disabled, false);
});

test('非 2xx 时优先用服务端给的 message', async () => {
    fetchImpl = async () => ({
        ok: false, status: 500,
        json: async () => ({message: '设备不可达，解析失败'}),
    });
    const p = page();

    await handlers.submit(p.event);

    assert.equal(p.error.textContent, '设备不可达，解析失败');
    assert.equal(p.result.hidden, true);
});

test('网络直接断掉时也要有提示，按钮不能一直锁着', async () => {
    fetchImpl = async () => { throw new Error('Failed to fetch'); };
    const p = page();

    await handlers.submit(p.event);

    assert.match(p.error.textContent, /Failed to fetch/);
    assert.equal(p.submitter.disabled, false);
});

test('成功时写结果区并清掉上一次的报错', async () => {
    fetchImpl = async () => ({ok: true, status: 200, json: async () => ({result: 'CPU 12%'})});
    const p = page();
    p.error.textContent = '上一次失败';
    p.error.hidden = false;

    await handlers.submit(p.event);

    assert.equal(p.result.textContent, 'CPU 12%');
    assert.equal(p.result.hidden, false);
    assert.equal(p.error.textContent, '');
    assert.equal(p.error.hidden, true);
    assert.equal(p.submitter.disabled, false);
});
