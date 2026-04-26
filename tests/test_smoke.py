"""Tier-3 smoke test: bring up the full 5-node cluster, verify plugins fire.

Requires: Docker, INFLUXDB3_ENTERPRISE_EMAIL set, license-validated
influxdb-data volume restored from CI artifact.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.smoke

REPO_ROOT = Path(__file__).resolve().parents[1]
INFLUX_URL = "http://127.0.0.1:8181"
UI_URL = "http://127.0.0.1:8080"


@pytest.fixture(scope="module")
def stack_up():
    if shutil.which("docker") is None:
        pytest.skip("docker not available")
    if not os.environ.get("INFLUXDB3_ENTERPRISE_EMAIL"):
        pytest.skip("INFLUXDB3_ENTERPRISE_EMAIL not set")
    subprocess.run(
        ["docker", "compose", "up", "-d"], cwd=REPO_ROOT, check=True, capture_output=True
    )
    try:
        deadline = time.time() + 300
        while time.time() < deadline:
            try:
                if httpx.get(f"{INFLUX_URL}/health", timeout=2).status_code in (200, 401):
                    break
            except Exception:
                pass
            time.sleep(2)
        else:
            pytest.fail("influxdb3-query /health never reached (license validation needed?)")
        time.sleep(30)  # let simulator + plugins do work
        yield
    finally:
        subprocess.run(
            ["docker", "compose", "down"], cwd=REPO_ROOT, check=False, capture_output=True
        )


def _query(sql: str) -> list[dict]:
    r = httpx.post(
        f"{INFLUX_URL}/api/v3/query_sql",
        json={"db": "nt", "q": sql, "format": "json"},
        timeout=10.0,
    )
    r.raise_for_status()
    return r.json() or []


def test_simulator_writing_interface_counters(stack_up):
    rows = _query(
        "SELECT COUNT(*) AS n FROM interface_counters WHERE time > now() - INTERVAL '1 minute'"
    )
    assert int(rows[0]["n"]) > 0


def test_lvc_returns_bgp_sessions(stack_up):
    rows = _query("SELECT COUNT(*) AS n FROM last_cache('bgp_sessions', 'bgp_session_last')")
    assert int(rows[0]["n"]) >= 100  # 128 sessions, allow slack for boot


def test_dvc_has_src_ips(stack_up):
    rows = _query("SELECT COUNT(*) AS n FROM distinct_cache('flow_records', 'src_ip_distinct')")
    assert int(rows[0]["n"]) > 50  # simulator generates many distinct IPs


def test_fabric_health_being_written_by_schedule_plugin(stack_up):
    rows = _query(
        "SELECT COUNT(*) AS n FROM fabric_health WHERE time > now() - INTERVAL '30 seconds'"
    )
    # 5s cadence × 30s × 4 layers = up to 24 rows; allow slack
    assert int(rows[0]["n"]) >= 6


def test_top_talkers_endpoint_reachable(stack_up):
    r = httpx.post(
        f"{INFLUX_URL}/api/v3/engine/top_talkers",
        json={"window_minutes": 5, "limit": 10},
        timeout=10.0,
    )
    assert r.status_code in (200, 401)


def test_ui_root_loads(stack_up):
    r = httpx.get(UI_URL, timeout=10.0)
    assert r.status_code == 200
    assert "Network Telemetry" in r.text or "fabric" in r.text.lower()
