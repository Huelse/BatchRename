import os
import sqlite3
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

    def test_history_migration(self):
        path = self.root/'legacy.db'
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE history(id INTEGER PRIMARY KEY, uid INTEGER, stamp REAL, root TEXT, changes TEXT, status TEXT)')
        db.executemany("INSERT INTO history VALUES(NULL,1,?,?,'[]',?)",
                       [(1, '/a', '已完成'), (2, '/b', '已撤回'), (3, '/a', '已完成'), (4, '/c', '执行中')])
        db.commit()
        db.close()
        db = server.database(path)
        self.assertEqual(db.execute('SELECT value FROM recent ORDER BY id DESC').fetchall(), [('/a',), ('/b',)])
        self.assertEqual(db.execute('SELECT status FROM history WHERE id=4').fetchone()[0], '需人工检查')
        with db:
            db.execute('DELETE FROM recent')
        db.close()
        db = server.database(path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute('SELECT * FROM recent').fetchall(), [])

    def test_history_delete_and_reuse(self):
        (self.root/'old.txt').touch()
        batch = self.apply(search='old', replace='新')
        for query in ['OLD', '新', '已完成']:
            self.assertEqual(self.call('history', query=query)[0]['id'], batch)
        for kind in ['rename', 'directory', 'search']:
            item = self.call('history', kind=kind)[0]
            self.assertEqual(self.call('history', uid=2, kind=kind), [])
            with self.assertRaises(ValueError):
                self.call('delete-history', uid=2, kind=kind, id=item['id'])
            self.call('delete-history', kind=kind, id=item['id'])
            self.assertEqual(self.call('history', kind=kind), [])
        self.assertTrue((self.root/'新.txt').exists())
        self.assertGreater(self.apply(search='新', replace='old'), batch)
        with self.assertRaises(ValueError):
            self.call('undo', id=batch)
        self.apply(search='old', replace='新')
        self.apply(search='新', replace='old')
        self.assertEqual([r['value'] for r in self.call('history', kind='search')], ['新', 'old'])
        self.assertEqual(len(self.call('history', kind='directory')), 1)
        self.assertEqual(self.call('history', kind='search', query='OL')[0]['value'], 'old')
        self.apply(case='upper')
        self.assertEqual(len(self.call('history', kind='search')), 2)

    def test_history_pages(self):
        (self.root/'a.txt').touch()
        for i in range(21):
            self.apply(search='a', replace='aa', first=True)
        for query in ['', '.TXT']:
            first = self.call('history', query=query, paged=True)
            self.assertEqual(len(first['records']), 20)
            self.assertTrue(first['more'])
            second = self.call('history', query=query, paged=True, offset=20)
            self.assertEqual([r['id'] for r in second['records']], [1])
            self.assertFalse(second['more'])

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

    @patch.dict(os.environ, TRIM_DATA_ACCESSIBLE_PATHS='')
    def test_picker_through_search_only_ancestors(self):
        parent = self.root / 'vol4/1000/Temp'
        target = parent / '115'
        target.mkdir(parents=True)
        (target / 'a.txt').write_text('content')
        self.api.return_value = {'paths': [str(target)]}
        parent.chmod(0o111)
        self.addCleanup(parent.chmod, 0o700)
        options = dict(search='a', replace='b')
        result = self.call('preview', path=str(target), options=options)
        self.assertEqual([row['name'] for row in result['rows']], ['a.txt'])
        batch = self.call('apply', path=str(target), options=options, digest=result['digest'])
        self.assertTrue((target / 'b.txt').exists())
        self.call('undo', id=batch['id'])
        self.assertEqual((target / 'a.txt').read_text(), 'content')
        with self.assertRaises(PermissionError):
            self.call('preview', path=str(parent), options={})

    def test_intermediate_symlink_is_rejected(self):
        (self.root / 'actual/child').mkdir(parents=True)
        (self.root / 'link').symlink_to(self.root / 'actual')
        with self.assertRaises(NotADirectoryError):
            self.call('preview', path=str(self.root / 'link/child'), options={})

    def test_acl_response_shapes(self):
        path = str(self.root)
        entries = [{'path': path + '/', 'readable': False}]
        for response in (entries, {'result': entries}):
            self.api.return_value = response
            self.assertFalse(server.check_acl(1, [path])[path]['readable'])
        self.api.return_value = {}
        with self.assertRaises(PermissionError):
            server.check_acl(1, [path])
