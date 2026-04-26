"""Simulator configuration loaded from environment variables.

Multi-node specific: SIM_INGEST_URLS is a comma-separated list of base
URLs (no path); the writer round-robins across them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    ingest_urls: list[str]
    database: str
    token: str
    site: str
    rate_hz: float
    seed: int
    spines: int
    leaves: int
    servers_per_leaf: int
    flow_records_per_sec: int
    duration_s: float | None


def _load_token() -> str:
    if "INFLUXDB3_TOKEN" in os.environ:
        return os.environ["INFLUXDB3_TOKEN"]
    path = os.environ.get("INFLUX_TOKEN_FILE", "/tokens/.nt-operator-token")
    with open(path) as f:
        return json.load(f)["token"]


def load() -> Config:
    urls_csv = os.environ.get(
        "SIM_INGEST_URLS",
        "http://nt-ingest-1:8181,http://nt-ingest-2:8181",
    )
    urls = [u.strip() for u in urls_csv.split(",") if u.strip()]
    return Config(
        ingest_urls=urls,
        database=os.environ.get("INFLUX_DB", "nt"),
        token=_load_token(),
        site=os.environ.get("SIM_SITE", "dc-east-1"),
        rate_hz=float(os.environ.get("SIM_RATE_HZ", "1.0")),
        seed=int(os.environ.get("SIM_SEED", "42")),
        spines=int(os.environ.get("SIM_SPINES", "8")),
        leaves=int(os.environ.get("SIM_LEAVES", "16")),
        servers_per_leaf=int(os.environ.get("SIM_SERVERS_PER_LEAF", "48")),
        flow_records_per_sec=int(os.environ.get("SIM_FLOW_RECORDS_PER_SEC", "5000")),
        duration_s=float(os.environ["SIM_DURATION_S"]) if "SIM_DURATION_S" in os.environ else None,
    )
