from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qdrant_client import QdrantClient, models

from inventory import scan

PREFIX = 'mem0-mcp:'
PATTERN = r'^[a-z0-9][a-z0-9._-]{0,63}$'


def test_in_memory_inventory() -> None:
    client = QdrantClient(':memory:')
    try:
        client.create_collection('test', vectors_config=models.VectorParams(size=1, distance=models.Distance.DOT))
        store = SimpleNamespace(collection_name='test', client=client)
        assert scan(store, PREFIX, PATTERN) == {}
        client.upsert('test', points=[models.PointStruct(
            id=index, vector=[1.0], payload={'user_id': PREFIX + 'local', 'created_at': index})
            for index in range(513)])
        assert scan(store, PREFIX, PATTERN) == {'local': {'count': 513, 'updated_at': 512}}
    finally:
        client.close()

def point(owner: object, **fields: object) -> SimpleNamespace:
    return SimpleNamespace(payload=dict(fields, user_id=owner))


def test_scan_pages_and_ownership() -> None:
    first = [point(PREFIX + 'alpha', updated_at=1.9) for _ in range(256)]
    second = [point(PREFIX + 'alpha', updated_at='1970-01-01T01:00:30+01:00'),
              point(PREFIX + 'alpha', created_at=20), point(PREFIX + 'beta', created_at='1970-01-01T00:00:03Z'),
              point(PREFIX + 'beta', updated_at='invalid', created_at='1970-01-01T00:00:10'),
              point(PREFIX + 'other', updated_at=True), point(PREFIX + 'zero', updated_at=0),
              point('other:alpha'), point(PREFIX + 'alpha\n'), point(PREFIX + '*'), point(PREFIX),
              point(None), SimpleNamespace(payload=None)]
    client = Mock()
    client.scroll.side_effect = [(first, 0), (second, None)]
    store = SimpleNamespace(collection_name='test', client=client)
    assert scan(store, PREFIX, PATTERN) == {
        'alpha': {'count': 258, 'updated_at': 30}, 'beta': {'count': 2, 'updated_at': 10},
        'other': {'count': 1, 'updated_at': None}, 'zero': {'count': 1, 'updated_at': 0}}
    assert [call.kwargs['offset'] for call in client.scroll.call_args_list] == [None, 0]
    for call in client.scroll.call_args_list:
        assert call.args == ('test',)
        assert call.kwargs['with_vectors'] is False
        assert set(call.kwargs['with_payload']) == {'user_id', 'created_at', 'updated_at'}


@pytest.mark.parametrize('failure', [RuntimeError('offline'), ([], 'cursor')])
def test_partial_scan_cannot_report_empty_groups(failure: object) -> None:
    client = Mock()
    client.scroll.side_effect = [([point(PREFIX + 'alpha')], 'cursor'), failure]
    with pytest.raises(RuntimeError):
        scan(SimpleNamespace(collection_name='test', client=client), PREFIX, PATTERN)
