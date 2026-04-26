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
    """Aggregate KPIs over the last minute for the 5 KPI tiles.

    interface_counters fields (in_bytes, out_bytes, in_pkts, out_pkts,
    ecn_marked_pkts, pfc_pause_frames) are cumulative counters that the
    simulator increments per tick. To get a real *rate* we have to
    compute (MAX - MIN) per (switch, interface) over the window, then
    aggregate. Plain SUM(in_bytes) sums the cumulative snapshots and
    inflates by a factor of seconds-running.
    """
    return """
        WITH spine_deltas AS (
          SELECT switch, interface,
                 MAX(in_bytes)  - MIN(in_bytes)  AS d_in,
                 MAX(out_bytes) - MIN(out_bytes) AS d_out,
                 MAX(in_pkts)   - MIN(in_pkts)   AS d_in_pkts,
                 MAX(out_pkts)  - MIN(out_pkts)  AS d_out_pkts,
                 MAX(ecn_marked_pkts) - MIN(ecn_marked_pkts) AS d_ecn
          FROM interface_counters
          WHERE switch LIKE 'spine-%' AND time > now() - INTERVAL '1 minute'
          GROUP BY switch, interface
        )
        SELECT
          (SELECT SUM(d_in)  * 8.0 / 60.0 FROM spine_deltas) AS ingress_bps,
          (SELECT SUM(d_out) * 8.0 / 60.0 FROM spine_deltas) AS egress_bps,
          (SELECT approx_percentile_cont(rtt_us, 0.95) FROM latency_probes
            WHERE time > now() - INTERVAL '1 minute') AS p95_latency_us,
          (SELECT COUNT(*) FROM flow_records
            WHERE time > now() - INTERVAL '1 minute') AS flows_last_minute,
          (SELECT SUM(d_ecn) / NULLIF(SUM(d_in_pkts) + SUM(d_out_pkts), 0)
             FROM spine_deltas) AS ecn_pct
    """


def throughput_chart_sql(minutes: int = 10, bucket_seconds: int = 15) -> str:
    """Per-layer throughput in `bucket_seconds`-second buckets for the chart.

    Per-interface delta within each bucket then summed by layer (see the
    rate-math note in `kpi_row_sql`). 15-second buckets are wide enough
    to absorb sample-boundary jitter (5 vs 6 1Hz samples per bucket
    causes ±20% noise at 5s; 14/15 vs 15/15 is just ±7% at 15s).
    """
    return f"""
        SELECT layer, bucket, SUM(d) * 8.0 / {bucket_seconds} AS bps
        FROM (
          SELECT
            CASE
              WHEN switch LIKE 'spine-%' THEN 'spine'
              WHEN switch LIKE 'leaf-%' AND interface LIKE 'et-0/0/%' THEN 'leaf_uplink'
              WHEN switch LIKE 'leaf-%' AND interface LIKE 'et-0/1/%' THEN 'leaf_downlink'
              ELSE 'other'
            END AS layer,
            date_bin(INTERVAL '{bucket_seconds} seconds', time) AS bucket,
            switch, interface,
            (MAX(in_bytes)  - MIN(in_bytes))
              + (MAX(out_bytes) - MIN(out_bytes)) AS d
          FROM interface_counters
          WHERE time > now() - INTERVAL '{minutes} minutes'
          GROUP BY layer, bucket, switch, interface
        )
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


def topology_switch_util_sql(window_seconds: int = 30) -> str:
    """Per-switch utilization rollup for the fabric topology SVG.

    Per-interface delta in the window then summed per switch (rate-math
    note in `kpi_row_sql`). Capacity is fixed by the simulator topology
    (spines: 16 × 100 Gbps = 1.6 Tbps; leaves: 8 × 100 Gbps uplink +
    48 × 25 Gbps downlink = 2 Tbps).

    Used by: GET /partials/topology
    """
    return f"""
        SELECT switch,
               SUM(d_bytes)  * 8.0 / {window_seconds} AS bps,
               SUM(d_errors)            AS errors,
               SUM(d_ecn)               AS ecn_pkts,
               SUM(d_pfc)               AS pfc_frames
        FROM (
          SELECT switch, interface,
                 (MAX(in_bytes)  - MIN(in_bytes))
                   + (MAX(out_bytes) - MIN(out_bytes)) AS d_bytes,
                 MAX(in_errors)        - MIN(in_errors)        AS d_errors,
                 MAX(ecn_marked_pkts)  - MIN(ecn_marked_pkts)  AS d_ecn,
                 MAX(pfc_pause_frames) - MIN(pfc_pause_frames) AS d_pfc
          FROM interface_counters
          WHERE time > now() - INTERVAL '{window_seconds} seconds'
          GROUP BY switch, interface
        )
        GROUP BY switch
        ORDER BY switch
    """


def bgp_up_count_sql() -> str:
    """LVC-backed count of BGP sessions in 'established' state.

    Reads through the last_cache TVF — sub-millisecond, no scan.
    """
    return """
        SELECT COUNT(*) AS up
        FROM last_cache('bgp_sessions', 'bgp_session_last')
        WHERE state = 'established'
    """


def cluster_activity_sql() -> str:
    """Heartbeat timestamps for each schedule plugin, plus an ingest
    write recency check. Drives the cluster-strip live indicators.

    fabric_health and anomalies are written by the two schedule
    plugins on nt-process; interface_counters / flow_records are
    written by the simulator round-robined across nt-ingest-1 / -2.
    """
    return """
        SELECT
          (SELECT MAX(time) FROM fabric_health) AS last_fabric_health,
          (SELECT MAX(time) FROM anomalies) AS last_anomaly,
          (SELECT MAX(time) FROM interface_counters) AS last_interface,
          (SELECT MAX(time) FROM flow_records) AS last_flow
    """
