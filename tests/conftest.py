"""Shared pytest fixtures.

Tier-2 scenario tests boot the multi-node compose via docker-compose
directly (not via the `testcontainers` library — multi-container
orchestration is easier with compose than wiring 5 individual
DockerContainer instances and their dependencies together).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INFLUX_URL = "http://127.0.0.1:8181"


def _docker_available() -> bool:
    return shutil.which("docker") is not None


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="module")
def cluster_up() -> Iterator[None]:
    """Bring the 5-node cluster up via docker compose. Skip if Docker unavailable
    or INFLUXDB3_ENTERPRISE_EMAIL not set (CI sets a maintainer email)."""
    if not _docker_available():
        pytest.skip("Docker not available")
    if not os.environ.get("INFLUXDB3_ENTERPRISE_EMAIL"):
        pytest.skip("INFLUXDB3_ENTERPRISE_EMAIL not set (CI must set it)")

    subprocess.run(
        ["docker", "compose", "up", "-d"], cwd=REPO_ROOT, check=True, capture_output=True
    )
    try:
        deadline = time.time() + 240
        while time.time() < deadline:
            try:
                if httpx.get(f"{INFLUX_URL}/health", timeout=2).status_code in (200, 401):
                    break
            except Exception:
                pass
            time.sleep(2)
        else:
            pytest.fail("influxdb3-query never became reachable")
        # Give init container time to finish (it depends on all 5 server services
        # being healthy, then runs trigger registration).
        time.sleep(15)
        yield
    finally:
        subprocess.run(
            ["docker", "compose", "down"], cwd=REPO_ROOT, check=False, capture_output=True
        )


def _query(sql: str) -> list[dict]:
    token_path = REPO_ROOT / ".test-token"
    token = token_path.read_text().strip() if token_path.exists() else ""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = httpx.post(
        f"{INFLUX_URL}/api/v3/query_sql",
        json={"db": "nt", "q": sql, "format": "json"},
        headers=headers,
        timeout=10.0,
    )
    r.raise_for_status()
    return r.json() or []


@pytest.fixture
def influx_query():
    return _query
