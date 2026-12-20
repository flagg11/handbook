/* Local print jobs. Only references live in the basket, no document copies. */
function createPrintDesk({api, toast, state, current, pageNumber}) {
  const basketItems = [];
  let active = null;
  const node = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const btn = (label, action, title, cls = 'btn btn-ghost btn-sm') => {
    const b = node('button', cls, label);
    b.type = 'button';
    if (title) { b.title = title; b.setAttribute('aria-label', title); }
    b.onclick = action;
    return b;
  };
  const isBook = doc => doc.book ?? ['xlsx', 'xls', 'ods'].includes(doc.kind);
  const isGrid = doc => doc.grid ?? (isBook(doc) || ['csv', 'txt'].includes(doc.kind));
  const base = doc => '/api/docs/' + encodeURIComponent(doc.id);
  const get = (url, signal) => api('GET', url, undefined, signal);
  const data = (doc, params, signal) => get(base(doc) + '/print-data?' +
    new URLSearchParams({rev: doc.revision || '', ...params}), signal);
  const range = (start, end) => Array.from({length: end - start + 1}, (_, i) => start + i);
  const indices = item => item.pages || range(1, item.doc.pages);
  const countOf = item => item.pages?.length ?? item.doc.pages;
  const valid = doc => doc && doc.pages > 0 && doc.status === 'indexed';
  function pagesFrom(text, max, sheets = false) {
    const set = new Set();
    for (const part of text.split(/[,;]/)) {
      const m = /^\s*(\d+)(?:\s*[-–—]\s*(\d+))?\s*$/.exec(part);
      const a = m && +m[1], b = m && +(m[2] || m[1]);
      if (!m || a < 1 || a > b || b > max) {
        const unit = sheets ? 'листа' : 'страницы';
        if (max === 1) throw Error('Укажите номер ' + unit + ' 1 или очистите поле.');
        if (m && a > b) throw Error('Укажите диапазон от меньшего номера к большему.');
        throw Error('Допустимые номера ' + (sheets ? 'листов' : 'страниц') + ' от 1 до ' + max + '.');
      }
      for (let n = a; n <= b; n++) set.add(n);
    }
    return [...set];
  }
  // Keep the user's order, including disjoint ranges added from search results.
  function formatPages(pages) {
    const parts = [];
    for (let i = 0; i < pages.length; i++) {
      const start = pages[i];
      while (pages[i + 1] === pages[i] + 1) i++;
      parts.push(start === pages[i] ? start : start + '–' + pages[i]);
    }
    return parts.join(', ');
  }
  function column(n) {
    let s = '';
    while (n) { n--; s = String.fromCharCode(65 + n % 26) + s; n = Math.floor(n / 26); }
    return s;
  }
  function cellRange(text, sheet) {
    const m = /^([A-Z]{1,3})(\d+)\s*:\s*([A-Z]{1,3})(\d+)$/.exec(text.trim().toUpperCase());
    const index = s => [...s].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
    if (m) {
      const left = index(m[1]), right = index(m[3]), first = +m[2], last = +m[4];
      if (first > 0 && first <= last && last <= sheet.rows && left <= right && right <= sheet.cols) {
        return {left, right, first, last};
      }
    }
    throw Error('Укажите диапазон в пределах листа от A1 до ' + column(sheet.cols) + sheet.rows);
  }

  function image(doc, page, width, signal) {
    return new Promise((resolve, reject) => {
      const img = node('img', 'print-image');
      img.alt = doc.name + ', стр. ' + page;
      const stop = () => {img.removeAttribute('src'); reject(Error('Отменено'));};
      img.onload = () => {
        signal.removeEventListener('abort', stop);
        if (img.naturalWidth > img.naturalHeight) img.classList.add('landscape');
        resolve(img);
      };
      img.onerror = () => {
        signal.removeEventListener('abort', stop);
        reject(Error('Не удалось загрузить страницу ' + page + ' документа «' + doc.name + '»'));
      };
      if (signal.aborted) return stop();
      signal.addEventListener('abort', stop, {once: true});
      img.src = base(doc) + '/page/' + page + '.png?width=' + width;
    });
  }

  // Use the actual, populated column numbers. A single far-away cell must
  // not allocate thousands of blank columns. Split wide sheets into bands.
  function tablePrint(doc, label, rows, numbered) {
    const section = node('section', 'print-table');
    section.append(node('h2', '', doc.name), node('p', '', label));
    const columns = new Set();
    for (const [, cells] of rows) for (const [c] of cells) columns.add(c);
    const cols = [...columns].sort((a,b) => a-b);
    if (!cols.length) section.append(node('p', '', 'Нет заполненных ячеек'));
    const bands = [];
    const byColumn = new Map();
    for (let offset = 0; offset < cols.length; offset += 8) {
      const band = {columns: cols.slice(offset, offset + 8), rows: []};
      bands.push(band);
      for (const c of band.columns) byColumn.set(c, band);
    }
    // Avoid rescanning every row for each band on very wide, sparse sheets.
    for (const [n, cells] of rows) {
      const values = new Map(cells);
      const targets = numbered ? new Set(cells.map(([c]) => byColumn.get(c))) : bands;
      for (const band of targets) band.rows.push([n, values]);
    }
    for (const band of bands) {
      const table = node('table');
      if (numbered) {
        const head = table.createTHead().insertRow();
        head.append(node('th', '', '№'), ...band.columns.map(c => node('th', '', column(c))));
      }
      const body = table.createTBody();
      for (const [row, values] of band.rows) {
        const tr = body.insertRow();
        if (numbered) tr.append(node('th', '', row));
        for (const c of band.columns) tr.insertCell().textContent = values.get(c) ?? '';
      }
      section.append(table);
    }
    return section;
  }

  async function sheetPrint(item, page, signal, preview, progress) {
    const {doc, area} = item;
    let first = area?.first || 1, batch;
    const rows = [];
    do {
      const params = {sheet: page, first};
      if (area) params.last = area.last;
      batch = await data(doc, params, signal);
      for (const [n, source] of batch.rows) {
        const cells = source.filter(([x]) => !area || (x >= area.left && x <= area.right))
          .map(([c, v, f]) => [c, v || f]);
        if (cells.length) rows.push([n, cells]);
      }
      first = batch.more;
      if (progress) progress('Лист «' + batch.sheet.name + '» · строк ' + rows.length);
    } while (first && !preview);
    let section;
    if (doc.kind === 'txt') {
      section = node('section', 'print-table');
      section.append(node('h2', '', doc.name));
      let line = 0;
      const text = rows.map(([n, cells]) => {
        const gap = '\n'.repeat(n - line - 1);
        line = n;
        return gap + cells[0][1];
      }).join('\n');
      section.append(node('pre', '', text));
    } else {
      section = tablePrint(doc, batch.sheet.name, rows, true);
    }
    if (first) section.prepend(node('p', 'print-hint', 'Показано начало листа. Остальные строки загрузятся для печати.'));
    return section;
  }

  async function render(item, page, signal, preview, progress) {
    const {doc} = item;
    if (isGrid(doc)) return sheetPrint(item, page, signal, preview, progress);
    if (item.table) {
      const table = await data(doc, {table: item.table}, signal);
      const rows = table.rows.map((r, i) => [i+1, r.map((v, c) => [c+1, v])]);
      return tablePrint(doc, (table.title || 'Таблица') + ' · стр. ' + table.page, rows, false);
    }
    const paper = node('section', 'print-paper');
    paper.append(await image(doc, page, preview ? 1100 : 1600, signal));
    return paper;
  }

  function panel(title) {
    if (active?.busy) return;
    active?.box.close();
    const box = node('dialog', 'print-panel');
    box.setAttribute('aria-label', title);
    const top = node('header');
    const close = btn('×', () => box.close(), 'Закрыть', 'icon-btn print-close');
    top.append(node('strong', '', title), close);
    const main = node('div', 'print-main');
    const aside = node('section', 'print-options');
    const preview = node('section', 'print-preview');
    const stage = node('div', 'print-stage');
    const pager = node('div', 'print-pager');
    preview.append(stage, pager);
    main.append(preview, aside);
    const status = node('div', 'print-status');
    status.setAttribute('role', 'status');
    const foot = node('footer');
    foot.append(status);
    box.append(top, main, foot);
    const life = new AbortController();
    const ui = active = {box, aside, status, foot, signal: life.signal, busy: false};
    let view, previewItem, previewPage;
    ui.report = message => {status.textContent = message;};
    ui.cancel = message => {
      view?.abort();
      previewItem = null;
      pager.replaceChildren();
      stage.replaceChildren();
      if (message) stage.append(node('p', 'print-hint', message));
    };
    ui.preview = async (item, i = 0) => {
      const total = countOf(item);
      const page = item.pages ? item.pages[i] : i + 1;
      const prev = btn('‹', () => ui.preview(item, i-1), 'Назад');
      const next = btn('›', () => ui.preview(item, i+1), 'Вперёд');
      prev.disabled = !i;
      next.disabled = i === total - 1;
      const label = (isGrid(item.doc) ? 'Лист ' : 'Стр. ') + page + ' из ' + item.doc.pages;
      pager.replaceChildren(prev, node('span', '', label), next);
      // Editing the end of a range only changes navigation, not the page being shown.
      if (item === previewItem && page === previewPage) return;
      view?.abort();
      previewItem = item;
      previewPage = page;
      view = new AbortController();
      const {signal} = view;
      stage.replaceChildren(node('p', 'print-hint', 'Подготовка просмотра…'));
      try {
        const paper = await render(item, page, signal, true);
        if (!signal.aborted) {stage.replaceChildren(paper); stage.scrollTop = 0;}
      } catch (e) {
        if (!signal.aborted) {
          previewItem = null;
          stage.replaceChildren(node('p', 'print-hint', e.message));
        }
      }
    };
    ui.print = async items => {
      if (!items.length || ui.busy) return;
      const count = items.reduce((n, item) => n + countOf(item), 0);
      if (count > 100 && !confirm('В комплекте ' + count + ' стр. или листов. Подготовка может занять несколько минут. Продолжить?')) return;
      const output = node('div', 'print-output');
      let done = 0;
      ui.busy = true;
      main.inert = true;
      for (const b of foot.querySelectorAll('button')) b.disabled = true;
      close.title = close.ariaLabel = 'Отменить подготовку';
      try {
        for (const item of items) {
          const {doc} = item;
          const latest = await get(base(doc) + '/meta', life.signal);
          if (!valid(latest.doc) || latest.doc.revision !== doc.revision || doc.pages !== latest.doc.pages) {
            throw Error('Документ «' + doc.name + '» изменился. Выберите его заново.');
          }
          for (const n of indices(item)) {
            ui.report('Подготовка ' + (++done) + ' из ' + count + '…');
            output.append(await render(item, n, life.signal, false, ui.report));
          }
        }
        if (life.signal.aborted) return;
        ui.report('Открываем печать…');
        document.body.append(output);
        document.documentElement.classList.add('printing-handbook');
        window.print();
        ui.report('Задание подготовлено. Можно повторить печать.');
      } catch (e) {
        if (!life.signal.aborted) ui.report(e.message);
      } finally {
        output.remove();
        document.documentElement.classList.remove('printing-handbook');
        main.inert = false;
        for (const b of foot.querySelectorAll('button')) b.disabled = false;
        close.title = close.ariaLabel = 'Закрыть';
        ui.busy = false;
      }
    };
    box.addEventListener('close', () => {
      ui.cancel();
      life.abort();
      if (active === ui) active = null;
      box.remove();
    });
    box.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.code === 'KeyP') {
        e.preventDefault();
        e.stopPropagation();
        if (!ui.busy) foot.querySelector('.btn-primary:not(:disabled)')?.click();
      }
    });
    document.body.append(box);
    box.showModal();
    return ui;
  }

  const hasBasket = () => basketItems.length > 0;
  function updateBasket() {
    const trigger = document.querySelector('#hbPrintSet');
    if (trigger) {
      trigger.hidden = !hasBasket();
      trigger.querySelector('#hbPrintCount').textContent = String(basketItems.length);
    }
  }
  function basketLink() {
    const b = btn('Комплект · ' + basketItems.length, basket, 'Открыть комплект печати');
    b.id = 'printBasket';
    return b;
  }
  function add(items) {
    basketItems.push(...items);
    updateBasket();
    active?.box.close();
    toast('В комплекте печати позиций ' + basketItems.length);
  }
  function field(label, child) {
    const row = node('label');
    row.append(node('span', '', label), child);
    return row;
  }
  async function open(doc, opts = {}) {
    if (typeof doc === 'string') doc = state.docs.find(d => d.id === doc);
    if (!doc) return toast('Документ не найден', true);
    const ui = panel('Печать');
    if (!ui) return;
    const {aside, signal, foot} = ui;
    const name = node('h3', '', doc.name);
    aside.append(name, node('p', 'print-hint', 'Загрузка…'));
    try {
      const meta = await get(base(doc) + '/meta', signal);
      doc = meta.doc;
      if (!valid(doc)) throw Error('Дождитесь завершения индексации документа');
      name.textContent = doc.name;
      const grid = isGrid(doc), max = doc.pages;
      const page = Math.min(max, Math.max(1, Number(opts.sheet || opts.page) || 1));
      let hits = opts.pages && Array.from(opts.pages);
      if (!grid && !hits?.length && opts.query) {
        const result = await get(base(doc) + '/find?compact=1&q=' + encodeURIComponent(opts.query), signal);
        hits = result.hits.map(h => h.page);
      }
      const matched = [...new Set((hits || []).map(Number).filter(p => Number.isInteger(p) && p >= 1 && p <= max))].sort((a,b) => a-b);
      const tables = !grid && doc.tables ? (await data(doc, {}, signal)).tables : [];
      if (signal.aborted) return;
      const mode = node('select');
      const choice = (value, text) => mode.add(new Option(text, value));
      choice('all', grid && doc.kind !== 'txt' ? 'Все листы' : 'Весь документ');
      const input = node('input');
      input.id = 'printRange';
      input.placeholder = grid ? 'A1:D24' : '1–3, 5, 9–12';
      const rangeRow = field(grid ? 'Диапазон ячеек' : 'Номера страниц', input);
      const list = node('select');
      const listRow = field(grid ? 'Лист' : 'Таблица', list);
      if (grid && doc.kind !== 'txt') {
        choice('sheet', 'Один лист');
        choice('area', 'Диапазон ячеек');
        for (const s of meta.sheets) list.add(new Option(s.name, s.page));
        list.value = String(page);
        if (opts.sheet || opts.page) mode.value = 'sheet';
      } else if (!grid) {
        if (opts.page) choice('current', 'Страница ' + page);
        choice('range', 'Выбранные страницы');
        if (matched.length) choice('matches', 'Страницы с совпадениями (' + matched.length + ')');
        if (tables.length) {
          choice('table', 'Отдельная таблица');
          for (const t of tables) list.add(new Option((t.title || 'Таблица') + ' · стр. ' + t.page, t.id));
          const here = tables.find(t => t.page <= page && page <= (t.page_to || t.page));
          if (here) list.value = String(here.id);
        }
        if (opts.page) mode.value = 'current';
      }
      const hint = node('p', 'print-hint');
      aside.replaceChildren(name, field('Напечатать', mode), listRow, rangeRow, hint);
      if (doc.superseded_by || doc.term?.valid_state === 'expired') {
        aside.append(node('p', 'print-warning', 'Проверьте актуальность документа. Редакция заменена или срок действия истёк.'));
      }
      let item;
      const append = btn('В комплект', () => add([item]), 'Добавить в комплект печати');
      const print = btn('Печать…', () => ui.print([item]), null, 'btn btn-primary');
      if (hasBasket()) foot.append(basketLink());
      foot.append(append, print);
      function change() {
        const m = mode.value;
        listRow.hidden = !['table', 'sheet', 'area'].includes(m);
        rangeRow.hidden = !['range','area'].includes(m);
        try {
          item = {doc, title: mode.selectedOptions[0].textContent};
          if (m === 'range') item.pages = pagesFrom(input.value, max);
          if (m === 'current') item.pages = [page];
          if (m === 'matches') item.pages = matched;
          if (m === 'table') {
            item.table = +list.value;
            item.pages = [tables.find(t => t.id === item.table).page];
          }
          if (m === 'sheet' || m === 'area') item.pages = [+list.value];
          if (m === 'area') item.area = cellRange(input.value, meta.sheets[+list.value-1]);
          if (!listRow.hidden) item.title += ' · ' + list.selectedOptions[0].textContent;
          if (!rangeRow.hidden) item.title += ' · ' + input.value;
          hint.textContent = m === 'table' ? 'Печать распознанной таблицы с исправлениями. Сверьте её с оригиналом.' :
            doc.kind === 'txt' ? 'Печать текста из индекса.' :
            grid ? 'Печатаются значения ячеек без оформления. Пустые строки и столбцы пропускаются, широкие листы делятся на части.' :
            (doc.kind === 'pdf' ? 'Печать оригинальных страниц без подсветки и правок OCR.' : 'Печать страниц в представлении Handbook.');
          ui.report(m === 'table' ? 'Одна таблица' : (grid ? 'Листов ' : 'Страниц ') + countOf(item));
          append.disabled = print.disabled = false;
          ui.preview(item);
        } catch (e) {
          append.disabled = print.disabled = true;
          ui.report(e.message); ui.cancel();
        }
      }
      mode.onchange = list.onchange = input.oninput = change;
      change();
    } catch (e) {
      if (!signal.aborted) aside.lastElementChild.textContent = e.message;
    }
  }

  function collection(items, saved) {
    const ui = panel(saved ? 'Комплект печати' : 'Печать документов');
    if (!ui) return;
    const {aside, foot} = ui;
    ui.box.classList.add('print-collection');
    const list = node('div', 'print-items');
    const print = btn('Печать…', () => ui.print(items), null, 'btn btn-primary');
    const more = saved ? btn('Добавить ещё', () => ui.box.close()) : btn('В комплект', () => add(items));
    const editable = item => !item.table && !item.area && (!isGrid(item.doc) || isBook(item.doc));
    const hint = node('p', 'print-hint', 'Введите номера через запятую, например 1–3, 5. Оставьте поле пустым, чтобы напечатать всё.');
    aside.append(node('h3', '', 'Порядок печати'), hint, list);
    if (saved) aside.append(node('p', 'print-hint', 'Комплект хранится до перезагрузки вкладки.'));
    foot.append(more, print);
    // Key by position object, not document ID. A basket can contain the same file twice.
    const rows = new Map();
    const plural = new Intl.PluralRules('ru');
    let selected;

    function summary() {
      const invalid = items.findIndex(item => item.invalidRange);
      print.disabled = invalid !== -1;
      more.disabled = !saved && print.disabled;
      if (print.disabled) {
        ui.report('Проверьте номера в позиции ' + (invalid + 1));
        return;
      }
      const parts = [];
      function total(n, one, few, many) {
        if (n) parts.push(n + ' ' + {one, few, many}[plural.select(n)]);
      }
      let pages = 0, sheets = 0, tables = 0;
      for (const item of items) {
        if (item.table) tables++;
        else if (!isGrid(item.doc)) pages += countOf(item);
        else if (item.doc.kind !== 'txt') sheets += countOf(item);
      }
      if (saved) total(items.length, 'позиция', 'позиции', 'позиций');
      else total(items.length, 'файл', 'файла', 'файлов');
      total(pages, 'страница', 'страницы', 'страниц');
      total(sheets, 'лист', 'листа', 'листов');
      total(tables, 'таблица', 'таблицы', 'таблиц');
      ui.report(parts.join(' · '));
    }

    function select(item, refresh = false) {
      if (selected === item && !refresh) return;
      rows.get(selected)?.row.classList.remove('selected');
      selected = item;
      rows.get(item).row.classList.add('selected');
      if (item.invalidRange) ui.cancel('Исправьте диапазон для просмотра.');
      else ui.preview(item);
    }

    function order() {
      if (saved) updateBasket();
      if (!items.length) return ui.box.close();
      hint.hidden = !items.some(editable);
      items.forEach((item, i) => {
        const {number, up, down} = rows.get(item);
        number.textContent = i + 1;
        up.disabled = i === 0;
        down.disabled = i === items.length - 1;
      });
      summary();
    }

    function pageField(item, row, id) {
      const sheets = isGrid(item.doc);
      const label = sheets ? 'Листы' : 'Страницы';
      const input = node('input', 'print-pages');
      input.type = 'search';
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.placeholder = 'Все';
      input.value = item.invalidRange?.text ?? formatPages(item.pages || []);
      input.setAttribute('aria-label', label + ' · ' + item.doc.name);
      const count = node('span', 'print-picked');
      const error = node('p', 'print-error');
      error.id = 'print-error-' + id;
      input.setAttribute('aria-describedby', error.id);
      const fieldRow = node('div', 'print-selection');
      fieldRow.append(field(label, input), count);
      row.append(fieldRow, error);
      const updateField = () => {
        error.hidden = !item.invalidRange;
        error.textContent = item.invalidRange?.message || '';
        if (item.invalidRange) input.setAttribute('aria-invalid', 'true');
        else input.removeAttribute('aria-invalid');
        count.textContent = (item.invalidRange ? '—' : countOf(item)) + ' из ' + item.doc.pages;
      };
      input.onfocus = () => select(item);
      input.oninput = () => {
        try {
          // Incomplete or invalid edits never replace the last valid basket selection.
          item.pages = input.value.trim() ? pagesFrom(input.value, item.doc.pages, sheets) : null;
          delete item.invalidRange;
        } catch (e) {
          item.invalidRange = {text: input.value, message: e.message};
        }
        updateField();
        if (item.invalidRange) error.scrollIntoView({block: 'nearest'});
        summary();
        select(item, true);
      };
      updateField();
    }

    items.forEach((item, id) => {
      const row = node('div', 'print-item');
      const head = node('div', 'print-item-head');
      const number = node('span', 'print-number');
      const title = btn(item.doc.name, () => select(item), item.doc.name, 'print-choice');
      const move = shift => {
        const i = items.indexOf(item);
        const other = rows.get(items[i + shift]).row;
        if (shift < 0) other.before(row);
        else other.after(row);
        items.splice(i, 1);
        items.splice(i + shift, 0, item);
        order();
        select(item);
        title.focus({preventScroll: true});
        row.scrollIntoView({block: 'nearest'});
      };
      const up = btn('↑', () => move(-1), 'Переместить вверх', 'icon-btn');
      const down = btn('↓', () => move(1), 'Переместить вниз', 'icon-btn');
      const remove = btn('×', () => {
        const i = items.indexOf(item);
        items.splice(i, 1);
        row.remove();
        rows.delete(item);
        order();
        if (items.length && selected === item) select(items[i] || items[i-1]);
      }, 'Исключить из комплекта', 'icon-btn print-remove');
      head.append(number, title, up, down, remove);
      row.append(head);
      if (editable(item)) pageField(item, row, id);
      else row.append(node('div', 'print-fixed', item.title));
      rows.set(item, {row, number, up, down});
      list.append(row);
    });
    order();
    select(items[0]);
  }
  function batch(docs) {
    if (!docs.length) return;
    if (!docs.every(valid)) return toast('Для печати дождитесь обработки всех выбранных файлов', true);
    collection(docs.map(doc => ({doc, title: 'Весь документ'})), false);
  }
  function basket() {
    if (!hasBasket()) return toast('Выберите документ для печати');
    collection(basketItems, true);
  }
  function openCurrent() {
    if (active?.box.open) {
      active.foot.querySelector('.btn-primary:not(:disabled)')?.click();
      return;
    }
    const v = current();
    if (v?.doc) return open(v.doc, v.grid ? {sheet: v.grid.page} :
      {page: pageNumber?.() || Number(document.querySelector('#vPg')?.textContent.match(/\d+/)?.[0]) || 1,
       pages: v.hits.map(h => h.page), query: v.q});
  }
  function viewer(v) {
    const top = document.querySelector('#viewerHost .v-top');
    if (!top || current() !== v || top.querySelector('#vPrint')) return;
    const button = btn('Печать', openCurrent, 'Печать (Ctrl+P)');
    button.id = 'vPrint';
    top.insertBefore(button, top.lastElementChild);
  }
  updateBasket();
  return {open, batch, basket, hasBasket, viewer, current: openCurrent};
}
