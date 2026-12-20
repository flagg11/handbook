"""A local, case-sensitive vocabulary of engineering units and interval expressions."""
from dataclasses import dataclass
from functools import lru_cache
import re


# Factors convert to the first dimension's base (SI, °C for temperature).
# Unit spellings are explicit: lowercasing SI prefixes changes their meaning.
QUANTITIES = {
    "voltage": ("Напряжение", {"В": 1, "кВ": 1000, "мВ": .001, "МВ": 1e6, "мкВ": 1e-6}),
    "current": ("Ток", {"А": 1, "мА": .001, "кА": 1000, "мкА": 1e-6}),
    "power": ("Мощность", {"кВт": 1000, "Вт": 1, "МВт": 1e6, "мВт": .001}),
    "resistance": ("Сопротивление", {"Ом": 1, "кОм": 1e3, "МОм": 1e6, "мОм": .001}),
    "frequency": ("Частота", {"Гц": 1, "кГц": 1000, "МГц": 1e6, "ГГц": 1e9}),
    "pressure": ("Давление", {"кПа": 1e3, "МПа": 1e6, "Па": 1, "бар": 1e5, "атм": 101325, "кгс/см²": 98066.5}),
    "temperature": ("Температура", {"°C": 1, "K": 1, "°F": 5/9}),
    "rotation": ("Частота вращения", {"об/мин": 1, "об/с": 60}),
    "mass": ("Масса", {"кг": 1, "г": .001, "т": 1000, "мг": 1e-6}),
    "force": ("Сила", {"Н": 1, "кН": 1000, "МН": 1e6, "кгс": 9.80665}),
    "torque": ("Крутящий момент", {"Н·м": 1, "кН·м": 1e3, "Н·см": .01}),
    "speed": ("Скорость", {"м/с": 1, "км/ч": 1/3.6, "м/мин": 1/60}),
    "flow": ("Расход", {"м³/ч": 1/3600, "м³/с": 1, "л/мин": 1/60000, "л/с": .001, "м³/мин": 1/60, "л/ч": 1/3600000}),
    "length": ("Длина", {"мм": .001, "см": .01, "м": 1, "км": 1e3, "мкм": 1e-6}),
    "area": ("Площадь", {"м²": 1, "см²": 1e-4, "мм²": 1e-6, "км²": 1e6}),
    "volume": ("Объём", {"м³": 1, "л": .001, "мл": 1e-6, "см³": 1e-6, "мм³": 1e-9}),
    "time": ("Время", {"с": 1, "мин": 60, "ч": 3600, "мс": .001}),
    "percent": ("Процент", {"%": 1}),
}
ROLES = {"diameter": "Диаметр", "thickness": "Толщина"}
UNITS = {symbol: key for key, (_, factors) in QUANTITIES.items() for symbol in factors}
ALIASES = {s: s for s in UNITS}
for symbol, spellings in {
    "В": "V v в", "кВ": "кв КВ kV kv KV кV", "мВ": "мв mV mv", "МВ": "MV", "мкВ": "µV μV uV",
    "А": "A a а", "мА": "ма mA ma", "кА": "ка kA", "мкА": "µA μA uA",
    "Вт": "вт ВТ W", "кВт": "квт КВт КВТ kW kw KW", "МВт": "MW МВТ", "мВт": "mW мвт",
    "Ом": "ом Ω Ohm ohm", "кОм": "ком кΩ kΩ kOhm", "МОм": "MΩ MOhm МОм", "мОм": "mΩ",
    "Гц": "гц Hz hz", "кГц": "кгц kHz khz", "МГц": "Мгц мгц MHz", "ГГц": "Ггц ггц GHz",
    "Па": "па Pa", "кПа": "кпа КПА kPa kpa", "МПа": "Мпа МПА мпа MPa mpa", "бар": "bar", "атм": "atm",
    "°C": "°С °с °c ℃", "K": "К", "°F": "℉", "об/мин": "об./мин rpm RPM мин⁻¹ мин-1",
    "кг": "kg", "г": "g", "мг": "mg", "Н": "N", "кН": "кн kN", "МН": "MN",
    "Н·м": "Н*м Нм Н.м N·m Nm N*m", "кН·м": "кНм kNm", "Н·см": "N·cm",
    "м/с": "m/s", "км/ч": "km/h", "м/мин": "m/min", "л/мин": "l/min L/min", "л/с": "l/s L/s",
    "м³/ч": "m³/h", "м³/с": "m³/s", "мм": "mm", "см": "cm", "м": "m", "км": "km",
    "мкм": "µm μm um", "м²": "m²", "см²": "cm²", "мм²": "mm²", "м³": "m³", "л": "l L",
    "мл": "ml mL", "см³": "cm³", "мм³": "mm³", "с": "s сек", "ч": "h час", "мин": "min", "мс": "ms",
}.items():
    ALIASES.update(dict.fromkeys(spellings.split(), symbol))
for spelling, symbol in list(ALIASES.items()):
    for sup, digit in (("²", "2"), ("³", "3")):
        if sup in spelling:
            for marker in (digit, "^" + digit):
                ALIASES[spelling.replace(sup, marker)] = symbol


def options():
    result = [dict(key=k, name=name, units=list(units)) for k, (name, units) in QUANTITIES.items()]
    for k, name in ROLES.items():
        result.append(dict(key=k, name=name, units=list(QUANTITIES["length"][1]), prefix=name.lower()))
    return result


def dimension(key):
    return "length" if key in ROLES else key


def name(key):
    return ROLES[key] if key in ROLES else QUANTITIES[key][0]


def factor(unit):
    return QUANTITIES[UNITS[unit]][1][unit]


def convert(n, unit):
    if unit == "°F":
        n = (n - 32) * 5 / 9
    elif unit == "K":
        n -= 273.15
    else:
        n *= factor(unit)
    return rounded(n)


def rounded(x):
    # Comparable SQLite reals even for 0.1 * 0.001 and affine temperature units.
    return float(format(x, ".14g"))


def display(n):
    return format(n, ".12g").replace(".", ",")


def in_unit(n, unit):
    if unit == "°F":
        return n * 9 / 5 + 32
    if unit == "K":
        return n + 273.15
    return n / factor(unit)


def role(label, key):
    if key == "length":
        if re.search(r"(?i)диаметр\w*|[Ø⌀∅]", label):
            return "diameter"
        if re.search(r"(?i)толщин\w*", label):
            return "thickness"
    return key


_SYMBOL = "|".join(re.escape(s) for s in sorted(ALIASES, key=len, reverse=True))
_SYMBOL = _SYMBOL.replace("/", r"\s*/\s*").replace("°", r"°\s*").replace("·", r"\s*·\s*")
_SYMBOL = rf"(?:{_SYMBOL})(?![\w²³/·*])"
_UNIT = re.compile(rf"(?<![\w/])({_SYMBOL})")
_NUMBER = r"[+−-]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)|\d{1,18})(?:[,.]\d{1,14})?"
_COMPARE = {"не менее": ">=", "не ниже": ">=", "не больше": "<=", "не более": "<=",
            "не выше": "<=", "не меньше": ">=", "выше": ">", "более": ">", "свыше": ">",
            "ниже": "<", "менее": "<", "до": "<=", "от": ">=", "≥": ">=", "≤": "<="}
_OPS = "|".join(map(re.escape, _COMPARE))
_VALUE = re.compile(
    rf"(?:(?<![\w.+−-])(?<!\d,)|(?=[<>≤≥=])|(?<=[Ø⌀∅]))"
    rf"(?:(?P<op>(?i:{_OPS})|>=|<=|[=<>])\s*)?"
    rf"(?P<a>{_NUMBER})(?:\s*(?P<u>{_SYMBOL}))?"
    rf"(?:\s*(?P<join>\+/?-|±|[-–—−]|\.{{2,3}}|…|(?i:до))\s*"
    rf"(?P<b>{_NUMBER})(?:\s*(?P<v>%|{_SYMBOL}))?)?"
    rf"(?(v)(?:\s*(?P<tail>{_SYMBOL}))?)"
)
_ROLE = re.compile(r"(?i)(?:\b(?:диаметр|толщина)|[Ø⌀∅])\s*$")
_QUOTED = re.compile(r'(?i)(?<!\S)(?:id|is|type|title):(?:"[^"]*"|\S+)|"[^"]*"')


def unit_for(value):
    return ALIASES.get(re.sub(r"\s+", "", value or ""))


@lru_cache(maxsize=2048)
def header_unit(label):
    """Only take an isolated unit token. A mixed-unit header needs manual review."""
    found = {unit_for(m[1]) for m in _UNIT.finditer(label)
             if len(m[1]) > 1 or not label[m.end():].strip(" \t\r\n.,;:)]")
             or label[m.end():].lstrip().startswith("/")}
    found.discard(None)
    if len(found) == 1:
        return next(iter(found))
    return None


@dataclass(frozen=True)
class Value:
    key: str
    op: str
    unit: str
    low: float
    high: float
    value: str
    second: str
    percent: bool
    start: int
    end: int

    def public(self):
        quantity = name(self.key)
        if self.op == "range":
            label = f"{quantity} {self.value}–{self.second} {self.unit}"
        elif self.op == "±":
            label = f"{quantity} {self.value} {self.unit} ± {self.second}" + ("%" if self.percent else f" {self.unit}")
        else:
            label = f"{quantity} {self.op.replace('>=','≥').replace('<=','≤')} {self.value} {self.unit}"
        return dict(key=self.key, name=quantity, op=self.op, unit=self.unit, value=self.value,
                    second=self.second, percent=self.percent, start=self.start, end=self.end, label=label)


def number(s):
    return float(re.sub(r"\s+", "", s).replace(",", ".").replace("−", "-"))


def readings(text, inherited=None, label="", query=False, explicit=False):
    """Offsets use the unchanged source string. Bare values need an unambiguous cell unit."""
    if not any(ch.isdigit() for ch in text):
        return
    for m in _VALUE.finditer(text):
        left, right, tail = (unit_for(m[k]) for k in ("u", "v", "tail"))
        sign = (m["op"] or "=").lower()
        op = _COMPARE.get(sign, sign)
        join = m["join"]
        tol = join in ("±", "+/-", "+-")
        percent = tol and right == "%"
        unit = left or (tail if percent else right) or inherited
        if not unit or (tail and not percent):
            continue
        if not left and (not right or percent and not tail) and text.strip() != m[0].strip():
            continue
        if right and not percent and UNITS[unit] != UNITS[right]:
            continue
        if not m["u"] and not m["v"] and not inherited:
            continue
        if m["u"] in ("с", "г", "в", "а") and not explicit and not inherited:
            rest = text[m.end():].lstrip()
            if m["u"] in ("в", "а") and m.start("u") > m.end("a") and rest:
                # "1 в 2 раза" is prose. "380 в 16 а" is a pair of electrical ratings.
                if not re.match(r"[+−-]?\d+(?:[,.]\d+)?\s*(?:[аАвВ]|[км]?[Вв]т|[мк]?[АВ])\b", rest):
                    continue
            if m["u"] == "г" and 1800 <= number(m["a"]) <= 2300:
                continue
            if m["u"] == "с" and rest and rest[0].isalpha() and not m["op"]:
                continue
        start = m.start()
        if sign == ">" and re.search(r"<[^<>]{1,60}$", text[max(0, start - 61):start]):
            # A closing tag in extracted text is not an inequality.
            op, start = "=", m.start("a")
        key = UNITS[unit]
        if key == "length":
            found = _ROLE.search(text, max(0, start - 60), start)
            if found:
                start = found.start()
            key = role(text[start:m.start()] or label, key)
        a = number(m["a"])
        lo = hi = convert(a, unit)
        second = ""
        if join:
            b = number(m["b"])
            if tol:
                if b < 0:
                    if query:
                        raise ValueError("Допуск должен быть неотрицательным")
                    continue
                op = "±"
                delta = abs(a) * b * factor(unit) / 100 if percent else b * factor(right or unit)
                lo, hi = rounded(lo - delta), rounded(hi + delta)
                second = display(b if percent else delta / factor(unit))
            else:
                op = "range"
                hi = convert(b, right or unit)
                if hi < lo:
                    if query:
                        raise ValueError("Начало диапазона больше конца")
                    continue
                second = display(in_unit(hi, unit))
        yield Value(key, op, unit, lo, hi, display(a), second, percent, start, m.end())


def parse_query(text, explicit=False):
    # Never reinterpret a section, a quoted literal or a document filter as a quantity.
    masked = _QUOTED.sub(lambda match: " " * len(match[0]), text)
    conditions = list(readings(masked, query=True, explicit=explicit))
    if len(conditions) > 12:
        raise ValueError("В одном запросе можно задать до 12 условий")
    remaining, pos = [], 0
    for c in conditions:
        remaining.append(text[pos:c.start])
        pos = c.end
    remaining.append(text[pos:])
    return conditions, " ".join(" ".join(remaining).split())
