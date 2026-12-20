"""Autosort checks on XLSX files and synthetic document fragments in disposable storage."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings

with tempfile.TemporaryDirectory() as temp:
    config = settings.load(Path(temp), {})
    with patch.object(settings, "load", return_value=config):
        import app as hb

db = hb.index


def traffic(day):
    return [
        ("Дата", "Участок", "Отправлено поездов", "Средний простой", "Выполнение плана"),
        (f"{day}.12.2026", f"Депо №{day}", 23 + day, 41 - day, 80 + day),
    ]


def staff(day):
    return [
        ("Дата", "Фамилия сотрудника", "Причина вызова", "Должность", "Подпись"),
        (f"{day}.12.2026", "Иванов", "Замена", "Диспетчер", day),
    ]


def write_book(path, rows, sheet="Лист1"):
    wb = Workbook()
    wb.active.title = sheet
    for row in rows or (("Дата", "Количество"), ("20.12.2026", 51)):
        wb.active.append(row)
    wb.save(path)
    wb.close()


class AutosortTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "files"
        self.root.mkdir()
        storage = dict(hb.storage.DEFAULTS, configured=True, mode="storage", auto_sort=True, root=str(self.root))
        for mock in (
            patch.multiple(hb, CONFIG=config, UPLOAD_DIR=str(self.root), _booted=True,
                           PAGES_DIR=str(self.root.parent / "pages"), FIGS_DIR=str(self.root.parent / "figs")),
            patch.multiple(db, DB_PATH=str(self.root.parent / "index.db"), READ_ONLY=False),
            patch.object(hb.storage, "load", return_value=storage),
            patch.multiple(hb.storage, state={}, rev=0, on_drop=None, SETTLE_SECONDS=0),
            patch.object(hb.library, "queue_stats", hb.library.QueueStats()),
            patch.object(hb.jobs, "kick"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.client = hb.app.test_client()
        self.client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"
        db.init_db()
        (self.root / "Входящие").mkdir()
        db.st_add_folder(db.INBOX, None, "Входящие", "Входящие", system=True)

    def folder(self, name, parent=None):
        key = "d-" + uuid4().hex[:12]
        rel = db.get_folder(parent)["rel"] + "/" + name if parent else name
        (self.root / rel).mkdir()
        db.st_add_folder(key, parent, name, rel)
        return key

    def book(self, name, folder=db.INBOX, rows=None, sheet="Лист1"):
        key = "s-" + uuid4().hex[:12]
        path = self.root / db.get_folder(folder)["rel"] / (name + ".xlsx")
        write_book(path, rows, sheet)
        stat = path.stat()
        db.add_document(key, folder, path.name, str(path), stat.st_size, "Test",
                        rel=path.relative_to(self.root).as_posix(), mtime=stat.st_mtime)
        hb.jobs.publish(db.get_document(key), hb.sheets.parse(str(path)), hb._sha256_file(path))
        self.addCleanup(hb.classify.forget, key)
        return key

    def indexed_docx(self, name, text, folder=db.INBOX):
        """Only the index is read when suggesting destinations for a parsed file."""
        key = "s-" + uuid4().hex[:12]
        path = self.root / db.get_folder(folder)["rel"] / (name + ".docx")
        db.add_document(key, folder, path.name, str(path), len(text), "Test")
        parsed = hb.docparse.ParseResult(pages=[hb.docparse.Page(1, "text")],
            chunks=[hb.docparse.Chunk(None, None, "", 1, 1, text, "text")])
        hb.jobs.publish(db.get_document(key), parsed, key)
        self.addCleanup(hb.classify.forget, key)
        return key

    def chronicle_folders(self):
        night = self.folder("Ночные сводки")
        acts = self.folder("акты по хроникам")
        case = self.folder("Хроника 8124 от 12.06.2026 Лунобережная", acts)
        reports = self.folder("рапорта")
        for name, station in (("23.Акт_Хр.№815.ЛДМ АЛ", "Клёновый берег"),
                              ("31.Акт_по_Хр_№4400 МЛ", "Медовый мост"),
                              ("67.Акт_ №9127.Золотые ворота", "Золотые ворота"),
                              ("03.Хроника_№4571 от 19.11.2025", "Дальний луг")):
            self.indexed_docx(name, "Комиссия рассмотрела материалы по случаю задержки движения "
                              f"поездов на станции {station}. После осмотра рельсовой цепи сняты ограничения.", acts)
        return night, acts, case, reports

    def test_numbered_acts_and_chronicles_belong_in_the_parent_folder(self):
        _, acts, _, _ = self.chronicle_folders()
        for name, station in (("62.Акт_ №8025.Северный сад МЛ", "Северный сад"),
                              ("18.Акт_по_Хр_№7253_ЦП ЛДМ (Sample)", "Сиреневый бор"),
                              ("04.Хроника_№ 6831 от 10.02.2026", "Янтарная роща"),
                              ("03.АЛ Лесоречная Хр_№8412", "Лесоречная")):
            with self.subTest(name=name):
                key = self.indexed_docx(name, "Комиссия рассмотрела материалы по случаю задержки движения "
                                        f"поездов на станции {station}. После ремонта светофора восстановлено питание.")
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], acts, result)
                self.assertFalse(result["review"])
                self.assertEqual(result["candidates"][0]["folder"], acts)
                self.assertTrue(result["candidates"][0]["reason"])

    def test_another_chronicle_number_cannot_use_an_identical_form_as_proof(self):
        _, acts, case, _ = self.chronicle_folders()
        form = ("Комиссия рассмотрела материалы по случаю задержки движения поездов на станции. "
                "После ремонта светофора восстановлено питание.")
        self.indexed_docx("Акт по хронике №8124 Лунобережная", form, case)
        key = self.indexed_docx("31.Акт_по_Хр_№3859 АЛ", form)
        result = hb.classify.classify_document(key)
        self.assertEqual(result["folder"], acts, result)

    def test_chronicle_does_not_absorb_unrelated_files(self):
        night, _, _, reports = self.chronicle_folders()
        incoming = [
            (self.book("Сводка за ночь 20.12.2026"), night),
            (self.indexed_docx("Рапорт о проверке акта по хронике №8412", "Рапорт начальнику смены"), reports),
            (self.indexed_docx("Документ1", "Комиссия рассмотрела материалы по случаю задержки движения "
                               "поездов. Список пассажиров для передачи в управление."), db.INBOX),
            (self.indexed_docx("План хранения ХР", "Описание резервного хранилища"), db.INBOX),
            (self.indexed_docx("Акт приёмки мебели", "Акт приёмки мебели по договору поставки"), db.INBOX),
            (self.indexed_docx("Акт №651 приёмки мебели", "Сведения о поставке товара"), db.INBOX),
        ]
        for key, expected in incoming:
            with self.subTest(name=db.get_document(key)["name"]):
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)

    def test_chronicle_id_and_act_subject_delimit_competing_folders(self):
        night, acts, case, _ = self.chronicle_folders()
        self.folder("Акты")
        self.folder("Сводки")
        acceptance = self.folder("Акты приёмки")
        for name, expected in (("04.Хроника №8124 от 12.06.2026 Лунобережная", case),
                               ("12.Акт_Хр.№9352", acts),
                               ("Сводка за ночь 20.12.2026", night),
                               ("Акт №651 приёмки мебели", acceptance),
                               ("62.Акт приёмки материалов №8025", acceptance)):
            with self.subTest(name=name):
                key = self.indexed_docx(name, "Утверждено начальником службы")
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)

    def test_one_numbered_example_and_partial_text_support_the_same_destination(self):
        acts = self.folder("Акты по хроникам")
        self.folder("Хроника 1056 от 01.04.2026", acts)
        self.indexed_docx("03.Акт_Хр.№1987.Южный парк", "Комиссия рассмотрела случай задержки движения. "
                          "Сняты ограничения на движение поездов после восстановления питания.", acts)
        key = self.indexed_docx("21.Лесная Хр_№2457", "Комиссия рассмотрела случай задержки движения. "
                                 "После осмотра пути и проверки сигналов восстановлено движение поездов.")
        result = self.client.get(f"/api/docs/{key}/suggestions").get_json()
        self.assertEqual(result["folder"], acts, result)
        self.assertFalse(result["review"])
        self.assertIn("похожий текст", result["reason"])
        self.assertEqual(db.get_document(key)["folder"], db.INBOX)

    def test_identical_series_with_different_document_numbers_stay_separate(self):
        parent = self.folder("Акты по хроникам")
        child = self.folder("Хроника №7082", parent)
        for number in (4035, 4036):
            self.indexed_docx(f"Хроника №{number}", "Уведомление", parent)
        for number, expected in ((7082, child), (7083, parent)):
            with self.subTest(number=number):
                key = self.indexed_docx(f"01.Хроника_№{number}", "Уведомление")
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)

    def test_initial_scan_and_bulk_sort_use_indexed_examples(self):
        for folder, rows in (("Север", traffic), ("Юг", staff)):
            (self.root / folder).mkdir()
            for day in (17, 18):
                write_book(self.root / folder / f"Данные {day}.12.2026.xlsx", rows(day))
        inbox = self.root / "Входящие"
        write_book(inbox / "Книга1.xlsx", traffic(19))
        write_book(inbox / "Книга2.xlsx", staff(19))
        write_book(inbox / "Книга3.xlsx", None)
        self.assertTrue(hb.storage.sync(hb.jobs.enqueue))
        while job := hb.jobs.claim():
            key = job["doc_id"]
            self.addCleanup(hb.classify.forget, key)
            hb.ingest(key)
            doc = db.get_document(key)
            self.assertEqual(doc["status"], "indexed", doc["error"])
        self.assertEqual(len(db.list_documents()), 7)
        self.assertTrue((self.root / "Север/Книга1.xlsx").is_file())
        self.assertTrue((self.root / "Юг/Книга2.xlsx").is_file())
        self.assertTrue((inbox / "Книга3.xlsx").is_file())

        # A second batch is sorted explicitly. The uncertain book must stay put.
        self.book("Книга4", rows=staff(20))
        self.book("Книга5", rows=traffic(20))
        with patch.object(hb.classify, "build_catalog", wraps=hb.classify.build_catalog) as build:
            response = self.client.post("/api/autosort/inbox", json={})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        build.assert_called_once()
        self.assertEqual(response.get_json(), {"moved": 2, "left": 1})
        self.assertTrue((self.root / "Юг/Книга4.xlsx").is_file())
        self.assertTrue((self.root / "Север/Книга5.xlsx").is_file())
        self.assertEqual(list(inbox.iterdir()), [inbox / "Книга3.xlsx"])

    def test_suggest_then_move_to_empty_folder(self):
        target = self.folder("Сводки")
        self.folder("Рапорта")
        self.folder("Акты")
        key = self.book("Сводка за ночь 20.12.2026")
        before = db.get_document(key)
        with patch.object(db, "READ_ONLY", True):
            response = self.client.get(f"/api/docs/{key}/suggestions")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        decision = response.get_json()
        self.assertEqual(decision, hb.classify.classify_document(key))
        self.assertEqual(decision["folder"], target, decision)
        self.assertFalse(decision["review"])
        self.assertTrue(decision["reason"])
        self.assertGreater(decision["confidence"], 0)
        first = decision["candidates"][0]
        self.assertEqual(first["folder"], target)
        self.assertEqual(first["name"], "Сводки")
        self.assertIn("Сводки", first["path"])
        self.assertGreater(first["score"], 0)
        self.assertTrue(first["reason"])
        self.assertEqual(db.get_document(key), before)
        self.assertTrue(Path(before["path"]).is_file())

        response = self.client.post(f"/api/docs/{key}/autosort", json={})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        after = db.get_document(key)
        self.assertEqual(after["folder"], target)
        self.assertTrue(after["auto"])
        self.assertFalse(Path(before["path"]).exists())
        self.assertTrue((self.root / "Сводки" / before["name"]).is_file())

    def test_document_kind_outweighs_incidental_mention(self):
        self.folder("Сводки")
        target = self.folder("Рапорта")
        acts = self.folder("Акты")
        result = hb.classify.classify_document(self.book("Рапорт о проверке сводки"))
        self.assertEqual(result["folder"], target, result)
        result = hb.classify.classify_document(self.book("Акт проверки составления сводок"))
        self.assertEqual(result["folder"], acts, result)

    def test_file_replaced_after_indexing_is_not_moved(self):
        self.folder("Сводки")
        key = self.book("Сводка за ночь")
        path = Path(db.get_document(key)["path"])
        # Даже размер файла может не измениться.
        original = path.read_bytes()
        path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        result = self.client.post(f"/api/docs/{key}/autosort", json={}).get_json()
        self.assertTrue(path.is_file())
        self.assertEqual(result["doc"]["folder"], db.INBOX)
        self.assertTrue(result["doc"]["needs_review"])
        self.assertIn("изменился", result["decision"]["reason"])

    def test_renamed_and_reindexed_examples_change_the_profile(self):
        train = self.folder("Перевозки")
        example = self.book("Сменный бланк", train, traffic(17))
        incoming = self.book("Книга1", rows=traffic(19))
        hb.classify.clear()
        with patch.object(hb.classify.filing, "profile", wraps=hb.classify.filing.profile) as read:
            for _ in range(2):
                self.assertEqual(hb.classify.classify_document(incoming)["folder"], train)
            self.assertEqual(sum(call.args[1]["id"] == example for call in read.call_args_list), 1)
        doc = db.get_document(example)
        write_book(doc["path"], staff(17))
        hb.jobs.publish(doc, hb.sheets.parse(doc["path"]), hb._sha256_file(doc["path"]))
        self.assertEqual(hb.classify.classify_document(incoming)["folder"], db.INBOX)
        db.rename_document(example, "Кадровая форма за 17.12.2026.xlsx")
        db.move_document(example, train)
        incoming = self.book("Кадровая форма за 18 декабря 2026 (2)")
        self.assertEqual(hb.classify.classify_document(incoming)["folder"], train)

    def test_distinct_series_with_generic_columns_and_mixed_dates(self):
        target = self.folder("Ежесуточная отчётность")
        self.book("Сводка за ночь 17.12.2026", target)
        self.book("Сводка_за_ночь_2026-12-18", target)
        key = self.book("Копия - Сводка за ночь 19 декабря 2026 (2)")
        self.assertEqual(hb.classify.classify_document(key)["folder"], target)
        alternate = self.folder("Дежурная смена")
        self.book("Сводка за ночь 16.12.2026", alternate)
        self.book("Сводка за ночь 15.12.2026", alternate)
        result = hb.classify.classify_document(key)
        self.assertEqual(result["folder"], db.INBOX)
        self.assertEqual({c["folder"] for c in result["candidates"]}, {target, alternate})

    def test_sheet_name_can_supply_type_on_a_later_sheet(self):
        target = self.folder("Сводки")
        key = self.book("Книга1")
        doc = db.get_document(key)
        wb = Workbook()
        wb.create_sheet("Сводка за ночь").append(["Дата", "Количество"])
        wb.save(doc["path"])
        wb.close()
        hb.jobs.publish(doc, hb.sheets.parse(doc["path"]), hb._sha256_file(doc["path"]))
        self.assertEqual(hb.classify.classify_document(key)["folder"], target)

    def test_body_matching_uses_nearby_documents_and_respects_edits(self):
        fid = self.folder("Север")
        text = "Локомотивная бригада проверяет манометры тормозной магистрали перед отправлением состава."
        for i in range(4):
            folder = db.INBOX if i == 3 else fid
            db.add_document(str(i), folder, f"Скан{i}.pdf", "sample.pdf", 1, "Тест")
            body = text if i >= 2 else "Схема включения питания"
            parsed = hb.docparse.ParseResult(pages=[hb.docparse.Page(1, "text")],
                chunks=[hb.docparse.Chunk(None, None, "", 1, 1, body, "text")])
            hb.jobs.publish(db.get_document(str(i)), parsed, "sample")
        self.assertEqual(hb.classify.classify_document("3")["folder"], fid)
        db.update_chunk(db.document_chunks("2")[0]["id"], "Инструкция по ремонту котельной")
        self.assertEqual(hb.classify.classify_document("3")["folder"], db.INBOX)

    def test_partial_word_is_not_a_document_kind(self):
        self.folder("Акты")
        self.folder("Сводки")
        result = hb.classify.classify_document(self.book("Актуальные сведения 20.12.2026"))
        self.assertEqual(result["folder"], db.INBOX, result)

    def test_equipment_or_unit_number_is_not_a_date_or_serial(self):
        first = self.folder("Участок №1")
        for number, expected in ((1, first), (2, db.INBOX)):
            with self.subTest(number=number):
                key = self.book(f"Участок №{number} 20.12.2026")
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)

    def test_empty_nested_folder(self):
        parent = self.folder("Диспетчерская")
        target = self.folder("Сводки", parent)
        self.folder("Рапорта", parent)
        result = hb.classify.classify_document(self.book("Сводка за ночь 20.12.2026"))
        self.assertEqual(result["folder"], target, result)
        self.assertIn("Диспетчерская", result["candidates"][0]["path"])

    def test_same_leaf_name_in_two_branches_needs_confirmation(self):
        north = self.folder("Сводки", self.folder("Север"))
        south = self.folder("Сводки", self.folder("Юг"))
        result = hb.classify.classify_document(self.book("Сводка за ночь 20.12.2026"))
        self.assertEqual(result["folder"], db.INBOX, result)
        self.assertTrue(result["review"])
        options = {c["folder"]: c["path"] for c in result["candidates"]}
        self.assertNotEqual(options[north], options[south])

    def test_system_root_is_never_a_destination(self):
        root = hb.storage.ROOTFILES
        db.st_add_folder(root, None, "Файлы в корне", "", system=True)
        self.folder("Рапорта")
        for day in (17, 18, 19):
            self.book(f"Сводка за ночь {day}.12.2026", root, traffic(day))
        result = hb.classify.classify_document(self.book("Сводка за ночь 20.12.2026", rows=traffic(20)))
        self.assertEqual(result["folder"], db.INBOX, result)
        self.assertFalse({db.INBOX, root} & {c["folder"] for c in result["candidates"]})

    def test_filename_series_ignores_changing_dates(self):
        night, other = self.folder("Север"), self.folder("Юг")
        for day in (17, 18, 19):
            self.book(f"Сводка за ночь {day}.12.2026", night, traffic(day))
            self.book(f"Рапорт за смену {day}.12.2026", other, traffic(day))
        result = hb.classify.classify_document(self.book("Сводка за ночь 20.12.2026", rows=traffic(20)))
        self.assertEqual(result["folder"], night, result)

    def test_equal_tables_from_different_units_keep_separate_series(self):
        north, south = self.folder("Север"), self.folder("Юг")
        for day in (17, 18, 19):
            for number, folder in ((1, north), (2, south)):
                self.book(f"Сводка по участку №{number} {day}.12.2026", folder, traffic(day))
        for number, expected in ((1, north), (2, south)):
            with self.subTest(number=number):
                key = self.book(f"Сводка по участку №{number} 20.12.2026", rows=traffic(20))
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)

    def test_generic_workbook_with_distinctive_columns(self):
        trains, people = self.folder("Север"), self.folder("Юг")
        for day in (17, 18, 19):
            self.book(f"Данные {day}.12.2026", trains, traffic(day))
            self.book(f"Данные {day}.12.2026", people, staff(day))
        result = hb.classify.classify_document(self.book("Книга1", rows=traffic(20)))
        self.assertEqual(result["folder"], trains, result)

    def test_identical_layout_can_be_disambiguated_by_name_or_sheet(self):
        night, day = self.folder("Сводки"), self.folder("Рапорта")
        for i in (15, 16, 17):
            self.book(f"Данные {i}.12.2026", night, traffic(i), "Ночная смена")
            self.book(f"Данные {i}.12.2026", day, traffic(i), "Дневная смена")
        by_sheet = self.book("Книга1", rows=traffic(18), sheet="Ночная смена")
        by_name = self.book("Рапорт за смену", rows=traffic(18))
        ambiguous = self.book("Книга2", rows=traffic(18))
        for key, expected in ((by_sheet, night), (by_name, day), (ambiguous, db.INBOX)):
            with self.subTest(key=key):
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)

    def test_manual_choice_outweighs_old_examples_until_another_correction(self):
        first, second = self.folder("Сводки"), self.folder("Диспетчерская")
        for i in (16, 17):
            self.book(f"Сводка за ночь {i}.12.2026", first, traffic(i))
        corrected = self.book("Сводка за ночь 18.12.2026", second, traffic(18))
        db.move_document(corrected, second)
        key = self.book("Сводка за ночь 20.12.2026", rows=traffic(20))
        self.assertEqual(hb.classify.classify_document(key)["folder"], second)
        another = self.book("Сводка за ночь 19.12.2026", first, traffic(19))
        db.move_document(another, first)
        self.assertEqual(hb.classify.classify_document(key)["folder"], db.INBOX)

    def test_conflicting_title_and_filename_stay_in_inbox(self):
        reports, acts = self.folder("Сводки"), self.folder("Акты")
        key = self.book("Сводка за ночь 20.12.2026", rows=[("Акт осмотра и приёмки оборудования",)])
        result = hb.classify.classify_document(key)
        self.assertEqual(result["folder"], db.INBOX, result)
        self.assertTrue(result["review"])
        supported = {c["folder"] for c in result["candidates"] if c["score"] > 0 and c["reason"]}
        self.assertTrue({reports, acts}.issubset(supported), result)

    def test_no_self_training_or_learning_from_automatic_moves(self):
        target = self.folder("Север")
        self.folder("Юг")
        for day in (17, 18, 19):
            key = self.book(f"Учёт движения поездов {day}.12.2026", target, traffic(day))
            db.move_document(key, target, auto=True, confidence=0.95)
        other = self.book("Учёт движения поездов 20.12.2026", target, traffic(20))
        result = hb.classify.classify_document(other)
        self.assertEqual(result["folder"], db.INBOX, result)

    def test_manual_correction_guides_next_match(self):
        old, new = self.folder("Север"), self.folder("Юг")
        example = self.book("Учёт движения поездов 19.12.2026", old, traffic(19))
        db.move_document(example, old, auto=True, confidence=0.95)
        key = self.book("Учёт движения поездов 20.12.2026", rows=traffic(20))
        self.assertEqual(hb.classify.classify_document(key)["folder"], db.INBOX)
        response = self.client.patch(f"/api/docs/{example}", json={"folder": new})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertFalse(db.get_document(example)["auto"])
        self.assertTrue(db.get_document(example)["sort_manual"])
        result = hb.classify.classify_document(key)
        self.assertEqual(result["folder"], new, result)
        unrelated = self.book("Учёт сотрудников 21.12.2026", rows=staff(21))
        self.assertEqual(hb.classify.classify_document(unrelated)["folder"], db.INBOX)

        response = self.client.patch(f"/api/docs/{example}", json={"folder": db.INBOX})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertFalse(db.get_document(example)["sort_manual"])
        self.assertEqual(hb.classify.classify_document(key)["folder"], db.INBOX)

    def test_manual_correction_overrides_folder_name_only_for_that_series(self):
        reports = self.folder("Сводки")
        night = self.folder("Ночная смена")
        example = self.book("Сводка за ночь 19.12.2026")
        response = self.client.post(f"/api/docs/{example}/autosort", json={})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(db.get_document(example)["folder"], reports)
        response = self.client.patch(f"/api/docs/{example}", json={"folder": night})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue(db.get_document(example)["sort_manual"])

        for period, expected in (("ночь", night), ("день", reports)):
            with self.subTest(period=period):
                key = self.book(f"Сводка за {period} 20.12.2026")
                result = hb.classify.classify_document(key)
                self.assertEqual(result["folder"], expected, result)


if __name__ == "__main__":
    unittest.main()
