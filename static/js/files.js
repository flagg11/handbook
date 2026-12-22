/* Selection lives only in the current list. Tags and pins use the
   same metadata as search. All operations act on IDs, never on displayed names. */
function createFiles({state,store,api,toast,el,$,refresh,render,printDesk,library,moveDocDialog,
                        pickFolder,descendantsOf,docsUnder,navigate,renameFolder,deleteFolder,reparseFolder,preview}) {
  const table=$('#fileTable'), rows=$('#fileRows'), head=$('.file-row--head',table);
  // renderMain clears toolbarInfo. Reuse the original button and its handler.
  const compact=$('#compactBtn');
  const listRoot='root', selected=new Set(), sortKey='hb-files-sort', layoutKey='hb-files-view';
  const colors=[['#e2584f','Красный'],['#dd8725','Оранжевый'],['#229464','Зелёный'],
                ['#2983d3','Синий'],['#8d63d8','Фиолетовый']];
  const columns=['Название','Статус','Размер','Изменён'];
  const collator=new Intl.Collator('ru',{numeric:true,sensitivity:'base'});
  const icons={
    open:'<path d="M13 4h7v7m0-7L10 14m9 0v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/>',
    preview:'<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
    edit:'<path d="m15 5 4 4M4 20l5-1L21 7l-4-4L5 15z"/>',
    trash:'<path d="M3 6h18M9 6V3h6v3m-9 0 1 15h10l1-15m-8 4v7m4-7v7"/>',
    redo:'<path d="M4 11a8 8 0 1 1 2 7M4 4v7h7"/>',
    list:'<path d="M9 6h12M9 12h12M9 18h12M3 6h2m-2 6h2m-2 6h2"/>',
    tiles:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    print:'<path d="M6 8V3h12v5M6 17H3V8h18v9h-3M6 13h12v8H6zM17 10.5h1"/>',
    menu:'<g fill="currentColor" stroke="none"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></g>',
    pin:'<path d="m14 3 7 7-3 1-5 5-.5 4L4 11.5l4-.5 5-5zM8 16l-5 5"/>',
    back:'<path d="m10 5-7 7 7 7M3 12h18"/>',
    note:'<path d="M4 3h16v13l-5 5H4zM15 21v-6h5M8 8h8M8 12h4"/>',
    close:'<path d="m6 6 12 12M6 18 18 6"/>',
    zip:'<path d="M12 3v12M7 10l5 5 5-5M4 16v4h16v-4"/>',
    move:'<path d="M3 6h7l2 2h9v12H3zM8 14h8m-3-3 3 3-3 3"/>',
    sort:'<path d="M4 7h16M4 12h11M4 17h6"/>',
  };
  const svg=name=>'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">'+icons[name]+'</svg>';
  const onError=err=>toast(err.message || 'Не удалось выполнить действие',true);
  function button(label,icon,action,showText=!icon) {
    const b=el('button',{class:'files-button',type:'button',title:label,'aria-label':label},icon?svg(icon):'');
    if(showText) b.append(label);
    b.onclick=e=>{
      e.stopPropagation();
      Promise.resolve().then(()=>action(b,e)).catch(onError);
    };
    return b;
  }
  const checkbox=label=>el('input',{class:'files-check',type:'checkbox','aria-label':label,title:label});
  const itemKey=(folder,id)=>(folder?'dir:':'doc:')+id;
  const readOnly=()=>!!state.cfg.read_only;
  let view=store.get(layoutKey,'list')==='tiles'?'tiles':'list';
  let sort=store.get(sortKey,{col:-1,dir:1});
  if(!Number.isInteger(sort?.col)||sort.col<0||sort.col>3||![1,-1].includes(sort.dir)) sort={col:-1,dir:1};
  let entries=[], cursor='', anchor='', context='', toolbar, menu, moving=false;
  const all=checkbox('Выбрать всё'), allTiles=checkbox('Выбрать всё');
  const chosen=()=>entries.filter(item=>selected.has(item.key));
  function documents(items) {
    const docs=new Map();
    for(const {folder,data} of items) {
      const part=folder?docsUnder(data.id):[data];
      for(const d of part) docs.set(d.id,d);
    }
    return [...docs.values()];
  }
  function activeDoc() {
    const hover=rows.querySelector('.file-row[data-doc]:hover');
    const focus=rows.querySelector('.file-row[data-doc]:focus-within');
    const pointed=entries.find(x=>x.row===(focus||hover));
    if(pointed&&!selected.size)return pointed.data;
    const row=entries.find(x=>x.key===cursor);
    if(row && !row.folder) return row.data;
    const picked=chosen();
    return picked.length===1&&!picked[0].folder?picked[0].data:null;
  }
  function clear() {
    selected.clear(); anchor='';
    updateSelection();
  }

  // Resizing changes the width of the two adjoining columns. The name column
  // consumes spare space. A double click restores the responsive defaults.
  const widthKey='hb-files-widths';
  const minWidths=[172,95,76,94,60];
  const stored=store.get(widthKey,[]);
  let widths=Array.isArray(stored)&&stored.length===5&&stored.every((n,i)=>Number.isFinite(n)&&n>=minWidths[i]&&n<10000)?stored:null;
  function applyWidths() {
    reset.hidden=!widths;
    if(!widths) {
      table.style.removeProperty('--files-columns');
      table.style.removeProperty('--files-min');
      return;
    }
    table.style.setProperty('--files-columns',widths.slice(1).map(w=>w+'px').join(' '));
    table.style.setProperty('--files-min',Math.ceil(28+4*12+minWidths[0]+widths.slice(1).reduce((a,b)=>a+b,0))+'px');
  }
  function adjust(i,sizes,delta,original=widths) {
    const change=Math.max(minWidths[i]-sizes[i],Math.min(Math.round(delta),sizes[i+1]-minWidths[i+1]));
    widths=original;
    if(change) {
      widths=sizes.slice();
      widths[i]+=change; widths[i+1]-=change;
    }
    applyWidths();
  }
  const measure=()=>Array.from(head.children,c=>Math.ceil(c.getBoundingClientRect().width));
  function resetWidths() { widths=null; store.set(widthKey,null); applyWidths(); }
  function resizeHandle(i) {
    const h=el('span',{class:'files-grip',role:'separator',tabindex:'0','aria-orientation':'vertical',
      'aria-label':'Ширина столбца «'+columns[i]+'»',title:'Тяните для изменения ширины. Двойной щелчок сбросит размеры'});
    h.ondblclick=resetWidths;
    h.onkeydown=e=>{
      if(e.key==='Home') {e.preventDefault();resetWidths();return;}
      if(!['ArrowLeft','ArrowRight'].includes(e.key)) return;
      e.preventDefault();adjust(i,measure(),e.key==='ArrowLeft'?-12:12);store.set(widthKey,widths);
    };
    h.onpointerdown=e=>{
      if(e.button!==0) return;
      e.preventDefault();
      const start=e.clientX, before=measure(), original=widths;
      h.setPointerCapture(e.pointerId);
      h.onpointermove=ev=>adjust(i,before,ev.clientX-start,original);
      h.onlostpointercapture=()=>{h.onpointermove=null;store.set(widthKey,widths);};
    };
    return h;
  }
  const sortButtons=columns.map((col,i)=>{
    const btn=button(col,null,()=>setSort(i));
    btn.classList.add('files-sort');
    const cell=head.children[i];
    cell.replaceChildren(btn,resizeHandle(i));
    if(!i)cell.prepend(all);
    return btn;
  });
  const reset=button('Сбросить ширину столбцов',null,resetWidths);
  reset.textContent='Сбросить';
  reset.classList.add('files-reset'); head.lastElementChild.append(reset);
  applyWidths();
  function setSort(i) {
    sort={col:i,dir:sort.col===i?-sort.dir:1};
    store.set(sortKey,sort); render();
  }
  function compare(a,b) {
    if(a.meta.pinned!==b.meta.pinned)return a.meta.pinned?-1:1;
    if(a.folder!==b.folder)return a.folder?-1:1;
    if(sort.col===-1)return 0;
    const x=a.data,y=b.data;
    const date=d=>Number(d.mtime)*1000||Date.parse(d.uploaded_at)||Date.parse((d.date||'').split('.').reverse().join('-'))||0;
    let diff=0;
    if(sort.col===1)diff=collator.compare(x.status||'',y.status||'')||x.pages-y.pages;
    if(sort.col===2)diff=a.folder?x.total-y.total:x.size_bytes-y.size_bytes;
    if(sort.col===3)diff=date(x)-date(y);
    return (diff||collator.compare(x.name,y.name))*sort.dir;
  }

  // ZIP expands folders, but printing requires explicitly selected documents.
  const filesOnly=items=>items.length>0 && items.every(item=>!item.folder);
  function updateSelection() {
    if(!toolbar)return;
    table.classList.toggle('files-multiple',selected.size>1);
    for(const item of entries) {
      const yes=selected.has(item.key);
      item.checkbox.checked=yes;
      item.row.classList.toggle('files-selected',yes);
      item.row.tabIndex=(item.key===cursor||(!cursor&&item===entries[0]))?0:-1;
    }
    for(const control of [all,allTiles]) {
      control.checked=!!entries.length&&selected.size===entries.length;
      control.indeterminate=!!selected.size&&selected.size<entries.length;
      control.disabled=!entries.length;
    }
    const bar=$('.files-selection',toolbar), chosenItems=chosen();
    bar.hidden=!selected.size;
    $('.files-bulk-print',bar).hidden=!filesOnly(chosenItems);
    $('.files-count',bar).textContent='Выбрано: '+selected.size;
    const move=$('.files-move',bar);
    if(move) {
      const protectedFolder=chosenItems.some(x=>x.folder&&x.data.system);
      move.disabled=protectedFolder||moving;
      move.title=protectedFolder?'Системные папки нельзя перемещать':'Переместить';
    }
  }
  function selectAll(yes) {
    selected.clear();
    if(yes) for(const item of entries)selected.add(item.key);
    anchor=''; updateSelection();
  }
  for(const control of [all,allTiles])control.onchange=()=>selectAll(control.checked);
  function toggle(item,e) {
    const i=entries.indexOf(item), start=entries.findIndex(x=>x.key===anchor);
    cursor=item.key;
    if(e.shiftKey&&start>=0) {
      if(!e.ctrlKey&&!e.metaKey)selected.clear();
      for(let j=Math.min(i,start);j<=Math.max(i,start);j++)selected.add(entries[j].key);
    } else {
      if(selected.has(item.key))selected.delete(item.key);else selected.add(item.key);
      anchor=item.key;
    }
    updateSelection();
  }
  function print(items) {
    if(!items.length)return printDesk.basket();
    if(!filesOnly(items))return toast('Для печати выберите только файлы');
    const docs=items.map(item=>item.data);
    return docs.length===1?printDesk.open(docs[0]):printDesk.batch(docs);
  }
  function zip(items) {
    const docs=documents(items);
    if(!docs.length)return toast('В выбранных папках нет документов');
    return library.download(docs);
  }

  async function moveItems(items) {
    if(!items.length||moving||readOnly())return;
    if(items.length===1&&!items[0].folder)return moveDocDialog(items[0].data);
    const folders=items.filter(x=>x.folder);
    if(folders.some(x=>x.data.system))return toast('Системные папки нельзя перемещать',true);
    const exclude=new Set();
    for(const {data} of folders)for(const id of descendantsOf(data.id))exclude.add(id);
    const destination=await pickFolder({title:'Переместить — выбрано '+items.length,
      exclude,allowRoot:folders.length===items.length});
    if(!destination)return;
    const target=destination===listRoot?null:destination;
    const changes=items.map(({folder,data})=>({
      folder,id:data.id,from:folder?(data.parent||null):data.folder,to:target,
    })).filter(x=>x.from!==x.to);
    if(!changes.length)return toast('Всё уже находится в выбранной папке');
    await applyMoves(changes,false);
  }
  async function applyMoves(changes,undo) {
    const moved=[],errors=[];
    moving=true;
    updateSelection();
    try {
      if(undo)await refresh({quiet:true});
      for(const entry of changes) {
        const {folder,id,from,to}=entry;
        const current=(folder?state.folders:state.docs).find(x=>x.id===id);
        if(!current||(folder?(current.parent||null):current.folder)!==from) {
          errors.push('Расположение объекта уже изменилось');
          continue;
        }
        try {
          await api('PATCH',folder?'/api/folders/'+id:'/api/docs/'+id,folder?{parent:to}:{folder:to});
          moved.push({...entry,from:to,to:from});
          if(to)state.expanded.add(to);
          selected.delete(itemKey(folder,id));
        } catch(error) {errors.push(error.message);}
      }
      await refresh({quiet:true});
    } finally {
      moving=false; updateSelection();
    }
    const status=(undo?'Возвращено: ':'Перемещено: ')+moved.length+
      (errors.length?' · не удалось: '+errors.length+' ('+errors[0]+')':'');
    if(undo&&errors.length)throw Error(status);
    if(!undo&&moved.length)library.undo(status,()=>applyMoves(moved,true));
    else toast(status,!!errors.length);
  }

  function buildToolbar() {
    toolbar=el('div',{class:'files-toolbar'});
    const actions=el('div',{class:'files-selection',hidden:''});
    const bulkPrint=button('Печать','print',()=>print(chosen()),true);
    bulkPrint.classList.add('files-bulk-print');
    actions.append(el('strong',{class:'files-count','aria-live':'polite'}),
      button('Скачать ZIP','zip',()=>zip(chosen()),true),bulkPrint);
    if(!readOnly()) {
      const move=button('Переместить','move',()=>moveItems(chosen()),true);
      move.classList.add('files-move'); actions.append(move);
    }
    actions.append(button('Снять выделение','close',clear));
    const switcher=el('div',{class:'files-switch',role:'group','aria-label':'Вид файлов'});
    for(const [mode,title] of [['list','Список'],['tiles','Плитки']]) {
      const btn=button(title,mode,()=>{
        if(view===mode)return;
        view=mode;store.set(layoutKey,view);render();
      });
      btn.id=mode==='tiles'?'filesTiles':'filesList';
      btn.setAttribute('aria-pressed',String(view===mode));switcher.append(btn);
    }
    if(compact)switcher.append(compact);
    if(view==='tiles') {
      const label=el('label',{class:'files-select-all'});label.append(allTiles,'Все');
      toolbar.append(label);
    }
    {
      const order=el('div',{class:'files-order-group'+(view==='list'?' files-order-narrow':'')});
      const options=el('select',{class:'files-order','aria-label':view==='tiles'?'Порядок плиток':'Сортировка списка'});
      options.add(new Option('По умолчанию','-1'));
      columns.forEach((name,i)=>options.add(new Option(name,String(i))));
      options.value=String(sort.col);
      options.onchange=()=>setSort(Number(options.value));
      const direction=button(sort.dir===1?'По убыванию':'По возрастанию',null,()=>setSort(sort.col));
      direction.disabled=sort.col===-1;
      direction.textContent=sort.dir===1?'↑':'↓';
      order.append(options,direction);
      toolbar.append(order);
    }
    toolbar.append(actions,switcher); $('#toolbarInfo').append(toolbar);
  }

  function dismissMenu(restore=false) {
    if(!menu)return;
    const focus=menu.back;
    menu.remove(); menu=null;
    if(restore)focus?.focus({preventScroll:true});
  }
  function showMenu(item,x,y,back) {
    dismissMenu();
    const {folder}=item;
    let {data,row}=item;
    const many=selected.has(item.key)&&selected.size>1;
    const items=many?chosen():[item];
    const popup=menu=el('div',{class:'files-menu',role:'menu','aria-label':'Действия с файлами'});
    popup.back=back;
    const sidebar=back.classList.contains('folder-item'), more=back.classList.contains('files-more');
    const location=context;
    // Polling replaces the list even when only an unrelated job has changed.
    // Keep the open menu and keyboard focus, but bind actions to the new rows.
    popup.sync=()=>{
      if(context!==location)return dismissMenu();
      const current=new Map(entries.map(x=>[x.key,x]));
      const node=sidebar && Array.from($('#folderList').querySelectorAll('.folder-item'))
        .find(n=>n.dataset.id===data.id);
      if(sidebar&&!node)return dismissMenu();
      if(sidebar&&!many&&!current.has(item.key)){
        const fresh=state.folders.find(f=>f.id===data.id);
        if(fresh)current.set(item.key,{key:item.key,data:fresh,folder:true});
      }
      const fields=['name','folder','parent','system','status','revision','auto','needs_review','pinned','color'];
      for(let i=0;i<items.length;i++){
        const next=current.get(items[i].key);
        if(!next||fields.some(k=>items[i].data[k]!==next.data[k]))return dismissMenu();
        items[i]=next;
      }
      ({data,row}=current.get(item.key));
      popup.back=sidebar?node:more?$('.files-more',row):row;
    };
    let parentItems, labelsButton;
    function position(focus) {
      popup.style.left=Math.max(6,Math.min(innerWidth-popup.offsetWidth-6,more?x-popup.offsetWidth:x))+'px';
      popup.style.top=Math.max(6,Math.min(innerHeight-popup.offsetHeight-6,y))+'px';
      popup.scrollTop=0;
      focus.focus({preventScroll:true});
    }
    function backToMenu() {
      popup.replaceChildren(...parentItems);
      parentItems=null;
      popup.setAttribute('aria-label','Действия с файлами');
      position(labelsButton);
    }
    function add(label,fn,icon=null) {
      const b=button(label,icon,()=>{dismissMenu(true);return fn();},true);
      b.setAttribute('role','menuitem');popup.append(b);return b;
    }
    function caption(text) {popup.append(el('div',{class:'files-caption',text,title:text}));}
    function showLabels(scope='local') {
      if(!parentItems)parentItems=[...popup.children];
      popup.replaceChildren();
      popup.setAttribute('aria-label','Метки и закрепление');
      const goBack=button('Назад','back',backToMenu,true);
      goBack.setAttribute('role','menuitem');
      popup.append(goBack);
      caption(data.name);
      const mine=scope==='local', who=mine?' у меня':' у всех';
      let active;
      if(readOnly())caption('У меня');
      else {
        const scopes=el('div',{class:'files-scopes',role:'group','aria-label':'Видимость'});
        for(const [value,label] of [['local','У меня'],['shared','У всех']]) {
          const b=button(label,null,()=>showLabels(value));
          b.setAttribute('role','menuitemradio');
          b.setAttribute('aria-checked',String(scope===value));
          if(scope===value)active=b;
          scopes.append(b);
        }
        popup.append(scopes);
      }
      const meta=library.meta(data,scope);
      const pin=add(meta.pinned?'Открепить':'Закрепить',()=>library.setMeta(data,scope,{pinned:!meta.pinned}),'pin');
      pin.setAttribute('aria-label',pin.title+who);
      const palette=el('div',{class:'files-palette',role:'group','aria-label':'Цвет метки'});
      for(const [color,title] of [...colors,['','Снять метку']]) {
        const b=button(title,color?null:'close',()=>{
          dismissMenu();
          return library.setMeta(data,scope,{color:color===meta.color?'':color});
        },false);
        if(color) {
          b.classList.add('files-hue');
          b.style.setProperty('--hue',color);
          b.setAttribute('aria-pressed',String(meta.color===color));
        } else b.disabled=!meta.color;
        b.setAttribute('role','menuitem');
        b.setAttribute('aria-label',title+who);
        palette.append(b);
      }
      popup.append(palette);
      position(active||pin);
    }
    caption(many?'Выбрано: '+items.length:data.name);
    if(!many) {
      add('Открыть',()=>folder?navigate(data.id):row.click(),'open');
      if(!folder&&data.status==='indexed') add('Быстрый просмотр',()=>preview(data),'preview');
      if(!folder)add('Скачать оригинал',()=>{
        const a=el('a',{href:'/files/'+encodeURIComponent(data.id),download:data.name});
        document.body.append(a);a.click();a.remove();
      },'zip');
    }
    if(folder||many)add('Скачать ZIP',()=>zip(items),'zip');
    if(filesOnly(items))add('Печать',()=>print(items),'print');
    if(!readOnly()&&!items.some(x=>x.folder&&x.data.system))add('Переместить',()=>moveItems(items),'move');
    if(many) {
      add('Снять выделение',clear,'close');
    } else {
      if(!folder)add('Заметка',()=>library.note(data),'note');
      labelsButton=button('Метки и закрепление','pin',()=>showLabels(),true);
      labelsButton.classList.add('files-labels');
      labelsButton.setAttribute('role','menuitem');
      labelsButton.setAttribute('aria-haspopup','menu');
      popup.append(labelsButton);
      if(!readOnly()) {
        if(folder) {
          popup.append(el('hr'));
          add('Перераспознать файлы в папке',()=>reparseFolder(data.id,data.name),'redo');
          if(!data.system){
            add('Переименовать',()=>renameFolder(data),'edit');
            popup.append(el('hr'));
            add('Удалить',()=>deleteFolder(data),'trash').classList.add('files-danger');
          }
        } else {
          popup.append(el('hr'));
          const actions=()=>row.querySelectorAll('.col-actions > .icon-btn');
          for(const [index,b] of actions().entries()) {
            if(b.title==='Переместить')continue;
            if(b.title==='Удалить')popup.append(el('hr'));
            const opt=add(b.title,()=>actions()[index].click());
            const icon=b.querySelector('svg')?.cloneNode(true);
            if(icon){icon.setAttribute('aria-hidden','true');opt.prepend(icon);}
            if(b.title==='Удалить')opt.classList.add('files-danger');
          }
        }
      }
    }
    document.body.append(popup);
    position($('button',popup));
    popup.onkeydown=e=>{
      if(!['Escape','Tab','Home','End','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key))return;
      e.stopPropagation();e.preventDefault();
      if(e.key==='Escape'&&parentItems)return backToMenu();
      if(e.key==='Escape'||e.key==='Tab')return dismissMenu(true);
      if(e.key==='ArrowRight'&&e.target===labelsButton)return showLabels();
      const horizontal=e.key==='ArrowLeft'||e.key==='ArrowRight';
      if(horizontal&&e.target.closest('.files-scopes'))return showLabels(e.key==='ArrowLeft'?'local':'shared');
      const palette=horizontal&&e.target.closest('.files-palette');
      if(e.key==='ArrowLeft'&&parentItems&&!palette)return backToMenu();
      const options=[...(palette||popup).querySelectorAll('button:not(:disabled)')];
      if(e.key==='Home')return options[0].focus();
      if(e.key==='End')return options[options.length-1].focus();
      const direction=['ArrowUp','ArrowLeft'].includes(e.key)?-1:1;
      options[(options.indexOf(document.activeElement)+direction+options.length)%options.length].focus();
    };
  }
  document.addEventListener('pointerdown',e=>{if(menu&&!menu.contains(e.target))dismissMenu();},true);
  window.addEventListener('resize',()=>dismissMenu());
  table.addEventListener('scroll',()=>dismissMenu(),{passive:true});
  $('#folderList').addEventListener('contextmenu',e=>{
    const node=e.target.closest('.folder-item'), data=state.folders.find(f=>f.id===node?.dataset.id);
    if(!data)return;
    e.preventDefault();
    const key=itemKey(true,data.id);
    showMenu({key,folder:true,data,row:entries.find(x=>x.key===key)?.row},e.clientX,e.clientY,node);
  });
  $('#folderList').addEventListener('keydown',e=>{
    if(e.key!=='ContextMenu'&&!(e.shiftKey&&e.key==='F10'))return;
    const node=e.target.closest('.folder-item');
    if(!node||node.dataset.id===listRoot)return;
    e.preventDefault();
    const rect=node.getBoundingClientRect();
    node.dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:rect.left+30,clientY:rect.bottom}));
  });
  $('#folderList').addEventListener('scroll',()=>dismissMenu(),{passive:true});

  function badges(data,meta,sidebar=false) {
    const group=el('span',{class:'files-badges'});
    for(const scope of ['local','shared']) {
      const props=library.meta(data,scope);
      const who=scope==='local'?'у меня':'у всех';
      if(props.pinned)group.append(el('span',{class:'files-pin',title:'Закреплено '+who},svg('pin')));
      if(props.color) {
        const valid=colors.find(([hex])=>hex===props.color);
        if(valid) {
          const dot=el('span',{class:'files-dot',title:'Метка '+who+' · '+valid[1]});
          dot.style.backgroundColor=props.color;group.append(dot);
        }
      }
    }
    if(meta.note&&!sidebar)group.append(button('Заметка','note',()=>library.note(data)));
    return group;
  }
  function afterSidebar() {
    const map=new Map(state.folders.map(f=>[f.id,f]));
    for(const node of $('#folderList').querySelectorAll('.folder-item')) {
      const f=map.get(node.dataset.id);if(!f)continue;
      const meta=library.meta(f);
      if(meta.color||meta.pinned) $('.fi-name',node).after(badges(f,meta,true));
    }
  }

  // Queue at most two thumbnail requests, only for cards near the viewport.
  const queue=new Set();
  let running=0;
  const thumbs=new IntersectionObserver(changes=>{
    for(const c of changes) {
      const thumb=c.target;
      if(c.isIntersecting&&thumb.isConnected)queue.add(thumb);
      else {queue.delete(thumb);thumb.loading?.abort();}
    }
    loadNext();
  },{root:table,rootMargin:'48px'});
  function loadNext() {
    while(queue.size&&running<2) {
      const thumb=queue.values().next().value;
      queue.delete(thumb);
      if(thumb.loading||!thumb.isConnected)continue;
      running++;
      paintThumb(thumb).finally(()=>{running--;thumb.loading=null;loadNext();});
    }
  }
  async function paintThumb(thumb) {
      const abort=thumb.loading=new AbortController(), doc=thumb.doc;
      const url='/api/docs/'+encodeURIComponent(doc.id);
      try {
        if(doc.grid) {
          const first=await api('GET',url+'/grid?sheet=1&row=1&col=1',undefined,abort.signal);
          const grid=el('div',{class:'files-sheet'+(doc.kind==='txt'?' files-lines':'')});
          const values=new Map(first.cells.map(([row,col,value,formula])=>[row+':'+col,value||formula]));
          for(let i=1;i<=6;i++)for(let j=1;j<=(doc.kind==='txt'?1:4);j++)
            grid.append(el('span',{text:values.get(i+':'+j)||''}));
          thumb.replaceChildren(grid);
        } else {
          const res=await fetch(url+'/page/1.png?width=1100',{signal:abort.signal});
          if(res.ok) {
            const blob=await res.blob();
            if(thumb.isConnected) {
              const bitmap=await createImageBitmap(blob);
              try {
                const canvas=el('canvas');
                const scale=Math.min(330/bitmap.width,260/bitmap.height);
                canvas.width=Math.max(1,Math.round(bitmap.width*scale));
                canvas.height=Math.max(1,Math.round(bitmap.height*scale));
                canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
                thumb.replaceChildren(canvas);
              } finally {bitmap.close();}
            }
          }
        }
        thumbs.unobserve(thumb);
      } catch(error) {
        if(error.name!=='AbortError')thumbs.unobserve(thumb);
      }
  }

  function wireEntry(item) {
    const {data,row,folder,meta,key}=item, name=$('.col-name',row), actions=$('.col-actions',row);
    row.dataset.fileKey=key;
    row.tabIndex=-1;
    row.setAttribute('aria-label',data.name);
    item.checkbox=checkbox('Выбрать «'+data.name+'»');
    row.prepend(item.checkbox);
    if(meta.pinned||meta.color||meta.note)name.append(badges(data,meta));
    if(view==='tiles') {
      const tile=el('div',{class:'files-thumb','aria-hidden':'true'});
      tile.append($('.fr-icon',name));
      row.prepend(tile);
      if(!folder&&data.status==='indexed') {
        tile.doc=data;
        thumbs.observe(tile);
      }
    }
    const more=button('Другие действия','menu',b=>{
      const rect=b.getBoundingClientRect();
      showMenu(item,rect.right,rect.bottom+3,b);
    });
    more.classList.add('files-more');
    more.setAttribute('aria-haspopup','menu');
    more.setAttribute('aria-label','Другие действия с «'+data.name+'»');
    if(!folder) {
      const output=button('Печать','print',()=>print([item]));
      output.classList.add('files-print');
      actions.prepend(output);
    }
    actions.append(more);
    if(view==='list'){
      const details=el('div',{class:'files-details'});
      const status=$('.col-type',row);
      if(!folder)details.append(...Array.from(status.childNodes,n=>n.cloneNode(true)), ' · ');
      details.append($('.col-size',row).textContent);
      if(!folder&&data.date)details.append(' · '+data.date);
      $('.fr-text',name).append(details);
    }
    row.onfocus=()=>{cursor=key;};
    row.addEventListener('click',e=>{
      if(e.target.closest('button,a'))return;
      if(e.target===item.checkbox||e.shiftKey||e.ctrlKey||e.metaKey) {
        e.stopImmediatePropagation();
        toggle(item,e);
        row.focus({preventScroll:true});
        return;
      }
      cursor=anchor=key;
      if(selected.size)clear();
    },true);
    row.oncontextmenu=e=>{
      e.preventDefault();cursor=key;
      showMenu(item,e.clientX,e.clientY,e.target.closest('.files-more')||row);
    };
    row.onkeydown=e=>{
      if(e.target.closest('button,input'))return;
      if(e.key==='Enter') {e.preventDefault();row.click();}
      if(e.key==='ContextMenu'||(e.shiftKey&&e.key==='F10')) {
        e.preventDefault();const rect=row.getBoundingClientRect();showMenu(item,rect.x+40,rect.top,row);
      }
      if(!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key))return;
      const vertical=e.key==='ArrowUp'||e.key==='ArrowDown';
      if(!vertical&&view!=='tiles')return;
      e.preventDefault();
      const dx=view==='tiles'&&vertical?getComputedStyle(rows).gridTemplateColumns.split(' ').length:1;
      const dir=e.key==='ArrowUp'||e.key==='ArrowLeft'?-1:1;
      const next=entries[entries.indexOf(item)+dx*dir];
      if(!next)return;
      if(e.shiftKey) { if(!anchor)anchor=key;toggle(next,e); }
      else {anchor=cursor=next.key;updateSelection();}
      next.row.focus({preventScroll:true});
      next.row.scrollIntoView({block:'nearest'});
    };
  }
  rows.addEventListener('dragstart',e=>{
    if(selected.size>1&&selected.has(e.target.closest('.file-row')?.dataset.fileKey)) {
      e.preventDefault();e.stopImmediatePropagation();
      toast('Для группы используйте кнопку «Переместить»');
    }
  },true);
  table.addEventListener('keydown',e=>{
    if((e.ctrlKey||e.metaKey)&&e.code==='KeyA') {e.preventDefault();selectAll(true);}
    if(e.key==='Escape'&&selected.size) {e.stopPropagation();clear();}
  });

  function afterRender() {
    thumbs.disconnect();queue.clear();
    for(const {row} of entries) $('.files-thumb',row)?.loading?.abort();
    const here=state.cur+':'+!!state.attention;
    if(context!==here) {
      context=here;selected.clear();cursor=anchor='';table.scrollTop=0;
    }
    const docs=new Map(state.docs.map(d=>[d.id,d])), folders=new Map(state.folders.map(f=>[f.id,f]));
    entries=[];
    for(const row of rows.querySelectorAll('.file-row')) {
      const folder=!row.dataset.doc;
      const data=folder?folders.get(row.dataset.id):docs.get(row.dataset.doc);
      if(!data)continue;
      const key=itemKey(folder,data.id);
      entries.push({key,row,data,folder,meta:library.meta(data)});
    }
    const visible=new Set(entries.map(x=>x.key));
    for(const key of selected)if(!visible.has(key))selected.delete(key);
    if(!visible.has(cursor))cursor='';
    if(!visible.has(anchor))anchor='';
    table.classList.toggle('files-tiles',view==='tiles'&&entries.length>0);
    table.classList.add('files');
    sortButtons.forEach((btn,i)=>{
      const arrow=sort.col===i?(sort.dir===1?' ↑':' ↓'):'';
      btn.textContent=columns[i]+arrow;
      btn.title=columns[i]+(arrow===' ↑'?' по возрастанию':arrow?' по убыванию':'');
      btn.classList.toggle('files-ordered',!!arrow);
    });
    head.hidden=view==='tiles'||!entries.length;
    entries.sort(compare);
    const sorted=document.createDocumentFragment();
    for(const item of entries) {
      wireEntry(item);
      sorted.append(item.row);
    }
    rows.append(sorted);
    buildToolbar();
    updateSelection();
    menu?.sync();
  }
  return {afterRender,afterSidebar,activeDoc,printSelection:()=>print(chosen()),clear};
}
