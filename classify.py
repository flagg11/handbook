"""Распределение документов по пользовательским папкам и правилам учебной библиотеки."""
import math
import re
from collections import Counter
from dataclasses import dataclass

import filing
import routing
import routing_rules
import searchindex as si

HEAD_CHARS = 500
ACCEPT = 0.40  # минимум для лучшей папки
MARGIN = 0.06  # минимальный отрыв от второй
W_HEAD, W_KW, W_SIM = 0.40, 0.40, 0.20
HEAD_MISS_PENALTY = 0.6
TITLE_ZONE = 160  # сколько символов с начала считаем названием

TK = [r"технологическ\w+\s+карт", r"карт\w+\s+технологическ", r"\bтк[-\s]?\d"]

# (id, родитель, название, подсказки, системная)
FOLDER_TREE = [
    ("tk", None, "Технологические карты", None, False),
    ("tk-vent", "tk", "Вентиляция и кондиционирование", {
        "head": TK, "sat": 3,
        "kw": ["вентиляция", "вентилятор", "кондиционер", "фильтр", "фильтроэлемент", "воздуховод", "приточный",
               "вытяжной", "калорифер", "чиллер", "воздухообмен", "дифманометр", "вентиляционный"]}, False),
    ("tk-el", "tk", "Электроустановки и СЦБ", {
        "head": TK, "sat": 3,
        "kw": ["стрелочный", "электропривод", "светофор", "сцб", "реле", "релейный", "автоблокировка", "кабель",
               "дроссель", "рельсовая", "электрооборудование", "контакт", "блокировка"]}, False),
    ("tk-track", "tk", "Путевое хозяйство", {
        "head": TK, "sat": 3,
        "kw": ["рельс", "шпала", "балласт", "щебень", "выправка", "подбивка", "колея", "путь", "стык", "накладка",
               "рельсовый", "костыль", "путевой"]}, False),

    ("ot", None, "Охрана труда", None, False),
    ("ot-instr", "ot", "Инструкции по охране труда", {
        "head": [r"инструкци\w+\s+(?:№\s*\d+\s+)?по\s+охране\s+труда",
                 r"инструкци\w+\s+(?:№\s*\d+\s+)?по\s+(?:\bот\b|электробезопасности|технике безопасности)"],
        "sat": 3,
        "kw": ["охрана", "труд", "инструктаж", "спецодежда", "защиты", "пострадавший", "несчастный", "допуск",
               "безопасность", "травма", "наряд"]}, False),
    ("ot-height", "ot", "Работы на высоте", {
        "head": [r"работ\w*\s+на\s+высоте", r"при\s+работе\s+на\s+высоте"], "sat": 3,
        "kw": ["высота", "страховочный", "привязь", "каска", "лестница", "леса", "подмости", "падение", "строп",
               "карабин", "люлька", "ограждение"]}, False),
    ("ot-fire", "ot", "Пожарная безопасность", {
        "head": [r"пожарн\w+\s+безопасност", r"противопожарн", r"мерах\s+пожарной"], "sat": 3,
        "kw": ["пожар", "огнетушитель", "эвакуация", "возгорание", "пожарный", "горючий", "курение", "дым",
               "противопожарный", "гидрант"]}, False),

    ("norm", None, "Нормативные документы", None, False),
    ("norm-regs", "norm", "Регламенты и положения", {
        "head": [r"^\s*регламент", r"^\s*положени\w+\s+(?:о|об)\b", r"правила\s+внутреннего"] , "sat": 3,
        "kw": ["регламент", "положение", "периодичность", "ответственность", "обслуживание", "график", "порядок",
               "контроль", "руководитель", "подразделение"]}, False),
    ("norm-std", "norm", "Стандарты и ГОСТы", {
        "head": [r"национальн\w+\s+стандарт", r"\bгост\b", r"стандарт\s+организации", r"межгосударственн\w+\s+стандарт",
                 r"строительные\s+нормы"], "sat": 3,
        "kw": ["стандарт", "гост", "технические", "условия", "испытание", "классификация", "термины", "определения",
               "нормативные", "ссылки", "область", "применения", "требования"]}, False),

    ("acts", None, "Акты и протоколы", None, False),
    ("acts-insp", "acts", "Акты осмотров и приёмки", {
        "head": [r"^\s*акт\b", r"\bакт\s+(?:осмотра|приёмки|приемки|выполненных|обследования|сдачи)"], "sat": 3,
        "kw": ["осмотр", "комиссия", "приёмка", "замечание", "выявлено", "недостаток", "составлен", "подпись",
               "обследование", "сдача", "заключение", "рекомендовано"]}, False),
    ("acts-test", "acts", "Протоколы испытаний", {
        "head": [r"^\s*протокол", r"протокол\s+(?:№|n|испытани|измерени|проверк|замер)"], "sat": 3,
        "kw": ["испытание", "измерение", "сопротивление", "изоляция", "мегаомметр", "результат", "норма", "годен",
               "прибор", "температура", "давление", "замер", "проверка"]}, False),

    ("fin", None, "Договоры и закупки", None, False),
    ("fin-contracts", "fin", "Договоры", {
        "head": [r"^\s*договор", r"договор\s+(?:подряда|поставки|оказания|аренды|№)"], "sat": 3,
        "kw": ["заказчик", "подрядчик", "исполнитель", "стороны", "предмет", "стоимость", "оплата", "срок",
               "договор", "реквизиты", "неустойка", "расторжение"]}, False),
    ("fin-invoices", "fin", "Счета и накладные", {
        "head": [r"^\s*сч[её]т", r"товарная\s+накладная", r"накладная\s+№", r"сч[её]т-фактура"], "sat": 3,
        "kw": ["наименование", "ндс", "итого", "оплате", "количество", "цена", "сумма", "грузополучатель",
               "поставщик", "плательщик", "товар", "накладная"]}, False),

    ("hr", None, "Кадровые документы", None, False),
    ("hr-orders", "hr", "Приказы", {
        "head": [r"^\s*приказ\b", r"приказываю"], "sat": 3,
        "kw": ["приказываю", "назначить", "основание", "ознакомить", "возложить", "директор", "утвердить",
               "контроль", "исполнение", "приказ"]}, False),
    ("hr-jobs", "hr", "Должностные инструкции", {
        "head": [r"должностн\w+\s+инструкци"], "sat": 3,
        "kw": ["должностной", "обязанности", "права", "подчиняется", "квалификационные", "должность", "назначается",
               "освобождается", "работник", "должность"]}, False),

    (si.INBOX, None, "Входящие", None, True),
]

_counts = {}  # счётчики основ слов для учебных правил
_profiles = {}  # компактные признаки примеров только из последнего снимка
_last_tree = None


def forget(doc_id):
    _counts.pop((si.DB_PATH, doc_id), None)
    _profiles.pop((si.DB_PATH, doc_id), None)


def _doc_counts(doc_id):
    key = (si.DB_PATH, doc_id)
    if key not in _counts:
        parts = si.document_text(doc_id)
        _counts[key] = Counter(s for p in parts for s in si.stems(p["title"] + " " + p["text"]) if s not in si.STOP)
    return _counts[key]


def _vector(counts, idf):
    vec = {s: (1 + math.log(c)) * idf.get(s, 1.0) for s, c in counts.items()}
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {s: v / norm for s, v in vec.items()}


def clear():
    global _last_tree
    _last_tree = None
    _counts.clear()
    _profiles.clear()
    filing.name_parts.cache_clear()
    routing.period.cache_clear()


@dataclass
class Catalog:
    folders: dict
    rules: list
    examples: dict
    docs: list
    tree: routing.Tree
    groups: dict
    user_rules: list


def build_catalog():
    """Один набор примеров на весь разбор Входящих. Автоматические решения не служат примерами."""
    global _profiles, _last_tree
    rows = si.list_folders()
    fmap = {r["id"]: r for r in rows}
    parents = {r["parent_id"] for r in rows}
    skipped = set(si.descendants(si.INBOX, rows))
    targets = [r for r in rows if not r["system"] and r["id"] not in skipped]
    rules = [r for r in targets if r["hints"]]
    examples = {r["id"]: [] for r in targets if not r["hints"] and (not rules or r["id"] not in parents)}
    docs = []
    digests, groups = {}, {}
    previous, profiles = _profiles, {}
    with si.connect() as con:
        con.execute("BEGIN")
        # В режиме чтения индекс 1.2.0 ещё не содержит отметку ручного переноса.
        manual = "d.sort_manual" if any(r[1] == "sort_manual" for r in con.execute("PRAGMA table_info(docs)")) else "0"
        # Изменения идентификаторов фрагментов и правок учитывают даже повторное
        # распознавание части файла, когда отпечаток оригинала остаётся прежним.
        for row in con.execute(f"""SELECT d.id,d.folder,d.name,{manual},d.sha256,
                (SELECT max(id) FROM chunks WHERE doc_id=d.id),
                (SELECT max(id) FROM hb_edits WHERE doc_id=d.id AND state='active')
                FROM docs d WHERE d.status='indexed' AND d.auto=0 AND d.needs_review=0
                AND d.folder<>? AND coalesce(d.superseded_by,'')='' ORDER BY d.id""", (si.INBOX,)):
            key, fid, name, moved, digest, revision, edit = row
            if fid in skipped or fid not in fmap or fmap[fid]["system"]:
                continue
            doc = {"id": key, "folder": fid, "name": name}
            digests[key] = digest
            if rules:
                docs.append(doc)
            if fmap[fid]["hints"] or (rules and fid in parents):
                continue
            cache_key = si.DB_PATH, key
            version = name, digest, revision, edit
            cached = previous.get(cache_key)
            if not cached or cached[0] != version:
                cached = version, filing.profile(con, doc)
            profiles[cache_key] = cached
            examples.setdefault(fid, []).append((key, name, bool(moved), cached[1]))
        terms = tuple(map(tuple, con.execute("SELECT term,meaning FROM hb_terms ORDER BY term")))
        user_rules = routing_rules.load(con)
        allowed = {r["id"] for r in targets}
        user_rules = [r if r["folder"] in allowed else dict(r, enabled=False) for r in user_rules]
        # Connected editions and copies count as a single held-out family.
        members, links = {}, {}
        def find(key):
            links.setdefault(key, key)
            while links[key] != key:
                links[key] = links[links[key]]
                key = links[key]
            return key
        for key, digest, newer in con.execute("SELECT id,sha256,superseded_by FROM docs"):
            if digest:
                links[find(key)] = find(members.setdefault(digest, key))
            if newer:
                links[find(key)] = find(newer)
        families = {}
        for key in links:
            groups[key] = families.setdefault(find(key), set())
            groups[key].add(key)
    _profiles = profiles
    # A queue of new arrivals changes the inbox, but not the examples or the tree.
    # The cached tree retains its profiles, so ids cannot be recycled during comparison.
    stamp = (si.DB_PATH, terms, tuple((fid, fmap[fid]["parent_id"], fmap[fid]["name"],
             tuple((key, manual, id(p)) for key, _, manual, p in rows)) for fid, rows in examples.items()))
    cached = _last_tree
    if cached and stamp == cached[0]:
        tree = cached[1]
    else:
        tree = routing.Tree(fmap, examples, terms, digests)
        _last_tree = stamp, tree
    return Catalog(fmap, rules, examples, docs, tree, groups, user_rules)


def _ancestors(fid, fmap):
    chain = []
    while fid:
        chain.append(fid)
        fid = fmap[fid]["parent_id"] if fid in fmap else None
    return chain


def _rule_candidates(head, body_counts, catalog, excluded):
    targets, fmap = catalog.rules, catalog.folders
    head_l = head.lower()
    head_stems = set(si.stems(head))

    docs = [d for d in catalog.docs if d["id"] not in excluded]
    n_docs = len(docs) + 1
    df = Counter()
    for d in docs:
        df.update(_doc_counts(d["id"]).keys())
    df.update(body_counts.keys())
    idf = {s: math.log((n_docs + 1) / (c + 0.5)) + 1 for s, c in df.items()}
    doc_vec = _vector(body_counts, idf)

    members = {}
    for d in docs:
        members.setdefault(d["folder"], []).append(d["id"])

    out = []
    for f in targets:
        hints = f["hints"]
        # заголовок
        # в самом начале (название) вес полный, дальше слабый - акт может ссылаться на «ТК-027»
        head_hit, head_score = None, 0.0
        for pat in hints.get("head", []):
            m = re.search(pat, head_l, re.I | re.M)
            if m:
                s_ = 1.0 if m.start() < TITLE_ZONE else 0.35
                if s_ > head_score:
                    head_hit, head_score = m.group(0).strip(), s_
        # ключевые слова
        count, found = 0.0, []
        for kw in hints.get("kw", []):
            q = si.stem(kw)
            tf = sum(c for s, c in body_counts.items() if si.matches(s, q))
            if tf:
                contrib = min(1.0, 0.5 + 0.25 * (tf - 1)) + (0.5 if any(si.matches(s, q) for s in head_stems) else 0)
                count += contrib
                found.append(kw)
        kw_score = 1 - math.exp(-count / hints.get("sat", 3))
        # похожесть на то, что уже лежит в папке
        sim, sim_n = 0.0, 0
        ids = members.get(f["id"], [])
        if ids:
            centroid = Counter()
            for mid in ids:
                for s, v in _vector(_doc_counts(mid), idf).items():
                    centroid[s] += v
            norm = math.sqrt(sum(v * v for v in centroid.values())) or 1.0
            sim = sum(doc_vec.get(s, 0.0) * v / norm for s, v in centroid.items())
            sim_n = len(ids)
        sim_score = min(1.0, sim / 0.5)
        total = W_HEAD * head_score + W_KW * kw_score + W_SIM * sim_score
        out.append({"folder": f["id"], "name": f["name"], "score": round(total, 3), "head": head_hit, "head_score": head_score,
                    "words": found[:6], "similar": round(sim, 2), "similar_docs": sim_n})
    # если заголовок явно говорит о типе (акт, договор, ТК), а у папки есть свои
    # заголовочные признаки и они не совпали - штраф. иначе «Акт осмотра вентиляции»
    # уедет в ТК по вентиляции
    if any(c["head_score"] >= 1.0 for c in out):
        for c in out:
            if c["head_score"] < 1.0 and fmap[c["folder"]]["hints"].get("head"):
                c["score"] = round(c["score"] * HEAD_MISS_PENALTY, 3)
    for c in out:
        bits = []
        if c["head"]:
            bits.append(f"заголовок «{c['head']}»")
        if c["words"]:
            bits.append("ключевые слова " + ", ".join(c["words"][:5]))
        if c["similar_docs"] and c["similar"] >= 0.15:
            bits.append("похож на файлы папки")
        c["reason"] = ", ".join(bits) or "слабое сходство с текстом"
    return sorted(out, key=lambda c: -c["score"])


def _options(cands, fmap):
    return [dict(folder=c["folder"], name=c["name"], score=c["score"], reason=c["reason"],
                 path=si.folder_path(c["folder"], fmap)) for c in cands[:3] if c["score"] > 0]


def decide(cands, fmap, custom=False):
    top = _options(cands, fmap)
    if not top:
        return {"folder": si.INBOX, "confidence": 0.0, "review": True, "reason": "Нет подходящих папок", "candidates": []}
    best = cands[0]
    second = cands[1] if len(cands) > 1 else None
    margin = round(best["score"] - (second["score"] if second else 0.), 3)
    result = dict(folder=si.INBOX, confidence=best["score"], review=True, candidates=top)
    if custom:
        names = {c["folder"] for c in cands if c.get("title")}
        headings = {c["folder"] for c in cands if c.get("heading")}
        if names and headings and names.isdisjoint(headings):
            return dict(result, reason="Имя файла и заголовок указывают на разные папки")
        if best.get("exact"):
            # Подпапка конкретного дела уточняет общий раздел. Независимые
            # варианты с тем же номером по-прежнему требуют выбора.
            parents = _ancestors(best["folder"], fmap)[1:]
            if all(c["folder"] in parents or c["score"] <= best["score"] - filing.MARGIN for c in cands[1:]):
                return dict(result, folder=best["folder"], review=False, reason=best["reason"])
        # Явное исправление для конкретной серии важнее общего названия
        # папки. При двух разных ручных решениях снова спрашиваем пользователя.
        if best.get("manual") and not any(c.get("manual") for c in cands[1:]):
            return dict(result, folder=best["folder"], review=False, reason=best["reason"])
    if best["score"] < (filing.ACCEPT if custom else ACCEPT):
        return dict(result, reason=f"Недостаточно совпадений для переноса в «{top[0]['path']}»")
    if second and margin < (filing.MARGIN if custom else MARGIN):
        if not custom:
            pa, pb = _ancestors(best["folder"], fmap), _ancestors(second["folder"], fmap)
            common = next((x for x in pa if x in pb), None)
            if common and common != best["folder"]:
                return dict(result, folder=common, reason=f"Подходят «{best['name']}» и «{second['name']}», выбран общий раздел")
        return dict(result, reason=f"Подходят «{top[0]['path']}» и «{top[1]['path']}»")
    return dict(result, folder=best["folder"], review=not custom and best["score"] < .55, reason=best["reason"])


def classify_document(doc_id, *, catalog=None, holdout=False):
    catalog = catalog or build_catalog()
    excluded = catalog.groups.get(doc_id, {doc_id}) if holdout else {doc_id}
    if catalog.user_rules:
        with si.connect() as con:
            row = con.execute("SELECT id,name FROM docs WHERE id=?", (doc_id,)).fetchone()
            if not row:
                raise LookupError("Файл не найден")
            hit = routing_rules.match(con, row, catalog.user_rules, catalog.folders)
            if hit:
                return hit
    cands = []
    if catalog.rules:
        parts = si.document_text(doc_id)
        head = "\n".join(p["text"] for p in parts)[:HEAD_CHARS]
        cands = _rule_candidates(head, _doc_counts(doc_id), catalog, excluded)
    if not catalog.examples:
        return decide(cands, catalog.folders)

    with si.connect() as con:
        row = con.execute("SELECT id,name FROM docs WHERE id=?", (doc_id,)).fetchone()
        if not row:
            raise LookupError("Файл не найден")
        src = filing.profile(con, dict(row))
    custom = catalog.tree.rank(doc_id, row["name"], src, excluded)
    if cands:
        # В учебном режиме можно добавлять собственные папки. Правила образуют
        # самостоятельный вариант с прежним порогом и общим разделом при ничьей.
        rule = decide(cands, catalog.folders)
        if rule["folder"] != si.INBOX:
            fid = rule["folder"]
            custom.append(dict(folder=fid, name=catalog.folders[fid]["name"], reason=rule["reason"],
                               score=.82 if rule["review"] else .9, rule=rule))
    custom.sort(key=lambda c: -c["score"])
    result = decide(custom, catalog.folders, custom=True)
    if custom and "rule" in custom[0] and result["folder"] != si.INBOX:
        return dict(custom[0]["rule"], candidates=result["candidates"])
    return result


def quality(limit=80):
    """Round-robin across folders. Hold out each family from every scoring channel."""
    catalog = build_catalog()
    folders = catalog.folders
    by_folder = {}
    for doc in catalog.docs:
        by_folder.setdefault(doc["folder"], []).append((doc["id"], doc["name"]))
    if not catalog.rules:
        for fid, rows in catalog.examples.items():
            if rows:
                by_folder[fid] = [(key, name) for key, name, *_ in rows]
    seen = set()
    totals = dict(exact=0, parent=0, left=0, wrong=0)
    trials = []
    eligible = sum(map(len, by_folder.values()))
    while by_folder and len(trials) < limit:
        for fid in list(by_folder):
            key, name = by_folder[fid].pop()
            if not by_folder[fid]:
                del by_folder[fid]
            if key in seen:
                continue
            seen.update(catalog.groups.get(key, {key}))
            try:
                result = classify_document(key, catalog=catalog, holdout=True)
            except LookupError:
                continue
            dest = result["folder"]
            outcome = ("left" if dest == si.INBOX else "exact" if dest == fid else
                       "parent" if dest in _ancestors(fid, folders)[1:] else "wrong")
            totals[outcome] += 1
            trials.append(dict(name=name, expected=si.folder_path(fid, folders), outcome=outcome,
                               predicted=si.folder_path(dest, folders) if dest != si.INBOX else "",
                               reason=result["reason"]))
            if len(trials) >= limit:
                break
    return dict(eligible=eligible, tested=len(trials), totals=totals, trials=trials)
