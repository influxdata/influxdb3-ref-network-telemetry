"""Tests for the line-protocol HTTP writer with round-robin + fallback."""

from __future__ import annotations

import pytest

from simulator.writer import InfluxDB3Writer


class _RecordingTransport:
    """Records every (url, content) pair. By default returns 200."""

    def __init__(self, fail_urls: set[str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fail_urls = fail_urls or set()

    def post(self, url: str, content: str, headers: dict[str, str]) -> None:
        self.calls.append((url, content))
        if url in self._fail_urls:
            raise ConnectionError(f"recording transport: refusing {url}")


def test_writer_batches_lines_until_flush():
    t = _RecordingTransport()
    w = InfluxDB3Writer(
        urls=["http://ingest-1:8181", "http://ingest-2:8181"],
        database="nt",
        token="tok",
        batch_size=3,
        transport=t,
    )
    w.write("m1,t=1 v=1 1")
    w.write("m1,t=1 v=2 2")
    assert t.calls == []
    w.write("m1,t=1 v=3 3")
    assert len(t.calls) == 1


def test_writer_round_robins_across_urls():
    t = _RecordingTransport()
    w = InfluxDB3Writer(
        urls=["http://ingest-1:8181", "http://ingest-2:8181"],
        database="nt",
        token="tok",
        batch_size=1,
        transport=t,
    )
    w.write("m1,t=1 v=1 1")
    w.write("m1,t=1 v=2 2")
    w.write("m1,t=1 v=3 3")
    w.write("m1,t=1 v=4 4")
    urls = [c[0] for c in t.calls]
    assert "ingest-1" in urls[0]
    assert "ingest-2" in urls[1]
    assert "ingest-1" in urls[2]
    assert "ingest-2" in urls[3]


def test_writer_falls_back_on_connection_error():
    t = _RecordingTransport(
        fail_urls={
            "http://ingest-1:8181/api/v3/write_lp?db=nt&precision=nanosecond",
        }
    )
    w = InfluxDB3Writer(
        urls=["http://ingest-1:8181", "http://ingest-2:8181"],
        database="nt",
        token="tok",
        batch_size=1,
        transport=t,
    )
    w.write("m1,t=1 v=1 1")
    # First call to ingest-1 fails, fallback succeeds on ingest-2
    assert len(t.calls) == 2
    assert "ingest-1" in t.calls[0][0]
    assert "ingest-2" in t.calls[1][0]


def test_writer_raises_when_both_targets_fail():
    t = _RecordingTransport(
        fail_urls={
            "http://ingest-1:8181/api/v3/write_lp?db=nt&precision=nanosecond",
            "http://ingest-2:8181/api/v3/write_lp?db=nt&precision=nanosecond",
        }
    )
    w = InfluxDB3Writer(
        urls=["http://ingest-1:8181", "http://ingest-2:8181"],
        database="nt",
        token="tok",
        batch_size=1,
        transport=t,
    )
    with pytest.raises(ConnectionError):
        w.write("m1,t=1 v=1 1")


def test_writer_flush_is_noop_when_empty():
    t = _RecordingTransport()
    w = InfluxDB3Writer(
        urls=["http://ingest-1:8181"],
        database="nt",
        token="tok",
        batch_size=10,
        transport=t,
    )
    w.flush()
    assert t.calls == []
