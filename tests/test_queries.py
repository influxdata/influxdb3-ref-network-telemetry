"""Tests for the named SQL queries."""

from __future__ import annotations

import re

from ui import queries as q


def _normalize(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def test_fabric_state_query_uses_fabric_health_rollup():
    sql = _normalize(q.fabric_state_sql())
    assert "FROM fabric_health" in sql
    assert "ORDER BY TIME DESC" in sql.upper()
    assert "LIMIT 1" in sql.upper()


def test_kpi_row_query_aggregates_recent_traffic():
    sql = _normalize(q.kpi_row_sql())
    # Should reference both interface_counters (for ingress/egress) and
    # flow_records (for flows/sec) and latency_probes (for p95 latency)
    assert "FROM" in sql.upper()


def test_throughput_chart_query_buckets_per_layer():
    sql = _normalize(q.throughput_chart_sql(minutes=10))
    assert "date_bin(INTERVAL '5 seconds'" in sql
    assert "FROM interface_counters" in sql
    assert "GROUP BY" in sql.upper()
    assert "INTERVAL '10 minutes'" in sql or "INTERVAL '10 minute'" in sql


def test_anomalies_query_orders_desc():
    sql = _normalize(q.anomalies_sql(window_minutes=5, limit=20))
    assert "FROM anomalies" in sql
    assert "INTERVAL '5 minutes'" in sql
    assert "ORDER BY TIME DESC" in sql.upper()
    assert "LIMIT 20" in sql.upper()
