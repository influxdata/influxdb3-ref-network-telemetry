"""Shared helpers for scenario scripts.

Scenarios open the same multi-ingest writer the simulator uses, then
synthesize line protocol directly. They run in parallel with the
running simulator — both write streams land in InfluxDB; the plugins
react to whichever rows match their detection patterns.
"""

from __future__ import annotations

import sys
import time

from simulator.config import load
from simulator.writer import InfluxDB3Writer


def open_writer() -> InfluxDB3Writer:
    cfg = load()
    return InfluxDB3Writer(
        urls=cfg.ingest_urls,
        database=cfg.database,
        token=cfg.token,
        batch_size=200,
    )


def announce(step_no: int, message: str) -> None:
    print(f"[scenario step {step_no}] {message}", flush=True)


def fail(message: str) -> None:
    print(f"[scenario] FAIL: {message}", file=sys.stderr, flush=True)
    sys.exit(1)


def now_ns() -> int:
    return int(time.time() * 1_000_000_000)


def sleep(seconds: float) -> None:
    time.sleep(seconds)
