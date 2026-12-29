"""Restore an offline snapshot into a temporary directory, never into live data."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile

from qdrant_client import QdrantClient

BACKUPS = Path('/opt/mem0-mcp/backups').resolve()
backup = Path(sys.argv[1]).resolve()
seed = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
if backup.parent != BACKUPS or not backup.name.startswith(('engine-0.1.0-rc3-', 'engine-0.4.0-rc1-', 'engine-0.5.0-rc1-', 'engine-0.5.0-rc2-')):
    raise SystemExit('Snapshot must belong to this deployment backup directory')
if seed.get('phase_status') != 'passed' or seed.get('overall_status') != 'awaiting_restart':
    raise SystemExit('Only a successful isolated seed report can be used')
namespace = seed.get('namespace', '')
if not re.fullmatch(r'verify_[0-9a-f]{32}', namespace):
    raise SystemExit('Refusing a non-test namespace')
ids = seed.get('memory_ids', [])
hashes = seed.get('memory_sha256', {})
if not ids or set(ids) != set(hashes):
    raise SystemExit('Missing complete test IDs and digests')

checks = []
with tempfile.TemporaryDirectory(prefix='restore-check-', dir=BACKUPS) as temporary:
    restored = Path(temporary) / 'data'
    shutil.copytree(backup / 'data', restored)
    for database in restored.rglob('*.db'):
        with sqlite3.connect(f'file:{database}?mode=ro', uri=True) as connection:
            status = connection.execute('PRAGMA quick_check').fetchone()[0]
        if status != 'ok':
            raise SystemExit('Restored SQLite integrity check failed')
        checks.append({'path': str(database.relative_to(restored)), 'quick_check': status})
    client = QdrantClient(path=str(restored / 'qdrant'))
    try:
        points = client.retrieve('mem0_mcp', ids=ids, with_payload=['data', 'user_id'], with_vectors=False)
        if {str(point.id) for point in points} != set(ids):
            raise SystemExit('Restored test ID set differs from seed report')
        for point in points:
            payload = point.payload or {}
            if payload.get('user_id') != 'mem0-mcp:' + namespace:
                raise SystemExit('Restored test point has an unexpected namespace')
            text = payload.get('data')
            if not isinstance(text, str) or hashlib.sha256(text.encode('utf-8')).hexdigest() != hashes[str(point.id)]:
                raise SystemExit('Restored test content digest differs from seed report')
    finally:
        client.close()
print(json.dumps({'backup': str(backup), 'restored_test_memories': len(ids), 'content_hashes_match': True,
                  'sqlite_checks': checks, 'live_database_modified': False, 'temporary_copy_removed': True}))
