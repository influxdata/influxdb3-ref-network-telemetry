"""Tier-2: congestion_hotspot triggers schedule_anomaly_detector to write a row."""

from __future__ import annotations

import subprocess
import time

import pytest

pytestmark = pytest.mark.scenario


def test_high_util_anomaly_fires(cluster_up, influx_query, repo_root):
    # Run the scenario via compose
    subprocess.run(
        [
            "docker",
            "compose",
            "--profile",
            "scenarios",
            "run",
            "--rm",
            "-e",
            "SCENARIO=congestion_hotspot",
            "scenarios",
        ],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    time.sleep(10)  # allow anomaly_detector's next 5s tick to fire
    rows = influx_query(
        "SELECT * FROM anomalies "
        "WHERE switch='leaf-07' AND interface='et-0/0/12' "
        "ORDER BY time DESC LIMIT 5"
    )
    assert any(r.get("kind") == "high_util" for r in rows), (
        f"expected at least one high_util anomaly; got: {rows}"
    )
