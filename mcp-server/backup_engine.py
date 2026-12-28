"""Back up only this deployment's own engine while its service is stopped."""

import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

ROOT = Path('/opt/mem0-mcp')
state = subprocess.run(['systemctl', 'is-active', 'mem0-mcp.service'], capture_output=True, text=True, timeout=15)
if state.stdout.strip() in {'active', 'activating', 'reloading', 'deactivating'}:
    raise SystemExit('Refusing backup: stop mem0-mcp.service before copying embedded Qdrant files')
backup = ROOT / 'backups' / time.strftime('engine-0.1.0-rc3-%Y%m%dT%H%M%S')
backup.mkdir(mode=0o700, exist_ok=False)
shutil.copytree(ROOT / 'data', backup / 'data')
shutil.copytree(ROOT / 'app', backup / 'app', ignore=shutil.ignore_patterns('__pycache__'))
unit = Path('/etc/systemd/system/mem0-mcp.service')
if unit.exists():
    shutil.copy2(unit, backup / unit.name)
model_unit = Path('/etc/systemd/system/mem0-models.service')
if model_unit.exists():
    shutil.copy2(model_unit, backup / model_unit.name)
checks = []
for database in (backup / 'data').rglob('*.db'):
    with sqlite3.connect(f'file:{database}?mode=ro', uri=True) as connection:
        status = connection.execute('PRAGMA quick_check').fetchone()[0]
    checks.append({'path': str(database.relative_to(backup)), 'quick_check': status})
    if status != 'ok':
        raise SystemExit('Engine backup database integrity check failed')
print(json.dumps({'backup': str(backup), 'sqlite_checks': checks, 'models_copied': False, 'model_storage_retained': str(ROOT / 'models')}))
