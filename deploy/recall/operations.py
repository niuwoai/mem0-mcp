"""Offline operations for stopped MuseRecall installations. Run with Python 3.11."""
from __future__ import annotations

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import tempfile
import time

ADMIN = 'MUSERECALL_ADMIN_SECRET'
PROVIDER = 'MUSERECALL_PROVIDER_KEY'
MANIFEST = 'manifest.json'
FORMAT = 1
VOLUMES = ('access', 'memory')


class InvalidSnapshot(ValueError):
    pass


def require(condition: object, reason: str) -> None:
    if not condition:
        raise InvalidSnapshot(reason)


def private(path: Path) -> None:
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o077
            and info.st_uid == os.geteuid(), 'credential or manifest must be private and owned by caller')


def credentials(path: Path) -> str:
    private(path)
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        allowed = {ADMIN, PROVIDER, 'MUSERECALL_URL', 'MUSERECALL_LOCAL_BASES',
                   'MEM0_LLM_BASE_URL', 'MEM0_LLM_MODEL', 'MEM0_LLM_API_KEY',
                   'MEM0_EMBED_BASE_URL', 'MEM0_EMBED_MODEL', 'MEM0_EMBED_API_KEY'}
        require(sep and key not in values and key in allowed, 'invalid or legacy environment')
        values[key] = value
    require(re.fullmatch(r'[A-Za-z0-9_+=./-]{20,}', values.get(ADMIN, '')), 'invalid admin credential')
    if values.get(PROVIDER):
        from cryptography.fernet import Fernet
        Fernet(values[PROVIDER].encode())
    return digest(path)


def generate(path: Path, encrypted: bool) -> None:
    content = f'{ADMIN}={secrets.token_urlsafe(32)}\n'
    if encrypted:
        from cryptography.fernet import Fernet
        content += f'{PROVIDER}={Fernet.generate_key().decode()}\n'
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(content)


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inventory(roots: dict[str, Path]) -> dict[str, str]:
    entries: dict[str, str] = {}

    def visit(path: Path, name: str) -> None:
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            entries[name] = 'directory'
            for child in path.iterdir():
                visit(child, f'{name}/{child.name}')
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'links and special files forbidden')
            entries[name] = digest(path)

    for label, root in roots.items():
        require(root.is_dir(), 'missing volume')
        visit(root, label)
    return entries


def separate(paths: list[Path]) -> None:
    for index, path in enumerate(paths):
        require(not path.is_symlink(), 'symlink root forbidden')
        for other in paths[:index]:
            a, b = path.resolve(), other.resolve()
            require(not a.is_relative_to(b) and not b.is_relative_to(a), 'overlapping locations')


def copy_volumes(roots: dict[str, Path], target: Path, expected: dict[str, str]) -> None:
    target.mkdir(mode=0o700)
    for name, source in roots.items():
        shutil.copytree(source, target / name, symlinks=True)
    require(inventory({name: target / name for name in roots}) == expected, 'copy checksum mismatch')


def inspect_copy(root: Path, legacy: bool) -> int:
    # Only open disposable copies. SQLite WAL recovery and Qdrant may write on open.
    from qdrant_client import QdrantClient
    store = root / 'memory/store'
    access = root / 'access/store/access.sqlite3'
    require(legacy or access.is_file(), 'missing access database')
    require((store / 'history.db').is_file() and (store / 'qdrant/meta.json').is_file(), 'missing engine data')
    for path in root.rglob('*'):
        if path.suffix not in {'.db', '.sqlite', '.sqlite3'} or not path.is_file():
            continue
        require(path.stat().st_size > 0, 'empty database')
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'SQLite integrity failure')
            require(db.execute('PRAGMA foreign_key_check').fetchone() is None, 'foreign key failure')
            if path == access:
                db.execute('SELECT digest, scopes FROM api_tokens LIMIT 0')
            elif path == store / 'history.db':
                db.execute('SELECT id FROM history LIMIT 0')
    vectors = store / 'qdrant'
    require((vectors / 'collection/mem0_mcp/storage.sqlite').is_file(), 'missing vector storage')
    client = QdrantClient(path=str(vectors))
    try:
        return client.count('mem0_mcp', exact=True).count
    finally:
        client.close()


def check_data(roots: dict[str, Path], expected: dict[str, str], parent: Path) -> int:
    with tempfile.TemporaryDirectory(dir=parent) as temporary:
        scratch = Path(temporary).resolve() / 'check'
        copy_volumes(roots, scratch, expected)
        return inspect_copy(scratch, 'access' not in roots)


def backup(args: argparse.Namespace) -> str:
    require(args.offline, 'stop all writers and confirm --offline')
    require(re.fullmatch(r'\d+\.\d+\.\d+(?:-rc\d+)?', args.version), 'invalid version')
    roots = {'memory': args.memory}
    if args.access:
        roots['access'] = args.access
    separate([*roots.values(), args.env, args.target])
    fingerprint = credentials(args.env)
    lock = args.memory / 'store/qdrant/.lock'
    require(lock.is_file() and not lock.is_symlink(), 'missing Qdrant lock')
    with lock.open('rb') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise InvalidSnapshot('Qdrant in use') from exc
        files = inventory(roots)
        copy_volumes(roots, args.target, files)
        require(inventory(roots) == files, 'source changed during backup')
    points = check_data({name: args.target / name for name in roots}, files, args.target.parent)
    manifest = args.target / MANIFEST
    record = dict(format=FORMAT, version=args.version, created_at=int(time.time()), legacy=not args.access,
                  files=files, points=points, environment_sha256=fingerprint)
    with manifest.open('x') as stream:
        json.dump(record, stream, sort_keys=True)
    return digest(manifest)


def recover(args: argparse.Namespace) -> str:
    source = args.source
    target = getattr(args, 'target', None)
    separate([source, args.env] + ([target] if target else []))
    manifest = source / MANIFEST
    private(manifest)
    require(digest(manifest) == args.sha256, 'manifest checksum mismatch')
    record = json.loads(manifest.read_bytes())
    require(record['format'] == FORMAT and record['environment_sha256'] == credentials(args.env),
            'snapshot format or environment mismatch')
    legacy = record['legacy']
    roots = {name: source / name for name in VOLUMES if not legacy or name != 'access'}
    require({item.name for item in source.iterdir()} == {*roots, MANIFEST}, 'unexpected snapshot layout')
    require(inventory(roots) == record['files'], 'volume checksum mismatch')
    require(check_data(roots, record['files'], source.parent) == record['points'], 'point count mismatch')
    if target:
        copy_volumes(roots, target, record['files'])
        if legacy:
            (target / 'access/store').mkdir(parents=True, mode=0o700)
    return 'legacy: issue new client tokens' if legacy else 'verified'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    init = commands.add_parser('init')
    init.add_argument('--env', type=Path, required=True)
    init.add_argument('--encrypted', action='store_true')
    init.set_defaults(action=generate)
    preflight = commands.add_parser('check-env')
    preflight.add_argument('--env', type=Path, required=True)
    preflight.set_defaults(action=credentials)
    save = commands.add_parser('backup')
    save.set_defaults(action=backup)
    save.add_argument('--offline', action='store_true')
    save.add_argument('--version', required=True)
    save.add_argument('--memory', type=Path, required=True)
    layout = save.add_mutually_exclusive_group(required=True)
    layout.add_argument('--access', type=Path)
    layout.add_argument('--legacy', action='store_true')
    save.add_argument('--target', type=Path, required=True)
    for command in ('verify', 'restore'):
        operation = commands.add_parser(command)
        operation.set_defaults(action=recover)
        operation.add_argument('--source', type=Path, required=True)
        operation.add_argument('--sha256', required=True)
        operation.add_argument('--env', type=Path, required=True)
        if command == 'restore':
            operation.add_argument('--target', type=Path, required=True)
    save.add_argument('--env', type=Path, required=True)
    args = parser.parse_args(argv)
    previous = os.umask(0o077)
    try:
        if args.action is generate:
            generate(args.env, args.encrypted)
        elif args.action is credentials:
            credentials(args.env)
        else:
            print(args.action(args))
        return 0
    except InvalidSnapshot as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f'{args.action.__name__} failed ({type(exc).__name__})', file=sys.stderr)
    finally:
        os.umask(previous)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
