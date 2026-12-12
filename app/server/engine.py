import ctypes
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from itertools import groupby
from pathlib import Path

from history import BatchStatus, remember, set_status, start_batch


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
    return file_identity(os.stat(name, dir_fd=fd, follow_symlinks=False))


def file_identity(s):
    if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
        raise ValueError('不支持链接或特殊文件')
    return [s.st_dev, s.st_ino, s.st_mtime_ns if stat.S_ISREG(s.st_mode) else None]


def validate_options(options):
    if not isinstance(options, dict):
        raise ValueError('重命名选项必须是对象')
    for key in ('regex', 'sensitive', 'first', 'recursive', 'number'):
        if key in options and type(options[key]) is not bool:
            raise ValueError('无效的开关选项')
    if (options.get('scope', 'full') not in ('full', 'base', 'ext')
            or options.get('type', 'both') not in ('both', 'files', 'folders')
            or options.get('case', '') not in ('', 'lower', 'upper', 'title', 'sentence')):
        raise ValueError('无效的重命名范围或大小写选项')
    excluded = options.get('excluded', [])
    if not isinstance(excluded, list) or not all(isinstance(v, str) for v in excluded):
        raise ValueError('无效的排除列表')
    search = options.get('search', '')
    replacement = options.get('replace', '')
    if not isinstance(search, str) or not isinstance(replacement, str):
        raise ValueError('搜索和替换内容必须是文本')
    if len(search) > 1024 or len(replacement.encode()) > 1024:
        raise ValueError('搜索或替换内容过长')
    if not name_valid(search):
        raise ValueError('搜索内容编码无效')


def rule(options):
    validate_options(options)
    search = options.get('search', '')
    replacement = options.get('replace', '')
    regex = options.get('regex')
    try:
        pattern = re.compile(search if regex else re.escape(search),
                             0 if options.get('sensitive') else re.I)
    except (OverflowError, RecursionError) as exc:
        raise ValueError('正则表达式过于复杂') from exc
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


MAX_PREVIEW_BYTES = 16 * 1024 * 1024


def scan_groups(parents, acl):
    # Batch small sibling directories while preserving depth-first numbering.
    pending, paths = [], []
    for parent, access in parents:
        occupied, entries = set(), []
        with directory(parent) as fd, os.scandir(fd) as listing:
            for entry in listing:
                name = entry.name
                occupied.add(name)
                if not name_valid(name):
                    continue
                info = entry.stat(follow_symlinks=False)
                folder = stat.S_ISDIR(info.st_mode)
                if folder or stat.S_ISREG(info.st_mode):
                    full = os.path.join(parent, name)
                    entries.append((name, full, folder, file_identity(info)))
                    paths.append(full)
        if entries:
            entries.sort(key=lambda item: (item[0].casefold(), item[0]))
            pending.append((access, occupied, entries))
        if len(paths) >= 200:
            rights = acl(paths)
            for group in pending:
                yield (*group, rights)
            pending, paths = [], []
    if paths:
        rights = acl(paths)
        for group in pending:
            yield (*group, rights)


def preview(path, options, acl, root_access=None):
    rename = rule(options)
    if root_access is None:
        root_access = acl([path]).get(path, {})
    if not root_access.get('readable'):
        raise PermissionError
    rows = []
    excluded = set(options.get('excluded', []))
    number = 1
    digest = hashlib.sha256()
    size = 128  # JSON envelope and digest

    def scan(parents):
        nonlocal number, size
        for parent_access, occupied, entries, rights in scan_groups(parents, acl):
            local, children = [], []
            for name, full, folder, ident in entries:
                access = rights.get(full, {})
                if not access.get('readable'):
                    continue
                if folder and options.get('recursive'):
                    children.append((full, access))
                if options.get('type') == ('files' if folder else 'folders'):
                    continue
                selected = full not in excluded
                new = rename(name, folder, number)
                active = selected and new != name
                error = ''
                too_long = len(new.encode()) > 255
                if too_long:
                    new = new[:255] + '…'
                if active:
                    number += 1
                    if new in ('', '.', '..') or '/' in new or '\0' in new or too_long:
                        error = '名称无效或过长'
                    elif not (parent_access.get('writable') and access.get('deletable')):
                        error = '没有重命名权限'
                row = dict(path=full, name=name, new=new, folder=folder,
                           active=active, selected=selected, error=error, identity=ident)
                local.append(row)
            targets = Counter(r['new'] for r in local if r['active'])
            moving = {r['name'] for r in local if r['active']}
            stationary = occupied - moving
            for row in local:
                dest = row['new']
                if row['active'] and not row['error']:
                    if targets[dest] > 1 or dest in stationary:
                        row['error'] = '目标名称冲突'
                encoded = json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode()
                size += len(encoded) + 1
                if size > MAX_PREVIEW_BYTES:
                    raise ValueError('预览超过 16 MiB，请缩小目录范围')
                digest.update(encoded)
            rows.extend(local)
            if children:
                scan(children)

    scan([(path, root_access)])
    return dict(rows=rows, digest=digest.hexdigest())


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
        batch = start_batch(db, uid, stamp, root, rows)
    else:
        batch = undo_id
        with db:
            set_status(db, uid, batch, BatchStatus.UNDOING)
        rows = list(reversed(rows))

    steps = []
    status = BatchStatus.UNDONE if undo_id else BatchStatus.COMPLETED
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
        status = BatchStatus.COMPLETED if undo_id else BatchStatus.ROLLED_BACK
        for parent, src, dst, ident in reversed(steps):
            try:
                with directory(parent) as fd:
                    move(fd, src, dst, ident)
            except Exception:
                status = BatchStatus.NEEDS_REVIEW
        if status == BatchStatus.NEEDS_REVIEW:
            raise ValueError('回滚不完整，请检查历史及 .batchrename- 临时文件')
        raise
    finally:
        with db:
            set_status(db, uid, batch, status)
    if undo_id is None:
        try:
            with db:
                remember(db, uid, stamp, root, search)
        except sqlite3.Error:
            logging.exception('批次 %s 已完成，最近使用记录保存失败', batch)
    return dict(id=batch, count=len(rows))
