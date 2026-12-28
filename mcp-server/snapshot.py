"""Owner-only, consistent snapshots of current memories (no vectors or credentials)."""
from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timezone
from typing import BinaryIO, Iterator

from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse

PAGE_SIZE = 256
FORMATS = {'json': 'application/json', 'jsonl': 'application/x-ndjson', 'md': 'text/markdown',
           'csv': 'text/csv', 'zip': 'application/zip'}


def snapshot(store, selected: set[str], fmt: str, prefix: str, pattern: str) -> BinaryIO:
    output = tempfile.TemporaryFile('w+b')
    try:
        stamp = datetime.now(timezone.utc).isoformat()
        if fmt == 'json':
            output.write(('{"format_version":1,"exported_at":"' + stamp + '","memories":[').encode())
        offset = None
        first = True
        while True:
            rows, offset = store.client.scroll(store.collection_name, offset=offset, limit=PAGE_SIZE,
                                              with_payload=True, with_vectors=False)
            for row in rows:
                payload = row.payload or {}
                owner = payload.get('user_id')
                if not isinstance(owner, str) or not owner.startswith(prefix):
                    continue
                ns = owner[len(prefix):]
                if not re.fullmatch(pattern, ns) or (selected and ns not in selected):
                    continue
                text = payload['data']
                if not isinstance(text, str):
                    raise ValueError('Invalid memory payload')
                if fmt == 'md':
                    block = '\n'.join('    ' + line for line in text.splitlines())
                    output.write(f'## {ns} · {row.id}\n\n{block}\n\n'.encode())
                else:
                    item = {'namespace': ns, 'id': str(row.id), 'memory': text,
                            'created_at': payload.get('created_at'), 'updated_at': payload.get('updated_at')}
                    if fmt == 'json' and not first:
                        output.write(b',')
                    output.write(json.dumps(item, ensure_ascii=False).encode())
                    if fmt == 'jsonl':
                        output.write(b'\n')
                first = False
            if offset is None:
                break
        if fmt == 'json':
            output.write(b']}')
        return output
    except BaseException:
        output.close()
        raise


def download(file: BinaryIO, fmt: str) -> StreamingResponse:
    size = file.tell()
    file.seek(0)

    def stream() -> Iterator[bytes]:
        with file:
            while chunk := file.read(65536):
                yield chunk

    return StreamingResponse(stream(), media_type=FORMATS[fmt], background=BackgroundTask(file.close), headers={
        'Content-Disposition': f'attachment; filename="muserecall.{fmt}"',
        'Content-Length': str(size), 'Cache-Control': 'no-store',
    })
