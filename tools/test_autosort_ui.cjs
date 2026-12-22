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

async function setup(t, {document = {}, otherDocs = [], readOnly = false, suggest, mode = 'confirm'} = {}) {
  const page = await browser.newPage();
  const doc = {id:'night-xlsx', name:'Сводка за ночь 20.12.2026.xlsx', kind:'xlsx', book:true,
    status:'indexed', pages:2, warnings:[], auto:true, needs_review:true, confidence:.65,
    folder:'inbox', reason:'Подходят несколько папок', ...document};
  const docs = [doc, ...otherDocs.map((data, i) => ({...doc, id:'extra-'+i, name:'Файл '+i+'.xlsx', ...data}))];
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
      case '/api/config': return reply({configured:true, local:true, mode:'demo', auto_sort:true, sort_mode:mode, read_only:readOnly});
      case '/api/autosort/preview': return reply({mode,items:[
        {id:doc.id, name:doc.name, token:'a'.repeat(64), path:candidates[0].path, reason:candidates[0].reason},
        {id:'second', name:'Файл 2.pdf', token:'b'.repeat(64), path:'Рапорта', reason:'Название'},
        {id:'third', name:'Без подписи.pdf', token:null, path:'', reason:'Нет подходящих папок'}]
        .filter(row => row.id !== doc.id || doc.folder === 'inbox')});
      case '/api/autosort/inbox': return reply({moved:1, left:2, skipped:0});
      case '/api/autosort/rules': return reply({rules:[], targets:[{id:'night',path:candidates[0].path}],formats:['xlsx','pdf']});
      case '/api/autosort/quality': return reply({eligible:3, tested:2, totals:{exact:1,parent:0,left:0,wrong:1},
        trials:[{outcome:'wrong',name:'Ошибка.pdf',expected:'Акты',predicted:'Счета',reason:'Имя файла'},
          {outcome:'exact',name:'Верно.pdf',expected:'Акты',predicted:'Акты',reason:'Заголовок'}]});
      case '/api/folders': return reply(folders.map(f => ({...f, total:docs.filter(d => d.folder === f.id).length})));
      case '/api/uploads': return reply(docs);
      case '/api/status': return reply({documents:docs.length});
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
  return {page, changes, reads, docs};
}

test('review count follows the visible list, folder filters and library overview', async t => {
  const otherDocs = [
    ...Array.from({length:13}, (_, i) => ({needs_review:i<9, edited:i===1 || i===9})),
    ...Array.from({length:22}, () => ({folder:'acts', edited:true})),
  ];
  const {page} = await setup(t, {otherDocs});
  const info = page.locator('#toolbarInfo');
  const review = info.locator('span.chip-warn');
  assert.match(await info.innerText(), /файлов: 14/);
  assert.equal(await review.innerText(), 'На проверку · 10');
  await page.locator('.folder-item[data-id="root"]').click();
  assert.match(await info.innerText(), /всего файлов: 36/);
  assert.equal(await review.innerText(), 'На проверку · 32');
  await page.locator('.folder-item[data-id="inbox"]').click();
  await page.locator('#filterBtn').click();
  await page.locator('.filter-panel [name="edited"]').selectOption('yes');
  await page.getByRole('button', {name:'Применить'}).click();
  assert.match(await info.innerText(), /файлов: 2/);
  assert.equal(await review.innerText(), 'На проверку · 1');
  await page.locator('.folder-item[data-id="root"]').click();
  assert.match(await info.innerText(), /файлов: 24/);
  assert.equal(await review.innerText(), 'На проверку · 23');
  await page.locator('.folder-item[data-id="other"]').click();
  assert.equal(await review.count(), 0);
});

test('fresh matches replace the old Inbox explanation without moving the document', async t => {
  const {page, changes} = await setup(t, {
    document:{reason:'Недостаточно совпадений для переноса в «Акты»'},
    suggest:route => route.fulfill({json:{folder:'night', review:false, reason:candidates[0].reason,
      candidates:[candidates[0]]}}),
  });
  await page.locator('[data-review]').click();
  await page.locator('.sort-suggestions button').waitFor();
  assert.doesNotMatch(await page.locator('.dialog').innerText(), /Недостаточно совпадений/);
  assert.equal(await page.locator('.sort-suggestions small').innerText(), candidates[0].reason);
  assert.deepEqual(changes, []);
});

test('a failed attempt to move the original remains visible next to current suggestions', async t => {
  const reason = 'Не удалось перенести файл на диске';
  const {page} = await setup(t, {
    document:{reason, confidence:0},
    suggest:route => route.fulfill({json:{folder:'night', review:false, reason:candidates[0].reason, candidates}}),
  });
  await page.locator('[data-review]').click();
  await page.locator('.sort-suggestions button').first().waitFor();
  assert.ok((await page.locator('.sort-reason').innerText()).includes(reason));
});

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

async function showFiling(page) {
  await page.locator('#folderMore').click();
  await page.locator('#sortInboxBtn').click();
  await page.locator('.filing-item').first().waitFor();
  return page.locator('dialog.filing');
}

test('preview never writes on opening, cancelling or deselecting a file', async t => {
  const {page, changes} = await setup(t);
  const panel = await showFiling(page);
  assert.equal(await panel.locator('.filing-item').count(), 3);
  assert.equal(await panel.locator('.filing-item input').count(), 2);
  assert.match(await panel.innerText(), /Сводки \/ Ночные/);
  await page.keyboard.press('Escape');
  await showFiling(page);
  await panel.locator('.filing-all input').uncheck();
  assert.ok(await panel.locator('footer .filing-primary').isDisabled());
  await panel.locator('.filing-item input').first().check();
  assert.deepEqual(changes, []);
  await panel.locator('footer .filing-primary').click();
  await panel.waitFor({state:'detached'});
  assert.deepEqual(changes, [['POST','/api/autosort/inbox',{selected:{'night-xlsx':'a'.repeat(64)}}]]);
});

test('rule fields, quality details and narrow viewport', async t => {
  const {page, changes} = await setup(t);
  const panel = await showFiling(page);
  await page.setViewportSize({width:375,height:720});
  for (const key of ['preview','quality','rules']) {
    await panel.locator('[data-view="'+key+'"]').click();
    if (key === 'quality') {
      await panel.getByText('Ошибка.pdf').waitFor();
      await panel.getByRole('button',{name:'Точно · 1'}).click();
      await panel.getByText('Верно.pdf').waitFor();
    }
    if (key === 'rules') await panel.locator('[name=prefix]').waitFor();
    assert.ok(await panel.evaluate(n=>n.scrollWidth<=n.clientWidth && n.getBoundingClientRect().right<=innerWidth));
  }
  assert.deepEqual(changes, []);
  await panel.getByText('Добавить правило').click();
  assert.equal(await panel.locator('[name=prefix]').count(), 1);
  await panel.locator('[name=prefix]').fill('Сводка');
  await panel.locator('[name=sheet]').fill('Смена');
  await panel.locator('[name=format]').selectOption('xlsx');
  await panel.locator('[name=folder]').selectOption('night');
  await panel.getByText('Сохранить правила').click();
  await panel.getByText(/Правила сохранены/).waitFor();
  assert.deepEqual(changes, [['PUT','/api/autosort/rules',{rules:[
    {enabled:true, prefix:'Сводка',contains:'',text:'',sheet:'Смена',format:'xlsx',folder:'night'}]}]]);
});

test('suggestions mode and read-only never offer a group move', async t => {
  for (const readOnly of [false, true]) {
    const {page,changes} = await setup(t,{mode:readOnly?'auto':'suggest', readOnly});
    await page.getByRole('button',{name:'Инструменты',exact:true}).click();
    await page.getByRole('button',{name:'Автосортировка',exact:true}).click();
    await page.locator('.filing-item').first().waitFor();
    assert.equal(await page.locator('.filing-primary').count(),0);
    assert.equal(await page.locator('.filing-item button').count(),readOnly?0:3);
    await page.locator('.filing [data-view=rules]').click();
    await page.locator('.filing-body p').first().waitFor();
    assert.equal(await page.locator('.filing footer button').count(),readOnly?0:2);
    assert.deepEqual(changes,[]);
  }
});

test('settings preserve a selectable approval mode', async t => {
  const {page,changes}=await setup(t);
  await page.locator('#settingsBtn').click();
  const mode=page.locator('#stAuto');
  assert.equal(await mode.inputValue(),'confirm');
  await mode.selectOption('suggest');
  await page.locator('.dialog [data-x=ok]').click();
  await page.locator('#stAuto').waitFor({state:'detached'});
  assert.equal(changes[0][2].sort_mode,'suggest');
  assert.equal(changes[0][2].auto_sort,true);
});

test('right-click survives background indexing but closes when the target moves', async t => {
  const {page, docs, changes} = await setup(t,{otherDocs:[{status:'processing'}]});
  const first = page.locator('#fileRows [data-doc=night-xlsx]');
  await first.click({button:'right'});
  const menu = page.getByRole('menu');
  await menu.locator('.files-labels').click();
  const shared = menu.getByRole('menuitemradio',{name:'У всех'});
  await shared.click();
  docs[1].name = 'Индексация продолжается.xlsx';
  await page.locator('[data-doc=extra-0] .fr-name').filter({hasText:docs[1].name}).waitFor();
  assert.equal(await shared.getAttribute('aria-checked'),'true');
  assert.ok(await shared.evaluate(b=>b===document.activeElement));
  await page.keyboard.press('Escape');
  await menu.getByRole('menuitem',{name:'Переместить',exact:true}).click();
  await page.locator('.sort-dialog').waitFor();
  await page.keyboard.press('Escape');
  assert.ok(await first.evaluate(b=>b===document.activeElement));
  await first.click({button:'right'});
  docs[0].folder = 'acts';
  await first.waitFor({state:'detached'});
  assert.equal(await menu.count(),0);
  assert.deepEqual(changes,[]);
});

test('selection, sidebar and file actions stay distinct with mouse and keyboard', async t => {
  const {page, changes} = await setup(t,{otherDocs:[{}]});
  const menu = page.locator('.files-menu');
  const files = page.locator('#fileRows .file-row');
  for(const file of await files.all()) await file.locator('.files-check').click();
  await files.last().click({button:'right'});
  assert.match(await menu.innerText(),/Выбрано: 2/);
  assert.equal(await menu.getByText('Удалить').count(),0);
  await menu.getByText('Снять выделение').click();
  assert.equal(await page.locator('#fileRows :checked').count(),0);
  const side = page.locator('.folder-item[data-id=daily]');
  await side.press('Shift+F10');
  await menu.getByText('Перераспознать файлы в папке').waitFor();
  await page.keyboard.press('Escape');
  assert.ok(await side.evaluate(b=>b===document.activeElement));
  await files.first().press('Shift+F10');
  await menu.getByText('Удалить',{exact:true}).click();
  assert.ok(await page.locator('.dialog [data-x=cancel]').evaluate(b=>b===document.activeElement));
  await page.keyboard.press('Escape');
  assert.deepEqual(changes,[]);
});

test('long filenames keep actions and the whole menu within the viewport', async t => {
  const {page} = await setup(t,{document:{name:'Акт_расследования_'.repeat(10)+'.xlsx'}});
  const more = page.locator('#fileRows .files-more');
  for(const width of [320,390,600,1024,1440]) {
    await page.setViewportSize({width,height:600});
    assert.ok(await page.locator('#fileTable').evaluate(n=>n.scrollWidth<=n.clientWidth),String(width));
    assert.ok(await more.evaluate(n=>{
      const r=n.getBoundingClientRect();
      return r.width>0 && r.left>=0 && r.right<=innerWidth;
    }),String(width));
    await more.click();
    assert.ok(await page.locator('.files-menu').evaluate(n=>{
      const r=n.getBoundingClientRect();
      return r.left>=0 && r.top>=0 && r.right<=innerWidth && r.bottom<=innerHeight &&
        n.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    }),String(width));
    await page.keyboard.press('Escape');
    assert.ok(await more.evaluate(n=>n===document.activeElement));
  }
});

test('settings keyboard focus stays in the topmost dialog and returns one level at a time', async t => {
  const {page, changes} = await setup(t);
  const settings = page.locator('#settingsBtn'), change = page.locator('#stChange');
  await settings.click();
  await change.click();
  const confirm = page.getByRole('dialog',{name:'Сменить хранилище?'});
  await confirm.waitFor();
  assert.equal(await page.locator('.dialog').count(),2);
  for(const key of ['Shift+Tab','Tab','Tab','Tab']) {
    await page.keyboard.press(key);
    assert.ok(await confirm.evaluate(n=>n.contains(document.activeElement)));
  }
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.dialog').count(),1);
  assert.ok(await change.evaluate(n=>n===document.activeElement));
  await page.keyboard.press('Escape');
  assert.ok(await settings.evaluate(n=>n===document.activeElement));
  assert.deepEqual(changes,[]);
});

test('history wraps upwards and Escape preserves the entered search query', async t => {
  const {page} = await setup(t);
  await page.evaluate(()=>localStorage.setItem('hb_search_history',JSON.stringify(['Регламент','Привод','Отчёт'])));
  const input = page.locator('#searchInput');
  await input.focus();
  await input.press('ArrowUp');
  assert.equal(await page.locator('.sr-hist.active .sr-doc').innerText(),'Отчёт');
  await input.fill('Сводка');
  await input.press('Escape');
  assert.ok(await page.locator('#searchResults').isHidden());
  assert.equal(await input.inputValue(),'Сводка');
});

test('manual folder picker preserves unchecked suggestions on cancel and on move', async t => {
  const {page, changes} = await setup(t);
  const panel = await showFiling(page);
  await panel.locator('.filing-item input').last().uncheck();
  const choose = panel.locator('.filing-item button').first();
  await choose.click();
  await page.locator('.sort-dialog').waitFor();
  await page.keyboard.press('Escape');
  await panel.waitFor();
  assert.equal(await panel.locator('.filing-item :checked').count(),1);
  assert.ok(await choose.evaluate(n=>n===document.activeElement));
  assert.deepEqual(changes,[]);
  await choose.click();
  await page.locator('.sort-suggestions button').first().click();
  await page.locator('.dialog [data-x=ok]').click();
  await panel.getByText('Выбрано 0 из 1').waitFor();
  assert.ok(await panel.locator('footer .filing-primary').isDisabled());
  assert.deepEqual(changes,[['PATCH','/api/docs/night-xlsx',{folder:'night'}]]);
  await panel.locator('#undoBar button').first().click();
  await panel.getByText('Выбрано 0 из 2').waitFor();
  assert.deepEqual(changes.at(-1),['PATCH','/api/docs/night-xlsx',{folder:'inbox'}]);
  await page.keyboard.press('Escape');
  await page.locator('body > #undoBar').waitFor({state:'attached'});
});

test('first run on a small screen requires a fresh check for an edited path and keeps options', async t => {
  const {page, changes} = await setup(t);
  await page.setViewportSize({width:320,height:568});
  await page.route('**/api/config', r=>r.fulfill({json:{configured:false,local:true,app_name:'Handbook'}}));
  await page.route('**/api/fs/list?*', r=>r.fulfill({json:{path:'',dirs:[{path:'D:\\Docs',name:'Документы'}]}}));
  await page.route('**/api/fs/probe?*', r=>r.fulfill({json:{
    path:new URL(r.request().url()).searchParams.get('path'),dirs:2,pdfs:3,size:1024,writable:true
  }}));
  await page.reload();
  const next = page.locator('.wiz-foot .btn-primary'), back = page.locator('.wiz-foot .btn-ghost');
  const fits = async () => assert.ok(await page.locator('.wiz-overlay').evaluate(n =>
    n.scrollWidth<=n.clientWidth && n.querySelector('.wiz-foot .btn-primary').getBoundingClientRect().right<=innerWidth));
  await page.locator('[data-m=demo]').press('Enter');
  assert.equal(await page.locator('.wiz-steps i').count(),2);
  await next.click();
  await fits();
  await back.click();
  await page.locator('[data-m=storage]').press('Space');
  assert.equal(await page.locator('.wiz-steps i').count(),3);
  await next.click();
  const input = page.locator('#wzPath');
  await input.fill('D:\\Docs');
  await input.press('Enter');
  await page.locator('#wzProbe b').waitFor();
  assert.ok(await next.isEnabled());
  await input.fill('D:\\'+('Каталог_'.repeat(16)));
  assert.ok(await next.isDisabled());
  assert.equal(await page.locator('#wzProbe').innerText(),'');
  await input.press('Enter');
  await page.locator('#wzProbe b').waitFor();
  await fits();
  await next.click();
  await page.locator('#wzAuto').selectOption('suggest');
  await page.locator('#wzScan').selectOption('300');
  await page.locator('#wzTrash').uncheck();
  await fits();
  await back.click();
  await next.click();
  assert.equal(await page.locator('#wzAuto').inputValue(),'suggest');
  assert.equal(await page.locator('#wzScan').inputValue(),'300');
  assert.ok(!await page.locator('#wzTrash').isChecked());
  assert.deepEqual(changes,[]);
});

test('folder menus use the right target and keyboard navigation ignores hovered files', async t => {
  const {page, changes} = await setup(t);
  await page.locator('#fileRows [data-doc=night-xlsx]').hover();
  await page.locator('.folder-item[data-id=root]').press('Space');
  const folder = page.locator('#fileRows [data-id=daily]');
  await folder.click({button:'right'});
  const menu = page.locator('.files-menu');
  assert.equal(await menu.locator('.files-caption').innerText(),'Сводки');
  await menu.getByText('Открыть',{exact:true}).click();
  await page.locator('#fileRows [data-id=night]').waitFor();
  await page.locator('#filesTiles').click();
  await page.locator('#fileRows [data-id=night] .files-more').click();
  assert.equal(await menu.locator('.files-caption').innerText(),'Ночные');
  await menu.getByText('Переименовать',{exact:true}).click();
  assert.equal(await page.locator('.dialog input').inputValue(),'Ночные');
  await page.keyboard.press('Escape');
  assert.deepEqual(changes,[]);
});

test('preview offers a manual choice when there are no safe moves to confirm', async t => {
  const {page, changes} = await setup(t);
  await page.route('**/api/autosort/preview', r=>r.fulfill({json:{mode:'confirm',items:[
    {id:'night-xlsx', name:'Сводка.xlsx', token:null, path:'', reason:'Несколько совпадений'}
  ]}}));
  const panel = await showFiling(page);
  assert.match(await panel.innerText(),/Выберите папку вручную/);
  assert.equal(await panel.locator('.filing-primary').count(),0);
  assert.ok(await panel.getByRole('button',{name:'Выбрать папку'}).isEnabled());
  assert.deepEqual(changes,[]);
});
