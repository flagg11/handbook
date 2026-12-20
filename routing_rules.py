"""Literal user conditions scoped to the current index. Rules never evaluate code."""
import json
import os

import searchindex as db

KEY = "filing:rules"
FIELDS = {"contains", "prefix", "format", "text", "sheet"}


def normalize(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def load(con):
    row = con.execute("SELECT value FROM meta WHERE key=?", (KEY,)).fetchone()
    return json.loads(row[0]) if row else []


def save(items, targets, formats):
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError("Разрешено до 100 правил")
    rules = []
    for item in items:
        if not isinstance(item, dict) or set(item) - FIELDS - {"folder", "enabled"}:
            raise ValueError("Неизвестное условие правила")
        fid = item.get("folder")
        enabled = item.get("enabled", True)
        if not isinstance(fid, str) or fid not in targets or not isinstance(enabled, bool):
            raise ValueError("Выберите существующую папку назначения")
        rule = dict(folder=fid, enabled=enabled)
        for field in sorted(FIELDS):
            value = item.get(field, "")
            if not isinstance(value, str) or len(value) > 200:
                raise ValueError("Условие должно содержать до 200 символов")
            value = value.strip()
            if value and field == "format":
                value = value.lower().lstrip(".")
                if value not in formats:
                    raise ValueError("Укажите поддерживаемый формат файла")
            if value:
                rule[field] = value
        if not FIELDS.intersection(rule):
            raise ValueError("Заполните хотя бы одно условие")
        rules.append(rule)
    with db.connect() as con:
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (KEY, json.dumps(rules, ensure_ascii=False)))
    return rules


def match(con, doc, rules, folders):
    name = normalize(doc["name"])
    ext = os.path.splitext(name)[1].lstrip(".")
    sheets = None
    pending = []
    for number, rule in enumerate(rules, 1):
        if not rule["enabled"] or rule["folder"] not in folders:
            continue
        if rule.get("format", ext) != ext or normalize(rule.get("contains", "")) not in name:
            continue
        if not name.startswith(normalize(rule.get("prefix", ""))):
            continue
        if "sheet" in rule:
            if sheets is None:
                sheets = [normalize(r[0]) for r in con.execute("SELECT name FROM hb_sheets WHERE doc_id=?", (doc["id"],))]
            if not any(normalize(rule["sheet"]) in sheet for sheet in sheets):
                continue
        pending.append((number, rule["folder"], normalize(rule.get("text", ""))))
    missing = {text for _, _, text in pending if text}
    if missing:
        for title, text in con.execute("SELECT title,text FROM chunks WHERE doc_id=? ORDER BY seq", (doc["id"],)):
            fragment = normalize((title or "") + " " + (text or ""))
            missing = {word for word in missing if word not in fragment}
            if not missing:
                break
    matches = {}
    for number, fid, text in pending:
        if text in missing or fid in matches:
            continue
        matches[fid] = dict(folder=fid, name=folders[fid]["name"], path=db.folder_path(fid, folders),
                            score=1., reason=f"Пользовательское правило №{number}")
    if not matches:
        return None
    best = next(iter(matches.values()))
    conflict = len(matches) > 1
    return dict(folder=db.INBOX if conflict else best["folder"], confidence=1., review=conflict,
                reason="Правила указывают на разные папки" if conflict else best["reason"],
                candidates=list(matches.values())[:3])
