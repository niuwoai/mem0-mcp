import json
import secrets
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import providers


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    monkeypatch.delenv(providers.KEY_ENV, raising=False)
    monkeypatch.delenv(providers.NEXT_KEY_ENV, raising=False)
    settings = {name: dict(provider='compatible', base='https://model.invalid/v1',
                           model=name, key=secrets.token_hex(24)) for name in providers.SLOTS}
    return tmp_path / 'providers.json', settings


def test_migration(config: tuple[Path, dict]) -> None:
    path, settings = config
    path.write_text(json.dumps(settings))
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(providers.load, [path] * 8)) == [settings] * 8
    key = path.with_name('providers.json.key')
    for file in (path, key):
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
    encrypted = path.read_bytes()
    assert key.read_bytes() not in encrypted
    assert all(slot['key'].encode() not in encrypted for slot in settings.values())
    assert providers.load(path) == settings
    assert path.read_bytes() == encrypted
    settings['chat']['model'] = 'updated'
    providers.persist(path, settings)
    assert providers.load(path) == settings


@pytest.mark.parametrize('failure', ['missing', 'unsafe', 'incorrect', 'malformed', 'tampered', 'legacy', 'duplicate'])
def test_no_overwrite(config: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    path, settings = config
    providers.persist(path, settings)
    key = path.with_name('providers.json.key')
    if failure == 'missing':
        key.rename(path.with_suffix('.saved'))
    elif failure == 'unsafe':
        key.chmod(0o644)
    elif failure == 'incorrect':
        monkeypatch.setenv(providers.KEY_ENV, Fernet.generate_key().decode())
    elif failure == 'malformed':
        monkeypatch.setenv(providers.KEY_ENV, 'invalid')
    elif failure == 'tampered':
        doc = json.loads(path.read_bytes())
        doc['ciphertext'] = doc['ciphertext'][1:]
        path.write_text(json.dumps(doc))
    elif failure == 'legacy':
        path.write_text(json.dumps({'chat': settings['chat']}))
    elif failure == 'duplicate':
        path.write_text('{"chat":{},' + json.dumps(settings)[1:])
    original = path.read_bytes()
    monkeypatch.setenv(providers.NEXT_KEY_ENV, Fernet.generate_key().decode())
    for fn, args in ((providers.load, (path,)), (providers.persist, (path, settings)), (providers.rotate, (path,))):
        with pytest.raises(providers.ConfigurationError):
            fn(*args)
        assert path.read_bytes() == original
    assert key.exists() == (failure != 'missing')


def test_replace_failure(config: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch) -> None:
    path, settings = config
    path.write_text(json.dumps(settings))
    original = path.read_bytes()
    monkeypatch.setenv(providers.KEY_ENV, Fernet.generate_key().decode())

    def fail(*args: object) -> None:
        raise OSError('simulated write failure')

    monkeypatch.setattr(providers.os, 'replace', fail)
    with pytest.raises(OSError):
        providers.load(path)
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize('external', [True, False])
def test_offline_rotation(config: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch, external: bool) -> None:
    path, settings = config
    env = {}
    if external:
        env[providers.KEY_ENV] = Fernet.generate_key().decode()
        monkeypatch.setenv(providers.KEY_ENV, env[providers.KEY_ENV])
    providers.persist(path, settings)
    assert path.with_name('providers.json.key').exists() != external
    original = path.read_bytes()
    command = [sys.executable, '-IB', providers.__file__, 'rotate', str(path)]
    failed = subprocess.run(command, env=env, capture_output=True, timeout=10)
    assert failed.returncode == 1 and failed.stderr.strip() == b'invalid_provider_key'
    assert path.read_bytes() == original
    env[providers.NEXT_KEY_ENV] = Fernet.generate_key().decode()
    result = subprocess.run(command, env=env, capture_output=True, timeout=10, check=True)
    assert not result.stdout and not result.stderr
    with pytest.raises(providers.ConfigurationError):
        providers.load(path)
    monkeypatch.setenv(providers.KEY_ENV, env[providers.NEXT_KEY_ENV])
    assert providers.load(path) == settings
