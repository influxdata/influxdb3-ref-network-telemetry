"""Request trigger: POST /api/v3/engine/top_talkers — top-N source IPs by bytes.

Binding: request path="top_talkers", args={}
Runs: on the query node.
Body: {"window_minutes": 5, "limit": 10}
Returns: {
  "talkers": [{"src_ip": ..., "bytes": ..., "packets": ..., "top_dst": ...}, ...],
  "generated_at": "..."
}

Uses the DVC for distinct-src enumeration and aggregates flow_records.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime


MAX_LIMIT = 100


def process_request(influxdb3_local, query_parameters, request_headers, request_body, args=None):
    if request_body:
        try:
            body = json.loads(request_body)
        except (json.JSONDecodeError, ValueError):
            body = {}
    else:
        body = {}
    window_min = int(body.get("window_minutes", 5))
    limit = min(int(body.get("limit", 10)), MAX_LIMIT)

    rows = influxdb3_local.query(f"""
        SELECT src_ip,
               SUM(bytes) AS bytes,
               SUM(packets) AS packets,
               (SELECT dst_ip FROM flow_records f2
                WHERE f2.src_ip = f1.src_ip
                  AND f2.time > now() - INTERVAL '{window_min} minutes'
                GROUP BY dst_ip
                ORDER BY SUM(bytes) DESC LIMIT 1) AS top_dst
        FROM flow_records f1
        WHERE time > now() - INTERVAL '{window_min} minutes'
        GROUP BY src_ip
        ORDER BY SUM(bytes) DESC
        LIMIT {limit}
    """)

    talkers = [{
        "src_ip": str(r.get("src_ip", "")),
        "bytes": int(r.get("bytes") or 0),
        "packets": int(r.get("packets") or 0),
        "top_dst": str(r.get("top_dst") or ""),
    } for r in rows]

    return {
        "talkers": talkers,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
