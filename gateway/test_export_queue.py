"""Exercise restart recovery, queue bounds and private downloads independently."""

import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from export_queue import Operations, QUEUE_LIMIT


@pytest.fixture
def ops(tmp_path: Path):
    path = tmp_path / "access.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        for migration in sorted(
            Path(__file__).with_name("migrations").glob("*.up.sql")
        ):
            db.execute(migration.read_text())

    def fixture(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/internal/data/generate"
        return httpx.Response(200, content=b"row\n" * 50000)

    with httpx.Client(
        base_url="http://localhost", transport=httpx.MockTransport(fixture)
    ) as http:
        yield Operations(path, http, {})


def test_recover_interrupted_export(ops: Operations) -> None:
    ident = ops.enqueue({"format": "csv", "namespaces": ["work"]}, {"work": "Office"})
    ops._update(ident, "running", 30)
    partial = ops.files / (ident + ".part")
    partial.touch(mode=0o600)
    ops.start()
    try:
        assert not partial.exists()
        assert ops.jobs()[0]["status"] == "failed"
        retried = ops.retry(ident)
        for _ in range(100):
            if ops.download(retried):
                break
            time.sleep(0.01)
        path, fmt = ops.download(retried)
        assert fmt == "csv" and path.stat().st_size == 200000
        assert path.stat().st_mode & 0o777 == 0o600
        assert ops.jobs()[0]["progress"] == 100
        assert ops.download(ident) is None
        assert ops.download(str(uuid.uuid4())) is None
        with pytest.raises(ValueError):
            ops.retry(retried)
    finally:
        ops.close()


def test_queue_capacity(ops: Operations) -> None:
    for _ in range(QUEUE_LIMIT):
        ops.enqueue({"format": "zip", "namespaces": []}, {})
    with pytest.raises(ValueError, match="queue_full"):
        ops.enqueue({"format": "zip", "namespaces": []}, {})


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "exe"},
        {"fields": ["unknown"]},
        {"namespaces": ["../group"]},
        {"namespaces": None},
        {"fields": [{}]},
        {"format": []},
    ],
)
def test_invalid_export_input(ops: Operations, changes: dict) -> None:
    with pytest.raises(ValueError):
        ops.enqueue({"format": "csv", "namespaces": ["work"]} | changes, {})
    assert not ops.jobs()
