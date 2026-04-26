"""Shared cross-node write-back client used by schedule plugins.

Plugin runtime on a process-only (or process,query) node has no local
ingest path: `LineBuilder` + `influxdb3_local.write()` are not the
right tool when the node doesn't accept writes locally. Instead,
schedule plugins import `write_lines()` from this module and POST line
protocol back through an ingest node's HTTP API.

Configuration is read once from environment variables at module load:
- NT_INGEST_URLS — comma-separated ingest base URLs (e.g.,
  "http://nt-ingest-1:8181,http://nt-ingest-2:8181").
- NT_DB — target database (default "nt").
- NT_TOKEN_FILE — path to the JSON token file on the shared volume
  (default "/var/lib/influxdb3/.nt-operator-token").

Round-robin over the URLs by default; on connection error, try the
next URL once. If every URL fails, raise the last error to the caller
(the engine will log it).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable

import httpx

_INGEST_URLS = [
    u.strip() for u in os.environ.get("NT_INGEST_URLS", "").split(",") if u.strip()
] or ["http://nt-ingest-1:8181"]
_DB = os.environ.get("NT_DB", "nt")
_TOKEN_FILE = os.environ.get("NT_TOKEN_FILE", "/var/lib/influxdb3/.nt-operator-token")


def _read_token() -> str:
    with open(_TOKEN_FILE) as f:
        return json.load(f)["token"]


_TOKEN = _read_token() if os.path.exists(_TOKEN_FILE) else ""

_ENDPOINTS = [
    f"{u.rstrip('/')}/api/v3/write_lp?db={_DB}&precision=nanosecond" for u in _INGEST_URLS
]

_next_idx = 0
_client = httpx.Client(timeout=10.0)


def _post(url: str, content: str, headers: dict[str, str]) -> None:
    """Indirection point for tests to monkeypatch."""
    r = _client.post(url, content=content, headers=headers)
    r.raise_for_status()


def write_lines(lines: Iterable[str]) -> None:
    """POST a batch of line-protocol lines through the next ingest URL,
    falling back to the others on connection error."""
    global _next_idx, _TOKEN
    if not _TOKEN:
        # Token file may have appeared after module import.
        _TOKEN = _read_token()
    payload = "\n".join(lines)
    if not payload:
        return
    headers = {
        "Authorization": f"Bearer {_TOKEN}",
        "Content-Type": "text/plain; charset=utf-8",
    }
    n = len(_ENDPOINTS)
    primary = _next_idx
    last_err: Exception | None = None
    for offset in range(n):
        idx = (primary + offset) % n
        url = _ENDPOINTS[idx]
        try:
            _post(url, payload, headers)
            _next_idx = (idx + 1) % n
            return
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    assert last_err is not None
    raise last_err
