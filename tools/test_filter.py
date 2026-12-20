"""Search filter regression tests. Uses a disposable synthetic database only."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intelligence
import searchindex as db


class FilterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = patch.multiple(db, DB_PATH=str(Path(folder.name)/'test.sqlite3'), READ_ONLY=False)
        config.start()
        self.addCleanup(config.stop)
        db.init_db()
        db.seed_folders([('base', None, 'Папка', [], False),
                         ('child', 'base', 'Вложенная', [], False)])
        self.add('a', 'base', 'Первый.pdf', 'КОМ КРАСНЫЙ насос', '02.01.2025', 200)
        self.add('b', 'child', 'Второй.docx', 'ком насос большой красный', '12.01.2025', 100)
        self.add('c', 'child', 'Третий.pdf', 'Комнатный красный насос', '15.01.2025', 300)

    def add(self, key, folder, name, text, date, size, count=1, data=None):
        db.add_document(key, folder, name, name, size, 'test', date_label=date)
        item = SimpleNamespace(text=text, source='text', section='1', parent=None, page=1, page_to=1,
                               title='', data=data, geom=None, kind='grid' if data else 'text')
        db.index_document(key, [], [item]*count)
        with db.connect() as c:
            c.execute("UPDATE docs SET pages=2,status='indexed',uploaded_at='2025-02-01 10:00:00' WHERE id=?", (key,))

    def query(self, q, folder=None, **opts):
        return intelligence.search(q, folder, False, False, False, opts)['results']

    def ids(self, *args, **kwargs):
        return {d['doc_id'] for d in self.query(*args, **kwargs)}

    def test_scope(self):
        self.assertEqual(self.ids('насос', folder='base'), {'a','b','c'})
        self.assertEqual(self.ids('насос', folder='base', scope='current'), {'a'})
        self.assertEqual(self.ids('насос', folder='child', scope='current', format='pdf'), {'c'})
        self.assertEqual(self.ids('насос', onlyIds='a,b', folder='child'), {'b'})
        self.assertEqual(self.ids('насос', excludeIds='c'), {'a', 'b'})

    def test_literal(self):
        self.assertEqual(self.ids('красный насос', exact='1'), {'a','c'})
        self.assertEqual(self.ids('красный насос', exact='1', case='1'), {'c'})
        self.assertEqual(self.ids('КРАСНЫЙ', case='1'), {'a'})
        self.assertEqual(self.ids('ком', exact='1'), {'a','b'})
        self.assertEqual(self.ids('"красный насос" type:pdf', case='1'), {'c'})
        self.assertEqual(self.ids('КРАСНЫЙ насос -большой', case='1'), {'a'})

    def test_dates_and_size(self):
        self.assertEqual(self.ids('насос', since='2025-01-12', until='2025-01-12'), {'b'})
        self.assertEqual(self.ids('насос', since='2025-02-01', dateField='added'), {'a','b','c'})
        self.assertEqual(self.ids('насос', minBytes='200', maxBytes='200'), {'a'})
        self.assertEqual(self.ids('насос', minPages='3'), set())
        for bad in ({'minPages':'3','maxPages':'1'}, {'since':'2025-13-01'}, {'maxBytes':'NaN'}):
            with self.assertRaises(ValueError):
                self.ids('насос', **bad)

    def test_grid(self):
        self.add('d', 'base', 'Книга.xlsx', 'насос | НАСОС', '10.01.2025', 10,
                 data=[[1, 'насос', ''], [2, 'НАСОС', '']])
        self.assertEqual(self.query('НАСОС', case='1', source='table')[0]['address'], 'B1')

    def test_literal_snippet(self):
        self.add('d', 'base', 'Акт.pdf', 'насос ' * 70 + 'НАСОС <x> насос', '01.01.2025', 9)
        snippet = self.query('НАСОС', case='1')[0]['snippet']
        self.assertIn('<mark>НАСОС</mark> &lt;x&gt;', snippet)
        self.assertNotIn('<mark>насос</mark>', snippet)
        self.assertIn('<mark>КРАСНЫЙ насос</mark>', self.query('красный насос', exact='1', onlyIds='a')[0]['snippet'])

    def test_scan_without_chunks(self):
        self.add('d', 'base', 'РЕЛЕ.pdf', '', '01.01.2025', 9, count=0)
        self.assertEqual(self.ids('РЕЛЕ', case='1'), {'d'})
        self.assertFalse(self.ids('реле', case='1'))
        self.assertFalse(self.ids('РЕЛЕ is:edited', case='1'))

    def test_metadata(self):
        db.supersede('a', 'b')
        with db.connect() as c:
            c.execute("UPDATE docs SET ocr_pages=1,valid_until='2000-01-01' WHERE id='b'")
        self.assertEqual(self.ids('насос', edition='old'), {'a'})
        self.assertEqual(self.ids('насос', edition='current'), {'b','c'})
        self.assertEqual(self.ids('насос', source='mixed', term='expired'), {'b'})
        self.assertEqual(self.ids('насос', source='text'), {'c'})
        self.assertFalse(self.ids('насос', status='processing'))

    def test_metadata_before_limit(self):
        self.add('many', 'base', 'Протокол.pdf', 'записи', '12.01.2025', 66, count=135)
        self.add('last', 'child', 'Отчёт.pdf', 'записи о диагностике двигателя', '01.04.2025', 80)
        self.assertEqual(self.ids('записи', since='2025-03-01'), {'last'})
        self.assertEqual(self.ids('записи', exact='1'), {'many','last'})


if __name__ == '__main__':
    unittest.main()
