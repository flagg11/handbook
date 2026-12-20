"""Reversible removal of a document or folder, including the editable search index.

Demo originals keep their immutable upload paths. In storage mode a single
rename moves the original (or the entire directory) on the same filesystem.
The intent is committed before rename, then removed with the database change.
"""
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import jsonify

import techindex

# All table names below are constants. Copy using SQLite, without serialising
# the contents of a large directory into the Python process.
_DOC_TABLES = ("pages", "chunks", "hb_edits", "hb_sheets", "hb_jobs", "hb_links")
_TABLES = ("folders", "docs", *_DOC_TABLES)


def _exists(c):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hb_trash'").fetchone()


def _init(c):
    if _exists(c):
        return
    # DDL alone does not start a transaction in Python's sqlite3.
    # A full disk must never leave only a subset of the archive tables.
    c.execute("BEGIN IMMEDIATE")
    c.execute("""CREATE TABLE hb_trash(id TEXT PRIMARY KEY, scope TEXT, kind TEXT, obj TEXT,
                 name TEXT, count INTEGER, deleted_at TEXT)""")
    c.execute("""CREATE TABLE hb_trash_move(id TEXT PRIMARY KEY, scope TEXT, rel TEXT, restoring INTEGER)""")
    c.execute("CREATE TABLE hb_trash_editions(old TEXT, newer TEXT, PRIMARY KEY(old,newer))")
    c.execute("CREATE TABLE hb_trash_fts(batch TEXT, cid INTEGER, body TEXT, title TEXT)")
    c.execute("CREATE INDEX hb_trash_fts_batch ON hb_trash_fts(batch)")
    for table in _TABLES:
        c.execute(f"CREATE TABLE hb_trash_{table} AS SELECT '' batch,* FROM {table} WHERE 0")
        c.execute(f"CREATE INDEX hb_trash_{table}_batch ON hb_trash_{table}(batch)")
    c.commit()


def reset(c):
    """Called inside reset_all after the library backup has been verified."""
    if _exists(c):
        if c.execute("SELECT 1 FROM hb_trash_move LIMIT 1").fetchone():
            raise RuntimeError("Восстановите прерванное перемещение перед сменой хранилища")
        for table in (*_TABLES, "fts", "editions"):
            c.execute(f"DELETE FROM hb_trash_{table}")
        c.execute("DELETE FROM hb_trash")


def _scope(hb):
    if not hb.storage.active():
        return "demo"
    return os.path.normcase(os.path.abspath(hb.storage.root()))


def _paths(hb, key, rel, restoring):
    s = hb.storage
    if (not s.active() or not re.fullmatch("[0-9a-f]{32}", key) or not rel
            or any(x in ("", ".", "..") or x.startswith(".") or "\\" in x for x in rel.split("/"))):
        raise ValueError("Некорректный путь документа")
    original = Path(s.checked_source(s.abs_of(rel)))
    archived = Path(s.abs_of(s.TRASH + "/" + key))
    return (archived, original) if restoring else (original, archived)


def _rollback_moves(hb, c):
    """An uncommitted index transaction always requires the old file location."""
    if not _exists(c):
        return
    for row in c.execute("SELECT * FROM hb_trash_move WHERE scope=?", (_scope(hb),)).fetchall():
        src, dst = _paths(hb, row["id"], row["rel"], row["restoring"])
        if os.path.lexists(dst):
            if os.path.lexists(src):
                raise ValueError("Оба пути заняты. Проверьте прерванное перемещение в корзину")
            os.rename(dst, src)
        if not os.path.lexists(src):
            raise ValueError("Прерванное перемещение не восстановлено. Проверьте доступ к папке")
        c.execute("DELETE FROM hb_trash_move WHERE id=?", (row["id"],))


def recover(hb):
    if not hb.CONFIG.read_only and hb.storage.active():
        with hb.storage._sync_lock, hb.index._lock, hb.index.connect() as c:
            _rollback_moves(hb, c)


def _move_intent(hb, c, key, obj, restoring):
    if not hb.storage.active():
        return None
    src, dst = _paths(hb, key, obj["rel"], restoring)
    if not restoring:
        dst.parent.mkdir(exist_ok=True)
    if not src.exists():
        raise ValueError("Исходный файл или папка недоступны. Проверьте подключение")
    if src.is_dir() != ("parent_id" in obj.keys()):
        raise ValueError("На месте объекта находится другой файл или папка. Обновите хранилище")
    if not dst.parent.is_dir():
        raise ValueError("Сначала восстановите родительскую папку")
    if os.path.lexists(dst):
        raise ValueError("Имя занято. Переместите или переименуйте существующий объект")
    c.execute("INSERT INTO hb_trash_move VALUES (?,?,?,?)", (key, _scope(hb), obj["rel"], restoring))
    c.commit()
    return src, dst


def _entity(c, kind, obj_id, batch=None):
    table = "folders" if kind == "folder" else "docs"
    if batch:
        row = c.execute(f"SELECT * FROM hb_trash_{table} WHERE batch=? AND id=?", (batch, obj_id)).fetchone()
    else:
        row = c.execute(f"SELECT * FROM {table} WHERE id=?", (obj_id,)).fetchone()
    if not row:
        raise LookupError("Объект не найден")
    if kind == "folder" and row["system"]:
        raise ValueError("Системную папку нельзя удалить")
    return row


def _archive(hb, c, key, kind, obj):
    c.execute("CREATE TEMP TABLE removed(id TEXT PRIMARY KEY)")
    if kind == "doc":
        c.execute("INSERT INTO removed VALUES(?)", (obj["id"],))
    else:
        c.execute("""WITH RECURSIVE tree(id) AS (
                     SELECT ? UNION SELECT folders.id FROM folders JOIN tree ON parent_id=tree.id)
                     INSERT INTO hb_trash_folders SELECT ?,* FROM folders WHERE id IN tree""", (obj["id"], key))
        if c.execute("SELECT 1 FROM hb_trash_folders WHERE batch=? AND system=1", (key,)).fetchone():
            raise ValueError("Системную папку нельзя удалить")
        c.execute("""INSERT INTO removed SELECT id FROM docs WHERE folder IN
                     (SELECT id FROM hb_trash_folders WHERE batch=?)""", (key,))
    if c.execute("SELECT 1 FROM hb_jobs WHERE doc_id IN removed AND state='running'").fetchone():
        raise ValueError("Дождитесь окончания обработки документа")
    count = c.execute("SELECT COUNT(*) FROM removed").fetchone()[0]
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    c.execute("INSERT INTO hb_trash VALUES(?,?,?,?,?,?,?)",
              (key, _scope(hb), kind, obj["id"], obj["name"], count, now))
    c.execute("INSERT OR REPLACE INTO meta VALUES ('trash:used','1')")
    c.execute("""INSERT OR IGNORE INTO hb_trash_editions
                 SELECT id,superseded_by FROM docs WHERE superseded_by IS NOT NULL
                 AND (id IN removed OR superseded_by IN removed)""")
    c.execute("INSERT INTO hb_trash_docs SELECT ?,* FROM docs WHERE id IN removed", (key,))
    c.execute("""INSERT INTO hb_trash_fts SELECT ?,rowid,body,title FROM chunks_fts
                 WHERE rowid IN (SELECT id FROM chunks WHERE doc_id IN removed)""", (key,))
    c.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE doc_id IN removed)")
    for table in _DOC_TABLES:
        c.execute(f"INSERT INTO hb_trash_{table} SELECT ?,* FROM {table} WHERE doc_id IN removed", (key,))
        c.execute(f"DELETE FROM {table} WHERE doc_id IN removed")
    c.execute("DELETE FROM docs WHERE id IN removed")
    c.execute("UPDATE docs SET superseded_by=NULL WHERE superseded_by IN removed")
    c.execute("DELETE FROM folders WHERE id IN (SELECT id FROM hb_trash_folders WHERE batch=?)", (key,))
    c.execute("DELETE FROM meta WHERE key IN (SELECT 'refs:'||id FROM removed)")
    return {"ok": True, "trash_id": key, "deleted_docs": count}


def _editions(c):
    # A new explicit link wins if someone edited the chain in the meantime.
    candidates = c.execute("""SELECT e.old,e.newer FROM hb_trash_editions e
                              JOIN docs a ON e.old=a.id JOIN docs b ON e.newer=b.id""").fetchall()
    for old, newer in candidates:
        cycle = c.execute("""WITH RECURSIVE successors(id) AS (
            SELECT ? UNION SELECT d.superseded_by FROM docs d JOIN successors s ON d.id=s.id
            WHERE d.superseded_by IS NOT NULL)
            SELECT 1 FROM successors WHERE id=?""", (newer, old)).fetchone()
        if not cycle:
            c.execute("UPDATE docs SET superseded_by=? WHERE id=? AND superseded_by IS NULL", (newer, old))
        c.execute("DELETE FROM hb_trash_editions WHERE old=? AND newer=?", (old, newer))


def _restore(hb, c, key, kind, obj):
    parent = obj["parent_id" if kind == "folder" else "folder"]
    if parent:
        folder = c.execute("SELECT rel FROM folders WHERE id=?", (parent,)).fetchone()
        if not folder and parent == hb.storage.ROOTFILES and hb.storage.active():
            # The scanner drops this virtual folder after its last file is removed.
            c.execute("INSERT INTO folders(id,name,system,rel) VALUES (?,'Файлы в корне',1,'')", (parent,))
        elif not folder:
            raise ValueError("Сначала восстановите родительскую папку")
        elif hb.storage.active() and obj["rel"].rpartition("/")[0] != folder[0]:
            raise ValueError("Родительская папка перемещена. Верните её на прежнее место")
    if kind == "folder":
        hb.index._check_unique(c, parent, obj["name"])
    if not hb.storage.active():
        for doc in c.execute("SELECT * FROM hb_trash_docs WHERE batch=?", (key,)):
            if not hb._source_allowed(doc) or not os.path.isfile(doc["path"]):
                raise ValueError("Один из оригиналов недоступен. Восстановите исходные файлы")
    count = c.execute("SELECT count FROM hb_trash WHERE id=?", (key,)).fetchone()[0]
    for table in _TABLES:
        # Edit ids can be recycled by SQLite. Chunk ids use AUTOINCREMENT
        # and must survive to keep user edits and links attached.
        cols = [row[1] for row in c.execute(f"PRAGMA table_info({table})")
                if not (table == "hb_edits" and row[1] == "id")]
        names = ",".join(cols)
        c.execute(f"INSERT INTO {table}({names}) SELECT {names} FROM hb_trash_{table} WHERE batch=? ORDER BY rowid",
                  (key,))
    c.execute("""UPDATE docs SET superseded_by=NULL WHERE id IN
                 (SELECT id FROM hb_trash_docs WHERE batch=?)""", (key,))
    _editions(c)
    c.execute("""INSERT INTO chunks_fts(rowid,body,title)
                 SELECT cid,body,title FROM hb_trash_fts WHERE batch=?""", (key,))
    c.execute("""INSERT OR IGNORE INTO meta SELECT 'refs:'||id,'1'
                 FROM hb_trash_docs WHERE batch=?""", (key,))
    for doc in c.execute("SELECT id FROM hb_trash_docs WHERE batch=?", (key,)):
        techindex.reindex(c, doc[0])
    for table in (*_TABLES, "fts"):
        c.execute(f"DELETE FROM hb_trash_{table} WHERE batch=?", (key,))
    c.execute("DELETE FROM hb_trash WHERE id=?", (key,))
    if not c.execute("SELECT 1 FROM hb_trash LIMIT 1").fetchone():
        c.execute("DELETE FROM meta WHERE key='trash:used'")
    return {"ok": True, "restored_docs": count, "kind": kind, "id": obj["id"]}


def _change(hb, key, kind=None, obj_id=None):
    restoring = kind is None
    s, db = hb.storage, hb.index
    if hb.CONFIG.read_only:
        raise ValueError("Включён режим только для чтения")
    with s._sync_lock, db._lock, db.connect() as c:
        _init(c)
        _rollback_moves(hb, c)
        c.commit()
        if restoring:
            batch = c.execute("SELECT kind,obj FROM hb_trash WHERE id=? AND scope=?", (key, _scope(hb))).fetchone()
            if not batch:
                raise LookupError("Элемент корзины не найден")
            kind, obj_id = batch
        archive = key if restoring else None
        initial = _entity(c, kind, obj_id, archive)
        move = _move_intent(hb, c, key, initial, restoring)
        renamed = False
        kick = False
        try:
            c.execute("BEGIN IMMEDIATE")
            obj = _entity(c, kind, obj_id, archive)
            if initial["rel"] != obj["rel"]:
                raise ValueError("Объект перемещён. Обновите список")
            result = (_restore if restoring else _archive)(hb, c, key, kind, obj)
            if restoring:
                kick = c.execute("SELECT 1 FROM hb_jobs WHERE state='waiting' LIMIT 1").fetchone()
            if move:
                src, dst = move
                if move != _paths(hb, key, obj["rel"], restoring) or os.path.lexists(dst):
                    raise ValueError("Папка изменилась. Обновите список")
                os.rename(src, dst)
                renamed = True
                c.execute("DELETE FROM hb_trash_move WHERE id=?", (key,))
            c.commit()
        except Exception:
            c.rollback()
            if move:
                if renamed:
                    _rollback_moves(hb, c)
                else:
                    c.execute("DELETE FROM hb_trash_move WHERE id=?", (key,))
                c.commit()
            raise
    s.rev += 1
    db.bump_vocab()
    if kick:
        hb.jobs.kick(hb._executor, hb.ingest)
    return result


def _safe_change(hb, key, kind=None, obj_id=None):
    try:
        return _change(hb, key, kind, obj_id)
    except (OSError, sqlite3.Error) as exc:
        raise ValueError("Не удалось изменить корзину. Проверьте доступ к хранилищу и место на диске") from exc


def remove_doc(hb, doc_id):
    return _safe_change(hb, uuid.uuid4().hex, "doc", doc_id)


def remove_folder(hb, fid):
    return _safe_change(hb, uuid.uuid4().hex, "folder", fid)


def register(hb):
    @hb.app.get("/api/trash")
    def trash_list():
        if hb.CONFIG.read_only:
            return hb._error("Включён режим только для чтения", 403)
        with hb.index.connect() as c:
            if not _exists(c):
                return jsonify([])
            rows = c.execute("""SELECT id,name,kind,count,deleted_at FROM hb_trash
                                WHERE scope=? ORDER BY deleted_at DESC,rowid DESC""", (_scope(hb),))
            return jsonify([dict(row) for row in rows])

    @hb.app.post("/api/trash/<trash_id>/restore")
    def trash_restore(trash_id):
        try:
            return jsonify(_safe_change(hb, trash_id))
        except LookupError as exc:
            return hb._error(str(exc), 404)
        except ValueError as exc:
            return hb._error(str(exc), 409)
