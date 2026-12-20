// node --test tools/test_autosort_ui.cjs (Playwright, HANDBOOK_TEST_BROWSER=chrome/msedge).
// Browser-only fixtures: never connect to a running Handbook server or a real library.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require('playwright');

const root = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'templates/index.html'), 'utf8')
  .replaceAll('{{ app_name }}', 'Handbook')
  .replace(/{{ url_for\('static', filename='([^']+)'\) }}/g, '/static/$1');
const folders = [
  {id:'inbox', name:'Входящие', system:true}, {id:'daily', name:'Сводки'},
  {id:'night', name:'Ночные', parent:'daily'}, {id:'reports', name:'Рапорта'},
  {id:'acts', name:'Акты'}, {id:'other', name:'Архив'},
];
const candidates = [
  {folder:'night', name:'Ночные', path:'Сводки / Ночные', score:.65, reason:'Похожее название файла «Сводка за ночь»'},
  {folder:'reports', name:'Рапорта', path:'Рапорта', score:.60, reason:'Общие заголовки таблиц'},
  {folder:'acts', name:'Акты', path:'Акты', score:.15, reason:'Общие слова в тексте'},
  {folder:'other', name:'Архив', path:'Архив', score:.10, reason:'Общие слова в тексте'},
];
let browser;
before(async () => { browser = await chromium.launch({channel:process.env.HANDBOOK_TEST_BROWSER || undefined}); });
after(async () => { await browser?.close(); });

async function setup(t, {document = {}, readOnly = false, suggest} = {}) {
  const page = await browser.newPage();
  const doc = {id:'night-xlsx', name:'Сводка за ночь 20.12.2026.xlsx', kind:'xlsx', book:true,
    status:'indexed', pages:2, warnings:[], auto:true, needs_review:true, confidence:.65,
    folder:'inbox', reason:'Подходят несколько папок', ...document};
  const errors = [], changes = [], reads = [];
  page.setDefaultTimeout(5000);
  page.on('pageerror', e => errors.push(e.message));
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  await page.route('**/*', route => {
    const req = route.request(), {pathname} = new URL(req.url());
    const reply = json => route.fulfill({json});
    if (pathname === '/') return route.fulfill({contentType:'text/html; charset=utf-8', body:html});
    if (pathname.startsWith('/static/')) return route.fulfill({path:path.join(root, pathname)});
    if (req.method() !== 'GET') changes.push([req.method(), pathname, req.postDataJSON()]);
    switch (pathname) {
      case '/api/config': return reply({configured:true, mode:'demo', auto_sort:true, read_only:readOnly});
      case '/api/folders': return reply(folders.map(f => ({...f, total:Number(f.id === doc.folder)})));
      case '/api/uploads': return reply([doc]);
      case '/api/status': return reply({documents:1});
      case '/api/docs/night-xlsx/suggestions':
        reads.push(req.method());
        return suggest ? suggest(route) : reply({folder:doc.folder, review:doc.needs_review, reason:doc.reason, candidates});
      case '/api/docs/night-xlsx':
        Object.assign(doc, req.postDataJSON(), {auto:false, needs_review:false, reason:''});
        return reply({ok:true});
      default: return route.abort();
    }
  });
  await page.goto('http://handbook.test/');
  await page.locator(`.folder-item[data-id="${doc.folder}"]`).click();
  await page.locator('[data-doc="night-xlsx"]').waitFor();
  return {page, changes, reads};
}

test('review shows three explained paths, moves only after confirmation and supports undo', async t => {
  const {page, changes, reads} = await setup(t);
  assert.deepEqual(reads, []);
  const chip = page.locator('button[data-review]');
  assert.equal(await chip.innerText(), 'проверить');
  await chip.click();
  const choices = page.locator('.sort-suggestions button');
  await choices.first().waitFor();
  assert.deepEqual(reads, ['GET']);
  assert.equal(await choices.count(), 3);
  assert.equal(await choices.first().locator('strong').innerText(), 'Сводки / Ночные');
  assert.equal(await choices.first().locator('small').innerText(), candidates[0].reason);
  assert.equal(await page.locator('.dialog [data-x=ok]').isDisabled(), true);
  assert.equal(await page.locator('.pick [data-dest=inbox]').isDisabled(), true);
  await choices.first().click();
  assert.equal(await page.locator('.pick .sel').getAttribute('data-dest'), 'night');
  assert.deepEqual(changes, []);
  await page.locator('.dialog [data-x=ok]').click();
  await page.locator('#undoBar button').first().waitFor();
  assert.deepEqual(changes, [['PATCH','/api/docs/night-xlsx',{folder:'night'}]]);
  await page.locator('#undoBar button').filter({hasText:'Отменить'}).click();
  await page.locator('[data-doc="night-xlsx"]').waitFor();
  assert.deepEqual(changes.at(-1), ['PATCH','/api/docs/night-xlsx',{folder:'inbox'}]);
});

test('automatic placement explains the original choice and allows another folder on a narrow screen', async t => {
  const text = '<img src=x onerror="alert(1)">';
  const {page, changes} = await setup(t, {document:{folder:'daily', needs_review:false, reason:text},
    suggest:route => route.fulfill({json:{reason:'Новое решение', candidates:[
      {folder:'daily', score:1}, {folder:'unknown', score:.8}, {folder:'acts', score:0},
      {...candidates[1], path:text, reason:text}, candidates[1],
    ]}})});
  const chip = page.locator('[data-review]');
  assert.equal(await chip.innerText(), 'автосортировка');
  assert.ok((await chip.getAttribute('title')).includes(text));
  await chip.click();
  await page.setViewportSize({width:390, height:730});
  await page.locator('.sort-suggestions button').waitFor();
  assert.ok((await page.locator('.sort-reason').innerText()).includes(text));
  assert.equal(await page.locator('.sort-suggestions strong').innerText(), text);
  assert.equal(await page.locator('.sort-suggestions small').innerText(), text);
  assert.equal(await page.locator('.dialog img, .fr-sub img').count(), 0);
  assert.equal(await page.locator('.dlg-body').evaluate(n => n.scrollWidth <= n.clientWidth), true);
  await page.locator('.sort-suggestions button').click();
  await page.locator('.pick [data-dest=other]').click();
  assert.equal(await page.locator('.sort-suggestions .sel').count(), 0);
  await page.locator('.dialog [data-x=ok]').click();
  await page.locator('#undoBar').waitFor();
  assert.deepEqual(changes, [['PATCH','/api/docs/night-xlsx',{folder:'other'}]]);
});

test('menu still allows moving by hand if suggestions fail', async t => {
  const {page, changes} = await setup(t, {suggest:route => route.fulfill({status:503, json:{error:'offline'}})});
  await page.locator('.file-row[data-doc]').click({button:'right'});
  await page.getByRole('menuitem', {name:'Переместить', exact:true}).click();
  await page.getByText('Не удалось получить подсказки.', {exact:false}).waitFor();
  await page.locator('.pick [data-dest=acts]').click();
  await page.locator('.dialog [data-x=ok]').click();
  await page.locator('#undoBar').waitFor();
  assert.deepEqual(changes, [['PATCH','/api/docs/night-xlsx',{folder:'acts'}]]);
});

test('no candidate or cancelling the dialog never moves the file', async t => {
  const {page, changes} = await setup(t, {suggest:route => route.fulfill({json:{candidates:[]}})});
  await page.locator('[data-review]').click();
  await page.getByText('Выберите папку вручную.', {exact:true}).waitFor();
  await page.locator('.pick [data-dest=daily]').click();
  await page.keyboard.press('Escape');
  await page.locator('.dialog').waitFor({state:'detached'});
  assert.deepEqual(changes, []);
});

test('a late suggestion respects the folder already selected by hand', async t => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const {page, changes} = await setup(t, {suggest:async route => {
    await pending;
    return route.fulfill({json:{candidates}});
  }});
  await page.locator('[data-review]').click();
  await page.locator('.pick [data-dest=reports]').click();
  release();
  await page.locator('.sort-suggestions .sel').waitFor();
  assert.equal(await page.locator('.sort-suggestions .sel').getAttribute('data-dest'), 'reports');
  assert.deepEqual(changes, []);
  await page.locator('.dialog [data-x=ok]').click();
  await page.locator('#undoBar').waitFor();
  assert.deepEqual(changes, [['PATCH','/api/docs/night-xlsx',{folder:'reports'}]]);
});

test('a review outside Inbox can explicitly confirm the current folder', async t => {
  const {page, changes} = await setup(t, {document:{folder:'daily'}});
  await page.locator('[data-review]').click();
  await page.locator('.pick [data-dest=daily]').click();
  assert.deepEqual(changes, []);
  await page.getByRole('button', {name:'Оставить здесь'}).click();
  await page.locator('#toast').filter({hasText:'подтверждена'}).waitFor();
  assert.deepEqual(changes, [['PATCH','/api/docs/night-xlsx',{folder:'daily'}]]);
  assert.equal(await page.locator('[data-review]').count(), 0);
  assert.equal(await page.locator('#undoBar').isVisible(), false);
});

test('ordinary moves outside Inbox keep the standard picker without classification', async t => {
  const {page, changes, reads} = await setup(t, {document:{folder:'daily', auto:false, needs_review:false}});
  await page.locator('.file-row[data-doc]').click({button:'right'});
  await page.getByRole('menuitem', {name:'Переместить', exact:true}).click();
  await page.locator('.pick [data-dest=acts]').click();
  assert.equal(await page.locator('.sort-suggestions').count(), 0);
  await page.getByRole('button', {name:'Выбрать', exact:true}).click();
  await page.locator('#undoBar').waitFor();
  assert.deepEqual(reads, []);
  assert.deepEqual(changes, [['PATCH','/api/docs/night-xlsx',{folder:'acts'}]]);
});

test('read-only mode only shows a plain reason, without move actions or requests', async t => {
  const {page, reads, changes} = await setup(t, {readOnly:true});
  assert.equal(await page.locator('.fr-sub .chip-warn').getAttribute('title'), 'Подходят несколько папок');
  assert.equal(await page.locator('[data-review]').count(), 0);
  await page.locator('.file-row[data-doc]').click({button:'right'});
  assert.equal(await page.getByRole('menuitem', {name:'Переместить', exact:true}).count(), 0);
  assert.deepEqual([reads, changes], [[], []]);
});
