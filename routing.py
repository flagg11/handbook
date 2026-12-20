"""Learn independent decisions at each fork of an existing folder tree."""
import os
import re
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache

from document_formats import FORMATS
import filing
import searchindex as si


_MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь",
           "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")
_MONTH = {si.stem(m): i for i, m in enumerate(_MONTHS, 1)}
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_RESTRICTED = re.compile(r"\b(?:архив\w*|оплачено|подписан\w*|на подпись|удалить|корзина|"
                         r"archive|paid|signed|trash|deleted)\b", re.I)
_COMMON = filing._NO_SERIES | filing._GENERIC_LABELS | set(si.stems(
    "общий новое новая папка разное прочее вариант версия приложение файл материалы рабочий скан группа "
    "информация проект копия документ архив документы общие неизвестно раздел для номер ООО АО ИП "
    "new folder other misc backup data report final draft temp copy"))
_FORMATS = frozenset(ext[1:] for ext in FORMATS)
_CODE = re.compile(r"(?<![а-яa-z0-9])([а-яa-z]{2,12})[\s_-]*(?:№\s*)?(\d{1,12})(?![а-яa-z0-9])", re.I)
_OWNER = re.compile(r"(?<![а-яa-z0-9])(?:ооо|зао|оао|пао|ао|ип|гуп|фгуп|llc|ltd|заказчик|клиент|проект)"
                    r"""[\s_«"':-]+([а-яёa-z0-9]{2,})""", re.I)


def _owners(text):
    return {si.stem(word.lower().replace("ё", "е")) for word in _OWNER.findall(text)}


@lru_cache(maxsize=16384)
def period(name):
    """Only unambiguous calendar components. An ordinal or contract number isn't a date."""
    months, years = set(), set()
    for match in filing._DATE.finditer(name):
        raw = match.group()
        tokens = re.findall(r"\d+|[а-яё]+", raw.lower())
        if len(tokens) == 1 and len(tokens[0]) == 8:
            s = tokens[0]
            iso = s[:2] in ("19", "20") and 1 <= int(s[4:6]) <= 12
            tokens = [s[:4], s[4:6], s[6:]] if iso else [s[:2], s[2:4], s[4:]]
        if len(tokens) < 3:
            continue
        d, m, y = tokens[:3]
        if len(d) == 4:
            d, y = y, d
        try:
            day = date(int(y) + (2000 if len(y) == 2 else 0),
                       int(m) if m.isdecimal() else _MONTH.get(si.stem(m), 0), int(d))
        except ValueError:
            continue
        years.add(day.year)
        months.add(day.month)
    rest = filing._DATE.sub(" ", name)
    years.update(int(m.group()) for m in _YEAR.finditer(rest)
                 if not rest[:m.start()].rstrip().endswith("№"))
    for w in filing._words(rest):
        if w in _MONTH:
            months.add(_MONTH[w])
    for m in re.finditer(r"(?<!\d)(?:19|20)\d{2}[-_. ](0?[1-9]|1[012])(?!\d)", rest):
        months.add(int(m[1]))
    return (next(iter(years)) if len(years) == 1 else None,
            next(iter(months)) if len(months) == 1 and len(years) <= 1 else None)


def _features(name, p):
    """One vote per document. Keep words in titles separate from mentions in the text."""
    words = set(p.name)
    headings = {w for phrase in (*p.headings, *p.sheets) for w in phrase}
    facts = {("format", os.path.splitext(name)[1].lower().lstrip("."))}
    for channel, tokens in (("name", words), ("head", headings), ("body", p.body)):
        facts.update((channel, w) for w in tokens - _COMMON if len(w) > 2 and not w.isdecimal())
    facts.update(("ref", f"{k} №{v}") for k, v in p.references)
    facts.update(("owner", owner) for owner in _owners(name))
    for prefix, number in _CODE.findall(filing._DATE.sub(" ", os.path.splitext(name)[0].lower())):
        if not filing._GENERIC.fullmatch(prefix) and not _YEAR.fullmatch(number):
            facts.add(("code", prefix + "-" + number))
    return facts


def _initials(phrase):
    return "".join(w[0] for w in phrase if not w.isdecimal())


class Tree:
    def __init__(self, folders, examples, terms, digests):
        self.folders = folders
        self.examples = examples
        self.paths, self.labels, self.calendar = {}, {}, {}
        self.children = defaultdict(list)
        self.counts = defaultdict(Counter)
        self.size = Counter()
        self.documents = {}
        self.aliases = {}
        self.digests = digests
        self.local = Counter()
        for term, expansion in terms:
            short, long = filing.name_parts(term)[0], filing.name_parts(expansion)[0]
            if len(short) == 1 and long and len(long) <= 8:
                self.aliases[short[0]] = long
        for fid in examples:
            chain = []
            key = fid
            while key in examples and key not in chain:
                chain.append(key)
                key = folders[key]["parent_id"]
            self.paths[fid] = tuple(reversed(chain))
            self.children[folders[fid]["parent_id"]].append(fid)
            self.labels[fid] = filing.name_parts(folders[fid]["name"])
        for fid, path in self.paths.items():
            raw = folders[fid]["name"].strip().lower()
            year, month = period(raw)
            words, refs = self.labels[fid]
            if re.fullmatch(r"0?[1-9]|1[012]", raw) and any(self.calendar.get(k, (None,))[0]
                    or _YEAR.fullmatch(folders[k]["name"].strip()) for k in path[:-1]):
                month = int(raw)
            if not refs and (year or month) and all(w.isdecimal() or w in _MONTH or w in ("год", "г")
                                                     for w in words):
                self.calendar[fid] = year, month

        # Direct examples stay local. For a branch we count all its descendants, so a
        # grouping folder with no files of its own can still distinguish its children.
        for fid, rows in examples.items():
            seen = set()
            for key, name, manual, profile in rows:
                identity = digests.get(key) or key
                if identity in seen:
                    continue
                seen.add(identity)
                facts = _features(name, profile)
                self.documents[key] = (fid, facts)
                self.local[fid] += 1
                for ancestor in self.paths[fid]:
                    self.size[ancestor] += 1
                    self.counts[ancestor].update(facts)

    def _contrast(self, facts, excluded):
        """Compare within each family, using support and rates rather than raw folder size."""
        removed, local, counts = Counter(), Counter(), defaultdict(Counter)
        for key in excluded:
            if key in self.documents:
                fid, features = self.documents[key]
                local[fid] += 1
                for node in self.paths[fid]:
                    removed[node] += 1
                    counts[node].update(features)
        best = {}
        ordered = sorted(facts)
        for siblings in self.children.values():
            sizes = {k: self.size[k] - removed[k] for k in siblings if self.size[k] > removed[k]}
            if len(sizes) < 2:
                continue
            body_hits = Counter()
            for fact in ordered:
                channel, word = fact
                rates = []
                for k, size in sizes.items():
                    n = self.counts[k].get(fact, 0) - counts[k][fact]
                    if n:
                        rates.append((n / size, n, k))
                if not rates:
                    continue
                rates.sort(reverse=True)
                rate, n, node = rates[0]
                rival = rates[1][0] if len(rates) > 1 else 0
                if n < 3 or rate < .6 or rate - rival < .48 or rival > .28:
                    continue
                if channel == "format" and (min(sizes.values()) < 4 or rate < .95 or rival):
                    continue
                score = .79 + .1 * (rate - rival)
                if channel == "body":
                    body_hits[node] += 1
                    score -= .18 if body_hits[node] < 3 else .03
                if channel == "format":
                    score -= .09
                if node not in best or score > best[node][0]:
                    best[node] = (score, f"признак «{word}» встречается в {n} из {sizes[node]} файлов раздела")
        return best, removed, local, counts

    def _wrong_owner(self, chain, owners, labels, excluded):
        for node in chain:
            words = self.labels[node][0]
            if not words or not owners.isdisjoint(words):
                continue
            def observed(w):
                fact = ("owner", w)
                return self.counts[node][fact] > excluded[node][fact]
            # The branch is named after one of the clients in the training files.
            if any(observed(w) for w in words):
                return True
            if node == chain[-1] or node in labels or node in self.calendar:
                continue
            peers = self.children[self.folders[node]["parent_id"]]
            if (len(peers) > 1 and filing._KINDS.isdisjoint(words) and set(words) - _COMMON
                    and not any(observed(owner) for owner in owners)):
                return True
        return False

    def rank(self, doc_id, name, src, excluded):
        stem, ext = os.path.splitext(name)
        when = period(stem)
        facts = _features(name, src)
        by_branch, removed, local, excluded_counts = self._contrast(facts, excluded)
        owners = {word for channel, word in facts if channel == "owner"}
        title = set(src.name)
        heading = {w for phrase in (*src.headings, *src.sheets) for w in phrase}
        first = next((w for w in src.name if not w.isdecimal()), None)
        for token in tuple(title):
            title.update(self.aliases.get(token, ()))
        for short, expansion in self.aliases.items():
            if set(expansion) <= title:
                title.add(short)
        labels, aliases = {}, set()
        blocked, strong, sensitive = set(), set(), set()
        for fid, (words, refs) in self.labels.items():
            raw = self.folders[fid]["name"].strip()
            if _RESTRICTED.search(raw):
                sensitive.add(fid)
            if refs and not refs <= src.references:
                blocked.add(fid)
                continue
            if fid in self.calendar:
                if all(not wanted or wanted == actual for wanted, actual in zip(self.calendar[fid], when)):
                    labels[fid] = "совпадает период документа"
                else:
                    blocked.add(fid)
                continue
            if refs:
                labels[fid] = "совпадает номер документа"
                strong.add(fid)
            elif raw.lower() in _FORMATS:
                if raw.lower() == ext.lower().lstrip("."):
                    labels[fid] = "совпадает формат файла"
                else:
                    blocked.add(fid)
            elif words and set(words) <= title and not set(words) <= _COMMON:
                labels[fid] = "название папки встречается в имени файла"
            elif len(words) >= 2 and _initials(words) in title:
                token = _initials(words)
                observed = {self.digests.get(key) or key for key, _, _, ref in self.examples[fid]
                            if key not in excluded and token in ref.name}
                if len(observed) >= 2:
                    labels[fid] = "сокращение встречается в именах этой папки"
                    aliases.add(fid)
            elif words and set(words) <= heading and not set(words) <= _COMMON:
                labels[fid] = "название папки встречается в заголовке"

        options = {}
        for fid, chain in self.paths.items():
            if not blocked.isdisjoint(chain):
                continue
            folder = self.folders[fid]
            ancestors = chain[:-1]
            inherited = {w for k in ancestors for w in self.labels[k][0]}
            rows = self.examples[fid]
            if excluded:
                rows = (r for r in rows if r[0] not in excluded)
            c = filing.candidate(src, doc_id, folder, rows, inherited=inherited, digests=self.digests)
            if not c:
                continue
            words = self.labels[fid][0]
            # A unique leaf such as "Invoices" can exist for only one client.
            # Its title or a shared template must not override a different client.
            if (owners and not c["manual"] and strong.isdisjoint(chain)
                    and self._wrong_owner(chain, owners, labels, excluded_counts)):
                c.update(score=min(c["score"], .45), exact=False, title=False, heading=False,
                         reason="не совпадает клиент или проект")
                options[fid] = c
                continue
            if not set(words) - _COMMON and not c["manual"] and c["score"] and self.local[fid] == local[fid]:
                c.update(score=.35, title=False, heading=False)
            matched = [k for k in ancestors if k in labels or k in by_branch and by_branch[k][0] >= filing.ACCEPT]
            lead = (first in inherited or first in words or first not in filing._KINDS
                    or filing._KINDS.isdisjoint(inherited.union(words)))
            if not lead and not c["heading"] and not c["manual"] and strong.isdisjoint(chain):
                c.update(score=min(c["score"], .42), title=False)
                options[fid] = c
                continue
            if fid in labels and (lead or fid in strong or fid in self.calendar or filing._KINDS.isdisjoint(words)):
                if fid in strong:
                    c.update(score=1., exact=True, reason=labels[fid])
                elif matched or fid in aliases or fid in self.calendar or folder["name"].lower() in _FORMATS or (
                        set(words) - set(src.name) and set(words) <= title):
                    c.update(score=max(c["score"], .95 if matched else .87), reason=labels[fid])
                elif fid not in self.calendar and (not words or filing._KINDS.isdisjoint(words)):
                    if len(self.children[folder["parent_id"]]) >= 2 and fid in by_branch:
                        c.update(score=max(c["score"], .9), reason=labels[fid])
            # A common type is only meaningful in its own role. A report that
            # mentions an act must not be sent to a folder for acts.
            if fid in by_branch and lead and (not filing._KINDS.intersection(words)
                    or first in inherited or first in words or first not in filing._KINDS):
                score, reason = by_branch[fid]
                if score > c["score"]:
                    c.update(score=round(score, 3), reason=reason)
            if c["score"] >= filing.ACCEPT and matched:
                c["score"] = max(.96, c["score"])
                c["reason"] = f"раздел «{self.folders[matched[-1]]['name']}», " + c["reason"]
            elif (ancestors and ancestors[-1] in matched and not set(words) - _COMMON
                  and len(self.children[ancestors[-1]]) == 1 and self.local[ancestors[-1]] == local[ancestors[-1]]
                  and self.size[fid] - removed[fid] >= 3):
                c.update(score=.82, reason="в этом разделе документы хранятся в одной подпапке")
            # A date or generic format by itself cannot identify a project. Likewise a
            # matching ancestor cannot stand in for a missing middle category.
            if not c["manual"] and not c["exact"] and fid not in by_branch:
                missing = [k for k in ancestors if k not in matched and set(self.labels[k][0]) - _COMMON]
                generic = fid in self.calendar or folder["name"].lower() in _FORMATS
                context = any(k not in self.calendar and self.folders[k]["name"].lower() not in _FORMATS
                              for k in matched)
                if missing and ((generic and not context) or (matched and ancestors[-1] in missing)):
                    c["score"] = min(c["score"], .62)
            if not sensitive.isdisjoint(chain):
                c.update(score=min(c["score"], .69), exact=False, manual=False,
                         reason="статус документа требует подтверждения, " + c["reason"])
            options[fid] = c

        # Only compare independent alternatives. At a fork where the library gives
        # a clear discriminator, identical forms in another branch are weak evidence.
        for siblings in self.children.values():
            winners = [k for k in siblings if k in labels or k in by_branch and by_branch[k][0] >= filing.ACCEPT]
            if len(winners) != 1:
                continue
            winner = winners[0]
            for k in siblings:
                if k == winner:
                    continue
                for fid in self.subtree(k):
                    c = options.get(fid)
                    if c and not (c["exact"] or c["manual"] or (c["heading"] or c["title"]) and fid == k):
                        c["score"] = min(c["score"], .65)
        shadowed = set()
        for fid, c in options.items():
            if c["score"] >= filing.ACCEPT:
                for k in self.paths[fid][:-1]:
                    parent = options.get(k)
                    if parent and not parent["manual"]:
                        shadowed.add(k)
                        # A more specific path must retain earlier title/heading conflicts.
                        c["title"] |= parent["title"]
                        c["heading"] |= parent["heading"]
        return [c for k, c in options.items() if k not in shadowed and c["score"]]

    def subtree(self, fid):
        stack = [fid]
        while stack:
            key = stack.pop()
            yield key
            stack.extend(self.children.get(key, ()))
