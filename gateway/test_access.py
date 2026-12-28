import base64
import http.client
import json
import secrets
import threading
import time
from pathlib import Path

import pytest

import gateway
from access import Store, authorize, PolicyError


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path)


POLICY = {'name': 'test', 'note': 'demo', 'default': 'work', 'scopes': {'work':'read', 'inbox':'append', 'shared':'write', 'owner':'full'}}


def test_lifecycle(store, tmp_path):
    issued = store.create(POLICY)
    secret = issued['secret']
    assert secret not in json.dumps(store.list_tokens())
    assert secret.encode() not in store.path.read_bytes()
    assert Store(tmp_path).authenticate('Bearer ' + secret)['default'] == 'work'
    assert not store.authenticate('Bearer ' + secret + 'x')
    assert store.revoke(issued['id'])
    assert not store.authenticate('Bearer ' + secret)
    assert not store.revoke(issued['id'])


def test_migration_on_isolated_copy(store, tmp_path):
    import shutil
    issued = store.create(POLICY)
    header = 'Bearer ' + issued['secret']
    store.record_use(issued['id'])
    store.set_disabled(issued['id'], True)
    backup = tmp_path / 'snapshot'
    backup.mkdir()
    shutil.copy2(store.path, backup / store.path.name)
    assert Store(backup, 'status').list_tokens() == store.list_tokens()
    for version in reversed(range(store.version)):
        assert Store(backup, 'down').version == version
        assert Store(backup, 'status').version == version
    assert Store(backup, 'down').version == 0
    restored = Store(backup, 'up')
    assert restored.version == store.version
    assert restored.list_tokens() == store.list_tokens()
    assert restored.authenticate(header) is None
    restored.set_disabled(issued['id'], False)
    assert Store(backup).authenticate(header)['id'] == issued['id']
    assert store.authenticate(header) is None


def test_expiry(store, monkeypatch):
    now = int(time.time())
    with pytest.raises(PolicyError):
        store.create(POLICY | {'expires_at': now})
    monkeypatch.setattr(time, 'time', lambda: now - 60)
    expired = store.create(POLICY | {'expires_at': now - 10})
    assert store.authenticate('Bearer ' + expired['secret']) is None


@pytest.mark.parametrize('method,ns,allowed', [
    ('list_memories', None, True), ('add_memory','work',False), ('get_memory','inbox',False),
    ('add_memory','inbox',True), ('get_memory','other',False), ('delete_memory','shared',False),
    ('update_memory','shared',True), ('delete_memory','owner',True), ('export','owner',False),
])
def test_grants(method, ns, allowed):
    args = {'namespace': ns} if ns else {}
    raw = json.dumps({'jsonrpc':'2.0','method':'tools/call','params':{'name':method,'arguments':args}}).encode()
    if not allowed:
        with pytest.raises(PermissionError):
            authorize(raw, POLICY)
    else:
        args = json.loads(authorize(raw, POLICY))['params']['arguments']
        assert args['namespace'] == (ns or 'work')
        if ns == 'inbox':
            assert args['infer'] is False


def test_gateway_owner_and_mcp_separate(store):
    admin = secrets.token_urlsafe(24)
    basic = 'Basic ' + base64.b64encode(('admin:' + admin).encode()).decode()
    with gateway.Gateway(('127.0.0.1', 0), admin, b'test', store=store) as app:
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        def call(path, auth='', method='GET', body=None):
            client = http.client.HTTPConnection(*app.server_address,timeout=3)
            try:
                payload = json.dumps(body) if body is not None else None
                client.request(method,path,payload,{'Authorization':auth, 'Host':'localhost:18765','Content-Type':'application/json'})
                res = client.getresponse()
                return res.status, res.read()
            finally:
                client.close()
        try:
            for path in ['/', '/api/tokens', '/api/mcp-info', '/api/export', '/api/providers']:
                assert call(path)[0] == 401
            assert call('/mcp',basic)[0] == 401
            assert 'api_key' not in json.loads(call('/api/mcp-info',basic)[1])
            status, data = call('/api/tokens', basic, 'POST', POLICY)
            assert status == 201
            issued = json.loads(data)
            auth = 'Bearer ' + issued['secret']
            assert call('/api/providers',auth)[0] == 401
            assert call('/mcp',auth,'POST',{'jsonrpc':'2.0','method':'tools/call','params':{'name':'delete_memory'}})[0] == 403
            assert call('/api/tokens/' + issued['id'],basic,'DELETE')[0] == 204
            assert call('/mcp',auth)[0] == 401
        finally:
            app.shutdown()
            thread.join()
