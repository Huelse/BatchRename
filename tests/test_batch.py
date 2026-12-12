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
from history import BatchStatus, HistoryKind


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

    def test_history_restart(self):
        path = self.root/'history.db'
        db = server.database(path)
        with db:
            db.executemany("""INSERT INTO rename_batch(uid, stamp, root, changes, status)
                              VALUES(1, 0, '/a', '[]', ?)""",
                           [(BatchStatus.APPLYING,), (BatchStatus.UNDOING,), (BatchStatus.COMPLETED,)])
        db.close()
        db = server.database(path)
        self.addCleanup(db.close)
        records = server.dispatch(db, 1, 'history', {}, self.acl)
        self.assertEqual([r['status'] for r in records], ['已完成', '需人工检查', '需人工检查'])
        self.assertEqual([r['canUndo'] for r in records], [True, False, False])
        self.assertEqual([r['needsReview'] for r in records], [False, True, True])

    def test_history_enum_constraints(self):
        (self.root/'a').touch()
        self.apply(search='a', replace='b')
        self.assertEqual(self.db.execute('SELECT status FROM rename_batch').fetchone(), (BatchStatus.COMPLETED,))
        self.assertEqual(self.db.execute('SELECT kind FROM recent_item ORDER BY id').fetchall(),
                         [(HistoryKind.DIRECTORY,), (HistoryKind.SEARCH,)])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute('UPDATE rename_batch SET status=99')
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute('UPDATE recent_item SET kind=?', (HistoryKind.RENAME,))
        with self.assertRaises(ValueError):
            self.call('history', kind='unknown')

    def test_history_search_literals(self):
        (self.root/'Straße_%').touch()
        self.apply(search='Straße_%', replace='新名字')
        for query in ['STRASSE', '_%', '新名字', '已完']:
            self.assertEqual(len(self.call('history', query=query)), 1)
        self.assertEqual(len(self.call('history', kind='search', query='STRASSE')), 1)
        self.assertEqual(self.call('history', query='.batchrename-'), [])
        self.assertEqual(self.call('history', query="' OR 1=1 --"), [])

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

    def test_recent_failure_preserves_undo(self):
        (self.root/'a').touch()
        self.db.execute("""CREATE TRIGGER fail_search BEFORE INSERT ON recent_item
                         WHEN NEW.kind=2 BEGIN SELECT RAISE(ABORT,'failed'); END""")
        with self.assertLogs(level='ERROR'):
            batch = self.apply(search='a', replace='b')
        self.assertTrue((self.root/'b').exists())
        self.assertTrue(self.call('history')[0]['canUndo'])
        self.assertEqual(self.call('history', kind='directory'), [])
        self.call('undo', id=batch)
        self.assertTrue((self.root/'a').exists())

    def test_preview_limits(self):
        name = 'a'*200
        (self.root/name).touch()
        options = dict(search='a', replace='b'*1024)
        for excluded in [[], [str(self.root/name)]]:
            row = self.call('preview', options=dict(options, excluded=excluded))['rows'][0]
            self.assertLessEqual(len(row['new']), 256)
            self.assertEqual(bool(row['error']), not excluded)
        with self.assertRaises(ValueError):
            self.apply(**options)
        with patch.object(engine, 'MAX_PREVIEW_BYTES', 200), self.assertRaisesRegex(ValueError, '预览超过'):
            self.call('preview', options={})
        self.assertTrue((self.root/name).exists())

    def test_invalid_input(self):
        for options in [None, [], {'type': 'dir'}, {'scope': []}, {'case': {}},
                        {'recursive': 1}, {'search': 3}, {'replace': None},
                        {'excluded': [1]}, {'regex': True, 'search': '(' * 1025}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.call('preview', options=options)
        for params in [{'offset': -1}, {'offset': 2**64}, {'query': None}, {'paged': 1}]:
            with self.assertRaises(ValueError):
                self.call('history', **params)
        with self.assertRaises(ValueError):
            self.call('preview', path=None)
        with self.assertRaises(ValueError):
            self.call('apply', options={})

    def test_history_details(self):
        for i in range(101):
            (self.root/f'a{i:03}').touch()
        batch = self.apply(search='a', replace='b')
        record = self.call('history')[0]
        self.assertEqual(record['count'], 101)
        self.assertNotIn('changes', record)
        with self.assertRaises(ValueError):
            self.call('history-detail', uid=2, id=batch)
        first = self.call('history-detail', id=batch)
        self.assertTrue(first['more'])
        self.assertEqual(len(first['changes']), 100)
        self.assertEqual(first['changes'][0], dict(path=str(self.root/'a000'), new='b000'))
        last = self.call('history-detail', id=batch, offset=100)
        self.assertFalse(last['more'])
        self.assertEqual(last['changes'], [dict(path=str(self.root/'a100'), new='b100')])
        self.db.execute('UPDATE rename_batch SET status=?', (BatchStatus.NEEDS_REVIEW,))
        self.assertIn('temporary', self.call('history-detail', id=batch)['changes'][0])

    def test_recursive_acl_batching(self):
        for i in range(100):
            (self.root/f'd{i:02}').mkdir()
        options = dict(recursive=True, type='files', number=True)
        with patch.object(self, 'acl', wraps=self.acl) as acl:
            self.call('preview', options=options)
            self.assertEqual(acl.call_count, 2)
        (self.root/'d00/nested').mkdir()
        for name in ('d00/z', 'd00/nested/x', 'd01/a', 'd02/b'):
            (self.root/name).touch()
        original = self.acl
        def permissions(paths):
            rights = original(paths)
            rights.pop(str(self.root/'d02'), None)
            return rights
        with patch.object(self, 'acl', side_effect=permissions) as acl:
            rows = self.call('preview', options=options)['rows']
            self.assertEqual(acl.call_count, 4)
            self.assertEqual([r['new'] for r in rows], ['z (1)', 'x (2)', 'a (3)'])
            self.assertNotIn(str(self.root/'d02/b'), [p for call in acl.call_args_list for p in call.args[0]])

    def test_execution_rechecks_acl(self):
        (self.root/'a').touch()
        options = dict(search='a', replace='b')
        digest = self.call('preview', options=options)['digest']
        original = self.acl
        def revoked(paths):
            if str(self.root) in paths and str(self.root/'a') in paths:
                return {}
            return original(paths)
        with patch.object(self, 'acl', side_effect=revoked), self.assertRaises(PermissionError):
            self.call('apply', options=options, digest=digest)
        self.assertTrue((self.root/'a').exists())
