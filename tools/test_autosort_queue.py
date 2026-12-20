"""Порядок первичной индексации и переносы через Проводник на временной библиотеке."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jobs
import searchindex as db
import sheets
import storage


class AutosortQueue(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        tmp = Path(work.name)
        self.root = tmp / "library"
        self.root.mkdir()
        cfg = dict(storage.DEFAULTS, configured=True, mode="storage", root=str(self.root), auto_sort=True)
        for mock in (patch.multiple(db, DB_PATH=str(tmp / "test.db"), READ_ONLY=False),
                     patch.multiple(storage, _cfg=cfg, state={}, rev=0, on_drop=None, SETTLE_SECONDS=0)):
            mock.start()
            self.addCleanup(mock.stop)
        db.init_db()

    def write(self, rel, text="Проверка смены"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    @staticmethod
    def publish(doc):
        digest = hashlib.sha256(Path(doc["path"]).read_bytes()).hexdigest()
        return jobs.publish(doc, sheets.parse(doc["path"]), digest)

    def test_inbox_scanned_first_with_immediate_worker(self):
        self.write("Входящие/Сводка за ночь.txt")
        self.write("Сводки/Прошлая ночь.txt")
        self.write("Акты/Осмотр.txt")
        dirs, files, failed = storage._walk(self.root)
        first_inbox = dict(sorted(files.items(), key=lambda item: not item[0].startswith("Входящие/")))
        indexed = []

        def submit(key):
            # Даже если обработка успевает завершиться между двумя вызовами submit.
            self.assertTrue(jobs.enqueue(key))
            doc = db.get_document(jobs.claim()["doc_id"])
            requested = self.publish(doc)
            self.assertEqual(requested, doc["folder"] == db.INBOX)
            if requested:
                self.assertCountEqual(indexed, ["Сводки/Прошлая ночь.txt", "Акты/Осмотр.txt"])
            indexed.append(doc["rel"])

        with patch.object(storage, "_walk", return_value=(dirs, first_inbox, failed)):
            self.assertTrue(storage.sync(submit))
        self.assertEqual(len(indexed), 3)
        self.assertEqual(indexed[-1], "Входящие/Сводка за ночь.txt")
        self.assertIsNone(jobs.claim())

    def test_return_during_pause_does_not_schedule_automatic_move(self):
        jobs.control("pause")
        src = self.write("Акты/Акт.txt")
        storage.sync(jobs.enqueue)
        src.rename(self.root / "Входящие" / src.name)
        storage.sync(jobs.enqueue)
        jobs.control("resume")
        doc = db.get_document(jobs.claim()["doc_id"])
        self.assertEqual(doc["folder"], db.INBOX)
        self.assertFalse(doc["want_sort"])

    def test_recovered_inbox_waits_for_examples_and_honours_pause_and_cancel(self):
        self.write("Входящие/Новый.txt")
        storage.sync(jobs.enqueue)
        incoming = jobs.claim()["doc_id"]
        jobs.control("pause")
        jobs.control("recover")
        self.write("Сводки/Образец.txt")
        self.write("Акты/Пропустить.txt")
        storage.sync(jobs.enqueue)
        ids = {d["name"]: d["id"] for d in db.st_docs()}
        cancelled = ids["Пропустить.txt"]
        self.assertTrue(jobs.control("cancel", cancelled))
        self.assertIsNone(jobs.claim())
        jobs.control("resume")
        self.assertEqual(jobs.claim()["doc_id"], ids["Образец.txt"])
        self.assertEqual(jobs.claim()["doc_id"], incoming)
        self.assertIsNone(jobs.claim())
        self.assertTrue(jobs.control("retry", cancelled))
        self.assertEqual(jobs.claim()["doc_id"], cancelled)

    def test_inbox_without_autosort_keeps_fifo(self):
        self.write("Входящие/Первый.txt")
        storage.sync(jobs.enqueue)
        first = db.st_docs()[0]["id"]
        db.st_update_doc(first, want_sort=0)
        self.write("Акты/Второй.txt")
        storage.sync(jobs.enqueue)
        self.assertEqual(jobs.claim()["doc_id"], first)

    def test_existing_inbox_uses_spelling_from_disk(self):
        self.write("входящие/Новый.txt")
        storage.sync(jobs.enqueue)
        doc = db.get_document(jobs.claim()["doc_id"])
        self.assertEqual((doc["folder"], doc["want_sort"]), (db.INBOX, 1))
        self.assertEqual([(f["id"], f["rel"]) for f in db.st_folders()], [(db.INBOX, "входящие")])

    def test_publish_checks_current_request_after_reading(self):
        self.write("Входящие/Файл.txt")
        storage.sync(jobs.enqueue)
        doc = db.get_document(jobs.claim()["doc_id"])
        self.assertTrue(doc["want_sort"])
        db.st_update_doc(doc["id"], want_sort=0)
        self.assertFalse(self.publish(doc))
        self.assertEqual(db.get_document(doc["id"])["status"], "indexed")

    def test_external_rename_keeps_flags_move_clears_them_and_return_stays_in_inbox(self):
        path = self.write("Акты/Файл.txt")
        storage.sync(jobs.enqueue)
        doc = db.get_document(jobs.claim()["doc_id"])
        self.publish(doc)
        key = doc["id"]
        db.move_document(key, doc["folder"], auto=True, confidence=0.8, needs_review=True)
        db.st_update_doc(key, want_sort=1)
        path = path.rename(path.with_name("Сводка.txt"))
        storage.sync(jobs.enqueue)
        renamed = db.get_document(key)
        self.assertEqual((renamed["auto"], renamed["needs_review"], renamed["want_sort"]), (1, 1, 1))
        self.assertFalse(renamed["sort_manual"])
        (self.root / "Сводки").mkdir()
        for folder in ("Сводки", "Входящие"):
            path = path.rename(self.root / folder / path.name)
            if folder == "Входящие":
                (self.root / "Сводки").rmdir()
            storage.sync(jobs.enqueue)
            moved = db.get_document(key)
            self.assertEqual(moved["rel"], f"{folder}/Сводка.txt")
            self.assertEqual((moved["auto"], moved["needs_review"], moved["want_sort"]), (0, 0, 0))
            self.assertEqual(moved["sort_manual"], folder == "Сводки")
            self.assertIsNone(jobs.claim())

    def test_external_parent_folder_rename_does_not_confirm_auto_decision(self):
        self.write("Сводки/Ночь/Файл.txt")
        storage.sync(jobs.enqueue)
        doc = db.get_document(jobs.claim()["doc_id"])
        self.publish(doc)
        db.move_document(doc["id"], doc["folder"], auto=True, confidence=0.8, needs_review=True)
        (self.root / "Сводки").rename(self.root / "Смены")
        storage.sync(jobs.enqueue)
        moved = db.get_document(doc["id"])
        self.assertEqual(moved["rel"], "Смены/Ночь/Файл.txt")
        self.assertEqual((moved["auto"], moved["needs_review"], moved["sort_manual"]), (1, 1, 0))
        self.assertIsNone(jobs.claim())

    def test_external_moves_with_matching_size_and_mtime_keep_correct_index(self):
        for name in ("А", "Б"):
            path = self.write(f"Рапорта/{name}.txt", name)
            os.utime(path, (1700000000, 1700000000))
        storage.sync(jobs.enqueue)
        while row := jobs.claim():
            self.publish(db.get_document(row["doc_id"]))
        docs = db.st_docs()
        (self.root / "Сводки").mkdir()
        for doc in reversed(docs):
            Path(doc["path"]).rename(self.root / "Сводки" / doc["name"])
        # Сначала встречается файл, которому соответствует второй старый документ.
        dirs, files, failed = storage._walk(self.root)
        reverse = {f"Сводки/{d['name']}": files[f"Сводки/{d['name']}"] for d in reversed(docs)}
        with patch.object(storage, "_walk", return_value=(dirs, reverse, failed)):
            storage.sync(jobs.enqueue)
        self.assertIsNone(jobs.claim())
        for doc in docs:
            self.assertEqual(db.get_document(doc["id"])["rel"], f"Сводки/{doc['name']}")


if __name__ == "__main__":
    unittest.main()
