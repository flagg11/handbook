"""Isolated integration tests. No writes in the configured library."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import openpyxl
import app as hb
import jobs
import searchindex as db
from docparse import Page, Chunk, ParseResult


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        for obj,key in [(db,'DB_PATH'),(hb,'PAGES_DIR'),(hb,'FIGS_DIR'),(hb,'CONV_DIR'),(hb,'UPLOAD_DIR'),(hb,'_booted')]:
            old=getattr(obj,key)
            self.addCleanup(setattr,obj,key,old)
            setattr(obj,key,True if key=='_booted' else str(self.root/key))
        hb.UPLOAD_DIR = str(self.root)
        db.init_db()
        db.seed_folders(hb.classify.FOLDER_TREE)
        self.enterContext(patch.object(hb.storage,'configured',return_value=True))
        self.client=hb.app.test_client()
        self.client.environ_base["HTTP_X_HANDBOOK_REQUEST"] = "1"

    def add(self,key,name,raw=b'test'):
        path=self.root/name
        if raw is not None:
            path.write_bytes(raw)
        db.add_document(key,db.INBOX,name,str(path),path.stat().st_size,'Test')
        return db.get_document(key)

    def test_book(self):
        book=openpyxl.Workbook()
        book.active.merge_cells('A1:C2')
        book.active['A1']='Объект'
        sheet=book.create_sheet('Контроль')
        sheet.append(['код','насос','температура'])
        sheet['B71']='Осмотр оборудования'
        sheet['C71']='=1+2'
        book.save(self.root/'ТК-146.xlsx')
        self.add('x','ТК-146.xlsx',None)
        hb.ingest('x')
        self.assertEqual(db.get_document('x')['status'],'indexed')
        def query(q):
            return self.client.get('/api/search',query_string={'q':q}).get_json()['results']
        self.assertEqual(query('"Осмотр оборудования" type:xlsx -замена')[0]['address'],'B71')
        self.assertFalse(query('"Осмотр оборудования" -оборудования'))
        self.assertTrue(query('id:ТК-146'))
        self.assertFalse(query('id:ТК-14'))
        self.assertEqual(self.client.get('/api/docs/x/grid').json['merges'],[[1,1,3,2]])
        self.assertEqual(self.client.get('/api/docs/x/grid?sheet=2&row=61').json['cells'][1][3],'=1+2')
        self.assertEqual(self.client.get('/api/docs/x/cells?q=осмотр').json,[[2,71,2]])
        self.assertEqual(self.client.get('/api/search?q=%22').status_code,400)
        self.client.post('/api/terms',json={'term':'ЭО','meaning':'осмотр оборудования'})
        self.assertTrue(query('ЭО'))

    def test_plain(self):
        self.add('a','1.csv','имя;значение\nщит;"1;2"'.encode('cp1251'))
        self.add('b','2.txt','ТК-146 п. 2.4\nпроверка'.encode('utf-8-sig'))
        self.add('c','ТК-146.txt')
        for k in 'abc':
            hb.ingest(k)
        self.assertEqual(db.document_chunks('a')[1]['data'][1][1],'1;2')
        self.assertEqual(self.client.get('/api/docs/b/references').json['outgoing'][0]['targets'][0]['id'],'c')
        self.assertTrue(self.client.get('/api/compare?a=a&b=b').json['counts']['changed'])
        self.assertEqual(self.client.get('/api/docs/c/references').json['incoming'][0]['id'],'b')

    def test_queue(self):
        self.add('x','a.txt')
        jobs.control('pause')
        self.assertTrue(jobs.enqueue('x'))
        self.assertFalse(jobs.enqueue('x'))
        self.assertIsNone(jobs.claim())
        jobs.control('resume')
        self.assertEqual(jobs.claim()['doc_id'],'x')
        jobs.control('recover')
        self.assertTrue(jobs.control('cancel','x'))
        self.assertTrue(jobs.control('retry','x'))
        self.assertEqual(jobs.claim()['doc_id'],'x')
        hb.ingest('x')
        Path(db.get_document('x')['path']).write_bytes(b'\0')
        jobs.enqueue('x')
        jobs.claim()
        hb.ingest('x')
        self.assertEqual(db.get_document('x')['status'],'indexed')
        self.assertEqual(db.document_chunks('x')[0]['text'],'test')
        self.assertEqual(self.client.get('/api/jobs').json['jobs'][0]['state'],'failed')

    def test_edits(self):
        doc=self.add('p','scan.pdf')
        digest=hb._sha256_file(doc['path'])
        def result(raw='штатно'):
            return ParseResult(pages=[Page(1,'text'),Page(2,'text')],chunks=[
                Chunk(None,None,'',1,1,raw,'text'),Chunk(None,None,'',2,2,'питание','text','table',[['питание']])])
        jobs.publish(doc,result(),digest)
        first,last=db.document_chunks('p')
        db.update_chunk(first['id'],text='освещение')
        db.update_chunk(last['id'],rows=[['компрессор']])
        jobs.publish(doc,result(),digest)
        a,b=db.document_chunks('p')
        self.assertEqual((a['text'],b['data']),('освещение',[['компрессор']]))
        self.assertTrue(db.search('освещение')['results'])
        self.assertFalse(db.search('штатно')['results'])
        with patch.object(db,'insert_rows',side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                jobs.publish(doc,result(),digest)
        self.assertEqual(db.document_chunks('p'),[a,b])
        part=result('замена')
        part.pages.pop()
        part.chunks.pop()
        jobs.publish(doc,part,digest,[1,1])
        self.assertEqual(db.document_chunks('p')[1],b)
        self.assertTrue(any(x['state']=='conflict' for x in self.client.get('/api/docs/p/edits').json))
        jobs.publish(doc,result(),digest,reset=True)
        self.assertFalse(any(c['edited'] for c in db.document_chunks('p')))
        self.assertEqual(self.client.post('/api/docs/p/reparse',json={'span':[0,2]}).status_code,400)

    def test_process_interruption(self):
        self.add('x','queue.txt',b'queued')
        jobs.enqueue('x')
        code = ("import os,jobs,searchindex as db; assert jobs.claim()['doc_id']=='x'; "
                "c=db.sqlite3.connect(db.DB_PATH); c.execute('DELETE FROM docs'); os._exit(7)")
        result = subprocess.run([sys.executable,'-c',code],cwd=Path(__file__).resolve().parents[1],
                                env=dict(os.environ,HANDBOOK_DB=db.DB_PATH),timeout=15)
        self.assertEqual(result.returncode,7)
        db.init_db()
        jobs.control('recover')
        self.assertEqual(jobs.claim()['doc_id'],'x')
        hb.ingest('x')
        self.assertEqual(db.get_document('x')['status'],'indexed')
        self.assertIsNone(jobs.claim())
        with db.connect() as c:
            self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0],'ok')
            self.assertEqual(c.execute("SELECT count(*) FROM chunks_fts").fetchone()[0],1)

    def test_links_and_bulk(self):
        doc=self.add('p','source.pdf')
        result=ParseResult(pages=[Page(1,'text')],chunks=[Chunk(None,None,'',1,1,'проверка','text')])
        jobs.publish(doc,result,'abc')
        old=db.document_chunks('p')[0]
        jobs.publish(doc,result,'abc')
        with patch.object(hb.viewer_cache,'sizes',return_value=[]):
            meta=self.client.get('/api/docs/p/meta',query_string=dict(chunk=old['id'],page=1,fp=hb._fingerprint(old))).json
        self.assertNotEqual(meta['chunk'],old['id'])
        self.assertTrue(meta['found'])
        self.add('q','other.txt')
        hb.ingest('q')
        jobs.control('pause')
        with patch.object(jobs,'kick'):
            self.assertEqual(self.client.post('/api/reparse',json={'ids':['p']}).json['count'],1)
        self.assertEqual([r['doc_id'] for r in self.client.get('/api/jobs').json['jobs']],['p'])

    def test_missing_storage(self):
        source=self.root/'library'
        source.mkdir()
        doc=self.add('n','source.txt')
        db.st_update_doc('n',rel='source.txt')
        cfg=dict(hb.storage.DEFAULTS,configured=True,mode='storage',root=str(source))
        with patch.object(hb.storage,'load',return_value=cfg), patch.object(hb.storage,'state',{}):
            self.assertFalse(hb.storage.sync(lambda key:None))
        self.assertIsNotNone(db.get_document('n'))

    def test_migration(self):
        self.add('a','test.txt')
        with db.connect() as c:
            c.execute("DROP TABLE hb_jobs")
        db.init_db()
        db.init_db()
        self.assertEqual(len(list(self.root.glob('*.bak'))),1)
        self.assertTrue(db.get_document('a'))
        with db.connect() as c:
            c.execute("PRAGMA user_version=888")
        with self.assertRaises(RuntimeError):
            db.init_db()
        self.assertTrue(db.get_document('a'))


if __name__=='__main__':
    unittest.main()

