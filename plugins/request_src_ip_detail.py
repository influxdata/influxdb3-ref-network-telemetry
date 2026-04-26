"""Request trigger: POST /api/v3/engine/src_ip_detail — composite drill-down for one src_ip.

Binding: request path="src_ip_detail", args={}
Body: {"src_ip": "10.4.7.91"}
Returns: {
  "src_ip": ...,
  "sparkline": [{"bucket": ..., "bytes": ..., "packets": ...}, ...],
  "top_destinations": [{"dst_ip": ..., "bytes": ...}, ...],
  "leaf_distribution": [{"dst_switch": ..., "bytes": ...}, ...],
  "ecn_pct": float,
  "generated_at": "..."
}
"""

from __future__ import annotations

import json
from datetime import UTC, datetime


def process_request(influxdb3_local, query_parameters, request_headers, request_body, args=None):
    if not request_body:
        return {"error": "missing required body: src_ip"}
    try:
        body = json.loads(request_body)
    except (json.JSONDecodeError, ValueError):
        return {"error": "request body must be JSON"}
    src_ip = body.get("src_ip", "").strip()
    if not src_ip:
        return {"error": "missing required body: src_ip"}

    # Sparkline: bytes/packets per minute over last hour
    sparkline_rows = influxdb3_local.query(f"""
        SELECT date_bin(INTERVAL '1 minute', time) AS bucket,
               SUM(bytes) AS bytes,
               SUM(packets) AS packets
        FROM flow_records
        WHERE src_ip = '{src_ip}'
          AND time > now() - INTERVAL '1 hour'
        GROUP BY bucket
        ORDER BY bucket
    """)

    # Top destinations
    dst_rows = influxdb3_local.query(f"""
        SELECT dst_ip, SUM(bytes) AS bytes
        FROM flow_records
        WHERE src_ip = '{src_ip}'
          AND time > now() - INTERVAL '1 hour'
        GROUP BY dst_ip
        ORDER BY SUM(bytes) DESC
        LIMIT 5
    """)

    # Leaf distribution (which dst_switches this IP's traffic flows to)
    leaf_rows = influxdb3_local.query(f"""
        SELECT dst_switch, SUM(bytes) AS bytes
        FROM flow_records
        WHERE src_ip = '{src_ip}'
          AND time > now() - INTERVAL '1 hour'
        GROUP BY dst_switch
        ORDER BY SUM(bytes) DESC
    """)

    # ECN-marked % on the leaf-side interfaces this IP's flows transited
    ecn_rows = influxdb3_local.query(f"""
        SELECT
          SUM(ic.ecn_marked_pkts) / NULLIF(SUM(ic.in_pkts) + SUM(ic.out_pkts), 0) AS ecn_pct
        FROM interface_counters ic
        WHERE ic.switch IN (
          SELECT DISTINCT dst_switch FROM flow_records
          WHERE src_ip = '{src_ip}' AND time > now() - INTERVAL '1 hour'
        )
        AND ic.time > now() - INTERVAL '1 hour'
    """)
    ecn_pct = float((ecn_rows[0] or {}).get("ecn_pct") or 0.0) if ecn_rows else 0.0

    return {
        "src_ip": src_ip,
        "sparkline": [
            {
                "bucket": str(r.get("bucket", "")),
                "bytes": int(r.get("bytes") or 0),
                "packets": int(r.get("packets") or 0),
            }
            for r in sparkline_rows
        ],
        "top_destinations": [
            {
                "dst_ip": str(r.get("dst_ip", "")),
                "bytes": int(r.get("bytes") or 0),
            }
            for r in dst_rows
        ],
        "leaf_distribution": [
            {
                "dst_switch": str(r.get("dst_switch", "")),
                "bytes": int(r.get("bytes") or 0),
            }
            for r in leaf_rows
        ],
        "ecn_pct": ecn_pct,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
