const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const test = require('node:test');

const root = resolve(__dirname, '../..');
const read = (relativePath) => readFileSync(resolve(root, relativePath), 'utf8');


test('operational ledger cells are read through the cell() contract', () => {
  // 后端给的是 {cells: {key: {text, sub, code, href}}}，不是扁平的 {key: 文本}。
  // 直接写 row[column.key] 会把整个对象插值进单元格，弹窗能打开、行数也对，
  // 但每一格都是空的——这种"看着有数据却读不出来"比报错更难被发现。
  const template = read('topology/templates/topology/operations_overview.html');
  const app = read('static/app/js/operations-overview/app.js');

  assert.ok(
    !/row\[\s*column\.key\s*\]/.test(template),
    '台账单元格必须走 cell(row, column.key)，不能直接 row[column.key]',
  );
  assert.ok(
    template.includes('cell(row, column.key).text'),
    '台账单元格必须渲染 cell(...).text',
  );
  assert.match(
    app,
    /cell\(row, key\)\s*\{/,
    'app.js 必须提供 cell(row, key) 取值函数',
  );
});

test('cell() falls back to plain text for legacy flat rows', () => {
  // 万一后端某天回退成扁平结构，cell() 要能兜住而不是抛错。
  const source = read('static/app/js/operations-overview/app.js');
  const index = source.indexOf('cell(row, key) {');
  assert.ok(index > 0, '找不到 cell() 实现');
  const body = source.slice(index, index + 400);
  assert.ok(body.includes('row.cells'), 'cell() 必须从 row.cells 取');
  assert.ok(body.includes('String(value)'), 'cell() 对非对象值要转成文本');
});
