// node --test tools/test_tech_ui.cjs (Playwright, HANDBOOK_TEST_BROWSER=chrome/msedge).
// Use the shipping template and scripts, with all API requests intercepted in the browser.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require('playwright');

const root = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'templates/index.html'), 'utf8')
  .replaceAll('{{ app_name }}', 'Handbook')
  .replace(/{{ url_for\('static', filename='([^']+)'\) }}/g, '/static/$1');
const docs = ['xlsx','pdf'].map(kind => ({
  id:kind, kind, name:'Двигатели.' + kind, status:'indexed', pages:2, url:'/file', revision:1,
}));
const quantities = [
  {key:'voltage', name:'Напряжение', units:['В', 'кВ']},
  {key:'current', name:'Ток', units:['А']},
  {key:'power', name:'Мощность', units:['кВт', 'Вт']},
  {key:'diameter', name:'Диаметр', units:['мм'], prefix:'диаметр'},
];
let browser;
before(async () => { browser = await chromium.launch({channel:process.env.HANDBOOK_TEST_BROWSER || undefined}); });
after(async () => { await browser?.close(); });

function search(p) {
  const q = p.get('q');
  const conditions = [
    ['380 В', 'voltage', '=', '380', 'В'],
    ['≥7,5 кВт', 'power', '>=', '7,5', 'кВт'],
    ['10–20 А', 'current', 'range', '10', 'А', '20'],
    ['220 В ±10%', 'voltage', '±', '220', 'В', '10', true],
    ['диаметр 22 мм', 'diameter', '=', '22', 'мм'],
  ].filter(([raw]) => q.includes(raw)).map(([raw,key,op,value,unit,second,percent]) => {
    const start = Array.from(q.slice(0, q.indexOf(raw))).length;
    const name = quantities.find(it => it.key === key).name;
    return {start, end:start + raw.length, key, op, name, label:name + ' ' + raw, value, unit, second, percent};
  });
  const hit = {doc_id:'xlsx', doc_name:docs[0].name, chunk_id:12, chunk_kind:'grid', page:2, row:12, col:2,
    title:'Расчёт', address:'B12', snippet:'АИР-100 · <mark>0,38</mark> кВ', folder_path:'Каталоги'};
  if (!conditions.length || p.get('tech') === '0' || p.has('exact')) {
    if (p.has('exact') && q === '380 В') hit.snippet = 'Точное значение <mark>380 В</mark>';
    return {results:[hit]};
  }
  const partial = p.has('partial'), mentions = p.has('mentions');
  const tech = {conditions, full_total:1, partial_total:1, partial, mention_total:1, mentions};
  const matches = [{name:'Напряжение', page:2, row:12, col:2, address:'B12', raw:'0,38 кВ', text:'0,38', detail:'= 380 В'}];
  if (q.includes('кВт') && !partial) matches.push({name:'Мощность', page:2, row:mentions?15:12, col:3,
    address:mentions?'C15':'C12', raw:'11 кВт', text:'11'});
  const row = {...hit, kind:'tech', model:'АИР-100', matched:matches.length, required:conditions.length,
    relation:partial ? 'partial' : mentions ? 'mention' : 'converted', matches,
    related:partial || mentions ? [] : [{name:'Ток', raw:'16 А'}]};
  if (q.startsWith('паспорт')) {
    Object.assign(row, {doc_id:'pdf',doc_name:docs[1].name,row:null,address:'',chunk_kind:'table',table_row:3});
    Object.assign(matches[0], {row:3, address:'', boxes:[[.55,.12,.65,.16]]});
  }
  if (q.startsWith('текст')) {
    Object.assign(row, {doc_id:'pdf',doc_name:docs[1].name,row:null,address:'',chunk_kind:'text',chunk_id:13});
    Object.assign(matches[0], {chunk_id:13, row:2, col:0, address:'', text:'0,38 кВ'});
  }
  return {query:q, tech, effective:'', results:[row], total:1};
}

async function setup(t) {
  const page = await browser.newPage();
  t.after(() => page.close());
  page.setDefaultTimeout(4500);
  const errors = [], requests = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.route('**/*', route => {
    const {pathname,searchParams} = new URL(route.request().url());
    if (pathname === '/') return route.fulfill({contentType:'text/html; charset=utf-8', body:html});
    if (pathname.startsWith('/static/')) return route.fulfill({path:path.join(root, pathname)});
    if (pathname.includes('/page/')) return route.fulfill({contentType:'image/svg+xml',
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="140"/>'});
    const reply = json => route.fulfill({json});
    switch (pathname) {
      case '/api/config': return reply({configured:true, app_name:'Handbook', mode:'demo'});
      case '/api/folders': return reply([]);
      case '/api/uploads': return reply(docs);
      case '/api/status': return reply({documents:2});
      case '/api/tech/units': return reply({quantities});
      case '/api/search': requests.push(searchParams); return reply(search(searchParams));
      case '/api/docs/xlsx/meta': return reply({doc:docs[0], target:2, found:true, chunk:12,
        sheets:['План', 'Расчёт'].map((name,i) => ({name, page:i+1, rows:30, cols:4}))});
      case '/api/docs/xlsx/grid': return reply({cells:[[12,2,'0,38',''],[12,3,'11',''],[15,3,'11','']], merges:[]});
      case '/api/docs/xlsx/cells': return reply([]);
      case '/api/docs/pdf/meta': return reply({doc:docs[1], target:1, found:true,
        chunk:Number(searchParams.get('chunk')), sizes:[[595,842],[595,842]]});
      case '/api/docs/pdf/window': return reply({chunks:[{
        id:12, kind:'table', title:'Таблица 1', page:1, page_to:2,
        geom:[{page:1,box:[.1,.1,.9,.18],r0:0,r1:2},{page:2,box:[.1,.1,.9,.18],r0:2,r1:3,hdr:true}],
        data:[['Тип','Напряжение, кВ'], ['Первый','0,38'], ['АИР-100','0,38']],
      }, {id:13,kind:'text',page:2,page_to:2,text:'АИР-50 0,38 кВ\nАИР-100 0,38 кВ'}], figures:[]});
      default: return route.abort();
    }
  });
  await page.goto('http://handbook.test/');
  await page.locator('.desk').waitFor();
  const input = page.locator('#searchInput');
  return {page, input, requests};
}

test('ordinary search, exact option and explicit text mode survive technical queries', async t => {
  const {page, input, requests} = await setup(t);
  await input.fill('двигатель');
  await page.locator('.sr-item').waitFor();
  assert.equal(requests.at(-1).has('tech'), false);
  const exact = page.locator('[data-condition="exact"]');
  await exact.check();
  await input.fill('380 В');
  // The preceding query also has a .sr-item while the new input is debounced.
  await page.locator('.sr-snip').filter({hasText:'Точное значение 380 В'}).waitFor();
  assert.equal(requests.at(-1).get('exact'), '1');
  assert.equal(await exact.isChecked(), true);
  // The checkbox leaves the DOM once technical results replace the text options.
  await exact.click();
  await page.getByText('Искать как текст').click();
  await page.locator('.sr-opts').waitFor();
  assert.equal(requests.at(-1).get('tech'), '0');
  await page.getByText('По параметрам').click();
  await page.locator('.tech-hit').waitFor();
  assert.equal(requests.at(-1).get('tech'), '1');
  await input.fill('обычный запрос');
  await page.locator('.sr-item').waitFor();
  assert.equal(requests.at(-1).has('tech'), false);
  assert.equal(await page.locator('.tech-tag').count(), 0);
});

test('builder validates intervals, edits tolerance and removes only the selected measurement', async t => {
  const {page, input} = await setup(t);
  await input.fill('🔧 двигатель 380 В');
  await page.locator('.tech-tag').waitFor();
  const add = page.locator('#techEditor button');
  await page.locator('#techOpen').click();
  await page.locator('#techKind').selectOption('current');
  await page.locator('#techOp').selectOption('range');
  await page.locator('#techValue').fill('10');
  await page.locator('#techSecond').fill('5');
  await add.click();
  await page.locator('.tech-error').waitFor();
  await page.locator('#techSecond').fill('20');
  await add.click();
  await page.locator('.tech-tag').nth(1).waitFor();
  assert.equal(await input.inputValue(), '🔧 двигатель 380 В 10–20 А');
  await page.locator('#techOpen').click();
  await page.locator('#techKind').selectOption('voltage');
  await page.locator('#techOp').selectOption('±%');
  await page.locator('#techValue').fill('220');
  await page.locator('#techSecond').fill('10');
  await add.click();
  await page.locator('.tech-tag').filter({hasText:'220'}).click();
  assert.equal(await input.inputValue(), '🔧 двигатель 10–20 А');
  await page.locator('#techOpen').click();
  await page.locator('#techKind').selectOption('diameter');
  await page.locator('#techValue').fill('22');
  await add.click();
  assert.equal(await input.inputValue(), '🔧 двигатель 10–20 А диаметр 22 мм');
});

test('result groups stay separate, keyboard activation highlights the matching worksheet row', async t => {
  const {page, input, requests} = await setup(t);
  await input.fill('380 В ≥7,5 кВт');
  await page.getByText(/Частичные · 1/).click();
  await page.getByText('Совпало 1 из 2').waitFor();
  assert.equal(requests.at(-1).get('partial'), '1');
  await page.getByText(/Упоминания · 1/).click();
  await page.locator('.tech-message').waitFor();
  assert.equal(requests.at(-1).has('partial'), false);
  await page.getByText(/Все условия · 1/).click();
  await page.getByText('После пересчёта единиц').waitFor();
  await page.getByText('Ток 16 А', {exact:true}).waitFor();
  assert.equal(await page.locator('.tech-values mark').count(), 2);
  await input.press('ArrowDown');
  await input.press('Enter');
  await page.locator('.gridView .chosen.tech-cell').waitFor();
  assert.equal(await page.locator('#cellAddr').inputValue(), 'B12');
  assert.equal(await page.locator('#vFind').inputValue(), '');
  assert.deepEqual(await page.locator('.gridView .tech-cell').allTextContents(), ['0,38','11']);
  await page.locator('#vFind').press('Enter');
  assert.equal(await page.locator('#cellAddr').inputValue(), 'C12');
  await page.locator('#vFind').fill('текст');
  assert.equal(await page.locator('.tech-cell').count(), 0);
});

test('a mention opens only the requested source and never highlights an unrelated model', async t => {
  const {page, input} = await setup(t);
  await input.fill('380 В ≥7,5 кВт');
  await page.getByText(/Упоминания · 1/).click();
  await page.locator('.tech-ref').filter({hasText:'C15'}).click();
  await page.locator('.chosen.tech-cell').waitFor();
  assert.equal(await page.locator('#cellAddr').inputValue(), 'C15');
  assert.equal(await page.locator('.gridView .tech-cell').count(), 1);
});

test('table continuation opens at the source row and original image on page two', async t => {
  const {page, input} = await setup(t);
  await input.fill('паспорт 380 В');
  await page.locator('.tech-hit').click();
  await page.locator('#vParse [data-page="2"] tr[data-source-row="3"] .tech-cell').waitFor();
  assert.equal(await page.locator('#vParse .tech-cell').count(), 1);
  await page.locator('#vPageScroll [data-page="2"] .hit.cur').waitFor();
  assert.equal(await page.locator('#vFind').inputValue(), '');
});

test('only the matching source line is marked when several models have identical ratings', async t => {
  const {page, input} = await setup(t);
  await input.fill('текст 380 В');
  await page.locator('.tech-hit').click();
  const marks = page.locator('#vParse .ln mark');
  await marks.first().waitFor();
  assert.deepEqual(await marks.allTextContents(), ['0,38 кВ']);
  assert.match(await marks.first().evaluate(m => m.previousSibling.textContent), /АИР-100 /);
});
