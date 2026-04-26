"""FastAPI app serving the network-telemetry dashboard.

Three teaching patterns split across endpoints:
  - SQL via this backend: /partials/fabric_state, /partials/kpi_row,
    /partials/throughput, /partials/anomalies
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


def _poll_intervals() -> dict[str, int]:
    return {
        "kpi": int(os.environ.get("UI_KPI_POLL_MS", "5000")),
        "throughput": int(os.environ.get("UI_THROUGHPUT_POLL_MS", "10000")),
        "anomalies": int(os.environ.get("UI_ANOMALIES_POLL_MS", "5000")),
        "top_talkers": int(os.environ.get("UI_TOP_TALKERS_POLL_MS", "5000")),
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
        },
    )


@app.get("/partials/fabric_state", response_class=HTMLResponse)
def fabric_state(request: Request) -> HTMLResponse:
    rows = _query(queries.fabric_state_sql())
    if not rows:
        return TEMPLATES.TemplateResponse(request, "partials/_fabric_state.html",
                                           {"status": "unknown", "row": None})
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
    return TEMPLATES.TemplateResponse(request, "partials/_anomalies.html",
                                       {"anomalies": rows})
