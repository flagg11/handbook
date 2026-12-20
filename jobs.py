"""Persistent single-consumer queue. A document is the recovery unit."""
import json
import threading
import time

import searchindex as db
import techindex

stopping = threading.Event()
_gate = threading.Lock()
_busy = False


def enqueue(key, options=None):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM docs WHERE id=?", (key,)).fetchone():
            return False
        return bool(c.execute("""INSERT INTO hb_jobs(doc_id,state,options,updated) VALUES(?,'waiting',?,?)
            ON CONFLICT(doc_id) DO UPDATE SET state='waiting',options=excluded.options,
            updated=excluded.updated,error='',attempts=0 WHERE state NOT IN ('running','waiting')""",
            (key, json.dumps(options or {}), time.time())).rowcount)


def paused(c):
    return bool(c.execute("SELECT 1 FROM meta WHERE key='pause' AND value='1'").fetchone())


def control(action, key=None):
    with db.connect() as c:
        if action in ('pause', 'resume'):
            c.execute("INSERT OR REPLACE INTO meta VALUES('pause',?)", (str(int(action == 'pause')),))
        elif action == 'recover':
            c.execute("""UPDATE hb_jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'waiting' END,
                       error='Прервано при остановке' WHERE state='running'""")
            c.execute("""UPDATE docs SET status='error',error='Прервано трижды' WHERE status='processing'
                         AND id IN (SELECT doc_id FROM hb_jobs WHERE state='failed')""")
        elif action == 'retry':
            return c.execute("""UPDATE hb_jobs SET state='waiting',error='',attempts=0,updated=?
                    WHERE doc_id=? AND state IN ('failed','cancelled')""", (time.time(),key)).rowcount
        elif action == 'cancel':
            if not c.execute("UPDATE hb_jobs SET state='cancelled' WHERE doc_id=? AND state='waiting'", (key,)).rowcount:
                return False
            c.execute("UPDATE docs SET status='error',error='Отменено' WHERE status='processing' AND id=?", (key,))
        else:
            return False
    return True


def claim():
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if paused(c):
            return
        # После паузы или перезапуска во «Входящих» уже могут ждать файлы,
        # которым для распределения нужны ещё не проиндексированные образцы.
        row = c.execute("""SELECT j.* FROM hb_jobs j JOIN docs d ON d.id=j.doc_id
            WHERE j.state='waiting' AND NOT (d.folder=? AND d.want_sort=1)
            ORDER BY j.updated, j.rowid LIMIT 1""", (db.INBOX,)).fetchone()
        if not row:
            row = c.execute("""SELECT * FROM hb_jobs WHERE state='waiting'
                ORDER BY updated, rowid LIMIT 1""").fetchone()
        if row:
            c.execute("UPDATE hb_jobs SET state='running',attempts=attempts+1,updated=? WHERE doc_id=?",
                      (time.time(),row['doc_id']))
            return row


def kick(executor, ingest):
    global _busy

    def drain():
        global _busy
        while True:
            with _gate:
                try:
                    row = None if stopping.is_set() else claim()
                except Exception:
                    _busy = False
                    raise
                if not row:
                    _busy = False
                    return
            try:
                ingest(row['doc_id'], json.loads(row['options']))
            except Exception as exc:
                fail(row['doc_id'], exc)

    with _gate:
        if not _busy:
            _busy = True
            executor.submit(drain)


def fail(key, exc):
    with db.connect() as c:
        c.execute("UPDATE hb_jobs SET state='failed',error=?,updated=? WHERE doc_id=? AND state='running'",
                  (str(exc)[:500],time.time(),key))
        c.execute("UPDATE docs SET status='error',error=? WHERE id=? AND status!='indexed'", (str(exc)[:500],key))


def publish(doc, result, digest, span=None, reset=False):
    key = doc['id']
    lo, hi = span or (1, 2147483647)
    scope = (key,lo,hi)
    with db._lock, db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        current = c.execute("SELECT * FROM docs WHERE id=?", (key,)).fetchone()
        if not current or current['path'] != doc['path']:
            raise ValueError("Документ удалён или перемещён")
        if span:
            cross = c.execute("""SELECT page,page_to FROM chunks WHERE doc_id=? AND page_to>=? AND page<=?
                AND (page<? OR page_to>?) LIMIT 1""", (*scope,lo,hi)).fetchone()
            if cross:
                raise ValueError(f"Фрагмент пересекает границу. Включите страницы {cross[0]}–{cross[1]}")
        edits = c.execute("""SELECT a.*,e.id eid,e.original FROM chunks a LEFT JOIN hb_edits e
            ON a.id=e.chunk_id AND e.state='active' WHERE a.doc_id=? AND a.page BETWEEN ? AND ? AND edited=1""",scope).fetchall()
        c.execute("DELETE FROM pages WHERE doc_id=? AND page BETWEEN ? AND ?",scope)
        if not span:
            db._drop_chunks(c,key)
            c.execute("DELETE FROM hb_sheets WHERE doc_id=?", (key,))
            for sheet in getattr(result,'sheets',[]):
                c.execute("INSERT INTO hb_sheets VALUES(?,?,?,?,?,?)",(key,*sheet))
        else:
            c.execute("""DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks
                       WHERE doc_id=? AND page BETWEEN ? AND ?)""",scope)
            c.execute("DELETE FROM chunks WHERE doc_id=? AND page BETWEEN ? AND ?",scope)
        db.insert_rows(c,key,result.pages,result.chunks)
        if span:
            order = c.execute("SELECT id FROM chunks WHERE doc_id=? ORDER BY page,seq",(key,)).fetchall()
            c.executemany("UPDATE chunks SET seq=? WHERE id=?", ((i,r[0]) for i,r in enumerate(order)))
        conflicts = 0
        matches = {}
        for e in edits:
            rows = c.execute("SELECT * FROM chunks WHERE doc_id=? AND page=? AND kind=?",
                             (key,e['page'],e['kind'])).fetchall()
            if e['original']:
                raw = json.loads(e['original'])
                rows = [r for r in rows if (r['text'],r['data']) == tuple(raw[:2])]
            elif digest == current['sha256'] and not span:
                rows = [r for r in rows if r['seq']==e['seq'] and r['section']==e['section'] and r['page_to']==e['page_to']]
            else:
                rows = []
            if len(rows)==1:
                matches.setdefault(rows[0]['id'],[]).append((e,rows[0]))
        targets = {v[0][0]['id']:v[0][1] for v in matches.values() if len(v)==1}
        for e in edits:
            r = targets.get(e['id'])
            state = 'reset' if reset else 'active' if r else 'conflict'
            conflicts += state == 'conflict'
            cid = r['id'] if state=='active' else None
            raw = e['original'] or (json.dumps([r['text'],r['data'],r['geom']]) if r else None)
            if e['eid']:
                c.execute("UPDATE hb_edits SET chunk_id=?,state=? WHERE id=?", (cid,state,e['eid']))
            else:
                c.execute("INSERT INTO hb_edits(doc_id,chunk_id,page,kind,original,revised,state) VALUES(?,?,?,?,?,?,?)",
                          (key,cid,e['page'],e['kind'],raw,json.dumps([e['text'],e['data'],e['geom']]),state))
            if cid:
                c.execute("UPDATE chunks SET text=?,data=?,geom=?,edited=1 WHERE id=?", (e['text'],e['data'],e['geom'],cid))
                c.execute("UPDATE chunks_fts SET body=? WHERE rowid=?", (db._index_text(e['text']),cid))
        from intelligence import extract
        extract(c,key)
        techindex.reindex(c, key)
        warnings = result.warnings + (current['warnings'].splitlines() if span else [])
        if conflicts:
            warnings.append(f"Проверьте несопоставленные исправления ({conflicts})")
        c.execute("""UPDATE docs SET status='indexed',sha256=?,error='',warnings=?,want_sort=0,
            pages=(SELECT count(*) FROM pages WHERE doc_id=?),
            ocr_pages=(SELECT count(*) FROM pages WHERE doc_id=? AND source='ocr'),
            tables=(SELECT count(*) FROM chunks WHERE doc_id=? AND kind='table'),
            chunks=(SELECT count(*) FROM chunks WHERE doc_id=?),
            chars=(SELECT coalesce(sum(length(text)),0) FROM chunks WHERE doc_id=?) WHERE id=?""",
            (digest,'\n'.join(dict.fromkeys(warnings)),*([key]*6)))
        c.execute("UPDATE hb_jobs SET state='done',error='',updated=? WHERE doc_id=?", (time.time(),key))
    db.bump_vocab()
    # Пользователь мог отменить распределение уже во время чтения файла.
    return bool(current['want_sort'])

