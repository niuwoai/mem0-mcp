"""Read only ownership and timestamps from the engine's locked vector store."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Protocol

PAGE_SIZE = 256
MAX_TIMESTAMP = 253402300799


class _Point(Protocol):
    payload: dict | None


class _Client(Protocol):
    def scroll(self, collection_name: str, *, offset: object, limit: int,
               with_payload: list[str], with_vectors: bool) -> tuple[list[_Point], object | None]: ...


class _Store(Protocol):
    client: _Client
    collection_name: str


def _seconds(value: object) -> int | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            value = stamp.timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    if type(value) in (int, float) and 0 <= value <= MAX_TIMESTAMP:
        return math.floor(value)
    return None


def scan(store: _Store, prefix: str, pattern: str | re.Pattern[str]) -> dict[str, dict]:
    if not isinstance(prefix, str) or not prefix:
        raise ValueError('Missing namespace owner prefix')
    result: dict[str, dict] = {}
    offset = None
    while True:
        rows, following = store.client.scroll(
            store.collection_name, offset=offset, limit=PAGE_SIZE, with_vectors=False,
            with_payload=['user_id', 'created_at', 'updated_at'])
        for row in rows:
            payload = row.payload or {}
            owner = payload.get('user_id')
            if not isinstance(owner, str) or not owner.startswith(prefix):
                continue
            name = owner[len(prefix):]
            if not re.fullmatch(pattern, name):
                continue
            entry = result.setdefault(name, {'count': 0, 'updated_at': None})
            entry['count'] += 1
            stamp = _seconds(payload.get('updated_at'))
            if stamp is None:
                stamp = _seconds(payload.get('created_at'))
            if stamp is not None and (entry['updated_at'] is None or stamp > entry['updated_at']):
                entry['updated_at'] = stamp
        if following is None:
            return result
        if following == offset:
            raise RuntimeError('Inventory scroll did not advance')
        offset = following
