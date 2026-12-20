"""Read-only, sparse tabular documents. No formula evaluation or link resolution."""
import csv
import io
import json
import zipfile
from pathlib import Path

from docparse import Page, Chunk, ParseResult
from document_formats import BOOKS, TABLES, GRID as EXTS, FORMATS, check_office, check_binary, check_odf


def decode(raw):
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):
        return raw.decode('utf-16')
    if b'\0' in raw:
        raise ValueError("Ожидался текстовый файл")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeError:
        return raw.decode("cp1251")


def legacy_workbook(path):
    """BIFF stores a cached result for formula cells. Do not recalculate formulas."""
    import xlrd
    check_binary(path, ".xls")
    book = xlrd.open_workbook(str(path), on_demand=True, ragged_rows=True, formatting_info=True)
    try:
        for i in range(book.nsheets):
            ws = book.sheet_by_index(i)
            if len(ws.merged_cells) > 10000:
                raise ValueError("Слишком много объединений")
            merges = [(c0+1, r0+1, c1, r1) for r0, r1, c0, c1 in ws.merged_cells]
            def rows():
                for n in range(ws.nrows):
                    cells = []
                    for c, cell in enumerate(ws.row(n), 1):
                        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            continue
                        v = cell.value
                        if cell.ctype == xlrd.XL_CELL_DATE:
                            v = xlrd.xldate_as_datetime(v, book.datemode)
                        elif cell.ctype == xlrd.XL_CELL_NUMBER and v.is_integer():
                            v = int(v)
                        elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                            v = bool(v)
                        elif cell.ctype == xlrd.XL_CELL_ERROR:
                            v = xlrd.error_text_from_code.get(v, "#ERROR")
                        if v != "":
                            cells.append([c, str(v), ""])
                    yield cells
            yield ws.name, merges, rows()
            book.unload_sheet(i)
    finally:
        book.release_resources()


_T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_P = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


def _repeat(element, key, limit):
    value = int(element.get(_T + key, "1"))
    if not 1 <= value <= limit:
        raise ValueError("Недопустимый размер повтора в ODS")
    return value


def _ods_rows(events, table, merges):
    # Calc often encodes hundreds of thousands of empty rows at the end of a
    # sheet. Only expand a gap when the next non-empty row actually needs it.
    row_no, emitted = 1, 0
    for event, row in events:
        if event != "end":
            continue
        if row is table:
            return
        if row.tag != _T + "table-row":
            continue
        if next(row.iterancestors(_T + "table"), None) is not table:
            continue
        repeat = _repeat(row, "number-rows-repeated", 1048576)
        cells, spans = [], []
        col, chars = 1, 0
        for cell in row:
            if cell.tag not in (_T + "table-cell", _T + "covered-table-cell"):
                continue
            copies = _repeat(cell, "number-columns-repeated", 16384)
            width = _repeat(cell, "number-columns-spanned", 16384)
            height = _repeat(cell, "number-rows-spanned", 250000)
            formula = cell.get(_T + "formula", "").removeprefix("of:")
            value = "\n".join("".join(p.itertext()) for p in cell.iterchildren(_P + "p"))
            if not value:
                value = next((cell.get(_O + k) for k in ("value", "string-value", "date-value", "time-value",
                                                        "boolean-value") if cell.get(_O + k)), "")
            chars += copies * (len(value) + len(formula))
            if value or formula or width > 1 or height > 1:
                if col + copies + width - 2 > 16384 or row_no + repeat + height - 2 > 250000 or chars > 131072:
                    raise ValueError("Превышен лимит таблицы ODS")
                if width > 1 or height > 1:
                    if len(merges) + (len(spans) + copies) * repeat > 10000:
                        raise ValueError("Слишком много объединений")
                    spans.extend((x, width, height) for x in range(col, col + copies))
                if value or formula:
                    cells.extend([x, value, formula] for x in range(col, col + copies))
            col += copies
        row.clear()
        while row.getprevious() is not None:
            del row.getparent()[0]
        if cells or spans:
            for _ in range(row_no - emitted - 1):
                yield []
            for n in range(row_no, row_no + repeat):
                merges.extend((x, n, x+w-1, n+h-1) for x, w, h in spans)
                yield cells
            emitted = row_no + repeat - 1
        row_no += repeat


def open_document(path):
    from lxml import etree
    with zipfile.ZipFile(path) as z:
        check_odf(z, ".ods")
        with z.open("content.xml") as stream:
            events = etree.iterparse(stream, events=("start", "end"), resolve_entities=False, no_network=True)
            for event, element in events:
                if event == "start" and element.tag == _T + "table" and element.getparent().tag == _O + "spreadsheet":
                    merges = []
                    yield element.get(_T + "name") or "Лист", merges, _ods_rows(events, element, merges)
                    element.clear()


def workbook(path):
    from openpyxl import load_workbook
    from openpyxl.utils import range_boundaries
    from lxml import etree

    with zipfile.ZipFile(path) as z:
        check_office(z, "xl/workbook.xml")
        values = load_workbook(path,read_only=True,data_only=True,keep_links=False)
        try:
            for ws in values.worksheets:
                merges, formulas = [], {}
                with z.open(ws._worksheet_path) as f:
                    for _, node in etree.iterparse(f,events=('end',),resolve_entities=False,no_network=True):
                        tag = etree.QName(node).localname
                        if tag == 'mergeCell':
                            merges.append(range_boundaries(node.get('ref')))
                            if len(merges)>10000:
                                raise ValueError("Слишком много объединений")
                        if tag == 'c':
                            formula = node.find('{*}f')
                            if formula is not None:
                                formulas[node.get('r')] = '='+(formula.text or '[общая формула]')
                                if len(formulas)>250000:
                                    raise ValueError("Слишком много формул")
                        if tag in ('row','c','mergeCell'):
                            node.clear()
                            while node.getprevious() is not None:
                                del node.getparent()[0]
                ws.reset_dimensions()
                def rows():
                    for row in ws.iter_rows():
                        cells = []
                        for cell in row:
                            if not hasattr(cell,'coordinate'):
                                continue
                            formula = formulas.get(cell.coordinate,'')
                            if cell.value is not None or formula:
                                cells.append([cell.column,str(cell.value) if cell.value is not None else '',formula])
                        yield cells
                yield ws.title, merges, rows()
        finally:
            values.close()


def plain(path):
    if Path(path).stat().st_size>16*1024**2:
        raise ValueError("Лимит текстового файла 16 МБ")
    text = decode(Path(path).read_bytes())
    if path.lower().endswith('.txt'):
        rows = ([line] for line in io.StringIO(text))
        label = "Текст"
    else:
        try:
            dialect = csv.Sniffer().sniff(text[:8192],delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        rows = csv.reader(io.StringIO(text,newline=""),dialect)
        label = "CSV"
    yield label, [], ([[i,str(v).rstrip('\r\n'),''] for i,v in enumerate(row,1) if v] for row in rows)


def parse(path):
    result = ParseResult()
    result.sheets = []
    count = chars = lines = 0
    source = {".xlsx": workbook, ".xls": legacy_workbook, ".ods": open_document}.get(Path(path).suffix.lower(), plain)
    for page,(name,merges,rows) in enumerate(source(path),1):
        if page>256:
            raise ValueError("Лимит 256 листов")
        result.pages.append(Page(page,'grid'))
        height = width = 1
        for n,cells in enumerate(rows,1):
            lines += 1
            if lines>250000:
                raise ValueError("Лимит 250 000 строк на файл")
            if not cells:
                continue
            height = n
            width = max(width,cells[-1][0])
            text = ' | '.join((v+' '+f).strip() for _,v,f in cells)
            count += len(cells)
            chars += len(text)
            if count>500000 or chars>16000000 or len(text)>131072 or width>16384:
                raise ValueError("Превышен лимит таблицы или длины строки")
            result.chunks.append(Chunk(str(n),None,name,page,page,text,'grid','grid',cells))
        for _,_,x,y in merges:
            height,width = max(height,y),max(width,x)
        result.sheets.append((page,name,height,width,json.dumps(merges)))
    if not result.pages:
        raise ValueError("В книге нет листов данных")
    return result

