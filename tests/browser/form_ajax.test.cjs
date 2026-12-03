const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const path = require('node:path');

let browser;
before(async () => { browser = await chromium.launch({channel: 'msedge', headless: true}); });
after(async () => { await browser?.close(); });

/* 门禁平台弹窗的真实形态：一张 data-form-ajax 表单，两个提交按钮，
   其中一个用 formaction 改道到测试接口。 */
const markup = `<html><body><div class="modal show" id="m">
  <div class="modal-content"><div class="modal-body">
  <form id="accessSourceForm" method="post" action="/access/sources/save/" data-form-ajax>
    <input name="csrfmiddlewaretoken" value="csrf">
    <input name="name" value="示例平台">
    <button type="submit" id="save">保存配置</button>
    <button type="submit" id="test" formaction="/access/sources/test/">保存并测试连接</button>
  </form></div></div></div></body></html>`;

async function setup(t) {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    t.after(() => page.close());
    const posted = [];
    await page.route('http://form.test/**', async route => {
        const request = route.request();
        if (request.isNavigationRequest()) {
            return route.fulfill({contentType: 'text/html', body: markup});
        }
        posted.push(new URL(request.url()).pathname);
        return route.fulfill({contentType: 'application/json', body: JSON.stringify({ok: true})});
    });
    await page.goto('http://form.test/access/sources/');
    await page.addScriptTag({path: path.resolve('static/app/js/common/form_ajax.js')});
    return {page, posted};
}

test('保存并测试连接 posts to the clicked formaction', async t => {
    const {page, posted} = await setup(t);

    await page.locator('#test').click();
    await page.waitForFunction(() => true, null, {}).catch(() => {});
    await page.waitForTimeout(600);

    assert.deepEqual(posted, ['/access/sources/test/'],
        '按钮用 formaction 改道时，ajax 必须跟着走，否则测试根本没执行');
});

test('普通保存按钮 still posts to the form action', async t => {
    const {page, posted} = await setup(t);

    await page.locator('#save').click();
    await page.waitForTimeout(600);

    assert.deepEqual(posted, ['/access/sources/save/']);
});
