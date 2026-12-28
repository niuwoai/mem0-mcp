import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from directory_store import DirectoryMixin

MIGRATIONS = Path(__file__).parent / 'migrations'


@pytest.fixture
def store(tmp_path: Path) -> DirectoryMixin:
    directory = DirectoryMixin()
    directory.path = tmp_path / 'test.sqlite'
    with closing(sqlite3.connect(directory.path)) as db, db:
        for filename in ('001_tokens.up.sql', '002_namespaces.up.sql'):
            db.execute((MIGRATIONS / filename).read_text())
    return directory


def test_migration_preserves_directory(store: DirectoryMixin) -> None:
    store.put_namespace({'id': 'project', 'note': 'saved'})
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute((MIGRATIONS / '002_namespaces.up.sql').read_text())
        db.execute((MIGRATIONS / '002_namespaces.down.sql').read_text())
        assert db.execute('SELECT note FROM archived_namespaces_v2').fetchone() == ('saved',)
        db.execute('ALTER TABLE archived_namespaces_v2 RENAME TO namespaces')
    assert store.namespaces({})[0]['note'] == 'saved'


def test_merge_and_restore(store: DirectoryMixin) -> None:
    assert store.namespaces(None) == []
    stats = {'alpha': {'count': 3, 'updated_at': 15}}
    row, = store.namespaces(stats)
    assert row['updated_at'] == 15 and row['count'] == 3
    stats['alpha'].update(count=4, updated_at=20)
    assert store.namespaces(stats)[0]['updated_at'] == 20
    store.ensure_active('alpha')
    store.ensure_active('beta')
    saved = store.put_namespace({'id': 'alpha', 'display_name': ' 项目 ', 'note': '备注', 'archived': True})
    assert saved['created_at'] == row['created_at']
    assert saved['display_name'] == '项目' and saved['note'] == '备注' and saved['archived'] is True
    assert store.namespaces(stats)[0] == dict(saved, count=4)
    assert [item['count'] for item in store.namespaces(None)] == [None, None]
    assert [item['count'] for item in store.namespaces({})] == [0, 0]
    with pytest.raises(PermissionError):
        store.ensure_active('alpha')
    restored = store.put_namespace({'id': 'alpha', 'archived': False})
    assert restored['note'] == '备注' and restored['archived'] is False
    store.ensure_active('alpha')


@pytest.mark.parametrize('data', [None, {}, {'id': '*'}, {'id': 'foo\n'}, {'id': 1}, {'id': 'a' * 65},
                                  {'id': 'x', 'display_name': '  '}, {'id': 'x', 'note': None},
                                  {'id': 'x', 'archived': 1}, {'id': 'x', 'new_id': 'y'}])
def test_invalid_fields(store: DirectoryMixin, data: dict | None) -> None:
    with pytest.raises(ValueError):
        store.put_namespace(data)
    assert store.namespaces({}) == []


def test_removal_guards(store: DirectoryMixin) -> None:
    store.ensure_active('x')
    with pytest.raises(ValueError):
        store.remove_namespace('x', 'x', {})
    store.put_namespace({'id': 'x', 'archived': True})
    with pytest.raises(ValueError):
        store.remove_namespace('x', 'X', {})
    for stats in (None, [], {'x': {}}, {'x': {'count': False}}, {'x': {'count': 1}}, {'bad id': {'count': 0}}):
        with pytest.raises(ValueError):
            store.remove_namespace('x', 'x', stats)
    assert store.namespaces(None)[0]['archived'] is True


def test_grants_and_tombstone(store: DirectoryMixin) -> None:
    store.put_namespace({'id': 'x', 'archived': True})
    grants = [('all', {'*': ['read']}, None, None), ('both', {'*': ['read'], 'x': 'full'}, None, None),
              ('other', {'xx': 'read'}, None, None), ('expired', {'x': 'read'}, 1, None),
              ('revoked', {'x': 'read'}, None, 1), ('disabled', {'x': 'read'}, None, None)]
    with closing(sqlite3.connect(store.path)) as db, db:
        db.executemany('''INSERT INTO api_tokens (id,name,note,prefix,digest,scopes,default_ns,
                          expires_at,revoked_at,created_at,updated_at) VALUES (?,?, '', '', ?, ?, 'x', ?, ?, 1, 1)''',
                       [(key, key, key.encode(), json.dumps(scopes), expiry, revoked)
                        for key, scopes, expiry, revoked in grants])
    assert store.namespaces({})[0]['tokens'] == ['all', 'both', 'disabled']
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute('CREATE TABLE token_state (id TEXT PRIMARY KEY, disabled INTEGER)')
        db.execute("INSERT INTO token_state VALUES ('disabled', 1)")
    assert store.namespaces({})[0]['tokens'] == ['all', 'both']
    for key in ('both', 'expired', 'disabled'):
        with pytest.raises(ValueError, match='explicit'):
            store.remove_namespace('x', 'x', {})
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute('UPDATE api_tokens SET revoked_at=1 WHERE id=?', (key,))
    assert not store.namespaces({})[0]['has_explicit_grant']
    store.remove_namespace('x', 'x', {})
    assert store.namespaces({'x': {'count': 1, 'updated_at': 50}}) == []
    with pytest.raises(PermissionError):
        store.ensure_active('x')
    with pytest.raises(ValueError):
        store.put_namespace({'id': 'x', 'archived': False})
    with pytest.raises(ValueError):
        store.remove_namespace('x', 'x', {})
