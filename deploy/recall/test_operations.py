from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest
from qdrant_client import QdrantClient, models

import operations as ops


@pytest.fixture
def state(tmp_path: Path) -> Path:
    access = tmp_path / 'access/store'
    memory = tmp_path / 'memory/store'
    access.mkdir(parents=True)
    memory.mkdir(parents=True)
    migration = Path(__file__).resolve().parents[2] / 'gateway/migrations/001_tokens.up.sql'
    with closing(sqlite3.connect(access / 'access.sqlite3')) as db:
        db.executescript(migration.read_text())
        db.execute('INSERT INTO api_tokens VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   ('a', 'client', '', 'p', b'digest', '{}', 'test', None, 12, 10, 12))
        db.commit()
    with closing(sqlite3.connect(memory / 'history.db')) as db:
        db.execute('CREATE TABLE history(id TEXT PRIMARY KEY)')
        db.execute('INSERT INTO history VALUES (?)', ('seed',))
        db.commit()
    with closing(QdrantClient(path=str(memory / 'qdrant'))) as client:
        client.create_collection('mem0_mcp', vectors_config=models.VectorParams(size=2, distance=models.Distance.DOT))
        client.upsert('mem0_mcp', [models.PointStruct(id=7, vector=[1., 0.], payload={'data': 'synthetic'})])
    (tmp_path / 'memory/providers.json').write_text('{}')
    assert ops.main(['init', '--env', str(tmp_path / 'env'), '--encrypted']) == 0
    return tmp_path


def save(base: Path, name: str = 'snapshot', legacy: bool = False) -> list[str]:
    layout = ['--legacy'] if legacy else ['--access', str(base / 'access')]
    return ['backup', '--version', '0.3.0-rc1', '--env', str(base / 'env'), '--memory', str(base / 'memory'),
            *layout, '--target', str(base / name), '--offline']


def check(base: Path, name: str = 'snapshot') -> list[str]:
    return ['--source', str(base / name), '--env', str(base / 'env'), '--sha256', ops.digest(base / name / ops.MANIFEST)]


def test_rollback(state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for index in range(3):
        assert ops.main(save(state, str(index))) == 0
    args = check(state, '0')
    assert args[-1] in capsys.readouterr().out
    assert ops.main(['verify', *args]) == 0
    (state / 'memory/providers.json').write_text('changed')
    restored = state / 'rollback'
    assert ops.main(['restore', *args, '--target', str(restored)]) == 0
    assert ops.main(['restore', *args, '--target', str(restored)]) == 1
    assert (state / 'memory/providers.json').read_text() == 'changed'
    assert (restored / 'memory/providers.json').read_text() == '{}'
    with closing(sqlite3.connect(restored / 'access/store/access.sqlite3')) as db:
        assert db.execute('SELECT revoked_at FROM api_tokens').fetchone() == (12,)
    with closing(sqlite3.connect(restored / 'memory/store/history.db')) as db:
        assert db.execute('SELECT id FROM history').fetchone() == ('seed',)
    with closing(QdrantClient(path=str(restored / 'memory/store/qdrant'))) as client:
        assert client.retrieve('mem0_mcp', [7])[0].payload == {'data': 'synthetic'}
    assert all((state / str(index)).exists() for index in range(3))


def test_legacy(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'gateway'))
    from access import Store
    assert ops.main(save(state, legacy=True)) == 0
    assert ops.main(['restore', *check(state), '--target', str(state / 'new')]) == 0
    assert list((state / 'new/access/store').iterdir()) == []
    assert (state / 'new/memory/store/history.db').is_file()
    store = Store(state / 'new/access/store')
    legacy = 'Bearer mr_' + ops.secrets.token_urlsafe(36)
    assert store.authenticate(legacy) is None
    token = store.create({'name': 'test', 'default': 'test', 'scopes': {'test': 'read'}})
    assert store.authenticate('Bearer ' + token['secret']) is not None
    assert store.authenticate(legacy) is None


@pytest.mark.parametrize('case', ['manifest', 'env', 'file', 'extra', 'link', 'missing'])
def test_fail_closed(state: Path, case: str) -> None:
    assert ops.main(save(state)) == 0
    args = check(state)
    root = state / 'snapshot'
    provider = root / 'memory/providers.json'
    if case == 'manifest':
        (root / ops.MANIFEST).write_text(json.dumps({}))
    elif case == 'env':
        ops.generate(state / 'replacement', False)
        args[3] = str(state / 'replacement')
    elif case == 'file':
        provider.write_text('changed')
    elif case == 'extra':
        (root / 'access/extra').touch()
    elif case == 'link':
        (root / 'access/link').symlink_to(state / 'env')
    else:
        provider.rename(state / 'moved')
    assert ops.main(['restore', *args, '--target', str(state / 'new')]) == 1
    assert not (state / 'new').exists()


def test_environment(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / 'runtime.env'
    args = ['--env', str(env)]
    assert ops.main(['init', *args]) == 0
    assert ops.main(['check-env', *args]) == 0
    original = env.read_text()
    for suffix in ['MEM0_MCP_TOKEN=obsolete', 'MUSERECALL_PROVIDER_KEY=invalid', 'MEM0_DIR=/state', original]:
        env.write_text(original + suffix)
        assert ops.main(['check-env', *args]) == 1
    output = capsys.readouterr()
    assert not output.out and original.partition('=')[2].strip() not in output.err


def test_live_engine_refused(state: Path) -> None:
    with closing(QdrantClient(path=str(state / 'memory/store/qdrant'))):
        assert ops.main(save(state)) == 1
        assert not (state / 'snapshot').exists()


@pytest.mark.parametrize('service', ['gateway', 'engine'])
def test_native_units(service: str) -> None:
    unit = Path(__file__).with_name(f'muserecall-{service}.service').read_text()
    assert f'User=recall-{service}' in unit and 'ProtectSystem=strict' in unit
    assert 'NoNewPrivileges=yes' in unit and 'UMask=0077' in unit
    assert 'EnvironmentFile=/etc/muserecall/runtime.env' in unit
    assert 'MUSERECALL_ADMIN_SECRET=' not in unit
    if service == 'gateway':
        assert 'python3.11 -Bu gateway/gateway.py' in unit
        assert 'console/dist/index.html' in unit and 'UnsetEnvironment=MUSERECALL_PROVIDER_KEY' in unit
    else:
        assert 'python3.11 -Bu mcp-server/server.py' in unit


def test_guards(state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = state / 'env'
    assert env.stat().st_mode & 0o777 == 0o600
    assert ops.main(['init', '--env', str(env)]) == 1
    assert ops.main(save(state)[:-1]) == 1
    assert ops.main(save(state, 'memory/nested')) == 1
    env.chmod(0o644)
    assert ops.main(save(state)) == 1
    env.chmod(0o600)
    (state / 'memory/store/history.db').write_bytes(b'bad database')
    assert ops.main(save(state)) == 1
    assert not (state / 'snapshot/manifest.json').exists()
    output = capsys.readouterr()
    for line in env.read_text().splitlines():
        assert line.partition('=')[2] not in output.err + output.out
