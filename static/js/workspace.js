/* One live viewer. Tabs contain only serializable navigation state. */
function createWorkspace({seamlessCopy,$,el,esc,store,api,toast,state,current,open,close,position,refresh,search,libraryActions}) {
  const tabs = new Map(), bar = el('nav',{class:'desk','aria-label':'Открытые документы'});
  const closed = [];
  const bookKey = 'hb-marks', sessionKey = 'hb-session';
  let restoring = store.get('hb-restore',true), selected = '', modal, selection = '', savedRange;
  const get = url => api('GET',url);
  const report = e => toast(e.message,true);
  function button(text,action,title=text) {
    const b = el('button',{type:'button',text,title});
    if(['×','☆','←','→','↑','↓'].includes(text) && title!==text)b.setAttribute('aria-label',title);
    b.onclick = () => Promise.resolve().then(action).catch(report);
    return b;
  }
  function panel(title,wide=false) {
    modal?.close();
    const m = modal = el('dialog',{class:'workbox'+(wide?' wide':'')});
    const head = el('header',{},'<strong>'+esc(title)+'</strong>');
    head.append(button('×',()=>m.close(),'Закрыть'));
    m.append(head);
    document.body.append(m);
    m.onclose=()=>{m.remove(); if(modal===m) modal=null;};
    m.showModal();
    return m;
  }
  function loc() {
    const v=current();
    if(!v) return null;
    return {id:v.doc.id,rev:v.doc.revision,q:v.q,idx:v.idx,...(v.grid?{...v.grid}:position())};
  }
  function save() {
    const p=loc();
    if(p && tabs.has(p.id)) tabs.set(p.id,p);
    store.set(sessionKey,restoring?{active:selected,tabs:[...tabs.values()],query:search().value}:null);
  }
  function visit(p) {
    modal?.close();
    if(!p || !state.docs.some(d=>d.id===p.id)) return toast('Документ отсутствует в библиотеке',true);
    open(p.id,p);
  }
  function remove(id) {
    if(id===selected && current()?.editing && !confirm('Закрыть без сохранения правки?')) return;
    const ids=[...tabs.keys()], i=ids.indexOf(id);
    if(i<0)return;
    save();
    remember(tabs.get(id));
    tabs.delete(id);
    if(id===selected) {
      close();
      const next=tabs.get(ids[i+1]||ids[i-1]);
      if(next) visit(next);
    }
    draw();save();
  }
  function remember(tab) {
    closed.push(tab);
    if(closed.length>20)closed.shift();
  }
  const canReopen=tab=>tab && !tabs.has(tab.id) && state.docs.some(d=>d.id===tab.id);
  function reopen(){
    while(closed.length){
      const tab=closed.pop();
      if(canReopen(tab)){visit(tab);return;}
    }
    toast('Нет закрытых вкладок');
  }
  function draw() {
    bar.replaceChildren(button('Библиотека',()=>{if(!current()?.editing||confirm('Уйти без сохранения правки?'))close();}));
    const rail=el('div',{class:'rail'});
    for(const [id,p] of tabs) {
      const d=state.docs.find(x=>x.id===id);
      const item=el('div',{class:'tab'+(selected===id?' chosen':'')});
      item.append(button(d?.name||'Недоступен',()=>visit(p)),button('×',()=>remove(id),'Закрыть вкладку'));
      if(id===selected)item.firstElementChild.setAttribute('aria-current','page');
      item.onauxclick=e=>{if(e.button===1)remove(id);};
      rail.append(item);
    }
    bar.append(rail);
    if(tabs.size>1) {
      const chooser=el('select',{class:'desk-tabs','aria-label':'Открытые вкладки'});
      if(!selected)chooser.add(new Option('Вкладки · '+tabs.size,''));
      for(const [id] of tabs){
        const doc=state.docs.find(d=>d.id===id);
        chooser.add(new Option(doc?.name||'Недоступен',id,false,id===selected));
      }
      chooser.onchange=()=>{if(chooser.value)visit(tabs.get(chooser.value));};
      bar.append(chooser);
    }
    if(selected) {
      const actions=el('div',{class:'desk-doc-actions'});
      actions.append(button('☆',bookmark,'Добавить закладку'),button('Цитата',cite),button('Ссылка',()=>copy(link(loc()))));
      bar.append(actions);
    }
    const saved=button('Закладки',marks);
    saved.classList.add('desk-saved');
    bar.append(saved,button('Инструменты',tools));
    $('.chosen',rail)?.scrollIntoView({block:'nearest',inline:'nearest'});
  }
  function enter(v) {
    selected=v.doc.id;
    tabs.set(selected,{id:selected});
    draw();
  }
  function leave() { selected=''; draw();save(); }
  function valid(p) {
    return p && typeof p.id==='string' && /^[\w-]+$/.test(p.id) &&
      ['page','row','col','chunk','idx'].every(k=>p[k]==null || Number.isSafeInteger(p[k]) && p[k]>=0) &&
      (p.q==null||typeof p.q==='string');
  }
  function direct(){
    if(!location.hash.startsWith('#doc='))return false;
    const params=new URLSearchParams(location.hash.slice(1)),p={id:params.get('doc'),rev:params.get('rev'),fp:params.get('fp')};
    for(const k of ['page','row','col','chunk']) if(params.has(k))p[k]=Number(params.get(k));
    history.replaceState(null,'',location.pathname+location.search);
    if(valid(p)) visit(p); else toast('Некорректная ссылка',true);
    return true;
  }
  function start() {
    $('.shell').prepend(bar);
    const prev=restoring && store.get(sessionKey,null);
    if(Array.isArray(prev?.tabs)) for(const p of prev.tabs.filter(valid)) tabs.set(p.id,p);
    draw();
    if(prev?.query) search().value=prev.query;
    if(!direct() && tabs.has(prev?.active)) visit(tabs.get(prev.active));
    window.addEventListener('hashchange',direct);
    window.addEventListener('pagehide',save);
    document.addEventListener('visibilitychange',()=>{if(document.hidden)save();});
    document.addEventListener('pointerdown',e=>{
      if(!bar.contains(e.target)) return;
      const s=getSelection();
      selection=s.anchorNode && $('#viewerHost').contains(s.anchorNode)?s.toString().trim():'';
      savedRange=selection?s.getRangeAt(0).cloneRange():null;
      if(savedRange && !current()?.grid){
        const copy=savedRange.cloneContents();
        copy.querySelectorAll('.blk-tags,button').forEach(x=>x.remove());
        selection=seamlessCopy(savedRange)?.text||copy.textContent.trim();
      }
    },true);
    document.addEventListener('keydown',e=>{
      if(modal||document.querySelector('dialog[open],.overlay,.wiz-overlay')||e.target.matches('input,textarea,select,[contenteditable]'))return;
      if(e.altKey && /^[1-9]$/.test(e.key) && tabs.size>=+e.key){
        e.preventDefault();visit([...tabs.values()][+e.key-1]);
      }
    });
  }
  function link(p) {
    const params=new URLSearchParams({doc:p.id});
    for(const k of ['page','row','col','chunk','rev','fp']) if(p[k])params.set(k,p[k]);
    return location.origin+location.pathname+'#'+params;
  }
  async function copy(value) {
    try { await navigator.clipboard.writeText(value); }
    catch {
      const t=el('textarea');t.value=value;(modal||document.body).append(t);t.select();
      const ok=document.execCommand('copy');t.remove();
      if(!ok){prompt('Скопируйте текст',value);return;}
    }
    toast('Скопировано');
  }
  function address(p) {
    return p.row?(current().sheets[p.page-1].name+'!'+letters(p.col)+p.row):'стр. '+p.page;
  }
  function cite() {
    const v=current(), p=loc();
    const start=savedRange?.startContainer;
    const block=(start?.nodeType===1?start:start?.parentElement)?.closest('.blk');
    if(block) { p.chunk=+block.dataset.id;p.fp=v.chunks.find(x=>x.id===p.chunk)?.fingerprint; p.page=v.chunks.find(x=>x.id===p.chunk)?.page||p.page; }
    const snippet=selection||(v.grid?v.value:v.chunks.find(c=>c.id===p.chunk)?.text);
    if(!snippet) return toast('Выделите текст или выберите ячейку',true);
    return copy('«'+snippet+'»\n'+[v.doc.name,v.doc.edition,address(p),v.doc.superseded_by?'заменённая редакция':''].filter(Boolean).join(' · ')+'\n'+link(p));
  }
  function bookmark(){
    const p=loc(), v=current();
    const start=savedRange?.startContainer;
    const block=(start?.nodeType===1?start:start?.parentElement)?.closest('.blk');
    if(block){const c=v.chunks.find(x=>x.id===+block.dataset.id);if(c){p.page=c.page;p.chunk=c.id;p.fp=c.fingerprint;delete p.pos;}}
    const name=prompt('Название закладки',selection.slice(0,90)||v.doc.name+' · '+address(p));
    if(!name)return;
    const note=prompt('Заметка',selection.slice(0,1500));if(note===null)return;
    const data=store.get(bookKey,[]);
    data.unshift({name,note,p,date:new Date().toLocaleString('ru'),doc:v.doc.name});
    store.set(bookKey,data);
    toast(store.get(bookKey,[]).length===data.length?'Закладка добавлена':'Не удалось сохранить закладку');
  }
  function marks() {
    const m=panel('Закладки'), data=store.get(bookKey,[]);
    const query=el('input',{placeholder:'Документ, название или заметка',type:'search'}), list=el('div');
    let alpha=false;
    const render=()=>{
      list.replaceChildren();
      const items=data.filter(x=>[x.name,x.doc,x.note].join(' ').toLowerCase().includes(query.value.toLowerCase()));
      if(alpha)items.sort((a,b)=>a.name.localeCompare(b.name));
      for(const x of items) {
        const r=el('section');
        r.append(button(x.name,()=>x.p?visit(x.p):runQuery(x.query)),el('p',{text:[x.doc,x.date,x.note].filter(Boolean).join(' · ')}),
          button('Изменить',()=>{
            const name=prompt('Название',x.name);if(!name)return;
            const note=prompt('Заметка',x.note); if(note===null)return;
            Object.assign(x,{name,note});store.set(bookKey,data);render();
          }),button('Удалить',()=>{if(confirm('Удалить закладку?')){data.splice(data.indexOf(x),1);store.set(bookKey,data);render();}}));
        list.append(r);
      }
      if(!items.length)list.textContent='Закладок нет. В документе нажмите ☆.';
    };
    query.oninput=render;m.append(query,button('По имени / дате',()=>{alpha=!alpha;render();}),list);render();
  }
  function runQuery(q){
    modal?.close();close();search().value=q;search().focus();search().dispatchEvent(new Event('input'));
  }
  function tools(){
    const m=panel('Инструменты'), v=current();
    const group=(title,...items)=>{const s=el('section');s.append(el('h4',{text:title}),...items);m.append(s);};
    if(v)group('Документ',button('Связи',references),button('Сравнить',compare),button('История правок',historyPanel),
      ...(state.cfg.read_only?[]:[button('Обновить индекс',()=>reparse(false)),...(!v.grid?[button('OCR страниц',()=>reparse(true))]:[])]));
    group('Библиотека',...(!state.cfg.read_only?[button('Центр управления',center)]:[]),button('Расширенный поиск',advanced),button('Словарь',dictionary));
    // The library sidebar already exposes notes and trash on wide screens.
    const sidebarVisible=()=>!v && !!$('#myNotes').getClientRects().length;
    const actions=[];
    if(!$('.desk-saved',bar).getClientRects().length)actions.push(button('Закладки',marks));
    if(v&&!$('.desk-doc-actions',bar)?.getClientRects().length){
      actions.push(button('Добавить закладку',()=>{m.close();bookmark();}),
        button('Цитата',()=>{m.close();cite();}),button('Ссылка',()=>{m.close();copy(link(loc()));}));
    }
    actions.push(button('Автосортировка',()=>{m.close();libraryActions.filing();}));
    if(libraryActions.hasBasket())actions.push(button('Комплект печати',()=>{m.close();libraryActions.print();}));
    if(!sidebarVisible()){
      actions.push(button('Мои заметки',()=>{m.close();libraryActions.notes();}));
      if(!state.cfg.read_only)actions.push(button('Корзина',()=>{m.close();libraryActions.trash();}));
    }
    actions.push(button('Горячие клавиши',()=>{m.close();libraryActions.shortcuts();}));
    group('Действия',...actions);
    const session=[button(restoring?'Отключить восстановление':'Восстанавливать сеанс',()=>{
      restoring=!restoring;store.set('hb-restore',restoring);save();tools();
    })];
    if(closed.some(canReopen))session.push(button('Вернуть вкладку · Alt + 0',()=>{m.close();reopen();}));
    if(selected && tabs.size>1)session.push(button('Закрыть остальные',()=>{
      for(const [id,tab] of tabs)if(id!==selected){remember(tab);tabs.delete(id);}
      draw();save();m.close();
    }));
    if(tabs.size)session.push(button('Закрыть все и очистить сеанс',()=>{
      if(!confirm('Закрыть все вкладки и очистить сеанс?'))return;
      tabs.clear();closed.length=0;close();search().value='';save();m.close();
    }));
    group('Рабочее пространство',...session);
    m.append(el('p',{text:(tabs.size>1?'Alt + 1…9 переключает вкладки. ':'')+'Сеанс и закладки хранятся в этом браузере.'}));
  }


  function letters(n) {
    let a='';for(;n>0;n=Math.floor((n-1)/26))a=String.fromCharCode(65+(n-1)%26)+a;
    return a;
  }
  async function grid(v,sheets,p) {
    v.sheets=sheets;
    if(!sheets.length){close();toast('Листы не найдены. Обновите индекс',true);return;}
    const g=v.grid={page:1,row:1,col:1};
    const host=$('#viewerHost');
    host.innerHTML='<div class="viewer workbook"><div class="v-top"><b class="v-title"></b><input id="cellAddr" aria-label="Адрес ячейки"><input id="vFind" type="search" placeholder="По всем листам"><span id="matches"></span></div><div class="formula"></div><div class="gridView" tabindex="0"></div><div class="sheetTabs"></div></div>';
    $('.v-title',host).title=$('.v-title',host).textContent=v.doc.name;
    const top=$('.v-top',host), addr=$('#cellAddr'), find=$('#vFind'), area=$('.gridView'), foot=$('.sheetTabs');
    let seq=0,found=[],index=-1,timer,findSeq=0;
    find.value=v.q;
    find.setAttribute('aria-label','Поиск по всем листам');
    const findGroup=el('div',{class:'sheet-find',role:'search'});
    top.append(findGroup);
    const prevHit=button('↑',()=>step(-1),'Предыдущее'), nextHit=button('↓',()=>step(1),'Следующее');
    findGroup.append(find,$('#matches',top),prevHit,nextHit);
    prevHit.disabled=nextHit.disabled=true;
    if(v.doc.kind!=='txt')top.append(button('Открыть таблицу',()=>openTableView({
      doc:v.doc,sheet:g.page,row:g.row,col:g.col,signal:v.abort.signal,
      matches:(v.techMatches || []).filter(m=>m.page===g.page),
      source:({page,row,col})=>jump(page,row,col).catch(report)
    }),'Сортировка, фильтры и выделение диапазонов'));
    top.append(button('Копировать',()=>copy(v.value||'')),el('a',{href:v.doc.url,download:'',text:'Оригинал'}),button('×',()=>remove(v.doc.id),'Закрыть'));
    async function jump(page,row,col) {
      const sheet=sheets[page-1];
      if(!sheet||row<1||row>sheet.rows||col<1||col>sheet.cols)return toast('Адрес вне листа',true);
      const n=++seq, r0=1+Math.floor((row-1)/60)*60,c0=1+Math.floor((col-1)/12)*12;
      const key=[page,r0,c0].join(':');
      if(v.key!==key){
        const data=await api('GET','/api/docs/'+v.doc.id+'/grid?sheet='+page+'&row='+r0+'&col='+c0,undefined,v.abort.signal);
        if(n!==seq||current()!==v)return;
        v.key=key;
        v.cells=new Map(data.cells.map(([r,c,x,f])=>[r+':'+c,[x,f]]));
        const table=el('table'),head=table.insertRow();
        const marked=new Set((v.techMatches||[]).filter(m=>m.page===page).map(m=>m.row+':'+m.col));
        head.append(el('th'));
        const endR=Math.min(r0+59,sheet.rows),endC=Math.min(c0+11,sheet.cols);
        for(let c=c0;c<=endC;c++)head.append(el('th',{text:letters(c)}));
        const covered=new Map();
        for(const [x,y,X,Y] of data.merges){
          for(let r=Math.max(y,r0);r<=Math.min(Y,endR);r++)
            for(let c=Math.max(x,c0);c<=Math.min(X,endC);c++)covered.set(r+':'+c,[x,y,X,Y]);
        }
        for(let r=r0;r<=endR;r++){
          const tr=table.insertRow();tr.append(el('th',{text:r}));
          for(let c=c0;c<=endC;c++){
            const id=r+':'+c,merge=covered.get(id);
            if(merge&&(r!==Math.max(merge[1],r0)||c!==Math.max(merge[0],c0)))continue;
            const td=tr.insertCell(), [value,formula]=v.cells.get(id)||['',''];
            td.dataset.cell=id;
            td.textContent=value||formula;
            if(marked.has(id)){
              tr.classList.add('tech-row');
              td.classList.add('tech-cell');
            }
            if(merge){
              td.colSpan=Math.min(endC,merge[2])-c+1;td.rowSpan=Math.min(endR,merge[3])-r+1;
              if(!value&&!formula)td.textContent='↖ '+letters(merge[0])+merge[1];
            }
            td.onclick=()=>jump(page,merge?merge[1]:r,merge?merge[0]:c).catch(report);
          }
        }
        v.covered=covered;
        area.replaceChildren(table);
        foot.replaceChildren();
        const move=(r,c)=>jump(page,Math.max(1,Math.min(sheet.rows,r)),Math.max(1,Math.min(sheet.cols,c)));
        const nav=(label,title,disabled,fn)=>{
          const b=button(label,fn,title);b.disabled=disabled;return b;
        };
        if(sheet.cols>12)foot.append(nav('←','Предыдущие столбцы',c0===1,()=>move(g.row,c0-12)),
          nav('→','Следующие столбцы',endC===sheet.cols,()=>move(g.row,c0+12)));
        if(sheet.rows>60)foot.append(nav('Назад','Предыдущие строки',r0===1,()=>move(r0-60,g.col)));
        foot.append(el('span',{text:r0+'–'+endR+' из '+sheet.rows+' · '+letters(c0)+'–'+letters(endC)+' из '+letters(sheet.cols)}));
        if(sheet.rows>60)foot.append(nav('Далее','Следующие строки',endR===sheet.rows,()=>move(r0+60,g.col)));
        for(const s of sheets){
          const b=button(s.name,()=>jump(s.page,1,1));
          if(s.page===page){b.className='chosen';b.setAttribute('aria-current','page');}
          foot.append(b);
        }
      }
      const merge=v.covered.get(row+':'+col);
      if(merge&&(merge[0]!==col||merge[1]!==row))return jump(page,merge[1],merge[0]);
      Object.assign(g,{page,row,col});
      addr.value=letters(col)+row;
      const [x,f]=v.cells.get(row+':'+col)||['',''];
      v.value=x||f;
      $('.formula',host).textContent=[addr.value,x,f,f&&!x?'Нет сохранённого результата':''].filter(Boolean).join('   ·   ');
      $('td.chosen',area)?.classList.remove('chosen');
      const td=$('[data-cell="'+row+':'+col+'"]',area);
      td?.classList.add('chosen');td?.scrollIntoView({block:'nearest',inline:'nearest'});
      save();
    }
    function step(delta){
      if(!found.length)return;
      index=index<0 && delta<0 ? found.length-1 : (index+delta+found.length)%found.length;
      $('#matches').textContent=(index+1)+' / '+found.length+(found.length===500?'+':'');
      return jump(...found[index]);
    }
    async function findAll(go){
      const token=++findSeq;
      const results=v.q.trim()?await api('GET','/api/docs/'+v.doc.id+'/cells?q='+encodeURIComponent(v.q),undefined,v.abort.signal):[];
      if(token!==findSeq||current()!==v)return;
      found=results;
      prevHit.disabled=nextHit.disabled=!found.length;
      index=found.findIndex(a=>a.join()===[g.page,g.row,g.col].join());
      $('#matches').textContent=v.q?found.length+' совп.':'';
      if(go){index=-1;await step(1);}
    }
    find.oninput=()=>{
      ++findSeq;
      prevHit.disabled=nextHit.disabled=true;
      found=[];index=-1;$('#matches').textContent='';
      if(v.techMatches){
        v.techMatches=null;
        area.querySelectorAll('.tech-row,.tech-cell').forEach(n=>n.classList.remove('tech-row','tech-cell'));
      }
      v.q=find.value;clearTimeout(timer);timer=setTimeout(()=>findAll(true).catch(report),240);
    };
    find.onkeydown=e=>{if(e.key==='Enter')step(e.shiftKey?-1:1);};
    addr.onkeydown=e=>{
      if(e.key!=='Enter')return;
      const a=/^([A-Z]{1,3})(\d+)$/.exec(addr.value.trim().toUpperCase());
      if(!a)return toast('Введите адрес вида B12',true);
      jump(g.page,+a[2],[...a[1]].reduce((n,c)=>26*n+c.charCodeAt(0)-64,0)).catch(report);
    };
    area.onkeydown=e=>{
      if(e.ctrlKey&&e.code==='KeyC'&&!getSelection().toString()){e.preventDefault();copy(v.value);return;}
      const delta={ArrowDown:[1,0],ArrowUp:[-1,0],ArrowRight:[0,1],ArrowLeft:[0,-1]}[e.key];
      if(delta){e.preventDefault();jump(g.page,g.row+delta[0],g.col+delta[1]).catch(report);}
    };
    const sheet=sheets[(p.page||1)-1];
    if(p.row>sheet.rows||p.col>sheet.cols)toast('Адрес изменился. Открыто начало листа',true);
    await jump(p.page||1,p.row>sheet.rows?1:p.row||1,p.col>sheet.cols?1:p.col||1);
    if(current()!==v)return;
    if(v.techMatches){
      found=v.techMatches.map(m=>[m.page,m.row,m.col]);
      prevHit.disabled=nextHit.disabled=!found.length;
      index=0;
      $('#matches').textContent='1 / '+found.length;
    }else if(v.q)await findAll(!p.row);
  }
  async function reparse(partial) {
    const v=current(),d=v.doc,p=loc(),opts={};
    if(partial){
      const raw=prompt('Страница или диапазон для OCR, например 3–5',String(p.page));if(!raw)return;
      const m=/^(\d+)(?:\s*[-–]\s*(\d+))?$/.exec(raw.trim());
      if(!m)return toast('Проверьте диапазон',true);
      opts.span=[+m[1],+(m[2]||m[1])];
    }
    const box=panel(partial?'Распознать страницы '+opts.span.join('–')+'?':'Обновить весь документ?');
    box.append(el('p',{text:'Правки сохранятся. Неоднозначные совпадения попадут в историю для проверки. При ошибке останется прежний индекс.'}));
    const reset=el('input',{type:'checkbox'}),label=el('label');
    label.append(reset,' Сбросить правки в выбранной области');
    if(d.edits)box.append(label);
    box.append(button('В очередь',async()=>{
      if(reset.checked){if(!confirm('Снять ручные исправления? Копии останутся в истории.'))return;opts.reset='RESET';}
      await api('POST','/api/docs/'+d.id+'/reparse',opts);box.close();toast('Добавлено в очередь');
      while(current()===v){
        await new Promise(resolve=>setTimeout(resolve,1500));
        if(current()!==v)return;
        const q=await get('/api/jobs'),job=q.jobs.find(x=>x.doc_id===d.id);
        if(!job||q.paused)return;
        if(job.state==='failed')return toast(job.error,true);
        if(job.state==='cancelled')return;
        if(job.state==='done'){
          await refresh({quiet:true});
          if(current()===v&&!v.editing)visit({...loc(),chunk:null});
          return;
        }
      }
    }));
  }
  async function historyPanel(offset=0){
    const v=current(),m=panel('История правок');
    const data=await get('/api/docs/'+v.doc.id+'/edits?offset='+offset);
    if(!data.length)m.append('Сохранённых правок нет');
    for(const r of data){
      const revised=JSON.parse(r.revised)[0], raw=r.original?JSON.parse(r.original)[0]:'Исходный текст недоступен';
      const box=el('section');
      box.append(el('b',{text:({active:'Применено',history:'Ранее',reset:'Сброшено',conflict:'Нужна проверка'})[r.state]+' · стр. '+r.page+' · '+r.created+' UTC'}),
        el('del',{text:raw}),el('p',{text:revised}),button('Копировать',()=>copy(revised)),
        button('К странице',()=>visit({id:v.doc.id,page:r.page,chunk:r.chunk_id})));
      m.append(box);
    }
    if(offset)m.append(button('Назад',()=>historyPanel(offset-50)));
    if(data.length===50)m.append(button('Далее',()=>historyPanel(offset+50)));
  }


  function advanced(){
    const m=panel('Расширенный поиск');
    const q=el('input',{placeholder:'Слова, "точная фраза", -исключение'});q.value=search().value;
    const title=el('input',{placeholder:'Часть названия'}),id=el('input',{placeholder:'Номер, например ТК-146'});
    const format=el('select',{},'<option value="">Любой формат</option>');
    for (const kind of state.formats) format.add(new Option(kind.toUpperCase(),kind));
    const mode=el('select',{},'<option value="">Все фрагменты</option><option value="table">Таблицы</option><option value="ocr">Сканы OCR</option><option value="edited">С правками</option><option value="expired">Истёк срок</option><option value="old">Заменённые</option>');
    const query=()=>[q.value,title.value&&'title:"'+title.value+'"',id.value&&'id:'+id.value,format.value&&'type:'+format.value,mode.value&&'is:'+mode.value].filter(Boolean).join(' ');
    m.append(q,title,id,format,mode,button('Найти',()=>runQuery(query())),button('Сохранить запрос',()=>{
      if(!query())return;
      const name=prompt('Название закладки',query());if(!name)return;
      store.set(bookKey,[{name,note:'',query:query(),date:new Date().toLocaleString('ru')},...store.get(bookKey,[])]);toast('Запрос в закладках');
    }));
    q.onkeydown=e=>{if(e.key==='Enter')runQuery(query());};
  }
  async function dictionary(){
    const m=panel('Словарь сокращений'),term=el('input',{placeholder:'Сокращение'}),meaning=el('input',{placeholder:'Расшифровка'});
    const enabled=store.get('expand',true);
    async function put(t,s){await api('POST','/api/terms',{term:t,meaning:s});await dictionary();}
    m.append(el('p',{text:'Словарь общий для библиотеки. Расширение применяется к запросу, совпадающему с сокращением.'}),
      button(enabled?'Отключить у меня':'Включить у меня',()=>{store.set('expand',!enabled);dictionary();}),term,meaning,
      button('Сохранить',()=>{if(term.value.trim()&&meaning.value.trim())return put(term.value,meaning.value);}));
    if(state.cfg.read_only){
      term.remove();meaning.remove();m.lastElementChild.remove();
    }
    for(const x of await get('/api/terms')){
      if(state.cfg.read_only){m.append(el('p',{text:x.term+' · '+x.meaning}));continue;}
      const row=el('section');row.append(button(x.term+' · '+x.meaning,()=>{term.value=x.term;meaning.value=x.meaning;}),
        button('Удалить',()=>{if(confirm('Удалить из общего словаря?'))return put(x.term,'');}));m.append(row);
    }
  }
  async function references(){
    const v=current(),m=panel('Связанные документы');
    const data=await get('/api/docs/'+v.doc.id+'/references');
    m.append(el('p',{text:'Совпадения по обозначениям в названиях. Проверьте редакцию перед использованием.'}));
    if(!data.outgoing.length)m.append('Явных ссылок не найдено.');
    for(const x of data.outgoing){
      const r=el('section');
      r.append(button(x.label+(x.section?' п. '+x.section:'')+' · стр. '+x.page,()=>visit({id:v.doc.id,page:x.page})));
      if(!x.targets.length)r.append(button('Искать',()=>runQuery(x.label)));
      for(const d of x.targets)r.append(button(d.name+(d.superseded_by?' · заменён':'')+(x.section&&!d.exact?' · пункт не найден':''),()=>visit(d)));
      m.append(r);
    }
    m.append(el('h4',{text:'Ссылаются на этот документ'}));
    for(const x of data.incoming)m.append(button(x.name+' · стр. '+x.page,()=>visit(x)));
    if(!data.incoming.length)m.append('Нет входящих ссылок');
  }
  async function compare(){
    const v=current(),m=panel('Сравнение редакций',true),select=el('select'),out=el('div'),same=el('input',{type:'checkbox'}),label=el('label');
    const d=v.doc;
    label.append(same,' Показать совпадения');
    for(const x of state.docs.filter(x=>x.id!==d.id&&x.status==='indexed'))select.append(el('option',{value:x.id,text:x.name+' '+x.edition}));
    if(d.superseded_by||d.replaces)select.value=d.superseded_by||d.replaces;
    m.append(el('b',{text:d.name+' → '}),select,label,button('Сравнить',()=>run(0)),el('p',{text:'Текст и строки таблиц без оформления. Ошибки OCR и переносы могут влиять на результат.'}),out);
    const names={changed:'Изменено',added:'Добавлено',removed:'Удалено',moved:'Перемещено',same:'Совпадает'};
    let token=0;
    async function run(offset){
      const other=select.value,n=++token;
      if(!other)return toast('Выберите второй документ',true);
      out.textContent='Сравнение…';
      const data=await get('/api/compare?a='+d.id+'&b='+other+'&offset='+offset+'&show='+Number(same.checked));
      if(token!==n)return;
      out.replaceChildren(el('h4',{text:Object.entries(data.counts).map(([k,n])=>names[k]+' '+n).join(' · ')}));
      for(const r of data.rows){
        const row=el('section',{class:'difference'});
        for(const [a,b,id] of [[r.left,r.right,d.id],[r.right,r.left,other]]){
          const side=el('div');
          if(a){
            const grid=a.kind==='grid';
            side.append(button(names[r.status]+' · '+(grid?a.title+' · строка '+a.section:'стр. '+a.page),()=>visit({id,page:a.page,row:grid?+a.section:null,chunk:a.id})));
            const text=el('p'),words=a.text.split(/(\s+)/),otherWords=b?.text.split(/(\s+)/);
            let start=0,end=0;
            if(otherWords){
              while(start<words.length&&words[start]===otherWords[start])start++;
              while(end<Math.min(words.length,otherWords.length)-start && words.at(-1-end)===otherWords.at(-1-end))end++;
            }
            text.append(words.slice(0,start).join(''),el('mark',{text:words.slice(start,words.length-end).join('')}),words.slice(words.length-end).join(''));
            side.append(text);
          }
          row.append(side);
        }
        out.append(row);
      }
      if(offset)out.append(button('Назад',()=>run(offset-25)));
      if(offset+25<data.total)out.append(button('Далее',()=>run(offset+25)));
      m.scrollTop=0;
    }
  }
  async function center(filter='',q='',offset=0){
    const m=panel('Центр управления документацией',true), selectedDocs=new Set();
    await refresh({quiet:true});
    const [queue,diag]=await Promise.all([get('/api/jobs'),get('/api/diagnostics')]);
    const jobs=new Map(queue.jobs.map(j=>[j.doc_id,j]));
    const actions=async(action,id)=>{await api('POST','/api/jobs',{action,id});await center(filter,q,offset);};
    const mb=n=>(n/1048576).toFixed(1)+' МБ';
    m.append(el('p',{text:'Handbook '+diag.version+' · Индекс '+mb(diag.db)+' · Кеш страниц '+mb(diag.cache)+' · OCR '+(diag.ocr.engine||'недоступен')+' · Авторизация '+(diag.auth?'включена':'выключена')+' · '+(queue.paused?'Очередь на паузе':'Очередь включена')}),
      button('Обновить',()=>center(filter,q,offset)),button(queue.paused?'Возобновить':'Пауза после файла',()=>actions(queue.paused?'resume':'pause')));
    m.append(button('Очистить кеш страниц',async()=>{
      if(!confirm('Удалить производные изображения и размеры страниц?'))return;
      const res=await fetch('/api/diagnostics',{method:'POST',headers:{'X-Clear':'pages','X-Handbook-Request':'1'}});
      if(!res.ok)throw Error('Очистка не выполнена');await center(filter,q);
    }));
    const sections=el('section'),input=el('input',{placeholder:'Фильтр по имени',type:'search'}),list=el('div');
    const edited=new Set(diag.edits.map(e=>e.doc_id)),conflicts=new Set(diag.edits.filter(e=>e.state==='conflict').map(e=>e.doc_id));
    const filters={'Все':()=>true,'В индексе':d=>d.status==='indexed','В работе':d=>['waiting','running'].includes(jobs.get(d.id)?.state),
      'Ошибки':d=>d.status==='error'||jobs.get(d.id)?.state==='failed','OCR':d=>d.ocr_pages,'Дубли':d=>d.dup_of,
      'Срок истёк':d=>d.term.valid_state==='expired','Правки':d=>edited.has(d.id),'Конфликты':d=>conflicts.has(d.id),'Проверить':d=>d.needs_review};
    const states={running:'В работе',waiting:'Ожидает',failed:'Ошибка',done:'Готово',cancelled:'Отменено',indexed:'В индексе',processing:'Подготовка',error:'Ошибка'};
    let sort='name';
    function render(){
      list.replaceChildren();sections.replaceChildren();
      for(const [key,fn] of Object.entries(filters)){
        const b=button(key+' '+state.docs.filter(fn).length,()=>{filter=key;offset=0;render();});
        if(key===(filter||'Все'))b.className='chosen';sections.append(b);
      }
      const docs=state.docs.filter(filters[filter||'Все']).filter(d=>d.name.toLowerCase().includes(q.toLowerCase()))
        .sort((a,b)=>sort==='name'?a.name.localeCompare(b.name):b.pages-a.pages);
      const bulk=button('Обновить выбранные ('+selectedDocs.size+')',async()=>{
        if(!selectedDocs.size||!confirm('Обновить индекс документов ('+selectedDocs.size+') с сохранением правок?'))return;
        const res=await api('POST','/api/reparse',{ids:[...selectedDocs]});
        toast('Добавлено в очередь: '+res.count);await center(filter,q,offset);
      });
      list.append(button('Выбрать страницу',()=>{docs.slice(offset,offset+40).forEach(d=>selectedDocs.add(d.id));render();}),
        button('Снять выбор',()=>{selectedDocs.clear();render();}),bulk);
      const table=el('table');table.innerHTML='<thead><tr><th>Файл</th><th>Папка</th><th>Стр. / листов</th><th>Состояние</th><th>Действие</th></tr></thead>';
      for(const d of docs.slice(offset,offset+40)){
        const r=table.insertRow(),job=jobs.get(d.id),action=job?.state;
        const name=r.insertCell(),check=el('input',{type:'checkbox','aria-label':d.name});
        check.checked=selectedDocs.has(d.id);
        check.onchange=()=>{if(check.checked)selectedDocs.add(d.id);else selectedDocs.delete(d.id);bulk.textContent='Обновить выбранные ('+selectedDocs.size+')';};
        name.append(check);
        if(d.status==='indexed')name.append(button(d.name,()=>visit({id:d.id})));else name.append(d.name);
        r.insertCell().textContent=state.folders.find(f=>f.id===d.folder)?.name||'—';
        r.insertCell().textContent=d.pages;
        r.insertCell().textContent=[states[action||d.status],job?.error||d.error].filter(Boolean).join(' · ');
        const cell=r.insertCell();
        if(action==='waiting')cell.append(button('Отменить',()=>actions('cancel',d.id)));
        else if(['failed','cancelled'].includes(action))cell.append(button('Повторить',()=>actions('retry',d.id)));
        else if(action!=='running')cell.append(button('Обновить',async()=>{await api('POST','/api/docs/'+d.id+'/reparse',{});await center(filter,q,offset);}));
      }
      list.append(table);
      if(!docs.length)list.append('Нет подходящих документов');
      if(offset)list.append(button('Назад',()=>{offset-=40;render();}));
      if(offset+40<docs.length)list.append(button('Далее',()=>{offset+=40;render();}));
    }
    input.value=q;input.oninput=()=>{offset=0;q=input.value;render();};
    m.append(sections,input,button('По имени / объёму',()=>{sort=sort==='name'?'pages':'name';render();}),list);render();
  }
  return {start,save,enter,leave,grid,remove,reopen,reparse,advanced,active:()=>selected,restore:id=>tabs.get(id)};
}

