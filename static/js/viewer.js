'use strict';
/* Панели документа и быстрый просмотр без открытия вкладки. */
function createViewer({ $, el, store, api, toast, open, current, curPage, resize, renderBoxes, note }) {
  const steps = [50, 67, 75, 90, 100, 110, 125, 150, 175, 200, 250, 300];
  const splitKey = 'hb-reader-split', flowKey = 'hb-reader-flow';
  const clamp = n => Math.max(20, Math.min(80, Math.round(n)));
  const button = (label, title, click, id) => {
    const b = el('button', {type:'button', title, 'aria-label':title, text:label});
    if (id) b.id = id;
    b.onclick = click;
    return b;
  };
  const icon = path => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    for (const [name, value] of Object.entries({width:17,height:17,viewBox:'0 0 24 24',
      fill:'none',stroke:'currentColor','stroke-width':1.8,'stroke-linecap':'round',
      'stroke-linejoin':'round','aria-hidden':'true'})) svg.setAttribute(name, value);
    const p = document.createElementNS(svg.namespaceURI, 'path');
    p.setAttribute('d',path); svg.append(p);
    return svg;
  };

  function isFull() { return document.body.classList.contains('hb-reader-full'); }
  function setFull(active) {
    document.body.classList.toggle('hb-reader-full', active);
    const b = $('#vFull');
    if (!b) return;
    b.title = active ? 'Выйти из полноэкранного режима' : 'На весь экран';
    b.setAttribute('aria-label', b.title);
    b.setAttribute('aria-pressed', String(active));
    b.replaceChildren(icon(active ? 'M4 9h5V4 M15 4v5h5 M20 15h-5v5 M9 20v-5H4'
      : 'M9 4H4v5 M15 4h5v5 M20 15v5h-5 M9 20H4v-5'));
  }
  function fullscreen() {
    const v = current();
    if (!v?.view) return;
    if (isFull()) {
      setFull(false);
      if (v.view.ownsFull && document.fullscreenElement) document.exitFullscreen().catch(() => {});
    } else {
      setFull(true);
      if (!document.fullscreenElement && document.documentElement.requestFullscreen) {
        v.view.ownsFull = true;
        // В окружении без разрешения на Fullscreen API всё равно скрываем панель вкладок.
        document.documentElement.requestFullscreen().then(() => {
          if ((v !== current() || !isFull()) && document.fullscreenElement) document.exitFullscreen().catch(() => {});
        }).catch(() => { v.view.ownsFull = false; });
      }
    }
  }
  function zoom(direction, pointer) {
    const v = current();
    if (!v?.view) return;
    const level = v.view.level;
    const next = direction ? Math.max(0, Math.min(steps.length - 1, level + Math.sign(direction))) : steps.indexOf(100);
    if (level === next) return;
    const change = () => {
      v.view.level = next;
      v.view.root.style.setProperty('--reader-zoom', steps[next] / 100);
      $('#vZoomReset').textContent = steps[next] + '%';
      $('#vZoomIn').disabled = next === steps.length - 1;
      $('#vZoomOut').disabled = next === 0;
    };
    if (v.grid) {
      change();
      $('.gridView td.chosen')?.scrollIntoView({block:'nearest',inline:'nearest'});
    } else resize(change, pointer);
  }

  // Поворот относится к текущей странице на экране. Сохраняем координаты выделения.
  function box(n, [x, y, X, Y]) {
    switch (current().view.turns.get(n)) {
      case 1: return [1-Y, x, 1-y, X];
      case 2: return [1-X, 1-Y, 1-x, 1-y];
      case 3: return [y, 1-X, Y, 1-x];
      default: return [x,y,X,Y];
    }
  }
  function rotate() {
    const v = current();
    if (!v?.view || v.grid || v.view.mode === 'text') return;
    const n = curPage(), pg = v.pages[n - 1];
    const [w, h] = v.sizes[n - 1] || [595,842];
    const turns = ((v.view.turns.get(n) || 0) + 1) % 4;
    resize(() => {
      v.view.turns.set(n, turns);
      pg.style.aspectRatio = turns % 2 ? h + ' / ' + w : w + ' / ' + h;
      pg.style.setProperty('--reader-rotation', turns * 90 + 'deg');
      pg.style.setProperty('--reader-ratio', turns % 2 ? w / h : 1);
      renderBoxes();
    });
  }

  function addDivider(body, view) {
    const handle = el('div',{class:'viewer-divider',role:'separator',tabindex:'0',
      'aria-label':'Размер панелей','aria-valuemin':20,'aria-valuemax':80,
      title:'Перетащите границу или используйте стрелки. Двойной щелчок делит окно поровну'});
    body.append(handle);
    function vertical() { return body.clientWidth > 760; }
    let split = clamp(Number(store.get(splitKey, 50)) || 50);
    function draw() {
      body.style.setProperty('--reader-split', split + '%');
      handle.setAttribute('aria-valuenow',split);
      handle.setAttribute('aria-orientation',vertical()?'vertical':'horizontal');
    }
    draw();
    const ro = new ResizeObserver(draw);
    ro.observe(body);
    view.signal.addEventListener('abort', () => ro.disconnect(), {once:true});
    function commit(value) {
      split = clamp(value);
      store.set(splitKey, split);
      resize(draw);
    }
    handle.addEventListener('keydown', e => {
      const add = {ArrowLeft:-2,ArrowRight:2,ArrowUp:-2,ArrowDown:2}[e.key];
      if (!add && e.key !== 'Home' && e.key !== 'End') return;
      e.preventDefault(); commit(add ? split + add : e.key === 'Home' ? 20 : 80);
    });
    handle.ondblclick = () => commit(50);
    // Показываем линию во время перетаскивания. Перевёрстка 1000 листов выполняется один раз.
    let drag;
    handle.onpointerdown = e => {
      if (e.button !== 0 || !e.isPrimary) return;
      handle.setPointerCapture(e.pointerId);
      drag = {id:e.pointerId, rect:body.getBoundingClientRect(), vertical:vertical(), value:split};
      handle.classList.add('dragging');
    };
    handle.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      const r = drag.rect;
      drag.value = clamp(100 * (drag.vertical ? (e.clientX-r.left)/r.width : (e.clientY-r.top)/r.height));
      handle.style.setProperty('--reader-guide',drag.value+'%');
    };
    handle.onpointerup = e => {
      if (drag?.id !== e.pointerId) return;
      commit(drag.value);
      handle.releasePointerCapture(e.pointerId);
    };
    handle.onlostpointercapture = () => {
      drag = null;
      handle.classList.remove('dragging');
      handle.style.removeProperty('--reader-guide');
    };
  }

  function documentActions(top, signal) {
    const close = $('#vClose', top);
    const word = $('#vWord', top);
    const original = $('a:not(#vWord)', top);
    const sub = $('.v-sub', top);
    const editions = $('#vEds', top);
    const terms = $('#vTerms', top), reparse = $('#vReparse', top);
    const end = el('div', {class:'viewer-end'});
    let opened;

    function dismiss(restore = false) {
      if (!opened) return;
      const {list, trigger} = opened;
      opened = null;
      list.hidden = true;
      trigger.setAttribute('aria-expanded', 'false');
      if (restore) trigger.focus({preventScroll:true});
    }

    function menu(id, label, items) {
      const wrap = el('div', {class:'viewer-menu'});
      const trigger = button(label, label, () => opened?.wrap === wrap ? dismiss(true) : show(0), id);
      trigger.className = 'btn btn-ghost btn-sm';
      trigger.setAttribute('aria-expanded', 'false');
      trigger.setAttribute('aria-controls', id + 'List');
      trigger.append(icon('M6 9l6 6 6-6'));
      const list = el('div', {class:'viewer-list', id:id + 'List', role:'group', 'aria-labelledby':id});
      list.hidden = true;
      list.append(...items.filter(Boolean));
      wrap.append(trigger, list);
      function visible() {
        return [...list.children].filter(item => !item.disabled && item.getClientRects().length);
      }
      function show(index) {
        dismiss();
        opened = {wrap, trigger, list};
        trigger.setAttribute('aria-expanded', 'true');
        list.hidden = false;
        visible().at(index)?.focus();
      }
      wrap.onkeydown = e => {
        const up = e.key === 'ArrowUp', down = e.key === 'ArrowDown';
        if (!up && !down && !(opened?.wrap === wrap && ['Home','End'].includes(e.key))) return;
        e.preventDefault();
        if (e.target === trigger) return show(up ? -1 : 0);
        const choices = visible(), i = choices.indexOf(e.target);
        const next = up ? (i-1+choices.length)%choices.length : down ? (i+1)%choices.length : e.key === 'End' ? -1 : 0;
        choices.at(next)?.focus();
      };
      // Возвращаем фокус до того, как обработчик кнопки откроет свой диалог.
      list.addEventListener('click', e => {
        if (e.target.closest('button,a')) dismiss(true);
      }, true);
      return wrap;
    }

    // Переносим сами элементы с их обработчиками, адресами и режимом скачивания.
    sub.title = sub.textContent;
    word.textContent = 'Распознанный текст в Word';
    terms.textContent = 'Сроки и пересмотр';
    reparse.textContent = 'Распознать заново';
    top.classList.add('viewer-document');
    top.append(menu('vDownload', 'Скачать', [original, word]), end);
    // printDesk добавляет «Печать» непосредственно перед последней группой.
    end.append(menu('vMore', 'Ещё', [editions, terms, reparse]), close);
    end.classList.toggle('has-editions', !!editions);
    const outside = e => { if (opened && !opened.wrap.contains(e.target)) dismiss(); };
    document.addEventListener('pointerdown', outside, {capture:true,signal});
    document.addEventListener('focusin', outside, {capture:true,signal});
    document.addEventListener('fullscreenchange', () => dismiss(), {signal});
    // Обработчик Escape просмотрщика зарегистрирован на document в фазе захвата.
    window.addEventListener('keydown', e => {
      if (e.key !== 'Escape' || !opened) return;
      dismiss(true);
      e.preventDefault();
      e.stopPropagation();
    }, {capture:true,signal});
  }

  function attach(v) {
    const root = $('#viewerHost .viewer'), body = $('.v-body',root);
    const signal = v.abort.signal;
    const view = v.view = {root,signal,level:steps.indexOf(100),turns:new Map(),
      mode:'both',flow:store.get(flowKey,matchMedia('(max-width:760px)').matches)===true};
    const bar = el('div',{class:'viewer-bar',role:'group','aria-label':'Отображение документа'});
    $('.v-top',root).after(bar);
    const smaller = button('−','Уменьшить',()=>zoom(-1),'vZoomOut');
    const larger = button('+','Увеличить',()=>zoom(1),'vZoomIn');
    const reset = button('100%','Сбросить масштаб',()=>zoom(0),'vZoomReset');
    const z = el('div',{class:'viewer-group'});
    z.append(smaller,reset,larger);
    const turn = button('','Повернуть текущую страницу на 90° по часовой стрелке только на экране',rotate,'vRotate');
    turn.append(icon('M4 11a8 8 0 1 0 2-5 M4 3v6h6'));
    if (body) {
      documentActions($('.v-top',root), signal);
      const modes=el('div',{class:'viewer-group'});
      const flow=button('Адаптивный текст','Переносить текст по ширине панели',()=>{
        resize(()=>{view.flow = !view.flow; store.set(flowKey,view.flow); paint();});
      },'vFlow');
      function paint() {
        body.dataset.pane = view.mode;
        body.classList.toggle('viewer-flow',view.flow);
        $('.v-parse',body).inert = view.mode === 'source';
        $('.v-pagepane',body).inert = view.mode === 'text';
        for (const b of modes.children) b.setAttribute('aria-pressed', String(b.dataset.mode===view.mode));
        flow.setAttribute('aria-pressed',String(view.flow));
        flow.title = view.flow ? 'Восстановить разметку листа' : 'Переносить текст по ширине панели';
        flow.disabled = view.mode === 'source';
        turn.disabled = view.mode === 'text';
      }
      for (const [mode,label,title] of [['text','Текст','Только распознанный текст'],['both','Рядом','Текст и оригинал рядом'],['source','Оригинал','Только оригинал']]) {
        const b = button(label,title,()=>{
          if (mode === 'source' && v.editing) return toast('Сначала завершите правку текста');
          resize(()=>{view.mode=mode;paint();});
        });
        b.dataset.mode = mode;
        modes.append(b);
      }
      paint();
      addDivider(body,view);
      bar.append(modes,flow);
    }
    const full=button('','На весь экран',fullscreen,'vFull');
    const memo=button('Заметка','Личная заметка к документу',()=>note(v.doc),'vNote');
    memo.prepend(icon('M4 4h16v11l-5 5H4z M15 20v-5h5 M8 9h8 M8 13h4'));
    bar.append(z);
    if (body) bar.append(turn);
    bar.append(memo,full);
    setFull(false);
    root.addEventListener('wheel',e=>{
      if (!(e.ctrlKey||e.metaKey) || !e.deltaY) return;
      e.preventDefault();
      zoom(e.deltaY>0?-1:1,e.target.closest('.v-scroll')?e:null);
    },{passive:false,signal});
    window.addEventListener('beforeunload',e=>{
      if (v.editing) {e.preventDefault();e.returnValue=true;}
    },{signal});
    document.addEventListener('fullscreenchange',()=>{
      if (!document.fullscreenElement && view.ownsFull) {view.ownsFull=false;setFull(false);}
    },{signal});
    signal.addEventListener('abort',()=>{
      if (isFull()) fullscreen();
    },{once:true});
  }

  async function quick(doc) {
    if (!doc?.id || current() || $('dialog[open]')) return;
    if (doc.status !== 'indexed') return toast('Предпросмотр появится после обработки документа');
    const modal = el('dialog',{class:'viewer-quick','aria-label':'Быстрый просмотр'});
    const head = el('header'), foot = el('footer'), body = el('div',{class:'viewer-paper',text:'Загружаю…'});
    const count=el('span',{'aria-live':'polite'});
    const prev=button('←','Назад',()=>move(-1)), next=button('→','Далее',()=>move(1));
    const id=encodeURIComponent(doc.id), grid=doc.grid;
    let page=1, total=Math.max(1,doc.pages||1), pending;
    function show() {
      modal.close();
      open(doc.id,{page});
    }
    const openButton=button('Открыть','Открыть документ',show);
    openButton.classList.add('btn','btn-primary');
    const close=button('×','Закрыть быстрый просмотр',()=>modal.close());
    head.append(el('b',{text:doc.name}), close);
    foot.append(prev,count,next,openButton);
    modal.append(head,body,foot);
    modal.onclose=()=>{pending?.abort();modal.remove();};
    modal.onkeydown=e=>{
      if (e.code==='Space') {e.preventDefault();if(!e.repeat)modal.close();}
      if (e.key==='ArrowLeft'||e.key==='ArrowRight') {e.preventDefault();move(e.key==='ArrowLeft'?-1:1);}
    };
    modal.onclick=e=>{if(e.target===modal)modal.close();};
    document.body.append(modal);
    modal.showModal();
    openButton.focus();
    async function move(delta) {
      if (!modal.open) return;
      page=Math.max(1,Math.min(total,page+delta));
      pending?.abort();
      const ctrl=pending=new AbortController();
      prev.disabled=page===1; next.disabled=page===total;
      count.textContent=(grid?'Лист ':'Страница ')+page+' / '+total;
      body.replaceChildren();
      body.scrollTop=body.scrollLeft=0;
      if (!grid) {
        const img=el('img',{alt:'Страница '+page});
        img.onerror=()=>{ if(body.contains(img))body.textContent='Не удалось открыть страницу'; };
        ctrl.signal.onabort=()=>img.removeAttribute('src');
        img.src='/api/docs/'+id+'/page/'+page+'.png?width=1100';
        body.append(img);
        return;
      }
      try {
        const data=await api('GET','/api/docs/'+id+'/grid?sheet='+page,undefined,ctrl.signal);
        if (ctrl.signal.aborted) return;
        const table=el('table'), cells=new Map(data.cells.map(([r,c,x,f])=>[r+':'+c,x||f]));
        const lastRow=Math.max(1,...data.cells.map(a=>a[0])), lastCol=Math.max(1,...data.cells.map(a=>a[1]));
        body.append(el('small',{text:'Начало листа · полная таблица доступна по кнопке «Открыть»'}),table);
        for(let i=0;i<=lastRow;i++){
          const tr=table.insertRow();
          for(let j=0;j<=lastCol;j++) {
            const text=i&&j ? cells.get(i+':'+j) || '' : i || (j ? String.fromCharCode(64+j) : '');
            tr.append(el(i&&j?'td':'th',{text}));
          }
        }
      } catch(e){ if (!ctrl.signal.aborted) body.textContent=e.message; }
    }
    await move(0);
  }
  return {attach,quick,zoom,rotate,box,fullscreen,isFull};
}
