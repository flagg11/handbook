/* Preview and quality are read-only. Only the user's selection is sent for moving. */
function openFiling({api, el, state, refresh, toast, moveDocDialog}) {
  const box = el('dialog', {class:'workbox filing', 'aria-label':'Автосортировка'});
  const header = el('header', {text:'Автосортировка'});
  const nav = el('nav', {'aria-label':'Разделы автосортировки'});
  const body = el('div', {class:'filing-body'});
  const footer = el('footer');
  const message = el('p', {class:'filing-message', role:'status'});
  const readOnly = state.cfg.read_only;
  const undoBar = document.getElementById('undoBar');
  let active, busy = false, request, dirty = false, picking = false, previewSelection;
  function restoreUndo() {
    if (undoBar.parentNode === box) {
      undoBar.inert = false;
      document.body.append(undoBar);
    }
  }
  // A native modal makes the rest of the page, including its Undo button, inert.
  box.addEventListener('undone', () => {
    if (active === 'preview' && !busy) show('preview', previewSelection);
  });
  function button(text, fn, cls='') {
    const b = el('button', {type:'button', text, class:cls});
    b.onclick = fn;
    return b;
  }
  function note(text) { return el('p', {class:'filing-note', text}); }
  function lock(value) {
    busy = value;
    for (const n of [nav, body, footer, header]) n.inert = value;
    if (undoBar.parentNode === box) undoBar.inert = value;
  }
  function canLeave() { return !busy && (!dirty || confirm('Закрыть без сохранения изменений правил?')); }
  header.append(button('Закрыть', () => { if (canLeave()) box.close(); }));
  box.oncancel = e => { if (!canLeave()) e.preventDefault(); };
  box.onclose = () => {
    if (picking) return;
    request?.abort();
    restoreUndo();
    box.remove();
  };
  const views = {preview:['Входящие', preview], rules:['Правила', rules], quality:['Проверка качества', quality]};
  for (const [key, [title]] of Object.entries(views)) {
    const b = button(title, () => { if (key !== active && canLeave()) show(key); });
    b.dataset.view = key;
    nav.append(b);
  }
  async function show(key, previous) {
    if (key !== 'preview') restoreUndo();
    dirty = false;
    active = key;
    for (const b of nav.children) {
      b.classList.toggle('chosen', b.dataset.view === key);
      b.setAttribute('aria-pressed', b.dataset.view === key);
    }
    request?.abort();
    request = new AbortController();
    const signal = request.signal;
    message.textContent = key === 'quality' ? 'Проверяем разложенные документы…' : 'Загружаем…';
    footer.replaceChildren();
    body.replaceChildren();
    body.scrollTop = 0;
    try {
      const result = await api('GET', '/api/autosort/' + key, undefined, signal);
      if (signal.aborted) return;
      message.textContent = '';
      views[key][1](result, previous);
    } catch (e) {
      if (signal.aborted) return;
      message.textContent = e.message;
      footer.append(button('Повторить', () => show(key, previous)));
    }
  }

  function preview({items, mode}, previous) {
    const selectable = !readOnly && mode !== 'suggest';
    const ready = items.filter(x => x.token);
    const selected = previewSelection = new Map();
    if (!items.length) {
      body.append(note('Во «Входящих» нет обработанных файлов. После индексации здесь появятся предложения.'));
      return;
    }
    const all = el('input', {type:'checkbox', 'aria-label':'Выбрать все предложенные переносы'});
    const summary = el('strong');
    const apply = button('Переместить выбранные', async () => {
      if (!selected.size || busy) return;
      lock(true);
      message.textContent = 'Проверяем и перемещаем выбранные файлы…';
      try {
        const r = await api('POST', '/api/autosort/inbox', {selected:Object.fromEntries(selected)});
        box.close();
        await refresh({quiet:true});
        toast('Перемещено ' + r.moved + ' · осталось во «Входящих» ' + r.left +
              (r.skipped ? ' · пропущено ' + r.skipped + '. Проверьте изменения файлов и папок.' : ''));
      } catch (e) { message.textContent = e.message; }
      finally { lock(false); }
    }, 'filing-primary');
    const update = () => {
      all.checked = selected.size > 0 && selected.size === ready.length;
      all.indeterminate = selected.size > 0 && selected.size < ready.length;
      summary.textContent = 'Выбрано ' + selected.size + ' из ' + ready.length;
      apply.disabled = !selected.size;
    };
    body.append(note('Файлов: ' + items.length + ' · с предложениями: ' + ready.length));
    if (readOnly) body.append(note('Библиотека открыта только для чтения.'));
    else if (!ready.length) body.append(note('Подходящие папки не найдены. Выберите папку вручную или добавьте правило.'));
    else if (mode === 'suggest') body.append(note('Включены только подсказки. Выберите папку для каждого файла вручную.'));
    else body.append(note('Проверьте пути. После подтверждения выбранные оригиналы переместятся в указанные папки.'));
    if (selectable && ready.length) {
      const label = el('label', {class:'filing-all'});
      label.append(all, ' Выбрать все предложенные переносы');
      body.append(label);
      footer.append(summary, apply);
    }
    const list = el('div', {class:'filing-list'});
    all.onchange = () => {
      for (const input of list.querySelectorAll('input')) {
        input.checked = all.checked;
        input.checked ? selected.set(input.value, input.dataset.token) : selected.delete(input.value);
      }
      update();
    };
    for (const row of items) {
      const item = el('div', {class:'filing-item'});
      if (row.token && selectable) {
        const check = el('input', {type:'checkbox', value:row.id, 'aria-label':row.name});
        check.dataset.token = row.token;
        // A refreshed preview may propose a different destination for the same file.
        check.checked = !previous || previous.get(row.id) === row.token;
        if (check.checked) selected.set(row.id, row.token);
        check.onchange = () => { check.checked ? selected.set(row.id, row.token) : selected.delete(row.id); update(); };
        item.append(check);
      }
      const info = el('div', {class:'filing-info'});
      info.append(el('strong', {text:row.name}), el('div', {class:row.path ? 'filing-path' : 'filing-warn',
        text:row.path ? '→ ' + row.path : 'Останется во «Входящих»'}), note(row.reason));
      item.append(info);
      if (!readOnly) item.append(button('Выбрать папку', async e => {
        const trigger = e.currentTarget, scroll = body.scrollTop;
        const doc = state.docs.find(d => d.id === row.id);
        if (doc?.folder === 'inbox') {
          // The library picker lives outside the native dialog's modal layer.
          picking = true;
          const closed = new Promise(resolve => box.addEventListener('close', resolve, {once:true}));
          box.close();
          await closed;
          try { await moveDocDialog(doc); }
          finally {
            picking = false;
            box.showModal();
            trigger.focus({preventScroll:true});
            body.scrollTop = scroll;
          }
          if (state.docs.some(d => d.id === row.id && d.folder === 'inbox')) return;
          if (!undoBar.hidden) box.insertBefore(undoBar,footer);
        }
        await show('preview', selected);
        if (active === 'preview') {
          nav.querySelector('[data-view=preview]').focus({preventScroll:true});
          body.scrollTop = scroll;
        }
      }));
      list.append(item);
    }
    body.append(list);
    update();
  }

  function rules({rules, targets, formats}) {
    body.append(note('Все заполненные условия правила должны совпасть. Если правила укажут на разные папки, файл останется во «Входящих».'));
    const list = el('div');
    body.append(list);
    const save = button('Сохранить правила', async () => {
      const rules = Array.from(list.children, section => {
        const values = {};
        for (const input of section.querySelectorAll('[name]')) {
          values[input.name] = input.type === 'checkbox' ? input.checked : input.value.trim();
        }
        return values;
      });
      lock(true);
      try {
        await api('PUT', '/api/autosort/rules', {rules});
        dirty = false;
        save.disabled = true;
        message.textContent = 'Правила сохранены. Откройте «Входящие», чтобы проверить результат.';
      } catch (e) { message.textContent = e.message; }
      finally { lock(false); }
    }, 'filing-primary');
    save.disabled = true;
    const change = () => { dirty = true; save.disabled = false; message.textContent = ''; };
    list.oninput = change;
    function add(rule) {
      const section = el('section');
      const enabled = el('input', {name:'enabled', type:'checkbox'});
      enabled.checked = rule.enabled !== false;
      const title = el('label');
      title.append(enabled, ' Правило включено');
      const controls = el('div', {class:'filing-controls'});
      controls.append(title);
      if (!readOnly) controls.append(button('Удалить', () => { section.remove(); change(); }));
      section.append(controls);
      const grid = el('div', {class:'filing-grid'});
      function field(name, title, options) {
        const label = el('label', {text:title});
        const input = options ? el('select', {name}) : el('input', {name, maxlength:200});
        if (options) for (const [key, text] of options) input.append(el('option', {value:key, text}));
        input.value = rule[name] || '';
        label.append(input);
        grid.append(label);
      }
      field('prefix', 'Имя начинается с');
      field('contains', 'Имя содержит');
      field('text', 'Текст содержит');
      field('sheet', 'Название листа содержит');
      field('format', 'Формат', [['', 'Любой'], ...formats.map(x => [x, x.toUpperCase()])]);
      field('folder', 'Куда переместить', [['', 'Выберите папку'], ...targets.map(x => [x.id, x.path])]);
      section.append(grid);
      if (rule.folder && !targets.some(x => x.id === rule.folder)) {
        section.append(note('Папка недоступна. Выберите другую папку или удалите правило.'));
      }
      if (readOnly) for (const n of section.querySelectorAll('input,select')) n.disabled = true;
      list.append(section);
      return section;
    }
    rules.forEach(add);
    if (readOnly) {
      if (!rules.length) body.append(note('Пользовательских правил пока нет.'));
    } else {
      footer.append(button('Добавить правило', () => {
        const blank = Array.from(list.children).find(s =>
          Array.from(s.querySelectorAll('.filing-grid [name]')).every(n => !n.value.trim()));
        const section = blank || add({});
        if (!blank) change();
        section.querySelector('[name=prefix]').focus();
        section.scrollIntoView({block:'nearest'});
      }), save);
      if (!rules.length) add({});
    }
  }

  function quality({eligible, tested, totals, trials}) {
    body.append(note('Временно исключаем проверяемый документ, его копии и связанные редакции из примеров. Файлы и индекс остаются на месте.'));
    if (!tested) {
      body.append(note('Пока нет примеров. Подойдут обработанные файлы, разложенные вручную или уже лежавшие в папках.'));
      return;
    }
    const names = {wrong:'Другая папка', left:'Во «Входящих»', parent:'Общий раздел', exact:'Точно'};
    body.append(el('h4', {text:'Проверено ' + tested + ' из ' + eligible + ' файлов'}));
    const filters = el('div', {class:'filing-filters'});
    const list = el('div');
    function filter(key) {
      for (const b of filters.children) b.classList.toggle('chosen', b.dataset.key === key);
      list.replaceChildren();
      for (const t of trials.filter(t => t.outcome === key)) {
        const item = el('section');
        item.append(el('strong', {text:t.name}), note('Сейчас · ' + t.expected),
          el('div', {class:key === 'wrong' ? 'filing-warn' : 'filing-path', text:'Прогноз · ' + (t.predicted || 'Входящие')}),
          note(t.reason));
        list.append(item);
      }
    }
    for (const key of ['exact', 'parent', 'left', 'wrong']) {
      const b = button(names[key] + ' · ' + totals[key], () => filter(key));
      b.dataset.key = key;
      b.disabled = !totals[key];
      filters.append(b);
    }
    body.append(filters, list);
    filter(Object.keys(names).find(key => totals[key]));
  }
  box.append(header, nav, message, body, footer);
  document.body.append(box);
  box.showModal();
  show('preview');
}
