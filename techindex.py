"""Derived engineering index. The editable chunks are always the source of truth."""
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby

import units

VERSION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS hb_tech_index(doc_id TEXT PRIMARY KEY, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS hb_tech_items(
    id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL, chunk_id INTEGER NOT NULL,
    model TEXT, context TEXT, uncertain INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS hb_tech_values(
    item_id INTEGER NOT NULL, chunk_id INTEGER NOT NULL, page INTEGER, r INTEGER, col INTEGER,
    quantity TEXT NOT NULL, unit TEXT, op TEXT, low REAL, high REAL, raw TEXT, source_text TEXT,
    field TEXT);
CREATE INDEX IF NOT EXISTS tech_by_doc ON hb_tech_items(doc_id);
CREATE INDEX IF NOT EXISTS tech_by_chunk ON hb_tech_items(chunk_id);
CREATE INDEX IF NOT EXISTS tech_by_quantity ON hb_tech_values(quantity,low,high);
CREATE INDEX IF NOT EXISTS tech_by_item ON hb_tech_values(item_id);
CREATE TRIGGER IF NOT EXISTS tech_remove_values AFTER DELETE ON hb_tech_items
    BEGIN DELETE FROM hb_tech_values WHERE item_id=old.id; END;
CREATE TRIGGER IF NOT EXISTS tech_remove_item AFTER DELETE ON chunks
    BEGIN DELETE FROM hb_tech_items WHERE chunk_id=old.id; END;
CREATE TRIGGER IF NOT EXISTS tech_remove_doc AFTER DELETE ON docs
    BEGIN DELETE FROM hb_tech_index WHERE doc_id=old.id; END;
"""

_MODEL = re.compile(r"(?i)модель|артикул|марка\b|^тип\b|обозначение|наименование|изделие")
_VERTICAL = re.compile(r"(?i)параметр|характеристик|показател|величин")
_ORDINAL = re.compile(r"(?i)^(?:№|п/?п\b|ном[её]р\b|индекс\b|код\b)")
_CODE = re.compile(r"(?<!\w)[А-ЯA-ZЁ][А-ЯA-ZЁа-яa-z]{0,14}[-–]?\d+[\w./-]*(?!\w)")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z])|;\s*(?=[А-ЯA-ZЁ]+[-–]?\d)")
_SPEC = re.compile(r"(?i)^(?:номинальн\w* |рабоч\w* |потребляем\w* )?"
                   r"(?:напряжени\w*|ток|мощност\w*|давлени\w*|частот\w*|масс\w*|"
                   r"температур\w*|скорост\w*|расход\w*|диаметр\w*|толщин\w*|сопротивлени\w*)\b")


@dataclass
class Fact:
    value: units.Value
    chunk: int
    page: int
    row: int
    col: int
    raw: str
    source: str
    field: str = ""


def _store(con, key, model, context, facts, uncertain=False):
    if not facts:
        return
    cursor = con.execute(
        "INSERT INTO hb_tech_items(doc_id,chunk_id,model,context,uncertain) VALUES(?,?,?,?,?)",
        (key, facts[0].chunk, model[:180], context[:2500], int(uncertain)))
    con.executemany("INSERT INTO hb_tech_values VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        (cursor.lastrowid, f.chunk, f.page, f.row, f.col, f.value.key, f.value.unit,
         f.value.op, f.value.low, f.value.high, f.raw, f.source, f.field[:240]) for f in facts))


def _page(chunk, geom, row):
    return next((g["page"] for g in geom if g.get("r0", 0) <= row-1 < g.get("r1", 0)), chunk["page"])


def _hyphens(con, key, page):
    """Some PDF fonts emit a soft hyphen for a printed minus or range dash.
    Older chunk text dropped these characters. Use only unambiguous original
    tokens on the same page, leaving the full-text index and edits untouched.
    """
    row = con.execute("SELECT words FROM pages WHERE doc_id=? AND page=?", (key, page)).fetchone()
    if not row or "\xad" not in (row[0] or ""):
        return {}
    tokens = {w[0].strip(".,;:()[]") for w in json.loads(row[0]) if w}
    fixes = {}
    for token in tokens:
        if "\xad" in token and re.search(r"\xad\d", token):
            flat = token.replace("\xad", "")
            if flat not in tokens:
                fixes[flat] = token if flat not in fixes else flat
    return fixes


def _paragraphs(con, key, chunk, hyphens):
    geom = json.loads(chunk["geom"] or "[]")
    # Join adjacent, labelled lines only below an explicit single-model heading.
    # A paragraph break, new page, repeated quantity or free text ends its scope.
    model, lines, pending = "", [], []
    i = 0
    for line in chunk["text"].splitlines() + [""]:
        line = line.strip()
        i += bool(line)
        page = _page(chunk, geom, i)
        if line and not chunk["edited"] and (fixes := hyphens(page)):
            line = re.sub(r"\w+(?:[.,]\d+)*", lambda m: fixes.get(m[0], m[0]), line)
        for original in _SENTENCE.split(line):
            part = original.replace("\xad", "-")
            values = list(units.readings(part))
            codes = _CODE.findall(part)
            facts = [Fact(v, chunk["id"], page, i, 0, part[v.start:v.end],
                          original[v.start:v.end].replace("\xad", "")) for v in values]
            if model:
                if (len(values) == 1 and not codes and _SPEC.match(part) and len(lines) < 14
                        and page == heading_page and all(f.value.key != values[0].key for f in pending)):
                    lines.append(part)
                    pending.extend(facts)
                    continue
                _store(con, key, model, " ".join(lines), pending)
                model, lines, pending = "", [], []
            if not facts:
                if (len(codes) == 1 and len(part) <= 120 and
                        (part.strip(" :.") == codes[0] or _MODEL.search(part) or
                         re.search(r"(?i)привод|двигател|насос|компрессор|вентилятор|параметр", part))):
                    model, lines, heading_page = codes[0], [part], page
                continue
            # Do not silently combine multiple devices or two sets of specifications.
            ambiguous = len(set(codes)) > 1 or len({v.key for v in values}) < len(values)
            _store(con, key, codes[0] if len(codes) == 1 else "", part, facts, ambiguous)


def _cell_facts(chunk_id, page, r, col, text, inherited, label):
    for v in units.readings(text.replace("\xad", "-"), inherited=inherited, label=label):
        source = text[v.start:v.end]
        raw = source.replace("\xad", "-")
        if inherited and source[-1].isdigit():
            raw += " " + inherited
        yield Fact(v, chunk_id, page, r, col, raw, source, label)


def _table(con, key, rows):
    """Stream horizontal rows. A named model column can instead own several parameter rows."""
    header, column_units, vertical = {}, {}, {}
    model_col = parameter_col = None
    ordinal_cols = set()

    def finish_columns():
        for col, facts in vertical.items():
            _store(con, key, header[col], header[col] + " " + " ".join(f.raw for f in facts),
                   facts, len({f.value.key for f in facts}) != len(facts))

    for chunk_id, page, r, cells in rows:
        if not cells:
            continue
        first = min(cells)
        label = cells[first]
        # Only a heading row can supply units for following rows. Never carry a data value forward.
        looks_header = any(_VERTICAL.search(s) or _MODEL.search(s) or
                           (len(s) <= 200 and not s[0].isdigit() and units.header_unit(s)) for s in cells.values())
        heading = (not header or looks_header) and not any(
            re.match(r"^(?:(?:от|до|не более|не менее)\s+)?[<>≥≤=+\-−]?\d", s, re.I)
            or next(units.readings(s), None) for s in cells.values())
        if heading:
            finish_columns()
            header = cells
            model_col = next((i for i, s in header.items() if _MODEL.search(s)), None)
            parameter_col = next((i for i, s in header.items() if _VERTICAL.search(s)), None)
            ordinal_cols = {i for i, s in header.items() if _ORDINAL.search(s)}
            column_units = {i: units.header_unit(s) for i, s in header.items()}
            vertical = {i: [] for i, s in header.items() if i != parameter_col and _CODE.search(s)} if parameter_col else {}
            continue
        # A separate unit column ("0,35–0,55 | МПа") or row label ("Расход, м³/ч").
        label = cells.get(parameter_col, label)
        isolated = {units.unit_for(s) for s in cells.values() if len(s) <= 24} - {None}
        row_unit = next(iter(isolated)) if len(isolated) == 1 else None
        if not row_unit and len(label) <= 200 and not any(ch.isdigit() for ch in label.split(",")[0]):
            row_unit = units.header_unit(label)
        facts = []
        for col, text in cells.items():
            if col in ordinal_cols or not any(ch.isdigit() for ch in text):
                continue
            inherited = column_units.get(col) or (row_unit if col != model_col else None)
            field = ((label + " ") if row_unit else "") + header.get(col, "")
            found = list(_cell_facts(chunk_id, page, r, col, text, inherited, field))
            if col in vertical:
                vertical[col].extend(found)
            else:
                facts.extend(found)
        if facts:
            model = cells.get(model_col, "") or (label if facts[0].col != first else "")
            context = " | ".join(cells.values())
            _store(con, key, model, context, facts, len({f.value.key for f in facts}) != len(facts))
    finish_columns()


def _grid_rows(chunks):
    for ch in chunks:
        cells = {col: str(val).strip() for col, val, formula in json.loads(ch["data"] or "[]")
                 if str(val).strip()}
        # Formulas without cached results are not measurements.
        yield ch["id"], ch["page"], int(ch["section"]), cells


def _pdf_rows(ch):
    geom = json.loads(ch["geom"] or "[]")
    for n, row in enumerate(json.loads(ch["data"] or "[]"), 1):
        yield ch["id"], _page(ch, geom, n), n, {
            i: str(v).strip() for i, v in enumerate(row, 1) if str(v).strip()}


def reindex(con, doc_id, chunk_id=None):
    """Called after edit reconciliation, in the same transaction as FTS and the document."""
    where, params = ("doc_id=?", (doc_id,)) if chunk_id is None else ("chunk_id=?", (chunk_id,))
    con.execute("DELETE FROM hb_tech_items WHERE " + where, params)
    @lru_cache(maxsize=4)
    def hyphens(page):
        return _hyphens(con, doc_id, page)

    records = con.execute("SELECT id,kind,page,section,text,data,geom,edited FROM chunks WHERE "
                          + ("doc_id=?" if chunk_id is None else "id=?") + " ORDER BY seq", params)
    for (kind, page), group in groupby(records, lambda r: (r["kind"], r["page"])):
        if kind == "grid":
            _table(con, doc_id, _grid_rows(group))
        else:
            for ch in group:
                if kind == "table":
                    _table(con, doc_id, _pdf_rows(ch))
                else:
                    _paragraphs(con, doc_id, ch, hyphens)
    if chunk_id is None:
        con.execute("INSERT OR REPLACE INTO hb_tech_index VALUES(?,?)", (doc_id, VERSION))


def migrate(con):
    """Additive migration: read existing chunks, including manual edits, without opening originals."""
    if "field" not in {r[1] for r in con.execute("PRAGMA table_info(hb_tech_values)")}:
        con.execute("ALTER TABLE hb_tech_values ADD COLUMN field TEXT")
    pending = con.execute("""SELECT id FROM docs WHERE status='indexed' AND NOT EXISTS
        (SELECT 1 FROM hb_tech_index i WHERE i.doc_id=docs.id AND version=?)""", (VERSION,)).fetchall()
    for doc in pending:
        reindex(con, doc[0])
