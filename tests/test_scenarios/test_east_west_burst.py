"""Tier-2: east_west_burst populates the DVC and the detail plugin returns the IP."""

from __future__ import annotations

import subprocess
import time

import httpx
import pytest

pytestmark = pytest.mark.scenario


def test_typeahead_finds_burst_source_via_dvc(cluster_up, influx_query, repo_root):
    subprocess.run(
        [
            "docker",
            "compose",
            "--profile",
            "scenarios",
            "run",
            "--rm",
            "-e",
            "SCENARIO=east_west_burst",
            "scenarios",
        ],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    time.sleep(2)
    # Typeahead via the DVC TVF
    rows = influx_query(
        "SELECT src_ip FROM distinct_cache('flow_records', 'src_ip_distinct') "
        "WHERE src_ip LIKE '10.4%' LIMIT 50"
    )
    src_ips = [r["src_ip"] for r in rows]
    assert "10.4.7.91" in src_ips


def test_src_ip_detail_returns_payload_for_burst_source(cluster_up, repo_root):
    # Read token from the validated volume
    res = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "influxdb3-query",
            "cat",
            "/var/lib/influxdb3/.nt-token-plain",
        ],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    token = res.stdout.strip()
    r = httpx.post(
        "http://127.0.0.1:8181/api/v3/engine/src_ip_detail",
        json={"src_ip": "10.4.7.91"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=10.0,
    )
    r.raise_for_status()
    body = r.json()
    if "body" in body and "src_ip" in body.get("body", {}):
        body = body["body"]
    assert body["src_ip"] == "10.4.7.91"
    assert "sparkline" in body
    assert "top_destinations" in body
