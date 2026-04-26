"""Unit-test schedule_anomaly_detector."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path


def _load_plugin():
    fake_wb = type(sys)("_writeback")
    fake_wb._writes: list[str] = []

    def _write_lines(lines):
        fake_wb._writes.extend(list(lines))

    fake_wb.write_lines = _write_lines
    sys.modules["_writeback"] = fake_wb

    p = Path(__file__).resolve().parents[2] / "plugins" / "schedule_anomaly_detector.py"
    spec = importlib.util.spec_from_file_location("schedule_anomaly_detector", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["schedule_anomaly_detector"] = mod
    spec.loader.exec_module(mod)
    # Reset module-level state for each test
    mod._active_anomalies = {}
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


def test_high_util_anomaly_fires(monkeypatch):
    mod, fake_wb = _load_plugin()
    fake = CannedInflux(
        {
            ("FROM interface_counters", "MAX"): [
                {"switch": "leaf-07", "interface": "et-0/0/12", "max_util": 0.94}
            ],
            "FROM bgp_sessions": [],
            ("FROM interface_counters", "z_score"): [],
            "GROUP BY leaf, sibling": [],
        }
    )
    mod.process_scheduled_call(fake, datetime.now(UTC))
    assert any("high_util" in lp for lp in fake_wb._writes)
    assert any("leaf-07" in lp and "et-0/0/12" in lp for lp in fake_wb._writes)


def test_high_util_does_not_re_fire_within_one_minute(monkeypatch):
    mod, fake_wb = _load_plugin()
    fake = CannedInflux(
        {
            ("FROM interface_counters", "MAX"): [
                {"switch": "leaf-07", "interface": "et-0/0/12", "max_util": 0.94}
            ],
            "FROM bgp_sessions": [],
            ("FROM interface_counters", "z_score"): [],
            "GROUP BY leaf, sibling": [],
        }
    )
    t = datetime(2026, 4, 26, 12, 0, 0, tzinfo=UTC)
    mod.process_scheduled_call(fake, t)
    fake_wb._writes.clear()
    from datetime import timedelta

    mod.process_scheduled_call(fake, t + timedelta(seconds=5))
    # No new row in the next 5s — heartbeat is per minute
    assert fake_wb._writes == []


def test_high_util_clears_when_resolved(monkeypatch):
    mod, fake_wb = _load_plugin()
    # First tick: anomaly active
    fake1 = CannedInflux(
        {
            ("FROM interface_counters", "MAX"): [
                {"switch": "leaf-07", "interface": "et-0/0/12", "max_util": 0.94}
            ],
            "FROM bgp_sessions": [],
            ("FROM interface_counters", "z_score"): [],
            "GROUP BY leaf, sibling": [],
        }
    )
    mod.process_scheduled_call(fake1, datetime(2026, 4, 26, 12, 0, 0, tzinfo=UTC))
    fake_wb._writes.clear()
    # Second tick: anomaly cleared (no high-util rows)
    fake2 = CannedInflux(
        {
            ("FROM interface_counters", "MAX"): [],
            "FROM bgp_sessions": [],
            ("FROM interface_counters", "z_score"): [],
            "GROUP BY leaf, sibling": [],
        }
    )
    mod.process_scheduled_call(fake2, datetime(2026, 4, 26, 12, 0, 5, tzinfo=UTC))
    # Cleared row written
    assert any('reason="cleared"' in lp for lp in fake_wb._writes)


def test_bgp_flap_anomaly_fires(monkeypatch):
    mod, fake_wb = _load_plugin()
    fake = CannedInflux(
        {
            ("FROM interface_counters", "MAX"): [],
            "FROM bgp_sessions": [{"switch": "leaf-12", "peer_switch": "spine-3", "flap_count": 4}],
            ("FROM interface_counters", "z_score"): [],
            "GROUP BY leaf, sibling": [],
        }
    )
    mod.process_scheduled_call(fake, datetime.now(UTC))
    assert any("bgp_flap" in lp for lp in fake_wb._writes)
