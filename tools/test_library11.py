"""Functional checks for Handbook library actions using disposable data."""
import io
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import test_security as fixtures
import library11

hb = fixtures.hb


class Library(unittest.TestCase):
    setUp = fixtures.Security.setUp

    def test_backfill_for_demo_and_uploaded_files(self):
        example = self.root / "samples"
        example.mkdir()
        sample = example / "old.txt"
        sample.write_text("Старая запись", "utf8")
        hb.index.add_document("old", hb.index.INBOX, sample.name, str(sample),
                              sample.stat().st_size, "Test", sample=True)
        hb.index.set_hash("sample", "")
        with patch.object(hb, "SAMPLES_DIR", str(example)):
            hb._backfill_hashes()
        for key, path in (("sample", self.root / "sample.txt"), ("old", sample)):
            self.assertEqual(hb.index.get_document(key)["sha256"], hb._sha256_file(path))

    def test_shared_labels(self):
        start = self.client.get("/api/status").json["rev"]
        for kind, key, path in (("doc", "sample", "uploads"), ("folder", hb.index.INBOX, "folders")):
            url = f"/api/labels/{kind}/{key}"
            self.assertEqual(self.client.patch(url, json={"pinned":True}).status_code, 200)
            self.assertEqual(self.client.patch(url, json={"color":"#AAbbCC"}).status_code, 200)
            row = next(d for d in self.client.get("/api/"+path).json if d["id"] == key)
            self.assertTrue(row["pinned"])
            self.assertEqual(row["color"], "#aabbcc")
            for invalid in ({"note":"Private"}, {"pinned":"yes"}, {"color":"xyz"}):
                self.assertEqual(self.client.patch(url, json=invalid).status_code, 400)
            self.client.patch(url, json={"pinned":False, "color":""})
            self.assertNotIn(key, hb.index.labels(kind))
        self.assertNotEqual(self.client.get("/api/status").json["rev"], start)
        self.assertEqual(self.client.patch("/api/labels/doc/missing", json={"pinned":True}).status_code, 404)

    def test_archive(self):
        parent = hb.index.create_folder("Техкарты")
        folder = hb.index.create_folder("Проверка", parent["id"])["id"]
        hb.index.move_document("sample", folder)
        copy = self.root/"copy.txt"
        copy.write_text("Копия","utf8")
        hb.index.add_document("copy", folder, "Sample.txt", str(copy), copy.stat().st_size, "Test")
        with self.client.post("/api/download/zip", json={"ids":["sample","copy","sample"]}) as res:
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.cache_control.no_store)
            with zipfile.ZipFile(io.BytesIO(res.data)) as z:
                self.assertEqual(z.namelist(),["Техкарты/Проверка/sample.txt","Техкарты/Проверка/Sample (2).txt"])
                self.assertEqual(z.read(z.namelist()[1]),copy.read_bytes())

    def test_archive_incomplete(self):
        for ids in ([], ["sample","missing"], [1], ["sample"]*(library11.MAX_FILES+1)):
            self.assertEqual(self.client.post("/api/download/zip",json={"ids":ids}).status_code,400)
        with patch.object(library11,"MAX_ARCHIVE",1):
            self.assertEqual(self.client.post("/api/download/zip",json={"ids":["sample"]}).status_code,400)

    def test_eta(self):
        stats = library11.QueueStats()
        rows = [("1","a.pdf"),("2","b.xlsx")]
        self.assertIsNone(stats.estimate(rows)["seconds"])
        with patch.object(library11.time,"monotonic",side_effect=[0,10,12,19]):
            for kind in (".pdf",".xlsx"):
                stats.start("prev")
                stats.finish("prev",kind)
        self.assertEqual(stats.estimate(rows)["seconds"],17)
        self.assertIsNone(stats.estimate(rows,paused=True)["seconds"])
        self.assertEqual(stats.estimate([])["seconds"],0)

    def test_disk_usage(self):
        with patch.object(library11.shutil,"disk_usage",return_value=SimpleNamespace(free=1024,total=2**34)):
            self.assertTrue(self.client.get("/api/status").json["disk_low"])
        with patch.object(library11.shutil,"disk_usage",side_effect=OSError):
            self.assertFalse(library11.disk_low(self.root))


if __name__ == "__main__":
    unittest.main()
