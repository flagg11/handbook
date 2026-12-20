"""Match measurements per equipment position, preserving the original values and locations."""
from collections import defaultdict
from functools import lru_cache
import heapq
import html
from itertools import groupby
import json
import re

import searchindex as db
import units

# Order inside a category: literal nominal, equivalent unit, tolerance, range, inequality.
_RANK = {"exact": 0, "converted": 1, "tolerance": 2, "range": 3, "condition": 4, "mention": 5}
_LIMIT = 40


def plan(query, opts):
    if opts.get("tech") == "0" or not any(ch.isdigit() for ch in query):
        return [], query
    explicit = opts.get("tech") == "1"
    if not explicit and (opts.get("exact") == "1" or opts.get("case") == "1"):
        return [], query
    conditions, rest = units.parse_query(query, explicit)
    if not conditions:
        return [], query
    # Keep prose searches like "ветер более 15 м/с" on the existing morphological path.
    if not explicit and len(conditions) == 1 and rest:
        c = conditions[0]
        if (re.match(r"[а-я]", query[c.start:], re.I) and c.op in ("<", ">")
                and not any(s in db.stems(rest) for s in db.stems(units.name(c.key)))):
            return [], query
    return conditions, rest


def _predicate(c):
    keys = [c.key]
    if c.key == "length":
        keys.extend(units.ROLES)
    key_clause = "quantity IN (" + ",".join("?" for _ in keys) + ")"
    if c.op in (">", ">="):
        return f"({key_clause} AND low>=?)", [*keys, c.low]
    if c.op in ("<", "<="):
        return f"({key_clause} AND high<=?)", [*keys, c.high]
    return f"({key_clause} AND low<=? AND high>=?)", [*keys, c.high, c.low]


def _relation(c, v):
    if c.key != v["quantity"] and not (c.key == "length" and v["quantity"] in units.ROLES):
        return None
    lo, hi, op = v["low"], v["high"], v["op"]
    if c.op in ("<", "<=", ">", ">="):
        # A stated lower bound can satisfy another lower bound, never an upper bound.
        below = c.op.startswith("<")
        if op in ("<", "<=", ">", ">=") and below != op.startswith("<"):
            return None
        edge = hi if below else lo
        if edge == c.low:
            return "condition" if "=" in c.op or op == c.op else None
        return "condition" if (edge < c.low if below else edge > c.low) else None
    if op in ("<", "<=", ">", ">="):
        # 'max 28 A' is not a nominal current. Expose the boundary only as a mention.
        return "mention" if c.low == c.high == lo else None
    if c.op == "=":
        if not lo <= c.low <= hi:
            return None
        if lo != hi:
            return "tolerance" if op == "±" else "range"
        return "exact" if v["unit"] == c.unit else "converted"
    # A query interval selects a nominal inside it or a specified working range
    # covering it completely. Mere overlap is not proof of compatibility.
    if (lo == hi and c.low <= lo <= c.high) or (lo <= c.low and hi >= c.high):
        return "tolerance" if c.op == "±" else "range"
    return None


def _detail(cond, fact, relation):
    if relation == "converted":
        return f"= {cond.value} {cond.unit}"
    if relation in ("range", "tolerance") and cond.op == "=":
        return f"включает {cond.value} {cond.unit}"
    if relation == "mention":
        return "ограничение"
    return ""


def _snippet(text, matches):
    # These are saved user/OCR strings. Only the mark tags originate here.
    needles = sorted({s for m in matches for s in (m["text"], m["raw"]) if s}, key=len, reverse=True)
    if not needles:
        return html.escape(text[:230])
    expr = re.compile("|".join(map(re.escape, needles)))
    first = expr.search(text)
    start = max(0, first.start() - 70) if first else 0
    body = text[start:start + 240]
    pieces, pos = [], 0
    for hit in expr.finditer(body):
        pieces.extend((html.escape(body[pos:hit.start()]), "<mark>", html.escape(hit[0]), "</mark>"))
        pos = hit.end()
    pieces.append(html.escape(body[pos:]))
    return ("… " if start else "") + "".join(pieces) + (" …" if len(text) > start + 240 else "")


def _boxes(words, target):
    """Only unambiguous original words, never a guess at one of several identical numbers."""
    flat = lambda s: re.sub(r"[\s\xad]+", "", s.strip(".,;:")).replace("−", "-")
    wanted = flat(target)
    if not wanted:
        return []
    found = []
    for i, word in enumerate(words):
        if not word or not wanted.startswith(flat(word[0])):
            continue
        token = ""
        for j in range(i, min(i + 12, len(words))):
            token += flat(words[j][0])
            if not wanted.startswith(token):
                break
            if token == wanted:
                if found:
                    return []
                found = [w[1:5] for w in words[i:j+1]]
                break
    return found


def _make_result(con, doc, row, matches, category, fmap, page_words):
    main = matches[0][1]
    ch = con.execute("SELECT id,section,title,parent,kind,source,edited FROM chunks WHERE id=?",
                     (main["chunk_id"],)).fetchone()
    location = {}
    def address(v):
        from openpyxl.utils import get_column_letter
        return get_column_letter(v["col"]) + str(v["r"])

    if ch["kind"] == "grid":
        location.update(row=main["r"], col=main["col"], address=address(main))
    elif ch["kind"] == "table":
        location["table_row"] = main["r"]
    evidence = []
    for cond, v, relation in matches:
        boxes = []
        if v["kind"] != "grid" and not v["edited"]:
            boxes = _boxes(page_words(doc["id"], v["page"]), v["source_text"])
        evidence.append(dict(name=units.name(v["quantity"]), raw=v["raw"], text=v["source_text"],
                             page=v["page"], row=v["r"], col=v["col"], chunk_id=v["chunk_id"],
                             address=address(v) if v["kind"] == "grid" else "",
                             boxes=boxes, relation=relation, detail=_detail(cond, v, relation)))
    related = []
    if category == "full" and not row["uncertain"]:
        seen = {v["quantity"] for _, v, _ in matches}
        for value in con.execute("SELECT quantity,raw FROM hb_tech_values WHERE item_id=?", (main["item_id"],)):
            if value["quantity"] not in seen:
                related.append(dict(name=units.name(value["quantity"]), raw=value["raw"]))
                if len(related) == 2:
                    break
    relation = category if category != "full" else max((m[2] for m in matches), key=_RANK.get)
    return dict(**location, kind="tech", relation=relation, matched=len(matches),
                matches=evidence, related=related, model="" if category == "mention" else row["model"],
                snippet=_snippet(row["context"], evidence),
                chunk_id=ch["id"], doc_id=doc["id"], doc_name=doc["name"], folder=doc["folder"],
                folder_path=db.folder_path(doc["folder"], fmap), section=ch["section"], parent=ch["parent"],
                title=ch["title"], page=main["page"], page_to=main["page"], source=ch["source"],
                chunk_kind=ch["kind"], valid_until=doc.get("valid_until"), review_until=doc.get("review_until"),
                edition=doc.get("edition"), superseded=bool(doc.get("superseded_by")), term=db.term_state(doc))


def _words_fit(required, body):
    if not required:
        return True
    stems = db.stems(body)
    return all(any(db.matches(w, s) or (len(s) >= 5 and w.endswith(s)) for w in stems) for s in required)


def search(query, conditions, remaining, q, folder, old, allowed_doc, accept, opts):
    folders = db.list_folders()
    fmap = {f["id"]: f for f in folders}
    scope = set(db.descendants(folder, folders)) if folder else None
    category = "mention" if opts.get("mentions") == "1" else "partial" if opts.get("partial") == "1" else "full"
    tech = dict(conditions=[c.public() for c in conditions], text=remaining,
                partial=category == "partial", mentions=category == "mention")
    required = [s for _, s in db._query_terms(q)]
    predicates, args = [], []
    for cond in conditions:
        predicate, params = _predicate(cond)
        predicates.append(predicate)
        args.extend(params)
    sql = """SELECT v.*,i.doc_id,i.context,i.model,i.uncertain,c.kind,c.source,c.edited,c.title,c.parent
             FROM hb_tech_values v JOIN hb_tech_items i ON i.id=v.item_id
             JOIN chunks c ON c.id=v.chunk_id WHERE (""" + " OR ".join(predicates) + ") ORDER BY v.item_id,v.r,v.col"
    counts = dict(full=0, partial=0, mention=0)
    # Keep a bounded best-results list even for a quarter-million-row workbook.
    best = []
    coverage = defaultdict(dict)
    confirmed = set()
    with db.connect() as con:
        con.execute("BEGIN")
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='hb_tech_values'").fetchone():
            raise ValueError("Для поиска по параметрам один раз откройте библиотеку в режиме записи.")
        docs = {d["id"]: d for d in map(dict, con.execute("SELECT * FROM docs WHERE status='indexed'"))
                if (old or not d["superseded_by"]) and (scope is None or d["folder"] in scope) and allowed_doc(d)}

        def record(group, first, evidence):
            counts[group] += 1
            if group != category:
                return
            priority = (len(evidence), -sum(_RANK[e[2]] for e in evidence), -first["item_id"], -counts[group])
            entry = (priority, first, evidence)
            if len(best) < _LIMIT:
                heapq.heappush(best, entry)
            elif priority > best[0][0]:
                heapq.heapreplace(best, entry)

        for _, group in groupby(con.execute(sql, args), lambda v: v["item_id"]):
            facts = list(group)
            first = facts[0]
            key = first["doc_id"]
            if key not in docs:
                continue
            doc = docs[key]
            if not accept(dict(text=first["context"], edited=first["edited"], kind=first["kind"],
                               source=first["source"]), doc, "tech"):
                continue
            if required:
                fields = [first["context"], first["model"], first["title"] or "", first["parent"] or "",
                          doc["name"], *(units.name(v["quantity"]) + " " + (v["field"] or "") for v in facts)]
                if not _words_fit(required, " ".join(fields)):
                    continue
            hits = {}
            for n, cond in enumerate(conditions):
                for fact in facts:
                    relation = _relation(cond, fact)
                    if relation and (n not in hits or _RANK[relation] < _RANK[hits[n][2]]):
                        hits[n] = (cond, fact, relation)
            if not hits:
                continue
            evidence = list(hits.values())
            ambiguous = first["uncertain"] and len(conditions) > 1
            boundary = any(m[2] == "mention" for m in evidence)
            if len(hits) == len(conditions):
                if ambiguous or boundary:
                    record("mention", first, evidence)
                else:
                    record("full", first, evidence)
                    confirmed.add(key)
            elif not boundary:
                record("partial", first, evidence)
                for n, value in hits.items():
                    coverage[key].setdefault(n, value)
        # When the values occur in different rows of one document there is no
        # joint model. A separate, explicitly requested group links to the first occurrence.
        for key, hits in coverage.items():
            if key not in confirmed and len(hits) == len(conditions):
                record("mention", hits[0][1], [hits[i] for i in range(len(conditions))])

        @lru_cache(maxsize=12)
        def page_words(key, page):
            row = con.execute("SELECT words FROM pages WHERE doc_id=? AND page=?", (key, page)).fetchone()
            return json.loads(row[0] or "[]") if row else []

        results = []
        for priority, first, evidence in sorted(best, reverse=True):
            r = _make_result(con, docs[first["doc_id"]], first, evidence, category, fmap, page_words)
            r.update(required=len(conditions), score=priority[0]*10 + priority[1])
            results.append(r)
    tech.update(full_total=counts["full"], partial_total=counts["partial"], mention_total=counts["mention"])
    return dict(query=query, effective="", results=results, folders=[], total=counts[category], tech=tech)
