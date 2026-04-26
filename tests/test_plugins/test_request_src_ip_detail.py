"""Unit-test request_src_ip_detail."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


def _load_plugin():
    p = Path(__file__).resolve().parents[2] / "plugins" / "request_src_ip_detail.py"
    spec = importlib.util.spec_from_file_location("request_src_ip_detail", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["request_src_ip_detail"] = mod
    spec.loader.exec_module(mod)
    return mod


class CannedInflux:
    def __init__(self, responses):
        self.responses = responses

    def query(self, sql):
        for k, v in self.responses.items():
            fragments = k if isinstance(k, tuple) else (k,)
            if all(f in sql for f in fragments):
                return v
        return []

    def info(self, m):
        pass


def test_returns_composite_payload():
    mod = _load_plugin()
    fake = CannedInflux(
        {
            ("date_bin", "src_ip"): [
                {"bucket": "1700000000000000000", "bytes": 1000, "packets": 1},
                {"bucket": "1700000060000000000", "bytes": 2000, "packets": 2},
            ],
            ("dst_ip", "GROUP BY dst_ip"): [
                {"dst_ip": "10.0.1.5", "bytes": 5000},
                {"dst_ip": "10.7.2.3", "bytes": 3000},
            ],
            ("dst_switch", "GROUP BY dst_switch"): [
                {"dst_switch": "leaf-01", "bytes": 5000},
                {"dst_switch": "leaf-08", "bytes": 3000},
            ],
            "ecn_pct": [{"ecn_pct": 0.05}],
        }
    )
    body = json.dumps({"src_ip": "10.4.7.91"}).encode()
    resp = mod.process_request(fake, query_parameters={}, request_headers={}, request_body=body)
    assert resp["src_ip"] == "10.4.7.91"
    assert "sparkline" in resp and len(resp["sparkline"]) == 2
    assert "top_destinations" in resp and len(resp["top_destinations"]) == 2
    assert "leaf_distribution" in resp and len(resp["leaf_distribution"]) == 2
    assert resp["ecn_pct"] == 0.05


def test_returns_400_when_src_ip_missing():
    mod = _load_plugin()
    fake = CannedInflux({})
    resp = mod.process_request(fake, query_parameters={}, request_headers={}, request_body=b"")
    assert resp.get("error") == "missing required body: src_ip"
