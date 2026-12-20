"""Functional tests for table projection, export and source coordinates."""
import io
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings

with tempfile.TemporaryDirectory() as temp:
    config = settings.load(Path(temp), {})
    with patch.object(settings, "load", return_value=config):
        import app as hb

from docparse import Chunk, Page, ParseResult


class TableViewTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        for mock in (
            patch.multiple(hb, CONFIG=config, UPLOAD_DIR=str(self.root), _booted=True),
            patch.multiple(hb.index, DB_PATH=str(self.root/"library.db"), READ_ONLY=False),
            patch.object(hb.storage, "load", return_value={**hb.storage.DEFAULTS, "configured":True, "mode":"demo"}),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        hb.index.init_db()
        hb.index.seed_folders(hb.classify.FOLDER_TREE)
        self.client = hb.app.test_client()
        self.url = "/api/docs/test/table-view"

    def get(self, **args):
        return self.client.get(self.url, query_string=args)

    def add(self, path):
        hb.index.add_document("test", hb.index.INBOX, path.name, str(path), path.stat().st_size, "Test")
        return hb.index.get_document("test")

    def csv(self):
        path = self.root/"Лист.csv"
        path.write_text("Модель;Код;Ток\n" + "\n".join(
            f"Узел {n};{n:04d};{202-n},5" for n in range(1,202)), encoding="utf-8")
        self.add(path)
        hb.ingest("test")
        self.assertEqual(hb.index.get_document("test")["status"], "indexed")

    def test_sort_filters_and_selection_work_across_windows(self):
        self.csv()
        hb.index.READ_ONLY = True
        hb.CONFIG = replace(config, read_only=True)
        result = self.get(sheet=1, sort=3).json
        self.assertEqual(result["total"], 202)
        self.assertEqual(len(result["rows"]), 81)
        self.assertEqual(result["rows"][0]["cells"], ["Модель", "Код", "Ток"])
        self.assertEqual(result["rows"][1]["number"], 202)
        self.assertEqual(result["rows"][1]["cells"][2], "1,5")
        self.assertEqual(self.get(sheet=1, sort=3, dir="desc").json["rows"][1]["number"], 2)
        window = self.get(sheet=1, row=179).json
        self.assertEqual(window["start"], 160)
        self.assertEqual(window["rows"][0]["number"], 1)
        selected = self.get(sheet=1, sort=3, format="range", r1=80, r2=83, c1=1, c2=2).json["rows"]
        self.assertEqual(selected, [[f"Узел {n}", f"{n:04d}"] for n in (123,122,121,120)])
        found = self.get(sheet=1, q="УЗЕЛ", filters=json.dumps({"2":"0201", "3":"1,5"})).json
        self.assertEqual([r["number"] for r in found["rows"]], [1,202])
        self.assertEqual(self.get(sheet=1, q="НЕ НАЙДЕНО", header=0).json["total"], 0)
        self.assertEqual(self.get(sheet=1, header=0, sort=3).json["rows"][0]["number"], 202)
        self.assertEqual(self.get(sheet=1, rev="changed").status_code, 409)

    def test_sparse_columns_and_safe_excel(self):
        path = self.root/"Насосы.xlsx"
        book = openpyxl.Workbook()
        ws = book.active
        for i in range(1, 21):
            ws.cell(1, i, "Поле " + str(i))
        ws["XFD1"] = "Цена"
        ws["A350"] = "00013"
        ws["B350"] = "=1+2"
        ws["XFD350"] = 32.5
        book.save(path)
        self.add(path)
        hb.ingest("test")
        data = self.get(sheet=1, col=16384, pin=2).json
        self.assertEqual([col["number"] for col in data["columns"]], [1, 2, 19, 20, 16384])
        self.assertEqual(data["rows"][1]["number"], 350)
        self.assertEqual(data["rows"][1]["cells"][-1], "32.5")
        result = self.get(sheet=1, format="xlsx")
        self.assertEqual(result.status_code, 200)
        with io.BytesIO(result.data) as exported:
            values = openpyxl.load_workbook(exported).active
            self.assertEqual(values["A2"].value, "00013")
            self.assertEqual((values["B2"].value, values["B2"].data_type), ("=1+2", "s"))
            self.assertEqual(values["U2"].value, 32.5)
        self.assertTrue(result.cache_control.no_store)

    def test_multi_page_table_and_edit_conflict(self):
        path = self.root/"Паспорт.pdf"
        path.write_bytes(b"synthetic")
        doc = self.add(path)
        data = [["Марка", "Код"],["К-10", "20"],["А-31","12"]]
        geom = [dict(page=n, r0=a, r1=b, box=[0,0,1,1]) for n,a,b in [(1,0,2),(2,2,3)]]
        result = ParseResult(pages=[Page(1,"text"), Page(2,"text")], chunks=[
            Chunk(None,None,"Таблица 1",1,2,"марка код","text","table",data,geom)])
        hb.jobs.publish(doc, result, hb._sha256_file(doc["path"]))
        key = hb.index.document_chunks("test")[0]["id"]
        view = self.get(table=key, sort=2).json
        self.assertEqual((view["rows"][1]["number"],view["rows"][1]["page"]), (3,2))
        self.assertEqual(self.get(table=key, format="range", sort=2, r1=2, r2=2).json["rows"], [["А-31","12"]])
        hb.index.update_chunk(key, rows=[["Марка", "Код"],["К-10","25"]])
        self.assertEqual(self.get(table=key, version=view["version"]).status_code, 409)
        self.assertEqual(self.get(table=key).json["rows"][1]["cells"][1], "25")

    def test_export_rejects_truncation_and_limits_only_interactive_output(self):
        path = self.root/"Артикулы.csv"
        path.write_text("Код;Текст\n1;" + "x"*32768 + "\n" +
                        "\n".join(f"{n};ok" for n in range(2, 25001)), encoding="utf-8")
        self.add(path)
        hb.ingest("test")
        self.assertEqual(self.get(sheet=1, format="range").status_code, 400)
        self.assertEqual(self.get(sheet=1, format="range", r2=2).json["rows"][1][1], "x"*32768)
        result = self.get(sheet=1, format="xlsx")
        self.assertEqual(result.status_code, 400)
        self.assertIn("32 767", result.json["error"])
        self.assertEqual(self.get(sheet=1, format="xlsx", r1=3, r2=4).status_code, 200)

    def test_bad_arguments(self):
        self.csv()
        for args in [{},{"table":"0","sheet":1},{"filters":"[]","sheet":1},{"sheet":"x"},
                     {"sheet":1,"format":"range","r1":42,"r2":11},{"sheet":1,"pin":7}]:
            with self.subTest(args=args):
                self.assertEqual(self.get(**args).status_code, 400)
        self.assertEqual(self.get(sheet=2).status_code, 404)


if __name__ == "__main__":
    unittest.main()
