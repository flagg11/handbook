"""Format regressions on temporary sources, index and preview caches."""
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import document_formats as formats
import settings

with tempfile.TemporaryDirectory() as temp:
    config = settings.load(Path(temp), {})
    with patch.object(settings, "load", return_value=config):
        import app as hb


def ods(extra="", repeat=2):
    content = f"""<office:document-content
        xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
        xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
        xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
        <office:body><office:spreadsheet>
         <table:table table:name="Паспорт">
          <table:table-row><table:table-cell table:number-columns-spanned="3">
           <text:p>Шкаф управления</text:p></table:table-cell></table:table-row>
          <table:table-row table:number-rows-repeated="2"/>
          <table:table-row table:number-rows-repeated="{repeat}">
           <table:table-cell table:number-columns-repeated="2"/>
           <table:table-cell><text:p>Насос</text:p></table:table-cell>
           <table:table-cell table:formula="of:=200+180" office:value="380"/>
          </table:table-row>
          <table:table-row table:number-rows-repeated="1000000"/>
         </table:table>
         <table:table table:name="Второй"><table:table-row>
          <table:table-cell><text:p>Реле</text:p></table:table-cell>
         </table:table-row></table:table>
        </office:spreadsheet></office:body></office:document-content>"""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", content)
        if extra:
            z.writestr(extra, "<!DOCTYPE test>")
    return out.getvalue()


def scan(ext):
    data = io.BytesIO()
    options = {}
    if formats.IMAGES[ext] == "TIFF":
        options = dict(save_all=True, append_images=[Image.new("RGB", (240, 170), "white")])
    Image.new("RGB", (170, 240), "blue").save(data, format=formats.IMAGES[ext], **options)
    return data.getvalue()


class Formats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        for mock in (
            patch.multiple(hb, CONFIG=config, UPLOAD_DIR=str(root), _booted=True,
                           PAGES_DIR=str(root/"pages"), FIGS_DIR=str(root/"figs"), CONV_DIR=str(root/"conv")),
            patch.multiple(hb.index, DB_PATH=str(root/"library.db"), READ_ONLY=False),
            patch.object(hb.storage, "load", return_value={**hb.storage.DEFAULTS, "configured":True, "mode":"demo"}),
            patch.object(hb.docparse, "OCR_ENABLED", False),
            patch.object(hb, "submit_ingest", return_value=True),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        hb.index.init_db()
        hb.index.seed_folders(hb.classify.FOLDER_TREE)
        self.client = hb.app.test_client()
        self.client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"

    def upload(self, ext, raw):
        return self.client.post("/api/upload", data={
            "file": (io.BytesIO(raw), "Прибор" + ext), "folder": hb.index.INBOX, "dup":"keep"})

    def ingest(self, ext, raw):
        reply = self.upload(ext, raw)
        self.assertEqual(reply.status_code, 201, reply.json)
        key = reply.json["id"]
        hb.ingest(key)
        doc = hb.index.get_document(key)
        self.assertEqual(doc["status"], "indexed", doc["error"])
        with self.client.get("/files/" + key) as original:
            self.assertIn("attachment", original.headers["Content-Disposition"])
            self.assertEqual(original.data, raw)
        return "/api/docs/" + key, self.client.get("/api/docs/" + key + "/meta").json["doc"]

    def test_file_picker_and_disk_scan(self):
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn('accept="' + ",".join(formats.FORMATS) + '"', page)
        for ext in formats.FORMATS:
            self.assertTrue(hb.storage.is_doc("Файл" + ext.upper()))
            self.assertTrue(hb.allowed_file("Файл" + ext.upper()))
        for file in ("~$Файл.xls", "Файл.eml", "Файл.dxf", "Файл.zip"):
            self.assertFalse(hb.storage.is_doc(file))

    def test_ods_coordinates_merges_cached_values_filters_and_print(self):
        url, doc = self.ingest(".ODS", ods())
        self.assertTrue(doc["grid"] and doc["book"])
        self.assertEqual(doc["pages"], 2)
        grid = self.client.get(url + "/grid?sheet=1").json
        self.assertEqual(grid["merges"], [[1, 1, 3, 1]])
        self.assertIn([4, 3, "Насос", ""], grid["cells"])
        self.assertIn([5, 4, "380", "=200+180"], grid["cells"])
        found = self.client.get("/api/search", query_string={"q":"Насос type:ods", "source":"table"}).json
        self.assertTrue(found["total"])
        self.assertEqual(found["results"][0]["address"], "C4")
        self.assertEqual(self.client.get(url + "/print-data?sheet=2").json["rows"][0][1][0][1], "Реле")
        huge = self.root / "overflow.ods"
        huge.write_bytes(ods(repeat=250001))
        with self.assertRaisesRegex(ValueError, "лимит"):
            hb.sheets.parse(str(huge))

    def test_images_and_both_tiff_pages_without_ocr(self):
        for ext, kind in formats.IMAGES.items():
            with self.subTest(ext=ext):
                url, doc = self.ingest(ext, scan(ext))
                self.assertFalse(doc["grid"])
                self.assertEqual(doc["pages"], 2 if kind == "TIFF" else 1)
                self.assertEqual(doc["ocr_pages"], 0)
                with self.client.get(url + f"/page/{doc['pages']}.png?width=900") as preview:
                    self.assertTrue(preview.data.startswith(b"\x89PNG"))
                if kind == "TIFF":
                    reply = self.client.post(url + "/reparse", json={"span":[2, 2]})
                    self.assertEqual(reply.status_code, 200, reply.json)

    def test_scanned_image_keeps_colour_when_deskewed(self):
        url, doc = self.ingest(".png", scan(".png"))
        with patch.object(hb.index, "page_info", return_value={"source":"ocr", "skew":1.5}):
            with self.client.get(url + "/page/1.png") as preview:
                with Image.open(io.BytesIO(preview.data)) as rendered:
                    self.assertEqual(rendered.mode, "RGB")
                    self.assertEqual(rendered.getpixel((500, 500)), (0, 0, 255))

    def test_bad_files_limits_and_missing_converters(self):
        for ext, raw in ((".ods", ods("other.xml")), (".ods", ods("Basic/m.xml")),
                         (".xls", ods()), (".png", scan(".jpg")), (".tif", b"xx")):
            self.assertEqual(self.upload(ext, raw).status_code, 400)
        with patch.object(formats, "_MAX_PIXELS", 100):
            self.assertEqual(self.upload(".png", scan(".png")).status_code, 400)
        with patch.object(formats, "executable", return_value=None):
            for ext in formats.OFFICE + formats.DJVU:
                reply = self.upload(ext, b"x")
                self.assertEqual(reply.status_code, 400)
                self.assertIn("ddjvu" if ext in formats.DJVU else "LibreOffice", reply.json["error"])
        self.assertEqual(hb.index.list_documents(), [])

    def test_private_office_profile_and_cached_preview(self):
        def fake_office(cmd, cwd, **options):
            self.assertIn("--headless", cmd)
            self.assertTrue(cmd[1].startswith("-env:UserInstallation=file:"))
            profile = Path(cwd, "profile", "user", "registrymodifications.xcu")
            self.assertIn("DisableMacrosExecution", profile.read_text("utf-8"))
            self.assertGreater(options["timeout"], 0)
            self.assertEqual(Path(cmd[-1]).name, "source.rtf")
            with hb.docparse.pymupdf.open() as pdf:
                pdf.new_page().insert_text((50, 50), "Handbook document contents. Motor voltage 380 V.")
                pdf.save(str(Path(cwd, "source.pdf")))
            return subprocess.CompletedProcess(cmd, 0)
        with patch.object(formats, "executable", return_value="soffice"), \
             patch.object(subprocess, "run", side_effect=fake_office) as runner:
            url, doc = self.ingest(".rtf", b"{\\rtf1 Handbook}")
            self.assertFalse(doc["grid"])
            with self.client.get(url + "/page/1.png") as preview:
                self.assertEqual(preview.status_code, 200)
            self.assertEqual(runner.call_count, 1)
            self.assertFalse(Path(runner.call_args.kwargs["cwd"]).exists())

    def test_djvu_converter_timeout_preserves_original(self):
        raw = b"AT&TFORM\0\0\0\x04DJVM"
        with patch.object(formats, "executable", return_value="ddjvu"), \
             patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ddjvu", 90)) as run:
            result = self.upload(".djvu", raw)
            self.assertEqual(result.status_code, 201)
            key = result.json["id"]
            hb.ingest(key)
            doc = hb.index.get_document(key)
            self.assertEqual(doc["status"], "error")
            self.assertIn("90", doc["error"])
            self.assertEqual(run.call_args.args[0], ["ddjvu", "-format=pdf", "source.djvu", "source.pdf"])
            self.assertEqual(Path(doc["path"]).read_bytes(), raw)
            self.assertFalse(list(Path(hb.CONV_DIR).glob("*.pdf")))


if __name__ == "__main__":
    unittest.main()
