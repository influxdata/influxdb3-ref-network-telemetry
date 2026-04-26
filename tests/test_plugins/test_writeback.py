"""Tests for the shared cross-node write-back client used by schedule plugins."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest


def _load_writeback():
    p = Path(__file__).resolve().parents[2] / "plugins" / "_writeback.py"
    spec = importlib.util.spec_from_file_location("_writeback", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_writeback"] = mod
    spec.loader.exec_module(mod)
    return mod


class _RecordingPoster:
    def __init__(self, fail_urls: set[str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fail = fail_urls or set()

    def __call__(self, url: str, content: str, headers: dict[str, str]) -> None:
        self.calls.append((url, content))
        if url in self._fail:
            raise ConnectionError(f"refuse {url}")


def _setup(monkeypatch, tmp_path, fail_urls=None):
    token_path = tmp_path / "token.json"
    token_path.write_text(json.dumps({"token": "test-token"}))
    monkeypatch.setenv("NT_INGEST_URLS", "http://ingest-1:8181,http://ingest-2:8181")
    monkeypatch.setenv("NT_DB", "nt")
    monkeypatch.setenv("NT_TOKEN_FILE", str(token_path))
    mod = _load_writeback()
    poster = _RecordingPoster(fail_urls)
    monkeypatch.setattr(mod, "_post", poster, raising=False)
    return mod, poster


def test_write_lines_round_robins_across_ingest_urls(monkeypatch, tmp_path):
    mod, poster = _setup(monkeypatch, tmp_path)
    mod.write_lines(["m1,t=1 v=1 1"])
    mod.write_lines(["m1,t=1 v=2 2"])
    mod.write_lines(["m1,t=1 v=3 3"])
    urls = [c[0] for c in poster.calls]
    assert "ingest-1" in urls[0]
    assert "ingest-2" in urls[1]
    assert "ingest-1" in urls[2]


def test_write_lines_fallback_on_connection_error(monkeypatch, tmp_path):
    mod, poster = _setup(
        monkeypatch,
        tmp_path,
        fail_urls={
            "http://ingest-1:8181/api/v3/write_lp?db=nt&precision=nanosecond",
        },
    )
    mod.write_lines(["m1,t=1 v=1 1"])
    # First call to ingest-1 fails → fallback to ingest-2
    assert len(poster.calls) == 2
    assert "ingest-1" in poster.calls[0][0]
    assert "ingest-2" in poster.calls[1][0]


def test_write_lines_raises_when_all_targets_fail(monkeypatch, tmp_path):
    mod, poster = _setup(
        monkeypatch,
        tmp_path,
        fail_urls={
            "http://ingest-1:8181/api/v3/write_lp?db=nt&precision=nanosecond",
            "http://ingest-2:8181/api/v3/write_lp?db=nt&precision=nanosecond",
        },
    )
    with pytest.raises(ConnectionError):
        mod.write_lines(["m1,t=1 v=1 1"])


def test_write_lines_authorization_header_included(monkeypatch, tmp_path):
    mod, poster = _setup(monkeypatch, tmp_path)
    captured = {}

    def _capture_post(url, content, headers):
        captured["headers"] = headers

    monkeypatch.setattr(mod, "_post", _capture_post, raising=False)
    mod.write_lines(["m1,t=1 v=1 1"])
    assert captured["headers"]["Authorization"] == "Bearer test-token"
    assert captured["headers"]["Content-Type"].startswith("text/plain")
