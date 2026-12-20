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
_ORDINAL = re.compile(r"^\s*\d{1,3}\s*[.)_]\s*(?=[а-яёa-z])", re.I)
_SERIAL = re.compile(r"(?<![а-яёa-z0-9])([а-яё]{2,})[.\s_-]*(№\s*)?(\d+)(?![а-яёa-z0-9])", re.I)
_KINDS = frozenset(si.stems("акт рапорт отчёт сводка приказ протокол договор счёт хроника заявка справка накладная"))
_SHIFT = {si.stem(adj): si.stem(noun) for adj, noun in (("ночная", "ночь"), ("дневная", "день"))}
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
            word = w if w.endswith("ив") else si.stem(w)
            yield _SHIFT.get(word, word)


@lru_cache(maxsize=16384)
def name_parts(name):
    """Серия не зависит от номера документа. Для папки отдельного дела номер обязателен."""
    name = _COPY.sub(" ", _DATE.sub(" ", name))
    name = _ORDINAL.sub("", name)
    refs = set()

    def record(match):
        word, sign, number = match.groups()
        # «Хр» без номера может означать, например, хранение.
        if sign and word.lower() in ("хр", "хрон"):
            word = "хроника"
        kind = next(_words(word), None)
        if kind not in _KINDS or (not sign and kind != "хроник"):
            return match.group()
        refs.add((kind, number))
        return word

    words = tuple(_words(_SERIAL.sub(record, name), numbers=True))
    return words, frozenset(refs)


@dataclass(frozen=True)
class Profile:
    name: tuple
    references: frozenset
    headings: tuple
    sheets: frozenset
    columns: frozenset
    body: frozenset


def profile(con, doc):
    key = doc["id"]
    name, references = name_parts(os.path.splitext(doc["name"])[0])
    headings, sheets, columns, body = [], set(), set(), Counter()
    # Даже у очень больших книг нужны только верхние строки каждого из первых листов.
    pages = con.execute("SELECT page,name FROM hb_sheets WHERE doc_id=? ORDER BY page LIMIT 8", (key,)).fetchall()
    for page, title in pages:
        if title not in ("Текст", "CSV") and not _GENERIC.fullmatch(title.strip()) and (label := name_parts(title)[0]):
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
                headings.append(name_parts(text)[0])
    if not pages:
        rows = con.execute("""SELECT substr(title,1,160),substr(text,1,1024) FROM chunks
                              WHERE doc_id=? ORDER BY seq LIMIT 32""", (key,))
        for i, (title, text) in enumerate(rows):
            if i == 0:
                for t in (title, text):
                    if t and (phrase := name_parts(t[:160])[0]):
                        headings.append(phrase)
            body.update(_words((title or "") + " " + (text or "")))
    return Profile(name, references, tuple(headings), frozenset(sheets), frozenset(columns),
                   frozenset(t for t, _ in body.most_common(100)))


def _leads(phrase, label):
    # «Сводка за ночь» и «Ночные сводки» совпадают. «Рапорт о проверке сводки» — нет.
    first = next((w for w in phrase if not w.isdecimal()), None)
    return bool(first in label and set(label).issubset(phrase))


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


def candidate(src, doc_id, folder, examples, *, inherited=(), digests=None):
    label, required = name_parts(folder["name"])
    # Даже идентичный бланк не разрешает перенос в папку другого дела.
    if not required.issubset(src.references):
        return None
    first = next((w for w in src.name if not w.isdecimal()), None)
    other_kind = first in _KINDS and first not in label and first not in inherited and not _KINDS.isdisjoint(label)
    title = _leads(src.name, label)
    heading = any(_leads(t, label) for t in src.headings)
    sheet = any(_leads(t, label) for t in src.sheets)
    reasons, score = [], 0.
    if title:
        reasons.append("имя файла совпадает с названием папки")
        # При выборе между «Акты» и «Акты приёмки» важен уточняющий признак.
        score = .96 if len(set(label)) > 1 else .86
    elif label and set(label).issubset(src.name):
        reasons.append("упоминание папки в имени файла")
        score = .28
    if heading or sheet:
        reasons.append("подходит заголовок документа" if heading else "подходит название листа")
        score = max(score, .94 if title else .84)

    # Номер меняется вместе с объектом. Для «Акт №…» и «… Хр. №…»
    # сопоставляем вид документа у номера с уже разложенными примерами.
    markers = {kind for kind, _ in src.references if kind in label and not other_kind}
    matching = set()
    matching_subject = set()
    matched_text = False
    series = set()
    manual_series = False
    neighbours = []
    seen_content = set()
    specific = any(not w.isdecimal() and w not in _NO_SERIES for w in src.name)
    for key, name, manual, ref in examples:
        if key == doc_id:
            continue
        # A renamed copy is not another example of a series. Different dates
        # can still be informative even when two empty workbooks are identical.
        original = _COPY.sub(" ", os.path.splitext(name)[0]).strip().casefold()
        if specific and src.name == ref.name:
            series.add(original)
            manual_series |= manual
        digest = digests.get(key) if digests else None
        sim, why = _neighbour(src, ref) if not digest or digest not in seen_content else (0., "")
        if digest and sim:
            seen_content.add(digest)
        if markers and ref.references:
            common = {kind for kind, _ in ref.references} & markers
            same_kind = src.name[:1] == ref.name[:1] and first in markers
            if common or same_kind:
                matching.add(original)
                # Для совпадения только по типу «Акт №…» нужен и похожий текст.
                # Иначе однотипная нумерация смешает акты разного назначения.
                matched_text |= sim > 0 and not src.columns and not ref.columns and not src.sheets and not ref.sheets
                if common.intersection(label[1:]):
                    matching_subject.add(original)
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
    if markers and not title:
        if matching:
            reasons.insert(0, f"такое же обозначение перед номером в файлах папки ({len(matching)})"
                           if matching_subject else f"похожие имена нумерованных документов ({len(matching)})")
            score = max(score, .84 if matched_text or len(matching_subject) >= 2 else .62)
        else:
            reasons.append("вид документа у номера совпадает с частью названия папки")
            score = max(score, .42)
    if other_kind and not heading and not sheet:
        score = min(score, .42)
    exact = bool(required and title)
    if exact:
        reasons.insert(0, "совпадает номер документа")
        score = 1.
    return dict(folder=folder["id"], name=folder["name"], score=round(min(score, 1.), 3),
                reason=", ".join(reasons), title=title, heading=heading or sheet,
                exact=exact, manual=manual_series and len(src.name) >= 2 and not other_kind)
