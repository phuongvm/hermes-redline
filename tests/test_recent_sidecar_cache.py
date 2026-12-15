"""TDD and contract tests for Task 1.3: Redline list_recent_sidecars() memoization
and ETag / 304 Not Modified on GET /recent.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


def _read_io_counters() -> tuple[int, int]:
    if os.name != "nt":
        return (0, 0)
    counters = _IO_COUNTERS()
    handle = ctypes.windll.kernel32.GetCurrentProcess()
    if not ctypes.windll.kernel32.GetProcessIoCounters(handle, ctypes.byref(counters)):
        return (0, 0)
    return (int(counters.ReadOperationCount), int(counters.ReadTransferCount))


def _write_md(path: Path, text: str = "# Heading\n\nBody paragraph.\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture()
def redline_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    common = _load("redline_common", ROOT / "redline_common.py")
    api_mod = _load("redline_plugin_api_cache_test", ROOT / "dashboard" / "plugin_api.py")

    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("REDLINE_WORKSPACE_ROOTS", str(workspace))
    monkeypatch.setenv("REDLINE_SIDECAR_MODE", "central")

    docs = []
    for idx in range(4):
        doc = _write_md(workspace / f"doc_{idx}.md", f"# Doc {idx}\n\nReview content {idx}.\n")
        sc = common.central_sidecar_path(doc.resolve(), home)
        common.write_sidecar_atomic(
            sc,
            [{"id": f"n{idx}", "status": "open" if idx % 2 == 0 else "resolved"}],
            target_file=doc.resolve(),
            storage="central",
            session_id="sess-1" if idx < 2 else "sess-2",
        )
        os.utime(sc, ns=(1_700_000_000_000_000_000 + idx * 1_000_000_000,) * 2)
        docs.append((doc, sc))

    app = FastAPI()
    app.include_router(api_mod.router)
    return {
        "common": common,
        "api_mod": api_mod,
        "home": home,
        "workspace": workspace,
        "docs": docs,
        "client": TestClient(app),
    }


def test_list_recent_sidecars_memoizes_unchanged_sidecars_and_manifests(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    common = redline_env["common"]
    home: Path = redline_env["home"]

    # Prime both unfiltered and session-scoped listings
    rows_all_1 = common.list_recent_sidecars(home, limit=12)
    rows_s1_1 = common.list_recent_sidecars(home, limit=12, session_id="sess-1")
    assert len(rows_all_1) == 4
    assert len(rows_s1_1) == 2

    read_text_calls: list[Path] = []
    json_loads_calls: list[int] = []
    orig_read_text = Path.read_text
    orig_loads = json.loads

    def spy_read_text(self: Path, *args, **kwargs):
        read_text_calls.append(self)
        return orig_read_text(self, *args, **kwargs)

    def spy_json_loads(s, *args, **kwargs):
        json_loads_calls.append(1)
        return orig_loads(s, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)
    monkeypatch.setattr(common.json, "loads", spy_json_loads)

    # Consecutive warm calls with unchanged sidecar/manifest (mtime_ns, size) must do 0 reads & 0 json.loads
    rows_all_2 = common.list_recent_sidecars(home, limit=12)
    rows_s1_2 = common.list_recent_sidecars(home, limit=12, session_id="sess-1")
    assert rows_all_2 == rows_all_1
    assert rows_s1_2 == rows_s1_1
    assert read_text_calls == [], f"Expected 0 Path.read_text calls on warm cache, got {read_text_calls}"
    assert json_loads_calls == [], f"Expected 0 json.loads calls on warm cache, got {len(json_loads_calls)}"

    # Caller mutating returned dicts must not corrupt cached rows
    rows_all_2[0]["openCount"] = 999
    assert common.list_recent_sidecars(home, limit=12)[0]["openCount"] != 999


def test_list_recent_sidecars_invalidates_only_modified_sidecar_and_drops_deleted_target(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    common = redline_env["common"]
    home: Path = redline_env["home"]
    doc0, sc0 = redline_env["docs"][0]
    doc3, _sc3 = redline_env["docs"][3]

    initial = common.list_recent_sidecars(home, limit=12)
    assert len(initial) == 4

    # Update only sc0 (new status + newer mtime_ns/size)
    common.write_sidecar_atomic(
        sc0,
        [{"id": "n0", "status": "sent"}, {"id": "n0b", "status": "open"}],
        target_file=doc0.resolve(),
        storage="central",
        session_id="sess-1",
    )
    os.utime(sc0, ns=(1_800_000_000_000_000_000,) * 2)

    read_sidecars: list[str] = []
    orig_read_text = Path.read_text

    def spy_read_text(self: Path, *args, **kwargs):
        if self.name.endswith(".redline.json"):
            read_sidecars.append(self.name)
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)

    updated = common.list_recent_sidecars(home, limit=12)
    assert Path(updated[0]["path"]).name == doc0.name
    assert updated[0]["sentCount"] == 1 and updated[0]["openCount"] == 1
    # Unchanged sidecars doc_1, doc_2, doc_3 were NOT reparsed
    assert read_sidecars == [sc0.name]

    # Deleting a target document immediately drops it even when its sidecar file did not change
    doc3.unlink()
    after_unlink = common.list_recent_sidecars(home, limit=12)
    assert [Path(r["path"]).name for r in after_unlink] == ["doc_0.md", "doc_2.md", "doc_1.md"]


def test_recent_route_emits_etag_supports_304_and_meets_warm_io_budget(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    common = redline_env["common"]

    r1 = client.get("/recent")
    assert r1.status_code == 200
    body1 = r1.json()
    assert len(body1["items"]) == 4
    etag1 = r1.headers.get("etag")
    assert etag1

    # Matching If-None-Match (strong and weak W/) returns 304 Not Modified with empty body
    r_304 = client.get("/recent", headers={"If-None-Match": etag1})
    assert r_304.status_code == 304
    assert r_304.content == b""
    assert r_304.headers.get("etag") == etag1

    r_weak = client.get("/recent", headers={"If-None-Match": f"W/{etag1}"})
    assert r_weak.status_code == 304

    # Warm 2nd GET /recent (without If-None-Match) skips JSON reparsing and meets CI-1 I/O budget
    loads_calls = []
    orig_loads = json.loads
    monkeypatch.setattr(common.json, "loads", lambda *a, **kw: loads_calls.append(1) or orig_loads(*a, **kw))

    ops_before, bytes_before = _read_io_counters()
    t0 = time.perf_counter()
    r2 = client.get("/recent")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    ops_after, bytes_after = _read_io_counters()

    assert r2.status_code == 200
    assert r2.content == r1.content
    assert r2.headers.get("etag") == etag1
    assert loads_calls == []
    assert elapsed_ms < 25.0
    assert (ops_after - ops_before) < 50
    assert (bytes_after - bytes_before) < 1024 * 1024

    # Session-scoped /recent has a distinct ETag and does not collide with unfiltered /recent
    r_sess = client.get("/recent", params={"session_id": "sess-1"})
    assert r_sess.status_code == 200
    assert len(r_sess.json()["items"]) == 2
    sess_etag = r_sess.headers.get("etag")
    assert sess_etag and sess_etag != etag1
    assert client.get("/recent", params={"session_id": "sess-1"}, headers={"If-None-Match": etag1}).status_code == 200
    assert client.get("/recent", params={"session_id": "sess-1"}, headers={"If-None-Match": sess_etag}).status_code == 304
