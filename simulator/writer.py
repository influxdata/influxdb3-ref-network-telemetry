"""HTTP line-protocol writer for InfluxDB 3 with round-robin across N
ingest URLs and one-hop fallback on connection error.

The transport is injectable so unit tests can capture payloads and
simulate per-URL connection failures.
"""

from __future__ import annotations

from typing import Protocol

import httpx


class Transport(Protocol):
    def post(self, url: str, content: str, headers: dict[str, str]) -> None: ...


class _HttpxTransport:
    def __init__(self, timeout_s: float = 10.0) -> None:
        self._client = httpx.Client(timeout=timeout_s)

    def post(self, url: str, content: str, headers: dict[str, str]) -> None:
        r = self._client.post(url, content=content, headers=headers)
        r.raise_for_status()


class InfluxDB3Writer:
    def __init__(
        self,
        urls: list[str],
        database: str,
        token: str,
        batch_size: int = 1000,
        transport: Transport | None = None,
    ) -> None:
        if not urls:
            raise ValueError("urls must contain at least one base URL")
        self._endpoints = [
            f"{u.rstrip('/')}/api/v3/write_lp?db={database}&precision=nanosecond"
            for u in urls
        ]
        self._token = token
        self._batch_size = batch_size
        self._buf: list[str] = []
        self._transport: Transport = transport or _HttpxTransport()
        self._next_idx = 0

    def write(self, line: str) -> None:
        self._buf.append(line)
        if len(self._buf) >= self._batch_size:
            self.flush()

    def flush(self) -> None:
        if not self._buf:
            return
        payload = "\n".join(self._buf)
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "text/plain; charset=utf-8",
        }
        # Try each endpoint starting at the next round-robin slot, advancing
        # by one for the next call (or further on failure). One full sweep
        # over endpoints; raise the last error if all failed.
        n = len(self._endpoints)
        primary = self._next_idx
        last_err: Exception | None = None
        for offset in range(n):
            idx = (primary + offset) % n
            url = self._endpoints[idx]
            try:
                self._transport.post(url, payload, headers)
                self._next_idx = (idx + 1) % n
                self._buf.clear()
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
                continue
        # All endpoints failed
        assert last_err is not None
        raise last_err
