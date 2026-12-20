"""Read-only, sparse tabular documents. No formula evaluation or link resolution."""
import csv
import io
import json
import zipfile
from pathlib import Path

from docparse import Page, Chunk, ParseResult

EXTS = (".xlsx", ".csv", ".txt")
FORMATS = (".pdf", ".docx") + EXTS


def decode(raw):
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):
        return raw.decode('utf-16')
    if b'\0' in raw:
        raise ValueError("Ожидался текстовый файл")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeError:
        return raw.decode("cp1251")


def check_office(z, required):
    if required not in z.namelist() or any(i.flag_bits & 1 for i in z.infolist()):
        raise ValueError("Повреждённый или зашифрованный документ")
    if len(z.infolist()) > 5000 or sum(i.file_size for i in z.infolist()) > 128*1024**2:
        raise ValueError("Распакованный документ превышает лимит 128 МБ или 5000 элементов")
    if any('vbaproject' in x.lower() for x in z.namelist()):
        raise ValueError("Документы с макросами не поддерживаются")
    for member in z.namelist():
        if member.lower().endswith(('.xml','.rels')):
            with z.open(member) as f:
                tail = b''
                while block := f.read(65536):
                    buf = tail+block.replace(b'\0',b'')
                    if b'<!DOCTYPE' in buf or b'<!ENTITY' in buf:
                        raise ValueError("DTD не поддерживается")
                    tail = buf[-16:]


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
    source = workbook if path.lower().endswith('.xlsx') else plain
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

