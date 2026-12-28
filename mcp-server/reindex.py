"""Offline migration from an all-groups JSONL file to a dedicated, idle empty instance.

Configure the new embedding model on the target first. Keep the source untouched.
Run again with the same arguments to resume. Never switches traffic automatically.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from transfer import validate

PATTERN = r'^[a-z0-9][a-z0-9._-]{0,63}$'
MAX_BATCH = 50
MAX_BYTES = 100_000
EXPORT = '/api/export?all=1&format=jsonl'
IMPORT = '/api/import'


def _record(line: bytes | str) -> tuple[str, str]:
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ValueError('Expected JSONL objects')
    return validate({k: obj[k] for k in ('namespace', 'memory', 'id') if k in obj}, PATTERN)


def _verify(client: httpx.Client, db: sqlite3.Connection, done: int, allowed: int) -> None:
    db.execute('CREATE TEMP TABLE IF NOT EXISTS seen(pos INTEGER PRIMARY KEY)')
    db.execute('DELETE FROM seen WHERE pos > ?', (0,))
    with client.stream('GET', EXPORT) as response:
        response.raise_for_status()
        if 'ndjson' not in response.headers.get('content-type', ''):
            raise ValueError('Expected a JSONL target snapshot')
        for line in response.iter_lines():
            row = db.execute('SELECT pos FROM source WHERE ns=? AND body=?', _record(line)).fetchone()
            if not row or row[0] > allowed:
                raise ValueError('Unexpected target record. Use an isolated empty target.')
            db.execute('INSERT INTO seen VALUES (?)', row)
    if db.execute('SELECT count(*) FROM seen WHERE pos<=?', (done,)).fetchone()[0] != done:
        raise ValueError('Missing target records. Do not switch instances.')


def _save(path: Path, state: dict) -> None:
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as tmp:
        json.dump(state, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def _batch(db: sqlite3.Connection, done: int) -> list[dict]:
    records = []
    size = 0
    for ns, body in db.execute('SELECT ns,body FROM source WHERE pos>? ORDER BY pos LIMIT ?', (done, MAX_BATCH)):
        record = {'namespace': ns, 'memory': body}
        size += len(json.dumps(record, ensure_ascii=False).encode()) + 1
        if size > MAX_BYTES:
            break
        records.append(record)
    return records


def migrate(client: httpx.Client, source: Path, checkpoint: Path) -> dict:
    if source.resolve() == checkpoint.resolve():
        raise ValueError('Checkpoint must be separate from the input')
    digest = hashlib.sha256()
    with closing(sqlite3.connect('')) as db:
        db.execute('CREATE TABLE source(pos INTEGER PRIMARY KEY, ns TEXT, body TEXT, UNIQUE(ns,body))')
        with source.open('rb') as stream:
            for line in stream:
                digest.update(line)
                db.execute('INSERT INTO source(ns,body) VALUES(?,?) ON CONFLICT(ns,body) DO NOTHING', _record(line))
        count = db.execute('SELECT count(*) FROM source').fetchone()[0]
        identity = {'sha256': digest.hexdigest(), 'target': str(client.base_url), 'unique': count}
        done = allowed = 0
        if checkpoint.exists():
            state = json.loads(checkpoint.read_bytes())
            done, allowed = state['done'], state['allowed']
            if (state != dict(identity, done=done, allowed=allowed) or type(done) is not int
                    or type(allowed) is not int or not 0 <= done <= allowed <= count or allowed - done > MAX_BATCH):
                raise ValueError('Incompatible checkpoint')
        _verify(client, db, done, allowed)
        while done < count:
            records = _batch(db, done)
            end = done + len(records)
            if end <= done:
                raise ValueError('Record exceeds batch limit')
            for preview in (True, False):
                if not preview:
                    _save(checkpoint, dict(identity, done=done, allowed=end))
                response = client.post(IMPORT, json={'records': records, 'preview': preview})
                response.raise_for_status()
                stats = response.json()
                counts = [stats[k] for k in ('accepted', 'skipped')]
                if any(type(n) is not int or n < 0 for n in counts) or sum(counts) != len(records):
                    raise ValueError('Invalid import counts')
            done = end
            if done < count:
                _save(checkpoint, dict(identity, done=done, allowed=done))
        _verify(client, db, count, count)
        _save(checkpoint, dict(identity, done=count, allowed=count))
        return {'verified': count, 'sha256': identity['sha256']}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--target', required=True, help='New instance origin')
    parser.add_argument('--checkpoint', type=Path, required=True)
    args = parser.parse_args()
    url = urlsplit(args.target)
    if (not url.hostname or url.username is not None or url.query or url.fragment or url.path not in ('', '/')
            or not (url.scheme == 'https' or (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')))):
        parser.error('Use HTTPS or loopback HTTP without credentials or path')
    password = getpass.getpass('Target administrator password: ')
    try:
        with httpx.Client(base_url=args.target, auth=('admin', password), timeout=300, trust_env=False) as client:
            print(json.dumps(migrate(client, args.source, args.checkpoint)))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, httpx.HTTPError) as exc:
        parser.exit(1, f'Migration stopped ({type(exc).__name__}). Check target and checkpoint before retrying.\n')


if __name__ == '__main__':
    main()
