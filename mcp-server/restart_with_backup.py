"""Stop only this deployment, back it up offline, then always attempt restart."""

import json
from pathlib import Path
import subprocess
import sys
import time

SERVICE = 'mem0-mcp.service'
APP = Path('/opt/mem0-mcp/app')
PYTHON = '/opt/mem0-mcp/.venv/bin/python'


def run(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout)


def identity() -> dict[str, str]:
    result = run(['systemctl', 'show', SERVICE, '--property=MainPID', '--property=ActiveEnterTimestampMonotonic'])
    return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)


result: dict[str, object] = {'version': '0.1.0-rc3', 'before': identity()}
if result['before'].get('MainPID') in ('0', None):
    raise SystemExit('Refusing restart verification: MCP must initially be running')

run(['systemctl', 'stop', SERVICE], timeout=75)
backup_error = None
try:
    backup = run([PYTHON, '-I', str(APP / 'backup_engine.py')], timeout=120)
    result['backup'] = json.loads(backup.stdout)
except (subprocess.SubprocessError, ValueError, OSError) as error:
    backup_error = type(error).__name__
finally:
    run(['systemctl', 'start', SERVICE], timeout=30)

ready = run([PYTHON, '-I', str(APP / 'wait_ready.py')], timeout=960)
result['health_after'] = json.loads(ready.stdout)
result['after'] = identity()
result['process_changed'] = result['before'] != result['after']
result['backup_error_type'] = backup_error
result['completed_at_unix'] = int(time.time())
print(json.dumps(result))
raise SystemExit(0 if backup_error is None and result['process_changed'] else 1)
