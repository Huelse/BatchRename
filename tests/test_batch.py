import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app/server'))
import engine
import server


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = server.database(':memory:')
        self.addCleanup(self.db.close)
        env = patch.dict(os.environ, TRIM_DATA_ACCESSIBLE_PATHS=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        api = patch.object(server, 'trim_api', return_value={'paths': []})
        self.api = api.start()
        self.addCleanup(api.stop)
        self.denied = set()

    def acl(self, paths):
        return {p: dict(readable=True, writable=True, deletable=p not in self.denied)
                for p in paths}

    def call(self, action, uid=1, **kwargs):
        return server.dispatch(self.db, uid, action, {'path': str(self.root), **kwargs}, self.acl)

    def apply(self, **options):
        result = self.call('preview', options=options)
        return self.call('apply', options=options, digest=result['digest'])['id']

    def test_rules(self):
        rename = engine.rule(dict(regex=True, search='(a)(b)', replace='$2-$1-$$', scope='base'))
        self.assertEqual(rename('AB.ab', False, 1), 'B-A-$.ab')
        rename = engine.rule(dict(scope='ext', case='lower', number=True))
        self.assertEqual(rename('A.JPG', False, 3), 'A (3).jpg')
        self.assertEqual(rename('.bashrc', False, 3), '.bashrc')
        rename = engine.rule(dict(search='a', replace='$1', first=True, sensitive=True))
        self.assertEqual(rename('Aaa', False, 1), 'A$1a')

    def test_nested_undo_and_privacy(self):
        (self.root/'old').mkdir()
        (self.root/'old/old.txt').write_text('ok')
        batch = self.apply(search='old', replace='new', recursive=True)
        self.assertEqual((self.root/'new/new.txt').read_text(), 'ok')
        self.assertEqual(self.call('history', uid=2), [])
        with self.assertRaises(ValueError):
            self.call('undo', uid=2, id=batch)
        self.call('undo', id=batch)
        self.assertEqual((self.root/'old/old.txt').read_text(), 'ok')
        self.assertEqual(self.call('history')[0]['status'], '已撤回')

    def test_cycle(self):
        for name in ['ab', 'ba']:
            (self.root/name).write_text(name)
        batch = self.apply(regex=True, search='(.)(.)', replace='$2$1')
        self.assertEqual((self.root/'ab').read_text(), 'ba')
        self.call('undo', id=batch)
        self.assertEqual((self.root/'ab').read_text(), 'ab')

    def test_collision_and_exclusion(self):
        for name in ['a1', 'a2']:
            (self.root/name).touch()
        options = dict(search='[12]', regex=True)
        with self.assertRaises(ValueError):
            self.apply(**options)
        self.apply(**options, excluded=[str(self.root/'a2')])
        self.assertTrue((self.root/'a').exists())
        with self.assertRaises(ValueError):
            self.apply(**options)

    def test_stale_preview(self):
        (self.root/'a').touch()
        options = dict(search='a', replace='b')
        digest = self.call('preview', options=options)['digest']
        (self.root/'a').write_text('changed')
        with self.assertRaises(ValueError):
            self.call('apply', options=options, digest=digest)
        self.denied.add(str(self.root/'a'))
        with self.assertRaises(ValueError):
            self.apply(**options)

    def test_undo_no_overwrite(self):
        (self.root/'a').write_text('one')
        batch = self.apply(search='a', replace='b')
        (self.root/'a').write_text('two')
        with self.assertRaises(FileExistsError):
            self.call('undo', id=batch)
        self.assertEqual((self.root/'a').read_text(), 'two')
        self.assertEqual((self.root/'b').read_text(), 'one')

    def test_boundary(self):
        (self.root/'link').symlink_to('/tmp')
        self.assertEqual(self.call('folders'), [])
        with self.assertRaises(OSError):
            self.call('folders', path=str(self.root/'link'))
        for path in [str(self.root)+'x', str(self.root)+'/../', '/']:
            with self.assertRaises(PermissionError):
                self.call('folders', path=path)
        (self.root/'a').touch()
        with self.assertRaises(ValueError):
            self.apply(search='a', replace='../outside')

    def test_rollback(self):
        for name in ['a1', 'a2']:
            (self.root/name).touch()
        original = engine.move

        def fail(fd, src, dst, ident):
            if dst == 'b2':
                raise OSError
            original(fd, src, dst, ident)

        with patch.object(engine, 'move', fail), self.assertRaises(OSError):
            self.apply(search='a', replace='b')
        self.assertEqual(sorted(os.listdir(self.root)), ['a1', 'a2'])
        self.assertEqual(self.call('history')[0]['status'], '已回滚')

    @patch.dict(os.environ, TRIM_DATA_ACCESSIBLE_PATHS='')
    def test_personal_grant_and_revocation(self):
        (self.root/'a').touch()
        self.api.return_value = {'paths': [str(self.root)]}
        options = dict(search='a', replace='b')
        digest = self.call('preview', options=options)['digest']
        self.api.assert_called_once_with('trim.file.getUserAccessibleFolders', uid=1)
        self.api.return_value = {'paths': []}
        with self.assertRaises(PermissionError):
            self.call('apply', options=options, digest=digest)
        self.api.return_value = [str(self.root)]
        batch = self.apply(**options)
        self.api.return_value = {'paths': ['/', str(self.root) + '-other']}
        with self.assertRaises(PermissionError):
            self.call('undo', id=batch)
        self.assertTrue((self.root/'b').exists())

    def test_picker_fallback(self):
        self.api.side_effect = PermissionError
        self.assertEqual(self.call('roots'), [str(self.root)])
        with self.assertRaises(PermissionError):
            self.call('preview', path='/outside', options={})
