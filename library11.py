"""Shared labels, on-demand archives, storage warnings and queue estimates."""
import os
import re
import shutil
import tempfile
import threading
import time
import zipfile
from collections import deque
from pathlib import Path

from flask import jsonify, request, send_file

import searchindex as db

MAX_ARCHIVE = 512 * 1024**2
MAX_FILES = 3000
_ARCHIVES = threading.BoundedSemaphore(2)


def disk_low(directory):
    try:
        usage = shutil.disk_usage(directory)
        return usage.free < min(1024**3, max(128 * 1024**2, usage.total // 20))
    except OSError:
        return False


class QueueStats:
    """Forecast single-worker throughput from recently completed jobs in this run."""
    def __init__(self):
        self.lock = threading.Lock()
        self.recent = deque(maxlen=32)
        self.active = {}

    def start(self, key):
        with self.lock:
            self.active[key] = time.monotonic()

    def finish(self, key, kind):
        with self.lock:
            start = self.active.pop(key, None)
            if start is not None and kind:
                self.recent.append((kind, max(.01, time.monotonic() - start)))

    def estimate(self, rows, paused=False):
        with self.lock:
            samples = list(self.recent)
            active = self.active.copy()
        seconds = 0
        for key, path in rows:
            kind = Path(path).suffix.lower()
            timings = [t for k, t in samples if k == kind] or [t for k, t in samples]
            if not timings or paused:
                return {"remaining": len(rows), "paused": paused, "seconds": None}
            mean = sum(timings) / len(timings)
            elapsed = time.monotonic() - active[key] if key in active else 0
            seconds += max(mean / 5, mean - elapsed)
        return {"remaining": len(rows), "paused": paused, "seconds": max(1, round(seconds)) if rows else 0}


queue_stats = QueueStats()


def _part(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name).strip(' .') or 'Документ'
    if re.fullmatch(r'(?i)(?:con|prn|aux|nul|lpt\d|com\d)(?:\..*)?', name):
        name = '_' + name
    return name


def _paths(hb, ids):
    docs = {d["id"]: d for d in hb.index.list_documents()}
    folders = {f["id"]: f for f in hb.index.list_folders()}
    paths, names = [], set()
    total = 0
    for key in ids:
        doc = docs.get(key)
        if not doc or not hb._source_allowed(doc) or not os.path.isfile(doc["path"]):
            raise ValueError("Один из файлов недоступен. Обновите список и попробуйте снова.")
        total += os.path.getsize(doc["path"])
        if total > MAX_ARCHIVE:
            raise ValueError("Общий размер превышает 512 МБ. Скачайте документы частями.")
        parts, fid, seen = [], doc["folder"], set()
        while fid in folders and fid not in seen:
            seen.add(fid)
            parts.append(_part(folders[fid]["name"]))
            fid = folders[fid]["parent_id"]
        stem, ext = os.path.splitext(_part(doc["name"]))
        directory = "/".join(reversed(parts))
        prefix = directory + "/" if directory else ""
        name = prefix + stem + ext
        counter = 1
        while name.casefold() in names:
            counter += 1
            name = f"{prefix}{stem} ({counter}){ext}"
        names.add(name.casefold())
        paths.append((doc, name))
    return paths


def register(hb):
    @hb.app.patch("/api/labels/<kind>/<item_id>")
    def set_label(kind, item_id):
        data = request.get_json(silent=True) or {}
        if kind not in ("doc", "folder") or not data or set(data) - {"pinned", "color"}:
            return hb._error("Проверьте параметры метки")
        if "pinned" in data and type(data["pinned"]) is not bool:
            return hb._error("Проверьте параметр закрепления")
        color = data.get("color", "")
        if not isinstance(color, str) or color and not re.fullmatch("#[a-fA-F0-9]{6}", color):
            return hb._error("Некорректный цвет метки")
        with db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            exists = "SELECT 1 FROM docs WHERE id=?" if kind == "doc" else "SELECT 1 FROM folders WHERE id=?"
            if not c.execute(exists, (item_id,)).fetchone():
                return hb._error("Объект не найден", 404)
            old = c.execute("SELECT pinned,color FROM hb_labels WHERE kind=? AND object_id=?",
                            (kind, item_id)).fetchone() or (0, "")
            pin = bool(data.get("pinned", old[0]))
            color = data.get("color", old[1]).lower()
            if pin or color:
                c.execute("INSERT OR REPLACE INTO hb_labels(kind,object_id,pinned,color) VALUES(?,?,?,?)",
                          (kind, item_id, pin, color))
            else:
                c.execute("DELETE FROM hb_labels WHERE kind=? AND object_id=?", (kind, item_id))
            c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('labels:updated',?)", (str(time.time_ns()),))
        return jsonify(pinned=pin, color=color)

    @hb.app.post("/api/download/zip")
    def download_zip():
        ids = (request.get_json(silent=True) or {}).get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_FILES or not all(isinstance(x, str) for x in ids):
            return hb._error("Выберите от 1 до 3000 документов")
        if not _ARCHIVES.acquire(blocking=False):
            return hb._error("Архиватор занят. Попробуйте ещё раз через минуту.", 503)
        stream = None
        try:
            paths = _paths(hb, dict.fromkeys(ids))
            stream = tempfile.SpooledTemporaryFile(max_size=8 * 1024**2)
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED, strict_timestamps=False) as archive:
                for doc, name in paths:
                    if not hb._source_allowed(doc):
                        raise ValueError("Источник недоступен")
                    archive.write(doc["path"], name)
            size = stream.tell()
            stream.seek(0)
            response = send_file(stream, mimetype="application/zip", as_attachment=True,
                                 download_name="Handbook.zip", conditional=False)
            response.content_length = size
            stream = None  # the WSGI response owns the open file
            return response
        except ValueError as exc:
            return hb._error(str(exc))
        except OSError:
            return hb._error("Не удалось собрать ZIP. Проверьте доступ к документам и место на диске.", 409)
        finally:
            if stream is not None:
                stream.close()
            _ARCHIVES.release()
