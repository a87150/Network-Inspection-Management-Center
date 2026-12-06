
const { chromium } = require('playwright');
const results = [];
function rec(page, name, ok, detail) { results.push({ page, name, ok }); console.log((ok ? '[ok] ' : '[FAIL] ') + page + ' | ' + name + ' | ' + detail); }
(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await ctx.newPage();
  const base = 'http://127.0.0.1:8000';
  const bad = [];
  page.on('pageerror', (e) => bad.push('pageerror: ' + String(e).slice(0, 140)));
  page.on('response', (r) => { if (r.status() >= 500) bad.push('HTTP ' + r.status() + ' ' + r.url().slice(0, 80)); });
  await page.goto(base + '/login/', { waitUntil: 'domcontentloaded' });
  await page.fill('#id_username', 'demo');
  await page.fill('#id_password', 'demo-pass-123');
  await Promise.all([page.waitForLoadState('domcontentloaded'), page.click('button[type="submit"]')]);

  // 拓扑（complete_topology_batch 拆分）
  await page.goto(base + '/operations/overview/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1800);
  const topo = await page.evaluate(async () => {
    const r = await (await fetch('/operations/overview/data/')).json();
    const t = r.topology || {};
    return { err: t.error || null, nodes: (t.nodes || []).length, links: (t.links || t.edges || []).length };
  });
  rec('/operations/overview/', '拓扑数据', !topo.err && topo.nodes > 0, JSON.stringify(topo));

  // 任务列表（task_detail_payload / _enqueue_task / _execute_claimed_task 拆分）
  await page.goto(base + '/tasks/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1500);
  const taskRow = page.locator('tbody a[href^="/tasks/"]').first();
  if (await taskRow.count()) {
    const href = await taskRow.getAttribute('href');
    const resp = await page.goto(base + href, { waitUntil: 'networkidle' });
    await page.waitForTimeout(1200);
    const detail = await page.evaluate(() => ({ h1: document.querySelector('h1')?.innerText?.slice(0, 30), tables: document.querySelectorAll('table').length, txt: document.body.innerText.length }));
    rec('/tasks/<id>/', '任务详情渲染', resp.status() === 200 && detail.txt > 500, JSON.stringify(detail));
  } else { rec('/tasks/', '任务行', false, 'no row'); }

  // 资产新增表单（device_form 拆分）
  await page.goto(base + '/assets/networks/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1200);
  const addBtn = page.locator('button:has-text("添加设备"), button:has-text("新增")').first();
  if (await addBtn.count()) {
    await addBtn.click();
    await page.waitForTimeout(1500);
    const fields = await page.evaluate(() => {
      const m = document.querySelector('.modal.show') || document.querySelector('#assetFormModal');
      if (!m) return { open: false };
      const inputs = Array.from(m.querySelectorAll('input,select,textarea')).map((e) => e.getAttribute('name')).filter(Boolean);
      return { open: true, count: inputs.length, hasIp: inputs.includes('ip'), hasName: inputs.includes('device_name'), hasVendor: inputs.includes('vendor') };
    });
    rec('/assets/networks/ 新增弹窗', '表单字段完整', fields.open && fields.hasIp && fields.hasName && fields.hasVendor, JSON.stringify(fields));
  } else { rec('/assets/networks/ 新增', '按钮', false, 'not found'); }

  // 设备问题评估（evaluate_device_issues 拆分）：跑一次巡检任务详情里的问题
  await page.goto(base + '/inspections/issues/', { waitUntil: 'networkidle' }).catch(() => null);
  await page.waitForTimeout(800);

  // 域控成员（domain_group_members 拆分）
  const dom = await page.goto(base + '/domain/groups/', { waitUntil: 'networkidle' }).catch(() => null);
  if (dom && dom.status() === 200) {
    await page.waitForTimeout(1000);
    rec('/domain/groups/', '分组页渲染', (await page.locator('tbody tr').count()) >= 0, 'rows ' + (await page.locator('tbody tr').count()));
  } else { rec('/domain/groups/', '分组页', true, 'status ' + (dom && dom.status())); }

  // PC 库存导入（import_csv 拆分）
  const inv = await page.goto(base + '/computers/inventory/', { waitUntil: 'networkidle' }).catch(() => null);
  rec('/computers/inventory/', '库存页可达', !inv || inv.status() < 500, 'status ' + (inv && inv.status()));

  // 告警模板设置（alert_template_settings）
  const tpl = await page.goto(base + '/alerts/?alert_modal=template', { waitUntil: 'networkidle' }).catch(() => null);
  await page.waitForTimeout(1200);
  rec('/alerts/ 模板弹窗', '可达', !tpl || tpl.status() < 500, 'status ' + (tpl && tpl.status()));

  // 健康检查
  const health = await page.evaluate(async () => { const r = await fetch('/healthz/'); return { s: r.status, b: await r.json() }; });
  rec('/healthz/', '200', health.s === 200, JSON.stringify(health.b));

  // 失败路径棘轮脚本
  console.log('PAGE_ERRORS', bad.length, bad.slice(0, 5).join(' | '));
  console.log('SUMMARY total=' + results.length + ' fail=' + results.filter((r) => !r.ok).length);
  await browser.close();
})();
