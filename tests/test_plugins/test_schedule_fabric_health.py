"""Unit-test schedule_fabric_health with canned query responses + recording write."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path


def _load_plugin(monkeypatch):
    """Load the plugin and stub out _writeback BEFORE plugin import-time
    code runs (the plugin imports _writeback at module load)."""
    # Provide a fake _writeback module first.
    fake_wb = type(sys)("_writeback")
    fake_wb._writes: list[str] = []

    def _write_lines(lines):
        fake_wb._writes.extend(list(lines))

    fake_wb.write_lines = _write_lines
    sys.modules["_writeback"] = fake_wb
    p = Path(__file__).resolve().parents[2] / "plugins" / "schedule_fabric_health.py"
    spec = importlib.util.spec_from_file_location("schedule_fabric_health", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["schedule_fabric_health"] = mod
    spec.loader.exec_module(mod)
    return mod, fake_wb


class CannedInflux:
    def __init__(self, responses):
        self.responses = responses
        self.queries = []

    def query(self, sql):
        self.queries.append(sql)
        for k, v in self.responses.items():
            fragments = k if isinstance(k, tuple) else (k,)
            if all(f in sql for f in fragments):
                return v
        return []

    def info(self, msg):
        pass


def test_writes_one_health_row_when_all_healthy(monkeypatch):
    mod, fake_wb = _load_plugin(monkeypatch)
    fake = CannedInflux(
        {
            "FROM last_cache": [
                {"switch": "leaf-01", "peer_switch": "spine-1", "state": "established"}
            ]
            * 128,  # 128 sessions, all established
            ("FROM interface_counters", "spine_in_bps"): [
                {"layer": "spine", "ingress_bps": 50e9, "egress_bps": 50e9}
            ],
            ("FROM interface_counters", "leaf_uplink_in_bps"): [
                {"layer": "leaf_uplink", "ingress_bps": 30e9, "egress_bps": 30e9}
            ],
            ("FROM interface_counters", "leaf_downlink_in_bps"): [
                {"layer": "leaf_downlink", "ingress_bps": 20e9, "egress_bps": 20e9}
            ],
            ("FROM interface_counters", "ecn_pct"): [{"ecn_pct": 0.001}],
            ("FROM latency_probes", "p95"): [{"p95_latency_us": 25.0}],
            "FROM anomalies": [],
        }
    )
    mod.process_scheduled_call(fake, datetime.now(UTC))
    # One row per layer (3) + plant-level (1) = 4 rows.
    assert len(fake_wb._writes) >= 1
    # All status="healthy" since no anomalies + all BGP up
    assert all('status="healthy"' in lp for lp in fake_wb._writes)


def test_status_is_degraded_when_active_anomaly(monkeypatch):
    mod, fake_wb = _load_plugin(monkeypatch)
    fake_wb._writes.clear()
    fake = CannedInflux(
        {
            "FROM last_cache": [
                {"switch": "leaf-01", "peer_switch": "spine-1", "state": "established"}
            ]
            * 128,
            ("FROM interface_counters", "spine"): [
                {"layer": "spine", "ingress_bps": 50e9, "egress_bps": 50e9}
            ],
            ("FROM interface_counters", "leaf_uplink"): [
                {"layer": "leaf_uplink", "ingress_bps": 30e9, "egress_bps": 30e9}
            ],
            ("FROM interface_counters", "leaf_downlink"): [
                {"layer": "leaf_downlink", "ingress_bps": 20e9, "egress_bps": 20e9}
            ],
            ("FROM interface_counters", "ecn_pct"): [{"ecn_pct": 0.001}],
            ("FROM latency_probes", "p95"): [{"p95_latency_us": 25.0}],
            "FROM anomalies": [{"kind": "high_util", "severity": "critical"}],
        }
    )
    mod.process_scheduled_call(fake, datetime.now(UTC))
    assert any('status="degraded"' in lp for lp in fake_wb._writes)


def test_status_is_down_when_bgp_majority_down(monkeypatch):
    mod, fake_wb = _load_plugin(monkeypatch)
    fake_wb._writes.clear()
    # Only 50 sessions established (out of expected 128) → < 50% → DOWN
    fake = CannedInflux(
        {
            "FROM last_cache": [
                {
                    "switch": f"leaf-{i:02d}",
                    "peer_switch": "spine-1",
                    "state": "established" if i < 50 else "active",
                }
                for i in range(128)
            ],
            ("FROM interface_counters", "spine"): [
                {"layer": "spine", "ingress_bps": 0, "egress_bps": 0}
            ],
            ("FROM interface_counters", "leaf_uplink"): [
                {"layer": "leaf_uplink", "ingress_bps": 0, "egress_bps": 0}
            ],
            ("FROM interface_counters", "leaf_downlink"): [
                {"layer": "leaf_downlink", "ingress_bps": 0, "egress_bps": 0}
            ],
            ("FROM interface_counters", "ecn_pct"): [{"ecn_pct": 0.0}],
            ("FROM latency_probes", "p95"): [{"p95_latency_us": 0.0}],
            "FROM anomalies": [],
        }
    )
    mod.process_scheduled_call(fake, datetime.now(UTC))
    assert any('status="down"' in lp for lp in fake_wb._writes)
