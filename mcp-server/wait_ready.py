"""Bounded readiness wait, used after restarting our own new MCP service."""

import json
import time
import urllib.request

for attempt in range(900):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=5) as response:
            health = json.load(response)
        if health.get('ready') and health.get('app_version') == '0.1.0-rc3':
            print(json.dumps(health))
            break
    except OSError:
        pass  # Startup retry is bounded; the final failure is explicit below.
    if attempt == 899:
        raise SystemExit('Mem0 MCP failed to become ready after startup prompt warmup')
    time.sleep(1)
