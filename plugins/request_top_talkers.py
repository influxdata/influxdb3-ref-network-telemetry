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

    # Top-N talkers by bytes over the window. The "top_dst" per-src
    # column comes from a separate query and is merged in Python because
    # DataFusion currently rejects correlated subqueries that reference
    # an outer-aliased grouped column.
    rows = influxdb3_local.query(f"""
        SELECT src_ip,
               SUM(bytes) AS bytes,
               SUM(packets) AS packets
        FROM flow_records
        WHERE time > now() - INTERVAL '{window_min} minutes'
        GROUP BY src_ip
        ORDER BY SUM(bytes) DESC
        LIMIT {limit}
    """)

    src_ips = [str(r.get("src_ip", "")) for r in rows if r.get("src_ip")]
    top_dst_by_src: dict[str, str] = {}
    if src_ips:
        # Single round-trip: bytes per (src_ip, dst_ip) over the window,
        # then pick the dst with the largest bytes per src in Python.
        in_list = ",".join(f"'{ip}'" for ip in src_ips)
        pair_rows = influxdb3_local.query(f"""
            SELECT src_ip, dst_ip, SUM(bytes) AS bytes
            FROM flow_records
            WHERE time > now() - INTERVAL '{window_min} minutes'
              AND src_ip IN ({in_list})
            GROUP BY src_ip, dst_ip
        """)
        best: dict[str, tuple[int, str]] = {}
        for r in pair_rows:
            s = str(r.get("src_ip") or "")
            d = str(r.get("dst_ip") or "")
            b = int(r.get("bytes") or 0)
            if not s or not d:
                continue
            cur = best.get(s)
            if cur is None or b > cur[0]:
                best[s] = (b, d)
        top_dst_by_src = {s: v[1] for s, v in best.items()}

    talkers = [
        {
            "src_ip": str(r.get("src_ip", "")),
            "bytes": int(r.get("bytes") or 0),
            "packets": int(r.get("packets") or 0),
            "top_dst": top_dst_by_src.get(str(r.get("src_ip", "")), ""),
        }
        for r in rows
    ]

    return {
        "talkers": talkers,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
