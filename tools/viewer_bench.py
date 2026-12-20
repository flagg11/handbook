"""Run in an unconfigured checkout: python tools/viewer_bench.py [--serve]."""
import os
import sys
import tempfile
from pathlib import Path
from time import perf_counter

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
tmp = tempfile.TemporaryDirectory()
base = Path(tmp.name)
os.environ.update(HANDBOOK_DB=str(base/'index.db'), HANDBOOK_CONFIG=str(base/'cfg.json'))
import app as hb
import pymupdf
import docx

hb.UPLOAD_DIR = str(base)
hb.PAGES_DIR, hb.FIGS_DIR, hb.CONV_DIR = [str(base/k) for k in ('pages','figs','conv')]
hb.index.init_db()
hb.index.seed_folders(hb.classify.FOLDER_TREE)
hb.storage.save(configured=True, mode='demo')
hb._booted = True
client = hb.app.test_client()
client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"

def add(key, path):
    hb.index.add_document(key, hb.index.INBOX, path.name, str(path), path.stat().st_size, 'Test')
    pages, chunks = [], []
    with pymupdf.open(path) as pdf:
        for i, pg in enumerate(pdf,1):
            w,h = pg.rect.width,pg.rect.height
            words = [hb.docparse.Word(i,t,x/w,y/h,r/w,b/h) for x,y,r,b,t,*_ in pg.get_text('words')]
            pages.append(hb.docparse.Page(i,'text',words=words))
            chunks.append(hb.docparse.Chunk(str(i),None,'',i,i,pg.get_text(),'text',
                          geom=[dict(page=i,r0=0,r1=9,y0=.08)]))
    hb.index.index_document(key,pages,chunks)
    hb.index.finish_document(key,len(pages),0,0,len(chunks),sum(len(c.text) for c in chunks),[])
    d = hb.index.get_document(key)
    assert d['status']=='indexed', d['error']
    print(key, d['pages'], d['chunks'], flush=True)

def measure(url):
    start = perf_counter()
    res = client.get(url)
    assert res.status_code == 200, res.status
    print(url, len(res.data), round((perf_counter()-start)*1000,1), flush=True)
    return res.get_json()

for n in (10,100,300,1000):
    path = base/f'{n}.pdf'
    with pymupdf.open() as pdf:
        for i in range(1,n+1):
            page = pdf.new_page(width=800 if i%7==0 else 595, height=842)
            page.insert_text((50,80), f'{i}. Handbook target{i} equipment maintenance procedure\n'+
                             'Check system pressure and record measured values before inspection.\n'*8)
        pdf.save(path)
    add(str(n),path)
    url = f'/api/docs/{n}'
    for _ in range(2):
        if hasattr(hb,'viewer_meta'):
            assert measure(url+'/meta')['doc']['pages'] == n
            result = measure(url+f'/window?first={n-2}&last={n}')
            assert [c['page'] for c in result['chunks']] == [n-2, n-1, n]
        else:
            measure(url)
if hasattr(hb, 'viewer_meta'):
    assert client.get(url+'/window?first=1&last=1000').status_code == 400
    assert client.get(url+'/window?first=0&last=1').status_code == 400
    target = measure(url+'/window?first=900&last=900')['chunks'][0]['id']
    assert measure(url+f'/meta?chunk={target}')['target'] == 900
    assert measure(url+f'/find?q=target900&chunk={target}')['hits'][0]['page'] == 900
    for width in (1100, 1600, 2200):
        image = client.get(url+f'/page/900.png?width={width}')
        assert image.status_code == 200 and image.data.startswith(b'\x89PNG')
    assert client.get(url+'/page/1001.png').status_code == 404
    assert client.get(url+'/fig/invalid.png').status_code == 404

    # Real conversion and indexing, separate from the reproducible pre-indexed PDF workload.
    path = base / 'Проверка Word.docx'
    word = docx.Document()
    for i in range(120):
        word.add_heading(f'Раздел {i+1}. Осмотр узла', 1)
        word.add_paragraph(f'Проверка документации, операция номер {i+1}. ' * 14)
        if i % 10 == 0:
            table = word.add_table(rows=10, cols=4)
            for k, cell in enumerate(table._cells):
                cell.text = f'Параметр {k}'
    word.save(path)
    hb.index.add_document('word', hb.index.INBOX, path.name, str(path), path.stat().st_size, 'Test')
    hb.ingest('word')
    doc = hb.index.get_document('word')
    print('DOCX',doc['status'],doc['pages'],doc['chunks'],doc['tables'],doc['error'],flush=True)
    assert doc['status'] == 'indexed' and doc['pages'] > 10
    measure('/api/docs/word/meta')
    measure('/api/docs/word/window?first=1&last=2')
    assert client.get('/api/docs/word/page/1.png').status_code == 200
    assert client.get('/api/docs/word/export.docx').data.startswith(b'PK')

    # A segmented table and a scan with previously recognised text.
    path = base / 'scan.pdf'
    with pymupdf.open() as pdf:
        pix = pymupdf.Pixmap(pymupdf.csRGB, (0,0,320,480), False)
        pix.clear_with(215)
        for i in range(10):
            page = pdf.new_page()
            page.insert_image(page.rect, pixmap=pix)
        pdf.save(path)
    hb.index.add_document('scan',hb.index.INBOX,path.name,str(path),path.stat().st_size,'Test')
    pages = [hb.docparse.Page(n,'ocr') for n in range(1,11)]
    rows = [['A','B'], ['C','D'], ['E','F']]
    chunks = [hb.docparse.Chunk(None,None,'Таблица 1',1,2,'A B C D E F','ocr','table',rows,
              [dict(page=1,r0=0,r1=2,box=[.1,.1,.9,.3]),dict(page=2,r0=2,r1=3,hdr=True,box=[.1,.1,.9,.3])]),
              hb.docparse.Chunk(None,None,'',3,3,'Текст после распознавания','ocr')]
    hb.index.index_document('scan',pages,chunks)
    hb.index.finish_document('scan',10,10,1,2,40,[])
    tbl = measure('/api/docs/scan/window?first=2&last=2')['chunks'][0]
    assert tbl['data'] == rows
    rows[1][0] = 'new'
    assert client.patch('/api/chunks/'+str(tbl['id']),json={'rows':rows}).get_json()['data']==rows
    assert client.get('/api/docs/scan/page/3.png').status_code == 200
    assert measure('/api/docs/scan/meta')['doc']['edits'] == 1
    # Exercise embedded raster illustrations on non-scan pages.
    path = base/'images.pdf'
    with pymupdf.open() as pdf:
        for i in range(12):
            page = pdf.new_page()
            for row in range(3):
                for col in range(2):
                    x, y = 60 + col * 250, 80 + row * 220
                    page.insert_image((x,y,x+100,y+150), pixmap=pix)
        pdf.save(path)
    add('images',path)
    figs = measure('/api/docs/images/window?first=6&last=6')['figures']
    assert len(figs) == 6 and all(f['page']==6 for f in figs)
    assert client.get(figs[0]['url']).status_code == 200
    assert not (Path(hb.FIGS_DIR)/'images'/'1_0.png').exists()
    bad = base/'bad.pdf'
    bad.write_bytes(b'broken')
    assert not hb._valid_upload(str(bad),'.pdf')
    assert not hb._valid_upload(str(bad),'.docx')

if '--ocr' in sys.argv:
    from PIL import Image, ImageDraw, ImageFont
    import io

    assert hb.docparse.ocr_status()['engine'] == 'tesseract'
    path = base/'Тест скана.pdf'
    font = ImageFont.truetype('arial.ttf' if os.name == 'nt' else 'DejaVuSans.ttf', 48)
    with pymupdf.open() as pdf:
        for i, subject in enumerate(['Проверка вентиляции', 'Осмотр оборудования', 'Испытание системы'], 1):
            img = Image.new('RGB', (1600,2200), 'white')
            draw = ImageDraw.Draw(img)
            for k in range(6):
                draw.text((120, 300+k*130), f'{i}.{k+1} {subject} на станции номер {k+i}', font=font, fill='black')
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            page = pdf.new_page()
            page.insert_image(page.rect, stream=buf.getvalue())
        pdf.save(path)
    hb.index.add_document('ocr',hb.index.INBOX,path.name,str(path),path.stat().st_size,'Test')
    hb.ingest('ocr')
    info = measure('/api/docs/ocr/meta')['doc']
    print('OCR',info['ocr_pages'],info['chunks'],info['error'],flush=True)
    assert info['ocr_pages']==3
    page = measure('/api/docs/ocr/window?first=2&last=2')
    assert any('оборудования' in c['text'].lower() for c in page['chunks'])
    assert measure('/api/docs/ocr/find?q=оборудования')['hits'][0]['page']==2
    assert client.get('/api/docs/ocr/page/2.png').status_code==200

if '--workspace' in sys.argv:
    import openpyxl
    book = openpyxl.Workbook()
    book.active.append(['Код', 'Значение'])
    sheet = book.create_sheet('Контроль')
    for n in range(1,10001):
        sheet.append([n,'Техосмотр компрессора' if n==9001 else 'Данные',f'=A{n}*2'])
    path = base/'ТК-146.xlsx'
    book.save(path)
    hb.index.add_document('grid',hb.index.INBOX,path.name,str(path),path.stat().st_size,'Test')
    started = perf_counter()
    hb.ingest('grid')
    print("Excel indexing, seconds",round(perf_counter()-started,2),flush=True)
    assert hb.index.get_document('grid')['status']=='indexed'
    assert len(measure('/api/docs/grid/grid?sheet=2&row=9000')['cells'])==180
    assert measure('/api/search?q=техосмотр%20type:xlsx')['results'][0]['address']=='B9001'
    if '--ocr' in sys.argv:
        before = hb.index.document_chunks('ocr')
        for n in (1,2):
            c = next(x for x in before if x['page']==n)
            hb.index.update_chunk(c['id'],text=c['text']+' проверкамаркера')
        hb.ingest('ocr',{'span':[2,2]})
        after = hb.index.document_chunks('ocr')
        assert [x['id'] for x in before if x['page']!=2]==[x['id'] for x in after if x['page']!=2]
        assert [x['id'] for x in before if x['page']==2]!=[x['id'] for x in after if x['page']==2]
        assert len(measure('/api/docs/ocr/find?q=проверкамаркера')['hits'])==2
        assert sum(x['edited'] for x in after)==2
        print("Partial OCR and manual edits OK",flush=True)

if '--serve' in sys.argv:
    hb.app.run(port=51240, use_reloader=False)
