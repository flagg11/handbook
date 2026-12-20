"""Признаки для распределения по папкам пользователя. Читаем только локальный индекс."""
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import searchindex as si


# Номер подразделения или оборудования в обычном имени остаётся частью серии.
_DAY, _MONTH = r"(?:0?[1-9]|[12]\d|3[01])", r"(?:0?[1-9]|1[012])"
_DATE = re.compile(
    rf"(?<!\d)(?:(?:19|20)\d{{2}}([-._ ]){_MONTH}\1{_DAY}"
    rf"|{_DAY}([-._ ]){_MONTH}\2(?:\d{{4}}|\d{{2}})"
    r"|(?:19|20)\d{2}(?:0[1-9]|1[012])(?:0[1-9]|[12]\d|3[01])"
    r"|(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[012])(?:19|20)\d{2}"
    r"|\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
    r"(?:\s+\d{4})?)(?!\d)(?:\s*г\.?\b)?", re.I)
_COPY = re.compile(r"(?:^\s*(?:копия|copy)[\s_-]+|(?:\(\d+\)|[\s_-]+(?:копия|copy))\s*$)", re.I)
_SERIAL = re.compile(r"(?<!\w)(акт|рапорт|отч[её]т|сводка|приказ|протокол|договор|сч[её]т)[\s_-]*№\s*\d+", re.I)
_GENERIC = re.compile(r"(?:лист|sheet|книга|book|документ|файл|скан|безымянный|untitled|scan|document|file)\s*\d*", re.I)
_NO_SERIES = frozenset(si.stems("данные отчёт выгрузка таблица форма итог список копия"))
# Совпадения только по типовым полям слишком часты для переноса.
_GENERIC_LABELS = frozenset(si.stems("дата количество номер наименование всего итого сумма подпись время значение пп"))
ACCEPT, MARGIN = .76, .10


def _words(text, numbers=False):
    for w in si.WORD_RE.findall(text.lower().replace("ё", "е")):
        if w.isdecimal():
            if numbers:
                yield w
        elif len(w) >= 2 and w not in si.STOP and not _GENERIC.fullmatch(w):
            # Snowball считает, например, «актив» формой слова «акт».
            yield w if w.endswith("ив") else si.stem(w)


@lru_cache(maxsize=16384)
def signature(name):
    name = _COPY.sub(" ", _DATE.sub(" ", name))
    name = _SERIAL.sub(r"\1", name)
    return tuple(_words(name, numbers=True))


@dataclass(frozen=True)
class Profile:
    name: tuple
    headings: tuple
    sheets: frozenset
    columns: frozenset
    body: frozenset


def profile(con, doc):
    key = doc["id"]
    name = signature(os.path.splitext(doc["name"])[0])
    headings, sheets, columns, body = [], set(), set(), Counter()
    # Даже у очень больших книг нужны только верхние строки каждого из первых листов.
    pages = con.execute("SELECT page,name FROM hb_sheets WHERE doc_id=? ORDER BY page LIMIT 8", (key,)).fetchall()
    for page, title in pages:
        if title not in ("Текст", "CSV") and not _GENERIC.fullmatch(title.strip()) and (label := signature(title)):
            sheets.add(label)
        rows = con.execute("""SELECT substr(text,1,1024),substr(data,1,4096) FROM chunks
                              WHERE doc_id=? AND page=? AND kind='grid'
                              ORDER BY cast(section AS integer) LIMIT 12""", (key, page))
        header = False
        for i, (text, data) in enumerate(rows):
            body.update(_words(text))
            if header:
                continue
            try:
                cells = [(col, tuple(_words(str(v)[:128]))) for col, v, _ in json.loads(data or "[]")[:48]]
            except (TypeError, ValueError):
                cells = [(col, tuple(_words(v))) for col, v in enumerate(text.split(" | "), 1)]
            labels = [(col, words) for col, words in cells if words]
            if len(labels) >= 2:
                columns.update(labels)
                header = True
            elif labels and i == 0:
                headings.append(signature(text))
    if not pages:
        rows = con.execute("""SELECT substr(title,1,160),substr(text,1,1024) FROM chunks
                              WHERE doc_id=? ORDER BY seq LIMIT 32""", (key,))
        for i, (title, text) in enumerate(rows):
            if i == 0:
                for t in (title, text):
                    if t and (phrase := tuple(_words(t[:160]))):
                        headings.append(phrase)
            body.update(_words((title or "") + " " + (text or "")))
    return Profile(name, tuple(headings), frozenset(sheets), frozenset(columns),
                   frozenset(t for t, _ in body.most_common(100)))


def _leads(phrase, label):
    # Сначала определяем тип. «Рапорт о проверке сводки» остаётся рапортом.
    first = next((w for w in phrase if not w.isdecimal()), None)
    return bool(first and label and first == label[0] and set(label).issubset(phrase))


def _similarity(left, right):
    """Коэффициент Дайса для текстовых и структурных признаков."""
    if not left or not right:
        return 0.
    return 2 * len(left & right) / (len(left) + len(right))


def _different_numbers(a, b):
    """Одинаковая форма отчёта цехов № 1 и № 2 не делает их взаимозаменяемыми."""
    if a == b or not any(w.isdecimal() for w in a) or not any(w.isdecimal() for w in b):
        return False
    return tuple(w for w in a if not w.isdecimal()) == tuple(w for w in b if not w.isdecimal())


def _neighbour(src, ref):
    if _different_numbers(src.name, ref.name):
        return 0., ""
    if src.columns and ref.columns:
        shared = src.columns & ref.columns
        terms = {w for _, words in shared for w in words} - _GENERIC_LABELS
        layout = _similarity(src.columns, ref.columns)
        same_sheet = bool(src.sheets & ref.sheets)
        if len(shared) >= 3 and len(terms) >= 2 and layout >= .7:
            if src.sheets and ref.sheets and not same_sheet:
                return .6, "похожая таблица с другим названием листа"
            if same_sheet:
                return .86, "совпадают название листа и столбцы"
            return .72 + .08 * layout, "совпадают столбцы таблицы"
        if len(shared) >= 2 and terms and same_sheet:
            return .78, "совпадают название листа и столбцы"
        if len(shared) >= 2 and terms:
            return .45 * layout, "похожая шапка таблицы"
        return 0., ""
    if src.sheets & ref.sheets:
        return .5, "совпадает название листа"
    if not src.sheets and not ref.sheets and not src.columns and not ref.columns:
        sim = _similarity(src.body, ref.body)
        if len((src.body & ref.body) - _GENERIC_LABELS) >= 6 and sim >= .45:
            return .86 * sim, "похожий текст"
    return 0., ""


def candidate(src, doc_id, folder, examples):
    label = signature(folder["name"])
    title = _leads(src.name, label)
    heading = any(_leads(t, label) for t in src.headings)
    sheet = any(_leads(t, label) for t in src.sheets)
    reasons, score = [], 0.
    if title:
        reasons.append("имя файла совпадает с названием папки")
        score = .86
    elif label and set(label).issubset(src.name):
        reasons.append("упоминание папки в имени файла")
        score = .28
    if heading or sheet:
        reasons.append("подходит заголовок документа" if heading else "подходит название листа")
        score = .94 if title else .84

    series = set()
    manual_series = False
    neighbours = []
    specific = any(not w.isdecimal() and w not in _NO_SERIES for w in src.name)
    for key, name, manual, ref in examples:
        if key == doc_id:
            continue
        if specific and src.name == ref.name:
            series.add(name.casefold())
            manual_series |= manual
        sim, why = _neighbour(src, ref)
        if sim:
            neighbours.append((sim, manual, why, name))
            neighbours.sort(reverse=True)
            del neighbours[3:]
    if neighbours:
        sim, manual, why, example = neighbours[0]
        # Несколько близких соседей полезнее среднего по всей неоднородной папке.
        support = sum(s >= sim - .07 for s, *_ in neighbours[1:3])
        similarity = min(.86, sim + .02 * support + .04 * manual)
        # Когда в двух папках один и тот же бланк, имя документа различает их.
        score = max(score, similarity)
        if (title or heading or sheet) and sim >= .7:
            score = max(score, .96)
        reasons.append(f"{why}, как в «{example}»")
    if series:
        reasons.insert(0, "похожий файл сюда перенесли вручную" if manual_series
                       else f"похожих имён в папке — {len(series)}")
        repeated = len(series) >= 2
        score = max(score, .99 if manual_series else .96 if repeated else .64)
        if neighbours and neighbours[0][0] >= .45:
            score = max(score, .98 if repeated else .89)
    return dict(folder=folder["id"], name=folder["name"], score=round(min(score, 1.), 3),
                reason=", ".join(reasons), title=title, heading=heading or sheet,
                manual=manual_series and len(src.name) >= 2)
