"""Read-only projections over indexed worksheets and extracted document tables."""
import hashlib
import io
import json
import re
from decimal import Decimal
from pathlib import Path

from flask import jsonify, request, send_file

ROW_WINDOW = 80
COL_WINDOW = 16
RANGE_LIMIT = 50000
_NUMBER = re.compile(r"[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+-]?\d{1,3})?")


class TableError(ValueError):
    """Public validation detail, independent of filenames and cell contents."""


def _fold(value):
    return value.casefold().replace("ё", "е")


def _key(value):
    value = value.strip().replace("\xa0", "").replace("\u202f", "")
    if _NUMBER.fullmatch(value):
        return 0, Decimal(value.replace(",", "."))
    return 1, _fold(value)


def _number(name, default, low, high):
    try:
        value = int(request.args.get(name, default))
        if low <= value <= high:
            return value
    except ValueError:
        pass
    raise TableError("Проверьте границы таблицы")


def _filters():
    filters = json.loads(request.args.get("filters", "{}"))
    if not isinstance(filters, dict) or len(filters) > 80:
        raise TableError("Проверьте фильтры столбцов")
    parsed = {}
    for key, value in filters.items():
        if not re.fullmatch(r"[1-9]\d{0,4}", key) or not isinstance(value, str) or len(value) > 160:
            raise TableError("Проверьте фильтры столбцов")
        if value.strip():
            parsed[int(key)] = _fold(value.strip())
    return parsed


def _cells(raw):
    if isinstance(raw, list):  # extracted table, rectangular with possible short rows
        return {i: value for i, value in enumerate(raw, 1)}
    return {col: value or formula for col, value, formula in json.loads(raw)}


def _grid_rows(con, key, sheet):
    cursor = con.execute(
        "SELECT section, data FROM chunks WHERE doc_id=? AND page=? AND kind='grid' ORDER BY seq",
        (key, sheet),
    )
    for row in cursor:
        yield int(row["section"]), sheet, row["data"]


def _table_rows(chunk):
    segments = json.loads(chunk["geom"] or "[]")
    for i, row in enumerate(json.loads(chunk["data"])):
        page = next((seg["page"] for seg in segments if seg["r0"] <= i < seg["r1"]), chunk["page"])
        yield i + 1, page, row


def _project(source, header, filters, query, sort, descending):
    """Keep row coordinates and compact source data, never expand a sparse sheet into a matrix."""
    cols, matches, blanks = set(), [], []
    first = None
    count = 0
    for row in source:
        count += 1
        cells = _cells(row[2])
        cols.update(cells)
        if count == 1 and header:
            first = row
            continue
        if query and not any(query in _fold(v) for v in cells.values()):
            continue
        if any(s not in _fold(cells.get(k, "")) for k, s in filters.items()):
            continue
        if not sort:
            matches.append(row)
        else:
            value = cells.get(sort, "").strip()
            if value:
                matches.append((_key(value), row))
            else:
                blanks.append(row)
    if sort:
        matches.sort(key=lambda pair: pair[0], reverse=descending)
        matches = [pair[1] for pair in matches] + blanks
    if first:
        matches.insert(0, first)
    return matches, sorted(cols), count


def _xlsx(name, title, rows, columns, header):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    # openpyxl would silently truncate longer cells. Validate before opening a stream.
    positions = {col: pos for pos, col in enumerate(columns, 1)}
    for _, _, raw in rows:
        if isinstance(raw, list) or len(raw) > 32767:
            if any(col in positions and len(text) > 32767 for col, text in _cells(raw).items()):
                raise TableError("В ячейке больше 32 767 символов. Скопируйте диапазон или исключите эту ячейку.")
    # Keep zero-padded identifiers and formula-looking strings as plain text.
    sparse = len(rows) * len(columns) > 4000000
    workbook = Workbook(write_only=not sparse)
    sheet = workbook.active if sparse else workbook.create_sheet()
    sheet.title = re.sub(r"[\[\]:*?/\\]", "_", ILLEGAL_CHARACTERS_RE.sub("", title))[:31] or "Таблица"
    if header:
        sheet.freeze_panes = "A2"
    for n, (_, _, raw) in enumerate(rows, 1):
        values = []
        for col, text in sorted(_cells(raw).items()):
            pos = positions.get(col)
            if pos is None or not text:
                continue
            cell = sheet.cell(n, pos) if sparse else WriteOnlyCell(sheet)
            if re.fullmatch(r"-?(?:0|[1-9]\d*)(?:[.,]\d+)?", text) and len(text) <= 15:
                cell.value = Decimal(text.replace(",", "."))
            else:
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", text)
                cell.data_type = "s"
            if not sparse:
                values.extend([None] * (pos - len(values) - 1))
                values.append(cell)
        if not sparse:
            sheet.append(values)
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return send_file(stream, as_attachment=True, download_name=Path(name).stem + " — таблица.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _view(hb, key):
    opts = request.args
    is_sheet = "sheet" in opts
    if is_sheet == ("table" in opts):
        raise TableError("Выберите лист или таблицу")
    mode = opts.get("format", "window")
    if mode not in ("window", "range", "xlsx"):
        raise TableError("Неизвестный формат")
    sort = _number("sort", 0, 0, 16384)
    header = bool(_number("header", 1, 0, 1))
    filters = _filters()
    with hb.index.connect() as con:
        con.execute("BEGIN")
        doc = con.execute("SELECT status,name,sha256 FROM docs WHERE id=?", (key,)).fetchone()
        if not doc:
            return hb._error("Документ удалён", 404)
        rev = (doc["sha256"] or "")[:16]
        if doc["status"] != "indexed" or (opts.get("rev") and opts["rev"] != rev):
            return hb._error("Документ изменился. Откройте его заново.", 409)
        if is_sheet:
            sheet = _number("sheet", 0, 1, 256)
            info = con.execute("SELECT name FROM hb_sheets WHERE doc_id=? AND page=?", (key, sheet)).fetchone()
            if not info:
                return hb._error("Лист не найден", 404)
            title = info["name"]
            source = _grid_rows(con, key, sheet)
            version = rev
        else:
            table = _number("table", 0, 1, 2**63 - 1)
            chunk = con.execute("SELECT title,page,data,geom FROM chunks WHERE doc_id=? AND id=? AND kind='table'",
                                (key, table)).fetchone()
            if not chunk or not chunk["data"]:
                return hb._error("Таблица изменилась. Откройте её заново.", 409)
            title = chunk["title"] or "Таблица"
            source = _table_rows(chunk)
            version = hashlib.sha256(chunk["data"].encode()).hexdigest()[:16]
        if opts.get("version") and opts["version"] != version:
            return hb._error("Содержимое таблицы изменилось. Откройте её заново.", 409)
        rows, columns, count = _project(source, header, filters, _fold(opts.get("q", "").strip()),
                                        sort, opts.get("dir") == "desc")

    # Selection indices are positions in the sorted/filtered view, not source addresses.
    total, width = len(rows), len(columns)
    header = int(header and total > 0)
    if mode != "window":
        if not total or not width:
            raise TableError("Нет данных")
        r1 = _number("r1", 1, 1, total)
        r2 = _number("r2", total, r1, total)
        c1 = _number("c1", 1, 1, width)
        c2 = _number("c2", width, c1, width)
        if mode == "xlsx":
            return _xlsx(doc["name"], title, rows[r1-1:r2], columns[c1-1:c2], header and r1 == 1)
        if (r2-r1+1)*(c2-c1+1) > RANGE_LIMIT:
            raise TableError("Выделите до 50 000 ячеек или скачайте XLSX")
        values = []
        for _, _, raw in rows[r1-1:r2]:
            cells = _cells(raw)
            values.append([cells.get(col, "") for col in columns[c1-1:c2]])
        return jsonify(rows=values)

    start = _number("start", 0, 0, 1048576)
    left = _number("left", 0, 0, 16384)
    frozen = min(_number("pin", 1, 0, 3), width)
    if "row" in opts:
        goal = _number("row", 1, 1, 1048576)
        start = next((i-header for i, row in enumerate(rows) if row[0] == goal), 0)
    if "col" in opts:
        goal = _number("col", 1, 1, 16384)
        left = columns.index(goal)-frozen if goal in columns else 0
    start = max(0, min(start, total-header-1)) // ROW_WINDOW * ROW_WINDOW
    left = max(0, min(left, width-frozen-1)) // COL_WINDOW * COL_WINDOW
    rowpos = list(range(header)) + list(range(header+start, min(total, header+start+ROW_WINDOW)))
    colpos = list(range(frozen)) + list(range(frozen+left, min(width, frozen+left+COL_WINDOW)))
    window = []
    for i in rowpos:
        number, page, raw = rows[i]
        cells = _cells(raw)
        window.append(dict(pos=i+1, number=number, page=page, cells=[cells.get(columns[j], "") for j in colpos]))
    return jsonify(title=title, version=version, header=header, count=count, total=total, width=width,
                   start=start, left=left, pin=frozen, row_step=ROW_WINDOW, col_step=COL_WINDOW,
                   rows=window, columns=[dict(pos=j+1, number=columns[j]) for j in colpos])


def register(hb):
    @hb.app.get("/api/docs/<doc_id>/table-view")
    def table_view(doc_id):
        try:
            return _view(hb, doc_id)
        except TableError as e:
            return hb._error(str(e))
        except (ValueError, RecursionError):
            # Never include values from source files in HTTP error details.
            return hb._error("Проверьте параметры таблицы или границы выделения")
