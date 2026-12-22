/* Local reading preferences stay in this browser. Shared pins go through the server. */
function createLibrary({state, store, api, toast, el, $, refresh, render, viewer, desk, printDesk, current, open}) {
  const kind = item => Object.hasOwn(item, 'parent') ? 'folder' : 'doc';
  const key = item => 'hb-pref:' + kind(item) + ':' + item.id;
  const local = item => store.get(key(item), {}) || {};
  const live = item => (kind(item)==='folder' ? state.folders : state.docs).find(x=>x.id===item.id) || item;
  const meta = (item, scope='both') => {
    const mine = scope==='shared' ? {} : local(item);
    const common = scope==='local' ? {} : item;
    return {pinned: !!(mine.pinned || common.pinned), color: mine.color || common.color || '', note: mine.note || ''};
  };
  const error = e => toast(e.message || 'Не удалось выполнить операцию', true);
  const button = (text,action,cls='') => {
    const b=el('button',{type:'button',text,class:cls});
    b.onclick=()=>Promise.resolve().then(action).catch(error);
    return b;
  };
  function panel(title) {
    const box = el('dialog',{class:'workbox library-dialog','aria-label':title});
    const head = el('header');
    const close = button('×',()=>box.requestClose ? box.requestClose() :
      box.dispatchEvent(new Event('cancel',{cancelable:true})) && box.close());
    close.setAttribute('aria-label','Закрыть');
    head.append(el('strong',{text:title}),close);
    box.append(head);
    (document.fullscreenElement || document.body).append(box);
    box.onclose=()=>box.remove();
    box.showModal();
    return box;
  }
  let latest=null, timer=null, dirty=false;
  async function performUndo(){
    if(!latest || Date.now() >= latest.end) return;
    const operation=latest;
    latest=null;
    clearInterval(timer);
    $('#undoBar').hidden=true;
    try {
      await operation.run();
      await refresh({quiet:true});
      $('#undoBar').dispatchEvent(new Event('undone',{bubbles:true}));
      toast('Действие отменено');
    } catch(e) { error(e); }
  }
  function undo(message,run) {
    clearInterval(timer);
    const box=$('#undoBar'), end=Date.now()+10000;
    latest={run,end};
    box.hidden=false;
    const cancel=button('Отменить',performUndo);
    const hide=button('×',()=>{box.hidden=true;});
    hide.setAttribute('aria-label','Скрыть уведомление');
    box.replaceChildren(el('span',{text:message}),cancel,hide);
    const tick=()=>{
      const seconds=Math.ceil((end-Date.now())/1000);
      if(seconds<=0){
        box.hidden=true;
        clearInterval(timer);
        latest=null;
      } else cancel.textContent='Отменить · '+seconds;
    };
    tick();
    timer=setInterval(tick,200);
  }
  async function applyMeta(item,scope,patch){
    if(scope==='shared'){
      if(state.cfg.read_only)throw Error('Общие метки доступны только в режиме записи');
      const updated=await api('PATCH','/api/labels/'+kind(item)+'/'+encodeURIComponent(item.id),patch);
      Object.assign(item,updated);
      Object.assign(live(item),updated);
    }else{
      const data={...local(item),...patch};
      if(!data.color && !data.pinned && !data.note) localStorage.removeItem(key(item));
      else localStorage.setItem(key(item), JSON.stringify(data));
    }
    render();
  }
  async function setMeta(item,scope,patch){
    item=live(item);
    const old=meta(item,scope), previous={};
    for(const field of Object.keys(patch))previous[field]=old[field];
    await applyMeta(item,scope,patch);
    const action='note' in patch ? (patch.note?'Заметка сохранена':'Заметка удалена') :
      'pinned' in patch ? (patch.pinned?'Закреплено':'Закрепление снято') : (patch.color?'Метка установлена':'Метка снята');
    undo(action+(scope==='shared'?' у всех':' у меня'),()=>applyMeta(item,scope,previous));
  }
  function note(doc){
    const box=panel('Личная заметка');
    const original=meta(doc).note;
    const field=el('textarea',{maxlength:8000,placeholder:'Что важно запомнить об этом документе?',rows:7,'aria-label':'Текст заметки'});
    field.value=original;
    const counter=el('small');
    const update=()=>{dirty=field.value!==original;counter.textContent=field.value.length+' / 8000';};
    const submit=async()=>{
      if(dirty)await setMeta(doc,'local',{note:field.value.trim()});
      dirty=false;box.close();
    };
    const footer=el('div',{class:'library-buttons'});
    const save=button('Сохранить',submit,'library-primary');
    if(original)footer.append(button('Удалить',async()=>{
      if(confirm('Удалить личную заметку?')){field.value='';update();await submit();}
    }));
    footer.append(counter,save);
    box.append(el('strong',{text:doc.name}),el('p',{text:'Видна только в этом профиле браузера.'}),field,footer);
    field.oninput=update;
    field.onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();save.click();}};
    box.oncancel=e=>{if(dirty&&!confirm('Закрыть заметку без сохранения изменений?'))e.preventDefault();};
    box.addEventListener('close',()=>{dirty=false;});
    update(); field.focus();
  }
  function notes(){
    const box=panel('Мои заметки');
    const docs=state.docs.filter(d=>meta(d).note);
    if(!docs.length)box.append(el('p',{text:'Добавьте заметку в просмотрщике или через меню файла.'}));
    for(const doc of docs){
      const section=el('section');
      section.append(el('strong',{text:doc.name}), el('p',{text:meta(doc).note}),
        button('Открыть',()=>{box.close();open(doc.id);}),
        button('Изменить',()=>{box.close();note(doc);}));
      box.append(section);
    }
  }
  async function restore(id){
    return api('POST','/api/trash/'+encodeURIComponent(id)+'/restore',{});
  }
  function deleted(res,description){
    if(res.trash_id)undo(description,()=>restore(res.trash_id));
    else toast('Удалено без восстановления');
  }
  async function trash(){
    const box=panel('Корзина');
    const list=el('div',{text:'Загрузка…'});
    box.append(el('p',{text:'Здесь остаются файлы и папки, удалённые в Handbook с включённой корзиной.'}),list);
    try {
      const rows=await api('GET','/api/trash');
      list.replaceChildren();
      const empty=()=>{if(!list.childElementCount)list.textContent='Корзина пуста';};
      for(const entry of rows){
        const item=el('section',{class:'library-entry'});
        const info=el('div');
        info.append(el('strong',{text:entry.name}),el('small',{text:(entry.kind==='folder'?'Папка · файлов '+entry.count:'Файл')+' · '+new Date(entry.deleted_at).toLocaleString('ru-RU')}));
        const btn=button('Восстановить',async()=>{
          btn.disabled=true;
          try {
            await restore(entry.id); item.remove(); empty();
            if(latest){latest=null;clearInterval(timer);$('#undoBar').hidden=true;}
            await refresh({quiet:true});
            toast('Восстановлено');
          } catch(e) {
            btn.disabled=false;
            let err=info.querySelector('.library-alert');
            if(!err){err=el('small',{class:'library-alert'});info.append(err);}
            err.textContent=e.message;
          }
        });
        item.append(info,btn);list.append(item);
      }
      empty();
    }catch(e){list.textContent=e.message;}
  }
  async function download(docs){
    if(!docs.length)return;
    try {
      toast('Подготовка ZIP…');
      const res=await fetch('/api/download/zip',{method:'POST',
        headers:{'Content-Type':'application/json','X-Handbook-Request':'1'},
        body:JSON.stringify({ids:docs.map(d=>d.id)})});
      if(!res.ok)throw Error((await res.json().catch(()=>({}))).error||'Не удалось скачать архив');
      const url=URL.createObjectURL(await res.blob());
      const a=el('a',{href:url,download:'Handbook.zip'});
      document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(url),60000);
      toast('Архив готов');
    } catch(e) {error(e);}
  }
  function updateStatus(data){
    const q=data.queue||{};
    const label=$('#queueStatus');
    label.hidden=!q.remaining;
    if(q.remaining){
      let eta='оцениваем время…';
      if(q.paused)eta='пауза';
      else if(q.seconds!=null)eta=q.seconds<60?'около '+q.seconds+' с':'около '+Math.ceil(q.seconds/60)+' мин';
      label.textContent='В очереди '+q.remaining+' · '+eta;
    }
    $('#diskAlert').hidden=!data.disk_low;
  }
  function shortcuts(){
    const box=panel('Горячие клавиши');
    const bindings=[
      ['Ctrl + K','Поиск по библиотеке'],['Пробел','Быстрый просмотр выбранного документа'],
      ['Ctrl + клик','Добавить файл к выделению'],['Shift + клик','Выделить диапазон'],
      ['Ctrl + A','Выделить строки в списке'],['Ctrl + Z','Отменить действие в течение 10 секунд'],
      ['Alt + 1…9','Перейти на вкладку'],['Alt + 0','Вернуть закрытую вкладку Handbook'],
      ['Ctrl + P','Печать открытого документа или выделенных файлов'],
      ['Ctrl + F','Поиск внутри документа'],['F','Полноэкранный просмотр'],
      ['Ctrl + колёсико','Изменить масштаб страницы'],['Ctrl + Enter','Сохранить заметку или правку текста'],
      ['Esc','Закрыть окно или выйти из просмотра'],['?','Показать горячие клавиши']
    ];
    for(const [combo,description] of bindings){
      const line=el('div',{class:'library-shortcut'});
      line.append(el('span',{text:description}),el('kbd',{text:combo}));box.append(line);
    }
    box.append(el('p',{text:'Сочетания с буквами работают и при русской раскладке.'}));
  }
  function compact(checked){
    document.body.classList.toggle('library-compact',checked);
    $('#compactBtn').setAttribute('aria-pressed',String(checked));
    store.set('hb-compact',checked);
  }
  function start(files){
    $('#hbPrintSet').onclick=()=>printDesk.basket();
    $('#myNotes').onclick=notes;
    $('#trashBtn').hidden=state.cfg.read_only;
    $('#trashBtn').onclick=trash;
    $('#compactBtn').onclick=()=>compact(!document.body.classList.contains('library-compact'));
    compact(!!store.get('hb-compact',false));
    window.addEventListener('beforeunload',e=>{
      if(dirty||$('#dialogHost .dialog[data-dirty]')){e.preventDefault();e.returnValue='';}
    });
    document.addEventListener('keydown',e=>{
      if(e.defaultPrevented || e.isComposing || e.repeat || $('dialog[open],.overlay,.wiz-overlay'))return;
      const v=current(), ctrl=e.ctrlKey||e.metaKey;
      const editing=e.target.closest('input,textarea,select,[contenteditable=true]');
      const act=fn=>{e.preventDefault();e.stopImmediatePropagation();Promise.resolve().then(fn).catch(error);};
      if(ctrl && e.code==='KeyP' && !v?.editing){
        if(v)act(()=>printDesk.current());
        else act(files.printSelection);
        return;
      }
      if(editing||v?.editing)return;
      if(e.altKey&&e.code==='Digit0')act(()=>desk.reopen());
      else if(ctrl&&e.code==='KeyZ'&&latest)act(performUndo);
      else if(!ctrl&&!e.altKey){
        if(e.code==='Space'&&!v&&!e.target.closest('button,a,[role=button]')){
          const doc=files.activeDoc();
          if(doc)act(()=>viewer.quick(doc));
        } else if(e.code==='KeyF'&&v)act(()=>viewer.fullscreen());
        else if(e.key==='?' || (e.shiftKey&&e.code==='Slash'))act(shortcuts);
      }
    },true);
  }
  return {meta,setMeta,note,notes,undo,deleted,trash,shortcuts,download,start,updateStatus};
}
