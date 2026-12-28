"""Admin transfers. Call under the engine's lifecycle/write lock. Output at EOF like snapshot."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import tempfile
import threading
import time
import unicodedata
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from typing import BinaryIO, Iterator

FIELDS = ('id', 'created_at', 'updated_at', 'metadata', 'vector')
FORMATS = {'json': 'application/json', 'jsonl': 'application/x-ndjson', 'md': 'text/markdown',
           'csv': 'text/csv', 'zip': 'application/zip'}
VERSION = 2
PAGE_SIZE = 256
MAX_TEXT = 8000
IMPORT_INTERVAL = 0.1
_import_lock = threading.Lock()
_next_write = 0.0


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _seconds(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.isdecimal():
        instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return int(instant.timestamp())
    return int(value)


def _rows(store: object, selected: set[str], prefix: str, pattern: str, vectors: bool) -> Iterator[tuple]:
    offset = None
    while True:
        rows, offset = store.client.scroll(store.collection_name, offset=offset, limit=PAGE_SIZE,
                                           with_payload=True, with_vectors=vectors)
        for row in rows:
            data = row.payload or {}
            owner = data.get('user_id')
            if not isinstance(owner, str) or not owner.startswith(prefix):
                continue
            ns = owner[len(prefix):]
            if re.fullmatch(pattern, ns) and (not selected or ns in selected):
                yield ns, row, data
        if offset is None:
            break


def _metadata(data: dict) -> dict:
    # Only Mem0's controlled vocabulary. Never copy arbitrary user tags or nested values.
    return {key: data[key] for key, allowed in (
        ('role', ('user', 'assistant', 'system', 'tool')),
        ('memory_type', ('semantic', 'episodic', 'procedural')),
    ) if data.get(key) in allowed}


def _stage(db: sqlite3.Connection, store: object, selected: set[str], fields: set[str],
           prefix: str, pattern: str, groups: set[str], dated: bool) -> None:
    db.execute('CREATE TABLE items(ns TEXT, day TEXT, item TEXT)')
    db.execute('CREATE INDEX idx_items_ns_day ON items(ns, day)')
    for ns, row, data in _rows(store, selected, prefix, pattern, 'vector' in fields):
        if not isinstance(data.get('data'), str):
            raise ValueError('Invalid memory payload')
        groups.add(ns)
        item = {'namespace': ns, 'memory': data['data']}
        if 'id' in fields:
            item['id'] = str(row.id)
        for key in ('created_at', 'updated_at'):
            if key in fields:
                item[key] = _seconds(data.get(key))
        if 'metadata' in fields:
            item['metadata'] = _metadata(data)
        if 'vector' in fields:
            item['vector'] = row.vector
        day = ''
        if dated:
            stamp = _seconds(data.get('created_at'))
            if stamp is None:
                stamp = _seconds(data.get('updated_at'))
            if stamp is not None:
                day = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
        db.execute('INSERT INTO items VALUES(?,?,?)', (ns, day, _json(item)))


def _safe_cell(value: object) -> str:
    text = value if isinstance(value, str) else _json(value)
    for char in unicodedata.normalize('NFKC', text):
        if char in '\t\r\n=+-@':
            return "'" + text
        if not char.isspace() and unicodedata.category(char) not in ('Cc', 'Cf'):
            break
    return text


def _group(out: BinaryIO, db: sqlite3.Connection, info: dict, fmt: str, columns: list[str]) -> None:
    ns = info['namespace']
    if fmt == 'json':
        out.write((_json(info)[:-1] + ',"memories":[').encode())
    elif fmt == 'md':
        out.write(f'## {ns}\n\n    {_json(info["display_name"])}\n\n'.encode())
    last_day = None
    for number, (day, raw) in enumerate(db.execute('SELECT day,item FROM items WHERE ns=? ORDER BY day', (ns,))):
        if fmt == 'json':
            out.write(((',' if number else '') + raw).encode())
        elif fmt == 'jsonl':
            out.write((raw + '\n').encode())
        elif fmt == 'csv':
            item = json.loads(raw)
            line = io.StringIO(newline='')
            csv.writer(line).writerow(_safe_cell(item[key]) for key in columns)
            out.write(line.getvalue().encode())
        else:
            if day != last_day:
                out.write(f'### {day or "—"}\n\n'.encode())
                last_day = day
            item = json.loads(raw)
            text = item.pop('memory')
            item.pop('namespace')
            if item:
                out.write(('    ' + _json(item) + '\n').encode())
            for line in text.splitlines():
                out.write(('    ' + line + '\n').encode())
            out.write(b'\n')
    if fmt == 'json':
        out.write(b']}')


def generate(store: object, selected: set[str], fmt: str, fields: set[str], labels: dict[str, str],
             prefix: str, pattern: str) -> BinaryIO:
    if fmt not in FORMATS or fields.difference(FIELDS) or any(not re.fullmatch(pattern, n) for n in selected):
        raise ValueError('Invalid export options')
    groups = selected.copy() or {n for n in labels if re.fullmatch(pattern, n)}
    columns = ['namespace', 'memory', *(key for key in FIELDS if key in fields)]
    header = {'format_version': VERSION, 'exported_at': int(time.time())}
    out = tempfile.TemporaryFile('w+b')
    try:
        with closing(sqlite3.connect('')) as db:
            _stage(db, store, selected, fields, prefix, pattern, groups, fmt in ('md', 'zip'))
            entries = [{'namespace': ns, 'display_name': labels.get(ns) or ns,
                        'count': db.execute('SELECT count(*) FROM items WHERE ns=?', (ns,)).fetchone()[0]}
                       for ns in sorted(groups)]
            if fmt == 'zip':
                with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                    for index, info in enumerate(entries):
                        base = f'groups/{index:06d}'
                        with archive.open(base + '.json', 'w', force_zip64=True) as member:
                            _group(member, db, header | info, 'json', columns)
                        with archive.open(base + '.md', 'w', force_zip64=True) as member:
                            _group(member, db, info, 'md', columns)
                        info['files'] = [base + '.json', base + '.md']
                    archive.writestr('manifest.json', _json(header | {'groups': entries}))
            else:
                if fmt == 'json':
                    out.write((_json(header)[:-1] + ',"groups":[').encode())
                elif fmt == 'csv':
                    out.write((','.join(columns) + '\r\n').encode())
                for index, info in enumerate(entries):
                    if index and fmt == 'json':
                        out.write(b',')
                    _group(out, db, info, fmt, columns)
                if fmt == 'json':
                    out.write(b']}')
        return out
    except BaseException:
        out.close()
        raise


def validate(record: dict, pattern: str) -> tuple[str, str]:
    if not isinstance(record, dict) or record.keys() - {'namespace', 'memory', 'id'}:
        raise ValueError('Invalid import fields')
    ns, text = record.get('namespace'), record.get('memory')
    if not isinstance(ns, str) or not re.fullmatch(pattern, ns):
        raise ValueError('Invalid namespace')
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT or not text.strip() or '\x00' in text:
        raise ValueError('Invalid memory')
    if 'id' in record and (not isinstance(record['id'], str) or not record['id'].strip() or len(record['id']) > 128):
        raise ValueError('Invalid source id')
    text.encode('utf-8')
    return ns, text


class ImportFailure(RuntimeError):
    def __init__(self, index: int) -> None:
        self.index = index
        super().__init__(f'Import interrupted at record {index}. Replay the batch.')


def ingest(engine: object, records: list, preview: bool, prefix: str, pattern: str) -> dict:
    global _next_write
    if not isinstance(records, list) or type(preview) is not bool:
        raise ValueError('Invalid import request')
    pending = {}
    for index, record in enumerate(records):
        pending.setdefault(validate(record, pattern), index)
    if not pending:
        return {'accepted': 0, 'skipped': 0}
    with _import_lock:
        groups = {ns for ns, _ in pending}
        for ns, _, data in _rows(engine.vector_store, groups, prefix, pattern, False):
            if isinstance(data.get('data'), str):
                pending.pop((ns, data['data']), None)
        if not preview:
            for (ns, text), index in pending.items():
                delay = _next_write - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                _next_write = time.monotonic() + IMPORT_INTERVAL
                try:
                    result = engine.add(text, user_id=prefix + ns, infer=False)
                    if not isinstance(result, dict) or not result.get('results'):
                        raise ImportFailure(index)
                except Exception:
                    raise ImportFailure(index) from None
    return {'accepted': len(pending), 'skipped': len(records) - len(pending)}
