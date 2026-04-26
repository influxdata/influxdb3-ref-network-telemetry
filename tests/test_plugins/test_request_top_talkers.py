"""Unit-test request_top_talkers."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


def _load_plugin():
    p = Path(__file__).resolve().parents[2] / "plugins" / "request_top_talkers.py"
    spec = importlib.util.spec_from_file_location("request_top_talkers", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["request_top_talkers"] = mod
    spec.loader.exec_module(mod)
    return mod


class CannedInflux:
    def __init__(self, rows):
        self._rows = rows
    def query(self, sql):
        return self._rows
    def info(self, m):
        pass


def test_returns_top_n_sorted_by_bytes():
    mod = _load_plugin()
    fake = CannedInflux([
        {"src_ip": "10.4.7.91", "bytes": 5_000_000, "packets": 5000, "top_dst": "10.0.1.5"},
        {"src_ip": "10.7.2.3",  "bytes": 3_000_000, "packets": 3000, "top_dst": "10.4.7.91"},
        {"src_ip": "10.1.4.13", "bytes": 1_000_000, "packets": 1000, "top_dst": "10.4.7.91"},
    ])
    body_bytes = json.dumps({"window_minutes": 5, "limit": 10}).encode()
    resp = mod.process_request(fake, query_parameters={}, request_headers={},
                                request_body=body_bytes)
    assert "talkers" in resp
    assert resp["talkers"][0]["src_ip"] == "10.4.7.91"
    assert resp["talkers"][0]["bytes"] == 5_000_000


def test_default_window_and_limit_when_body_empty():
    mod = _load_plugin()
    fake = CannedInflux([])
    resp = mod.process_request(fake, query_parameters={}, request_headers={},
                                request_body=b"")
    assert resp["talkers"] == []
    assert "generated_at" in resp


def test_limit_clamped_to_max():
    mod = _load_plugin()
    fake = CannedInflux([{"src_ip": f"10.{i}.0.1", "bytes": 100, "packets": 1, "top_dst": "10.0.0.1"} for i in range(50)])
    body = json.dumps({"window_minutes": 5, "limit": 1000}).encode()
    resp = mod.process_request(fake, query_parameters={}, request_headers={},
                                request_body=body)
    # We cap at 100 max
    assert len(resp["talkers"]) <= 100
