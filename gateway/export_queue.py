"""Owner-only audit trail and bounded, single-worker export queue."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

import httpx

from access import NAMESPACE

FORMATS = {
    "json": "application/json",
    "jsonl": "application/x-ndjson",
    "md": "text/markdown",
    "csv": "text/csv",
    "zip": "application/zip",
}
FIELDS = {"id", "created_at", "updated_at", "metadata", "vector"}
DEFAULT_FIELDS = ["id", "created_at", "updated_at"]
LIFETIME = 86400
QUEUE_LIMIT = 8
PAGE = 50
CHUNK = 65536
CLEAN_INTERVAL = 60


class Operations:
    def __init__(self, path: Path, upstream: httpx.Client, headers: dict[str, str]):
        self.path = path
        self.files = path.parent / "exports"
        self.files.mkdir(mode=0o700, exist_ok=True)
        self.upstream = upstream
        self.headers = headers
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.worker = threading.Thread(target=self._work, name="snapshot", daemon=True)

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def audit(
        self,
        action: str,
        status: int,
        namespace: str | None = None,
        token_id: str | None = None,
    ) -> None:
        # Callers supply constant route labels, never request bodies or headers.
        with self.db() as db:
            db.execute(
                "INSERT INTO audit_logs(action,status,namespace,token_id) VALUES (?,?,?,?)",
                (action, status, namespace, token_id),
            )

    def events(self, before: int | None, action: str | None) -> dict:
        query = "SELECT id,action,namespace,token_id,status,created_at FROM audit_logs WHERE id < ?"
        args: list = [before if before is not None else 2**63 - 1]
        if action:
            query += " AND action=?"
            args.append(action)
        with self.db() as db:
            rows = db.execute(
                query + " ORDER BY id DESC LIMIT ?", (*args, PAGE + 1)
            ).fetchall()
        return {
            "events": [dict(row) for row in rows[:PAGE]],
            "next": rows[PAGE - 1]["id"] if len(rows) > PAGE else None,
        }

    def start(self) -> None:
        # The deployment has a single gateway process. Interrupted jobs can be retried.
        with self.db() as db:
            for row in db.execute("SELECT id FROM export_jobs WHERE status='running'"):
                self._discard(row["id"])
            db.execute(
                "UPDATE export_jobs SET status='failed',updated_at=unixepoch() WHERE status='running'"
            )
        self.cleanup()
        self.worker.start()

    def close(self) -> None:
        self.stop.set()
        self.wake.set()
        self.worker.join(timeout=5)

    def _discard(self, ident: str) -> None:
        safe_id = str(uuid.UUID(ident))
        for suffix in (".part", ".ready"):
            (self.files / (safe_id + suffix)).unlink(missing_ok=True)

    def cleanup(self) -> None:
        with self.db() as db:
            rows = db.execute(
                "SELECT id FROM export_jobs WHERE status='done' AND updated_at<=unixepoch()-?",
                (LIFETIME,),
            ).fetchall()
            for row in rows:
                self._discard(row["id"])
            db.executemany(
                "UPDATE export_jobs SET status='expired',updated_at=unixepoch() WHERE id=?",
                [(r["id"],) for r in rows],
            )

    def enqueue(self, data: dict, labels: dict[str, str]) -> str:
        names, fmt = data.get("namespaces"), data.get("format")
        fields = data.get("fields", DEFAULT_FIELDS)
        if (
            not isinstance(names, list)
            or not isinstance(fmt, str)
            or fmt not in FORMATS
            or any(not isinstance(n, str) or not NAMESPACE.fullmatch(n) for n in names)
            or not isinstance(fields, list)
            or any(not isinstance(f, str) or f not in FIELDS for f in fields)
        ):
            raise ValueError("invalid_export")
        options = {
            "format": fmt,
            "namespaces": sorted(set(names)),
            "fields": sorted(set(fields)),
            "labels": {k: v for k, v in labels.items() if not names or k in names},
        }
        ident = str(uuid.uuid4())
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute(
                "SELECT COUNT(1) FROM export_jobs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            if count >= QUEUE_LIMIT:
                raise ValueError("queue_full")
            db.execute(
                "INSERT INTO export_jobs(id,options,status) VALUES (?,?,'queued')",
                (ident, json.dumps(options)),
            )
        self.wake.set()
        return ident

    def retry(self, ident: str) -> str:
        with self.db() as db:
            row = db.execute(
                "SELECT options FROM export_jobs WHERE id=? AND status IN ('failed','expired')",
                (ident,),
            ).fetchone()
        if not row:
            raise ValueError("not_retryable")
        options = json.loads(row[0])
        return self.enqueue(options, options["labels"])

    def jobs(self) -> list[dict]:
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute("""SELECT id,status,progress,created_at,
                json_extract(options,'$.format') AS format FROM export_jobs ORDER BY rowid DESC LIMIT 100""")
            ]

    def download(self, ident: str) -> tuple[Path, str] | None:
        with self.db() as db:
            row = db.execute(
                """SELECT options FROM export_jobs WHERE id=? AND status='done'
                                AND updated_at>unixepoch()-?""",
                (ident, LIFETIME),
            ).fetchone()
        if not row:
            return None
        result = self.files / (str(uuid.UUID(ident)) + ".ready")
        return (result, json.loads(row[0])["format"]) if result.is_file() else None

    def _update(self, ident: str, status: str, progress: int) -> None:
        with self.db() as db:
            db.execute(
                "UPDATE export_jobs SET status=?,progress=?,updated_at=unixepoch() WHERE id=?",
                (status, progress, ident),
            )

    def _generate(self, ident: str, options: dict) -> None:
        self._update(ident, "running", 1)
        path = self.files / (ident + ".part")
        with self.upstream.stream(
            "POST", "/internal/data/generate", headers=self.headers, json=options
        ) as response:
            response.raise_for_status()
            size = int(response.headers["content-length"])
            progress = 1
            with os.fdopen(
                os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as out:
                for chunk in response.iter_bytes(CHUNK):
                    if self.stop.is_set():
                        raise InterruptedError("shutdown")
                    out.write(chunk)
                    percent = min(99, int(out.tell() * 100 / max(1, size)))
                    if percent > progress:
                        progress = percent
                        self._update(ident, "running", percent)
                if out.tell() != size:
                    raise IOError("incomplete export")
        path.replace(self.files / (ident + ".ready"))
        self._update(ident, "done", 100)

    def _work(self) -> None:
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.cleanup()
                with self.db() as db:
                    row = db.execute(
                        "SELECT id,options FROM export_jobs WHERE status='queued' ORDER BY rowid LIMIT 1"
                    ).fetchone()
                if row:
                    ident = str(uuid.UUID(row["id"]))
                    try:
                        self._generate(ident, json.loads(row["options"]))
                        self.audit("exports.complete", 200)
                    except Exception as exc:
                        logging.error("snapshot failed: %s", type(exc).__name__)
                        self._update(ident, "failed", 0)
                        self._discard(ident)
                        self.audit("exports.failed", 502)
                    continue
            except (sqlite3.Error, OSError, ValueError) as exc:
                logging.error("queue unavailable: %s", type(exc).__name__)
            self.wake.wait(CLEAN_INTERVAL)
