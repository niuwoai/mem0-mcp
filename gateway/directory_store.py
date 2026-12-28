"""Persist namespace metadata independently of engine availability."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

_NAMESPACE = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}')
_MAX_NAME = 80
_MAX_NOTE = 500
_MAX_TIMESTAMP = 253402300799
_FIELDS = {'id', 'display_name', 'note', 'archived'}
_SELECT = '''SELECT id, display_name, note, archived, created_at, updated_at
             FROM namespaces WHERE deleted_at IS NULL'''
_REGISTER = '''INSERT INTO namespaces (id, display_name, note, created_at, updated_at)
               VALUES (?, ?, '', ?, ?) ON CONFLICT(id) DO NOTHING'''


def _name(value: object) -> str:
    if not isinstance(value, str) or not _NAMESPACE.fullmatch(value):
        raise ValueError('Invalid namespace id')
    return value


def _validate(stats: dict | None) -> None:
    if stats is None:
        return
    if not isinstance(stats, dict):
        raise ValueError('Invalid namespace inventory')
    for name, entry in stats.items():
        _name(name)
        if not isinstance(entry, dict) or type(entry.get('count')) is not int or entry['count'] < 0:
            raise ValueError('Invalid namespace count')
        stamp = entry.get('updated_at')
        if stamp is not None and (type(stamp) is not int or not 0 <= stamp <= _MAX_TIMESTAMP):
            raise ValueError('Invalid namespace timestamp')


def _decorate(db: sqlite3.Connection, rows: list[sqlite3.Row], stats: dict | None) -> list[dict]:
    items = {}
    for row in rows:
        name = row['id']
        count = None if stats is None else stats.get(name, {}).get('count', 0)
        items[name] = dict(row, archived=bool(row['archived']), count=count, tokens=[], has_explicit_grant=False)
    for grant in db.execute('''SELECT DISTINCT scope.key FROM api_tokens t, json_each(t.scopes) scope
                               WHERE t.revoked_at IS NULL AND scope.key != '*' '''):
        if grant[0] in items:
            items[grant[0]]['has_explicit_grant'] = True
    has_state = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='token_state'").fetchone()
    sql = '''SELECT t.name, t.scopes FROM api_tokens t WHERE t.revoked_at IS NULL
             AND (t.expires_at IS NULL OR t.expires_at > ?)'''
    if has_state:
        sql += ' AND NOT EXISTS (SELECT 1 FROM token_state s WHERE s.id=t.id AND s.disabled=1)'
    for label, raw in db.execute(sql + ' ORDER BY t.name, t.id', (int(time.time()),)):
        scopes = json.loads(raw)
        for name in items if '*' in scopes else items.keys() & scopes.keys():
            items[name]['tokens'].append(label)
    return list(items.values())


class DirectoryMixin:
    path: Path

    def namespaces(self, stats: dict | None) -> list[dict]:
        """Only a completed inventory can establish a zero count."""
        _validate(stats)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE' if stats else 'BEGIN')
            if stats:
                now = int(time.time())
                db.executemany(_REGISTER, ((name, name, now, now if item.get('updated_at') is None
                                            else item['updated_at']) for name, item in stats.items()))
                db.executemany('''UPDATE namespaces SET updated_at=?
                                  WHERE id=? AND deleted_at IS NULL AND updated_at < ?''',
                               ((item['updated_at'], name, item['updated_at']) for name, item in stats.items()
                                if item.get('updated_at') is not None))
            rows = db.execute(_SELECT + ' ORDER BY id').fetchall()
            return _decorate(db, rows, stats)

    def put_namespace(self, data: dict) -> dict:
        if not isinstance(data, dict) or data.keys() - _FIELDS:
            raise ValueError('Invalid namespace fields')
        name = _name(data.get('id'))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT display_name, note, archived, deleted_at FROM namespaces WHERE id=?',
                             (name,)).fetchone()
            if old and old['deleted_at'] is not None:
                raise ValueError('Deleted namespace id is reserved')
            label = data.get('display_name', old['display_name'] if old else name)
            note = data.get('note', old['note'] if old else '')
            archived = data.get('archived', bool(old and old['archived']))
            if not isinstance(label, str) or not label.strip() or len(label) > _MAX_NAME:
                raise ValueError('Invalid namespace display name')
            if not isinstance(note, str) or len(note) > _MAX_NOTE or type(archived) is not bool:
                raise ValueError('Invalid namespace note or archive state')
            now = int(time.time())
            db.execute('''INSERT INTO namespaces (id, display_name, note, archived, created_at, updated_at)
                          VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET
                          display_name=excluded.display_name, note=excluded.note,
                          archived=excluded.archived, updated_at=excluded.updated_at''',
                       (name, label.strip(), note, archived, now, now))
            return _decorate(db, db.execute(_SELECT + ' AND id=?', (name,)).fetchall(), None)[0]

    def remove_namespace(self, name: str, confirmation: str, stats: dict | None) -> None:
        _name(name)
        if confirmation != name:
            raise ValueError('Namespace confirmation mismatch')
        _validate(stats)
        if stats is None or stats.get(name, {}).get('count', 0) != 0:
            raise ValueError('Namespace must be verified empty')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            # Expired or disabled grants can be renewed. Wildcards are blocked by the tombstone.
            if db.execute('''SELECT 1 FROM api_tokens t, json_each(t.scopes) scope
                             WHERE t.revoked_at IS NULL AND scope.key=? LIMIT 1''', (name,)).fetchone():
                raise ValueError('Revoke explicit namespace grants before removal')
            now = int(time.time())
            if not db.execute('''UPDATE namespaces SET deleted_at=?, updated_at=?
                                 WHERE id=? AND archived=1 AND deleted_at IS NULL''', (now, now, name)).rowcount:
                raise ValueError('Namespace must exist and be archived')

    def ensure_active(self, name: str) -> None:
        _name(name)
        with closing(sqlite3.connect(self.path)) as db, db:
            now = int(time.time())
            db.execute(_REGISTER, (name, name, now, now))
            if not db.execute('''SELECT 1 FROM namespaces
                                 WHERE id=? AND archived=0 AND deleted_at IS NULL''', (name,)).fetchone():
                raise PermissionError('Namespace unavailable')
