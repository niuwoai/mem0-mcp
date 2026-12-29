import csv
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import reindex
import transfer

PREFIX = 'testing:'
PATTERN = reindex.PATTERN


class Engine:
    collection_name = 'test'

    def __init__(self) -> None:
        self.vector_store = self.client = self
        self.rows = []
        self.requests = []

    def scroll(self, collection: str, *, offset: int | None, limit: int,
               with_payload: bool, with_vectors: bool) -> tuple:
        assert collection == 'test' and with_payload
        self.requests.append(with_vectors)
        start = offset or 0
        end = start + limit
        return self.rows[start:end], end if end < len(self.rows) else None

    def add(self, text: str, *, user_id: str, infer: bool = False) -> dict:
        assert infer is False
        row = SimpleNamespace(id=len(self.rows), vector=[0.1], payload={
            'user_id': user_id, 'data': text, 'role': 'user', 'private': 'hidden',
            'created_at': '2024-01-01T01:00:00+01:00', 'updated_at': 1704067201})
        self.rows.append(row)
        return {'results': [{'id': row.id}]}


def export(engine: Engine, fmt: str, fields: tuple = (), groups: tuple = ()) -> bytes:
    with transfer.generate(engine, set(groups), fmt, set(fields), {'empty': '../x', 'a': '显示名'}, PREFIX, PATTERN) as f:
        assert f.tell() > 0
        f.seek(0)
        return f.read()


def test_formats_and_paging() -> None:
    engine = Engine()
    for owner in ('other', PREFIX + '../bad', PREFIX + 'b'):
        engine.add('other', user_id=owner)
    for i in range(300):
        engine.add(str(i), user_id=PREFIX + 'a')
    data = json.loads(export(engine, 'json'))
    assert data['format_version'] == 2 and type(data['exported_at']) is int
    a, b, empty = data['groups']
    assert a['display_name'] == '显示名' and a['count'] == 300 and b['count'] == 1
    assert empty['memories'] == [] and a['memories'][-1] == {'namespace': 'a', 'memory': '299'}
    assert engine.requests == [False, False]
    lines = export(engine, 'jsonl', transfer.FIELDS, ('a',)).splitlines()
    assert len(lines) == 300 and engine.requests[-2:] == [True, True]
    assert json.loads(lines[0]) == {'namespace': 'a', 'memory': '0', 'id': '3', 'created_at': 1704067200,
                                    'updated_at': 1704067201, 'metadata': {'role': 'user'}, 'vector': [0.1]}
    assert json.loads(export(engine, 'json', groups=('new',)))['groups'][0]['count'] == 0
    with pytest.raises(ValueError):
        export(engine, 'json', ('private',))
    with pytest.raises(ValueError):
        export(engine, 'json', groups=('../bad',))


def test_zip_md_csv() -> None:
    engine = Engine()
    texts = [' =1', '\t@sum', '+1', '-4', '＝1', 'a,"b\n<script>']
    for text in texts:
        engine.add(text, user_id=PREFIX + 'a')
    engine.rows[1].payload['created_at'] = 0
    rows = list(csv.DictReader(io.StringIO(export(engine, 'csv').decode())))
    assert all(row['memory'].startswith("'") for row in rows[:-1]) and rows[-1]['memory'] == texts[-1]
    md = export(engine, 'md').decode()
    assert md.count('### 2024-01-01') == 1 and '### 1970-01-01' in md and '\n    <script>' in md
    with zipfile.ZipFile(io.BytesIO(export(engine, 'zip'))) as archive:
        assert len(archive.namelist()) == 5 and not any('..' in path for path in archive.namelist())
        for info in json.loads(archive.read('manifest.json'))['groups']:
            data, markdown = info['files']
            assert len(json.loads(archive.read(data))['memories']) == info['count']
            assert archive.read(markdown).startswith(b'## ')


def test_import(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Engine()
    batch = [{'namespace': ns, 'memory': 'text', 'id': 'same'} for ns in ('a', 'b', 'a')]
    for invalid in ({'memory': ' '}, {'namespace': '../'}, {'memory': 'x' * 8001}, {'id': 1}, {'user_id': 'a'}):
        with pytest.raises(ValueError):
            transfer.ingest(engine, batch + [batch[0] | invalid], False, PREFIX, PATTERN)
    counts = {'accepted': 2, 'skipped': 1}
    assert transfer.ingest(engine, batch, True, PREFIX, PATTERN) == counts
    assert not engine.rows
    delays = []
    monkeypatch.setattr(transfer.time, 'sleep', delays.append)
    original = engine.add

    def fail(text: str, *, user_id: str, infer: bool) -> dict:
        if user_id.endswith('b'):
            raise IOError('private')
        return original(text, user_id=user_id, infer=infer)

    monkeypatch.setattr(engine, 'add', fail)
    with pytest.raises(transfer.ImportFailure) as exc:
        transfer.ingest(engine, batch, False, PREFIX, PATTERN)
    assert exc.value.index == 1 and delays
    monkeypatch.setattr(engine, 'add', original)
    assert transfer.ingest(engine, batch, False, PREFIX, PATTERN) == {'accepted': 1, 'skipped': 2}
    assert transfer.ingest(engine, batch, False, PREFIX, PATTERN) == {'accepted': 0, 'skipped': 3}
    assert len(engine.rows) == 2


def test_local_qdrant() -> None:
    from qdrant_client import QdrantClient, models

    client = QdrantClient(':memory:')
    try:
        client.create_collection('test', vectors_config=models.VectorParams(size=2, distance=models.Distance.DOT))
        client.upsert('test', [models.PointStruct(id=i, vector=[1., 0.], payload={
            'user_id': PREFIX + 'a', 'data': str(i)}) for i in range(257)])
        store = SimpleNamespace(client=client, collection_name='test')
        with transfer.generate(store, set(), 'jsonl', {'vector'}, {}, PREFIX, PATTERN) as stream:
            stream.seek(0)
            rows = [json.loads(line) for line in stream]
        assert len(rows) == 257 and rows[-1]['vector'] == [1., 0.]
        stats = transfer.ingest(SimpleNamespace(vector_store=store), [{'namespace': 'a', 'memory': '256'}],
                                True, PREFIX, PATTERN)
        assert stats == {'accepted': 0, 'skipped': 1}
    finally:
        client.close()


def test_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reindex, 'MAX_BATCH', 1)
    source, state = tmp_path / 'input', tmp_path / 'checkpoint'
    records = [{'namespace': 'a', 'memory': text} for text in ('x', 'x', 'y')]
    source.write_text(''.join(json.dumps(record) + '\n' for record in records))
    target = [records[0]]
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == 'GET':
            assert request.url.path == '/api/export' and request.url.params['all'] == '1'
            return httpx.Response(200, headers={'Content-Type': 'application/x-ndjson'},
                                  text=''.join(json.dumps(item) + '\n' for item in target))
        assert request.url.path == '/api/import'
        body = json.loads(request.content)
        item = body['records'][0]
        exists = item in target
        if not body['preview']:
            calls.append(item['memory'])
            if not exists:
                target.append(item)
                if len(target) == 2:
                    return httpx.Response(503)
        return httpx.Response(200, json={'accepted': int(not exists), 'skipped': int(exists)})

    with httpx.Client(base_url='https://example.invalid', transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError, match='isolated'):
            reindex.migrate(client, source, state)
        assert not calls
        target.clear()
        with pytest.raises(httpx.HTTPStatusError):
            reindex.migrate(client, source, state)
        assert json.loads(state.read_bytes())['done'] == 1
        assert reindex.migrate(client, source, state)['verified'] == 2
        assert calls == ['x', 'y', 'y'] and len(target) == 2
        target[0]['memory'] = 'different'
        with pytest.raises(ValueError, match='Unexpected'):
            reindex.migrate(client, source, state)
        target.clear()
        with pytest.raises(ValueError, match='Missing'):
            reindex.migrate(client, source, state)
        source.write_text('')
        with pytest.raises(ValueError, match='checkpoint'):
            reindex.migrate(client, source, state)
