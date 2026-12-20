"""Exercise transport, SQLite recovery and the filesystem on disposable data."""
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings

with tempfile.TemporaryDirectory() as tmp:
    config = settings.load(Path(tmp), {})
    with patch.object(settings, "load", return_value=config):
        import app as hb
        import trash11


class Trash(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.files = self.root / "documents"
        self.files.mkdir()
        self.cfg = dict(hb.storage.DEFAULTS, configured=True, mode="demo", root=str(self.files))
        for mock in (
            patch.multiple(hb, CONFIG=config, UPLOAD_DIR=str(self.files), _booted=True),
            patch.multiple(hb.index, DB_PATH=str(self.root / "index.db"), READ_ONLY=False),
            patch.object(hb.storage, "load", side_effect=lambda: dict(self.cfg)),
            patch.object(hb.jobs, "kick"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.client = hb.app.test_client()
        self.client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"
        hb.index.init_db()

    def folder(self, name="Книги", parent=None):
        if hb.storage.active():
            return hb.storage.create_folder(name, parent)["id"]
        return hb.index.create_folder(name, parent)["id"]

    def doc(self, key, fid):
        rel = hb.index.get_folder(fid)["rel"]
        path = self.files / (rel or "") / (key + ".pdf")
        path.write_text("Учебный файл", encoding="utf-8")
        hb.index.add_document(key, fid, path.name, str(path), path.stat().st_size, "Test",
                              rel=path.relative_to(self.files).as_posix() if hb.storage.active() else None,
                              mtime=path.stat().st_mtime)
        parsed = hb.docparse.ParseResult(pages=[hb.docparse.Page(1, "text")],
            chunks=[hb.docparse.Chunk(None, None, "", 1, 1, "Фрагмент", "text")])
        hb.jobs.publish(hb.index.get_document(key), parsed, hb._sha256_file(path))
        return path

    def remove(self, key, folder=False):
        res = self.client.delete(("/api/folders/" if folder else "/api/upload/") + key)
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        return res.json["trash_id"]

    def restore(self, trash_id, status=200):
        res = self.client.post("/api/trash/" + trash_id + "/restore", json={})
        self.assertEqual(res.status_code, status, res.get_data(as_text=True))
        return res.json

    def test_edits_and_history_survive_restore(self):
        fid = self.folder()
        self.doc("a", fid)
        self.doc("b", fid)
        chunk = hb.index.document_chunks("b")[0]["id"]
        hb.index.update_chunk(chunk, "Профилактика")
        hb.index.supersede("a", "b")
        trash_id = self.remove("b")
        self.assertFalse(hb.index.get_document("a")["superseded_by"])
        self.assertIsNone(hb.index.get_document("b"))
        self.assertFalse(hb.index.search("профилактика")["results"])
        # A new edit can reuse the archived edit's row id.
        hb.index.update_chunk(hb.index.document_chunks("a")[0]["id"], "Обновление")
        self.assertEqual(self.restore(trash_id)["id"], "b")
        self.assertEqual(hb.index.get_document("a")["superseded_by"], "b")
        self.assertEqual(hb.index.document_chunks("b")[0]["id"], chunk)
        self.assertTrue(hb.index.document_chunks("b")[0]["edited"])
        self.assertTrue(hb.index.search("профилактика")["results"])
        with hb.index.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM hb_edits").fetchone()[0], 2)
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.restore(trash_id, 404)
        self.assertEqual(self.client.get("/api/trash").json, [])

    @unittest.skipIf(sqlite3.sqlite_version_info < (3, 35), "SQLite без DROP COLUMN")
    def test_autosort_migration_preserves_existing_trash(self):
        fid = self.folder()
        self.doc("a", fid)
        key = self.remove("a")
        with hb.index.connect() as c:
            for table in ("docs", "hb_trash_docs"):
                c.execute(f"ALTER TABLE {table} DROP COLUMN sort_manual")
        hb.index.init_db()
        self.restore(key)
        self.assertFalse(hb.index.get_document("a")["sort_manual"])
        hb.index.move_document("a", fid)
        self.restore(self.remove("a"))
        self.assertTrue(hb.index.get_document("a")["sort_manual"])

    def test_storage_folder_conflict(self):
        self.cfg["mode"] = "storage"
        fid = self.folder()
        child = self.folder("Часть", fid)
        paths = [self.doc("a", fid), self.doc("b", child)]
        trash_id = self.remove(fid, True)
        self.assertTrue(all(not p.exists() for p in paths))
        self.assertFalse(hb.index.list_documents())
        entry, = self.client.get("/api/trash").json
        self.assertEqual((entry["name"], entry["count"], entry["kind"]), ("Книги", 2, "folder"))
        self.assertNotIn("path", entry)
        occupied = self.files / "Книги"
        occupied.mkdir()
        self.restore(trash_id, 409)
        self.assertTrue(occupied.is_dir())
        occupied.rmdir()
        self.assertEqual(self.restore(trash_id)["restored_docs"], 2)
        self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual(hb.index.get_folder(child)["parent_id"], fid)
        self.assertEqual(hb.index.get_document("b")["folder"], child)

    def test_storage_interruption(self):
        self.cfg["mode"] = "storage"
        path = self.doc("first", self.folder())
        # Simulate loss of the process between rename and the database commit.
        key = "a" * 32
        with hb.index.connect() as c:
            trash11._init(c)
            src, dst = trash11._move_intent(hb, c, key, hb.index.get_document("first"), False)
        os.rename(src, dst)
        # In read-only mode recovery itself must not move anything on disk.
        with patch.object(hb, "CONFIG", replace(config, read_only=True)), \
                patch.object(hb.index, "READ_ONLY", True):
            trash11.recover(hb)
            self.assertFalse(path.exists())
            self.assertTrue(dst.is_file())
        trash11.recover(hb)
        self.assertTrue(path.is_file())
        trash_id = self.remove("first")
        with hb.index.connect() as c:
            obj = trash11._entity(c, "doc", "first", trash_id)
            src, dst = trash11._move_intent(hb, c, trash_id, obj, True)
        os.rename(src, dst)
        trash11.recover(hb)
        self.assertFalse(path.exists())
        self.restore(trash_id)
        self.assertTrue(path.is_file())

    def test_missing_parent(self):
        self.cfg["mode"] = "storage"
        parent = self.folder()
        self.doc("a", parent)
        a = self.remove("a")
        f = self.remove(parent, True)
        self.restore(a, 409)
        self.restore(f)
        self.restore(a)
        self.assertTrue(hb.index.get_document("a"))

    def test_upgrade_and_folder_labels(self):
        self.cfg["mode"] = "storage"
        fid = self.folder()
        path = self.doc("a", fid)
        hb.index.update_chunk(hb.index.document_chunks("a")[0]["id"], "Профилактика")
        # Old libraries have neither a label table nor an indexed recycle bin.
        with hb.index.connect() as c:
            c.execute("DROP TABLE hb_labels")
        legacy = self.files / hb.storage.TRASH / "20260101-120000_a.pdf"
        legacy.parent.mkdir()
        legacy.write_bytes(b"legacy")
        with patch.object(hb, "CONFIG", replace(config, read_only=True)), \
                patch.object(hb.index, "READ_ONLY", True):
            self.assertFalse(self.client.get("/api/uploads").json[0]["pinned"])
            self.assertEqual(self.client.get("/api/trash").status_code, 403)
        hb.index.init_db()
        trash11.recover(hb)
        self.assertEqual(self.client.get("/api/trash").json, [])
        label = {"pinned": True, "color": "#123456"}
        for obj in ("doc/a", "folder/" + fid):
            self.assertEqual(self.client.patch("/api/labels/" + obj, json=label).status_code, 200)
        key = self.remove(fid, True)
        self.assertEqual(self.client.patch("/api/labels/doc/a", json={"pinned": False}).status_code, 404)
        hb.index.init_db()
        trash11.recover(hb)
        self.restore(key)
        self.assertTrue(path.is_file())
        self.assertEqual(legacy.read_bytes(), b"legacy")
        self.assertTrue(hb.index.search("профилактика")["results"])
        for route, ident in (("uploads", "a"), ("folders", fid)):
            item = next(r for r in self.client.get("/api/" + route).json if r["id"] == ident)
            self.assertTrue(item["pinned"])
            self.assertEqual(item["color"], label["color"])

    def test_pending_jobs_and_labels(self):
        fid = self.folder()
        self.doc("a", fid)
        with hb.index.connect() as c:
            c.execute("INSERT INTO hb_labels VALUES ('doc','a',1,'#123456')")
        self.assertTrue(hb.jobs.enqueue("a"))
        key = self.remove("a")
        self.assertIsNone(hb.jobs.claim())
        self.restore(key)
        hb.jobs.kick.assert_called_once()
        self.assertEqual(hb.jobs.claim()["doc_id"], "a")
        self.assertEqual(self.client.delete("/api/upload/a").status_code, 400)
        with hb.index.connect() as c:
            self.assertEqual(c.execute("SELECT color FROM hb_labels WHERE object_id='a'").fetchone()[0], "#123456")

    def test_spreadsheet_and_system_folder(self):
        self.cfg["mode"] = "storage"
        fid = hb.storage.ROOTFILES
        hb.index.st_add_folder(fid, None, "Файлы в корне", "", system=True)
        self.assertEqual(self.client.delete("/api/folders/" + fid).status_code, 400)
        source = self.files / "list.csv"
        source.write_text("код;насос\n1;осмотр\n", encoding="utf8")
        hb.index.add_document("csv", fid, source.name, str(source), source.stat().st_size, "Test",
                              rel=source.name, mtime=source.stat().st_mtime)
        hb.ingest("csv")
        grid = self.client.get("/api/docs/csv/grid").json
        self.assertTrue(grid["cells"])
        key = self.remove("csv")
        hb.index.st_delete_folders([fid])
        self.restore(key)
        self.assertEqual(self.client.get("/api/docs/csv/grid").json, grid)
        self.assertEqual(hb.index.get_folder(fid)["rel"], "")

    def test_switch_preserves_backup(self):
        self.doc("a", self.folder())
        self.remove("a")
        hb.index.reset_all()
        self.assertEqual(self.client.get("/api/trash").json, [])
        backup, = self.root.glob("*.before-switch-*.bak")
        with closing(sqlite3.connect(backup)) as c:
            self.assertEqual(c.execute("SELECT name FROM hb_trash").fetchone()[0], "a.pdf")

    def test_read_only(self):
        fid = self.folder()
        self.doc("a", fid)
        trash_id = self.remove("a")
        with patch.object(hb, "CONFIG", replace(config, read_only=True)), \
                patch.object(hb.index, "READ_ONLY", True):
            self.assertEqual(self.client.get("/api/trash").status_code, 403)
            self.restore(trash_id, 403)
            self.assertEqual(self.client.delete("/api/folders/" + fid).status_code, 403)
            res = self.client.patch("/api/labels/folder/" + fid, json={"pinned": True})
            self.assertEqual(res.status_code, 403)
            self.assertFalse(hb.index.list_documents())
        self.assertFalse(hb.index.labels("folder"))
        self.restore(trash_id)

    def test_rename_failure(self):
        self.cfg["mode"] = "storage"
        path = self.doc("a", self.folder())
        with patch.object(trash11.os, "rename", side_effect=PermissionError):
            self.assertEqual(self.client.delete("/api/upload/a").status_code, 400)
        self.assertTrue(hb.index.get_document("a"))
        self.assertTrue(path.is_file())
        self.assertFalse(self.client.get("/api/trash").json)


if __name__ == "__main__":
    unittest.main()
