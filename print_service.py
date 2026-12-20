"""Read-only print inputs. Source pages use the existing, authenticated PNG route."""
import json

from flask import jsonify, request

ROW_BATCH = 300
BATCH_BYTES = 2 * 1024**2


def register(hb):
    @hb.app.get("/api/docs/<doc_id>/print-data")
    def print_data(doc_id):
        """Stream sparse sheets in bounded batches or select an extracted table."""
        with hb.index.connect() as con:
            con.execute("BEGIN")
            doc = con.execute("SELECT status, sha256 FROM docs WHERE id=?", (doc_id,)).fetchone()
            if not doc:
                return hb._error("Документ не найден", 404)
            rev = request.args.get("rev", "")
            if doc["status"] != "indexed" or (rev and rev != (doc["sha256"] or "")[:16]):
                return hb._error("Документ изменился. Обновите список и повторите печать.", 409)
            if "sheet" in request.args:
                page = request.args.get("sheet", 0, type=int)
                first = request.args.get("first", 1, type=int)
                last = request.args.get("last", 1048576, type=int)
                if not (1 <= page <= 256 and 1 <= first <= last <= 1048576):
                    return hb._error("Проверьте номера листа и строк")
                info = con.execute(
                    "SELECT name, rows, cols FROM hb_sheets WHERE doc_id=? AND page=?", (doc_id, page)
                ).fetchone()
                if not info:
                    return hb._error("Лист не найден", 404)
                rows, size = [], 0
                cursor = con.execute(
                    "SELECT CAST(section AS INTEGER), data FROM chunks WHERE doc_id=? AND page=? "
                    "AND kind='grid' AND CAST(section AS INTEGER) BETWEEN ? AND ? "
                    "ORDER BY CAST(section AS INTEGER) LIMIT ?",
                    (doc_id, page, first, last, ROW_BATCH + 1),
                )
                for num, raw in cursor:
                    size += len(raw.encode("utf-8"))
                    if rows and (size > BATCH_BYTES or len(rows) >= ROW_BATCH):
                        return jsonify(sheet=dict(info), rows=rows, more=num)
                    rows.append((num, json.loads(raw)))
                return jsonify(sheet=dict(info), rows=rows, more=None)
            if "table" in request.args:
                key = request.args.get("table", 0, type=int)
                if not 0 < key < 2**63:
                    return hb._error("Проверьте номер таблицы")
                row = con.execute(
                    "SELECT title, page, data FROM chunks WHERE doc_id=? AND id=? AND kind='table'",
                    (doc_id, key),
                ).fetchone()
                if not row or not row["data"]:
                    return hb._error("Таблица изменилась. Откройте документ заново.", 409)
                return jsonify(title=row["title"], page=row["page"], rows=json.loads(row["data"]))
            return jsonify(tables=[dict(r) for r in con.execute(
                "SELECT id, title, page, page_to FROM chunks WHERE doc_id=? AND kind='table' ORDER BY seq",
                (doc_id,),
            )])
