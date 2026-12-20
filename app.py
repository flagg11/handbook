import json
import sys
import time
import os
import hashlib
import hmac
import re
import shutil
import sqlite3
import threading
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, Response, abort, jsonify, render_template, request, send_file

from pathlib import Path
import settings

try:
    CONFIG = settings.load(Path(__file__).resolve().parent)
except (settings.ConfigError, OSError) as exc:
    raise SystemExit(f"Ошибка конфигурации Handbook: {exc}") from None

import jobs
import intelligence as intel
import sheets
import document_formats as formats
import classify
import routing_rules
import docparse
import viewer_cache
import docxconv
import exportdoc
import searchindex as index
import storage

import library
import print_service
import tableview
import trash

VERSION = "1.2.2"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
SAMPLES_DIR = os.path.join(BASE_DIR, "samples")
PAGES_DIR = os.path.join(BASE_DIR, "data", "pages")
FIGS_DIR = os.path.join(BASE_DIR, "data", "figs")
CONV_DIR = os.path.join(BASE_DIR, "data", "conv")  # представления документов и сканов в PDF
ALLOWED_EXTENSIONS = {e[1:] for e in sheets.FORMATS}
_conv_lock = threading.Lock()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 мб на запрос
app.json.ensure_ascii = False

_executor = ThreadPoolExecutor(max_workers=1)
_boot_lock = threading.Lock()
_booted = False


# доступ
index.READ_ONLY = CONFIG.read_only
HOST, PORT = CONFIG.host, CONFIG.port
ACCESS_USER, ACCESS_PASSWORD = CONFIG.user, CONFIG.password
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
EXTRA_HOSTS = CONFIG.allowed
if (CONFIG.network or CONFIG.behind_proxy) and not CONFIG.auth:
    print("Handbook доступен по сети без авторизации. Пользователи, имеющие сетевой доступ к приложению, "
          "могут получить доступ к документации и доступным операциям.", flush=True)


def _host_ok(host_header):
    host = (host_header or "").strip().lower()
    if not re.fullmatch(r"(?:[a-z0-9._-]+|\[[0-9a-f:]+\])(?::[0-9]{1,5})?", host):
        return False
    name = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
    return name in LOCAL_HOSTS or host in EXTRA_HOSTS or name in EXTRA_HOSTS


def _valid_upload(path, ext):
    try:
        formats.check_file(path, ext)
        return True
    except Exception:  # parsers use different exceptions for malformed input
        return False


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def human_size(num_bytes):
    size = float(num_bytes or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024 or unit == "ГБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
        size /= 1024


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _sha256_stream(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        h.update(block)
    stream.seek(0)
    return h.hexdigest()


def doc_to_json(d, rel=None):
    rel = rel or index.relations()
    sup_by = d.get("superseded_by") or None
    old_id = rel["replaces"].get(d["id"])
    local = _local_client()
    ext = Path(d["path"]).suffix.lower()
    return {
        "valid_until": d.get("valid_until"), "review_until": d.get("review_until"), "edition": d.get("edition") or "",
        "term": index.term_state(d),
        "superseded_by": sup_by, "superseded_by_name": rel["names"].get(sup_by) if sup_by else None,
        "replaces": old_id, "replaces_name": rel["names"].get(old_id) if old_id else None,
        "dup_of": rel["dup"].get(d["id"]), "editions": rel["group"].get(d["id"], 1),
        "id": d["id"], "folder": d["folder"], "name": d["name"],
        "modified_date": time.strftime("%Y-%m-%d", time.localtime(d["mtime"])) if d.get("mtime") else "",
        "size_bytes": d["size_bytes"], "mtime": d.get("mtime"), "uploaded_at": d.get("uploaded_at"),
        "edited": d["id"] in rel["edited"],
        **rel["marks"].get(d["id"], {"pinned": False, "color": ""}),
        "size": human_size(d["size_bytes"]), "date": d["date_label"], "author": d["author"],
        "status": d["status"], "pages": d["pages"], "ocr_pages": d["ocr_pages"], "tables": d["tables"],
        "chunks": d["chunks"], "warnings": [w for w in (d["warnings"] or "").split("\n") if w] if local else [],
        "error": d["error"] if local or not d["error"] else "Ошибка обработки", "url": f"/files/{d['id']}",
        "kind": ext[1:], "grid": ext in formats.GRID, "book": ext in formats.BOOKS,
        "revision": (d.get("sha256") or "")[:16],
        "auto": bool(d["auto"]), "confidence": d["confidence"], "reason": d["reason"],
        "needs_review": bool(d["needs_review"]), "want_sort": bool(d["want_sort"]),
    }


def folder_to_json(f, labels=None):
    labels = labels if labels is not None else index.labels("folder")
    return {**labels.get(f["id"], {"pinned": False, "color": ""}), "id": f["id"], "parent": f["parent_id"], "name": f["name"], "system": bool(f["system"]),
            "docs": f["docs"], "total": f["total"]}


def _source_allowed(doc):
    base = storage.root() if storage.active() else (SAMPLES_DIR if doc["sample"] else UPLOAD_DIR)
    return bool(base) and storage.contained(base, doc["path"]) and storage.is_doc(doc["path"])


def pdf_path(doc):
    if not _source_allowed(doc):
        raise ValueError("Источник недоступен")
    path = doc["path"]
    ext = Path(path).suffix.lower()
    if ext == ".pdf" or ext in sheets.EXTS:
        return path
    dst = os.path.join(CONV_DIR, doc["id"] + ".pdf")
    # A running office conversion must not block opening other cached documents.
    if os.path.exists(dst) and os.stat(dst).st_mtime_ns == os.stat(path).st_mtime_ns:
        return dst
    with _conv_lock:
        mtime = os.stat(path).st_mtime_ns
        if not os.path.exists(dst) or os.stat(dst).st_mtime_ns != mtime:
            os.makedirs(CONV_DIR, exist_ok=True)
            tmp = dst + "." + uuid.uuid4().hex + ".pdf"
            try:
                if ext == ".docx":
                    formats.check_file(path, ext)
                    docxconv.docx_to_pdf(path, tmp)
                else:
                    formats.convert(path, tmp)
                os.utime(tmp, ns=(mtime, mtime))
                os.replace(tmp, dst)
            finally:
                Path(tmp).unlink(missing_ok=True)
    return dst


def drop_doc_caches(doc_id):
    try:
        os.remove(os.path.join(CONV_DIR, doc_id + ".pdf"))
    except OSError:
        pass
    shutil.rmtree(os.path.join(PAGES_DIR, doc_id), ignore_errors=True)
    shutil.rmtree(os.path.join(FIGS_DIR, doc_id), ignore_errors=True)
    classify.forget(doc_id)


storage.on_drop = drop_doc_caches


def _remove_doc_files(doc):
    # в демо файл удаляем с диска, в папке им уже занимается storage (корзина)
    if not storage.active() and not doc["sample"] and _source_allowed(doc) and os.path.exists(doc["path"]):
        os.remove(doc["path"])
    drop_doc_caches(doc["id"])


def _error(message, status=400):
    return jsonify({"error": message}), status


# обработка
def _sort_token(doc, decision, catalog):
    dest = decision["folder"]
    fields = [doc["id"], doc["name"], doc["sha256"], dest, index.folder_path(dest, catalog.folders)]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def autosort(doc_id, *, catalog=None, inbox_only=False, expected=None):
    before = index.get_document(doc_id)
    if not before or before["status"] != "indexed" or (inbox_only and before["folder"] != index.INBOX):
        return None
    decision = classify.classify_document(doc_id, catalog=catalog)
    if expected is not None and (decision["review"] or decision["folder"] == index.INBOX
                                 or _sort_token(before, decision, catalog) != expected):
        return None
    with storage._sync_lock:
        # Пока шло сравнение, пользователь мог сам переместить или изменить файл.
        current = index.get_document(doc_id)
        if not current or any(current[k] != before[k] for k in ("folder", "name", "status", "sha256", "path")):
            return None
        mode = storage.load()["sort_mode"]
        if mode == "suggest" or (mode != "auto" and expected is None):
            if expected is not None or current["folder"] != index.INBOX:
                return None
            decision = dict(decision, folder=index.INBOX, review=True)
        if current["folder"] != index.INBOX and decision["folder"] in (index.INBOX, current["folder"]):
            return decision
        physical = storage.active() and current["folder"] != decision["folder"]
        mover = storage.move_doc if physical else index.move_document
        try:
            if physical:
                # Сканер мог ещё не заметить замену оригинала по тому же пути.
                source = storage.checked_source(current["path"])
                if os.path.getsize(source) != current["size_bytes"] or _sha256_file(source) != current["sha256"]:
                    decision = dict(decision, folder=current["folder"], confidence=0.0, review=True,
                                    reason="Файл изменился. Обновите индекс перед распределением")
                    mover = index.move_document
            mover(doc_id, decision["folder"], auto=True, confidence=decision["confidence"],
                  reason=decision["reason"], needs_review=decision["review"])
        except (ValueError, LookupError, OSError):
            decision = dict(decision, folder=current["folder"], confidence=0.0, review=True,
                            reason="Не удалось перенести файл на диске")
            index.move_document(doc_id, current["folder"], auto=True, confidence=0.0,
                                reason=decision["reason"], needs_review=True)
        # Индекс уже опубликован. Вкладка могла успеть получить статус до переноса.
        storage.rev += 1
        return decision


def submit_ingest(doc_id, options=None):
    accepted = jobs.enqueue(doc_id, options)
    jobs.kick(_executor, ingest)
    return accepted


def ingest(doc_id, options=None):
    options = options or {}
    doc = index.get_document(doc_id)
    if not doc:
        return
    try:
        if not _source_allowed(doc):
            raise ValueError("Источник недоступен")
        if os.path.getsize(doc["path"]) > 256 * 1024**2:
            raise ValueError("Превышен лимит индексации 256 МБ")
        library.queue_stats.start(doc_id)
        digest = _sha256_file(doc["path"])
        source = pdf_path(doc)
        span = options.get("span")
        if span:
            if digest != doc["sha256"]:
                raise ValueError("Оригинал изменился. Обновите весь документ")
            result = docparse.ParseResult()
            with docparse.pymupdf.open(source) as pdf:
                for n in range(span[0], span[1]+1):
                    page = docparse._scan_page(pdf[n-1], n, result)
                    if not page.text.strip():
                        raise ValueError(f"OCR не получил текст страницы {n}. " + " ".join(result.warnings))
                    result.pages.append(page)
            result.chunks = docparse.build_chunks(result.pages)
            if not result.chunks:
                raise ValueError("Не удалось выделить фрагменты")
        elif source.lower().endswith(sheets.EXTS):
            result = sheets.parse(source)
        else:
            result = docparse.parse_pdf(source, word=doc["path"].lower().endswith(".docx"))
        if not span and doc["chunks"] and not result.chunks:
            raise ValueError("Разбор не дал текста. Предыдущий индекс оставлен без изменений")
        if digest != _sha256_file(doc["path"]):
            raise ValueError("Файл изменился в процессе чтения")
        want_sort = jobs.publish(doc,result,digest,span,options.get("reset",False))
    except Exception as exc:
        library.queue_stats.finish(doc_id, None)
        jobs.fail(doc_id,exc)
        return
    library.queue_stats.finish(doc_id, Path(doc["path"]).suffix.lower())
    classify.forget(doc_id)
    if not span:
        shutil.rmtree(os.path.join(PAGES_DIR, doc_id), ignore_errors=True)
        shutil.rmtree(os.path.join(FIGS_DIR, doc_id), ignore_errors=True)
        if result.sizes:
            try:
                viewer_cache.sizes(doc, source, (PAGES_DIR, FIGS_DIR), result.sizes)
            except OSError:
                pass
    if want_sort:
        autosort(doc_id, inbox_only=True)


_active_mode = None


def activate():
    global _active_mode
    cfg = storage.load()
    if not cfg["configured"]:
        return
    docparse.OCR_ENABLED = bool(cfg["ocr"])
    if _active_mode == cfg["mode"]:
        return
    _active_mode = cfg["mode"]
    if cfg["mode"] == "demo":
        if index.meta_claim("folders_seeded"):
            index.seed_folders(classify.FOLDER_TREE)
        if index.meta_claim("samples_seeded"):
            manifest_path = os.path.join(SAMPLES_DIR, "manifest.json")
            if os.path.exists(manifest_path):
                with open(manifest_path, encoding="utf-8") as fh:
                    for item in json.load(fh):
                        path = os.path.join(SAMPLES_DIR, item["file"])
                        if not os.path.exists(path):
                            continue
                        folder = item["folder"] if index.get_folder(item["folder"]) else index.INBOX
                        doc_id = "sm-" + uuid.uuid4().hex[:10]
                        index.add_document(doc_id, folder, item["file"], path, os.path.getsize(path),
                                           item.get("author", "—"), item.get("date"), sample=True)
    for d in index.pending_documents():
        jobs.enqueue(d["id"])
    jobs.kick(_executor, ingest)
    if cfg["mode"] == "storage":
        storage.start_scanner(submit_ingest)


def _backfill_hashes():
    """файлы, добавленные до появления проверки дублей, получают отпечаток в фоне"""
    for d in index.docs_without_hash():
        try:
            if _source_allowed(d):
                index.set_hash(d["id"], _sha256_file(d["path"]))
        except OSError:
            continue


    with index.connect() as c:
        keys = [r[0] for r in c.execute("""SELECT id FROM docs WHERE status='indexed'
                AND NOT EXISTS (SELECT 1 FROM meta WHERE key='refs:'||docs.id)""")]
    for key in keys:
        with index.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            intel.extract(c,key)


def boot_once():
    global _booted
    with _boot_lock:
        if _booted:
            return
        if CONFIG.read_only:
            if not storage.configured() or not os.path.isfile(index.DB_PATH):
                abort(503, description="Сначала настройте и проиндексируйте хранилище в режиме записи.")
            with index.connect() as c:
                if c.execute("PRAGMA user_version").fetchone()[0] != index.SCHEMA_VERSION:
                    abort(503, description="Сначала обновите индекс в режиме записи.")
                c.execute("SELECT updated FROM hb_jobs LIMIT 1")
            docparse.OCR_ENABLED = bool(storage.load()["ocr"])
            _booted = True
            return
        index.init_db()
        trash.recover(sys.modules[__name__])
        jobs.control("recover")
        activate()
        _booted = True
        threading.Thread(target=_backfill_hashes, daemon=True).start()


OPEN_PREFIXES = ("/static/", "/api/config", "/api/setup", "/api/fs/")


SAFE = {"GET", "HEAD", "OPTIONS"}


@app.before_request
def _guard():
    if not _host_ok(request.host):
        return _error("Недопустимое имя хоста", 400)
    if request.method not in SAFE:
        origin = request.headers.get("Origin")
        scheme = "https" if CONFIG.behind_proxy else request.scheme
        valid = (origin.lower() == f"{scheme}://{request.host.lower()}" if origin is not None
                 else request.headers.get("X-Handbook-Request") == "1")
        if not valid or request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return _error("Запрос с другого сайта отклонён", 403)
    if CONFIG.auth:
        auth = request.authorization
        ok = bool(auth and auth.type == "basic" and hmac.compare_digest((auth.username or "").encode(), ACCESS_USER.encode())
                  and hmac.compare_digest((auth.password or "").encode(), ACCESS_PASSWORD.encode()))
        if not ok:
            return Response("Нужен пароль", 401, {"WWW-Authenticate": 'Basic realm="Handbook", charset="UTF-8"'})


    if CONFIG.read_only and request.method not in SAFE and request.endpoint != "download_zip":
        return _error("Включён режим только для чтения", 403)
    if len(request.query_string) > 16384 or len(request.args.get("q", "")) > 500:
        return _error("Слишком длинный запрос", 400)
    if request.method not in SAFE and request.endpoint != "upload_file":
        if request.content_length is None and request.environ.get("wsgi.input_terminated"):
            return _error("Укажите размер запроса", 411)
        if (request.content_length or 0) > 2 * 1024**2:
            return _error("Превышен размер запроса", 413)
        if request.is_json and not isinstance(request.get_json(silent=True), dict):
            return _error("Ожидался объект JSON", 400)


@app.after_request
def _headers(resp):
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Content-Security-Policy",
                            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                            "script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
    if request.endpoint != "static" or resp.status_code >= 400:
        resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.before_request
def _ensure_boot():
    boot_once()
    if not storage.configured() and request.path != "/" and not request.path.startswith(OPEN_PREFIXES):
        return _error("Сначала нужно настроить хранилище", 409)


# страница
@app.route("/")
def home():
    return render_template("index.html", app_name=storage.load()["app_name"], formats=formats.FORMATS)


# папки
@app.route("/api/folders", methods=["GET"])
def folders_list():
    labels = index.labels("folder")
    return jsonify([folder_to_json(f, labels) for f in index.list_folders()])


@app.route("/api/folders", methods=["POST"])
def folders_create():
    data = request.get_json(silent=True) or {}
    try:
        if storage.active():
            f = storage.create_folder(data.get("name"), data.get("parent") or None)
        else:
            f = index.create_folder(data.get("name"), data.get("parent") or None)
    except LookupError as exc:
        return _error(str(exc), 404)
    except ValueError as exc:
        return _error(str(exc))
    f.update({"docs": 0, "total": 0})
    return jsonify(folder_to_json(f)), 201


@app.route("/api/folders/<fid>", methods=["PATCH"])
def folders_update(fid):
    data = request.get_json(silent=True) or {}
    try:
        update = storage.update_folder if storage.active() else index.update_folder
        f = update(fid, name=data.get("name"), parent_id=data["parent"] if "parent" in data else "__keep__")
    except LookupError as exc:
        return _error(str(exc), 404)
    except ValueError as exc:
        return _error(str(exc))
    f.update({"docs": 0, "total": 0})
    return jsonify(folder_to_json(f))


@app.route("/api/folders/<fid>", methods=["DELETE"])
def folders_delete(fid):
    try:
        if storage.load()["trash"]:
            return jsonify(trash.remove_folder(sys.modules[__name__], fid))
        docs = storage.delete_folder(fid) if storage.active() else index.delete_folder(fid)
    except LookupError as exc:
        return _error(str(exc), 404)
    except ValueError as exc:
        return _error(str(exc))
    for d in docs:
        _remove_doc_files(d)
    return jsonify({"ok": True, "deleted_docs": len(docs)})


# документы
@app.route("/api/uploads", methods=["GET"])
def list_uploads():
    rel = index.relations()
    return jsonify([doc_to_json(d, rel) for d in index.list_documents()])


@app.route("/api/upload", methods=["POST"])
def upload_file():
    file = request.files.get("file")
    auto = request.form.get("auto") == "1"
    folder = (request.form.get("folder") or "").strip()

    if not file or file.filename == "":
        return _error("Файл не выбран")
    if not allowed_file(file.filename):
        return _error("Поддерживаемые форматы: " + ", ".join(k[1:].upper() for k in formats.FORMATS))
    missing = formats.converter_problem(Path(file.filename).suffix.lower())
    if missing:
        return _error(missing)
    if auto:
        folder = index.INBOX
    elif not folder or not index.get_folder(folder):
        return _error("Папка для загрузки не найдена")
    digest = _sha256_stream(file.stream)
    if request.form.get("dup") != "keep":
        found = index.find_by_hash(digest)
        if found:
            return jsonify({"error": f"Такой файл уже есть: «{found['name']}»",
                            "duplicate": {"id": found["id"], "name": found["name"], "folder": found["folder"],
                                          "folder_path": index.folder_path(found["folder"]), "status": found["status"]}}), 409
    if storage.active():
        try:
            doc_id = storage.save_upload(file, folder, want_sort=auto, validate=_valid_upload)
        except (ValueError, LookupError) as exc:
            return _error(str(exc))
        index.set_hash(doc_id, digest)
        submit_ingest(doc_id)
        return jsonify(doc_to_json(index.get_document(doc_id))), 201

    doc_id = "up-" + uuid.uuid4().hex[:12]
    original = os.path.basename(file.filename.replace("\\", "/"))
    display_name = storage.with_ext(original)
    ext = os.path.splitext(display_name)[1].lower()
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    dest = os.path.join(UPLOAD_DIR, f"{doc_id}{ext}")  # на диске по id, имя и папка в бд
    file.save(dest)
    if not _valid_upload(dest, ext):
        os.remove(dest)
        return _error("Файл повреждён или его содержимое не соответствует формату " + ext.lstrip(".").upper())

    index.add_document(doc_id, folder, display_name, dest, os.path.getsize(dest), "Вы", want_sort=auto)
    index.set_hash(doc_id, digest)
    submit_ingest(doc_id)
    return jsonify(doc_to_json(index.get_document(doc_id))), 201


@app.route("/api/docs/<doc_id>", methods=["PATCH"])
def doc_update(doc_id):
    doc = index.get_document(doc_id)
    if doc is None:
        return _error("Файл не найден", 404)
    data = request.get_json(silent=True) or {}
    terms = {k: data[k] for k in ("valid_until", "review_until", "edition") if k in data}
    try:
        if terms:
            index.set_doc_terms(doc_id, **terms)
        with storage._sync_lock:
            if data.get("name") is not None:
                (storage.rename_doc if storage.active() else index.rename_document)(doc_id, data["name"])
            if data.get("folder"):
                (storage.move_doc if storage.active() else index.move_document)(doc_id, data["folder"])
                storage.rev += 1
    except (ValueError, LookupError) as exc:
        return _error(str(exc))
    return jsonify(doc_to_json(index.get_document(doc_id)))


@app.route("/api/docs/<doc_id>/editions")
def doc_editions(doc_id):
    """все редакции документа: старые первыми, актуальная последней"""
    chain = index.edition_chain(doc_id)
    if not chain:
        return _error("Файл не найден", 404)
    rel = index.relations()
    return jsonify({"current": doc_id, "items": [doc_to_json(d, rel) for d in chain]})


@app.route("/api/docs/<doc_id>/supersede", methods=["POST"])
def doc_supersede(doc_id):
    """файл doc_id заменён новой редакцией (id в поле by): из поиска он пропадает, сам файл не трогаем"""
    old = index.get_document(doc_id)
    new = index.get_document((request.get_json(silent=True) or {}).get("by") or "")
    if old is None or new is None:
        return _error("Файл не найден", 404)
    try:
        index.supersede(doc_id, new["id"])
    except (ValueError, LookupError) as exc:
        return _error(str(exc))
    return jsonify(doc_to_json(index.get_document(doc_id)))


@app.route("/api/docs/<doc_id>/supersede", methods=["DELETE"])
def doc_unsupersede(doc_id):
    if index.get_document(doc_id) is None:
        return _error("Файл не найден", 404)
    index.clear_supersede(doc_id)
    return jsonify(doc_to_json(index.get_document(doc_id)))


@app.route("/api/upload/<doc_id>", methods=["DELETE"])
def delete_upload(doc_id):
    doc = index.get_document(doc_id)
    if doc is None:
        return _error("Файл не найден", 404)
    try:
        if storage.load()["trash"]:
            return jsonify(trash.remove_doc(sys.modules[__name__], doc_id))
        if storage.active():
            storage.delete_doc(doc_id)
        else:
            index.delete_document(doc_id)
    except (ValueError, LookupError) as exc:
        return _error(str(exc))
    _remove_doc_files(doc)
    return jsonify({"ok": True})


@app.route("/api/docs/<doc_id>/reparse", methods=["POST"])
def doc_reparse(doc_id):
    doc = index.get_document(doc_id)
    if doc is None or not _source_allowed(doc) or not os.path.exists(doc["path"]):
        return _error("Файл не найден", 404)
    data = request.get_json(silent=True) or {}
    span = data.get("span")
    if span is not None and not (doc["path"].lower().endswith(formats.PAGED)
            and isinstance(span,list) and len(span)==2 and all(type(n) is int for n in span)
            and 1 <= span[0] <= span[1] <= doc["pages"]):
        return _error("Неверный диапазон OCR")
    if not submit_ingest(doc_id, {"span":span,"reset":data.get("reset")=="RESET"}):
        return _error("Документ уже в очереди",409)
    return jsonify(doc_to_json(doc))


@app.route("/api/jobs",methods=["GET","POST"])
def queue():
    if request.method=="POST":
        data = request.get_json(silent=True) or {}
        action = data.get("action")
        if action not in ("pause","resume","retry","cancel") or not jobs.control(action,data.get("id")):
            return _error("Состояние задания изменилось",409)
        jobs.kick(_executor,ingest)
    with index.connect() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM hb_jobs ORDER BY updated DESC")]
        if not _local_client():
            for row in rows:
                row["error"] = "Ошибка обработки" if row["error"] else ""
        return jsonify(paused=jobs.paused(c), jobs=rows)


@app.get("/api/docs/<doc_id>/edits")
def edits(doc_id):
    with index.connect() as c:
        return jsonify([dict(r) for r in c.execute("SELECT * FROM hb_edits WHERE doc_id=? ORDER BY id DESC LIMIT 50 OFFSET ?",
            (doc_id,max(0,request.args.get("offset",0,type=int))))])


@app.route("/api/reparse", methods=["POST"])
def reparse_many():
    data = request.get_json(silent=True) or {}
    fid = data.get("folder") or None
    if fid and not index.get_folder(fid):
        return _error("Папка не найдена", 404)
    ids = data.get("ids")
    if ids is not None and (not isinstance(ids,list) or not all(isinstance(k,str) for k in ids)):
        return _error("Проверьте список документов")
    selected = set(ids) if ids is not None else None
    scope = set(index.descendants(fid)) if fid else None
    count = 0
    for d in index.list_documents():
        if selected is not None and d["id"] not in selected:
            continue
        if (scope is not None and d["folder"] not in scope) or d["status"] == "processing":
            continue
        if not _source_allowed(d) or not os.path.exists(d["path"]):
            continue
        count += int(submit_ingest(d["id"]))
    return jsonify({"count": count})


@app.get("/api/docs/<doc_id>/suggestions")
def doc_suggestions(doc_id):
    doc = index.get_document(doc_id)
    if doc is None:
        return _error("Файл не найден", 404)
    if doc["status"] != "indexed":
        return _error("Файл ещё обрабатывается")
    return jsonify(classify.classify_document(doc_id))


@app.route("/api/docs/<doc_id>/autosort", methods=["POST"])
def doc_autosort(doc_id):
    if storage.load()["sort_mode"] != "auto":
        return _error("Выберите папку вручную или подтвердите перенос в предпросмотре", 409)
    doc = index.get_document(doc_id)
    if doc is None:
        return _error("Файл не найден", 404)
    if doc["status"] != "indexed":
        return _error("Файл ещё обрабатывается")
    decision = autosort(doc_id)
    if decision is None:
        return _error("Документ изменился, повторите распределение", 409)
    return jsonify({"doc": doc_to_json(index.get_document(doc_id)), "decision": decision})


@app.route("/api/autosort/rules", methods=["GET", "PUT"])
def sort_rules():
    rows = index.list_folders()
    skipped = set(index.descendants(index.INBOX, rows))
    folders = {f["id"]: f for f in rows if not f["system"] and f["id"] not in skipped}
    if request.method == "PUT":
        try:
            data = request.get_json(silent=True) or {}
            rules = routing_rules.save(data.get("rules"), folders, ALLOWED_EXTENSIONS)
        except ValueError as exc:
            return _error(str(exc))
    else:
        with index.connect() as con:
            rules = routing_rules.load(con)
    return jsonify(rules=rules, targets=[dict(id=k, path=index.folder_path(k, folders)) for k in folders],
                   formats=sorted(ALLOWED_EXTENSIONS))


@app.get("/api/autosort/quality")
def sort_quality():
    return jsonify(classify.quality())


def _inbox():
    return [d for d in index.list_documents() if d["folder"] == index.INBOX
            and d["status"] == "indexed" and not d.get("superseded_by")]


@app.get("/api/autosort/preview")
def sort_preview():
    catalog = classify.build_catalog()
    items = []
    for doc in _inbox():
        try:
            decision = classify.classify_document(doc["id"], catalog=catalog)
        except LookupError:
            continue
        dest = decision["folder"]
        ready = dest != index.INBOX and not decision["review"]
        items.append(dict(id=doc["id"], name=doc["name"], reason=decision["reason"],
                          path=index.folder_path(dest, catalog.folders) if ready else "",
                          token=_sort_token(doc, decision, catalog) if ready else None))
    return jsonify(items=items, mode=storage.load()["sort_mode"])


@app.route("/api/autosort/inbox", methods=["POST"])
def inbox_autosort():
    moved = left = 0
    data = request.get_json(silent=True) if request.is_json else (None if request.data else {})
    if not isinstance(data, dict) or set(data) - {"selected"}:
        return _error("Неверный список документов")
    selected = data.get("selected")
    if "selected" in data and (not isinstance(selected, dict) or
            any(not isinstance(token, str) or len(token) != 64 for token in selected.values())):
        return _error("Обновите предпросмотр и выберите файлы")
    mode = storage.load()["sort_mode"]
    if mode == "suggest" or (mode != "auto" and selected is None):
        return _error("В этом режиме требуется ручной выбор или подтверждение", 409)
    pending = [d["id"] for d in _inbox() if selected is None or d["id"] in selected]
    catalog = classify.build_catalog() if pending else None
    for key in pending:
        decision = autosort(key, catalog=catalog, inbox_only=True,
                            expected=selected[key] if selected is not None else None)
        if decision is None:
            continue
        if decision["folder"] == index.INBOX:
            left += 1
        else:
            moved += 1
    if selected is not None:
        return jsonify(moved=moved, left=len(_inbox()), skipped=len(selected) - moved)
    return jsonify({"moved": moved, "left": left})


def _viewer_chunks(doc_id, span=None):
    chunks = index.document_chunks(doc_id, span)
    words = index.viewer_words(doc_id, span)
    anchors = index.chunk_anchors(doc_id, chunks, words)
    for c in chunks:
        c["fingerprint"] = _fingerprint(c)
        a = anchors.get(c["id"])
        c["y"], c["y1"] = a if a else (None, None)
    seg_ys = index.segment_ys(doc_id, chunks, words)
    for c in chunks:
        for g, yy in zip(c.get("geom") or [], seg_ys.get(c["id"], [])):
            if yy and "box" not in g:
                g["y0"], g["y1"] = yy
    return chunks


def _fingerprint(row):
    return hashlib.sha256((row["kind"]+" "+row["text"]).encode()).hexdigest()[:20]


@app.get("/api/docs/<doc_id>/meta")
def viewer_meta(doc_id):
    doc = index.get_document(doc_id)
    if not doc:
        abort(404)
    info = doc_to_json(doc)
    with index.connect() as con:
        info["empty_pages"] = con.execute(
            "SELECT count(*) FROM pages WHERE doc_id=? AND source='empty'", (doc_id,)).fetchone()[0]
        info["edits"] = con.execute(
            "SELECT count(*) FROM chunks WHERE doc_id=? AND edited=1", (doc_id,)).fetchone()[0]
        target = con.execute("SELECT page,id FROM chunks WHERE doc_id=? AND id=?",
                             (doc_id, request.args.get("chunk", type=int))).fetchone()
        fingerprint = request.args.get("fp")
        if not target and fingerprint and re.fullmatch("[0-9a-f]{20}",fingerprint):
            candidates = [r for r in con.execute("SELECT page,id,kind,text FROM chunks WHERE doc_id=? AND page=?",
                (doc_id,request.args.get("page",type=int))) if _fingerprint(r)==fingerprint]
            if len(candidates)==1:
                target = candidates[0]
        if doc["path"].lower().endswith(sheets.EXTS):
            tabs = [dict(r) for r in con.execute("SELECT page,name,rows,cols FROM hb_sheets WHERE doc_id=? ORDER BY page",(doc_id,))]
            return jsonify(doc=info,found=bool(target),sheets=tabs,target=target[0] if target else 1)
    sizes = []
    try:
        sizes = viewer_cache.sizes(doc, pdf_path(doc), (PAGES_DIR, FIGS_DIR))
    except Exception:
        info["warnings"].append("Не удалось прочитать размеры оригинала")
    return jsonify(doc=info, found=bool(target), chunk=target[1] if target else None, sizes=sizes, target=target[0] if target else 1)


@app.get("/api/docs/<doc_id>/window")
def viewer_window(doc_id):
    doc = index.get_document(doc_id)
    if not doc:
        abort(404)
    if doc["path"].lower().endswith(sheets.EXTS):
        return _error("Используйте табличное окно /grid")
    first, last = (request.args.get(k, type=int) for k in ("first", "last"))
    if not first or not last or not (1 <= first <= last <= doc["pages"]) or last - first >= 8:
        return _error("Укажите диапазон от 1 до 8 страниц в пределах документа")
    chunks = _viewer_chunks(doc_id, (first, last))
    figures = []
    try:
        path = pdf_path(doc)
        for n in range(first, last + 1):
            info = index.page_info(doc_id, n)
            if info:
                figures.extend(viewer_cache.figures(doc, path, n, info["source"], (PAGES_DIR, FIGS_DIR)))
    except Exception:
        return jsonify(chunks=chunks, figures=figures, warning="Не удалось загрузить рисунки")
    return jsonify(chunks=chunks, figures=figures)


@app.route("/api/docs/<doc_id>")
def doc_details(doc_id):
    doc = index.get_document(doc_id)
    if doc is None:
        abort(404)
    if doc["path"].lower().endswith(sheets.EXTS):
        return viewer_meta(doc_id)
    chunks = _viewer_chunks(doc_id)
    sizes, figures = [], []
    if os.path.exists(doc["path"]):
        sizes = docparse.page_sizes(pdf_path(doc))
        figures = _figures(doc)
    info = doc_to_json(doc)
    info["empty_pages"] = sum(1 for m in index.pages_meta(doc_id) if m["source"] == "empty")
    return jsonify({"doc": info, "chunks": chunks, "sizes": sizes, "figures": figures})


def _figures(doc):
    folder = os.path.join(FIGS_DIR, doc["id"])
    meta = os.path.join(folder, "figs_v3.json")
    if not os.path.exists(meta):
        sources = {m["page"]: m["source"] for m in index.pages_meta(doc["id"])}
        try:
            figs = docparse.extract_figures(pdf_path(doc), folder, sources)
        except Exception:
            figs = []
        os.makedirs(folder, exist_ok=True)
        with open(meta, "w", encoding="utf-8") as fh:
            json.dump(figs, fh, ensure_ascii=False)
    with open(meta, encoding="utf-8") as fh:
        figs = json.load(fh)
    for f in figs:
        f["url"] = f"/api/docs/{doc['id']}/fig/{f['file']}"
    return figs


@app.route("/api/docs/<doc_id>/fig/<name>")
def doc_figure(doc_id, name):
    if index.get_document(doc_id) is None or not re.fullmatch(r"\d+_\d+\.png", name):
        abort(404)
    path = os.path.join(FIGS_DIR, doc_id, name)
    if not os.path.exists(path):
        abort(404)
    return send_file(path, mimetype="image/png", max_age=0)


@app.route("/api/docs/<doc_id>/export.docx")
def doc_export(doc_id):
    doc = index.get_document(doc_id)
    if doc is None:
        abort(404)
    if doc["path"].lower().endswith(sheets.EXTS):
        return _error("Для таблиц и текста скачайте оригинал")
    if doc["status"] != "indexed":
        return _error("Файл ещё обрабатывается")
    sizes = []
    try:
        sizes = docparse.page_sizes(pdf_path(doc))
    except Exception:
        pass
    page = tuple(sizes[0]) if sizes and sizes[0][0] < sizes[0][1] and sizes[0][1] < 900 else (595.0, 842.0)
    data = exportdoc.build_docx(os.path.splitext(doc["name"])[0], index.document_chunks(doc_id), sizes, page)
    base = os.path.splitext(doc["name"])[0] + ".docx"
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(base)})


@app.route("/api/chunks/<int:chunk_id>", methods=["PATCH"])
def chunk_update(chunk_id):
    data = request.get_json(silent=True) or {}
    try:
        doc_id = index.update_chunk(chunk_id, text=data.get("text"), rows=data.get("rows"))
    except LookupError as exc:
        return _error(str(exc), 404)
    except ValueError as exc:
        return _error(str(exc))
    classify.forget(doc_id)
    chunks = index.document_chunks(doc_id, chunk_id=chunk_id)
    if not chunks:
        return _error("Индекс изменился. Откройте документ заново",409)
    chunk = chunks[0]
    chunk["fingerprint"] = _fingerprint(chunk)
    return jsonify(chunk)


@app.route("/api/docs/<doc_id>/find")
def doc_find(doc_id):
    if index.get_document(doc_id) is None:
        abort(404)
    chunk = request.args.get("chunk", type=int)
    query = request.args.get("q","").strip()
    if len(query)>500:
        return _error("Запрос длиннее 500 символов")
    result = index.find_in_doc(doc_id,query,chunk_id=chunk)
    if query:
        with index.connect() as c:
            seen = {h["chunk"] for h in result["hits"]}
            for r in c.execute("SELECT id,page,text FROM chunks WHERE doc_id=? AND edited=1",(doc_id,)):
                if r["id"] not in seen and intel.normalize(query) in intel.normalize(r["text"]):
                    if r["id"]==chunk:
                        result["start"]=len(result["hits"])
                    result["hits"].append(dict(chunk=r["id"],page=r["page"],boxes=[],edited=True))
            result["total"]=len(result["hits"])
    if request.args.get("compact") == "1":
        for hit in result["hits"]:
            hit.pop("context", None)
            hit.pop("word", None)
    return jsonify(result)


@app.route("/api/docs/<doc_id>/page/<int:page_no>.png")
def doc_page_image(doc_id, page_no):
    doc = index.get_document(doc_id)
    if doc is None or not _source_allowed(doc) or not os.path.exists(doc["path"]):
        abort(404)
    if doc["path"].lower().endswith(sheets.EXTS):
        abort(404)
    info = index.page_info(doc_id, page_no)
    if info is None:
        abort(404)
    width = request.args.get("width", 1100, type=int)
    width = 1100 if width <= 1100 else 1600 if width <= 1600 else 2200
    data = viewer_cache.image(doc, pdf_path(doc), page_no, info, width, (PAGES_DIR, FIGS_DIR))
    resp = Response(data, mimetype="image/png")
    resp.add_etag()
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp.make_conditional(request)


@app.get("/api/tech/units")
def technical_units():
    import units
    return jsonify(quantities=units.options())


@app.route("/api/search")
def search():
    q = request.args.get("q", "")
    folder = request.args.get("folder") or None
    try:
        return jsonify(intel.search(q,folder,request.args.get("fix")!="0",request.args.get("old")=="1",
                                    request.args.get("expand")!="0", request.args))
    except ValueError as exc:
        return _error(str(exc))


@app.route("/api/terms",methods=["GET","POST"])
def dictionary():
    with index.connect() as c:
        if request.method=="POST":
            data = request.get_json(silent=True) or {}
            term = intel.normalize(str(data.get("term","")))
            meaning = str(data.get("meaning","")).strip()
            if not term or len(term)>60 or len(meaning)>200:
                return _error("Проверьте длину сокращения и расшифровки")
            if meaning:
                c.execute("INSERT OR REPLACE INTO hb_terms VALUES(?,?)",(term,meaning))
            else:
                c.execute("DELETE FROM hb_terms WHERE term=?", (term,))
        return jsonify([dict(r) for r in c.execute("SELECT * FROM hb_terms ORDER BY term")])


@app.get("/api/docs/<doc_id>/references")
def references(doc_id):
    try:
        return jsonify(intel.references(doc_id))
    except ValueError as exc:
        return _error(str(exc))


@app.get("/api/compare")
def compare():
    try:
        return jsonify(intel.compare(request.args.get("a"),request.args.get("b"),
                    max(0,request.args.get("offset",0,type=int)),request.args.get("show")=="1"))
    except ValueError as exc:
        return _error(str(exc))


@app.route("/api/diagnostics",methods=["GET","POST"])
def diagnostics():
    if request.method == "POST" and request.headers.get("X-Clear") != "pages":
        return _error("Подтвердите очистку кеша страниц",403)
    total = 0
    for folder in (PAGES_DIR,FIGS_DIR):
        for root,dirs,files in os.walk(folder):
            for name in files:
                path = Path(root)/name
                if path.suffix not in (".png",".json",".jpg") or path.is_symlink():
                    continue
                try:
                    if request.method=="POST" and path.resolve().is_relative_to(Path(folder).resolve()):
                        path.unlink()
                    else:
                        total += path.stat().st_size
                except OSError:
                    pass
    with index.connect() as c:
        edits = [dict(r) for r in c.execute("SELECT doc_id,state,count(*) n FROM hb_edits GROUP BY doc_id,state")]
    return jsonify(version=VERSION,auth=bool(CONFIG.auth),cache=total,db=os.path.getsize(index.DB_PATH),edits=edits,ocr=_ocr_summary(),local=_local_client())


def _ocr_summary():
    status = docparse.ocr_status()
    return status if _local_client() else {"engine": status["engine"]}


@app.route("/api/status")
def status():
    docs = index.list_documents()
    cfg = storage.load()
    with index.connect() as c:
        revision = c.execute("SELECT max(updated) FROM hb_jobs").fetchone()[0]
        label_rev = c.execute("SELECT value FROM meta WHERE key='labels:updated'").fetchone()
        rows = c.execute("""SELECT j.doc_id,d.path FROM hb_jobs j JOIN docs d ON d.id=j.doc_id
                            WHERE j.state IN ('waiting','running')""").fetchall()
        progress = library.queue_stats.estimate(rows, jobs.paused(c) or CONFIG.read_only)
    low = library.disk_low(Path(index.DB_PATH).parent) or library.disk_low(
        storage.root() if storage.active() else BASE_DIR)
    return jsonify({
        "ocr": _ocr_summary(),
        "documents": len(docs),
        "processing": sum(1 for d in docs if d["status"] in ("processing", "queued")),
        "rev": f"{storage.rev}-{revision}-{label_rev[0] if label_rev else ''}",
        "queue": progress, "disk_low": low,
        "scanning": storage.state["scanning"],
        "storage_error": storage.state["error"] if _local_client() else "",
        "usage": storage.usage() if _local_client() else {},
        "root": cfg["root"] if _local_client() and storage.active() else "",
    })


# настройки и подключение
def config_to_json():
    cfg = storage.load()
    return {"version": VERSION, "configured": cfg["configured"], "mode": cfg["mode"], "app_name": cfg["app_name"], "root": cfg["root"] if _local_client() else "",
            "read_only": CONFIG.read_only, "local": _local_client(),
            "auto_sort": cfg["auto_sort"], "sort_mode": cfg["sort_mode"],
            "inbox_name": cfg["inbox_name"], "scan_interval": cfg["scan_interval"],
            "ocr": cfg["ocr"], "trash": cfg["trash"], "ocr_available": _ocr_summary()}


@app.route("/api/config", methods=["GET"])
def config_get():
    return jsonify(config_to_json())


@app.route("/api/config", methods=["PATCH"])
def config_patch():
    if not storage.configured():
        return _error("Сначала нужно настроить хранилище", 409)
    try:
        changes = storage.clean_settings(request.get_json(silent=True) or {})
    except ValueError as exc:
        return _error(str(exc))
    storage.save(**changes)
    docparse.OCR_ENABLED = bool(storage.load()["ocr"])
    if storage.active():
        storage.wake.set()  # настройки применяем сразу, не ждём следующей проверки
    return jsonify(config_to_json())


def _local_client():
    if CONFIG.behind_proxy or any(k.lower().startswith(("forwarded", "x-forwarded-", "x-real-ip"))
                                  for k in request.headers.keys()):
        return False
    return request.remote_addr in ("127.0.0.1", "::1")


@app.route("/api/fs/list")
def fs_list():
    if not _local_client():
        return _error("Выбор папки доступен только на самом компьютере, где запущена программа", 403)
    if storage.configured():
        return _error("Хранилище уже подключено", 409)
    try:
        return jsonify(storage.browse(request.args.get("path", "")))
    except ValueError as exc:
        return _error(str(exc))


@app.route("/api/fs/probe")
def fs_probe():
    if not _local_client():
        return _error("Выбор папки доступен только на самом компьютере, где запущена программа", 403)
    if storage.configured():
        return _error("Хранилище уже подключено", 409)
    try:
        return jsonify(storage.probe(request.args.get("path", "")))
    except ValueError as exc:
        return _error(str(exc))


@app.route("/api/setup", methods=["POST"])
def setup():
    global _active_mode
    if not _local_client():
        return _error("Первая настройка выполняется на самом компьютере, где запущена программа", 403)
    if storage.configured():
        return _error("Хранилище уже настроено", 409)
    data = request.get_json(silent=True) or {}
    mode = data.get("mode")
    if mode not in ("storage", "demo"):
        return _error("Выберите, что подключить")
    try:
        settings = storage.clean_settings(data)
    except ValueError as exc:
        return _error(str(exc))
    root = ""
    if mode == "storage":
        path = storage._norm(str(data.get("root") or ""))
        if not data.get("root") or not os.path.isdir(path) or storage._link(path):
            return _error("Укажите существующую папку с документами")
        if not os.access(path, os.R_OK):
            return _error("Нет доступа к этой папке")
        root = path
        try:
            index.reset_all()
        except (OSError, sqlite3.Error, RuntimeError):
            return _error("Не удалось сохранить копию или переключить индекс. Проверьте права и свободное место.", 503)
        for d in (PAGES_DIR, FIGS_DIR):
            shutil.rmtree(d, ignore_errors=True)
        classify.clear()
    settings.setdefault("app_name", storage.DEFAULTS["app_name"])
    settings.setdefault("sort_mode", "auto" if mode == "demo" else "confirm")
    if mode == "demo":
        settings.setdefault("auto_sort", True)
    _active_mode = None
    storage.save(configured=True, mode=mode, root=root, **settings)
    activate()
    if mode == "storage":
        storage.sync(submit_ingest)  # первое чтение сразу, распознавание потом в фоне
    return jsonify(config_to_json()), 201


@app.route("/api/setup/reset", methods=["POST"])
def setup_reset():
    global _active_mode
    if not _local_client():
        return _error("Отключить хранилище можно только на самом компьютере, где запущена программа", 403)
    storage.save(configured=False, mode="", root="")
    _active_mode = None
    return jsonify(config_to_json())


@app.route("/api/storage/rescan", methods=["POST"])
def storage_rescan():
    if not storage.active():
        return _error("Проверка нужна только для подключённой папки")
    changed = storage.sync(submit_ingest)
    return jsonify({"changed": changed, "rev": storage.rev})


@app.route("/files/<doc_id>")
def serve_file(doc_id):
    doc = index.get_document(doc_id)
    if doc is None or not _source_allowed(doc) or not os.path.exists(doc["path"]):
        abort(404)
    if doc["path"].lower().endswith(".docx"):
        return send_file(doc["path"], mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                         download_name=doc["name"], as_attachment=True)
    if not doc["path"].lower().endswith(".pdf"):
        return send_file(doc["path"], as_attachment=True, download_name=doc["name"], mimetype="application/octet-stream")
    return send_file(doc["path"], mimetype="application/pdf", download_name=doc["name"], as_attachment=False)


@app.get("/api/docs/<doc_id>/grid")
def grid(doc_id):
    page,row,col = [max(1,request.args.get(x,1,type=int)) for x in ("sheet","row","col")]
    with index.connect() as c:
        sheet = c.execute("SELECT * FROM hb_sheets WHERE doc_id=? AND page=?", (doc_id,page)).fetchone()
        if not sheet or row>sheet["rows"] or col>sheet["cols"]:
            return _error("За пределами листа")
        merges = [m for m in json.loads(sheet["merges"]) if m[0]<col+12 and m[1]<row+60 and m[2]>=col and m[3]>=row]
        cells = []
        for r in c.execute("SELECT section,data FROM chunks WHERE doc_id=? AND page=? AND cast(section AS integer) BETWEEN ? AND ?",
                           (doc_id,page,row,row+59)):
            cells.extend([int(r[0]),x,v,f] for x,v,f in json.loads(r[1]) if col<=x<col+12)
        return jsonify(cells=cells,merges=merges)


@app.get("/api/docs/<doc_id>/cells")
def cells(doc_id):
    q = request.args.get("q","").strip().casefold()
    if not q:
        return jsonify([])
    result = []
    with index.connect() as c:
        for r in c.execute("SELECT page,section,text,data FROM chunks WHERE doc_id=? AND kind='grid' ORDER BY seq",(doc_id,)):
            if q in r["text"].casefold():
                for x,v,f in json.loads(r["data"]):
                    if q in (v+" "+f).casefold():
                        result.append([r["page"],int(r["section"]),x])
                        if len(result)==500:
                            return jsonify(result)
    return jsonify(result)


for extension in (library, print_service, tableview, trash):
    extension.register(sys.modules[__name__])


if __name__ == "__main__":
    import webbrowser
    from werkzeug.serving import make_server, WSGIRequestHandler

    class PrivateHandler(WSGIRequestHandler):
        def log_request(self, *args, **kwargs):
            # Стандартный access log содержит поисковые строки.
            pass

    try:
        server = make_server(HOST, PORT, app, threaded=True, request_handler=PrivateHandler)
    except (OSError, SystemExit, ValueError):
        raise SystemExit("Не удалось запустить Handbook. Проверьте HANDBOOK_HOST и свободен ли HANDBOOK_PORT.") from None
    address = f"[{HOST}]" if ":" in HOST else HOST
    print(f"Handbook {VERSION} слушает {address}:{PORT}", flush=True)
    print("Сетевой доступ:", "включён" if CONFIG.network or CONFIG.behind_proxy else "отключён")
    print("Только чтение:", "да" if CONFIG.read_only else "нет")
    print("Авторизация:", "включена" if CONFIG.auth else "отключена")
    if CONFIG.network:
        print("Разрешённые сетевые имена и адреса:", ", ".join(sorted(EXTRA_HOSTS)) or "укажите HANDBOOK_ALLOWED_HOSTS")
    else:
        print(f"Локальный адрес: http://{address}:{PORT}/")
    if not CONFIG.network and not CONFIG.behind_proxy and not CONFIG.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(f"http://{address}:{PORT}/",)).start()
    print("OCR:", docparse.ocr_status().get("engine") or "недоступен", flush=True)
    try:
        server.serve_forever()
    finally:
        jobs.stopping.set()
        server.server_close()
