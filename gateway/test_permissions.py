import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from access import PolicyError, Store, authorize, can_export


POLICY = {'name': 'example', 'default': 'work', 'scopes': {'*': ['export', 'add'], 'work': 'search'}}
TOOLS = {'read': 'get_memory', 'list': 'list_memories', 'search': 'search_memories',
         'add': 'add_memory', 'update': 'update_memory', 'delete': 'delete_memory'}


def call(policy: dict, tool: str, **args: object) -> dict:
    body = {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': tool, 'arguments': args}}
    return json.loads(authorize(json.dumps(body).encode(), policy))['params']['arguments']


@pytest.mark.parametrize('grant,allowed', [
    ('search', {'search'}), ('read', {'read', 'search', 'list'}), ('append', {'add'}),
    ('write', set(TOOLS) - {'delete'}), ('full', set(TOOLS)),
    (['read', 'delete', 'export'], {'read', 'delete', 'export'}),
    *[([op], {op}) for op in [*TOOLS, 'export']],
])
def test_scope_matrix(grant: str | list[str], allowed: set[str]) -> None:
    policy = POLICY | {'scopes': {'work': grant}}
    assert can_export(policy, 'work') == ('export' in allowed)
    assert not can_export(policy, 'other')
    for op, tool in TOOLS.items():
        if op in allowed:
            assert call(policy, tool)['namespace'] == 'work'
        else:
            with pytest.raises(PermissionError):
                call(policy, tool)
    for tool in ('export', 'export_memories', 'delete_all_memories', 'create_token'):
        with pytest.raises(PermissionError):
            call(policy, tool)


def test_wildcard_and_override() -> None:
    assert can_export(POLICY, 'future')
    assert not can_export(POLICY, 'work')
    assert call(POLICY, 'search_memories')['namespace'] == 'work'
    assert call(POLICY, 'add_memory', namespace='future')['infer'] is False
    with pytest.raises(PermissionError):
        call(POLICY, 'add_memory')
    for ns in ('*', '', ' bad', '../x', None, ['work'], 1):
        assert not can_export(POLICY, ns)
        with pytest.raises(PermissionError):
            call(POLICY, 'add_memory', namespace=ns)
    with pytest.raises(PolicyError):
        authorize(b'[{"jsonrpc":"2.0","method":"ping"}]', POLICY)


def test_inference_requires_full_role() -> None:
    for grant in ('append', 'write', [*TOOLS, 'export']):
        policy = POLICY | {'scopes': {'work': grant}}
        assert call(policy, 'add_memory')['infer'] is False
        for value in (True, None, 0, 'false'):
            with pytest.raises(PermissionError):
                call(policy, 'add_memory', infer=value)
    assert call(POLICY | {'scopes': {'work': 'full'}}, 'add_memory', infer=True)['infer'] is True


@pytest.mark.parametrize('changes', [
    {'default': '*'}, {'default': 'bad name'}, {'scopes': {'other': 'read'}},
    {'expires_at': True}, {'expires_at': 1}, {'expires_at': 253402300800},
    *[{'scopes': {'work': grant}} for grant in ('export', [], ['add', 'add'], ['full'], [['read']], None)],
])
def test_invalid_policy(tmp_path: Path, changes: dict) -> None:
    store = Store(tmp_path)
    issued = store.create(POLICY)
    with pytest.raises(PolicyError):
        store.edit(issued['id'], POLICY | changes)
    with pytest.raises(PolicyError):
        store.create(POLICY | changes)
    assert store.list_tokens()[0]['scopes'] == POLICY['scopes']


def test_replace_rotate_and_disable(tmp_path: Path) -> None:
    store = Store(tmp_path)
    issued = store.create(POLICY)
    ident = issued['id']
    old = 'Bearer ' + issued['secret']
    initial = store.list_tokens()[0]
    assert initial['calls'] == 0 and initial['last_used_at'] is None and initial['disabled'] is False
    store.record_use(ident)
    store.set_disabled(ident, True)
    assert not store.authenticate(old)
    with pytest.raises(PolicyError):
        store.record_use(ident)
    new = store.rotate(ident)
    assert new['id'] == ident
    header = 'Bearer ' + new['secret']
    assert not store.authenticate(header)
    expires = int(time.time()) + 86400
    store.edit(ident, dict(name='edited', note='updated', default='new', scopes={'*': ['read']}, expires_at=expires))
    store.set_disabled(ident, False)
    assert not store.authenticate(old)
    assert Store(tmp_path).authenticate(header) == {'id': ident, 'default': 'new', 'scopes': {'*': ['read']}}
    row = store.list_tokens()[0]
    assert (row['name'], row['note'], row['expires_at']) == ('edited', 'updated', expires)
    assert row['calls'] == 1 and isinstance(row['last_used_at'], int)
    assert 'digest' not in row and new['secret'] not in json.dumps(row)
    assert new['secret'].encode() not in store.path.read_bytes()
    store.edit(ident, POLICY)
    assert store.list_tokens()[0]['expires_at'] is None
    assert store.revoke(ident)
    for key in (ident, 'missing'):
        for method, args in ((store.edit, (POLICY,)), (store.rotate, ()), (store.set_disabled, (False,)),
                             (store.record_use, ())):
            with pytest.raises(PolicyError):
                method(key, *args)
    assert not store.authenticate(header)


def test_concurrent_usage(tmp_path: Path) -> None:
    with ThreadPoolExecutor(max_workers=4) as pool:
        stores = list(pool.map(Store, [tmp_path] * 4))
        ident = stores[0].create(POLICY)['id']
        list(pool.map(lambda store: store.record_use(ident), stores * 5))
    assert stores[0].list_tokens()[0]['calls'] == 20


def test_upgrade_legacy_token(tmp_path: Path) -> None:
    legacy = Store(tmp_path, 'status')
    migration = Path(__file__).parent / 'migrations' / '001_tokens.up.sql'
    with sqlite3.connect(legacy.path) as db:
        db.execute(migration.read_text(encoding='utf-8'))
        db.execute('PRAGMA user_version=1')
    db.close()
    issued = legacy.create(POLICY | {'scopes': {'work': 'full'}})
    upgraded = Store(tmp_path)
    header = 'Bearer ' + issued['secret']
    policy = upgraded.authenticate(header)
    assert policy and not can_export(policy, 'work')
    assert upgraded.list_tokens()[0]['calls'] == 0
    upgraded.record_use(issued['id'])
    assert upgraded.list_tokens()[0]['calls'] == 1
    upgraded.set_disabled(issued['id'], True)
    assert not Store(tmp_path).authenticate(header)


def test_failed_upgrade_is_atomic(tmp_path: Path) -> None:
    store = Store(tmp_path, 'status')
    with sqlite3.connect(store.path) as db:
        db.execute('CREATE TABLE archived_token_state_v3 (id TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE token_state (id TEXT PRIMARY KEY)')
    db.close()
    with pytest.raises(RuntimeError, match='003_token_state.up.sql'):
        Store(tmp_path)
    assert Store(tmp_path, 'status').version == 0
