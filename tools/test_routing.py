"""New routing, rule and confirmation contracts, on disposable indexes and real workbooks."""
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import test_autosort as base
    from .eval_routing import libraries, unseen
else:
    import test_autosort as base
    from eval_routing import libraries, unseen
from routing import period

hb, db = base.hb, base.db


class LibraryTrials(unittest.TestCase):
    def test_blind_libraries(self):
        for title, lib in libraries():
            with self.subTest(library=title):
                counts = lib.run()
                self.assertEqual(counts["wrong"], 0, counts)
                self.assertEqual(counts["exact"] + counts["safe"], len(lib.tests), counts)

    def test_generated_forks_with_noise_and_no_labels(self):
        for seed in (0, 7):
            with self.subTest(seed=seed):
                counts = unseen(seed).run()
                self.assertGreaterEqual(counts["exact"], 50, counts)
                self.assertEqual(counts["wrong"], 0, counts)
                self.assertEqual(counts["safe"], 18, counts)

    def test_periods(self):
        for label in ("2026-03-19", "19.03.2026", "19 марта 2026", "20260319", "19032026", "2026-03"):
            self.assertEqual(period(label), (2026, 3), label)
        self.assertEqual(period("Акт №2026"), (None, None))
        self.assertEqual(period("31.02.2026"), (None, None))
        self.assertEqual(period("01.02.2026 — 20.03.2026"), (2026, None))


class Routing(unittest.TestCase):
    setUp = base.AutosortTests.setUp
    folder = base.AutosortTests.folder
    indexed_docx = base.AutosortTests.indexed_docx
    book = base.AutosortTests.book

    def choose(self, key):
        return hb.classify.classify_document(key)["folder"]

    def rules(self, *items):
        return self.client.put("/api/autosort/rules", json={"rules": list(items)})

    def preview(self):
        return {r["id"]: r for r in self.client.get("/api/autosort/preview").get_json()["items"]}

    def apply(self, selected):
        return self.client.post("/api/autosort/inbox", json={"selected": selected})

    def test_legacy_config_keeps_auto_and_modes_are_validated(self):
        self.assertEqual(hb.storage.load()["sort_mode"], "auto")
        for value in ("confirm", "suggest", "auto"):
            self.assertEqual(hb.storage.clean_settings(dict(sort_mode=value)), dict(sort_mode=value))
        self.assertEqual(self.client.patch("/api/config", json=dict(sort_mode="bad")).status_code, 400)

    def test_confirmation_does_not_move_before_selection(self):
        hb.storage.load.return_value["sort_mode"] = "confirm"
        folder = self.folder("Сводки")
        first, second = self.book("Сводка за ночь"), self.book("Сводка за день")
        uncertain = self.book("Книга1")
        hb.autosort(first, inbox_only=True)
        self.assertTrue(db.get_document(first)["needs_review"])
        before = db.list_documents()
        preview = self.preview()
        self.assertEqual(db.list_documents(), before)
        self.assertEqual(preview[first]["path"], "Сводки")
        self.assertIsNone(preview[uncertain]["token"])
        self.assertEqual(self.client.post("/api/autosort/inbox", json={}).status_code, 409)
        self.assertEqual(self.client.post(f"/api/docs/{first}/autosort", json={}).status_code, 409)
        response = self.apply({first: preview[first]["token"]})
        self.assertEqual(response.get_json(), dict(moved=1, skipped=0, left=2))
        self.assertEqual(db.get_document(first)["folder"], folder)
        self.assertTrue((self.root / "Сводки/Сводка за ночь.xlsx").exists())
        self.assertEqual(db.get_document(second)["folder"], db.INBOX)
        self.assertEqual(self.apply({first: preview[first]["token"]}).get_json()["skipped"], 1)

    def test_suggest_mode_never_moves_even_with_a_token(self):
        hb.storage.load.return_value["sort_mode"] = "suggest"
        self.folder("Сводки")
        key = self.book("Сводка за ночь")
        hb.autosort(key)
        self.assertEqual(self.apply({key: self.preview()[key]["token"]}).status_code, 409)
        self.assertEqual(db.get_document(key)["folder"], db.INBOX)
        self.assertTrue(Path(db.get_document(key)["path"]).exists())

    def test_stale_preview_and_replaced_original(self):
        self.folder("Сводки")
        other = self.folder("Другие")
        key = self.book("Сводка за ночь")
        token = self.preview()[key]["token"]
        self.assertEqual(self.rules(dict(folder=other, contains="ночь")).status_code, 200)
        self.assertEqual(self.apply({key: token}).get_json()["skipped"], 1)
        token = self.preview()[key]["token"]
        path = Path(db.get_document(key)["path"])
        path.write_bytes(b"changed")
        self.assertEqual(self.apply({key: token}).get_json()["skipped"], 1)
        self.assertTrue(path.exists())
        self.assertEqual(db.get_document(key)["folder"], db.INBOX)
        self.assertEqual(self.apply({key: None}).status_code, 400)

    def test_rule_uses_all_conditions_literal_normalization_and_disabled_conflicts(self):
        target, other = self.folder("Архив"), self.folder("Сводки")
        key = self.book("Сводка [П] ночь", rows=base.traffic(17), sheet="СВОДНЫЙ отчёт")
        rule = dict(folder=target, prefix="сводка", contains="[п]", text="отправлено  поездов",
                    sheet="отчет", format=".XLSX")
        self.assertEqual(self.rules(rule).status_code, 200)
        self.assertEqual(self.choose(key), target)
        for field in ("prefix", "contains", "sheet", "text", "format"):
            with self.subTest(field=field):
                self.rules(dict(rule, **{field: "pdf" if field == "format" else "quux"}))
                self.assertEqual(self.choose(key), other)
        self.rules(rule, dict(folder=other, contains="ночь"))
        self.assertEqual(self.choose(key), db.INBOX)
        self.rules(rule, dict(folder=other, enabled=False, contains="ночь"))
        self.assertEqual(self.choose(key), target)
        self.assertEqual(self.rules().status_code, 200)
        self.assertEqual(self.choose(key), other)

    def test_unavailable_rule_target_never_swallows_files(self):
        target = self.folder("Старое")
        for invalid in [dict(folder=db.INBOX, prefix="а"), dict(folder="unknown", text="x"),
                        dict(folder=target), dict(folder=target, contains=["abc"]),
                        dict(folder=target, regex=".*"), dict(folder=target, format="exe")]:
            self.assertEqual(self.rules(invalid).status_code, 400)
        self.rules(dict(folder=target, contains="ночь"))
        with db.connect() as con:
            con.execute("DELETE FROM folders WHERE id=?", (target,))
        self.assertEqual(self.choose(self.book("Сводка за ночь")), db.INBOX)

    def test_local_dictionary_and_status_folders(self):
        dst = self.folder("Технические условия")
        key = self.indexed_docx("ТУ 778", "Электрика")
        self.assertEqual(self.choose(key), db.INBOX)
        self.client.post("/api/terms", json=dict(term="ТУ", meaning="технические условия"))
        self.assertEqual(self.choose(key), dst)
        for label in ("Оплачено", "Подписанные", "Архив", "Удалить"):
            self.folder(label)
            d = self.indexed_docx(label, "Пример")
            self.assertEqual(self.choose(d), db.INBOX)

    def test_manual_example_and_untrusted_moves(self):
        folder = self.folder("Личные")
        self.folder("Резерв")
        for n in range(5):
            key = self.indexed_docx(f"Заявка №{n} Гранит", "Отдел", folder)
            db.move_document(key, folder, auto=True, needs_review=bool(n % 2))
        key = self.indexed_docx("Заявка №101 Гранит", "Отдел")
        self.assertEqual(self.choose(key), db.INBOX)
        sample = self.indexed_docx("Заявка №103 Гранит", "Отдел", folder)
        db.move_document(sample, folder)
        self.assertEqual(self.choose(key), folder)
        db.move_document(sample, db.INBOX)
        self.assertEqual(self.choose(key), db.INBOX)

    def test_quality_holdout_includes_duplicate_of_an_old_edition(self):
        fid = self.folder("Красная")
        txt = "Приточная вентиляция объекта проверена техническим персоналом по нормам безопасности"
        old = self.indexed_docx("Скан1", txt, fid)
        new = self.indexed_docx("Скан2", txt, fid)
        dup = self.indexed_docx("Скан3", txt, fid)
        db.supersede(old, new)
        with db.connect() as con:
            con.execute("UPDATE docs SET sha256=? WHERE id=?", (old, dup))
        before = db.list_documents()
        with patch.object(db, "READ_ONLY", True):
            report = self.client.get("/api/autosort/quality").get_json()
        self.assertEqual(report["tested"], 1, report)
        self.assertEqual(report["totals"]["left"], 1, report)
        self.assertEqual(db.list_documents(), before)

    def test_quality_reports_all_four_outcomes(self):
        acts = self.folder("Акты")
        self.folder("Счета")
        sub = self.folder("Другое", acts)
        self.indexed_docx("Акт проверки", "", acts)
        self.indexed_docx("Акт приёмки", "", sub)
        self.indexed_docx("Счёт", "", sub)
        self.indexed_docx("Скан3", "", sub)
        report = hb.classify.quality()
        self.assertEqual(report["totals"], dict(exact=1, parent=1, wrong=1, left=1), report)

    def test_similar_top_level_cannot_bypass_a_numbered_parent(self):
        for n in (71, 72):
            top = self.folder(f"Договор №{n}")
            self.folder("Письма", top)
        for name in ("Письмо по договору №73", "Письмо по договору"):
            self.assertEqual(self.choose(self.indexed_docx(name, "Письмо")), db.INBOX)

    def test_calendar_is_not_evidence_for_an_unknown_project(self):
        project = self.folder("Кедр")
        self.folder("2026", project)
        key = self.indexed_docx("Смета Вектор 01.04.2026", "")
        self.assertEqual(self.choose(key), db.INBOX)

    def test_sparse_clients_do_not_absorb_unseen_clients_with_identical_forms(self):
        cedar = self.folder("Кедр")
        collection = self.folder("Счета", cedar)
        self.folder("Письма", self.folder("Вектор"))
        text = "Просим оплатить услуги ремонта оборудования согласно выставленному счёту"
        unknown = self.indexed_docx("Счет №181 ООО Незнакомец", text)
        self.assertEqual(self.choose(unknown), db.INBOX)
        for n in (25, 30, 45):
            self.indexed_docx(f"Счёт №{n} ООО Кедр", text, collection)
        self.assertEqual(self.choose(unknown), db.INBOX)
        self.assertEqual(self.choose(self.indexed_docx("Счёт №66 ООО Кедр", text)), collection)

    def test_branch_must_keep_conflicts_and_not_skip_a_category(self):
        root = self.folder("Акты")
        category = self.folder("Хроники", root)
        self.folder("Расследования", category)
        self.folder("Рапорта")
        conflict = self.indexed_docx("Акт по хронике №312", "Рапорт главному инженеру")
        self.assertEqual(self.choose(conflict), db.INBOX)
        unrelated = self.indexed_docx("Акт расследования", "")
        self.assertEqual(self.choose(unrelated), root)

    def test_local_initialism_only_after_independent_examples(self):
        fid = self.folder("Технические условия")
        incoming = self.indexed_docx("ТУ 442", "")
        for n in (71, 72):
            self.assertEqual(self.choose(incoming), db.INBOX)
            self.indexed_docx(f"ТУ {n}", "", fid)
        self.assertEqual(self.choose(incoming), fid)

    def test_project_code_learned_inside_opaque_folders(self):
        for code in (132, 147):
            fid = self.folder("Тумба" if code == 132 else "Полка")
            for n in (3, 5, 6):
                self.indexed_docx(f"Смета PRJ-{code} раздел {n}", "", fid)
        self.assertEqual(self.choose(self.indexed_docx("Заказ prj_147", "")), fid)
        self.assertEqual(self.choose(self.indexed_docx("Заказ PRJ-159", "")), db.INBOX)

    def test_duplicates_do_not_turn_one_weak_example_into_a_series(self):
        fid = self.folder("Стеллаж")
        for label in ("Ведомость отдела", "Копия - Ведомость отдела", "Ведомость отдела (2)"):
            key = self.indexed_docx(label, "Пример", fid)
            with db.connect() as con:
                con.execute("UPDATE docs SET sha256='same-file' WHERE id=?", (key,))
        self.assertEqual(self.choose(self.indexed_docx("Ведомость отдела 21.01.2026", "")), db.INBOX)

    def test_cached_tree_rebuilds_after_move_or_rename_but_not_for_inbox(self):
        first, second = self.folder("Кадры"), self.folder("Финансы")
        doc = self.indexed_docx("Запрос", "Текст", first)
        original = hb.classify.build_catalog().tree
        self.indexed_docx("Запрос 2", "Текст")
        self.assertIs(hb.classify.build_catalog().tree, original)
        db.move_document(doc, second)
        moved = hb.classify.build_catalog().tree
        self.assertIsNot(moved, original)
        with db.connect() as con:
            con.execute("UPDATE folders SET name='Отчёты' WHERE id=?", (second,))
        self.assertIsNot(hb.classify.build_catalog().tree, moved)


if __name__ == "__main__":
    unittest.main()
