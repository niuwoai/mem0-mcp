"""OpenAI-compatible providers. Never send a stored credential to a changed base URL."""
from __future__ import annotations

import argparse
import base64
import fcntl
import ipaddress
import json
import os
import re
import socket
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken

SLOTS = ('chat', 'embedding')
PROVIDERS = {'openai', 'ollama', 'compatible', 'openrouter', 'deepseek'}
MAX_CATALOG_BYTES = 2_000_000


class ConfigurationError(ValueError):
    pass


def validate_base(base: str) -> str:
    base = base.strip().rstrip('/')
    parsed = urlsplit(base)
    if (not parsed.hostname or parsed.scheme not in ('http', 'https') or parsed.username is not None
            or parsed.query or parsed.fragment or not re.fullmatch(r'[a-zA-Z0-9.:/\[\]_-]+', base)
            or len(base) > 512 or '..' in parsed.path):
        raise ConfigurationError('invalid_base')
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    if port in (8765, 18765):
        raise ConfigurationError('blocked_base')
    trusted = {item.strip().rstrip('/') for item in os.getenv('MUSERECALL_LOCAL_BASES', '').split(',')}
    if base not in trusted:
        if parsed.scheme != 'https':
            raise ConfigurationError('blocked_base')
        addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ConfigurationError('blocked_base')
    return base


def resolve(data: dict, previous: dict, *, listing: bool = False) -> dict:
    if not isinstance(data, dict) or any(not isinstance(data.get(k, ''), str) for k in ('provider', 'base', 'model', 'key')):
        raise ConfigurationError('invalid_input')
    provider = data.get('provider', 'compatible')
    if provider not in PROVIDERS:
        raise ConfigurationError('invalid_input')
    base = validate_base(data.get('base', ''))
    key = data.get('key', '').strip()
    if not key and base == previous.get('base') and provider == previous.get('provider'):
        key = previous.get('key', '')
    if not key and provider == 'ollama':
        key = 'ollama'
    if not key and not listing:
        raise ConfigurationError('missing_key')
    if len(key) > 4096 or (key and not re.fullmatch(r'[!-~]+', key)):
        raise ConfigurationError('invalid_key')
    model = data.get('model', '').strip()
    if not listing and not 0 < len(model) <= 256:
        raise ConfigurationError('missing_model')
    return {'provider': provider, 'base': base, 'model': model, 'key': key}


def catalog(slot: dict) -> list[str]:
    headers = {'Authorization': 'Bearer ' + slot['key']} if slot['key'] else {}
    with httpx.Client(timeout=12, follow_redirects=False, trust_env=False) as client:
        with client.stream('GET', slot['base'] + '/models', headers=headers) as response:
            if response.status_code in (401, 403):
                raise ConfigurationError('unauthorized')
            response.raise_for_status()
            raw = bytearray()
            for part in response.iter_bytes():
                raw.extend(part)
                if len(raw) > MAX_CATALOG_BYTES:
                    raise ConfigurationError('catalog_large')
    value = json.loads(raw)
    if not isinstance(value, dict) or not isinstance(value.get('data'), list):
        raise ConfigurationError('no_models')
    ids = sorted({row['id'] for row in value['data'] if isinstance(row, dict) and
                  isinstance(row.get('id'), str) and 0 < len(row['id'].strip()) <= 256})
    if not ids:
        raise ConfigurationError('no_models')
    return ids


def public(settings: dict) -> dict:
    return {name: {field: slot[field] for field in ('provider', 'base', 'model')} | {'has_key': bool(slot['key'])}
            for name, slot in settings.items()}


KEY_ENV = 'MUSERECALL_PROVIDER_KEY'
NEXT_KEY_ENV = 'MUSERECALL_PROVIDER_NEW_KEY'
FORMAT = 'fernet-v1'
SLOT_FIELDS = {'provider', 'base', 'model', 'key'}


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    # Lock the stable directory inode across config replacements and first-key creation.
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if path.is_symlink():
            raise ConfigurationError('invalid_provider_path')
        yield
    finally:
        os.close(fd)


def _write(path: Path, payload: bytes, *, create_only: bool = False) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            if create_only:
                os.link(tmp.name, path)
            else:
                os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _validate_key(key: bytes) -> bytes:
    if (not re.fullmatch(rb'[A-Za-z0-9_-]{43}=', key)
            or base64.urlsafe_b64encode(base64.urlsafe_b64decode(key)) != key):
        raise ConfigurationError('invalid_provider_key')
    return key


def _master(path: Path, *, create: bool) -> bytes:
    supplied = os.getenv(KEY_ENV)
    if supplied:
        return _validate_key(supplied.encode())
    key_path = path.with_name(path.name + '.key')
    try:
        fd = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if not create:
            raise ConfigurationError('missing_provider_key') from None
        key = Fernet.generate_key()
        _write(key_path, key, create_only=True)
        return key
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.geteuid()):
            raise ConfigurationError('unsafe_provider_key_file')
        return _validate_key(stream.read())


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ConfigurationError('duplicate_provider_field')
    return result


def _settings(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != set(SLOTS):
        raise ConfigurationError('invalid_provider_settings')
    for slot in value.values():
        if (not isinstance(slot, dict) or set(slot) != SLOT_FIELDS
                or not all(isinstance(field, str) and field.strip() for field in slot.values())
                or slot['provider'] not in PROVIDERS):
            raise ConfigurationError('invalid_provider_settings')
    return value


def _read(path: Path) -> tuple[dict, bytes, bool]:
    try:
        document = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        if isinstance(document, dict) and set(document) == {'format', 'ciphertext'}:
            token = document['ciphertext']
            if document['format'] != FORMAT or not isinstance(token, str):
                raise ConfigurationError('invalid_provider_format')
            key = _master(path, create=False)
            plain = Fernet(key).decrypt(token.encode())
            return _settings(json.loads(plain, object_pairs_hook=_unique)), key, False
        return _settings(document), _master(path, create=True), True
    except (InvalidToken, json.JSONDecodeError, UnicodeError):
        raise ConfigurationError('provider_decryption_failed') from None


def _save(path: Path, settings: dict, key: bytes) -> None:
    plain = json.dumps(settings).encode()
    token = Fernet(key).encrypt(plain).decode('ascii')
    _write(path, json.dumps({'format': FORMAT, 'ciphertext': token}).encode())


def load(path: Path) -> dict:
    with _locked(path):
        settings, key, legacy = _read(path)
        if legacy:
            _save(path, settings, key)
        return settings


def persist(path: Path, settings: dict) -> None:
    _settings(settings)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _locked(path):
        # Never replace an existing document unless it is readable with the active key.
        key = _read(path)[1] if path.exists() else _master(path, create=True)
        _save(path, settings, key)


def rotate(path: Path) -> None:
    new = _validate_key(os.getenv(NEXT_KEY_ENV, '').encode())
    with _locked(path):
        settings, old, _ = _read(path)
        if new == old:
            raise ConfigurationError('unchanged_provider_key')
        _save(path, settings, new)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Offline provider key rotation')
    parser.add_argument('action', choices=['rotate'])
    parser.add_argument('path', type=Path)
    args = parser.parse_args()
    try:
        rotate(args.path)
    except ConfigurationError as error:
        parser.exit(1, f'{error}\n')
    except OSError as error:
        parser.exit(1, f'provider_io_error (errno={error.errno})\n')
