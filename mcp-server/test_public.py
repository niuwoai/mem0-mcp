import base64
import json
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from starlette.testclient import TestClient

import providers
import server
from snapshot import snapshot


@pytest.mark.parametrize('fmt',['json','jsonl','md'])
@pytest.mark.parametrize('scopes,count', [(set(),301), ({'work'},300), ({'empty'},0), ({'work','other'},301)])
def test_snapshot(fmt,scopes,count):
    def page(name, *, offset, limit, with_payload, with_vectors):
        assert with_payload and not with_vectors
        start = offset or 0
        end = min(start + limit, 302)
        return [SimpleNamespace(id=i, payload={'data':f'marker-{i}', 'user_id':
                'mem0-mcp:work' if i < 300 else 'mem0-mcp:other' if i == 300 else 'other', 'private':'sentinel'})
                for i in range(start,end)], end if end < 302 else None
    store = SimpleNamespace(collection_name='test', client=SimpleNamespace(scroll=page))
    with snapshot(store, scopes, fmt, server.USER_ID_PREFIX, server.NAMESPACE_PATTERN) as file:
        file.seek(0)
        text = file.read().decode()
        assert 'sentinel' not in text and text.count('marker-') == count
        if fmt == 'json':
            assert len(json.loads(text)['memories']) == count
        if fmt == 'jsonl':
            assert len([json.loads(line) for line in text.splitlines()]) == count


@pytest.fixture
def settings(monkeypatch,tmp_path):
    monkeypatch.setattr(server,'PROVIDER_FILE',tmp_path/'providers.json')
    monkeypatch.setattr(server,'QDRANT_PATH',tmp_path/'qdrant')
    monkeypatch.setenv('MUSERECALL_LOCAL_BASES','http://model.test/v1,http://new.test/v1')
    return {k:dict(provider='compatible',base='http://model.test/v1',key=secrets.token_hex(12),model=k) for k in providers.SLOTS}


def test_never_forward_key(settings):
    old = settings['chat']
    assert providers.resolve(dict(old,key=''),old)['key'] == old['key']
    assert not providers.resolve(dict(old,key='',base='http://new.test/v1'),old,listing=True)['key']
    with pytest.raises(providers.ConfigurationError):
        providers.resolve(dict(old,key='',base='http://new.test/v1'),old)
    with pytest.raises(providers.ConfigurationError):
        providers.resolve(dict(old,base='http://localhost:8765'),old)


def test_management_and_catalog(settings,monkeypatch):
    service = server.MemoryService()
    service.settings = settings
    admin = secrets.token_hex(24)
    monkeypatch.setenv('MUSERECALL_ADMIN_SECRET',admin)
    auth = {'X-Admin':'Basic ' + base64.b64encode(('admin:'+admin).encode()).decode()}
    def fixture(req):
        assert req.url.path == '/v1/models'
        assert req.headers['authorization'] == 'Bearer ' + settings['chat']['key']
        return httpx.Response(200,json={'data':[{'id':'z'},{'id':'a'},{'id':'a'},{}]})
    original = httpx.Client
    with TestClient(server.create_server(service).streamable_http_app(), base_url='http://127.0.0.1:8765') as client:
        path = '/internal/providers'
        assert client.get(path).status_code == 401
        assert settings['chat']['key'] not in client.get(path,headers=auth).text
        monkeypatch.setattr(httpx,'Client',lambda **kwargs:original(transport=httpx.MockTransport(fixture),**kwargs))
        result = client.post(path,headers=auth,json=dict(settings['chat'],key='',action='list',slot='chat'))
        assert result.json() == {'models':['a','z']}
        assert client.get('/internal/export?all=1').status_code == 401
        assert client.get('/internal/export', headers=auth).status_code == 400


def test_configure_and_persist(settings,monkeypatch):
    service = server.MemoryService()
    engine = Mock()
    engine.vector_store.client.count.return_value.count = 1
    monkeypatch.setattr(server,'probe_models',lambda _:3)
    monkeypatch.setattr(server,'build_engine',lambda *args:server.ReadyEngine(engine,3,lambda:None))
    result = service.configure(settings)
    assert 'key' not in result['chat']
    assert server.configured_models() == settings
    assert server.PROVIDER_FILE.stat().st_mode & 0o077 == 0
    with pytest.raises(providers.ConfigurationError,match='embedding_locked'):
        service.configure(dict(settings,embedding=dict(settings['embedding'],model='other')))
    assert server.configured_models() == settings
    monkeypatch.setattr(server,'probe_models',Mock(side_effect=ValueError))
    with pytest.raises(ValueError):
        service.configure(dict(settings,chat=dict(settings['chat'],model='bad')))
    assert server.configured_models() == settings
