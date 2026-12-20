"""Supported source files and conversion to disposable, paginated previews."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from PIL import Image, ImageOps

BOOKS = (".xlsx", ".xls", ".ods")
TABLES = BOOKS + (".csv",)
GRID = TABLES + (".txt",)
IMAGES = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".bmp": "BMP", ".webp": "WEBP",
          ".tif": "TIFF", ".tiff": "TIFF"}
OFFICE = (".doc", ".odt", ".rtf", ".ppt", ".pptx", ".odp")
DJVU = (".djvu", ".djv")
PAGED = (".pdf", ".docx") + OFFICE + tuple(IMAGES) + DJVU
FORMATS = PAGED + GRID
_ODF = {".odt": "text", ".ods": "spreadsheet", ".odp": "presentation"}
_OOXML = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
_OLE = {".doc": ("WordDocument",), ".xls": ("Workbook", "Book"), ".ppt": ("PowerPoint Document",)}
_MAX_PIXELS = 32_000_000
_MAX_TOTAL_PIXELS = 120_000_000
_MAX_FRAMES = 500


def check_office(z, required):
    entries = z.infolist()
    if required not in z.namelist() or any(i.flag_bits & 1 for i in entries):
        raise ValueError("Повреждённый или зашифрованный документ")
    if len(entries) > 5000 or sum(i.file_size for i in entries) > 128*1024**2:
        raise ValueError("Распакованный документ превышает лимит 128 МБ или 5000 элементов")
    if any("vbaproject" in i.filename.lower() or i.filename.lower().startswith(("basic/", "scripts/"))
           for i in entries):
        raise ValueError("Документы с макросами не поддерживаются")
    for member in entries:
        if member.filename.lower().endswith((".xml", ".rels")):
            with z.open(member) as f:
                tail = b""
                while block := f.read(65536):
                    buf = tail + block.replace(b"\0", b"")
                    if b"<!DOCTYPE" in buf or b"<!ENTITY" in buf:
                        raise ValueError("DTD не поддерживается")
                    tail = buf[-16:]


def check_odf(z, ext):
    check_office(z, "content.xml")
    mime = ("application/vnd.oasis.opendocument." + _ODF[ext]).encode("ascii")
    if "mimetype" not in z.namelist() or z.getinfo("mimetype").file_size > 128 or z.read("mimetype").strip() != mime:
        raise ValueError("Тип документа OpenDocument не соответствует расширению")
    if "META-INF/manifest.xml" in z.namelist():
        with z.open("META-INF/manifest.xml") as manifest:
            if b"encryption-data" in manifest.read(1024 * 1024):
                raise ValueError("Зашифрованные документы не поддерживаются")


def check_binary(path, ext):
    import olefile
    with olefile.OleFileIO(str(path)) as office:
        if not any(office.exists(key) for key in _OLE[ext]):
            raise ValueError("Содержимое файла не соответствует формату " + ext[1:].upper())
        if any(part.lower() in ("vba", "_vba_project_cur", "macros") for p in office.listdir() for part in p):
            raise ValueError("Документы с макросами не поддерживаются")


def _check_size(image):
    if min(image.size) <= 0 or image.width * image.height > _MAX_PIXELS:
        raise ValueError("Страница изображения превышает 32 мегапикселя")


def check_file(path, ext):
    """Check uploads and files picked up by the folder scanner before conversion."""
    with open(path, "rb") as f:
        head = f.read(16)
    if ext in _OLE:
        check_binary(path, ext)
    elif ext in _ODF or ext in _OOXML:
        with zipfile.ZipFile(path) as z:
            if ext in _ODF:
                check_odf(z, ext)
            else:
                check_office(z, _OOXML[ext])
    elif ext in IMAGES:
        with Image.open(path, formats=[IMAGES[ext]]) as image:
            _check_size(image)
            image.verify()
    elif ext == ".pdf" and head.startswith(b"%PDF"):
        return
    elif ext == ".rtf" and head.lstrip().lower().startswith(b"{\\rtf"):
        return
    elif ext in DJVU and head[:8] == b"AT&TFORM" and head[12:16] in (b"DJVU", b"DJVM"):
        return
    elif ext in (".csv", ".txt") and head and (b"\x00" not in head or head.startswith((b"\xff\xfe", b"\xfe\xff"))):
        return
    else:
        raise ValueError("Содержимое файла не соответствует расширению")


def _image_pdf(source, target, ext):
    import pymupdf
    total = 0
    with Image.open(source, formats=[IMAGES[ext]]) as image, pymupdf.open() as pdf:
        for i in range(_MAX_FRAMES + 1):
            try:
                image.seek(i)
            except EOFError:
                break
            _check_size(image)
            total += image.width * image.height
            if total > _MAX_TOTAL_PIXELS or i == _MAX_FRAMES:
                raise ValueError("Лимит изображения — 500 страниц и 120 мегапикселей суммарно")
            frame = ImageOps.exif_transpose(image)
            if "A" in frame.getbands() or "transparency" in frame.info:
                rgba = frame.convert("RGBA")
                frame = Image.new("RGB", rgba.size, "white")
                frame.paste(rgba, mask=rgba.getchannel("A"))
            # Keep source pixels, but use A4-scale coordinates for the OCR pipeline.
            scale = 842 / max(frame.size)
            page = pdf.new_page(width=max(1, frame.width * scale), height=max(1, frame.height * scale))
            buf = io.BytesIO()
            frame.convert("RGB").save(buf, format="PNG")
            page.insert_image(page.rect, stream=buf.getvalue())
            if image.format != "TIFF":
                break
        pdf.save(str(target), deflate=True)


def executable(ext):
    if ext in DJVU:
        return shutil.which("ddjvu")
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            for name in ("soffice.com", "soffice.exe"):
                p = Path(base, "LibreOffice", "program", name)
                if p.is_file():
                    return str(p)
    return shutil.which("soffice") or shutil.which("libreoffice")


def converter_problem(ext):
    if ext in OFFICE and not executable(ext):
        return "Для " + ext[1:].upper() + " установите LibreOffice на сервере Handbook или сохраните документ в PDF"
    if ext in DJVU and not executable(ext):
        return "Для DjVu установите DjVuLibre на сервере Handbook и добавьте ddjvu в PATH"
    return ""


def _external_pdf(source, target, ext):
    problem = converter_problem(ext)
    if problem:
        raise ValueError(problem)
    with tempfile.TemporaryDirectory(prefix="handbook-format-") as directory:
        work = Path(directory)
        # A fixed name prevents the original filename from being treated as an option.
        original = work / ("source" + ext)
        shutil.copyfile(source, original)
        check_file(original, ext)
        output = work / "source.pdf"
        if ext in DJVU:
            cmd = [executable(ext), "-format=pdf", "source" + ext, "source.pdf"]
        else:
            # Do not reuse the interactive process, its trusted locations or its profile.
            profile = work / "profile"
            (profile / "user").mkdir(parents=True)
            (profile / "user" / "registrymodifications.xcu").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
                '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
                '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
                '<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>'
                '<prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>'
                '</item><item oor:path="/org.openoffice.Office.Writer/Content/Update">'
                '<prop oor:name="Link" oor:op="fuse"><value>2</value></prop>'
                '</item></oor:items>', encoding="utf-8")
            cmd = [executable(ext), "-env:UserInstallation=" + profile.as_uri(),
                   "--headless", "--norestore", "--nologo", "--nodefault", "--nofirststartwizard",
                   "--convert-to", "pdf", "--outdir", directory, str(original)]
        try:
            result = subprocess.run(cmd, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=90,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as e:
            raise ValueError("Превышено время конвертации документа (90 с)") from e
        if result.returncode or not output.is_file() or output.stat().st_size > 256*1024**2:
            raise ValueError("Не удалось преобразовать " + ext[1:].upper() +
                             " в PDF. Проверьте файл, защиту паролем и размер документа.")
        check_file(output, ".pdf")
        shutil.copyfile(output, target)


def convert(source, target):
    ext = Path(source).suffix.lower()
    if ext in IMAGES:
        _image_pdf(source, target, ext)
    elif ext in OFFICE + DJVU:
        _external_pdf(source, target, ext)
    else:
        raise ValueError("Для этого формата нет преобразования в PDF")
