// node --test tools/test_print_ui.cjs (Playwright + Chromium, or HANDBOOK_TEST_BROWSER=chrome/msedge).
// Exercise the real dialog without a Handbook server, user data or a printer.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');

let browser;
before(async () => {
  browser = await chromium.launch({channel: process.env.HANDBOOK_TEST_BROWSER || undefined});
});
after(async () => { await browser?.close(); });

async function openBatch(t, secondKind = 'docx') {
  const page = await browser.newPage();
  t.after(() => page.close());
  page.setDefaultTimeout(5000);
  await page.route('**/*', route => /\/page\/\d+\.png/.test(route.request().url())
    ? route.fulfill({contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="140"/>'})
    : route.abort());
  await page.setContent('<!doctype html><base href="http://handbook.test/">');
  const asset = file => path.join(__dirname, '..', 'static', file);
  await page.addStyleTag({path: asset('css/style.css')});
  await page.addStyleTag({path: asset('css/print.css')});
  await page.addScriptTag({path: asset('js/print.js')});
  await page.evaluate(kind => {
    const docs = [
      {id: 'a', name: 'Паспорт.pdf', kind: 'pdf', pages: 5, status: 'indexed'},
      {id: 'b', name: 'Акт.' + kind, kind, pages: 3, status: 'indexed'},
    ];
    window.jobs = [];
    window.print = () => jobs.push(Array.from(document.querySelectorAll('.print-output > section'), section => {
      const img = section.querySelector('img');
      return img ? new URL(img.src).pathname : section.querySelector('p').textContent;
    }));
    window.desk = createPrintDesk({
      state: {docs}, toast() {},
      api: async (_, url) => {
        const sheet = new URL(url, document.baseURI).searchParams.get('sheet');
        if (sheet) return {sheet: {name: 'Лист ' + sheet}, rows: [[1, [[1, 'Насос', '']]]]};
        return {doc: docs.find(d => url === '/api/docs/' + d.id + '/meta')};
      },
    });
    desk.batch(docs);
  }, secondKind);
  const dialog = page.locator('.print-panel[open]');
  const items = dialog.locator('.print-item');
  const fields = items.locator('input.print-pages');
  const print = dialog.locator('footer .btn-primary');
  const add = dialog.locator('footer').getByRole('button', {name: /в комплект/i});
  async function checkJob(expected, index = 0) {
    await page.waitForFunction(i => window.jobs.length > i, index);
    assert.deepEqual(await page.evaluate(i => window.jobs[i], index),
      expected.map(item => typeof item === 'string' ? item : `/api/docs/${item[0]}/page/${item[1]}.png`));
  }
  return {page, items, fields, print, add, checkJob};
}

test('invalid range blocks the entire batch, clearing a field restores all pages', async t => {
  const {fields, print, add, checkJob} = await openBatch(t);
  assert.equal(await fields.count(), 2);
  await fields.last().fill('4'); // The second document has only three pages.
  await fields.first().fill('2, 4–5, 4');
  assert.ok(await print.isDisabled());
  assert.ok(await add.isDisabled());
  await fields.last().fill('3-1');
  assert.ok(await print.isDisabled());
  await fields.last().fill('');
  assert.ok(await print.isEnabled());
  assert.ok(await add.isEnabled());
  await fields.last().press('Control+p');
  await checkJob([['a', 2], ['a', 4], ['a', 5], ['b', 1], ['b', 2], ['b', 3]]);
});

test('page selections follow each document through reorder, basket, editing and removal', async t => {
  const {page, items, fields, print, add, checkJob} = await openBatch(t);
  await fields.first().fill('2, 4-5');
  await fields.last().fill('3');
  await items.last().getByRole('button', {name: 'Переместить вверх'}).click();
  await add.click();
  await page.evaluate(() => window.desk.basket());
  await items.last().locator('.print-choice').click();
  await page.locator('.print-stage img[src*="/api/docs/a/page/2.png"]').waitFor();
  await page.locator('.print-pager').getByRole('button', {name: 'Вперёд'}).click();
  await page.locator('.print-stage img[src*="/api/docs/a/page/4.png"]').waitFor();
  await print.click();
  await checkJob([['b', 3], ['a', 2], ['a', 4], ['a', 5]]);
  await fields.first().fill('1-2');
  await fields.last().fill('0');
  assert.ok(await print.isDisabled());
  await page.locator('.print-panel[open] .print-close').click();
  await page.evaluate(() => window.desk.basket());
  assert.equal(await fields.last().inputValue(), '0');
  assert.ok(await print.isDisabled());
  await items.last().getByRole('button', {name: 'Исключить из комплекта'}).click();
  await print.click();
  await checkJob([['b', 1], ['b', 2]], 1);
});

test('two entries from the same PDF keep different selections in the basket', async t => {
  const {page, fields, print, checkJob} = await openBatch(t);
  for (const n of [4, 2]) {
    await page.evaluate(page => window.desk.open('a', {page}), n);
    await page.locator('.print-panel[open]').getByRole('button', {name: 'Добавить в комплект печати'}).click();
  }
  await page.evaluate(() => window.desk.basket());
  assert.deepEqual(await fields.evaluateAll(nodes => nodes.map(n => n.value)), ['4', '2']);
  await fields.first().fill('5, 1');
  await print.click();
  await checkJob([['a', 5], ['a', 1], ['a', 2]]);
});

for (const kind of ['xlsx', 'xls', 'ods']) {
  test(`mixed PDF and ${kind.toUpperCase()} batch prints only the selected pages and sheets`, async t => {
    const {fields, print, checkJob} = await openBatch(t, kind);
    await fields.first().fill('5');
    await fields.last().fill('1, 3');
    await print.click();
    await checkJob([['a', 5], 'Лист 1', 'Лист 3']);
  });
}
