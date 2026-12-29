"""Single-owner policy store. Only high-entropy random bearer tokens are hashed."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from directory_store import DirectoryMixin

ROOT = Path(os.environ.get('MUSERECALL_STATE', Path.home() / '.mem0-mcp' / 'admin'))
NAMESPACE = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}')
TOOLS = {
    'get_memory': 'read', 'list_memories': 'list', 'search_memories': 'search',
    'add_memory': 'add', 'update_memory': 'update', 'delete_memory': 'delete',
}
PERMISSIONS = set(TOOLS.values()) | {'export'}
READ = {'read', 'list', 'search'}
ROLES = {
    'search': {'search'},
    'read': READ,
    'append': {'add'},
    'write': READ | {'add', 'update'},
    'full': READ | {'add', 'update', 'delete'},
}
MAX_EXPIRATION = 253402300799
PREFIX_LENGTH = 11
MAX_SCOPES = 256
DISCOVERY = {'initialize', 'notifications/initialized', 'notifications/cancelled', 'ping', 'tools/list',
             'resources/list', 'resources/templates/list', 'prompts/list'}
MIGRATIONS = Path(__file__).parent / 'migrations'


class PolicyError(ValueError):
    pass


def _migrate(db: sqlite3.Connection, action: str) -> int:
    if action not in ('up', 'down', 'status'):
        raise ValueError('Unknown migration action')
    db.execute('BEGIN IMMEDIATE')
    version = db.execute('PRAGMA user_version').fetchone()[0]
    files = sorted(MIGRATIONS.glob('*.up.sql'), key=lambda path: path.name)
    if not files or version > len(files):
        raise RuntimeError(f'Unsupported access schema version {version} or missing migrations')
    for index, file in enumerate(files, 1):
        if not file.name.startswith(f'{index:03d}_') or not file.with_suffix('').with_suffix('.down.sql').is_file():
            raise RuntimeError(f'Expected migration pair {index:03d}, found {file.name}')
    if action == 'status' or (action == 'down' and version == 0):
        return version
    steps = [version] if action == 'down' else range(version + 1, len(files) + 1)
    for index in steps:
        up = files[index - 1]
        down = up.with_suffix('').with_suffix('.down.sql')
        migration = down
        try:
            # Only allow a reversible table rename. Both identifiers come from a validated pair.
            sql = down.read_text(encoding='utf-8').strip()
            match = re.fullmatch(r'ALTER\s+TABLE\s+([a-z_][a-z0-9_]*)\s+RENAME\s+TO\s+'
                                 rf'(archived_\1_v{index});?', sql, re.IGNORECASE)
            if not match:
                index_name = re.fullmatch(r'DROP INDEX IF EXISTS (idx_[a-z0-9_]+);?', sql)
                if not index_name:
                    raise ValueError('Expected archive rename or index rollback')
                if action == 'up':
                    migration = up
                    sql = up.read_text(encoding='utf-8').strip()
                    if not sql.startswith(f'CREATE INDEX IF NOT EXISTS {index_name[1]} ON '):
                        raise ValueError('Index migration mismatch')
            elif action == 'up':
                table, archive = match.groups()
                migration = up
                archived = db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                                      ('table', archive)).fetchone()
                sql = (f'ALTER TABLE {archive} RENAME TO {table}' if archived
                       else up.read_text(encoding='utf-8'))
            db.execute(sql)
            version = index if action == 'up' else index - 1
            db.execute(f'PRAGMA user_version={version}')
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise RuntimeError(f'Migration {index} failed in {migration.name}: {exc}') from exc
    return version


def _valid_grant(grant: object) -> bool:
    if isinstance(grant, str):
        return grant in ROLES
    return (isinstance(grant, list) and 0 < len(grant) <= len(PERMISSIONS)
            and all(isinstance(item, str) and item in PERMISSIONS for item in grant)
            and len(set(grant)) == len(grant))


def _grant(policy: dict, namespace: str) -> str | list[str]:
    if not isinstance(namespace, str) or not NAMESPACE.fullmatch(namespace):
        return []
    scopes = policy['scopes']
    value = scopes.get(namespace, scopes.get('*'))
    return value if _valid_grant(value) else []


def can_export(policy: dict, namespace: str) -> bool:
    grant = _grant(policy, namespace)
    return isinstance(grant, list) and 'export' in grant


class Store(DirectoryMixin):
    def __init__(self, root: Path = ROOT, action: str = 'up') -> None:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / 'access.sqlite3'
        with closing(sqlite3.connect(self.path)) as db, db:
            os.chmod(self.path, 0o600)
            self.version = _migrate(db, action)

    @staticmethod
    def _validate(data: dict) -> tuple[str, str, str, str, int | None]:
        if not isinstance(data, dict):
            raise PolicyError('Invalid token policy')
        name, note = data.get('name'), data.get('note', '')
        scopes, default = data.get('scopes'), data.get('default')
        expires = data.get('expires_at')
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or not isinstance(note, str) or len(note) > 500:
            raise PolicyError('Invalid name or note')
        if (not isinstance(scopes, dict) or len(scopes) > MAX_SCOPES or not isinstance(default, str)
                or not NAMESPACE.fullmatch(default) or (default not in scopes and '*' not in scopes)):
            raise PolicyError('Invalid default namespace')
        for ns, grant in scopes.items():
            if not isinstance(ns, str) or (ns != '*' and not NAMESPACE.fullmatch(ns)) or not _valid_grant(grant):
                raise PolicyError('Invalid namespace or role')
        if expires is not None and (type(expires) is not int or not int(time.time()) < expires <= MAX_EXPIRATION):
            raise PolicyError('Invalid expiration')
        return name.strip(), note, json.dumps(scopes), default, expires

    def create(self, data: dict) -> dict:
        name, note, scopes, default, expires = self._validate(data)
        now = int(time.time())
        secret = 'mr_' + secrets.token_urlsafe(36)
        ident = str(uuid.uuid4())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('''INSERT INTO api_tokens
                (id,name,note,prefix,digest,scopes,default_ns,expires_at,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)''', (ident, name, note, secret[:PREFIX_LENGTH],
                hashlib.sha256(secret.encode()).digest(), scopes, default, expires, now, now))
        return {'id': ident, 'secret': secret}

    def edit(self, ident: str, data: dict) -> None:
        values = self._validate(data)
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute('''UPDATE api_tokens SET name=?,note=?,scopes=?,default_ns=?,expires_at=?,
                              updated_at=unixepoch() WHERE id=? AND revoked_at IS NULL''', (*values, ident)).rowcount:
                raise PolicyError('Unknown or revoked token')

    def rotate(self, ident: str) -> dict:
        secret = 'mr_' + secrets.token_urlsafe(36)
        digest = hashlib.sha256(secret.encode()).digest()
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute('''UPDATE api_tokens SET prefix=?,digest=?,updated_at=unixepoch()
                              WHERE id=? AND revoked_at IS NULL''', (secret[:PREFIX_LENGTH], digest, ident)).rowcount:
                raise PolicyError('Unknown or revoked token')
        return {'id': ident, 'secret': secret}

    def set_disabled(self, ident: str, disabled: bool) -> None:
        if type(disabled) is not bool:
            raise PolicyError('Invalid disabled flag')
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute('''INSERT INTO token_state(id,disabled,created_at,updated_at)
                              SELECT id,?,unixepoch(),unixepoch() FROM api_tokens WHERE id=? AND revoked_at IS NULL
                              ON CONFLICT(id) DO UPDATE SET disabled=excluded.disabled,updated_at=excluded.updated_at''',
                              (disabled, ident)).rowcount:
                raise PolicyError('Unknown or revoked token')

    def record_use(self, ident: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            if not db.execute('''INSERT INTO token_state(id,calls,last_used_at,created_at,updated_at)
                              SELECT id,1,unixepoch(),unixepoch(),unixepoch() FROM api_tokens
                              WHERE id=? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>unixepoch())
                              ON CONFLICT(id) DO UPDATE SET calls=calls+1,last_used_at=excluded.last_used_at,
                              updated_at=excluded.updated_at WHERE disabled=0''', (ident,)).rowcount:
                raise PolicyError('Unknown or inactive token')

    def list_tokens(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('''SELECT t.id,t.name,t.note,t.prefix,t.scopes,t.default_ns,t.expires_at,
                                 t.revoked_at,t.created_at,s.disabled,coalesce(s.calls,0) AS calls,s.last_used_at
                                 FROM api_tokens t LEFT JOIN token_state s ON s.id=t.id
                                 ORDER BY t.created_at DESC, t.rowid DESC''')
            return [dict(row, scopes=json.loads(row['scopes']), disabled=bool(row['disabled'])) for row in rows]

    def revoke(self, ident: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db, db:
            return bool(db.execute('''UPDATE api_tokens SET revoked_at=unixepoch(), updated_at=unixepoch()
                                      WHERE id=? AND revoked_at IS NULL''', (ident,)).rowcount)

    def authenticate(self, header: str) -> dict | None:
        if not header.startswith('Bearer mr_') or len(header) > 128:
            return None
        digest = hashlib.sha256(header[7:].encode()).digest()
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute('''SELECT t.scopes,t.default_ns,t.id FROM api_tokens t
                                 LEFT JOIN token_state s ON s.id=t.id
                                 WHERE t.digest=? AND t.revoked_at IS NULL AND coalesce(s.disabled,0)=0
                                 AND (t.expires_at IS NULL OR t.expires_at > unixepoch())''', (digest,)).fetchone()
            return {'scopes': json.loads(row[0]), 'default': row[1], 'id': row[2]} if row else None


def authorize(body: bytes, policy: dict) -> bytes:
    """Validate then reserialize a single call so both layers see identical arguments."""
    msg = json.loads(body, parse_constant=lambda value: None)
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str):
        raise PolicyError('Invalid JSON-RPC request')
    if msg['method'] in DISCOVERY:
        return json.dumps(msg).encode()
    params = msg.get('params')
    if msg['method'] != 'tools/call' or not isinstance(params, dict):
        raise PermissionError
    args = params.setdefault('arguments', {})
    if not isinstance(args, dict) or not isinstance(params.get('name'), str):
        raise PolicyError('Invalid arguments')
    ns = args.setdefault('namespace', policy['default'])
    role = _grant(policy, ns)
    permissions = ROLES[role] if isinstance(role, str) else role
    if TOOLS.get(params['name']) not in permissions:
        raise PermissionError
    if params['name'] == 'add_memory' and role != 'full':
        if args.setdefault('infer', False) is not False:
            raise PermissionError
    return json.dumps(msg).encode()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['migrate'])
    parser.add_argument('action', choices=['up', 'status', 'down'])
    parser.add_argument('--steps', type=int, choices=[1])
    options = parser.parse_args()
    if options.action == 'down' and options.steps != 1:
        parser.error('down requires --steps 1 and an offline backup')
    print('access schema:', Store(action=options.action).version)
