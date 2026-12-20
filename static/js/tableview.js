/* A read-only view over original cell coordinates and sorted display positions. */
function openTableView({doc, sheet, table, row = 1, col = 1, source, signal, matches = []}) {
  const marks = new Set(matches.map(m => m.row + ':' + m.col));
  const box = document.createElement('dialog');
  box.className = 'tv-panel';
  box.setAttribute('aria-labelledby', 'tvTitle');
  box.innerHTML = `
    <header>
      <div class="tv-name"><strong id="tvTitle">Таблица</strong><small></small></div>
      <button class="btn btn-ghost btn-sm" data-op="source" disabled>К источнику</button>
      <button class="icon-btn tv-close" data-op="close" aria-label="Закрыть таблицу">×</button>
    </header>
    <div class="tv-tools">
      <input type="search" class="tv-find" placeholder="Поиск по всей таблице" aria-label="Поиск по всей таблице" maxlength="160">
      <button class="btn btn-ghost btn-sm" data-op="filters" aria-pressed="false">Фильтры</button>
      <label><input class="tv-header" type="checkbox" checked>Первая строка — заголовок</label>
      <label>Закрепить<select class="tv-freeze" aria-label="Закреплённые столбцы">
        <option value="0">Нет</option><option value="1" selected>1 столбец</option>
        <option value="2">2 столбца</option><option value="3">3 столбца</option>
      </select></label>
      <button class="btn btn-ghost btn-sm" data-op="reset" disabled>Сбросить</button>
    </div>
    <div class="tv-scroll" tabindex="0" aria-label="Данные таблицы"></div>
    <div class="tv-nav">
      <span class="tv-stats"></span>
      <div class="tv-pager tv-col-nav">
        <button data-op="left" class="icon-btn" aria-label="Предыдущие столбцы">‹</button>
        <span class="tv-col-label"></span>
        <button data-op="right" class="icon-btn" aria-label="Следующие столбцы">›</button>
      </div>
      <div class="tv-pager tv-row-nav">
        <button data-op="prev" class="icon-btn" aria-label="Предыдущие строки">‹</button>
        <label>Страница<input class="tv-page" type="number" min="1"></label>
        <span class="tv-page-count"></span>
        <button data-op="next" class="icon-btn" aria-label="Следующие строки">›</button>
      </div>
    </div>
    <footer>
      <div class="tv-feedback" role="status"></div>
      <button class="btn btn-ghost btn-sm" data-op="clear" hidden>Снять выделение</button>
      <button class="btn btn-ghost btn-sm" data-op="copy" disabled>Копировать</button>
      <button class="btn btn-ghost btn-sm" data-op="print" disabled>Печать…</button>
      <button class="btn btn-primary btn-sm" data-op="xlsx" disabled>Скачать XLSX</button>
    </footer>`;
  const $ = sel => box.querySelector(sel);
  const action = name => $('[data-op="' + name + '"]');
  const grid = $('.tv-scroll'), search = $('.tv-find'), page = $('.tv-page');
  const header = $('.tv-header'), freeze = $('.tv-freeze'), feedback = $('.tv-feedback');
  action('xlsx').title = 'Скачать выделение или всю выборку';
  action('print').title = 'Напечатать выделение или всю выборку (Ctrl+P)';
  action('copy').title = 'Скопировать выделение в Excel (Ctrl+C)';
  const make = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  function letters(n) {
    let s = '';
    while (n > 0) { n--; s = String.fromCharCode(65 + n % 26) + s; n = Math.floor(n / 26); }
    return s;
  }
  const lifetime = new AbortController();
  const filters = {};
  const base = '/api/docs/' + encodeURIComponent(doc.id) + '/table-view?';
  let data, pending, timer, busy = false, sorting = 0, desc = false, filtering = false;
  let anchor, active, dragging = false;
  const message = (text, error = false) => {
    feedback.textContent = text;
    feedback.classList.toggle('tv-error', error);
  };
  const selection = () => anchor && active ? {
    r1: Math.min(anchor.r, active.r), r2: Math.max(anchor.r, active.r),
    c1: Math.min(anchor.c, active.c), c2: Math.max(anchor.c, active.c)
  } : null;
  function controls() {
    const blocked = busy || !data?.total || !data.width;
    action('source').disabled = blocked || !active || !active.page;
    action('clear').hidden = !active;
    action('xlsx').disabled = blocked;
    action('print').disabled = blocked;
    action('copy').disabled = blocked || !active;
    action('reset').disabled = !(search.value || sorting || Object.keys(filters).length);
    action('filters').textContent = 'Фильтры' + (Object.keys(filters).length ? ' · ' + Object.keys(filters).length : '');
    action('filters').setAttribute('aria-pressed', String(filtering));
  }
  function paint() {
    const rect = selection();
    for (const cell of grid.querySelectorAll('td[data-r]')) {
      const {r, c} = cell.dataset;
      const selected = !!rect && r >= rect.r1 && r <= rect.r2 && c >= rect.c1 && c <= rect.c2;
      cell.classList.toggle('tv-picked', selected);
      cell.classList.toggle('tv-current', !!active && +r === active.r && +c === active.c);
    }
    if (rect) {
      const label = anchor.addr + (anchor.addr !== active.addr ? ' → ' + active.addr : '');
      message(label + ' · ' + (rect.r2-rect.r1+1) + ' × ' + (rect.c2-rect.c1+1) +
              (active.value ? ' · ' + active.value.slice(0, 130) : ''));
    } else {
      message('Выделите ячейки мышью или через Shift. Ctrl+A выделяет всю выборку.');
    }
    controls();
  }
  function clearSelection() { anchor = active = null; }
  function choose(cell, extend) {
    const r = +cell.dataset.r, c = +cell.dataset.c;
    const record = data.rows.find(x => x.pos === r);
    const column = data.columns.find(x => x.pos === c);
    active = {r, c, page:record.page, row:record.number, col:column.number,
              addr:letters(column.number) + record.number, value:cell.textContent};
    if (!extend || !anchor) anchor = active;
    paint();
  }
  function params() {
    return new URLSearchParams({
      ...(sheet ? {sheet} : {table}), rev:doc.revision || '', version:data?.version || '',
      header:header.checked ? 1 : 0, pin:freeze.value, q:search.value.trim(),
      filters:JSON.stringify(filters), sort:sorting, dir:desc?'desc':'asc'
    });
  }
  async function response(args, signal) {
    const res = await fetch(base + args, {signal});
    if (!res.ok) {
      const details = await res.json().catch(() => ({}));
      throw Error(details.error || 'Не удалось прочитать таблицу');
    }
    return res;
  }
  function reload(delay = 0) {
    clearSelection();
    clearTimeout(timer);
    pending?.abort();
    busy = true;
    grid.setAttribute('aria-busy', 'true');
    paint();
    message('Загрузка…');
    timer = setTimeout(() => load(), delay);
  }
  function dimensions() {
    if (!data || !data.columns.length) return;
    const width = Math.max(145, Math.floor((grid.clientWidth-65) / data.columns.length));
    grid.style.setProperty('--tv-width', width+'px');
    // Keep at least one moving column visible at small viewport widths.
    const limit = Math.max(0, Math.floor((grid.clientWidth-65-110) / width));
    for (const cell of grid.querySelectorAll('[data-pin]')) {
      cell.classList.toggle('tv-fixed', +cell.dataset.pin < limit);
    }
  }
  const observer = new ResizeObserver(dimensions);
  function draw() {
    const t = make('table');
    t.style.setProperty('--tv-cols', data.columns.length);
    const head = t.createTHead(), labels = head.insertRow(), inputs = filtering ? head.insertRow() : null;
    labels.append(make('th', 'tv-num', '№'));
    if (inputs) inputs.append(make('th', 'tv-num'));
    function pin(cell, i) {
      if (i < data.pin) {
        cell.dataset.pin = i;
        cell.style.setProperty('--tv-pin', i);
      }
    }
    data.columns.forEach(({number}, i) => {
      const letter = letters(number);
      const th = make('th');
      const sorted = sorting === number;
      th.setAttribute('aria-sort', sorted ? (desc ? 'descending' : 'ascending') : 'none');
      const sort = make('button', 'tv-sort', letter);
      sort.append(make('span', '', sorted ? (desc?'↓':'↑') : '↕'));
      sort.title = 'Сортировать по столбцу ' + letter;
      sort.onclick = () => {
        sorting = !sorted || !desc ? number : 0;
        desc = sorted && !desc;
        reload();
      };
      pin(th, i);
      th.append(sort);
      labels.append(th);
      if (inputs) {
        const cell = make('th');
        const input = make('input');
        input.type = 'search';
        input.placeholder = 'Содержит…';
        input.maxLength = 100;
        input.dataset.filter = number;
        input.setAttribute('aria-label', 'Фильтр ' + letter);
        input.value = filters[number] || '';
        input.oninput = () => {
          if (input.value.trim()) filters[number] = input.value;
          else delete filters[number];
          reload(280);
        };
        pin(cell, i);
        cell.append(input);
        inputs.append(cell);
      }
    });
    const body = t.createTBody();
    for (const rec of data.rows) {
      const tr = data.header && rec.pos === 1 ? head.insertRow() : body.insertRow();
      if (tr.parentNode === head) tr.className = 'tv-heading';
      tr.append(make('th', 'tv-num', rec.number));
      rec.cells.forEach((value,i) => {
        const cell = tr.insertCell();
        cell.dataset.r = rec.pos;
        cell.dataset.c = data.columns[i].pos;
        if (marks.has(rec.number + ':' + data.columns[i].number)) cell.classList.add('tech-cell');
        // A multi-line note in the first row must not cover the scrollable body.
        if (tr.parentNode === head) cell.append(make('div', 'tv-heading-value', value));
        else cell.textContent = value;
        pin(cell, i);
      });
    }
    grid.replaceChildren();
    if (data.columns.length) grid.append(t);
    if (data.total <= data.header) {
      grid.append(make('p','tv-empty',data.count <= data.header ? 'Нет строк с данными' : 'Нет строк по заданным условиям'));
    }
    dimensions();
    $('.tv-name strong').textContent = data.title;
    $('.tv-name small').textContent = doc.name;
    const from = data.start + 1, last = data.start + data.rows.length - data.header;
    const total = data.total - data.header;
    const range = total ? from + '–' + last + ' из ' + total : '0';
    $('.tv-stats').textContent = 'Строки ' + range + (data.total < data.count ? ' · до фильтра ' + (data.count-data.header) : '');
    const nPages = Math.max(1, Math.ceil(total / data.row_step));
    page.value = 1 + data.start/data.row_step;
    page.max = nPages;
    $('.tv-page-count').textContent = 'из ' + nPages;
    $('.tv-row-nav').hidden = nPages <= 1;
    action('prev').disabled = data.start === 0;
    action('next').disabled = last >= total;
    $('.tv-col-nav').hidden = data.width <= data.pin + data.col_step;
    if (!$('.tv-col-nav').hidden) {
      $('.tv-col-label').textContent = letters(data.columns[data.pin].number) + '–' + letters(data.columns.at(-1).number);
      action('left').disabled = data.left === 0;
      action('right').disabled = data.left + data.pin + data.col_step >= data.width;
    }
  }
  async function load(where = {}) {
    clearTimeout(timer);
    pending?.abort();
    pending = new AbortController();
    const signal = pending.signal;
    const args = params();
    args.set('left', data?.left || 0);
    for (const [k,v] of Object.entries(where)) args.set(k, v);
    busy = true;
    grid.setAttribute('aria-busy', 'true');
    controls();
    message('Загрузка…');
    try {
      const next = await (await response(args, signal)).json();
      if (signal.aborted) return;
      const old = document.activeElement;
      const field = old?.dataset.filter, cursor = field ? old.selectionStart : null;
      const scroll = grid.scrollLeft;
      data = next;
      draw();
      busy = false;
      grid.scrollTop = 0;
      grid.scrollLeft = 'left' in where ? 0 : scroll;
      if (field) {
        const input = grid.querySelector('[data-filter="' + field + '"]');
        input?.focus({preventScroll:true});
        input?.setSelectionRange(cursor, cursor);
      }
      if (where.row) {
        const ri = data.rows.find(r => r.number === where.row)?.pos;
        const ci = data.columns.find(c => c.number === where.col)?.pos;
        const target = grid.querySelector('[data-r="' + ri + '"][data-c="' + ci + '"]');
        target?.scrollIntoView({block:'center', inline:'nearest'});
        if (target?.classList.contains('tech-cell')) choose(target, false);
      }
      paint();
    } catch (e) {
      if (!signal.aborted) {
        busy = true;
        message(e.message, true);
        controls();
      }
    } finally {
      if (!signal.aborted) grid.removeAttribute('aria-busy');
    }
  }
  async function copy(rows) {
    function tsv(value) {
      // Protect Excel from evaluating text in untrusted catalogues when pasted.
      if (/^\s*[=+@-]/.test(value) && !/^[+-]\d+(?:[.,]\d+)?$/.test(value)) value = "'" + value;
      return /[\t\r\n"]/.test(value) ? '"' + value.replaceAll('"','""') + '"' : value;
    }
    const text = rows.map(r => r.map(tsv).join('\t')).join('\r\n');
    try { await navigator.clipboard.writeText(text); }
    catch {
      const field = make('textarea', 'tv-clip');
      field.value = text;
      box.append(field);
      field.select();
      const ok = document.execCommand('copy');
      field.remove();
      if (!ok) throw Error('Нет доступа к буферу обмена');
    }
    message('В буфере обмена · ' + rows.length + ' × ' + rows[0].length);
  }
  function print(rows, includeHeading) {
    const output = make('div','print-output');
    const section = make('section','print-table tv-print');
    section.append(make('h2','',doc.name),make('p','',data.title));
    for (let i=0; i<rows[0].length; i+=8) {
      const t = make('table'), body = t.createTBody();
      rows.forEach((values, j) => {
        const head = !j && includeHeading;
        const tr = head ? t.createTHead().insertRow() : body.insertRow();
        for (const text of values.slice(i,i+8)) tr.append(make(head?'th':'td','',text));
      });
      section.append(t);
    }
    output.append(section);
    document.body.append(output);
    document.documentElement.classList.add('printing-handbook');
    try { window.print(); } finally {
      output.remove();
      document.documentElement.classList.remove('printing-handbook');
    }
  }
  async function output(type) {
    if (busy || action(type).disabled) return;
    const focused = document.activeElement;
    const args = params(), rect = selection();
    if (rect) for (const [key, val] of Object.entries(rect)) args.set(key, val);
    args.set('format', type === 'xlsx' ? 'xlsx' : 'range');
    busy = true;
    controls();
    message('Подготовка…');
    const lock = [grid, $('.tv-nav'), $('.tv-tools')];
    for (const n of lock) n.inert = true;
    try {
      const responseData = await response(args, lifetime.signal);
      if (type === 'xlsx') {
        const url = URL.createObjectURL(await responseData.blob());
        const link = make('a');
        link.download = doc.name.replace(/\.[^.]+$/, '') + ' — таблица.xlsx';
        link.href = url;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        message('Файл XLSX подготовлен');
      } else {
        const {rows} = await responseData.json();
        if (type === 'copy') await copy(rows);
        else { print(rows, data.header && (!rect || rect.r1 === 1)); message('Таблица подготовлена к печати'); }
      }
    } catch (e) {
      if (!lifetime.signal.aborted) message(e.message, true);
    } finally {
      for (const n of lock) n.inert = false;
      busy = false;
      controls();
      if (box.open && document.activeElement === document.body) focused?.focus({preventScroll:true});
    }
  }
  function close() { box.close(); }
  action('close').onclick = close;
  action('source').onclick = () => { close(); source(active); };
  action('clear').onclick = () => { clearSelection(); paint(); };
  for (const type of ['copy','xlsx','print']) action(type).onclick = () => output(type);
  action('filters').onclick = () => {
    filtering = !filtering;
    if (data && !busy) {
      const x = grid.scrollLeft, y = grid.scrollTop;
      draw(); grid.scrollLeft = x; grid.scrollTop = y; paint();
    }
    controls();
  };
  action('reset').onclick = () => {
    search.value = ''; sorting = 0; desc = false;
    for (const key of Object.keys(filters)) delete filters[key];
    clearSelection(); load({left:0});
  };
  search.oninput = () => reload(280);
  header.onchange = () => reload();
  freeze.onchange = () => load({start:data?.start || 0, left:0});
  action('prev').onclick = () => load({start:data.start-data.row_step});
  action('next').onclick = () => load({start:data.start+data.row_step});
  action('left').onclick = () => load({start:data.start,left:data.left-data.col_step});
  action('right').onclick = () => load({start:data.start,left:data.left+data.col_step});
  page.onchange = () => {
    if (!page.value || !page.validity.valid) page.value = 1 + data.start/data.row_step;
    else load({start:(page.valueAsNumber-1)*data.row_step});
  };
  page.onkeydown = e => { if (e.key === 'Enter') page.blur(); };
  grid.onpointerdown = e => {
    const cell = e.target.closest('td[data-r]');
    if (busy || !cell || e.button !== 0) return;
    grid.focus({preventScroll:true});
    choose(cell, e.shiftKey);
    dragging = e.pointerType === 'mouse';
    if (dragging) e.preventDefault();
  };
  grid.onpointerover = e => {
    const cell = e.target.closest('td[data-r]');
    if (dragging && !busy && (e.buttons & 1) && cell) choose(cell, true);
  };
  window.addEventListener('pointerup', () => {dragging=false;}, {signal:lifetime.signal});
  box.addEventListener('keydown', e => {
    if (!(e.ctrlKey || e.metaKey)) return;
    if (e.code === 'KeyF') { e.preventDefault(); search.focus(); search.select(); return; }
    if (e.code === 'KeyP') { e.preventDefault(); output('print'); return; }
    if (e.target.closest('input,select,textarea') || busy) return;
    if (e.code === 'KeyC' && active) { e.preventDefault(); output('copy'); }
    if (e.code === 'KeyA' && data?.total && data.width) {
      e.preventDefault();
      anchor = {r:1,c:1,addr:'Вся выборка'};
      active = {r:data.total,c:data.width,addr:'Вся выборка',value:''};
      paint();
    }
  });
  signal?.addEventListener('abort', close, {once:true});
  box.addEventListener('close', () => {
    clearTimeout(timer);
    observer.disconnect();
    pending?.abort();
    lifetime.abort();
    signal?.removeEventListener('abort', close);
    box.remove();
  });
  document.body.append(box);
  box.showModal();
  observer.observe(grid);
  load({row,col});
}
