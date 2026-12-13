"""Literal operators, explicit vocabulary, references and comparison."""
import difflib
import re
from collections import Counter
from itertools import zip_longest

import searchindex as db


def normalize(s):
    return ' '.join(s.lower().replace("ё","е").split())


def search(query, folder, fix, old, expand):
    if len(query)>500 or query.count('"')%2:
        raise ValueError("Проверьте кавычки и длину запроса (до 500 символов)")
    phrases, negative, words, filters = [], [], [], {}
    for token in re.findall(r'(?:[^\s"]|"[^"]*")+',query):
        name,sep,value = token.partition(':')
        if sep and name.lower() in ('title','id','type','is'):
            filters[name.lower()] = normalize(value.strip('"'))
        elif token.startswith('-') and len(token)>1:
            negative.append(normalize(token[1:].strip('"')))
        elif token.startswith('"'):
            phrases.append(normalize(token.strip('"')))
        else:
            words.append(token)
    q = ' '.join(words+phrases)
    if any(not v for v in [*filters.values(),*phrases,*negative]):
        raise ValueError("Укажите значение условия")
    if filters.get('is','ocr') not in ('ocr','expired','edited','table','old'):
        raise ValueError("После is: укажите ocr, expired, edited, table или old")

    def allowed(d):
        title = normalize(d['name'])
        return (('type' not in filters or title.endswith('.'+filters['type']))
                and filters.get('title','') in title
                and ('id' not in filters or re.search(r'(?<!\w)'+re.escape(filters['id'])+r'(?!\w)',title))
                and (filters.get('is')!='expired' or db.term_state(d)['valid_state']=='expired')
                and (filters.get('is')!='old' or d.get('superseded_by')))

    def accept(row,d):
        mode = filters.get('is')
        if ((mode=='edited' and not row['edited']) or (mode=='ocr' and row['source']!='ocr')
            or (mode=='table' and row['kind'] not in ('grid','table'))):
            return False
        body = normalize(row['text']+' '+d['name'])
        return all(p in body for p in phrases) and not any(p in body for p in negative)

    if filters or phrases or negative:
        res = db._search_core(q,20,3,folder,old or filters.get('is')=='old',allowed,accept)
        res.update(folders=[],effective=q)
        return res
    res = db.search(q,folder=folder,fix=fix,old=old)
    if expand and q:
        with db.connect() as c:
            pair = c.execute("SELECT meaning FROM hb_terms WHERE term=?", (normalize(q),)).fetchone()
        if pair:
            extras = db.search(pair[0],folder=folder,fix=False,old=old)
            known = {r['chunk_id'] for r in res['results']}
            res['expanded'] = pair[0]
            res['results'] += [r for r in extras['results'] if r['chunk_id'] not in known][:20-len(res['results'])]
            res['total'] = len(res['results'])
    return res


REF = re.compile(r'(?<!\w)(ГОСТ(?:\s+Р)?|ТК|СП|СНиП|ПУЭ|приказ|инструкция|СТО|ТУ)[ \t№–-]{1,6}(\d+(?:[.-]\d+)*)(?!\w)(?:[ ,]+(?:п\.|пункт)\s*(\d+(?:\.\d+)*))?', re.I)


def labels(text):
    for match in REF.finditer(text):
        yield normalize(match[1])+' '+match[2],match[3] or ''


def extract(c,key):
    c.execute("INSERT OR REPLACE INTO meta VALUES(?,1)", ("refs:"+key,))
    c.execute("DELETE FROM hb_links WHERE doc_id=?", (key,))
    for row in c.execute("SELECT page,text FROM chunks WHERE doc_id=?", (key,)):
        c.executemany("INSERT OR IGNORE INTO hb_links VALUES (?,?,?,?)",
                      ((key,row[0],label,section) for label,section in labels(row[1])))


def references(key):
    with db.connect() as c:
        docs = {r['id']:dict(r) for r in c.execute("SELECT id,name,superseded_by FROM docs")}
        if key not in docs:
            raise ValueError("Файл удалён")
        mapping = {}
        for d in docs.values():
            for label,_ in labels(d['name'].rsplit('.',1)[0].replace('_',' ')):
                mapping.setdefault(label,[]).append(d)
        out = []
        for r in c.execute("SELECT * FROM hb_links WHERE doc_id=? ORDER BY page LIMIT 300",(key,)):
            matches = []
            for d in mapping.get(r['label'],[]):
                if d['id']==key:
                    continue
                target = c.execute("SELECT page FROM chunks WHERE doc_id=? AND section=? LIMIT 1",
                                   (d['id'],r['section'])).fetchone() if r['section'] else None
                matches.append(dict(d,page=target[0] if target else 1,exact=bool(target)))
            out.append(dict(r,targets=matches))
        incoming = []
        for label,_ in labels(docs[key]['name'].rsplit('.',1)[0].replace('_',' ')):
            for r in c.execute("SELECT * FROM hb_links WHERE label=? AND doc_id<>? LIMIT 300",(label,key)):
                incoming.append(dict(docs[r['doc_id']],page=r['page'],label=label))
        return dict(outgoing=out,incoming=incoming)


def compare(a,b,offset,show):
    if a==b:
        raise ValueError("Выберите разные документы")
    with db.connect() as c:
        c.execute('BEGIN')
        def read(k):
            d = c.execute("SELECT chunks,chars,status FROM docs WHERE id=?", (k,)).fetchone()
            if not d or d['status']!='indexed' or not d['chunks']:
                raise ValueError("Нужны два документа с текстом")
            if d['chunks']>20000 or d['chars']>3000000:
                raise ValueError("Лимит сравнения 20 000 фрагментов и 3 млн знаков на документ")
            return [dict(r) for r in c.execute("SELECT page,section,kind,title,text,id FROM chunks WHERE doc_id=? ORDER BY seq",(k,))]
        left,right = read(a),read(b)
    def keys(rows):
        return [(r['title'] if r['kind']=='grid' else '',r['section'],' '.join(r['text'].split())) for r in rows]
    x,y = keys(left),keys(right)
    counts,rows = Counter(),[]
    total = 0
    ops = difflib.SequenceMatcher(None,x,y).get_opcodes()
    removed = {x[n]:n for tag,i,j,k,l in ops if tag=='delete' for n in range(i,j)}
    inserted = {y[n]:n for tag,i,j,k,l in ops if tag=='insert' for n in range(k,l)}
    moves = removed.keys() & inserted.keys()
    for tag,i,j,k,l in ops:
        for u,v in zip_longest(range(i,j),range(k,l)):
            if tag=='delete' and x[u] in moves and removed[x[u]]==u:
                continue
            status = 'same' if tag=='equal' else 'added' if u is None else 'removed' if v is None else 'changed'
            if tag=='insert' and y[v] in moves and inserted[y[v]]==v:
                u,status = removed[y[v]],'moved'
            counts[status]+=1
            if status=='same' and not show:
                continue
            if offset<=total<offset+25:
                rows.append(dict(status=status,left=left[u] if u is not None else None,right=right[v] if v is not None else None))
            total+=1
    return dict(counts=counts,total=total,rows=rows)

