"""Disposable page resources. Cache keys include file revision, never user paths."""
import json
import os
import threading
from pathlib import Path

import docparse
from document_formats import IMAGES

# Serialise PDF work across concurrent viewer requests (PyMuPDF).
lock = threading.RLock()
LIMIT = 384 * 1024 * 1024
_pending = LIMIT


def revision(path):
    stat = os.stat(path)
    return f'{stat.st_mtime_ns}-{stat.st_size}'


def account(roots, size):
    global _pending
    _pending += size
    if _pending < 4 * 1024 * 1024:
        return
    _pending = 0
    files = []
    for root in roots:
        for path in Path(root).glob('*/*'):
            try:
                if path.suffix in ('.png', '.json'):
                    st = path.stat()
                    files.append((st.st_mtime_ns, path, st.st_size))
            except OSError:
                continue
    total = sum(x[2] for x in files)
    for _, path, size in sorted(files):
        if total <= LIMIT:
            break
        try:
            path.unlink()
            total -= size
        except OSError:
            pass


def put(path, data, roots):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_bytes(data)
    tmp.replace(path)
    account(roots, len(data))


def sizes(doc, path, roots, known=None):
    with lock:
        cache = Path(roots[0]) / doc['id'] / f'sizes-{revision(path)}.json'
        if cache.exists():
            return json.loads(cache.read_bytes())
        result = known or docparse.page_sizes(path)
        put(cache, json.dumps(result).encode(), roots)
        return result


def figures(doc, path, number, source, roots):
    with lock:
        folder = Path(roots[1]) / doc['id']
        rev = revision(path)
        meta = folder / f'fig-{number}-{rev}.json'
        if meta.exists():
            result = json.loads(meta.read_bytes())
            if all((folder / f['file']).exists() for f in result):
                return result
        result = docparse.extract_figures(path, str(folder), {number: source}, [number])
        for f in result:
            f['url'] = f"/api/docs/{doc['id']}/fig/{f['file']}?v={rev}"
        put(meta, json.dumps(result).encode(), roots)
        account(roots, sum((folder / f['file']).stat().st_size for f in result))
        return result


def image(doc, path, number, info, width, roots):
    with lock:
        cache = Path(roots[0]) / doc['id'] / f'{number}-{width}-{revision(path)}.png'
        if cache.exists():
            return cache.read_bytes()
        data, _, _ = docparse.render_page_png(path, number, width=width, skew=info['skew'],
                                              ocr_page=info['source'] == 'ocr',
                                              preserve_color=Path(doc['path']).suffix.lower() in IMAGES)
        put(cache, data, roots)
        return data
