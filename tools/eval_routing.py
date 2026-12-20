"""Reproducible blind inbox trials against temporary SQLite indexes. No user storage."""
import random
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import classify
import searchindex as db


class Library:
    def __init__(self):
        self.folders = {}
        self.files = []
        self.tests = []

    def folder(self, path):
        if path and path not in self.folders:
            self.folder(path.rpartition("/")[0])
            self.folders[path] = "f" + str(len(self.folders))
        return self.folders.get(path)

    def put(self, path, name, text="", *, test=False):
        self.folder(path)
        key = "d" + str(len(self.files))
        self.files.append((key, db.INBOX if test else self.folder(path), name, text))
        if test:
            self.tests.append((key, name, path))

    def trial(self, path, name, text=""):
        self.put(path, name, text, test=True)

    def run(self, verbose=False):
        counts = Counter()
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
                db, DB_PATH=str(Path(tmp) / "trial.db"), READ_ONLY=False):
            db.init_db()
            with db.connect() as con:
                for path, key in self.folders.items():
                    parent, _, name = path.rpartition("/")
                    con.execute("INSERT INTO folders(id,parent_id,name,rel) VALUES(?,?,?,?)",
                                (key, self.folders.get(parent), name, path))
                con.executemany("INSERT INTO docs(id,folder,name,path,status,sha256) VALUES(?,?,?,'','indexed',?)",
                                ((k, f, n, k) for k, f, n, _ in self.files))
                con.executemany("INSERT INTO chunks(doc_id,seq,page,title,text) VALUES(?,1,1,'',?)",
                                ((k, t) for k, _, _, t in self.files if t))
            catalog = classify.build_catalog()
            paths = {v: k for k, v in self.folders.items()}
            for key, name, path in self.tests:
                result = classify.classify_document(key, catalog=catalog)
                predicted = paths.get(result["folder"], "")
                if not predicted:
                    kind = "left" if path else "safe"
                elif predicted == path:
                    kind = "exact"
                elif path.startswith(predicted + "/"):
                    kind = "parent"
                else:
                    kind = "wrong"
                counts[kind] += 1
                if verbose and kind not in ("exact", "safe"):
                    print(kind, name, "=>", predicted or "—", "expected", path or "—", result["reason"])
        return counts


def libraries(seed=73):
    rng = random.Random(seed)
    lib = Library()
    for part in ("Хроники", "Приёмка"):
        for i in range(4):
            lib.put("Акты/" + part, f"Акт {('по хронике' if part == 'Хроники' else 'приёмки')} №{130+i}.docx")
    lib.folder("Рапорта")
    lib.folder("Ночные сводки")
    for i in range(4):
        lib.trial("Акты/Хроники", f"{i+1:02}.Акт расследования по хронике №{812+i}.docx")
        lib.trial("Акты/Хроники", f"Акт_по_Хр_№{457+i} МЛ.docx")
        lib.trial("Акты/Приёмка", f"Акт приёмки оборудования №{125+i}.pdf")
        lib.trial("Рапорта", f"Рапорт о проверке акта приёмки №{70+i}.docx")
        lib.trial("Ночные сводки", f"Сводка за ночь {12+i}.12.2026.xlsx")
    lib.trial("Акты", "Акт внеплановой проверки.pdf")
    lib.trial("", "Отчёт о составлении рапорта.docx")
    yield "Транспорт", lib

    # Одинаковые файлы, противоположный порядок группировки.
    for client_first in (True, False):
        lib = Library()
        for client in ("Кедр", "Спектр", "Орбита"):
            for kind, plural in (("Договор", "Договоры"), ("Счёт", "Счета"), ("Акт", "Акты")):
                path = f"{client}/{plural}" if client_first else f"{plural}/{client}"
                for i in range(3):
                    lib.put(path, f"{kind} №{i+1} ООО {client}.pdf", f"{kind} ООО {client} поставка {i}")
                for i in (84, 95):
                    lib.trial(path, f"{kind} №{i} ООО {client}.pdf", f"{kind} ООО {client} поставка {i}")
        lib.trial("" if client_first else "Счета", "Счёт №54 ООО Незнакомец.pdf")
        lib.trial("", "Скан 128.pdf")
        yield ("Бухгалтерия по клиенту" if client_first else "Бухгалтерия по типу"), lib

    lib = Library()
    for project in ("Восход", "Прибой"):
        for year in (2025, 2026):
            for m, label in ((2, "02"), (3, "03 Март"), (4, "Апрель")):
                path = f"Стройка/{project}/{year}/{label}"
                for d in (4, 8, 11):
                    lib.put(path, f"Замеры {project} {d:02}.{m:02}.{year}.xlsx")
                lib.trial(path, f"Замеры {project} {year}-{m:02}-19.xlsx")
                lib.trial(path, f"Смета {project} 22.{m:02}.{year}.pdf")
    lib.trial("Стройка/Прибой/2025", "Замеры Прибой 27.07.2025.xlsx")
    lib.trial("Стройка/Восход", "Замеры Восход 2027-03-19.xlsx")
    lib.trial("", "Замеры 21.02.2026.xlsx")
    yield "Стройка", lib

    lib = Library()
    for dept, subject in (("К01", "термодинамика"), ("К02", "генетика"), ("К03", "топология")):
        for folder, typ in (("Зима", "Экзамен"), ("Лето", "Зачёт")):
            path = f"{dept}/{folder}"
            for i in range(5):
                lib.put(path, f"Группа {i+1} {subject}.docx", f"{typ} {subject} вариант {i+1}")
            lib.trial(path, f"Группа 45 {subject}.docx", f"{typ} {subject} вариант 45")
            lib.trial(path, f"Скан{rng.randrange(1000)}.pdf", f"{typ} {subject} вариант 42")
    lib.trial("", "Скан9.pdf", "Вариант 42")
    yield "Университет", lib

    lib = Library()
    for n in (170, 178, 181, 202):
        for kind in ("Письма", "Протоколы"):
            path = f"Договор №{n}/{kind}"
            for i in range(3):
                lib.put(path, f"{kind} по договору №{n} от 1{i}.10.2025.pdf", "Форма согласования условий договора")
            noun = "Письмо" if kind == "Письма" else "Протокол"
            lib.trial(path, f"{noun} по договору №{n} от 05.01.2026.pdf")
    lib.trial("", "Протокол по договору №999.pdf")
    lib.trial("", "Протокол по договору.pdf")
    yield "Юристы", lib

    lib = Library()
    for path, person in (("Смена 1/Материалы", "Кузнецов"), ("Смена 2/Материалы", "Смирнова"),
                         ("Смена 3/Материалы", "Иванова")):
        for i in range(5):
            lib.put(path, f"{person} ведомость {i+1}.pdf")
        lib.trial(path, f"Заявка {person} №127.docx")
        lib.trial(path, f"{person} ведомость 70.pdf")
    lib.trial("", "Ведомость 71.pdf")
    yield "Сотрудники", lib

    lib = Library()
    for i, subject in enumerate(("компрессора", "турбины", "генератора", "насоса")):
        path = ("Новая папка", "123", "backup_old", "От Васи")[i]
        for j in range(5):
            lib.put(path, f"Проверка {subject} участок {j+1}.pdf")
        lib.trial(path, f"Контроль {subject} участок 42.pdf")
        lib.trial(path, f"Проверка {subject} участок 61.pdf")
    lib.trial("", "Проверка участок 77.pdf")
    yield "Невнятные имена", lib

    lib = Library()
    for i in range(240):
        folder = rng.choice(("Новая папка", "Общее", "Разное", "Копия", "Старые", "Без названия"))
        name = f"{rng.choice(('Отчёт', 'Фото', 'Выгрузка', 'Реестр', 'Скан'))} {i}.pdf"
        text = rng.choice(("Итого номер подпись сумма", "Выгрузка данных отдел продаж Москва прошлый год", ""))
        if i < 180:
            lib.put(folder, name, text)
        else:
            lib.trial("", name, text)
    yield "Хаос", lib


def unseen(seed):
    """Unlabelled folders, varying sizes, misplaced examples, unfamiliar and conflicting inputs."""
    rng = random.Random(seed)
    codes = rng.sample(range(100, 999), 12)
    owners = ["unit" + str(x) for x in codes[:6]]
    topics = ["item" + str(x) for x in codes[6:]]
    a, b = rng.sample([owners, topics], 2)
    lib = Library()
    paths = {}
    for i, outer in enumerate(a):
        for j, inner in enumerate(b):
            path = f"X{codes[5-i]}/BL{j}"
            paths[outer, inner] = path
            for n in range(rng.randint(3, 12)):
                # Some files have been put in the wrong folder by their owners.
                x = rng.choice(a) if rng.random() < .12 else outer
                y = rng.choice(b) if rng.random() < .12 else inner
                signals = [x, y]
                rng.shuffle(signals)
                lib.put(path, f"Report {' '.join(signals)} {n}.pdf", "Shared form number total date signature")
    for (x, y), path in paths.items():
        lib.trial(path, f"Export {y} {x} {rng.randrange(1000, 9999)}.pdf")
        lib.trial(path, f"Export {x} {y} {rng.randrange(1000, 9999)}.pdf")
    for i in range(6):
        lib.trial("", f"Report unknown {b[i]} {i}.pdf")
        lib.trial("", f"Report {a[i]} {a[(i+1)%6]} {b[i]}.pdf")
        lib.trial("", f"Report {i}.pdf", "Shared form number total date signature")
    return lib


def evaluate(verbose=False, seed=73):
    total = Counter()
    for title, lib in libraries(seed):
        row = lib.run(verbose)
        total.update(row)
        print(title, dict(row))
    print("Всего", sum(total.values()), dict(total))
    return total


if __name__ == "__main__":
    evaluate("--verbose" in sys.argv)
    if "--stress" in sys.argv:
        counts = sum((unseen(seed).run("--verbose" in sys.argv) for seed in range(10)), Counter())
        print("Случайные деревья", sum(counts.values()), dict(counts))
