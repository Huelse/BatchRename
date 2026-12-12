import ctypes
import hashlib
import json
import os
import re
import stat
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from itertools import groupby
from pathlib import Path


@contextmanager
def directory(path):
    if not path.startswith('/') or '..' in path.split('/'):
        raise ValueError('无效目录')
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    # An authorized descendant may be reachable through search-only ancestors.
    parts = Path(path).parts
    fd = os.open('/', flags | os.O_PATH)
    try:
        for part in parts[1:-1]:
            child = os.open(part, flags | os.O_PATH, dir_fd=fd)
            os.close(fd)
            fd = child
        target = os.open(parts[-1], flags, dir_fd=fd)
    finally:
        os.close(fd)
    try:
        yield target
    finally:
        os.close(target)


def identity(fd, name):
    s = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
        raise ValueError('不支持链接或特殊文件')
    return [s.st_dev, s.st_ino, s.st_mtime_ns if stat.S_ISREG(s.st_mode) else None]


def rule(options):
    search = options.get('search', '')
    regex = options.get('regex')
    pattern = re.compile(search if regex else re.escape(search),
                         0 if options.get('sensitive') else re.I)
    replacement = options.get('replace', '')
    if len(search) > 1024 or len(replacement.encode()) > 1024:
        raise ValueError('搜索或替换内容过长')
    scope = options.get('scope', 'full')
    case = options.get('case', '')
    convert = {'lower': str.lower, 'upper': str.upper, 'title': str.title,
               'sentence': str.capitalize, '': str}[case]

    def expand(match):
        def group(token):
            key = token[1]
            if key == '$':
                return '$'
            return match.group(0 if key == '&' else int(key)) or ''
        try:
            return re.sub(r'\$(\d{1,2}|[$&])', group, replacement)
        except IndexError:
            raise ValueError('替换文本引用了不存在的捕获组') from None

    def rename(name, folder, index):
        base, ext = (name, '') if folder else os.path.splitext(name)
        if scope == 'ext' and not ext:
            return name
        target = {'full': name, 'base': base, 'ext': ext[1:]}[scope]
        if search:
            target, count = pattern.subn(expand if regex else lambda _: replacement,
                                         target, count=1 if options.get('first') else 0)
            if not count:
                return name
        target = convert(target)
        if scope == 'base':
            target += ext
        elif scope == 'ext':
            target = base + ('.' + target if target else '')
        if options.get('number'):
            root, suffix = (target, '') if folder else os.path.splitext(target)
            target = f'{root} ({index}){suffix}'
        return target
    return rename


def name_valid(path):
    # Linux may expose byte names that cannot be represented by a browser.
    try:
        path.encode()
    except UnicodeEncodeError:
        return False
    return True


def preview(path, options, acl):
    rename = rule(options)
    rows = []
    excluded = set(options.get('excluded', []))
    number = 1

    def scan(parent):
        nonlocal number
        if not acl([parent]).get(parent, {}).get('readable'):
            raise PermissionError
        with directory(parent) as fd:
            names = sorted(os.listdir(fd), key=lambda n: (n.casefold(), n))
            occupied = set(names)
            entries = []
            for name in names:
                mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode) or stat.S_ISREG(mode):
                    entries.append((os.path.join(parent, name), stat.S_ISDIR(mode)))
            rights = acl([parent] + [p for p, _ in entries])
            local, children = [], []
            for full, folder in entries:
                access = rights.get(full, {})
                if not access.get('readable') or not name_valid(full):
                    continue
                if folder and options.get('recursive'):
                    children.append(full)
                if options.get('type') == ('files' if folder else 'folders'):
                    continue
                name = os.path.basename(full)
                selected = full not in excluded
                new = rename(name, folder, number)
                active = selected and new != name
                error = ''
                if active:
                    number += 1
                    if new in ('', '.', '..') or '/' in new or '\0' in new or len(new.encode()) > 255:
                        error = '名称无效或过长'
                    elif not (rights.get(parent, {}).get('writable') and access.get('deletable')):
                        error = '没有重命名权限'
                local.append(dict(path=full, name=name, new=new, folder=folder,
                                  active=active, selected=selected, error=error,
                                  identity=identity(fd, name)))
            targets = Counter(r['new'] for r in local if r['active'])
            moving = {r['name'] for r in local if r['active']}
            stationary = occupied - moving
            for row in local:
                dest = row['new']
                if row['active'] and not row['error']:
                    if targets[dest] > 1 or dest in stationary:
                        row['error'] = '目标名称冲突'
            rows.extend(local)
        for child in children:
            scan(child)

    scan(path)
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    return dict(rows=rows, digest=digest)


# Linux RENAME_NOREPLACE also protects against a target created after preview.
renameat2 = ctypes.CDLL(None, use_errno=True).renameat2


def move(fd, src, dst, expected):
    if identity(fd, src) != expected:
        raise ValueError('文件已变动，请重新预览')
    if renameat2(fd, os.fsencode(src), fd, os.fsencode(dst), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def execute(db, uid, root, rows, acl, undo_id=None, search=None):
    # Children move before their parents. Undo restores parents first.
    if undo_id is None:
        rows = sorted(rows, key=lambda r: (-r['path'].count('/'), os.path.dirname(r['path'])))
        for row in rows:
            row['temporary'] = '.batchrename-' + uuid.uuid4().hex
        stamp = time.time()
        with db:
            cursor = db.execute('INSERT INTO history VALUES(NULL,?,?,?,?,?)',
                                (uid, stamp, root, json.dumps(rows), '执行中'))
            batch = cursor.lastrowid
    else:
        batch = undo_id
        with db:
            db.execute("UPDATE history SET status='撤回中' WHERE id=?", (batch,))
        rows = list(reversed(rows))

    steps = []
    status = '已撤回' if undo_id else '已完成'
    try:
        for parent, group in groupby(rows, key=lambda r: os.path.dirname(r['path'])):
            items = list(group)
            sources = [r['new'] if undo_id else r['name'] for r in items]
            rights = acl([parent] + [os.path.join(parent, n) for n in sources])
            if not all(rights.get(parent, {}).get(k) for k in ('readable', 'writable')):
                raise PermissionError
            with directory(parent) as fd:
                staged = []
                for src, row in zip(sources, items):
                    access = rights.get(os.path.join(parent, src), {})
                    if not (access.get('readable') and access.get('deletable')):
                        raise PermissionError
                    tmp = row['temporary']
                    dest = row['name'] if undo_id else row['new']
                    ident = row['identity']
                    move(fd, src, tmp, ident)
                    steps.append((parent, tmp, src, ident))
                    staged.append((tmp, dest, ident))
                for tmp, dest, ident in staged:
                    move(fd, tmp, dest, ident)
                    steps.append((parent, dest, tmp, ident))
    except Exception:
        status = '已完成' if undo_id else '已回滚'
        for parent, src, dst, ident in reversed(steps):
            try:
                with directory(parent) as fd:
                    move(fd, src, dst, ident)
            except Exception:
                status = '需人工检查'
        if status == '需人工检查':
            raise ValueError('回滚不完整，请检查历史及 .batchrename- 临时文件')
        raise
    finally:
        with db:
            db.execute('UPDATE history SET status=? WHERE id=?', (status, batch))
            if undo_id is None and status == '已完成':
                for kind, value in [('directory', root), ('search', search)]:
                    if value:
                        db.execute('INSERT OR REPLACE INTO recent(uid,kind,value,stamp) VALUES(?,?,?,?)',
                                   (uid, kind, value, stamp))
    return dict(id=batch, count=len(rows))
