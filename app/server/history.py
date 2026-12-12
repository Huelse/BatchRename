import json
import sqlite3
from enum import IntEnum


class BatchStatus(IntEnum):
    APPLYING = 1
    COMPLETED = 2
    UNDOING = 3
    UNDONE = 4
    ROLLED_BACK = 5
    NEEDS_REVIEW = 6


class HistoryKind(IntEnum):
    RENAME = 0
    DIRECTORY = 1
    SEARCH = 2


STATUS_LABELS = {
    BatchStatus.APPLYING: '执行中',
    BatchStatus.COMPLETED: '已完成',
    BatchStatus.UNDOING: '撤回中',
    BatchStatus.UNDONE: '已撤回',
    BatchStatus.ROLLED_BACK: '已回滚',
    BatchStatus.NEEDS_REVIEW: '需人工检查',
}


def database(path):
    db = sqlite3.connect(path)
    db.create_function('casefold', 1, str.casefold, deterministic=True)
    db.create_function('status_label', 1, STATUS_LABELS.__getitem__, deterministic=True)
    # Never reuse deleted IDs: another tab may still offer undo or deletion.
    db.executescript(f"""
        CREATE TABLE IF NOT EXISTS rename_batch (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid INTEGER NOT NULL,
            stamp REAL NOT NULL,
            root TEXT NOT NULL,
            changes TEXT NOT NULL CHECK (json_valid(changes)),
            status INTEGER NOT NULL CHECK (status IN {tuple(s.value for s in BatchStatus)})
        );
        CREATE INDEX IF NOT EXISTS batch_by_user ON rename_batch(uid, id DESC);

        CREATE TABLE IF NOT EXISTS recent_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid INTEGER NOT NULL,
            kind INTEGER NOT NULL CHECK (kind IN {tuple(k.value for k in (HistoryKind.DIRECTORY, HistoryKind.SEARCH))}),
            value TEXT NOT NULL,
            stamp REAL NOT NULL,
            UNIQUE (uid, kind, value)
        );
        CREATE INDEX IF NOT EXISTS recent_by_user ON recent_item(uid, kind, id DESC);
    """)
    with db:
        db.execute('UPDATE rename_batch SET status=? WHERE status IN (?, ?)',
                   (BatchStatus.NEEDS_REVIEW, BatchStatus.APPLYING, BatchStatus.UNDOING))
    return db


def history_items(db, uid, kind, query, offset, limit):
    params = dict(uid=uid, kind=kind, query=query.casefold(), limit=limit, offset=offset)
    if kind != HistoryKind.RENAME:
        records = db.execute("""
            SELECT id, value, stamp FROM recent_item
            WHERE uid=:uid AND kind=:kind AND (:query='' OR instr(casefold(value), :query))
            ORDER BY id DESC LIMIT :limit OFFSET :offset
        """, params)
        return [dict(id=i, value=v, stamp=t) for i, v, t in records]

    records = db.execute("""
        SELECT id, stamp, root, json_array_length(changes), status FROM rename_batch
        WHERE uid=:uid AND (
            :query='' OR instr(casefold(root), :query) OR instr(status_label(status), :query)
            OR EXISTS (
                SELECT 1 FROM json_each(rename_batch.changes) AS item
                WHERE instr(casefold(json_extract(item.value, '$.path')), :query)
                   OR instr(casefold(json_extract(item.value, '$.new')), :query)
            )
        )
        ORDER BY id DESC LIMIT :limit OFFSET :offset
    """, params)
    return [dict(id=i, stamp=t, root=root, count=count, status=STATUS_LABELS[status],
                 canUndo=status == BatchStatus.COMPLETED, needsReview=status == BatchStatus.NEEDS_REVIEW)
            for i, t, root, count, status in records]


def history_detail(db, uid, batch, offset, limit=100):
    record = db.execute('SELECT status FROM rename_batch WHERE uid=? AND id=?',
                        (uid, batch)).fetchone()
    if not record:
        raise ValueError('记录不存在')
    entries = db.execute("""
        SELECT json_extract(item.value, '$.path'), json_extract(item.value, '$.new'),
               json_extract(item.value, '$.temporary')
        FROM rename_batch AS b, json_each(b.changes) AS item
        WHERE b.uid=? AND b.id=? LIMIT ? OFFSET ?
    """, (uid, batch, limit + 1, offset)).fetchall()
    changes = []
    for path, new, temporary in entries[:limit]:
        change = dict(path=path, new=new)
        if record[0] == BatchStatus.NEEDS_REVIEW:
            change['temporary'] = temporary
        changes.append(change)
    return dict(changes=changes, more=len(entries) > limit)


def delete_history(db, uid, kind, item_id):
    if type(item_id) is not int:
        raise ValueError('无效的记录')
    with db:
        if kind == HistoryKind.RENAME:
            deleted = db.execute('DELETE FROM rename_batch WHERE uid=? AND id=?', (uid, item_id))
        else:
            deleted = db.execute('DELETE FROM recent_item WHERE uid=? AND kind=? AND id=?', (uid, kind, item_id))
        if not deleted.rowcount:
            raise ValueError('记录不存在')


def get_batch(db, uid, batch):
    if type(batch) is not int or batch <= 0:
        raise ValueError('无效的批次')
    record = db.execute('SELECT root, changes FROM rename_batch WHERE id=? AND uid=? AND status=?',
                        (batch, uid, BatchStatus.COMPLETED)).fetchone()
    if not record:
        raise ValueError('该记录不可撤回')
    return record[0], json.loads(record[1])


def start_batch(db, uid, stamp, root, rows):
    fields = ('path', 'name', 'new', 'identity', 'temporary')
    changes = [{key: row[key] for key in fields} for row in rows]
    payload = json.dumps(changes, ensure_ascii=False, separators=(',', ':'))
    with db:
        return db.execute('INSERT INTO rename_batch(uid, stamp, root, changes, status) VALUES(?,?,?,?,?)',
                          (uid, stamp, root, payload, BatchStatus.APPLYING)).lastrowid


def set_status(db, uid, batch, status):
    db.execute('UPDATE rename_batch SET status=? WHERE uid=? AND id=?', (status, uid, batch))


def remember(db, uid, stamp, root, search):
    items = [(HistoryKind.DIRECTORY, root), (HistoryKind.SEARCH, search)]
    db.executemany('INSERT OR REPLACE INTO recent_item(uid, kind, value, stamp) VALUES(?,?,?,?)',
                   [(uid, kind, value, stamp) for kind, value in items if value])
