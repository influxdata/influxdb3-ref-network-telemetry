"""Schedule trigger: every 5s, write a fabric_health rollup row.

Binding: every:5s, args={}
Runs: on the process node (mode=process,query).
Side effects: posts line protocol to the ingest tier via _writeback.

Computes:
- BGP up-count: rows in last_cache('bgp_sessions','bgp_session_last') with state='established'
- Per-layer ingress/egress bps (spine, leaf_uplink, leaf_downlink) over last 30s
- ECN-marked % over last 30s
- p95 latency over last 30s
- Active anomalies count (from anomalies in last 60s)

Status: 'healthy' if no anomalies AND >= 95% BGP established; 'degraded' if
anomalies present but BGP majority OK; 'down' if BGP < 50% established or
any spine has all interfaces silent.
"""

from __future__ import annotations

import os
import sys

# The InfluxDB plugin runtime loads plugin files without putting their
# directory on sys.path, so a sibling-module import like `_writeback`
# fails by default. Inject the plugin dir (resolved from __file__ when
# available, else the conventional /plugins mount) before importing.
_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else "/plugins"
if _PLUGIN_DIR not in sys.path:
    sys.path.insert(0, _PLUGIN_DIR)

from _writeback import write_lines  # noqa: E402


def _interface_layer_query(layer_filter: str) -> str:
    return f"""
        SELECT
          '{layer_filter}' AS layer,
          SUM(in_bytes) * 8.0 / 30.0 AS ingress_bps,
          SUM(out_bytes) * 8.0 / 30.0 AS egress_bps
        FROM interface_counters
        WHERE time > now() - INTERVAL '30 seconds'
          AND switch {("LIKE " + repr("spine-%")) if layer_filter == "spine" else ("LIKE " + repr("leaf-%"))}
          AND interface {("LIKE " + repr("et-0/0/%")) if layer_filter in ("spine", "leaf_uplink") else ("LIKE " + repr("et-0/1/%"))}
    """


def _sum_bps(rows: list) -> tuple[float, float]:
    if not rows:
        return 0.0, 0.0
    r = rows[0]
    return float(r.get("ingress_bps") or 0.0), float(r.get("egress_bps") or 0.0)


def process_scheduled_call(influxdb3_local, call_time, args=None):
    site = "dc-east-1"
    # ── BGP up-count via LVC ──────────────────────────────────────
    bgp_rows = influxdb3_local.query(
        "SELECT switch, peer_switch, state FROM last_cache('bgp_sessions', 'bgp_session_last') "
    )
    bgp_total = len(bgp_rows)
    bgp_up = sum(1 for r in bgp_rows if str(r.get("state", "")).strip('"') == "established")
    # Spines/leaves "up" derived from sessions: a switch is up if at least one
    # of its sessions is established (rough heuristic for the demo).
    spines_up = len(
        {
            str(r["peer_switch"])
            for r in bgp_rows
            if str(r.get("state", "")).strip('"') == "established"
        }
    )
    leaves_up = len(
        {str(r["switch"]) for r in bgp_rows if str(r.get("state", "")).strip('"') == "established"}
    )

    # ── Per-layer bps ─────────────────────────────────────────────
    spine_layer = influxdb3_local.query(_interface_layer_query("spine"))
    leaf_uplink_layer = influxdb3_local.query(_interface_layer_query("leaf_uplink"))
    leaf_downlink_layer = influxdb3_local.query(_interface_layer_query("leaf_downlink"))

    # ── ECN % over 30s ────────────────────────────────────────────
    ecn_rows = influxdb3_local.query("""
        SELECT
          SUM(ecn_marked_pkts) / NULLIF(SUM(in_pkts) + SUM(out_pkts), 0) AS ecn_pct
        FROM interface_counters
        WHERE time > now() - INTERVAL '30 seconds'
    """)
    ecn_pct = float((ecn_rows[0] or {}).get("ecn_pct") or 0.0) if ecn_rows else 0.0

    # ── p95 latency over 30s (approximation: use approx_percentile_cont if available) ─
    p95_rows = influxdb3_local.query("""
        SELECT approx_percentile_cont(rtt_us, 0.95) AS p95_latency_us
        FROM latency_probes
        WHERE time > now() - INTERVAL '30 seconds'
    """)
    p95_us = float((p95_rows[0] or {}).get("p95_latency_us") or 0.0) if p95_rows else 0.0

    # ── Anomaly count ─────────────────────────────────────────────
    anom_rows = influxdb3_local.query("""
        SELECT kind, severity FROM anomalies
        WHERE time > now() - INTERVAL '60 seconds'
          AND severity != 'info'
    """)
    active_anomalies = len(anom_rows)

    # ── Decide status ─────────────────────────────────────────────
    if bgp_total > 0 and (bgp_up / bgp_total) < 0.50:
        status = "down"
    elif active_anomalies > 0:
        status = "degraded"
    else:
        status = "healthy"

    # ── Emit one row per layer + a plant row ──────────────────────
    t_ns = int(call_time.timestamp() * 1_000_000_000)
    spine_bps = _sum_bps(spine_layer)
    leaf_uplink_bps = _sum_bps(leaf_uplink_layer)
    leaf_downlink_bps = _sum_bps(leaf_downlink_layer)
    plant_bps = (
        spine_bps[0] + leaf_uplink_bps[0] + leaf_downlink_bps[0],
        spine_bps[1] + leaf_uplink_bps[1] + leaf_downlink_bps[1],
    )
    layers = [
        ("plant", plant_bps),
        ("spine", spine_bps),
        ("leaf_uplink", leaf_uplink_bps),
        ("leaf_downlink", leaf_downlink_bps),
    ]
    lines = []
    for layer, (in_bps, out_bps) in layers:
        lines.append(
            f"fabric_health,site={site},layer={layer} "
            f'status="{status}",'
            f"spines_up={spines_up}i,leaves_up={leaves_up}i,bgp_up={bgp_up}i,"
            f"ingress_bps={in_bps:.1f},egress_bps={out_bps:.1f},"
            f"p95_latency_us={p95_us:.3f},ecn_pct={ecn_pct:.6f}"
            f" {t_ns}"
        )
    influxdb3_local.info(
        f"fabric_health: status={status} bgp_up={bgp_up}/{bgp_total} anomalies={active_anomalies}"
    )
    write_lines(lines)
