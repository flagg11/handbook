// node --test tools/test_tableview_ui.cjs (Playwright, HANDBOOK_TEST_BROWSER=chrome/msedge).
// Browser-only checks. The real server projection is covered by test_tableview.py.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');

let browser;
before(async () => { browser = await chromium.launch({channel:process.env.HANDBOOK_TEST_BROWSER || undefined}); });
after(async () => { await browser?.close(); });

async function open(t, technical = false) {
  const page = await browser.newPage();
  t.after(() => page.close());
  page.setDefaultTimeout(5000);
  const requests = [];
  const values = [['Модель', 'Ток'], ['А-19', '-2,5'], ['=1+2', '3'], ['Б-1', '4']];
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/') return route.fulfill({contentType:'text/html', body:'<!doctype html>'});
    if (url.pathname !== '/api/docs/test/table-view') return route.abort();
    const params = Object.fromEntries(url.searchParams);
    requests.push(params);
    if (params.format === 'range') {
      return route.fulfill({json:{rows:values.slice(+params.r1-1, +params.r2)}});
    }
    const start = +params.start || 0;
    const rows = values.map((cells, i) => ({pos:i+1, number:[1, 200, 70, 32][i], page:i===3 ? 5 : 4, cells}));
    return route.fulfill({json:{
      title:'Нагрузки', version:'v1', header:1, count:4, total:4, width:2, start, left:0, pin:1,
      row_step:2, col_step:16, rows:[rows[0], ...rows.slice(1+start, 3+start)],
      columns:[{pos:1,number:1}, {pos:2,number:5}]
    }});
  });
  await page.goto('http://handbook.test/');
  const asset = file => path.join(__dirname, '..', 'static', file);
  for (const file of ['style','print','tableview']) await page.addStyleTag({path:asset('css/'+file+'.css')});
  await page.addScriptTag({path:asset('js/tableview.js')});
  await page.evaluate(technical => {
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async text => {window.copied = text;}}});
    window.print = () => {
      window.printed = Array.from(document.querySelectorAll('.print-output tr'),
        tr => Array.from(tr.cells, td => td.textContent));
    };
    const target = technical ? {row:200, col:5, matches:[{row:200,col:5},{row:70,col:5}]} : {};
    openTableView({doc:{id:'test',name:'Паспорт.pdf'},table:24,...target,source:cell=>{window.originCell = cell;}});
  }, technical);
  const cell = (r,c) => page.locator('[data-r="'+r+'"][data-c="'+c+'"]');
  const action = op => page.locator('[data-op="'+op+'"]');
  await cell(2,1).waitFor();
  return {page, cell, action, requests};
}

test('technical highlights follow source addresses in a sparse, reordered table', async t => {
  const {page, action} = await open(t, true);
  assert.equal(await page.locator('.tv-current').textContent(), '-2,5');
  assert.deepEqual(await page.locator('.tv-scroll .tech-cell').allTextContents(), ['-2,5', '3']);
  await action('source').click();
  assert.equal(await page.evaluate(() => window.originCell.addr), 'E200');
});

test('Shift selection crosses windows and preserves original coordinates and inert clipboard text', async t => {
  const {page, cell, action, requests} = await open(t);
  await cell(2,1).click();
  await action('next').click();
  await cell(4,2).click({modifiers:['Shift']});
  assert.match(await page.locator('.tv-feedback').innerText(), /A200 → E32 · 3 × 2/);
  await page.keyboard.press('Control+c');
  await page.waitForFunction(() => window.copied);
  assert.equal(await page.evaluate(() => window.copied), "А-19\t-2,5\r\n'=1+2\t3\r\nБ-1\t4");
  const {r1,r2,c1,c2,version} = requests.at(-1);
  assert.deepEqual([r1,r2,c1,c2,version], ['2','4','1','2','v1']);
  await page.keyboard.press('Control+p');
  await page.waitForFunction(() => window.printed);
  assert.deepEqual(await page.evaluate(() => window.printed), [['А-19','-2,5'],['=1+2','3'],['Б-1','4']]);
  await action('source').click();
  assert.deepEqual(await page.evaluate(() => {
    const {row,col,page} = window.originCell;
    return [row,col,page];
  }), [32,5,5]);
  await page.locator('.tv-panel').waitFor({state:'detached'});
});

test('global filter and sort use source column numbers, Ctrl+A includes off-screen rows', async t => {
  const {page, cell, action, requests} = await open(t);
  await page.locator('.tv-sort').last().click();
  await page.locator('[aria-sort=ascending]').waitFor();
  await action('filters').click();
  await page.locator('[data-filter="5"]').fill('3');
  await page.locator('.tv-scroll:not([aria-busy])').waitFor();
  await cell(2,1).click();
  await page.keyboard.press('Control+a');
  await action('copy').click();
  await page.waitForFunction(() => window.copied);
  const {sort, dir, filters, r1, r2} = requests.at(-1);
  assert.deepEqual([sort, dir, JSON.parse(filters), r1, r2], ['5','asc',{'5':'3'},'1','4']);
  await page.keyboard.press('Escape');
  await page.locator('.tv-panel').waitFor({state:'detached'});
});
