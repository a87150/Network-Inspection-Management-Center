const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {launchBrowser} = require('./_launch.cjs');

let browser;
before(async () => { browser = await launchBrowser(); });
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

test('同名 action 控件不会把提交地址带偏', async t => {
    /* HTMLFormElement 带 LegacyOverrideBuiltIns：表单里出现 <input name="action">，
       form.action 会被那个控件遮蔽成 "[object HTMLInputElement]"。告警模板的删除
       表单就是这种形状，以前必然 404。 */
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    t.after(() => page.close());
    const posted = [];
    const body = `<div class="modal show"><div class="modal-content"><div class="modal-body">
      <form id="f" method="post" action="/alerts/template/" data-form-ajax>
        <input type="hidden" name="action" value="delete">
        <button type="submit" id="del">删除</button>
      </form></div></div></div>`;
    await page.route('http://form.test/**', async route => {
        if (route.request().isNavigationRequest()) {
            return route.fulfill({contentType: 'text/html', body});
        }
        posted.push(new URL(route.request().url()).pathname);
        return route.fulfill({contentType: 'application/json', body: '{"ok":true}'});
    });
    await page.goto('http://form.test/alerts/');
    await page.addScriptTag({path: path.resolve('static/app/js/common/form_ajax.js')});
    await page.locator('#del').click();
    await page.waitForTimeout(600);
    assert.deepEqual(posted, ['/alerts/template/']);
});

test('需要确认的表单不会被 ajax 抢先提交', async t => {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    t.after(() => page.close());
    const posted = [];
    const body = `<div class="modal show"><div class="modal-content"><div class="modal-body">
      <form id="f" method="post" action="/tasks/1/cancel/" data-form-ajax
            data-confirm-message="确定结束这个任务吗？">
        <button type="submit" id="cancel">结束任务</button>
      </form></div></div></div>`;
    await page.route('http://form.test/**', async route => {
        if (route.request().isNavigationRequest() && route.request().method() === 'GET') {
            return route.fulfill({contentType: 'text/html', body});
        }
        posted.push(new URL(route.request().url()).pathname);
        return route.fulfill({contentType: 'application/json', body: '{"ok":true}'});
    });
    await page.goto('http://form.test/tasks/1/');
    await page.addScriptTag({path: path.resolve('static/app/js/common/form_ajax.js')});
    /* 模拟确认框先接管：它 preventDefault 并弹框，真正提交要等用户点确定。 */
    await page.evaluate(() => {
        document.addEventListener('submit', event => event.preventDefault());
    });
    await page.locator('#cancel').click();
    await page.waitForTimeout(600);
    assert.deepEqual(posted, [], 'ajax 不该在用户确认之前就发出去');
});

test('普通保存按钮 still posts to the form action', async t => {
    const {page, posted} = await setup(t);

    await page.locator('#save').click();
    await page.waitForTimeout(600);

    assert.deepEqual(posted, ['/access/sources/save/']);
});
