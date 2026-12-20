"""Functional policy checks on a disposable, offline, synthetic library."""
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
    cfg = settings.load(Path(tmp), {})
    with patch.object(settings, "load", return_value=cfg):
        import app as hb


class Security(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = root = Path(work.name)
        self.db = root / "index.sqlite"
        self.cfg = dict(hb.storage.DEFAULTS, configured=True, mode="demo", root=str(root))
        for mock in (
            patch.multiple(hb, CONFIG=cfg, UPLOAD_DIR=str(root), _booted=True),
            patch.multiple(hb.index, DB_PATH=str(self.db), READ_ONLY=False),
            patch.object(hb.storage, "load", return_value=self.cfg),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        hb.index.init_db()
        hb.index.seed_folders(hb.classify.FOLDER_TREE)
        self.client = hb.app.test_client()
        self.client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"
        source = root / "sample.txt"
        source.write_text("Документация процесса", "utf8")
        hb.index.add_document("sample", hb.index.INBOX, source.name, str(source),
                              source.stat().st_size, "Test")
        hb.ingest("sample")
        self.assertEqual(hb.index.get_document("sample")["status"], "indexed")

    def test_read_only(self):
        hb.CONFIG = replace(cfg, read_only=True)
        hb.index.READ_ONLY = True
        hb._booted = False
        with patch.object(hb, "activate") as activate, patch.object(hb.jobs, "control") as control:
            for url in ("/", "/api/config", "/api/status", "/api/uploads",
                        "/api/docs/sample/meta", "/api/search?q=процесса", "/files/sample"):
                with self.client.get(url) as res:
                    self.assertEqual(res.status_code, 200, url)
                    self.assertTrue(res.cache_control.no_store)
                    self.assertIn("frame-ancestors 'none'", res.headers["Content-Security-Policy"])
            self.assertTrue(self.client.get("/api/search?q=процесса").json["results"])
            activate.assert_not_called()
            control.assert_not_called()
        with hb.index.connect() as c:
            self.assertEqual(c.execute("PRAGMA query_only").fetchone()[0], 1)
        with hb.app.test_request_context():
            from flask import url_for
            for rule in hb.app.url_map.iter_rules():
                for method in rule.methods - hb.SAFE:
                    path = url_for(rule.endpoint, **{k: 1 for k in rule.arguments})
                    with self.subTest(operation=rule.endpoint, method=method):
                        if rule.endpoint == "download_zip":
                            with self.client.post(path, json={"ids": ["sample"]}) as res:
                                self.assertEqual(res.status_code, 200)
                                self.assertTrue(res.data.startswith(b"PK"))
                        else:
                            self.assertEqual(self.client.open(path, method=method, json={}).status_code, 403)

    def test_network_settings(self):
        for proxy, peer in [(True, "127.0.0.1"), (False, "192.0.2.10")]:
            hb.CONFIG = replace(cfg, behind_proxy=proxy)
            self.client.environ_base["REMOTE_ADDR"] = peer
            config = self.client.get("/api/config").json
            self.assertFalse(config["local"])
            self.assertEqual(config["root"], "")
            diag = self.client.get("/api/diagnostics")
            self.assertEqual(diag.status_code, 200)
            self.assertEqual(set(diag.json["ocr"]), {"engine"})
            with patch.object(hb, "PAGES_DIR", str(self.root/"pages")), patch.object(hb, "FIGS_DIR", str(self.root/"fig")):
                self.assertEqual(self.client.post("/api/diagnostics").status_code, 403)
                self.assertEqual(self.client.post("/api/diagnostics", headers={"X-Clear":"pages"}).status_code, 200)
            with patch.object(hb.storage, "save") as save, patch.object(hb.docparse, "OCR_ENABLED", True):
                self.assertEqual(self.client.patch("/api/config", json={"ocr": True}).status_code, 200)
                save.assert_called_once_with(ocr=True)
                self.assertEqual(self.client.post("/api/setup/reset").status_code, 403)
            with patch.object(hb.jobs, "kick"), patch.object(hb.jobs, "control", return_value=True) as control:
                self.assertEqual(self.client.post("/api/jobs", json={"action":"pause"}).status_code, 200)
                control.assert_called_once_with("pause", None)
            with patch.object(hb.storage, "active", return_value=True), patch.object(hb.storage, "sync", return_value=False):
                self.assertEqual(self.client.post("/api/storage/rescan", json={}).status_code, 200)

    def test_web_origin(self):
        for origin in ("https://other.invalid", "http://localhost:2000"):
            res = self.client.patch("/api/config", json={"ocr":False}, headers={"Origin":origin})
            self.assertEqual(res.status_code, 403)
        with patch.object(hb.storage, "save"), patch.object(hb.docparse, "OCR_ENABLED", True):
            res = self.client.patch("/api/config", json={"ocr":True}, headers={"Origin":"http://localhost"})
            self.assertEqual(res.status_code, 200)

    def test_switch(self):
        with patch.object(hb.index, "_backup_before_switch", side_effect=OSError):
            with self.assertRaises(OSError):
                hb.index.reset_all()
        self.assertIsNotNone(hb.index.get_document("sample"))
        hb.index.reset_all()
        backup, = self.root.glob("*.before-switch-*.bak")
        with patch.object(hb.index, "DB_PATH", str(backup)):
            self.assertIsNotNone(hb.index.get_document("sample"))

    def test_auth_policy(self):
        hb.CONFIG = replace(cfg, auth=True)
        with hb.app.test_request_context():
            from flask import url_for
            for rule in hb.app.url_map.iter_rules():
                for method in rule.methods - {"OPTIONS", "HEAD"}:
                    path = url_for(rule.endpoint, **{k: 1 for k in rule.arguments})
                    with self.subTest(operation=rule.endpoint, method=method):
                        self.assertEqual(self.client.open(path, method=method).status_code, 401)

    def test_restore(self):
        snapshot = self.root / "backup.db"
        # Include a manual correction, separate from the source file.
        from docparse import Page, Chunk, ParseResult
        doc = hb.index.get_document("sample")
        result = ParseResult(pages=[Page(1, "text")], chunks=[Chunk(None, None, "", 1, 1, "Абзац", "text")])
        hb.jobs.publish(doc, result, doc["sha256"])
        key = hb.index.document_chunks("sample")[0]["id"]
        hb.index.update_chunk(key, text="Исправленный абзац")
        with hb.index.connect() as src, closing(sqlite3.connect(snapshot)) as dst:
            src.backup(dst)
        restored = self.root / "restored.db"
        with closing(sqlite3.connect(snapshot)) as src, closing(sqlite3.connect(restored)) as dst:
            src.backup(dst)
        with patch.object(hb.index, "DB_PATH", str(restored)):
            hb.index.init_db()
            self.assertTrue(hb.index.search("исправленный")["results"])
            with hb.index.connect() as c:
                self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertGreater(c.execute("SELECT COUNT(*) FROM hb_edits").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
