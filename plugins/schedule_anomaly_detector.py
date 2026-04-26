"""Schedule trigger: every 5s, scan for fabric anomalies, write detected.

Binding: every:5s, args={}
Runs: on the process node.
Side effects: writes anomaly rows via _writeback. In-process state
keeps "currently active" anomalies so heartbeat rows fire once per
minute (not per 5s tick) and a "cleared" row fires when an anomaly
resolves.

Detected anomaly kinds:
- high_util       — interface > 90% utilization sustained ≥ 30s
- bgp_flap        — > 3 state changes in 1 min for any session
- error_spike     — interface error rate Z-score > 3 vs prior 1h baseline
- ecmp_imbalance  — sibling spine-uplinks on a single leaf differ by > 30%
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta

# The InfluxDB plugin runtime loads plugin files without putting their
# directory on sys.path, so a sibling-module import like `_writeback`
# fails by default. Inject the plugin dir (resolved from __file__ when
# available, else the conventional /plugins mount) before importing.
_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else "/plugins"
if _PLUGIN_DIR not in sys.path:
    sys.path.insert(0, _PLUGIN_DIR)

from _writeback import write_lines  # noqa: E402

# (kind, switch, interface) -> last-emitted-time (datetime)
_active_anomalies: dict[tuple[str, str, str], datetime] = {}
HEARTBEAT_INTERVAL = timedelta(seconds=60)


@dataclass(frozen=True)
class AnomalyKey:
    kind: str
    switch: str
    interface: str  # may be the peer_switch for bgp_flap


def _emit(
    t_ns: int,
    kind: str,
    severity: str,
    switch: str,
    interface: str,
    reason: str,
    value: float,
    started_at_ns: int,
) -> str:
    return (
        f"anomalies,site=dc-east-1,severity={severity},kind={kind},"
        f"switch={switch},interface={interface} "
        f'reason="{reason}",value={value:.3f},started_at_ns={started_at_ns:.0f}'
        f" {t_ns}"
    )


def _detect_high_util(influxdb3_local) -> list[tuple[str, str, float]]:
    # Utilization := max(in_bps, out_bps) / capacity_bps. We compute bps by
    # taking the per-sample delta of the cumulative byte counters, multiplied
    # by 8 (bytes→bits), and dividing by the wall-clock seconds between
    # samples (in nanoseconds, so divide by 1e9 first to get seconds).
    # capacity_bps: 100 Gbps for spine and leaf-uplink (et-0/0/X), 25 Gbps
    # for leaf-downlink (et-0/1/X).
    rows = influxdb3_local.query("""
        SELECT switch, interface, MAX(util) AS max_util
        FROM (
          SELECT switch, interface,
            CASE WHEN dt_s > 0 THEN
              GREATEST(
                (in_bytes - prev_in_bytes) * 8.0 / dt_s,
                (out_bytes - prev_out_bytes) * 8.0 / dt_s
              ) / capacity_bps
            ELSE 0 END AS util
          FROM (
            SELECT switch, interface, in_bytes, out_bytes,
              LAG(in_bytes) OVER (PARTITION BY switch, interface ORDER BY time) AS prev_in_bytes,
              LAG(out_bytes) OVER (PARTITION BY switch, interface ORDER BY time) AS prev_out_bytes,
              EXTRACT(EPOCH FROM (time - LAG(time) OVER (PARTITION BY switch, interface ORDER BY time))) AS dt_s,
              CASE WHEN switch LIKE 'spine-%' OR interface LIKE 'et-0/0/%' THEN 100000000000.0 ELSE 25000000000.0 END AS capacity_bps
            FROM interface_counters
            WHERE time > now() - INTERVAL '30 seconds'
          )
        ) GROUP BY switch, interface
        HAVING MAX(util) > 0.90
    """)
    out = []
    for r in rows:
        if r.get("max_util") is None or r.get("switch") is None or r.get("interface") is None:
            continue
        out.append((str(r["switch"]), str(r["interface"]), float(r["max_util"])))
    return out


def _detect_bgp_flap(influxdb3_local) -> list[tuple[str, str, int]]:
    # Count state-change events per session in the last minute
    rows = influxdb3_local.query("""
        SELECT switch, peer_switch, COUNT(*) AS flap_count FROM (
          SELECT switch, peer_switch, state,
            LAG(state) OVER (PARTITION BY switch, peer_switch ORDER BY time) AS prev_state
          FROM bgp_sessions
          WHERE time > now() - INTERVAL '1 minute'
        ) WHERE state != prev_state AND prev_state IS NOT NULL
        GROUP BY switch, peer_switch
        HAVING COUNT(*) > 3
    """)
    out = []
    for r in rows:
        if r.get("flap_count") is None or r.get("switch") is None or r.get("peer_switch") is None:
            continue
        out.append((str(r["switch"]), str(r["peer_switch"]), int(r["flap_count"])))
    return out


def _detect_error_spike(influxdb3_local) -> list[tuple[str, str, float]]:
    rows = influxdb3_local.query("""
        SELECT switch, interface, z_score
        FROM (
          SELECT switch, interface, error_rate,
            (error_rate - AVG(error_rate) OVER (PARTITION BY switch, interface)) /
              NULLIF(STDDEV(error_rate) OVER (PARTITION BY switch, interface), 0) AS z_score
          FROM (
            SELECT switch, interface,
              SUM(in_errors) * 1.0 / NULLIF(SUM(in_pkts), 0) AS error_rate
            FROM interface_counters
            WHERE time > now() - INTERVAL '1 hour'
            GROUP BY switch, interface, date_bin(INTERVAL '30 seconds', time)
          )
        ) WHERE z_score > 3.0
    """)
    out = []
    for r in rows:
        if r.get("z_score") is None or r.get("switch") is None or r.get("interface") is None:
            continue
        out.append((str(r["switch"]), str(r["interface"]), float(r["z_score"])))
    return out


def _detect_ecmp_imbalance(influxdb3_local) -> list[tuple[str, str, float]]:
    rows = influxdb3_local.query("""
        SELECT switch AS leaf, sibling, MAX(diff) AS imbalance
        FROM (
          SELECT switch, interface AS sibling,
            ABS(SUM(in_bytes) - AVG(SUM(in_bytes)) OVER (PARTITION BY switch))
              / NULLIF(AVG(SUM(in_bytes)) OVER (PARTITION BY switch), 0) AS diff
          FROM interface_counters
          WHERE time > now() - INTERVAL '30 seconds'
            AND switch LIKE 'leaf-%'
            AND interface LIKE 'et-0/0/%'
          GROUP BY switch, interface
        )
        GROUP BY leaf, sibling
        HAVING MAX(diff) > 0.30
    """)
    out = []
    for r in rows:
        if r.get("imbalance") is None or r.get("leaf") is None or r.get("sibling") is None:
            continue
        out.append((str(r["leaf"]), str(r["sibling"]), float(r["imbalance"])))
    return out


def process_scheduled_call(influxdb3_local, call_time, args=None):
    detected: dict[AnomalyKey, tuple[str, float]] = {}

    for switch, interface, util in _detect_high_util(influxdb3_local):
        detected[AnomalyKey("high_util", switch, interface)] = (
            f"util={util:.2f}",
            util,
        )
    for switch, peer, flaps in _detect_bgp_flap(influxdb3_local):
        detected[AnomalyKey("bgp_flap", switch, peer)] = (
            f"flaps={flaps}/min",
            float(flaps),
        )
    for switch, interface, z in _detect_error_spike(influxdb3_local):
        detected[AnomalyKey("error_spike", switch, interface)] = (
            f"z_score={z:.2f}",
            z,
        )
    for leaf, sibling, imb in _detect_ecmp_imbalance(influxdb3_local):
        detected[AnomalyKey("ecmp_imbalance", leaf, sibling)] = (
            f"imbalance={imb:.2f}",
            imb,
        )

    t_ns = int(call_time.timestamp() * 1_000_000_000)
    lines: list[str] = []

    # New + heartbeat anomalies
    for key, (reason, value) in detected.items():
        last_emit = _active_anomalies.get((key.kind, key.switch, key.interface))
        if last_emit is None or call_time - last_emit >= HEARTBEAT_INTERVAL:
            severity = "critical" if key.kind in ("high_util", "bgp_flap") else "warning"
            started_ns = t_ns if last_emit is None else int(last_emit.timestamp() * 1e9)
            lines.append(
                _emit(
                    t_ns,
                    key.kind,
                    severity,
                    key.switch,
                    key.interface,
                    reason,
                    value,
                    started_ns,
                )
            )
            _active_anomalies[(key.kind, key.switch, key.interface)] = call_time

    # Cleared anomalies
    detected_keys = {(k.kind, k.switch, k.interface) for k in detected}
    cleared = [k for k in _active_anomalies if k not in detected_keys]
    for kind, switch, interface in cleared:
        lines.append(_emit(t_ns, kind, "info", switch, interface, "cleared", 0.0, 0))
        del _active_anomalies[(kind, switch, interface)]

    if lines:
        influxdb3_local.info(f"anomaly_detector: {len(lines)} rows ({len(detected)} active)")
        write_lines(lines)
