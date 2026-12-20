"""Literal operators, explicit vocabulary, references and comparison."""
import datetime
import difflib
import html
import re
from collections import Counter
from itertools import zip_longest

import searchindex as db
import techsearch
from document_formats import TABLES


def normalize(s):
    return ' '.join(s.lower().replace("ё","е").split())


class _Literal:
    """Use the same word boundaries and case for matching and highlighting."""
    def __init__(self, terms, match_case):
        flags = 0 if match_case else re.IGNORECASE
        patterns = []
        for term in terms:
            text = ' '.join(term.split()) if match_case else normalize(term)
            body = re.escape(text)
            if not match_case:
                body = body.replace('е', '[её]')
            patterns.append(r'(?<!\w)' + body + r'(?!\w)')
        self.required = [re.compile(p, flags) for p in patterns]
        self.highlights = re.compile('|'.join(patterns), flags)

    def __call__(self, value):
        text = ' '.join(value.split())
        return all(p.search(text) for p in self.required)

    def snippet(self, value):
        # A stem or a differently cased word may occur much earlier in the paragraph.
        text = ' '.join(value.split())
        first = self.highlights.search(text)
        start = max(0, first.start() - 70) if first else 0
        end = min(len(text), max(start + 230, first.end() if first else 0))
        out = ['… '] if start else []
        pos = start
        for match in self.highlights.finditer(text, start):
            if match.end() > end:
                break
            out.extend([html.escape(text[pos:match.start()]), '<mark>', html.escape(match.group()), '</mark>'])
            pos = match.end()
        out.append(html.escape(text[pos:end]))
        return ''.join(out) + (' …' if end < len(text) else '')


def _document_condition(opts, folder):
    """Construct a predicate for both the base query and spelling corrections."""
    only_folder = folder if opts.get('scope') == 'current' else None
    suffix = opts.get('format', '').lower()
    term, edition = opts.get('term'), opts.get('edition')
    source, status = opts.get('source'), opts.get('status')
    since, until = opts.get('since'), opts.get('until')
    for value in (since, until):
        if value:
            try:
                if datetime.date.fromisoformat(value).isoformat() != value:
                    raise ValueError()
            except ValueError:
                raise ValueError('Проверьте дату') from None
    if since and until and since > until:
        raise ValueError('Начальная дата позже конечной')

    def bound(name):
        val = opts.get(name, '')
        if not val:
            return None
        if not re.fullmatch('[0-9]{1,16}', val):
            raise ValueError('Проверьте границы диапазона')
        return int(val)

    ranges = []
    for name, field in [('Bytes', 'size_bytes'), ('Pages', 'pages')]:
        low, high = bound('min'+name), bound('max'+name)
        if low is not None and high is not None and high < low:
            raise ValueError('Нижняя граница больше верхней')
        if low is not None or high is not None:
            ranges.append((field, low, high))

    # Personal notes and labels stay in the browser. Only opaque IDs are sent.
    only_ids = opts.get('onlyIds')
    if only_ids is not None:
        only_ids = frozenset(only_ids.split(','))
    excluded = frozenset(opts.get('excludeIds', '').split(',')) if opts.get('excludeIds') else set()
    if not (only_folder or suffix or term or edition or source or status or since or until or ranges or only_ids or excluded):
        return None

    def accept(doc):
        if only_folder and doc['folder'] != only_folder:
            return False
        if doc['id'] in excluded or (only_ids is not None and doc['id'] not in only_ids):
            return False
        if suffix and not doc['name'].lower().endswith('.' + suffix):
            return False
        if status and doc['status'] != status:
            return False
        if term and db.term_state(doc)['valid_state'] != term:
            return False
        if edition and (edition == 'old') != bool(doc.get('superseded_by')):
            return False
        pages, scans = doc['pages'] or 0, doc['ocr_pages'] or 0
        if source == 'table' and not (doc['tables'] or doc['name'].lower().endswith(TABLES)):
            return False
        if source == 'ocr' and not scans:
            return False
        if source == 'text' and scans:
            return False
        if source == 'mixed' and not (0 < scans < pages):
            return False
        if since or until:
            if opts.get('dateField') == 'added':
                stamp = (doc['uploaded_at'] or '')[:10]
            elif doc.get('mtime'):
                stamp = datetime.date.fromtimestamp(doc['mtime']).isoformat()
            else:
                stamp = '-'.join(reversed((doc['date_label'] or '').split('.')))
            if not stamp or (since and stamp < since) or (until and stamp > until):
                return False
        for field, low, high in ranges:
            value = doc[field] or 0
            if (low is not None and value < low) or (high is not None and value > high):
                return False
        return True

    return accept


def search(query, folder, fix, old, expand, opts=None):
    if len(query)>500 or query.count('"')%2:
        raise ValueError("Проверьте кавычки и длину запроса (до 500 символов)")
    opts = opts or {}
    condition = _document_condition(opts, folder)
    exact, match_case = opts.get('exact') == '1', opts.get('case') == '1'
    old = old or opts.get('edition') == 'old'
    conditions, remaining = techsearch.plan(query, opts)
    phrases, negative, words, filters = [], [], [], {}
    def fold(s):
        if match_case:
            return ' '.join(s.split())
        return normalize(s)

    for token in re.findall(r'(?:[^\s"]|"[^"]*")+',remaining):
        name,sep,value = token.partition(':')
        if sep and name.lower() in ('title','id','type','is'):
            key = name.lower()
            filters[key] = (normalize if key in ('is','type') else fold)(value.strip('"'))
        elif token.startswith('-') and len(token)>1:
            negative.append(fold(token[1:].strip('"')))
        elif token.startswith('"'):
            phrases.append(fold(token.strip('"')))
            words.append(token.strip('"'))
        else:
            words.append(token)
    q = ' '.join(words)
    if any(not v for v in [*filters.values(),*phrases,*negative]):
        raise ValueError("Укажите значение условия")
    if filters.get('is','ocr') not in ('ocr','expired','edited','table','old'):
        raise ValueError("После is: укажите ocr, expired, edited, table или old")

    def allowed(d):
        title = fold(d['name'])
        return ((not condition or condition(d))
                and ('type' not in filters or title.lower().endswith('.'+filters['type']))
                and filters.get('title','') in title
                and ('id' not in filters or re.search(r'(?<!\w)'+re.escape(filters['id'])+r'(?!\w)',title))
                and (filters.get('is')!='expired' or db.term_state(d)['valid_state']=='expired')
                and (filters.get('is')!='old' or d.get('superseded_by')))

    literal = _Literal([q] if exact else words, match_case) if q and (exact or match_case) else None

    def accept(row, d, kind):
        mode = filters.get('is')
        if ((mode=='edited' and not row['edited']) or (mode=='ocr' and row['source']!='ocr')
            or (mode=='table' and row['kind'] not in ('grid','table'))):
            return False
        if literal:
            text = d['name'] if kind == 'name' else row['section'] if kind == 'section' else row['text']
            if not literal(text or ''):
                return False
        if not phrases and not negative:
            return True
        body = fold(row['text']+' '+d['name'])
        return all(p in body for p in phrases) and not any(p in body for p in negative)

    if conditions:
        return techsearch.search(query, conditions, remaining, q, folder, old or filters.get('is')=='old',
                                 allowed, accept, opts)
    if filters or phrases or negative or literal:
        res = db._search_core(q,20,3,folder,old or filters.get('is')=='old',allowed,accept,literal)
        res.update(folders=[],effective=q)
        return res
    res = db.search(q,folder=folder,fix=fix,old=old,allowed_doc=condition)
    if expand and q:
        with db.connect() as c:
            pair = c.execute("SELECT meaning FROM hb_terms WHERE term=?", (normalize(q),)).fetchone()
        if pair:
            extras = db.search(pair[0],folder=folder,fix=False,old=old,allowed_doc=condition)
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

