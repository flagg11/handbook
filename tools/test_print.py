"""Print source data on an isolated SQLite instance. No printer calls."""
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings

with tempfile.TemporaryDirectory() as temp:
    config = settings.load(Path(temp), {})
    with patch.object(settings, "load", return_value=config):
        import app as hb

from docparse import Chunk, Page, ParseResult


class PrintInputs(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.path = Path(sandbox.name)
        for mock in (
            patch.multiple(hb, CONFIG=config, UPLOAD_DIR=str(self.path), _booted=True),
            patch.multiple(hb.index, DB_PATH=str(self.path / 'library.db'), READ_ONLY=False),
            patch.object(hb.storage, 'load', return_value={**hb.storage.DEFAULTS, "configured":True, "mode":"demo"}),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        hb.index.init_db()
        hb.index.seed_folders(hb.classify.FOLDER_TREE)
        self.client = hb.app.test_client()

    def add(self, key, name, data):
        source = self.path / name
        source.write_text(data, 'utf-8')
        hb.index.add_document(key, hb.index.INBOX, name, str(source), source.stat().st_size, 'Test')
        return hb.index.get_document(key)

    def test_sheet_batches(self):
        self.add("c", "rows.csv", '\n'.join(f'насос {n};пуск' for n in range(1, 408)))
        hb.ingest("c")
        hb.index.READ_ONLY = True
        hb.CONFIG = replace(config, read_only=True)
        url = '/api/docs/c/print-data?sheet=1'
        page = self.client.get(url)
        self.assertTrue(page.cache_control.no_store)
        self.assertEqual(page.status_code, 200)
        first = page.json
        second = self.client.get(url + '&first=' + str(first["more"])).json
        self.assertIsNone(second["more"])
        self.assertEqual([r[0] for r in first["rows"] + second["rows"]], list(range(1,408)))
        self.assertEqual(second["rows"][-1][1][0][1], 'насос 407')
        portion = self.client.get(url + '&first=87&last=88').json
        self.assertEqual([r[0] for r in portion["rows"]], [87, 88])
        self.assertEqual(self.client.get(url + '&rev=other').status_code, 409)
        self.assertEqual(self.client.get(url + '&first=80&last=42').status_code, 400)

    def test_table(self):
        doc = self.add("d", "table.pdf", "test")
        result = ParseResult(pages=[Page(1, "text")], chunks=[
            Chunk(None, None, 'Таблица', 1, 1, 'насос', 'text', 'table', [['насос']])
        ])
        hb.jobs.publish(doc, result, hb._sha256_file(doc['path']))
        url = '/api/docs/d/print-data'
        key = self.client.get(url).json["tables"][0]["id"]
        hb.index.update_chunk(key, rows=[['компрессор']])
        self.assertEqual(self.client.get(url + '?table=' + str(key)).json["rows"], [["компрессор"]])
        self.assertEqual(self.client.get(url + '?table=0').status_code, 400)


if __name__ == '__main__':
    unittest.main()
