"""FastAPI app serving the network-telemetry dashboard.

Three teaching patterns split across endpoints:
  - SQL via this backend: /partials/fabric_state, /partials/kpi_row,
    /partials/throughput, /partials/anomalies, /partials/topology,
    /partials/cluster
  - SQL from browser (DVC typeahead): browser hits /api/v3/query_sql
    on the query node directly — see ui/static/app.js
  - Request plugin from browser: top_talkers and src_ip_detail are
    served by Processing Engine plugins on the query node — see
    ui/static/app.js for the direct fetches with latency badges
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ui import queries

ROOT = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(ROOT / "templates"))

INFLUX_URL = os.environ.get("INFLUX_URL", "http://nt-query:8181")
INFLUX_PUBLIC_URL = os.environ.get("INFLUX_PUBLIC_URL", "http://localhost:8181")
INFLUX_DB = os.environ.get("INFLUX_DB", "nt")
TOKEN_FILE = os.environ.get("INFLUX_TOKEN_FILE", "/tokens/.nt-operator-token")

# Five-node cluster — pinged for the cluster-strip up/down dots.
# Order matters: this is the visual order of the strip, ingest tier first.
CLUSTER_NODES: list[dict[str, str]] = [
    {"id": "nt-ingest-1", "role": "ingest", "url": "http://nt-ingest-1:8181"},
    {"id": "nt-ingest-2", "role": "ingest", "url": "http://nt-ingest-2:8181"},
    {"id": "nt-query",    "role": "query",   "url": "http://nt-query:8181"},
    {"id": "nt-compact",  "role": "compact", "url": "http://nt-compact:8181"},
    {"id": "nt-process",  "role": "process", "url": "http://nt-process:8181"},
]

# Topology: must match simulator/signals.py
SPINES = 8
LEAVES = 16
SPINE_CAPACITY_BPS = LEAVES * 100_000_000_000          # 1.6 Tbps
LEAF_CAPACITY_BPS  = SPINES * 100_000_000_000 + 48 * 25_000_000_000   # 2.0 Tbps


def _load_token() -> str:
    if "INFLUXDB3_TOKEN" in os.environ:
        return os.environ["INFLUXDB3_TOKEN"]
    with open(TOKEN_FILE) as f:
        return json.load(f)["token"]


app = FastAPI()
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=INFLUX_URL,
        headers={"Authorization": f"Bearer {_load_token()}"},
        timeout=10.0,
    )


def _query(sql: str) -> list[dict]:
    with _client() as c:
        r = c.post(
            "/api/v3/query_sql",
            json={"db": INFLUX_DB, "q": sql, "format": "json"},
        )
        r.raise_for_status()
        return r.json() or []


def _ping_node(node: dict[str, str], token: str) -> dict:
    """Hit /health on a single node. Short timeout — cluster strip
    polls this every few seconds and we don't want the UI to stall
    if a node is genuinely down."""
    out = {"id": node["id"], "role": node["role"], "alive": False, "rtt_ms": None}
    try:
        with httpx.Client(timeout=1.5, headers={"Authorization": f"Bearer {token}"}) as c:
            import time as _t
            t0 = _t.perf_counter()
            r = c.get(f"{node['url']}/health")
            out["rtt_ms"] = round((_t.perf_counter() - t0) * 1000, 1)
            out["alive"] = r.status_code < 500
    except Exception:
        pass
    return out


def _poll_intervals() -> dict[str, int]:
    return {
        "kpi": int(os.environ.get("UI_KPI_POLL_MS", "5000")),
        "throughput": int(os.environ.get("UI_THROUGHPUT_POLL_MS", "10000")),
        "anomalies": int(os.environ.get("UI_ANOMALIES_POLL_MS", "5000")),
        "top_talkers": int(os.environ.get("UI_TOP_TALKERS_POLL_MS", "5000")),
        "topology": int(os.environ.get("UI_TOPOLOGY_POLL_MS", "5000")),
        "cluster": int(os.environ.get("UI_CLUSTER_POLL_MS", "3000")),
    }


@app.get("/", response_class=HTMLResponse)
def overview(request: Request) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(
        request,
        "overview.html",
        {
            "poll": _poll_intervals(),
            "influx_public_url": INFLUX_PUBLIC_URL,
            "influx_db": INFLUX_DB,
            "influx_token": _load_token(),
            "cluster_nodes": CLUSTER_NODES,
            "spines": list(range(1, SPINES + 1)),
            "leaves": list(range(1, LEAVES + 1)),
        },
    )


@app.get("/partials/fabric_state", response_class=HTMLResponse)
def fabric_state(request: Request) -> HTMLResponse:
    rows = _query(queries.fabric_state_sql())
    if not rows:
        return TEMPLATES.TemplateResponse(
            request, "partials/_fabric_state.html", {"status": "unknown", "row": None}
        )
    row = rows[0]
    return TEMPLATES.TemplateResponse(
        request,
        "partials/_fabric_state.html",
        {"status": str(row.get("status", "unknown")).strip('"'), "row": row},
    )


@app.get("/partials/kpi_row", response_class=HTMLResponse)
def kpi_row(request: Request) -> HTMLResponse:
    rows = _query(queries.kpi_row_sql())
    r = rows[0] if rows else {}
    return TEMPLATES.TemplateResponse(
        request,
        "partials/_kpi_row.html",
        {
            "ingress_tbps": (float(r.get("ingress_bps") or 0) / 1e12),
            "egress_tbps": (float(r.get("egress_bps") or 0) / 1e12),
            "p95_latency_us": float(r.get("p95_latency_us") or 0),
            "flows_last_minute": int(r.get("flows_last_minute") or 0),
            "ecn_pct": (float(r.get("ecn_pct") or 0) * 100),
        },
    )


@app.get("/partials/throughput", response_class=JSONResponse)
def throughput() -> JSONResponse:
    rows = _query(queries.throughput_chart_sql(minutes=10))
    return JSONResponse({"rows": rows})


@app.get("/partials/anomalies", response_class=HTMLResponse)
def anomalies(request: Request) -> HTMLResponse:
    rows = _query(queries.anomalies_sql(window_minutes=5, limit=20))
    return TEMPLATES.TemplateResponse(request, "partials/_anomalies.html", {"anomalies": rows})


@app.get("/partials/topology", response_class=JSONResponse)
def topology() -> JSONResponse:
    """Per-switch utilization for the SVG fabric diagram, plus BGP up
    count from the LVC. Returned as JSON so the client can drive
    coloring + animation directly."""
    util_rows = _query(queries.topology_switch_util_sql(window_seconds=30))
    bgp_rows = _query(queries.bgp_up_count_sql())

    spines: list[dict] = []
    leaves: list[dict] = []
    for row in util_rows:
        sw = str(row.get("switch", ""))
        bps = float(row.get("bps") or 0)
        ecn = float(row.get("ecn_pkts") or 0)
        pfc = float(row.get("pfc_frames") or 0)
        if sw.startswith("spine-"):
            cap = SPINE_CAPACITY_BPS
            spines.append({
                "name": sw,
                "bps": bps,
                "util": min(1.0, bps / cap) if cap else 0.0,
                "ecn": ecn,
                "pfc": pfc,
            })
        elif sw.startswith("leaf-"):
            cap = LEAF_CAPACITY_BPS
            leaves.append({
                "name": sw,
                "bps": bps,
                "util": min(1.0, bps / cap) if cap else 0.0,
                "ecn": ecn,
                "pfc": pfc,
            })
    spines.sort(key=lambda r: r["name"])
    leaves.sort(key=lambda r: r["name"])

    bgp_up = int(bgp_rows[0].get("up") if bgp_rows else 0)
    bgp_total = SPINES * LEAVES

    return JSONResponse({
        "spines": spines,
        "leaves": leaves,
        "bgp_up": bgp_up,
        "bgp_total": bgp_total,
    })


@app.get("/partials/cluster", response_class=JSONResponse)
def cluster() -> JSONResponse:
    """Health of all five InfluxDB nodes plus the timestamps of the
    last fabric_health row (proves nt-process schedule plugins are
    firing) and the last interface_counters row (proves at least one
    ingest node is accepting writes from the simulator)."""
    token = _load_token()
    nodes = [_ping_node(n, token) for n in CLUSTER_NODES]
    activity = _query(queries.cluster_activity_sql())
    a = activity[0] if activity else {}
    return JSONResponse({
        "nodes": nodes,
        "last_fabric_health": a.get("last_fabric_health"),
        "last_anomaly": a.get("last_anomaly"),
        "last_interface": a.get("last_interface"),
        "last_flow": a.get("last_flow"),
    })
