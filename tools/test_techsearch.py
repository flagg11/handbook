"""Technical search contracts checked against an isolated, real SQLite index."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings
import techsearch
import units

with tempfile.TemporaryDirectory() as temp:
    config = settings.load(Path(temp), {})
    with patch.object(settings, "load", return_value=config):
        import app as hb

from docparse import Chunk, Page, ParseResult, Word

db = hb.index


class Units(unittest.TestCase):
    def test_scaling_and_aliases(self):
        for query, key, value in [
            ("0,38 кВ", "voltage", 380), ("1 000 mA", "current", 1),
            ("1,25MW", "power", 1250000), ("1,25мВт", "power", .00125),
            ("+32 °F", "temperature", 0), ("273,15 K", "temperature", 0),
            ("100 кПа", "pressure", 100000), ("4 бар", "pressure", 400000),
            ("1 л/с", "flow", .001), ("3,6 м3/ч", "flow", .001),
            ("1800 rpm", "rotation", 1800), ("60 об/с", "rotation", 3600),
            ("Ø20 мм", "diameter", .02), ("толщина 3 cm", "thickness", .03),
            ("15 Н·м", "torque", 15), ("2 см²", "area", .0002),
        ]:
            with self.subTest(query=query):
                (c,), rest = units.parse_query(query)
                self.assertEqual((c.key, c.low, c.high, rest), (key, value, value, ""))

    def test_intervals_and_tolerances(self):
        for query, op, low, high in [
            ("220 В ± 10%", "±", 198, 242), ("220 ± 10% В", "±", 198, 242),
            ("0,22 кВ +/- 10 В", "±", 210, 230), ("22±2 °C", "±", 20, 24),
            ("от −40 до +60 °С", "range", -40, 60), ("0,4..0,6 МПа", "range", 4e5, 6e5),
            ("220 В – 0,38 кВ", "range", 220, 380), ("не менее 5 А", ">=", 5, 5),
            ("≥7.5кВт", ">=", 7500, 7500), ("<2 А", "<", 2, 2),
        ]:
            with self.subTest(query=query):
                (c,), _ = units.parse_query(query)
                self.assertEqual((c.op, c.low, c.high), (op, low, high))
        for query in ("20–10 А", "220 В ± -5%", "1 м " * 13):
            with self.assertRaises(ValueError):
                units.parse_query(query)

    def test_ordinary_queries_remain_ordinary(self):
        for q in ('2.5.2.2', '1 в 2 раза', '2026 г.', 'ветер более 15 м/с',
                  'насос -демонтаж', 'id:ПР-120', 'ПР-120В', '12 Вт/м²', '20 кВт·ч',
                  '"380 В"', 'title:"Паспорт 380 В"', 'is:table', 'type:xlsx'):
            self.assertEqual(techsearch.plan(q, {}), ([], q), q)
        for opts in ({"case":"1"}, {"exact":"1"}, {"tech":"0"}):
            self.assertEqual(techsearch.plan("380 В", opts), ([], "380 В"))
        for q in ("380В 16А", "380 в 16 а", "380 В,16 А"):
            self.assertEqual([v.key for v in techsearch.plan(q, {})[0]], ["voltage", "current"])
        for header in ("Сумма с НДС", "R, м²·°С/Вт", "Ток, А / мА"):
            self.assertIsNone(units.header_unit(header), header)


class TechnicalSearch(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        for mock in (
            patch.multiple(hb, CONFIG=config, UPLOAD_DIR=str(self.root), _booted=True),
            patch.multiple(db, DB_PATH=str(self.root/"index.db"), READ_ONLY=False),
            patch.object(hb.storage, "load", return_value=dict(hb.storage.DEFAULTS, configured=True, mode="demo")),
            patch.object(hb.jobs, "kick"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.client = hb.app.test_client()
        self.client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"
        db.init_db()
        db.seed_folders(hb.classify.FOLDER_TREE)

    def search(self, q, **params):
        response = self.client.get("/api/search", query_string=dict(q=q, **params))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()

    def add(self, name, key="a", contents="fixture"):
        path = self.root/name
        path.write_text(contents, encoding="utf-8")
        db.add_document(key, db.INBOX, path.name, str(path), path.stat().st_size, "Test")
        return db.get_document(key)

    def text(self, body, key="a"):
        doc = self.add("Паспорт " + key + ".pdf", key)
        parsed = ParseResult(pages=[Page(1, "ocr")], chunks=[Chunk("2.1", None, "Привод", 1, 1, body, "ocr")])
        hb.jobs.publish(doc, parsed, hb._sha256_file(doc["path"]))
        return parsed

    def csv(self, contents):
        self.add("Каталог приводов.csv", contents=contents)
        hb.ingest("a")
        self.assertEqual(db.get_document("a")["status"], "indexed")

    def test_one_row_per_model_and_separate_mentions(self):
        self.csv("Модель;Напряжение, В;Ток, А;Мощность, кВт\n"
                 "ПР-101;220;16;2,2\nПР-102;380;25;11\nПР-103;380;16;7,5\n")
        res = self.search("380 В 16 А")
        self.assertEqual((res["total"], res["tech"]["partial_total"]), (1, 2))
        hit, = res["results"]
        self.assertEqual((hit["model"], hit["address"], hit["relation"]), ("ПР-103", "B4", "exact"))
        self.assertEqual(hit["related"], [dict(name="Мощность", raw="7,5 кВт")])
        self.assertEqual([m["address"] for m in hit["matches"]], ["B4", "C4"])
        self.assertEqual(self.search("0,38 кВ 16000 мА ≥7,5 кВт")["total"], 1)
        self.assertEqual(self.search("Ток >16 А is:table type:csv")["results"][0]["model"], "ПР-102")
        self.assertEqual(self.search("380 В type:pdf")["total"], 0)
        self.assertEqual(self.search("220 В 25 А")["total"], 0)
        partial = self.search("220 В 25 А", partial="1")
        self.assertEqual({r["model"] for r in partial["results"]}, {"ПР-101", "ПР-102"})
        mention, = self.search("220 В 25 А", mentions="1")["results"]
        self.assertEqual(mention["model"], "")
        self.assertEqual([m["address"] for m in mention["matches"]], ["B2", "C3"])

    def test_named_model_columns(self):
        self.csv("Параметр;АВ-101;АВ-102\nНапряжение, В;220;380\nТок, А;16;25\n")
        hit, = self.search("380 В 25 А")["results"]
        self.assertEqual(hit["model"], "АВ-102")
        self.assertEqual([m["address"] for m in hit["matches"]], ["C2", "C3"])
        self.assertEqual(self.search("380 В 16 А")["total"], 0)

    def test_title_above_header_and_ordinal_column(self):
        self.csv("Двигатели трёхфазные;;;\n№ п/п;Тип;Мощность, кВт;Ток, А\n1;АИР-100;11;22\n")
        hit, = self.search("11 кВт 22 А")["results"]
        self.assertEqual(hit["model"], "АИР-100")

    def test_only_data_cells_inherit_row_units(self):
        self.csv("№;Параметр;Ед. изм.;Значение\n1;Напряжение;В;380\n")
        self.assertEqual(self.search("1 В")["total"], 0)
        self.assertEqual(self.search("380 В")["results"][0]["address"], "D2")

    def test_only_matching_column_supplies_context(self):
        self.csv("Тип рельса;Боковой износ, мм;Вертикальный износ, мм\nР65;до 15;до 10\n")
        self.assertEqual(self.search("боковой износ до 15 мм")["total"], 1)
        self.assertEqual(self.search("вертикальный износ до 10 мм")["total"], 1)
        self.assertEqual(self.search("боковой износ до 10 мм")["total"], 0)

    def test_converted_nominal_range_and_limits(self):
        self.text("Привод К-1 0,38 кВ\nПривод К-2 380 В\nРегулятор 220 В ±10%\n"
                  "Давление 0,35–0,55 МПа\nТок не более 28 А\nДиаметр 20 мм\nТолщина 2 см")
        self.assertEqual([r["relation"] for r in self.search("380 В")["results"]], ["exact", "converted"])
        self.assertEqual(self.search("230 В")["results"][0]["relation"], "tolerance")
        self.assertEqual(self.search("243 В")["total"], 0)
        self.assertEqual(self.search("450 кПа")["results"][0]["matches"][0]["raw"], "0,35–0,55 МПа")
        self.assertEqual(self.search("350–550 кПа")["total"], 1)
        self.assertEqual(self.search("450–600 кПа")["total"], 0)
        self.assertEqual(self.search("16 А")["total"], 0)
        self.assertEqual(self.search("28 А")["tech"]["mention_total"], 1)
        self.assertEqual(self.search("≤28 А")["total"], 1)
        self.assertEqual(self.search("<28 А")["total"], 0)
        self.assertEqual(self.search("≥20 А")["total"], 0)
        self.assertEqual(self.search("20 мм")["total"], 2)
        self.assertEqual(self.search("диаметр 20 мм")["total"], 1)
        self.assertEqual(self.search("толщина 2 см")["total"], 1)

    def test_structured_spec_and_ambiguous_prose(self):
        self.text("Привод ПР-210\nНапряжение питания 0,38 кВ\nНоминальный ток 16 А\n"
                  "ПР-211\nНапряжение 220 В\nТок 25 А\n"
                  "Ранее К-1 220 В, сейчас К-2 16 А\n")
        self.assertEqual(self.search("380 В 16 А")["results"][0]["model"], "ПР-210")
        self.assertEqual(self.search("220 В 25 А")["results"][0]["model"], "ПР-211")
        self.assertEqual(self.search("220 В 16 А")["total"], 0)
        self.assertEqual(self.search("380 В 25 А")["total"], 0)

    def test_correct_table_page_and_manual_edit(self):
        doc = self.add("Скан.pdf")
        rows = [["Параметр", "Значение", "Ед."], ["Давление", "0,35–0,55", "МПа"]]
        geometry = [dict(page=n, r0=n-1, r1=n, box=[0,0,1,1]) for n in (1,2)]
        parsed = ParseResult(pages=[Page(1, "ocr"), Page(2, "ocr")], chunks=[
            Chunk(None, None, "Таблица", 1, 2, "Давление", "ocr", "table", rows, geometry)])
        hb.jobs.publish(doc, parsed, hb._sha256_file(doc["path"]))
        hit, = self.search("450 кПа is:ocr")["results"]
        self.assertEqual((hit["table_row"], hit["page"], hit["matches"][0]["col"]), (2, 2, 2))
        db.update_chunk(hit["chunk_id"], rows=[rows[0],["Давление", "0,65", "МПа"]])
        self.assertEqual(self.search("450 кПа")["total"], 0)
        self.assertEqual(self.search("650 кПа is:edited")["total"], 1)

    def test_numeric_hyphen_in_original_page_words(self):
        doc = self.add("Карта.pdf")
        words = [Word(1, s, 0, 0, .1, .1) for s in ("ПР\xad210", "600\xad700", "мм")]
        parsed = ParseResult(pages=[Page(1, "text", words=words)], chunks=[
            Chunk(None, None, "Расстояние", 1, 1, "ПР210 600700 мм", "text")])
        hb.jobs.publish(doc, parsed, hb._sha256_file(doc["path"]))
        hit, = self.search("650 мм")["results"]
        self.assertEqual(hit["model"], "ПР-210")
        self.assertEqual(hit["matches"][0]["raw"], "600-700 мм")
        self.assertEqual(len(hit["matches"][0]["boxes"]), 2)
        self.assertEqual(self.search("600700 мм")["total"], 0)
        db.update_chunk(hit["chunk_id"], "Исправлено 600700 мм")
        self.assertEqual(self.search("650 мм")["total"], 0)
        self.assertEqual(self.search("600700 мм")["total"], 1)

    def test_existing_index_republish_and_trash(self):
        parsed = self.text("Насос 1000 В")
        doc = db.get_document("a")
        chunk = db.document_chunks("a")[0]["id"]
        db.update_chunk(chunk, "Насос 2000 В")
        hb.jobs.publish(doc, parsed, hb._sha256_file(doc["path"]))
        self.assertEqual(self.search("1 кВ")["total"], 0)
        self.assertEqual(self.search("2 кВ is:edited")["total"], 1)
        removed = self.client.delete("/api/upload/a").json["trash_id"]
        self.assertEqual(self.search("2 кВ")["total"], 0)
        self.assertEqual(self.client.post("/api/trash/" + removed + "/restore", json={}).status_code, 200)
        self.assertEqual(self.search("2 кВ")["total"], 1)
        Path(doc["path"]).unlink()
        with db.connect() as con:
            con.executescript("DROP TABLE hb_tech_values; DROP TABLE hb_tech_items; DROP TABLE hb_tech_index;")
        with patch.object(db, "READ_ONLY", True):
            self.assertIn("results", self.search("насос"))
            self.assertEqual(self.client.get("/api/search", query_string={"q":"2 кВ"}).status_code, 400)
        db.init_db()
        db.init_db()
        with patch.object(db, "READ_ONLY", True):
            self.assertEqual(self.search("2 кВ is:edited")["total"], 1)
        db.delete_document("a")
        with db.connect() as con:
            for table in ("hb_tech_values", "hb_tech_items", "hb_tech_index"):
                self.assertEqual(con.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)

    def test_literal_path_filters_escaping_and_ordinary_parity(self):
        self.text('Двигатель <script> 1000 В')
        for q in ('двигатель', '2.1', 'id:Паспорт', '"1000 В"', 'насос -замена', 'is:ocr'):
            self.assertEqual(self.search(q), self.search(q, tech="0"))
        for params in ({"tech":"0"}, {"case":"1"}, {"exact":"1"}):
            self.assertNotIn("tech", self.search("1 кВ", **params))
        res = self.search('двигатели 1 кВ title:"Паспорт" is:ocr')
        self.assertEqual(res["total"], 1)
        self.assertIn("&lt;script&gt;", res["results"][0]["snippet"])
        self.assertEqual(self.search("1 кВ -двигатель")["total"], 0)
        self.assertEqual(self.search("1 кВ is:table")["total"], 0)
        self.assertEqual(self.search("1 кВ", folder="absent")["total"], 0)
        self.assertEqual(self.client.get("/api/search", query_string={"q":"10–5 А"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
