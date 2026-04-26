"""Tests for network-telemetry domain signals."""

from __future__ import annotations

import ipaddress

from simulator.signals import (
    BGPSession,
    FlowRecord,
    InterfaceCounters,
    LatencyProbe,
    build_fabric,
)


def _strip_type_suffix(v: str) -> str:
    # Line protocol integer fields end in "i" (e.g., "12345i"). Strip that
    # suffix so int(...) parses cleanly. Strings are quoted so unaffected.
    if len(v) > 1 and v[-1] in ("i", "u") and v[:-1].lstrip("-").isdigit():
        return v[:-1]
    return v


def _parse_line(lp: str) -> tuple[str, dict[str, str], dict[str, str], int]:
    measurement_and_tags, rest = lp.split(" ", 1)
    fields_and_ts = rest.rsplit(" ", 1)
    fields_str, ts_str = fields_and_ts[0], fields_and_ts[1]
    parts = measurement_and_tags.split(",")
    measurement = parts[0]
    tags = dict(p.split("=", 1) for p in parts[1:])
    raw_fields = dict(p.split("=", 1) for p in fields_str.split(","))
    fields = {k: _strip_type_suffix(v) for k, v in raw_fields.items()}
    return measurement, tags, fields, int(ts_str)


def test_interface_counters_emits_one_line_per_tick():
    ic = InterfaceCounters(
        site="dc-east-1",
        switch="leaf-01",
        interface="et-0/0/1",
        capacity_bps=100_000_000_000,
        seed=1,
    )
    lines = ic.tick(t_seconds=0.0, t_ns=1_000_000_000)
    assert len(lines) == 1
    m, tags, fields, ts = _parse_line(lines[0])
    assert m == "interface_counters"
    assert tags["switch"] == "leaf-01"
    assert tags["interface"] == "et-0/0/1"
    assert "in_bytes" in fields and "out_bytes" in fields
    assert "ecn_marked_pkts" in fields and "pfc_pause_frames" in fields
    assert ts == 1_000_000_000


def test_interface_counters_can_be_overdriven_to_high_utilization():
    ic = InterfaceCounters(
        site="dc-east-1",
        switch="leaf-07",
        interface="et-0/0/12",
        capacity_bps=100_000_000_000,
        seed=1,
    )
    ic.set_utilization(0.94)
    samples = []
    for i in range(5):
        lines = ic.tick(t_seconds=float(i), t_ns=i * 1_000_000_000)
        m, tags, fields, _ = _parse_line(lines[0])
        samples.append(int(fields["in_bytes"]))
    avg_bps = (samples[-1] - samples[0]) / 4 * 8
    # 0.94 × 100Gbps = 94Gbps; allow ±5% noise
    assert 89e9 <= avg_bps <= 99e9


def test_bgp_session_emits_state_and_prefix_count():
    s = BGPSession(site="dc-east-1", switch="leaf-01", peer_switch="spine-1", seed=1)
    lines = s.tick(t_seconds=0.0, t_ns=1_000_000_000)
    assert len(lines) == 1
    m, tags, fields, _ = _parse_line(lines[0])
    assert m == "bgp_sessions"
    assert tags["switch"] == "leaf-01" and tags["peer_switch"] == "spine-1"
    assert fields["state"] == '"established"'
    assert int(fields["prefixes_received"]) > 0


def test_bgp_session_can_be_flapped():
    s = BGPSession(site="dc-east-1", switch="leaf-01", peer_switch="spine-1", seed=1)
    s.set_state("active")
    _, _, fields, _ = _parse_line(s.tick(0.0, 1)[0])
    assert fields["state"] == '"active"'


def test_flow_record_emits_realistic_row():
    rng_seed = 42
    fr = FlowRecord(site="dc-east-1", seed=rng_seed)
    lines = fr.emit_one(t_ns=1_000_000_000)
    assert len(lines) == 1
    m, tags, fields, _ = _parse_line(lines[0])
    assert m == "flow_records"
    # Both endpoints must be valid IPs
    ipaddress.ip_address(tags["src_ip"])
    ipaddress.ip_address(tags["dst_ip"])
    assert tags["src_switch"].startswith(("leaf-", "spine-"))
    assert int(fields["bytes"]) > 0


def test_flow_record_can_be_skewed_to_a_hot_source():
    fr = FlowRecord(site="dc-east-1", seed=42)
    fr.set_hot_source("10.4.7.91", weight=10.0)
    src_ips = []
    for i in range(5000):
        m, tags, _, _ = _parse_line(fr.emit_one(t_ns=i)[0])
        src_ips.append(tags["src_ip"])
    hot_count = src_ips.count("10.4.7.91")
    # With weight 10× and the default IP pool, the hot source should be a
    # very large minority.
    assert hot_count > 1000


def test_latency_probe_emits_rtt_in_microseconds():
    lp = LatencyProbe(site="dc-east-1", src_switch="leaf-01", dst_switch="leaf-02", seed=1)
    lines = lp.tick(t_seconds=0.0, t_ns=1_000_000_000)
    assert len(lines) == 1
    m, _, fields, _ = _parse_line(lines[0])
    assert m == "latency_probes"
    rtt = float(fields["rtt_us"])
    # Inside-fabric latencies are sub-millisecond
    assert 1.0 <= rtt <= 200.0


def test_build_fabric_creates_24_switches():
    fabric = build_fabric(site="dc-east-1", spines=8, leaves=16, servers_per_leaf=48, seed=42)
    assert len(fabric.switches) == 24
    spines = [s for s in fabric.switches if s.role == "spine"]
    leaves = [s for s in fabric.switches if s.role == "leaf"]
    assert len(spines) == 8
    assert len(leaves) == 16


def test_fabric_has_full_mesh_bgp_sessions():
    fabric = build_fabric(site="dc-east-1", spines=8, leaves=16, servers_per_leaf=48, seed=42)
    # Each leaf has a session to every spine: 16 × 8 = 128
    assert len(fabric.bgp_sessions) == 128


def test_fabric_has_correct_interface_count():
    fabric = build_fabric(site="dc-east-1", spines=8, leaves=16, servers_per_leaf=48, seed=42)
    # 8 spines × 16 leaf-facing ports = 128
    # 16 leaves × (8 spine-uplinks + 48 server-downlinks) = 16 × 56 = 896
    # Total: 128 + 896 = 1024
    assert len(fabric.interfaces) == 1024


def test_fabric_tick_returns_lines_from_all_signals():
    fabric = build_fabric(site="dc-east-1", spines=8, leaves=16, servers_per_leaf=48, seed=42)
    lines = fabric.tick(t_seconds=0.0, t_ns=1_000_000_000, flow_count=50)
    # 1024 interfaces + 128 BGP sessions + 64 latency pairs + 50 flow records
    assert len(lines) == 1024 + 128 + 64 + 50
