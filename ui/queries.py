"""Named SQL queries the FastAPI backend runs against the query node.

The browser also runs SQL directly against the query node — but only one
query: the typeahead, which is a single SELECT against
distinct_cache('flow_records', 'src_ip_distinct'). That query is built
in JavaScript (see ui/static/app.js) so users can see the cache speed.
The two request plugins (top_talkers, src_ip_detail) handle anything
that warrants a composite payload.

This file is the documented teaching artifact for the SQL-via-FastAPI
path of the three-pattern dashboard.
"""

from __future__ import annotations


def fabric_state_sql() -> str:
    """Latest fabric_health row → drives the green/yellow/red banner.

    Used by: GET /partials/fabric_state -> _fabric_state.html
    """
    return """
        SELECT site, layer, status, spines_up, leaves_up, bgp_up,
               ingress_bps, egress_bps, p95_latency_us, ecn_pct
        FROM fabric_health
        WHERE layer = 'plant'
        ORDER BY time DESC
        LIMIT 1
    """


def kpi_row_sql() -> str:
    """Aggregate KPIs over the last minute for the 5 KPI tiles."""
    return """
        SELECT
          (SELECT SUM(in_bytes) * 8.0 / 60.0 FROM interface_counters
            WHERE switch LIKE 'spine-%' AND time > now() - INTERVAL '1 minute') AS ingress_bps,
          (SELECT SUM(out_bytes) * 8.0 / 60.0 FROM interface_counters
            WHERE switch LIKE 'spine-%' AND time > now() - INTERVAL '1 minute') AS egress_bps,
          (SELECT approx_percentile_cont(rtt_us, 0.95) FROM latency_probes
            WHERE time > now() - INTERVAL '1 minute') AS p95_latency_us,
          (SELECT COUNT(*) FROM flow_records
            WHERE time > now() - INTERVAL '1 minute') AS flows_last_minute,
          (SELECT
             SUM(ecn_marked_pkts) / NULLIF(SUM(in_pkts) + SUM(out_pkts), 0)
            FROM interface_counters
            WHERE time > now() - INTERVAL '1 minute') AS ecn_pct
    """


def throughput_chart_sql(minutes: int = 10) -> str:
    """Per-layer throughput in 5-second buckets for the stacked-area chart."""
    return f"""
        SELECT
          CASE
            WHEN switch LIKE 'spine-%' THEN 'spine'
            WHEN switch LIKE 'leaf-%' AND interface LIKE 'et-0/0/%' THEN 'leaf_uplink'
            WHEN switch LIKE 'leaf-%' AND interface LIKE 'et-0/1/%' THEN 'leaf_downlink'
            ELSE 'other'
          END AS layer,
          date_bin(INTERVAL '5 seconds', time) AS bucket,
          SUM(in_bytes + out_bytes) * 8.0 / 5.0 AS bps
        FROM interface_counters
        WHERE time > now() - INTERVAL '{minutes} minutes'
        GROUP BY layer, bucket
        ORDER BY bucket
    """


def anomalies_sql(window_minutes: int = 5, limit: int = 20) -> str:
    """Recent anomalies for the active-anomalies panel.

    Filters out severity='info' (the cleared rows) so the panel shows
    only currently-active anomalies. Time-window is short by design —
    the heartbeat cadence in schedule_anomaly_detector is 60s, so a
    5-minute window will only show actively-firing problems.
    """
    return f"""
        SELECT time, kind, severity, switch, interface, reason, value
        FROM anomalies
        WHERE time > now() - INTERVAL '{window_minutes} minutes'
          AND severity != 'info'
        ORDER BY time DESC
        LIMIT {limit}
    """
