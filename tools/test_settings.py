"""python tools/test_settings.py — isolated files, no real server bindings except loopback."""
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import settings
import app


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='Проверка Handbook ')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dot = self.root / '.env'
        self.bat = self.root / 'handbook.env.bat'

    def load(self, **env):
        return settings.load(self.root, env)

    def test_defaults(self):
        c = self.load()
        self.assertEqual((c.host, c.port, c.auth), ('127.0.0.1', 5000, False))

    def test_migration(self):
        original = '@echo off\nrem network\nset "HANDBOOK_HOST=0.0.0.0"\nSET HANDBOOK_PASSWORD=abc=def\n'
        self.bat.write_text(original, encoding='utf8')
        c = self.load()
        self.assertEqual((c.auth, c.user, c.password), (True, 'handbook', 'abc=def'))
        self.assertNotIn(c.password, repr(c))
        self.assertEqual(self.bat.read_bytes(), (self.root/'handbook.env.bat.bak').read_bytes())
        self.assertEqual(c, self.load())
        self.dot.write_text('HANDBOOK_PORT=5100\nHANDBOOK_USER=operator\n', encoding='utf8')
        before = self.dot.read_bytes()
        self.assertEqual(self.load().user, 'operator')
        self.assertTrue(self.load().auth)
        self.assertEqual(self.load(HANDBOOK_PORT='5300').port, 5300)
        self.assertEqual(self.dot.read_bytes(), before)
        with self.assertRaises(settings.ConfigError):
            self.load(HANDBOOK_PASSWORD='')

    def test_no_execution(self):
        self.bat.write_text('set HANDBOOK_PASSWORD=%secret%\nstart example.exe')
        with self.assertRaises(settings.ConfigError) as err:
            self.load()
        self.assertNotIn('secret', str(err.exception))
        self.assertFalse(self.dot.exists())

    def test_linux_and_paths(self):
        (self.root/'handbook.env').write_text("export HANDBOOK_NO_BROWSER=yes\nexport HANDBOOK_DB='база данных/test.db'", encoding='utf8')
        env = {}
        self.assertTrue(settings.load(self.root, env).no_browser)
        self.assertEqual(env['HANDBOOK_DB'], str(self.root/'база данных/test.db'))

    def test_validation(self):
        for value in ('0','65536','-1','abc'):
            with self.assertRaises(settings.ConfigError):
                self.load(HANDBOOK_PORT=value)
        for value in ('on','YES','1','true'):
            with self.assertRaises(settings.ConfigError):
                self.load(HANDBOOK_AUTH_ENABLED=value, HANDBOOK_PASSWORD='p')
            self.assertTrue(self.load(HANDBOOK_AUTH_ENABLED=value, HANDBOOK_USER='u', HANDBOOK_PASSWORD='p').auth)
        for value in ('off','No','0','false'):
            self.assertFalse(self.load(HANDBOOK_AUTH_ENABLED=value, HANDBOOK_PASSWORD='p').auth)
        for invalid in [dict(HANDBOOK_USER='u'),dict(HANDBOOK_AUTH_ENABLED=''),dict(HANDBOOK_NO_BROWSER='x'),
                        dict(HANDBOOK_HOST='0.0.0.0'),dict(HANDBOOK_AUTH_ENABLED='yes', HANDBOOK_USER='u')]:
            with self.assertRaises(settings.ConfigError):
                self.load(**invalid)

    def test_four_modes(self):
        client = app.app.test_client()
        for host in ('127.0.0.1','0.0.0.0'):
            for auth in (True, False):
                c = self.load(HANDBOOK_HOST=host, HANDBOOK_AUTH_ENABLED=str(auth),
                              HANDBOOK_ALLOWED_HOSTS='office', HANDBOOK_USER='reader', HANDBOOK_PASSWORD='example')
                url = 'http://office:5000' if c.network else 'http://localhost:5000'
                with patch.multiple(app, CONFIG=c, EXTRA_HOSTS=c.allowed, ACCESS_USER=c.user,
                                    ACCESS_PASSWORD=c.password, _booted=True):
                    for route in ['/', '/api/config']:
                        res = client.get(route, base_url=url)
                        self.assertEqual(res.status_code, 401 if auth else 200)
                        self.assertEqual('WWW-Authenticate' in res.headers, auth)
                        self.assertEqual(client.get(route, base_url=url, auth=('reader','example')).status_code, 200)
                        self.assertEqual(client.get(route, base_url=url, auth=('reader','wrong')).status_code, 401 if auth else 200)
                    self.assertEqual(client.get('/', base_url='http://invalid.example').status_code, 400)
                    self.assertEqual(client.post('/api/setup', headers={'Origin':'https://other.invalid'}).status_code,403)
                    self.assertEqual(client.get('/api/fs/list', auth=('reader','example'),
                                                environ_base={'REMOTE_ADDR':'192.168.1.10'}).status_code,403)

    def test_storage_boundary(self):
        with patch.object(app.storage, 'root', return_value=str(self.root)):
            with self.assertRaises(ValueError):
                app.storage.abs_of('../outside.pdf')
            self.assertEqual(app.storage.abs_of('папка/test.pdf'),str(self.root/'папка/test.pdf'))
            for name in ('..', '../outside', 'one/two', '.hidden'):
                with self.assertRaises(ValueError):
                    app.storage._clean_name(name)

    def test_busy_port_other_cwd(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            sock.listen()
            env = dict(os.environ, HANDBOOK_PORT=str(sock.getsockname()[1]), HANDBOOK_HOST='127.0.0.1',
                       HANDBOOK_NO_BROWSER='1', PYTHONUTF8='1')
            self.dot.write_text('HANDBOOK_PORT=invalid')
            result = subprocess.run([sys.executable,str(ROOT/'app.py')], env=env, cwd=self.root,
                                    capture_output=True, timeout=20)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('свободен'.encode(), result.stderr)


if __name__ == '__main__':
    unittest.main()
