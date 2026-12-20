/* The same conditions apply to the library list and the text search. */
function createFilter11({$, el, state, ROOT, store, render, navigate, descendantsOf, meta, api,
                         focusSearch, hideResults, viewing, setActive}) {
  const fields = {
    format: ['Формат', Object.fromEntries(state.formats.map(k=>[k,k.toUpperCase()]))],
    source: ['Содержимое', {table:'С таблицами',ocr:'Есть страницы с OCR',mixed:'Смешанные',text:'Без OCR'}],
    status: ['Обработка', {indexed:'Готово',queued:'В очереди',processing:'В обработке',error:'Ошибка'}],
    edition: ['Редакция', {current:'Актуальная',old:'Заменённая'}],
    term: ['Срок действия', {ok:'Действует',soon:'Скоро истечёт',expired:'Истёк'}],
    edited: ['Правки текста', {yes:'Есть правки',no:'Без правок'}],
    duplicates: ['Дубликаты', {yes:'Только копии',no:'Исключить копии'}],
    pinned: ['Закрепление', {local:'У меня',shared:'У всех',none:'Не закреплены'}],
    notes: ['Мои заметки', {yes:'С заметками',no:'Без заметок'}],
    color: ['Цвет', {'#e2584f':'Красный','#dd8725':'Оранжевый','#229464':'Зелёный','#2983d3':'Синий','#8d63d8':'Фиолетовый',none:'Без метки'}],
  };
  const browserKeys = ['edited','duplicates','notes','pinned','color'];
  const input = $('#searchInput'), trigger = el('button', {class:'filter-trigger',type:'button',id:'filterBtn',
    title:'Фильтры поиска и списка файлов','aria-haspopup':'dialog','aria-label':'Фильтры поиска и списка файлов'},
    '<svg width="16" height="16" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linejoin="round"><path d="M3 5h18l-7 8v5l-4 2v-7Z"/></svg>');
  const count = el('span');
  const oldMark = el('span',{class:'filter-old','aria-hidden':'true'},
    '<svg width="15" height="15" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4v6h6M3 10a9 9 0 1 1 2 8M12 7v5l3 2"/></svg>');
  trigger.append(count,oldMark);
  trigger.onclick = open;
  input.parentElement.append(trigger);
  let filters = {}, resume = null, restoring = false, previousFolder = state.cur;
  const includeOld = () => filters.edition ? filters.edition==='old' : store.get('searchOld',false)===true;
  updateBadge();

  function updateBadge() {
    const old = includeOld();
    const n = Object.keys(filters).filter(k=>k!=='dateField').length + (old&&!filters.edition ? 1 : 0);
    count.textContent = n ? String(n) : '';
    oldMark.hidden = !old;
    trigger.classList.toggle('on', !!n);
    input.parentElement.classList.toggle('filtered', !!n);
    input.parentElement.classList.toggle('with-old',old);
    trigger.title = n ? 'Фильтры включены ('+n+')' : 'Фильтры поиска и списка файлов';
    if(old) trigger.title += filters.edition==='old' ? ' · Только заменённые редакции' : ' · Включая заменённые редакции';
    trigger.setAttribute('aria-label',trigger.title);
  }
  function change(next) {
    filters = next;
    resume = null;
    updateBadge();
    hideResults();
    if (hasFilters() && !filters.scope && state.cur!==ROOT) navigate(ROOT);
    else render();
    if (input.value.trim()) focusSearch();
  }
  function hasFilters() {
    return Object.keys(filters).some(k=>!['exact','case'].includes(k));
  }
  function controls(box) {
    for (const [key,label] of [['exact','Точное совпадение'],['case','Учитывать регистр']]) {
      const wrap = el('label',{class:'sr-scope'});
      const cb = el('input',{type:'checkbox','data-condition':key});
      cb.checked = !!filters[key];
      cb.onchange = () => {
        if (cb.checked) filters[key] = '1';
        else delete filters[key];
        updateBadge();
        focusSearch();
      };
      wrap.append(cb,label);
      box.append(wrap);
    }
    if (includeOld()) {
      const badge = el('button',{class:'sr-old',type:'button',title:'Изменить фильтры редакций',
        text:filters.edition==='old'?'Только заменённые':'Включая заменённые'});
      badge.onclick=open;
      box.append(badge);
    }
    if (Object.keys(filters).length || includeOld()) {
      const clear = el('button',{class:'sr-fix-btn',type:'button',text:'Сбросить',title:'Сбросить фильтры'});
      clear.onclick = () => {store.set('searchOld',false);change({});};
      box.append(clear);
    }
  }
  function open() {
    hideResults();
    const modal = el('dialog',{class:'filter-panel','aria-labelledby':'filterHeading'});
    const form = el('form');
    function field(key,label,opts,def='') {
      const sel = el('select',{name:key});
      for (const [value,text] of Object.entries(opts)) sel.append(el('option',{value,text}));
      sel.value = filters[key] || def;
      const wrap = el('label',{text:label});
      wrap.append(sel);
      return wrap;
    }
    function range(lo,hi,label,type='number') {
      const wrap = el('fieldset');
      wrap.append(el('legend',{text:label}));
      for(const [k,name] of [[lo,'От'],[hi,'До']]){
        const attrs = type==='number'?{min:'0',max:'1000000000',step:lo==='minMB'?'any':'1'}:{};
        wrap.append(el('input',{type,name:k,value:filters[k]||'',placeholder:name,'aria-label':label+' '+name,...attrs}));
      }
      return wrap;
    }
    const head = el('header');
    const close = el('button',{type:'button',class:'icon-btn',text:'×','aria-label':'Закрыть'});
    close.onclick = () => modal.close();
    head.append(el('h2',{id:'filterHeading',text:'Фильтры'}),close);
    const area = el('section');
    const folder = state.folders.find(f=>f.id===state.cur);
    const places = {'':'Вся библиотека'};
    if (folder) {
      places.current='Только «'+folder.name+'»';
      places.tree='«'+folder.name+'» и вложенные папки';
    }
    area.append(field('scope','Где искать',places,folder?'current':''));
    const toggles = el('div',{class:'filter-toggles'});
    for (const [k,name] of [['exact','Точное совпадение'],['case','Учитывать регистр']]) {
      const cb=el('input',{type:'checkbox',name:k,value:'1'});cb.checked=!!filters[k];
      const label=el('label');label.append(cb,name);toggles.append(label);
    }
    area.append(toggles,field('dateField','Дата',{modified:'Изменения',added:'Добавления'},'modified'),
                range('since','until','Период включительно','date'));
    for (const [k,[label,opts]] of Object.entries(fields)) area.append(field(k,label,{'':'Все',...opts}));
    const edition=area.querySelector('[name="edition"]');
    const old=el('input',{type:'checkbox',name:'searchOld',value:'1'});
    const oldLabel=el('label');
    oldLabel.append(old,'Показывать заменённые редакции в поиске');
    toggles.append(oldLabel);
    let includeReplaced=store.get('searchOld',false)===true;
    old.onchange=()=>{includeReplaced=old.checked;};
    function syncEdition() {
      old.checked=edition.value ? edition.value==='old' : includeReplaced;
      old.disabled=!!edition.value;
      oldLabel.title=old.disabled?'Измените условие «Редакция»':'';
    }
    edition.onchange=syncEdition;
    syncEdition();
    area.append(range('minMB','maxMB','Размер, МБ'),range('minPages','maxPages','Страниц / листов'));
    const desc=el('p',{text:'Фильтры действуют и в списке файлов. Полнотекстовый поиск доступен после индексации.'});
    const foot=el('footer'), reset=el('button',{class:'btn btn-ghost',type:'button',text:'Сбросить всё'});
    reset.onclick=()=>{store.set('searchOld',false);modal.close();change({});};
    foot.append(reset,el('button',{class:'btn btn-primary',type:'submit',text:'Применить'}));
    form.append(head,area,desc,foot);
    form.oninput=()=>form.querySelectorAll('input:invalid').forEach(box=>box.setCustomValidity(''));
    form.onsubmit=e=>{
      e.preventDefault();
      const next=Object.fromEntries([...new FormData(form)].filter(([,v])=>v));
      if (!next.since && !next.until) delete next.dateField;
      for(const [start,end] of [['since','until'],['minMB','maxMB'],['minPages','maxPages']]) {
        if(next[start]&&next[end]&&(start==='since'?next[start]>next[end]:Number(next[start])>Number(next[end]))){
          const box=form.elements.namedItem(end);
          box.setCustomValidity('Конец диапазона меньше начала');box.reportValidity();return;
        }
      }
      store.set('searchOld',includeReplaced);
      delete next.searchOld;
      modal.close();change(next);
    };
    modal.append(form);document.body.append(modal);
    modal.onclose=()=>modal.remove();
    modal.onclick=e=>{if(e.target===modal)modal.close();};
    modal.showModal();
  }

  function personal(d) {
    const f=filters;
    if(f.edited && !!d.edited !== (f.edited==='yes'))return false;
    if(f.duplicates && !!d.dup_of !== (f.duplicates==='yes'))return false;
    if(f.notes && !!meta(d,'local').note !== (f.notes==='yes'))return false;
    if(f.pinned && (f.pinned==='none'?meta(d).pinned:!meta(d,f.pinned).pinned))return false;
    if(f.color && (meta(d).color||'none')!==f.color)return false;
    return true;
  }
  function matches(d) {
    const f=filters;
    if(f.format&&d.kind!==f.format || f.status&&d.status!==f.status || f.term&&d.term?.valid_state!==f.term)return false;
    if(f.edition && !!d.superseded_by !== (f.edition==='old'))return false;
    if(f.source==='table' && !(d.tables||d.book||d.kind==='csv'))return false;
    if(f.source==='ocr' && !d.ocr_pages || f.source==='text' && d.ocr_pages)return false;
    if(f.source==='mixed' && !(d.ocr_pages>0 && d.ocr_pages<d.pages))return false;
    if(f.since||f.until){
      const stamp=f.dateField==='added'?(d.uploaded_at||'').slice(0,10):(d.modified_date || (d.date||'').split('.').reverse().join('-'));
      if(!stamp || f.since&&stamp<f.since || f.until&&stamp>f.until)return false;
    }
    const bytes=d.size_bytes||0;
    if(f.minMB&&bytes<Math.round(Number(f.minMB)*1048576) || f.maxMB&&bytes>Math.round(Number(f.maxMB)*1048576))return false;
    if(f.minPages&&d.pages<Number(f.minPages)||f.maxPages&&d.pages>Number(f.maxPages))return false;
    return personal(d);
  }
  function list(subs,docs,att) {
    if (previousFolder!==state.cur) {
      previousFolder=state.cur;
      if (hasFilters()) {
        if (state.cur===ROOT) delete filters.scope;
        else if (!filters.scope) filters.scope='current';
        updateBadge();
        hideResults();
      }
    }
    if (!hasFilters()) return {subs,docs};
    const folders=filters.scope==='tree'?descendantsOf(state.cur):filters.scope==='current'?new Set([state.cur]):null;
    return {subs:[],docs:(att?docs:state.docs).filter(d=>(!folders||folders.has(d.folder)) && matches(d))};
  }
  function params() {
    const args=new URLSearchParams();
    for(const [k,v] of Object.entries(filters)) {
      if(browserKeys.includes(k)) continue;
      if(k==='minMB'||k==='maxMB')args.set(k.replace('MB','Bytes'),String(Math.round(Number(v)*1048576)));
      else args.set(k,v);
    }
    if(filters.scope&&state.cur!==ROOT)args.set('folder',state.cur);
    return args.toString();
  }
  async function results(url,signal) {
    const suffix = params();
    if(suffix)url+='&'+suffix;
    if (!browserKeys.some(k=>filters[k]))return api('GET',url,undefined,signal);
    const ids=[],excluded=[];
    for (const d of state.docs) (personal(d)?ids:excluded).push(d.id);
    if(!ids.length){
      if(!/\d/.test(input.value))return {results:[],folders:[]};
      // An empty allowlist still lets the server interpret the query and its units.
      const data=await api('GET',url+'&onlyIds=',undefined,signal);
      data.folders=[];
      return data;
    }
    if(excluded.length<ids.length && excluded.length<=200) {
      const data=await api('GET',url+'&excludeIds='+encodeURIComponent(excluded.join(',')),undefined,signal);
      data.folders=[];
      return data;
    }
    // Bound GET length even for a large tagged library. Do not send note contents.
    const rows=[], totals={full_total:0,partial_total:0,mention_total:0};
    let total=0;
    let data;
    for(let i=0;i<ids.length;i+=200){
      const query=url+'&onlyIds='+encodeURIComponent(ids.slice(i,i+200).join(','));
      data=await api('GET',query,undefined,signal);
      if(data.tech){
        for(const key in totals)totals[key]+=data.tech[key];
        total+=data.total;
      }
      rows.push(...data.results);
    }
    if(data.tech)Object.assign(data.tech,totals);
    data.results=rows.sort((a,b)=>b.score-a.score).slice(0,data.tech?40:20);
    data.total=data.tech?total:data.results.length;
    return data;
  }
  function remember(index) {
    resume={query:input.value,offset:$('#searchResults').scrollTop,index};
  }
  function restoreSearch() {
    if(!resume)return;
    requestAnimationFrame(()=>{
      if(viewing()||!resume)return;
      const saved=resume;resume=null;
      if(!saved.query||saved.query!==input.value)return;
      restoring=true;
      try { input.focus({preventScroll:true}); } finally { restoring=false; }
      const box=$('#searchResults');
      box.hidden=false;
      setActive(saved.index);
      box.scrollTop=saved.offset;
    });
  }
  return {open,controls,hasFilters,list,results,remember,restoreSearch,restoring:()=>restoring,includeOld};
}
