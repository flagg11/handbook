/* Global technical search. The server owns the unit vocabulary, parsing and matching.
   The ordinary search path only changes when the user explicitly chooses a mode. */
function createTechSearch({$, el, api, focusSearch, plural}) {
  const input = $('#searchInput'), results = $('#searchResults'), tags = $('#techTags');
  const examples = $('#techExamples');
  const open = $('#techOpen'), form = $('#techEditor'), error = $('.tech-error', form);
  const kind = $('#techKind'), op = $('#techOp'), val = $('#techValue');
  const second = $('#techSecond'), unit = $('#techUnit'), apply = $('button', form);
  let quantities, query = '', mode = '', category = '', plan = null;
  const button = (text, fn, cls = 'sr-fix-btn') => {
    const b = el('button', {text, type: 'button', class: cls});
    b.onclick = fn;
    return b;
  };
  for (const q of ['380 В 16 А', '10–20 А', '450 кПа', '220 В ±10%']) {
    examples.append(button(q, () => change(q, '1')));
  }
  function closeEditor() {
    form.hidden = true;
    examples.hidden = !plan || mode === '0';
    open.setAttribute('aria-expanded', 'false');
  }
  function reset(q = '') {
    query = q; plan = null; mode = ''; category = '';
    tags.replaceChildren(); tags.hidden = true;
    examples.hidden = form.hidden;
    open.classList.remove('tech-on');
  }
  function change(q, nextMode = '', nextCategory = '') {
    closeEditor();
    if (q !== query) reset(q);
    input.value = q;
    query = q.trim(); mode = nextMode; category = nextCategory;
    focusSearch();
  }
  function params(q) {
    if (q !== query) reset(q);
    return (mode ? '&tech=' + mode : '') + (category ? '&' + category + '=1' : '');
  }
  // Python indexes Unicode code points, JS string offsets count UTF-16 code units.
  function without(c) {
    const chars = Array.from(query);
    return [chars.slice(0, c.start).join('').trimEnd(), chars.slice(c.end).join('').trimStart()]
      .filter(Boolean).join(' ');
  }
  function fields() {
    const range = op.value === 'range', two = range || op.value.startsWith('±');
    $('#techValueLabel').textContent = range ? 'От' : 'Значение';
    $('#techSecondLabel').textContent = range ? 'До' : op.value === '±%' ? 'Допуск, %' : 'Допуск';
    second.parentElement.hidden = !two;
    second.required = two;
    form.classList.toggle('tech-two', two);
  }
  const existing = () => plan?.conditions.find(c => c.key === kind.value);
  function populate() {
    const quantity = quantities.find(it => it.key === kind.value);
    unit.replaceChildren(...quantity.units.map(u => new Option(u, u)));
    const c = existing();
    op.value = c?.percent ? '±%' : (c?.op || '=');
    val.value = c?.value ?? ''; second.value = c?.second ?? '';
    if (c && quantity.units.includes(c.unit)) unit.value = c.unit;
    apply.textContent = c ? 'Изменить' : 'Добавить';
    error.hidden = true;
    fields();
  }
  open.onclick = async () => {
    if (!form.hidden) { closeEditor(); focusSearch(); return; }
    if (results.hidden) focusSearch();
    results.hidden = form.hidden = examples.hidden = false;
    results.scrollTop = 0;
    open.setAttribute('aria-expanded', 'true');
    apply.disabled = true;
    try {
      if (!quantities) {
        const data = await api('GET', '/api/tech/units');
        quantities = data.quantities;
        kind.replaceChildren(...quantities.map(it => new Option(it.name, it.key)));
      }
      if (form.hidden) return;
      kind.value = (quantities.find(it => !plan?.conditions.some(c => c.key === it.key)) || quantities[0]).key;
      populate(); apply.disabled = false;
      kind.focus({preventScroll: true});
    } catch (e) {
      error.textContent = e.message; error.hidden = false;
    }
  };
  kind.onchange = populate;
  op.onchange = fields;
  form.oninput = () => { error.hidden = true; };
  form.onsubmit = e => {
    e.preventDefault();
    if (apply.disabled) return;
    const a = val.value.trim().replace('−', '-'), b = second.value.trim().replace('−', '-');
    const number = /^[-+]?\d+(?:[.,]\d+)?$/;
    const numeric = s => Number(s.replace(',', '.'));
    let problem;
    if (!number.test(a) || (second.required && !number.test(b))) problem = 'Укажите число, например 7,5.';
    else if (op.value === 'range' && numeric(a) > numeric(b)) problem = 'Начало диапазона больше конца.';
    else if (op.value.startsWith('±') && numeric(b) < 0) problem = 'Допуск должен быть неотрицательным.';
    if (problem) { error.textContent = problem; error.hidden = false; return; }
    const quantity = quantities.find(it => it.key === kind.value);
    const sign = {'=':'', '>=':'≥', '<=':'≤', '>':'>', '<':'<'}[op.value] || '';
    let expr = sign + a + (op.value === 'range' ? '–' + b : '') + ' ' + unit.value;
    if (op.value.startsWith('±')) expr += ' ±' + b + (op.value === '±%' ? '%' : '');
    if (quantity.prefix) expr = quantity.prefix + ' ' + expr;
    const c = existing();
    const q = ((c ? without(c) : input.value.trim()) + ' ' + expr).trim();
    if (q.length > 500) { error.textContent = 'Сократите запрос до 500 символов.'; error.hidden = false; return; }
    change(q, '1');
  };
  form.onkeydown = e => {
    if (e.key === 'Escape') { e.preventDefault(); closeEditor(); focusSearch(); }
  };
  function renderTags(data) {
    tags.replaceChildren();
    const tech = data.tech;
    examples.hidden = !tech && form.hidden;
    if (tech) plan = tech;
    open.classList.toggle('tech-on', !!tech);
    if (tech) {
      for (const c of tech.conditions) {
        const chip = button(c.label, () => change(without(c), tech.conditions.length > 1 ? '1' : ''), 'tech-tag');
        chip.append(el('span', {'aria-hidden':'true', text:'×'}));
        chip.setAttribute('aria-label', 'Убрать условие «' + c.label + '»');
        tags.append(chip);
      }
      tags.append(button('Искать как текст', () => change(query, '0')));
    } else if (mode === '0') {
      tags.append(el('span', {class:'tech-note', text:'Обычный поиск без пересчёта единиц'}),
        button('По параметрам', () => change(query, '1')));
    } else plan = null;
    tags.hidden = !tags.childElementCount;
  }
  function header(box, {tech, total, results}) {
    const summary = el('div', {class:'tech-summary', 'aria-live':'polite'});
    const groups = [
      ['', 'Все условия', tech.full_total],
      ['partial', 'Частичные', tech.partial_total],
      ['mentions', 'Упоминания', tech.mention_total],
    ];
    if (!category && !tech.partial_total && !tech.mention_total) {
      summary.append(el('strong', {text:total + ' ' + plural(total, 'совпадение', 'совпадения', 'совпадений')}));
      if (tech.conditions.length > 1 && total) summary.append(el('span', {class:'tech-note', text:'Все параметры одной модели'}));
    } else {
      for (const [key, name, n] of groups) {
        if (key && !n && category !== key) continue;
        const b = button(name + ' · ' + (n || 0), () => change(query, '1', key), 'tech-group');
        b.setAttribute('aria-pressed', String(category === key));
        summary.append(b);
      }
    }
    box.append(summary);
    if (total > results.length) {
      box.append(el('div', {class:'tech-message', text:'Показано ' + results.length + ' из ' + total + '. Уточните запрос, чтобы сузить список.'}));
    }
    if (category === 'mentions') {
      box.append(el('div', {class:'tech-message', text:tech.conditions.length === 1
        ? 'В документе указана граница допустимого значения.'
        : 'Связь всех параметров с одной моделью не подтверждена.'}));
    }
  }
  function empty(box) {
    const row = el('div', {class:'sr-empty', text:category ? 'Совпадений в этой группе нет.' : 'Нет позиций со всеми параметрами.'});
    if (!category && plan.partial_total) row.append(button('Показать частичные совпадения', () => change(query, '1', 'partial')));
    box.append(row);
  }
  function failure(box, message) {
    tags.replaceChildren(); tags.hidden = true;
    const row = el('div', {class:'sr-empty', text:message});
    if (/\d/.test(query) && mode !== '0') row.append(button('Искать как текст', () => change(query, '0')));
    box.replaceChildren(row);
  }
  function evidence(m) {
    const part = el('span', {text:m.name + ' '});
    part.append(el('mark', {text:m.raw}));
    if (m.detail) part.append(' ' + m.detail);
    return part;
  }
  function reference(m) {
    const coord = m.address ? 'Лист ' + m.page + ' · ' + m.address
      : 'Стр. ' + m.page + (m.col ? ' · строка ' + m.row : '');
    const item = el('button', {type:'button', class:'sr-item tech-ref'});
    item.append(evidence(m), el('span', {text:coord}));
    return item;
  }
  function location(r, selected) {
    if (!selected) return {chunk:r.chunk_id, page:r.page, row:r.row, col:r.col, table_row:r.table_row, matches:r.matches};
    return {chunk:selected.chunk_id || r.chunk_id, page:selected.page, col:selected.col, matches:[selected],
      row:selected.address ? selected.row : null, table_row:!selected.address && selected.col ? selected.row : null};
  }
  function hit(b, r, badges) {
    const labels = {
      exact:'Точное совпадение', converted:'После пересчёта единиц', range:'В диапазоне',
      tolerance:'В допуске', condition:'По условию', partial:'Совпало ' + r.matched + ' из ' + r.required,
      mention:'Упоминание',
    };
    const title = el('div', {class:'sr-top'});
    const model = r.relation === 'mention' ? '' : r.model;
    title.append(el('span', {class:'sr-doc', text:model || r.doc_name}),
      el('span', {class:'tech-match ' + (['partial','mention'].includes(r.relation) ? 'tech-warn' : ''),
        text:labels[r.relation] || 'По условию'}));
    b.classList.add('tech-hit');
    b.title = [r.folder_path, r.doc_name].filter(Boolean).join(' · ');
    if (r.relation === 'mention' && r.matches.length > 1) {
      // Separate source buttons also remain reachable with the search field's arrow keys.
      b.replaceChildren(title, el('div', {class:'sr-meta'}, badges.join('')));
      return r.matches.map(reference);
    }
    const values = el('div', {class:'tech-values'});
    for (const m of r.matches) values.append(evidence(m));
    for (const m of r.related || []) values.append(el('span', {text:m.name + ' ' + m.raw}));
    const place = [model && r.doc_name, r.chunk_kind === 'grid' ? 'Лист «' + r.title + '»' : 'Стр. ' + r.page,
      r.address || (r.section && 'п. ' + r.section), r.table_row && 'строка ' + r.table_row].filter(Boolean).join(' · ');
    const source = el('div', {class:'sr-meta'}, badges.join(''));
    source.prepend(el('span', {text:place}));
    b.replaceChildren(title, values, source);
    if (r.snippet && (r.chunk_kind === 'text' || !model)) {
      b.append(el('div', {class:'sr-snip'}, r.snippet));
    }
    return [];
  }
  // Use only source values, never a converted query or the page's first numeric hit.
  function markBlock(body, chunk, seg, matches) {
    const here = matches.filter(m => m.chunk_id === chunk.id && m.page === (seg?.page || chunk.page));
    if (!here.length) return;
    if (chunk.kind === 'table') {
      for (const m of here) {
        const row = body.querySelector('tr[data-source-row="' + m.row + '"]');
        row?.classList.add('tech-row');
        row?.querySelector('[data-col="' + (m.col - 1) + '"]')?.classList.add('tech-cell');
      }
      return;
    }
    const source = [...new Set(here.map(m => m.text || m.raw).filter(Boolean))];
    if (!source.length) return;
    const pattern = source.sort((a,b) => b.length-a.length)
      .map(s => String(s).replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+')).join('|');
    const re = new RegExp('(?<![\\d.,])(?:' + pattern + ')(?!\\d)', 'gu');
    // The viewer joins wrapped lines. Match the occurrence on the indexed source
    // line, even when two different models have the same rating in one paragraph.
    const start = seg?.r0 || 0;
    const lines = chunk.text.split('\n').filter(s => s.trim()).slice(start, seg?.r1);
    const wanted = new Set(here.map(m => m.row));
    const occurrences = [];
    lines.forEach((s,i) => {
      for (const _ of s.matchAll(re)) occurrences.push(wanted.has(start + i + 1));
    });
    let occurrence = 0;
    for (const p of body.querySelectorAll('.ln')) {
      for (const n of [...p.childNodes]) {
        if (n.nodeType !== Node.TEXT_NODE) continue;
        const parts = [];
        let last = 0;
        for (const m of n.data.matchAll(re)) {
          if (!occurrences[occurrence++]) continue;
          parts.push(n.data.slice(last, m.index), el('mark', {text:m[0]}));
          last = m.index + m[0].length;
        }
        if (parts.length) n.replaceWith(...parts, n.data.slice(last));
      }
    }
  }
  return {params, reset, closeEditor, renderTags, header, empty, failure, hit, location, markBlock};
}
